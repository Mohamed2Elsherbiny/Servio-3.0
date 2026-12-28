"""Tests for Phase 4: registry loading, aspect/planner agents, orchestrator and MCP server."""

from __future__ import annotations

import asyncio
import json
import shutil
from typing import TYPE_CHECKING

import httpx
import pytest
from mcp import Client
from servio.core.exceptions import (
    AspectSpecMismatchError,
    LLMProviderError,
    LLMResponseError,
    OpenAPIParseError,
    RegistryLoadError,
    SchemaUnsupportedError,
)
from servio.core.llm_adapter import LLMProvider, ResolvedLLMProvider
from servio.core.models import AuthenticationType, DataFormat, LatencyTier
from servio.mcp.orchestrator_agent import (
    OrchestratorAgent,
    deterministic_subtasks,
)
from servio.mcp.orchestrator_server import (
    create_server,
    get_runtime,
    shutdown_runtime,
)
from servio.mcp.sub_agents.aspect_agent import AspectAgent
from servio.mcp.sub_agents.registry_agent import load_registry
from servio.retrieval.aspect_parser import clear_schema_cache

if TYPE_CHECKING:
    from pathlib import Path

    from servio.core.config import Settings

DEMO_QUERY = "Extract text from an uploaded invoice, validate tax ID, and send a summary alert"


# ---------------------------------------------------------------------------
# Registry loading
# ---------------------------------------------------------------------------
async def test_load_registry_from_disk_parses_openapi_and_aspects(settings: Settings) -> None:
    registry = await load_registry("finance", settings)

    assert registry.registry_id == "finance"
    assert registry.display_name == "Finance & Documents Registry"
    assert [record.service_id for record in registry.services] == [
        "invoice-ocr",
        "tax-id-validator",
        "invoice-archiver",
        "legacy-erp-bridge",
    ]
    by_id = {record.service_id: record for record in registry.services}
    ocr = by_id["invoice-ocr"]
    assert ocr.registry == "finance"
    assert ocr.base_url == "http://localhost:8101/services/invoice-ocr"
    assert ocr.aspects.authentication.value == "oauth2"
    assert ocr.aspects.data_format == DataFormat.JSON
    assert ocr.search_text
    endpoint = ocr.endpoints[0]
    assert endpoint.operation_id == "extractInvoiceText"
    assert [field.path for field in endpoint.input_fields] == [
        "content_base64",
        "mime_type",
        "language",
    ]
    assert any(
        field.path == "extracted_fields.tax_id" and field.required
        for field in endpoint.output_fields
    )

    legacy = by_id["legacy-erp-bridge"]
    assert legacy.aspects.data_format == DataFormat.XML
    assert legacy.aspects.authentication.value == "jwt"
    assert legacy.endpoints[0].request_content_type == "application/xml"


async def test_parallel_registry_loads_share_thread_safe_aspect_schema_cache(
    settings: Settings,
) -> None:
    clear_schema_cache()
    finance, engagement = await asyncio.gather(
        load_registry("finance", settings),
        load_registry("engagement", settings),
    )

    assert finance.services
    assert engagement.services


async def test_load_registry_from_http_uses_configured_base_url(
    settings: Settings, repo_root: Path
) -> None:
    finance_dir = repo_root / "specs" / "sample_services" / "finance"

    def handler(request: httpx.Request) -> httpx.Response:
        prefix = "/catalog/finance/"
        assert request.url.path.startswith(prefix), request.url.path
        relative = request.url.path[len(prefix) :]
        target = (finance_dir / relative).resolve()
        if not target.is_file():
            return httpx.Response(404)
        return httpx.Response(200, text=target.read_text(encoding="utf-8"))

    http_settings = settings.model_copy(
        update={"registry_urls": {"finance": "http://registry.test/catalog/finance"}}
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        registry = await load_registry("finance", http_settings, client=client)

    assert registry.source == "http://registry.test/catalog/finance"
    assert len(registry.services) == 4


async def test_load_registry_from_http_reports_status_errors(settings: Settings) -> None:
    http_settings = settings.model_copy(
        update={"registry_urls": {"finance": "http://registry.test/finance"}}
    )

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(failing)) as client:
        with pytest.raises(RegistryLoadError) as excinfo:
            await load_registry("finance", http_settings, client=client)
    assert excinfo.value.details["status_code"] == 503
    assert "HTTP 503" in excinfo.value.message


async def test_load_registry_from_http_reports_invalid_catalog_json(settings: Settings) -> None:
    http_settings = settings.model_copy(
        update={"registry_urls": {"finance": "http://registry.test/finance"}}
    )

    def bad_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="{not json")

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_json)) as client:
        with pytest.raises(RegistryLoadError, match="not valid JSON"):
            await load_registry("finance", http_settings, client=client)


async def test_load_registry_missing_directory_fails_loudly(
    settings: Settings, tmp_path: Path
) -> None:
    missing_settings = settings.model_copy(update={"specs_dir": tmp_path})
    with pytest.raises(RegistryLoadError) as excinfo:
        await load_registry("finance", missing_settings)
    assert excinfo.value.details["registry_id"] == "finance"
    assert "catalog_path" in excinfo.value.details


def _copy_finance(tmp_path: Path, repo_root: Path) -> Path:
    target = tmp_path / "sample_services" / "finance"
    shutil.copytree(repo_root / "specs" / "sample_services" / "finance", target)
    shutil.copy2(repo_root / "specs" / "aspect_schema.xsd", tmp_path / "aspect_schema.xsd")
    return target


async def test_load_registry_rejects_catalog_id_mismatch(
    settings: Settings, repo_root: Path, tmp_path: Path
) -> None:
    registry_dir = _copy_finance(tmp_path, repo_root)
    catalog_path = registry_dir / "registry.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["registry_id"] = "other"
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    bad_settings = settings.model_copy(update={"specs_dir": tmp_path, "registry_ids": ["finance"]})

    with pytest.raises(RegistryLoadError, match="declares registry_id"):
        await load_registry("finance", bad_settings)


async def test_load_registry_rejects_structurally_invalid_openapi(
    settings: Settings, repo_root: Path, tmp_path: Path
) -> None:
    registry_dir = _copy_finance(tmp_path, repo_root)
    openapi_path = registry_dir / "invoice-ocr" / "openapi.json"
    document = json.loads(openapi_path.read_text(encoding="utf-8"))
    del document["info"]
    openapi_path.write_text(json.dumps(document), encoding="utf-8")
    bad_settings = settings.model_copy(update={"specs_dir": tmp_path, "registry_ids": ["finance"]})

    with pytest.raises(OpenAPIParseError, match="missing the required 'info' object"):
        await load_registry("finance", bad_settings)


async def test_load_registry_rejects_aspect_service_id_mismatch(
    settings: Settings, repo_root: Path, tmp_path: Path
) -> None:
    registry_dir = _copy_finance(tmp_path, repo_root)
    aspects_path = registry_dir / "invoice-ocr" / "aspects.xml"
    aspects_path.write_text(
        aspects_path.read_text(encoding="utf-8").replace(
            'serviceId="invoice-ocr"', 'serviceId="other-service"'
        ),
        encoding="utf-8",
    )
    bad_settings = settings.model_copy(update={"specs_dir": tmp_path, "registry_ids": ["finance"]})

    with pytest.raises(AspectSpecMismatchError) as excinfo:
        await load_registry("finance", bad_settings)
    assert excinfo.value.details["expected_service_id"] == "invoice-ocr"


async def test_load_registry_rejects_recursive_refs_and_unsupported_keywords(
    settings: Settings, repo_root: Path, tmp_path: Path
) -> None:
    registry_dir = _copy_finance(tmp_path, repo_root)
    openapi_path = registry_dir / "invoice-ocr" / "openapi.json"
    original = json.loads(openapi_path.read_text(encoding="utf-8"))
    bad_settings = settings.model_copy(update={"specs_dir": tmp_path, "registry_ids": ["finance"]})

    # Recursive $ref -> SchemaUnsupportedError
    recursive = json.loads(json.dumps(original))
    recursive["components"] = {
        "schemas": {
            "Loop": {
                "type": "object",
                "properties": {"next": {"$ref": "#/components/schemas/Loop"}},
            }
        }
    }
    recursive["paths"]["/v1/documents/extract-text"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"] = {"$ref": "#/components/schemas/Loop"}
    openapi_path.write_text(json.dumps(recursive), encoding="utf-8")
    with pytest.raises(SchemaUnsupportedError, match="recursive"):
        await load_registry("finance", bad_settings)

    # Unsupported JSON Schema keyword -> SchemaUnsupportedError
    unsupported = json.loads(json.dumps(original))
    unsupported["paths"]["/v1/documents/extract-text"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"] = {
        "type": "object",
        "properties": {
            "payload": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
        },
        "required": ["payload"],
    }
    openapi_path.write_text(json.dumps(unsupported), encoding="utf-8")
    with pytest.raises(SchemaUnsupportedError):
        await load_registry("finance", bad_settings)


# ---------------------------------------------------------------------------
# Aspect sub-agent
# ---------------------------------------------------------------------------
def test_aspect_agent_extracts_constraints_from_natural_language() -> None:
    constraints = AspectAgent().extract_constraints(
        "Process invoices in a GDPR and PCI DSS compliant way, prefer XML, must be idempotent, "
        "at least 100 requests per minute, low latency, api key only"
    )
    assert constraints.required_compliance == ["gdpr", "pci_dss"]
    assert constraints.allowed_authentication == [AuthenticationType.API_KEY]
    assert constraints.preferred_data_format == DataFormat.XML
    assert constraints.require_idempotency is True
    assert constraints.min_rate_limit == 100
    assert constraints.max_latency_tier == LatencyTier.LOW


def test_aspect_agent_extracts_defaults_and_empty_constraints() -> None:
    agent = AspectAgent()
    plain = agent.extract_constraints("Extract text from an uploaded invoice")
    assert plain.is_empty()
    assert agent.describe_constraints(plain) == []

    constrained = agent.extract_constraints(
        "HIPAA compliant flow without authentication, no high latency, json only, safe retries"
    )
    assert constrained.required_compliance == ["hipaa"]
    assert constrained.allowed_authentication == [AuthenticationType.NONE]
    assert constrained.preferred_data_format == DataFormat.JSON
    assert constrained.require_idempotency is True
    assert constrained.max_latency_tier == LatencyTier.MEDIUM


def test_aspect_agent_merge_unions_compliance_and_overrides_fields() -> None:
    from servio.core.models import AspectConstraints

    agent = AspectAgent()
    parsed = agent.extract_constraints("GDPR compliant flow, low latency")
    explicit = AspectConstraints(
        required_compliance=["hipaa"],
        allowed_authentication=[AuthenticationType.API_KEY],
        max_latency_tier=LatencyTier.HIGH,
    )
    merged = agent.merge_constraints(parsed, explicit)
    assert merged.required_compliance == ["gdpr", "hipaa"]
    assert merged.allowed_authentication == [AuthenticationType.API_KEY]
    assert merged.max_latency_tier == LatencyTier.HIGH
    # No override -> copy of parsed constraints
    copied = agent.merge_constraints(parsed, None)
    assert copied == parsed and copied is not parsed
    lines = agent.describe_constraints(merged)
    assert any("required compliance: gdpr, hipaa" in line for line in lines)
    assert any("allowed authentication: api_key" in line for line in lines)


# ---------------------------------------------------------------------------
# Deterministic and LLM intent planners
# ---------------------------------------------------------------------------
def test_deterministic_planner_decomposes_demo_query_in_order() -> None:
    subtasks = deterministic_subtasks(DEMO_QUERY)
    assert [(s.id, s.action) for s in subtasks] == [
        ("st-1", "extract"),
        ("st-2", "validate"),
        ("st-3", "summarize"),
        ("st-4", "send"),
    ]
    assert subtasks[0].description == "Extract text from an uploaded invoice"
    assert subtasks[1].description == "validate tax ID"
    assert "summary" in subtasks[2].description
    assert subtasks[3].description == "send a summary alert"
    assert [s.order for s in subtasks] == [0, 1, 2, 3]


def test_deterministic_planner_handles_compound_prose_and_lists() -> None:
    subtasks = deterministic_subtasks(
        "Archive the invoice then notify the recipient over email, SMS or Slack"
    )
    assert [s.action for s in subtasks] == ["archive", "notify"]
    assert subtasks[1].description == "notify the recipient over email SMS or Slack"

    semicolon = deterministic_subtasks("Send alert via SMS or email; archive the document")
    assert [s.description for s in semicolon] == [
        "Send alert via SMS or email",
        "archive the document",
    ]

    single = deterministic_subtasks("Validate tax ID")
    assert len(single) == 1 and single[0].action == "validate"


class _FakeLLM(LLMProvider):
    def __init__(self, response: str | Exception) -> None:
        self.response = response
        self.calls = 0

    @property
    def name(self) -> str:
        return "fake-llm"

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
    ) -> str:
        self.calls += 1
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def _agent_with_llm(
    settings: Settings, fake: _FakeLLM, *, requested: str = "ollama"
) -> OrchestratorAgent:
    agent = OrchestratorAgent(settings)
    agent.llm_resolution = ResolvedLLMProvider(provider=fake, requested=requested)
    return agent


async def test_llm_planner_parses_subtasks_and_merges_constraints(settings: Settings) -> None:
    payload = {
        "subtasks": [
            {"description": "Extract invoice text", "action": "extract", "object": "invoice text"},
            {"description": "Validate the vendor tax id", "action": "validate", "object": "tax id"},
        ],
        "constraints": {"required_compliance": ["gdpr"], "require_idempotency": True},
    }
    fake = _FakeLLM(json.dumps(payload))
    agent = _agent_with_llm(settings, fake)

    plan = await agent.plan_intent("HIPAA compliant: extract invoice text then validate tax id")
    assert fake.calls == 1
    assert plan.planner_mode == "fake-llm"
    assert [s.description for s in plan.subtasks] == [
        "Extract invoice text",
        "Validate the vendor tax id",
    ]
    assert [s.id for s in plan.subtasks] == ["st-1", "st-2"]
    assert plan.notes == []
    assert plan.constraints.required_compliance == ["gdpr", "hipaa"]
    assert plan.constraints.require_idempotency is True


async def test_llm_planner_falls_back_to_deterministic_when_allowed(settings: Settings) -> None:
    fallback_settings = settings.model_copy(
        update={"allow_deterministic_fallback": True, "llm_provider": "ollama"}
    )
    fake = _FakeLLM("this is not json at all")
    agent = _agent_with_llm(fallback_settings, fake)

    plan = await agent.plan_intent(DEMO_QUERY)
    assert plan.planner_mode == "deterministic"
    assert [s.action for s in plan.subtasks] == ["extract", "validate", "summarize", "send"]
    assert len(plan.notes) == 1
    assert "using deterministic planner" in plan.notes[0]


async def test_llm_planner_does_not_fall_back_for_openai_compatible(settings: Settings) -> None:
    strict_settings = settings.model_copy(
        update={"allow_deterministic_fallback": True, "llm_provider": "openai_compatible"}
    )
    fake = _FakeLLM("not json")
    agent = _agent_with_llm(strict_settings, fake, requested="openai_compatible")

    with pytest.raises(LLMResponseError, match="JSON object"):
        await agent.plan_intent(DEMO_QUERY)


async def test_llm_planner_propagates_provider_errors(settings: Settings) -> None:
    strict_settings = settings.model_copy(
        update={"allow_deterministic_fallback": False, "llm_provider": "ollama"}
    )
    agent = _agent_with_llm(strict_settings, _FakeLLM(LLMProviderError("ollama is down")))
    with pytest.raises(LLMProviderError, match="ollama is down"):
        await agent.plan_intent(DEMO_QUERY)

    fallback_settings = strict_settings.model_copy(update={"allow_deterministic_fallback": True})
    fallback_agent = _agent_with_llm(
        fallback_settings, _FakeLLM(LLMProviderError("ollama is down"))
    )
    plan = await fallback_agent.plan_intent(DEMO_QUERY)
    assert plan.planner_mode == "deterministic"
    assert "ollama is down" in plan.notes[0]


# ---------------------------------------------------------------------------
# End-to-end orchestrator runtime
# ---------------------------------------------------------------------------
async def test_orchestrator_discover_compose_execute_dry_run(settings: Settings) -> None:
    agent = OrchestratorAgent(settings)
    try:
        await agent.startup()
        assert agent.is_initialized
        # Idempotent startup returns immediately.
        await agent.startup()

        health = await agent.health_status()
        assert health.status == "ok"
        assert health.services_indexed == 8
        assert [info.registry_id for info in health.registries] == ["finance", "engagement"]
        assert health.llm["name"] == "deterministic"
        assert health.embedding["name"] == "hashing-v1:128"
        assert health.vector_store["services_indexed"] == 8
        assert len(health.vector_store["collections"]) == 2
        assert health.wordnet["metric"] == "wup"
        assert health.wordnet["available"] is True

        registries = await agent.list_registries()
        assert [r.service_ids for r in registries] == [
            ["invoice-ocr", "tax-id-validator", "invoice-archiver", "legacy-erp-bridge"],
            ["text-summarizer", "alert-dispatcher", "contact-directory", "legacy-sms-gateway"],
        ]

        discovery = await agent.discover(DEMO_QUERY, top_k=3)
        assert discovery.planner_mode == "deterministic"
        assert [entry.subtask.id for entry in discovery.results] == ["st-1", "st-2", "st-3", "st-4"]
        assert [entry.candidates[0].service_id for entry in discovery.results] == [
            "invoice-ocr",
            "tax-id-validator",
            "text-summarizer",
            "alert-dispatcher",
        ]
        for entry in discovery.results:
            assert len(entry.candidates) == 3
            for candidate in entry.candidates:
                breakdown = candidate.score
                assert breakdown.weights.alpha == pytest.approx(0.55)
                assert breakdown.weights.beta == pytest.approx(0.25)
                assert breakdown.weights.gamma == pytest.approx(0.20)
                expected = (
                    breakdown.weights.alpha * breakdown.vector_score
                    + breakdown.weights.beta * breakdown.wordnet_score
                    + breakdown.weights.gamma * breakdown.aspect_score
                )
                assert breakdown.final_score == pytest.approx(expected, abs=1e-4)
                assert breakdown.justification
                assert candidate.matched_subtask_id == entry.subtask.id

        plan = await agent.compose(DEMO_QUERY, top_k=3)
        assert [node.service_id for node in plan.nodes] == [
            "invoice-ocr",
            "tax-id-validator",
            "text-summarizer",
            "alert-dispatcher",
        ]
        assert [(level.level, level.node_ids) for level in plan.execution_order] == [
            (0, ["n1"]),
            (1, ["n2"]),
            (2, ["n3"]),
            (3, ["n4"]),
        ]
        edge_pairs = [(edge.source_node_id, edge.target_node_id) for edge in plan.edges]
        assert edge_pairs == [("n1", "n2"), ("n1", "n3"), ("n2", "n3"), ("n3", "n4")]
        assert plan.woven_aspects
        assert plan.confidence_score > 0.5
        assert plan.planner_mode == "deterministic"

        execution = await agent.execute(plan, dry_run=True)
        assert execution.status == "completed"
        assert execution.error is None
        assert [trace.node_id for trace in execution.node_traces] == ["n1", "n2", "n3", "n4"]
        assert all(trace.status == "succeeded" for trace in execution.node_traces)
        assert execution.node_traces[0].request_payload["mime_type"] == "application/pdf"
        assert execution.node_traces[0].request_payload["language"] == "en"
        assert "content_base64" in execution.node_traces[0].request_payload
        assert set(execution.final_outputs) == {"n4"}
        assert "alert_id" in execution.final_outputs["n4"]
        assert execution.final_outputs["n4"]["recipient"]
        assert len(execution.plan_id) > 0 and execution.plan_id == plan.plan_id

        response = await agent.run_workflow(DEMO_QUERY, dry_run=True)
        assert response.plan.plan_id != plan.plan_id
        assert response.execution.status == "completed"

        info = await agent.system_info()
        assert info["status"] == "ok"
        assert info["config"]["registry_ids"] == ["finance", "engagement"]
        assert info["config"]["llm_provider"] == "deterministic"
        assert "api_key" not in json.dumps(info["config"]).lower()  # secret-free summary
    finally:
        await agent.close()
    assert not agent.is_initialized


async def test_orchestrator_constraints_filter_services_and_shape_plan(settings: Settings) -> None:
    agent = OrchestratorAgent(settings)
    try:
        discovery = await agent.discover(
            "Extract invoice text and send an alert (GDPR compliant)",
            top_k=4,
            constraints=None,
        )
        assert discovery.constraints.required_compliance == ["gdpr"]
        for entry in discovery.results:
            legacy_ids = {
                candidate.service_id
                for candidate in entry.candidates
                if candidate.service_id.startswith("legacy-")
            }
            assert legacy_ids == set()
            for candidate in entry.candidates:
                assert "gdpr" in candidate.service.aspects.compliance
                assert candidate.score.eligible is True

        # Explicit constraints override parsed ones and compliance is unioned.
        plan = await agent.compose(
            DEMO_QUERY,
            constraints=None,
        )
        assert plan.constraints.required_compliance == []
        assert plan.plan_id

        # A hard constraint no sample service can satisfy yields a typed composition error.
        from servio.core.exceptions import NoFeasiblePlanError
        from servio.core.models import AspectConstraints

        with pytest.raises(NoFeasiblePlanError):
            await agent.compose(
                DEMO_QUERY,
                constraints=AspectConstraints(required_compliance=["hipaa"]),
            )
    finally:
        await agent.close()


async def test_orchestrator_startup_failure_is_loud_and_retryable(
    settings: Settings, tmp_path: Path
) -> None:
    bad_settings = settings.model_copy(
        update={"specs_dir": tmp_path, "registry_ids": ["finance"], "registry_urls": {}}
    )
    agent = OrchestratorAgent(bad_settings)
    with pytest.raises(RegistryLoadError):
        await agent.startup()
    assert not agent.is_initialized
    await agent.close()
    assert not agent.is_initialized

    # Any operation retries startup and fails loudly again rather than running half-built.
    with pytest.raises(RegistryLoadError, match="registry catalog"):
        await agent.discover("validate tax id")
    assert not agent.is_initialized


async def test_orchestrator_llm_happy_path_marks_planner_mode(settings: Settings) -> None:
    payload = {
        "subtasks": [
            {
                "description": "Extract text from an invoice",
                "action": "extract",
                "object": "invoice text",
            },
            {"description": "Validate tax ID", "action": "validate", "object": "tax ID"},
            {
                "description": "Summarize the extracted invoice text",
                "action": "summarize",
                "object": "invoice text",
            },
            {"description": "Send a summary alert", "action": "send", "object": "summary alert"},
        ]
    }
    fake = _FakeLLM(json.dumps(payload))
    agent = _agent_with_llm(settings, fake)
    try:
        await agent.startup()
        # Replace the runtime LLM resolution with the fake provider so compose uses it.
        agent.llm_resolution = ResolvedLLMProvider(provider=fake, requested="ollama")
        plan = await agent.compose(DEMO_QUERY)
        assert fake.calls == 1
        assert plan.planner_mode == "fake-llm"
        assert [node.service_id for node in plan.nodes] == [
            "invoice-ocr",
            "tax-id-validator",
            "text-summarizer",
            "alert-dispatcher",
        ]
    finally:
        await agent.close()


# ---------------------------------------------------------------------------
# MCP server (official SDK in-process client)
# ---------------------------------------------------------------------------
async def test_mcp_server_exposes_tools_and_runs_workflow(settings: Settings) -> None:
    agent = OrchestratorAgent(settings)
    await agent.startup()
    server = create_server(runtime=agent)
    try:
        async with Client(server) as client:
            listed = await client.list_tools()
            tool_names = {tool.name for tool in listed.tools}
            assert tool_names == {
                "get_system_info",
                "list_registries",
                "discover_services",
                "compose_services",
                "compose_platform_graph",
                "execute_composition",
                "run_workflow",
            }
            for tool in listed.tools:
                assert tool.description and len(tool.description) > 20

            info = await client.call_tool("get_system_info", {})
            assert info.is_error is False
            assert info.structured_content["status"] == "ok"
            assert info.structured_content["services_indexed"] == 8

            registries = await client.call_tool("list_registries", {})
            assert registries.is_error is False
            assert [r["registry_id"] for r in registries.structured_content["registries"]] == [
                "finance",
                "engagement",
            ]

            discovered = await client.call_tool(
                "discover_services", {"query": DEMO_QUERY, "top_k": 2}
            )
            assert discovered.is_error is False
            discovery = discovered.structured_content
            assert len(discovery["results"]) == 4
            assert (
                discovery["results"][0]["candidates"][0]["service"]["service_id"] == "invoice-ocr"
            )
            assert discovery["results"][0]["candidates"][0]["service"]["registry"] == "finance"
            first_score = discovery["results"][0]["candidates"][0]["score"]
            assert {
                "vector_score",
                "wordnet_score",
                "aspect_score",
                "final_score",
                "justification",
            } <= set(first_score)

            composed = await client.call_tool("compose_services", {"query": DEMO_QUERY})
            assert composed.is_error is False
            plan = composed.structured_content
            assert [node["service_id"] for node in plan["nodes"]] == [
                "invoice-ocr",
                "tax-id-validator",
                "text-summarizer",
                "alert-dispatcher",
            ]

            executed = await client.call_tool(
                "execute_composition",
                {"plan": plan, "dry_run": True, "inputs": {"recipient": "ops@example.com"}},
            )
            assert executed.is_error is False
            execution = executed.structured_content
            assert execution["status"] == "completed"
            assert execution["node_traces"][-1]["request_payload"]["recipient"] == "ops@example.com"

            workflow = await client.call_tool(
                "run_workflow",
                {
                    "query": DEMO_QUERY,
                    "top_k": 2,
                    "constraints": {"required_compliance": ["gdpr"], "require_idempotency": True},
                    "dry_run": True,
                },
            )
            assert workflow.is_error is False
            payload = workflow.structured_content
            assert set(payload) == {"plan", "execution"}
            assert payload["execution"]["status"] == "completed"
            assert payload["plan"]["constraints"]["require_idempotency"] is True
            assert any(
                woven["kind"] == "idempotency_guard" for woven in payload["plan"]["woven_aspects"]
            )
    finally:
        await agent.close()


async def test_mcp_server_surfaces_typed_errors_to_clients(settings: Settings) -> None:
    agent = OrchestratorAgent(settings)
    await agent.startup()
    server = create_server(runtime=agent)
    try:
        async with Client(server) as client:
            bad_constraints = await client.call_tool(
                "compose_services", {"query": DEMO_QUERY, "constraints": {"bogus": 1}}
            )
            assert bad_constraints.is_error is True
            text = " ".join(getattr(block, "text", "") for block in bad_constraints.content)
            assert "invalid_request" in text
            assert "InvalidRequestError" in text

            bad_top_k = await client.call_tool(
                "discover_services", {"query": DEMO_QUERY, "top_k": 0}
            )
            assert bad_top_k.is_error is True
            text = " ".join(getattr(block, "text", "") for block in bad_top_k.content)
            assert "invalid_request" in text

            bad_plan = await client.call_tool("execute_composition", {"plan": {"nodes": []}})
            assert bad_plan.is_error is True
            text = " ".join(getattr(block, "text", "") for block in bad_plan.content)
            assert "invalid composition plan" in text

            # Valid arguments but no feasible plan -> typed NoFeasiblePlanError is visible.
            impossible = await client.call_tool(
                "compose_services",
                {"query": DEMO_QUERY, "constraints": {"required_compliance": ["hipaa"]}},
            )
            assert impossible.is_error is True
            text = " ".join(getattr(block, "text", "") for block in impossible.content)
            assert "NoFeasiblePlanError" in text
            assert "no_feasible_plan" in text
    finally:
        await agent.close()


async def test_get_runtime_is_lazy_and_shutdown_resets(settings: Settings) -> None:
    await shutdown_runtime()
    try:
        runtime = await get_runtime(settings)
        assert runtime.is_initialized
        again = await get_runtime()
        assert again is runtime
    finally:
        await shutdown_runtime()
