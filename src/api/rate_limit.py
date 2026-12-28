"""Rate limiting middleware for the FastAPI API.

Uses a process-local sliding-window counter per client IP. Clients are identified
by ``X-Forwarded-For`` (first hop) when available, falling back to the direct client
host. This is intentionally process-local: it protects against accidental burst
traffic and simple DoS, not distributed attacks (those belong at the ingress/TLS
layer, e.g. nginx rate limiting).

When a client exceeds the limit, the middleware responds ``429 Too Many Requests``
with a ``Retry-After`` header and a typed JSON body.
"""

from __future__ import annotations

import time
from collections import deque
from typing import TYPE_CHECKING, Any

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

if TYPE_CHECKING:
    from fastapi import Request, Response
    from servio.core.config import Settings


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Sliding-window rate limiter implemented as ASGI middleware."""

    def __init__(self, app: Any, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings
        # client_ip -> deque of request timestamps (monotonic seconds)
        self._windows: dict[str, deque[float]] = {}

    def _client_key(self, request: Request) -> str:
        """Identify a client by X-Forwarded-For (first hop) or direct host."""

        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[0].strip()
        client = request.client
        return client.host if client else "unknown"

    def _is_allowed(self, key: str, now: float) -> bool:
        """Return True if the request should be allowed, updating the window."""

        window = self._windows.get(key)
        if window is None:
            window = deque()
            self._windows[key] = window

        # Drop timestamps older than the window
        cutoff = now - self.settings.rate_limit_window_seconds
        while window and window[0] < cutoff:
            window.popleft()

        if len(window) >= self.settings.rate_limit_requests:
            return False

        window.append(now)
        return True

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        if not self.settings.rate_limit_enabled:
            return await call_next(request)

        key = self._client_key(request)
        now = time.monotonic()

        if not self._is_allowed(key, now):
            retry_after = max(1, int(self.settings.rate_limit_window_seconds))
            return JSONResponse(
                status_code=429,
                content={
                    "error": "rate_limit_exceeded",
                    "error_type": "RateLimitExceeded",
                    "message": (
                        f"Rate limit of {self.settings.rate_limit_requests} requests "
                        f"per {self.settings.rate_limit_window_seconds}s exceeded."
                    ),
                    "details": {
                        "limit": self.settings.rate_limit_requests,
                        "window_seconds": self.settings.rate_limit_window_seconds,
                        "retry_after_seconds": retry_after,
                    },
                },
                headers={"Retry-After": str(retry_after)},
            )

        return await call_next(request)
