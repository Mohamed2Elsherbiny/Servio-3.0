"""MCP server exposing Servio's discovery/composition/execution tools.

The server uses the official MCP Python SDK (``mcp.server.mcpserver.MCPServer``) and
registers six tools:

* ``get_system_info`` / ``list_registries`` - runtime and registry introspection.
* ``discover_services`` - natural-language query -> decomposed sub-tasks + ranked
  candidates with per-signal score breakdowns across all disjoint registries.
* ``compose_services`` - query -> executable :class:`CompositionPlan` DAG.
* ``execute_composition`` - plan + inputs -> deterministic dry-run or real HTTP trace.
* ``run_workflow`` - one-shot discover + compose + execute.

The orchestrator runtime (providers, WordNet, Qdrant collections, sub-agents) is created
lazily on the first tool call; initialization failures surface as typed Servio errors.
Transport is selected by ``SERVIO_MCP_TRANSPORT`` (``stdio`` default, or
``streamable-http`` on ``SERVIO_MCP_HOST``:``SERVIO_MCP_PORT`` + ``SERVIO_MCP_PATH``).
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from typing import TYPE_CHECKING, Any, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError
from servio.composition.canonical import composition_plan_to_graph
from servio.core.config import Settings, get_settings
from servio.core.exceptions import InvalidRequestError, ServioError
from servio.core.models import (
    AspectConstraints,
    CompositionPlan,
    DiscoverRequest,
)
from servio.mcp.orchestrator_agent import OrchestratorAgent
from servio.platform.studio import graph_to_developer_manifest

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

logger = logging.getLogger("servio.mcp")

_T = TypeVar("_T")

_runtime: OrchestratorAgent | None = None
_runtime_lock: asyncio.Lock | None = None


def _tool_error_boundary(
    func: Callable[..., Awaitable[dict[str, Any]]],
) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Convert typed Servio failures into client-visible MCP tool errors.

    The MCP SDK only forwards anticipated ``ToolError`` text to clients; any other
    exception collapses into a generic ``Error executing tool <name>``. This boundary
    turns :class:`ServioError` (and request-level ``ValueError``) into a structured
    JSON error string carrying the typed error name, stable error code and details so
    spec/provider/registry failures stay loud and actionable over MCP.
    """

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return await func(*args, **kwargs)
        except ToolError:
            raise
        except ServioError as exc:
            payload = {
                "error": type(exc).__name__,
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            }
            raise ToolError(json.dumps(payload, default=str)) from exc
        except ValueError as exc:
            payload = {
                "error": type(exc).__name__,
                "code": "invalid_request",
                "message": str(exc),
                "details": {},
            }
            raise ToolError(json.dumps(payload, default=str)) from exc

    return wrapper


async def get_runtime(settings: Settings | None = None) -> OrchestratorAgent:
    """Return the process-wide lazy orchestrator runtime, initializing it on first use."""

    global _runtime, _runtime_lock
    if _runtime is not None and _runtime.is_initialized and settings is None:
        return _runtime
    if _runtime_lock is None:
        _runtime_lock = asyncio.Lock()
    async with _runtime_lock:
        if _runtime is not None and _runtime.is_initialized and settings is None:
            return _runtime
        effective = settings or get_settings()
        agent = OrchestratorAgent(effective)
        try:
            await agent.startup()
        except Exception:
            await agent.close()
            raise
        _runtime = agent
        return agent


async def shutdown_runtime() -> None:
    """Close and clear the process-wide runtime (used by tests and graceful shutdown)."""

    global _runtime, _runtime_lock
    agent = _runtime
    _runtime = None
    _runtime_lock = None
    if agent is not None:
        await agent.close()


async def _runtime_from(
    fixed: OrchestratorAgent | None,
) -> OrchestratorAgent:
    if fixed is not None:
        await fixed.startup()
        return fixed
    return await get_runtime()


def _parse_constraints(raw: dict[str, Any] | None) -> AspectConstraints | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise InvalidRequestError("'constraints' must be an object matching AspectConstraints")
    try:
        return AspectConstraints.model_validate(raw)
    except ValidationError as exc:
        raise InvalidRequestError(
            f"invalid constraints: {exc.errors()[0].get('msg', str(exc))}",
            details={"errors": exc.errors(include_url=False)},
        ) from exc


def _parse_plan(raw: dict[str, Any] | Any) -> CompositionPlan:
    if isinstance(raw, CompositionPlan):
        return raw
    if not isinstance(raw, dict):
        raise InvalidRequestError(
            "'plan' must be a CompositionPlan JSON object (as returned by compose_services)"
        )
    try:
        return CompositionPlan.model_validate(raw)
    except ValidationError as exc:
        raise InvalidRequestError(
            f"invalid composition plan: {exc.errors()[0].get('msg', str(exc))}",
            details={"errors": exc.errors(include_url=False)},
        ) from exc


def create_server(*, runtime: OrchestratorAgent | None = None) -> MCPServer:
    """Create an :class:`MCPServer` with the Servio tools registered.

    Args:
        runtime: Optional pre-configured orchestrator (tests); normally omitted so the
            process-wide runtime is initialized lazily from environment settings.
    """

    server = MCPServer(
        name="servio-orchestrator",
        instructions=(
            "Servio is a multi-agent service discovery and composition engine. Use "
            "discover_services to rank candidate services across disjoint registries for each "
            "sub-task of a natural-language request, compose_services to synthesize an "
            "executable DAG plan with explicit field mappings and woven aspect adapters, and "
            "execute_composition (dry_run=true for deterministic mock traces) to validate the "
            "plan end to end. run_workflow performs all three steps in one call."
        ),
        version="3.0.1",
    )

    @server.tool(
        name="get_system_info",
        description=(
            "Return Servio runtime health and configuration metadata: loaded registries, "
            "LLM/embedding provider resolution (including any reported deterministic fallback), "
            "vector store collections, WordNet availability and indexed service count."
        ),
    )
    @_tool_error_boundary
    async def get_system_info() -> dict[str, Any]:
        agent = await _runtime_from(runtime)
        return await agent.system_info()

    @server.tool(
        name="list_registries",
        description=(
            "List the disjoint service registries loaded by Servio together with their "
            "service ids and the vector collection backing each registry."
        ),
    )
    @_tool_error_boundary
    async def list_registries() -> dict[str, Any]:
        agent = await _runtime_from(runtime)
        registries = await agent.list_registries()
        return {"registries": [registry.model_dump(mode="json") for registry in registries]}

    @server.tool(
        name="discover_services",
        description=(
            "Decompose a natural-language capability request into ordered sub-tasks, rank "
            "services across all disjoint registries with hybrid semantic + WordNet + aspect "
            "scoring, and return top-k candidates per sub-task with full score breakdowns."
        ),
    )
    @_tool_error_boundary
    async def discover_services(
        query: str,
        top_k: int = 3,
        constraints: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        agent = await _runtime_from(runtime)
        try:
            request = DiscoverRequest(
                query=query, top_k=top_k, constraints=_parse_constraints(constraints)
            )
        except ValidationError as exc:
            raise InvalidRequestError(
                f"invalid discover request: {exc.errors()[0].get('msg', str(exc))}",
                details={"errors": exc.errors(include_url=False)},
            ) from exc
        result = await agent.discover(
            request.query, top_k=request.top_k, constraints=request.constraints
        )
        return result.model_dump(mode="json")

    @server.tool(
        name="compose_services",
        description=(
            "Discover services for a natural-language request and synthesize the best "
            "feasible executable CompositionPlan DAG: nodes, field-mapped edges, woven aspect "
            "adapters, topological execution levels, unmet constraints, rejections and confidence."
        ),
    )
    @_tool_error_boundary
    async def compose_services(
        query: str,
        top_k: int = 3,
        constraints: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        agent = await _runtime_from(runtime)
        try:
            request = DiscoverRequest(
                query=query, top_k=top_k, constraints=_parse_constraints(constraints)
            )
        except ValidationError as exc:
            raise InvalidRequestError(
                f"invalid compose request: {exc.errors()[0].get('msg', str(exc))}",
                details={"errors": exc.errors(include_url=False)},
            ) from exc
        if inputs is not None and not isinstance(inputs, dict):
            raise InvalidRequestError("'inputs' must be an object of caller-supplied input values")
        plan = await agent.compose(
            request.query,
            top_k=request.top_k,
            constraints=request.constraints,
            caller_inputs=inputs or {},
        )
        return plan.model_dump(mode="json")

    @server.tool(
        name="compose_platform_graph",
        description=(
            "Convert a natural-language business intent into the canonical Servio 3.0 "
            "PlatformGraph through the same discovery and composition engine."
        ),
    )
    @_tool_error_boundary
    async def compose_platform_graph(
        query: str,
        top_k: int = 3,
        constraints: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        agent = await _runtime_from(runtime)
        plan = await agent.compose(
            query,
            top_k=top_k,
            constraints=_parse_constraints(constraints),
            caller_inputs=inputs or {},
        )
        graph = composition_plan_to_graph(plan)
        manifest = graph_to_developer_manifest(graph)
        return {
            "graph": graph.model_dump(mode="json"),
            "developer_manifest": manifest.model_dump(mode="json"),
        }

    @server.tool(
        name="execute_composition",
        description=(
            "Execute a CompositionPlan from compose_services level by level. With dry_run=true "
            "(default) every node returns deterministic schema-valid mock payloads and a full "
            "per-node trace; with dry_run=false real HTTP calls are made using configured credentials."
        ),
    )
    @_tool_error_boundary
    async def execute_composition(
        plan: dict[str, Any],
        inputs: dict[str, Any] | None = None,
        dry_run: bool = True,
        resume: bool = False,
        approvals: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        agent = await _runtime_from(runtime)
        parsed_plan = _parse_plan(plan)
        if inputs is not None and not isinstance(inputs, dict):
            raise InvalidRequestError("'inputs' must be an object of caller-supplied input values")
        result = await agent.execute(
            parsed_plan,
            inputs=inputs or {},
            dry_run=dry_run,
            resume=resume,
            approvals=approvals or {},
        )
        return result.model_dump(mode="json")

    @server.tool(
        name="run_workflow",
        description=(
            "One-shot pipeline: decompose and discover services for the query, compose the "
            "executable plan and execute it (dry_run=true by default). Returns both the plan "
            "and the execution trace."
        ),
    )
    @_tool_error_boundary
    async def run_workflow(
        query: str,
        top_k: int = 3,
        constraints: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
        dry_run: bool = True,
        resume: bool = False,
        approvals: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        agent = await _runtime_from(runtime)
        try:
            request = DiscoverRequest(
                query=query, top_k=top_k, constraints=_parse_constraints(constraints)
            )
        except ValidationError as exc:
            raise InvalidRequestError(
                f"invalid workflow request: {exc.errors()[0].get('msg', str(exc))}",
                details={"errors": exc.errors(include_url=False)},
            ) from exc
        if inputs is not None and not isinstance(inputs, dict):
            raise InvalidRequestError("'inputs' must be an object of caller-supplied input values")
        response = await agent.run_workflow(
            request.query,
            top_k=request.top_k,
            constraints=request.constraints,
            inputs=inputs or {},
            dry_run=dry_run,
            resume=resume,
            approvals=approvals or {},
        )
        return response.model_dump(mode="json")

    return server


def main() -> None:
    """Console entry point: run the MCP server using the configured transport."""

    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logger.info(
        "starting Servio MCP server (transport=%s, registries=%s)",
        settings.mcp_transport,
        settings.registry_ids,
    )
    server = create_server()
    if settings.mcp_transport == "stdio":
        server.run(transport="stdio")
    else:
        server.run(
            transport="streamable-http",
            host=settings.mcp_host,
            port=settings.mcp_port,
            streamable_http_path=settings.mcp_path,
        )


if __name__ == "__main__":
    main()
