"""FastAPI application exposing Servio's discovery, composition and execution API.

Endpoints
---------
* ``GET  /v1/health``   - secret-free runtime health, loaded registries and providers.
* ``POST /v1/discover`` - decompose a natural-language request and return hybrid top-k
  candidates per sub-task with full score breakdowns.
* ``POST /v1/compose``  - synthesize the best feasible :class:`CompositionPlan` DAG.
* ``POST /v1/execute``  - execute a supplied plan (or compose+execute a query) with
  deterministic ``dry_run`` (default) or real HTTP calls.
* ``POST /v1/intent/extract`` - create a BIM draft and return unresolved clarification questions.
* ``POST /v1/intent/approve`` - mark an extracted BIM as approved.
* ``POST /v1/studio/conversation`` - conversational builder over the canonical graph.
* ``POST /v1/studio/graph`` - validate and round-trip a visual or SDK graph.
* ``POST /v1/studio/graph/compare`` - side-by-side comparison view for one canonical graph.
* ``POST /v1/studio/graph/export`` - export the canonical graph as a developer manifest.

All failures surface as typed JSON errors: :class:`ServioError` subclasses map to their
declared HTTP status and stable ``error`` code, and Pydantic request validation errors
become ``422`` responses with ``error = "invalid_request"``.

Unversioned paths (e.g. ``/discover``) are redirected to ``/v1/discover`` with a
307 Temporary Redirect unless ``SERVIO_API_ALLOW_UNVERSIONED=false``.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from servio.api.rate_limit import RateLimitMiddleware
from servio.composition.canonical import (
    composition_plan_to_graph,
    platform_graph_to_plan,
)
from servio.core.config import Settings, get_settings
from servio.core.exceptions import ServioError
from servio.core.models import (
    ComposeRequest,
    CompositionPlan,
    DiscoverRequest,
    DiscoveryResult,
    ExecuteRequest,
    ExecuteResponse,
    HealthStatus,
)
from servio.discovery.intent import IntentExtractionResult
from servio.mcp.orchestrator_agent import OrchestratorAgent
from servio.platform.models import BusinessIntent, PlatformGraph
from servio.platform.studio import (
    DeveloperManifest,
    graph_comparison,
    graph_to_developer_manifest,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

logger = logging.getLogger("servio.api")

_DESCRIPTION = (
    "Servio 3.0 translates business intent into governed, validated service "
    "architectures over a canonical PlatformGraph. It provides conversational, "
    "visual, developer, discovery, composition, and orchestration surfaces."
)


def _runtime_of(request: Request) -> OrchestratorAgent:
    runtime: OrchestratorAgent | None = getattr(request.app.state, "runtime", None)
    if runtime is None:  # pragma: no cover - defensive; create_app always sets it
        raise RuntimeError("Servio runtime is not attached to the application state")
    return runtime


def _error_payload(exc: ServioError) -> dict[str, Any]:
    return {
        "error": exc.code,
        "error_type": type(exc).__name__,
        "message": exc.message,
        "details": exc.details,
    }


def _api_prefix(settings: Settings) -> str:
    """Return the API version prefix, e.g. ``/v1``."""

    return f"/{settings.api_version}"


# Security scheme definitions for OpenAPI documentation
API_KEY_HEADER = APIKeyHeader(
    name="X-API-Key", auto_error=False, description="API key for authenticating requests"
)
OAUTH2_PASSWORD_BEARER = OAuth2PasswordBearer(
    tokenUrl="/v1/token", description="OAuth2 bearer token for authenticating requests"
)


def _custom_openapi(app: FastAPI) -> dict[str, Any]:
    """Generate a custom OpenAPI schema with security schemes defined."""

    if app.openapi_schema:
        return app.openapi_schema
    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
    )
    openapi_schema.setdefault("components", {}).setdefault("securitySchemes", {})
    openapi_schema["components"]["securitySchemes"]["APIKeyHeader"] = {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
        "description": "API key for authenticating requests",
    }
    openapi_schema["components"]["securitySchemes"]["OAuth2PasswordBearer"] = {
        "type": "oauth2",
        "flows": {
            "password": {
                "tokenUrl": "/v1/token",
                "scopes": {},
            },
        },
        "description": "OAuth2 bearer token for authenticating requests",
    }
    app.openapi_schema = openapi_schema
    return app.openapi_schema


def _make_redirect_handler(path: str, settings: Settings):
    """Return an async handler that 307-redirects an unversioned path to its versioned target."""

    async def _redirect(request: Request) -> JSONResponse:
        target = _api_prefix(settings) + path
        query = str(request.url.query)
        if query:
            target = f"{target}?{query}"
        return JSONResponse(
            status_code=307,
            content={
                "error": "moved_temporarily",
                "error_type": "MovedTemporarily",
                "message": f"Unversioned path '{path}' is deprecated. Use '{target}' instead.",
                "details": {"target": target},
            },
            headers={"Location": target},
        )

    return _redirect


def create_app(
    settings: Settings | None = None,
    *,
    runtime: OrchestratorAgent | None = None,
) -> FastAPI:
    """Build a FastAPI application bound to one :class:`OrchestratorAgent` runtime.

    Args:
        settings: Explicit settings (tests / embedding). Defaults to process settings.
        runtime: Optional pre-built orchestrator (tests). When omitted a fresh runtime
            is created from *settings* and owned by the app (closed on shutdown).
    """

    if runtime is None:
        effective_settings = settings or get_settings()
        agent = OrchestratorAgent(effective_settings)
        owns_runtime = True
    else:
        effective_settings = settings or runtime.settings
        agent = runtime
        owns_runtime = False

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Eager startup makes misconfiguration (missing specs, unreachable provider
        # without fallback, broken XSD) fail loudly at boot; endpoints also call
        # startup() so in-process ASGI tests work without running lifespan events.
        await agent.startup()
        try:
            yield
        finally:
            if owns_runtime:
                await agent.close()

    app = FastAPI(
        title=effective_settings.app_name,
        version=effective_settings.app_version,
        description=_DESCRIPTION,
        lifespan=lifespan,
    )
    app.state.runtime = agent
    app.state.settings = effective_settings
    app.state.owns_runtime = owns_runtime

    # --- Rate limiting middleware (outermost, applied before routing) ---
    app.add_middleware(RateLimitMiddleware, settings=effective_settings)

    @app.exception_handler(ServioError)
    async def _handle_servio_error(_: Request, exc: ServioError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status, content=jsonable_encoder(_error_payload(exc))
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": "invalid_request",
                "error_type": "RequestValidationError",
                "message": "request validation failed",
                "details": {"errors": jsonable_encoder(exc.errors())},
            },
        )

    prefix = _api_prefix(effective_settings)

    # Apply custom OpenAPI schema with security schemes
    app.openapi_schema = _custom_openapi(app)

    # --- Versioned routes ---
    @app.get(
        prefix + "/health", response_model=HealthStatus, tags=["system"], summary="Runtime health"
    )
    async def health(request: Request) -> HealthStatus:
        """Return runtime health, registries, provider resolution and index stats."""

        return await _runtime_of(request).health_status()

    @app.post(
        prefix + "/discover",
        response_model=DiscoveryResult,
        tags=["workflow"],
        summary="Hybrid service discovery",
    )
    async def discover(request: Request, body: DiscoverRequest) -> DiscoveryResult:
        """Rank top-k services per decomposed sub-task across all disjoint registries."""

        return await _runtime_of(request).discover(
            body.query,
            top_k=body.top_k,
            constraints=body.constraints,
            ranking_policy=body.ranking_policy,
        )

    @app.post(
        prefix + "/intent/extract",
        response_model=IntentExtractionResult,
        tags=["workflow"],
        summary="Extract and clarify a 3.0 Business Intent Model",
    )
    async def extract_intent(request: Request, body: DiscoverRequest) -> IntentExtractionResult:
        """Create a BIM draft and return unresolved clarification questions."""

        return await _runtime_of(request).extract_business_intent(body.query)

    @app.post(
        prefix + "/intent/approve",
        response_model=IntentExtractionResult,
        tags=["workflow"],
        summary="Approve a Business Intent Model",
    )
    async def approve_intent(_: Request, body: BusinessIntent) -> IntentExtractionResult:
        """Mark an extracted BIM as approved for downstream discovery or composition."""

        approved = body.model_copy(deep=True)
        approved.clarification_status = "approved"
        approved.approval_required = True
        return IntentExtractionResult(
            intent=approved,
            unresolved=[],
            approval_status="approved",
        )

    @app.post(
        prefix + "/compose",
        response_model=CompositionPlan,
        tags=["workflow"],
        summary="Synthesize composition plan",
    )
    async def compose(request: Request, body: ComposeRequest) -> CompositionPlan:
        """Synthesize the highest-confidence feasible :class:`CompositionPlan` DAG."""

        return await _runtime_of(request).compose(
            body.query,
            top_k=body.top_k,
            constraints=body.constraints,
            caller_inputs=body.inputs,
        )

    @app.post(
        prefix + "/studio/conversation",
        response_model=PlatformGraph,
        tags=["studio"],
        summary="Conversational builder over the canonical graph",
    )
    async def studio_conversation(request: Request, body: ComposeRequest) -> PlatformGraph:
        plan = await _runtime_of(request).compose(
            body.query,
            top_k=body.top_k,
            constraints=body.constraints,
            caller_inputs=body.inputs,
        )
        return composition_plan_to_graph(plan)

    @app.post(
        prefix + "/studio/graph",
        response_model=PlatformGraph,
        tags=["studio"],
        summary="Validate and round-trip a visual or SDK graph",
    )
    async def studio_graph(_: Request, body: PlatformGraph) -> PlatformGraph:
        platform_graph_to_plan(body)
        return body

    @app.post(
        prefix + "/studio/graph/compare",
        tags=["studio"],
        summary="Side-by-side comparison view for one canonical graph",
    )
    async def studio_graph_compare(_: Request, body: PlatformGraph) -> dict[str, object]:
        return graph_comparison(body).model_dump(mode="json")

    @app.post(
        prefix + "/studio/graph/export",
        response_model=DeveloperManifest,
        tags=["studio"],
        summary="Export the canonical graph as a developer manifest",
    )
    async def studio_graph_export(_: Request, body: PlatformGraph) -> DeveloperManifest:
        return graph_to_developer_manifest(body)

    @app.post(
        prefix + "/execute",
        response_model=ExecuteResponse,
        tags=["workflow"],
        summary="Execute a composition plan",
    )
    async def execute(request: Request, body: ExecuteRequest) -> ExecuteResponse:
        """Execute a supplied plan, or compose and execute in one call when given a query."""

        runtime_agent = _runtime_of(request)
        if body.plan is not None:
            execution = await runtime_agent.execute(
                body.plan,
                inputs=body.inputs,
                dry_run=body.dry_run,
                resume=body.resume,
                approvals=body.approvals,
            )
            return ExecuteResponse(plan=body.plan, execution=execution)
        assert body.query is not None  # guaranteed by ExecuteRequest validator
        return await runtime_agent.run_workflow(
            body.query,
            top_k=body.top_k,
            constraints=body.constraints,
            inputs=body.inputs,
            dry_run=body.dry_run,
            resume=body.resume,
            approvals=body.approvals,
        )

    # --- Unversioned redirect routes (backward compatibility) ---
    if effective_settings.api_allow_unversioned:
        for _path in (
            "/health",
            "/discover",
            "/intent/extract",
            "/intent/approve",
            "/compose",
            "/studio/conversation",
            "/studio/graph",
            "/studio/graph/compare",
            "/studio/graph/export",
            "/execute",
        ):
            app.add_api_route(
                _path,
                _make_redirect_handler(_path, effective_settings),
                methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                include_in_schema=False,
            )

    return app


app = create_app()


def main() -> None:
    """Console entry point for ``servio-api`` (uvicorn)."""

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logger.info(
        "starting Servio API on %s:%s (registries=%s, vector_store=%s)",
        settings.api_host,
        settings.api_port,
        settings.registry_ids,
        settings.vector_store_mode,
    )
    uvicorn.run(
        app,
        host=settings.api_host,
        port=settings.api_port,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":  # pragma: no cover
    main()
