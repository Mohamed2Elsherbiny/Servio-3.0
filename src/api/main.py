"""FastAPI application exposing Servio's discovery, composition and execution API.

Endpoints
---------
* ``GET  /health``   - secret-free runtime health, loaded registries and providers.
* ``POST /discover`` - decompose a natural-language request and return hybrid top-k
  candidates per sub-task with full score breakdowns.
* ``POST /compose``  - synthesize the best feasible :class:`CompositionPlan` DAG.
* ``POST /execute``  - execute a supplied plan (or compose+execute a query) with
  deterministic ``dry_run`` (default) or real HTTP calls.

All failures surface as typed JSON errors: :class:`ServioError` subclasses map to their
declared HTTP status and stable ``error`` code, and Pydantic request validation errors
become ``422`` responses with ``error = "invalid_request"``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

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
from servio.platform.models import BusinessIntent
from servio.platform.models import PlatformGraph
from servio.platform.studio import (
    DeveloperManifest,
    graph_comparison,
    graph_to_developer_manifest,
)
from servio.composition.canonical import (
    composition_plan_to_graph,
    platform_graph_to_plan,
)
from servio.mcp.orchestrator_agent import OrchestratorAgent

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

    @app.exception_handler(ServioError)
    async def _handle_servio_error(_: Request, exc: ServioError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=jsonable_encoder(_error_payload(exc)))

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

    @app.get("/health", response_model=HealthStatus, tags=["system"], summary="Runtime health")
    async def health(request: Request) -> HealthStatus:
        """Return runtime health, registries, provider resolution and index stats."""

        return await _runtime_of(request).health_status()

    @app.post(
        "/discover",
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
        "/intent/extract",
        response_model=IntentExtractionResult,
        tags=["workflow"],
        summary="Extract and clarify a 3.0 Business Intent Model",
    )
    async def extract_intent(request: Request, body: DiscoverRequest) -> IntentExtractionResult:
        """Create a BIM draft and return unresolved clarification questions."""

        return await _runtime_of(request).extract_business_intent(body.query)

    @app.post(
        "/intent/approve",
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
        "/compose",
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
        "/studio/conversation",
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
        "/studio/graph",
        response_model=PlatformGraph,
        tags=["studio"],
        summary="Validate and round-trip a visual or SDK graph",
    )
    async def studio_graph(_: Request, body: PlatformGraph) -> PlatformGraph:
        platform_graph_to_plan(body)
        return body

    @app.post(
        "/studio/graph/compare",
        tags=["studio"],
        summary="Side-by-side comparison view for one canonical graph",
    )
    async def studio_graph_compare(_: Request, body: PlatformGraph) -> dict[str, object]:
        return graph_comparison(body).model_dump(mode="json")

    @app.post(
        "/studio/graph/export",
        response_model=DeveloperManifest,
        tags=["studio"],
        summary="Export the canonical graph as a developer manifest",
    )
    async def studio_graph_export(_: Request, body: PlatformGraph) -> DeveloperManifest:
        return graph_to_developer_manifest(body)

    @app.post(
        "/execute",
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
