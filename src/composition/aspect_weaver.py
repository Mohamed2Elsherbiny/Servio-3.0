"""Aspect weaver: turns aspect mismatches into executable middleware descriptions.

Given the deterministic mismatch report produced by
:func:`servio.retrieval.aspect_parser.evaluate_transition`, the weaver decides *where*
an adapter lives and how it is configured:

* ``format_transform`` / ``auth_bridge`` are **edge-scoped**: they rewrite the traffic
  between a specific upstream node and downstream node.
* ``idempotency_guard`` / ``rate_limit_guard`` / ``timeout_budget`` are **node-scoped**:
  they wrap invocation of the downstream node and are deduplicated per node.

Every woven adapter receives a stable sequential id (``w1``, ``w2`` ...) and an explicit
machine-readable ``config`` consumed by :mod:`servio.composition.executor`.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from servio.core.exceptions import AspectConflictError
from servio.core.models import (
    AspectConstraints,
    AspectMismatch,
    AuthenticationType,
    MismatchCode,
    MismatchSeverity,
    PlanNode,
    WovenAspect,
    WovenAspectKind,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

_TIER_DEFAULT_P95_MS: dict[str, int] = {"low": 600, "medium": 2000, "high": 5000}

_CREDENTIAL_SETTINGS: dict[AuthenticationType, str] = {
    AuthenticationType.API_KEY: "auth_api_key",
    AuthenticationType.JWT: "auth_jwt_token",
    AuthenticationType.OAUTH2: "auth_oauth2_token",
}

_NODE_SCOPED_KINDS = frozenset(
    {
        WovenAspectKind.IDEMPOTENCY_GUARD,
        WovenAspectKind.RATE_LIMIT_GUARD,
        WovenAspectKind.TIMEOUT_BUDGET,
    }
)


class AspectWeaver:
    """Weaves deterministic middleware adapters for aspect mismatches within one plan."""

    def __init__(self, *, api_key_header: str = "X-API-Key") -> None:
        self.api_key_header = api_key_header or "X-API-Key"
        self._counter = 0

    def _next_id(self) -> str:
        self._counter += 1
        return f"w{self._counter}"

    # ------------------------------------------------------------------
    # Edge-scoped and transition-induced node-scoped adapters
    # ------------------------------------------------------------------
    def weave_edge(
        self,
        *,
        edge_id: str,
        source: PlanNode,
        target: PlanNode,
        mismatches: Sequence[AspectMismatch],
        node_guard_keys: set[tuple[str, str]],
    ) -> tuple[list[WovenAspect], list[str]]:
        """Weave adapters for one ``source -> target`` transition.

        Returns ``(woven_aspects, warnings)``. ``node_guard_keys`` tracks already-woven
        node-scoped guards as ``(target_node_id, kind.value)`` and is updated in place.
        Raises :class:`AspectConflictError` if a ``hard_conflict`` reaches the weaver.
        """

        woven: list[WovenAspect] = []
        warnings: list[str] = []

        for mismatch in mismatches:
            if mismatch.severity == MismatchSeverity.HARD_CONFLICT:
                raise AspectConflictError(
                    f"edge {edge_id} ({source.id} -> {target.id}) has an unresolvable aspect conflict "
                    f"[{mismatch.code.value}]: {mismatch.description}",
                    details={
                        "edge_id": edge_id,
                        "source_node_id": source.id,
                        "target_node_id": target.id,
                        "code": mismatch.code.value,
                    },
                )
            if mismatch.severity == MismatchSeverity.WARNING:
                warnings.append(
                    f"edge {edge_id} ({source.id}:{source.service_id} -> {target.id}:{target.service_id}) "
                    f"[{mismatch.code.value}] {mismatch.description}"
                )
                continue
            if mismatch.adapter_kind is None:  # pragma: no cover - guarded by compatibility matrix
                raise AspectConflictError(
                    f"edge {edge_id} has adapter_required mismatch [{mismatch.code.value}] without an adapter kind",
                    details={"edge_id": edge_id, "code": mismatch.code.value},
                )
            kind = mismatch.adapter_kind

            if kind == WovenAspectKind.FORMAT_TRANSFORM:
                woven.append(
                    WovenAspect(
                        id=self._next_id(),
                        kind=kind,
                        attach_to="edge",
                        source_node_id=source.id,
                        target_node_id=target.id,
                        code=mismatch.code,
                        config={
                            "edge_id": edge_id,
                            "from_format": mismatch.source_value,
                            "to_format": mismatch.target_value,
                            "strategy": mismatch.resolution,
                        },
                        reason=mismatch.description,
                    )
                )
                continue

            if kind == WovenAspectKind.AUTH_BRIDGE:
                target_auth = target.aspects.authentication
                if target_auth == AuthenticationType.API_KEY:
                    header: str | None = self.api_key_header
                elif target_auth in (AuthenticationType.JWT, AuthenticationType.OAUTH2):
                    header = "Authorization"
                else:
                    header = None
                woven.append(
                    WovenAspect(
                        id=self._next_id(),
                        kind=kind,
                        attach_to="edge",
                        source_node_id=source.id,
                        target_node_id=target.id,
                        code=mismatch.code,
                        config={
                            "edge_id": edge_id,
                            "strategy": mismatch.resolution,
                            "from_auth": mismatch.source_value,
                            "to_auth": mismatch.target_value,
                            "target_header": header,
                            "credential_setting": (
                                _CREDENTIAL_SETTINGS[target_auth].upper()
                                if target_auth in _CREDENTIAL_SETTINGS
                                else None
                            ),
                            "requires_secret": target_auth != AuthenticationType.NONE,
                        },
                        reason=mismatch.description,
                    )
                )
                continue

            if kind in _NODE_SCOPED_KINDS:
                guard_key = (target.id, kind.value)
                if guard_key in node_guard_keys:
                    continue
                node_guard_keys.add(guard_key)
                config = self._node_guard_config(
                    kind, mismatch, source=source, target=target, edge_id=edge_id
                )
                woven.append(
                    WovenAspect(
                        id=self._next_id(),
                        kind=kind,
                        attach_to="node",
                        source_node_id=None,
                        target_node_id=target.id,
                        code=mismatch.code,
                        config=config,
                        reason=mismatch.description,
                    )
                )
                continue

            raise AspectConflictError(  # pragma: no cover - exhaustive over WovenAspectKind
                f"unsupported woven aspect kind {kind.value!r} on edge {edge_id}",
                details={"edge_id": edge_id, "kind": kind.value},
            )

        return woven, warnings

    def _node_guard_config(
        self,
        kind: WovenAspectKind,
        mismatch: AspectMismatch,
        *,
        source: PlanNode,
        target: PlanNode,
        edge_id: str,
    ) -> dict[str, object]:
        if kind == WovenAspectKind.IDEMPOTENCY_GUARD:
            return {
                "key_header": target.aspects.idempotency_key_header,
                "derivation": "sha256(plan_id:node_id:canonical_payload)",
                "upstream_idempotent": source.aspects.idempotency,
                "applicable_edges": [edge_id],
            }
        if kind == WovenAspectKind.RATE_LIMIT_GUARD:
            return {
                "requests_per_minute": target.aspects.rate_limit,
                "burst": target.aspects.rate_limit_burst,
                "upstream_requests_per_minute": source.aspects.rate_limit,
                "strategy": mismatch.resolution or "throttle_with_backoff",
                "applicable_edges": [edge_id],
            }
        # TIMEOUT_BUDGET
        p95_ms = target.aspects.p95_latency_ms
        if p95_ms is None:
            p95_ms = _TIER_DEFAULT_P95_MS[target.aspects.latency_tier.value]
        timeout_seconds = float(max(2.0, math.ceil((p95_ms * 3) / 1000.0)))
        return {
            "timeout_seconds": timeout_seconds,
            "target_p95_ms": p95_ms,
            "from_tier": mismatch.source_value,
            "to_tier": mismatch.target_value,
            "applicable_edges": [edge_id],
        }

    # ------------------------------------------------------------------
    # Constraint-driven node-scoped adapters
    # ------------------------------------------------------------------
    def weave_constraint_guards(
        self,
        *,
        nodes: Sequence[PlanNode],
        constraints: AspectConstraints,
        node_guard_keys: set[tuple[str, str]],
    ) -> list[WovenAspect]:
        """Weave node-scoped guards implied by global soft constraints.

        ``require_idempotency`` is satisfied for non-idempotent services by wrapping the
        node in an idempotency guard; no node-level adapter is defined for
        ``preferred_data_format`` (reported as an unmet soft constraint instead).
        """

        woven: list[WovenAspect] = []
        if not constraints.require_idempotency:
            return woven
        for node in nodes:
            if node.aspects.idempotency:
                continue
            guard_key = (node.id, WovenAspectKind.IDEMPOTENCY_GUARD.value)
            if guard_key in node_guard_keys:
                continue
            node_guard_keys.add(guard_key)
            woven.append(
                WovenAspect(
                    id=self._next_id(),
                    kind=WovenAspectKind.IDEMPOTENCY_GUARD,
                    attach_to="node",
                    source_node_id=None,
                    target_node_id=node.id,
                    code=MismatchCode.IDEMPOTENCY_GAP,
                    config={
                        "key_header": node.aspects.idempotency_key_header,
                        "derivation": "sha256(plan_id:node_id:canonical_payload)",
                        "source": "constraint:require_idempotency",
                    },
                    reason=(
                        f"Global constraint require_idempotency=True, but '{node.service_id}' is not "
                        f"idempotent; weave an idempotency guard that supplies the '{node.aspects.idempotency_key_header}' header."
                    ),
                )
            )
        return woven
