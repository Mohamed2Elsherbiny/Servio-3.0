"""Tests for Phase 5: FastAPI endpoints, mock registries and real-mode execution."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import SecretStr
from servio.api.main import create_app as create_api_app
from servio.composition.executor import PlanExecutor, decode_xml_payload, encode_xml_payload
from servio.mcp.orchestrator_agent import OrchestratorAgent
from servio.mcp.sub_agents.registry_agent import load_registry
from servio.mock_registries.app import create_app as create_registry_app

if TYPE_CHECKING:
    from pathlib import Path

    from servio.core.config import Settings

DEMO_QUERY = "Extract text from an uploaded invoice, validate tax ID, and send a summary alert"


class _PortDispatchTransport(httpx.AsyncBaseTransport):
    """Route executor HTTP calls by port to in-process ASGI mock registries."""

    def __init__(self, transports: dict[int, httpx.AsyncBaseTransport]) -> None:
        self._transports = transports

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        transport = self._transports.get(request.url.port)
        if transport is None:
            raise httpx.ConnectError(
                f"no mock registry listening on port {request.url.port}", request=request
            )
        return await transport.handle_async_request(request)


async def _compose_demo_plan(settings: Settings, query: str = DEMO_QUERY) -> dict[str, Any]:
    agent = OrchestratorAgent(settings)
    try:
        plan = await agent.compose(query)
        return plan.model_dump(mode="json")
    finally:
        await agent.close()


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------
async def test_api_health_discover_compose_execute_roundtrip(settings: Settings) -> None:
    app = create_api_app(settings)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://servio.test") as client:
            health = await client.get("/v1/health")
            assert health.status_code == 200
            body = health.json()
            assert body["status"] == "ok"
            assert body["app"] == "Servio"
            assert body["version"] == "3.0.0"
            assert body["services_indexed"] == 8
            assert [r["registry_id"] for r in body["registries"]] == ["finance", "engagement"]
            assert body["llm"]["name"] == "deterministic"
            assert body["embedding"]["name"] == "hashing-v1:128"
            assert body["vector_store"]["services_indexed"] == 8
            assert body["wordnet"]["available"] is True

            discover = await client.post("/v1/discover", json={"query": DEMO_QUERY, "top_k": 2})
            assert discover.status_code == 200
            discovered = discover.json()
            assert discovered["query"] == DEMO_QUERY
            assert discovered["planner_mode"] == "deterministic"
            assert len(discovered["results"]) == 4
            first = discovered["results"][0]
            assert first["subtask"]["id"] == "st-1"
            assert [c["service"]["service_id"] for c in first["candidates"]] == [
                "invoice-ocr",
                "text-summarizer",
            ]
            breakdown = first["candidates"][0]["score"]
            assert breakdown["weights"] == {"alpha": 0.55, "beta": 0.25, "gamma": 0.2}
            assert 0.0 <= breakdown["vector_score"] <= 1.0
            assert 0.0 <= breakdown["wordnet_score"] <= 1.0
            assert breakdown["aspect_score"] == 1.0
            assert breakdown["eligible"] is True
            assert breakdown["justification"]

            compose = await client.post("/v1/compose", json={"query": DEMO_QUERY, "top_k": 3})
            assert compose.status_code == 200
            plan = compose.json()
            assert plan["query"] == DEMO_QUERY
            assert [node["service_id"] for node in plan["nodes"]] == [
                "invoice-ocr",
                "tax-id-validator",
                "text-summarizer",
                "alert-dispatcher",
            ]
            assert [(level["level"], level["node_ids"]) for level in plan["execution_order"]] == [
                (0, ["n1"]),
                (1, ["n2"]),
                (2, ["n3"]),
                (3, ["n4"]),
            ]
            assert len(plan["edges"]) == 4
            assert plan["woven_aspects"]
            assert {
                "plan_id",
                "nodes",
                "edges",
                "woven_aspects",
                "execution_order",
                "unmet_constraints",
                "confidence_score",
            } <= set(plan)

            execute = await client.post(
                "/v1/execute",
                json={
                    "plan": plan,
                    "inputs": {"recipient": "ops@example.com"},
                    "dry_run": True,
                },
            )
            assert execute.status_code == 200
            outcome = execute.json()
            assert set(outcome) == {"plan", "execution"}
            assert outcome["plan"]["plan_id"] == plan["plan_id"]
            execution = outcome["execution"]
            assert execution["status"] == "completed"
            assert execution["error"] is None
            assert execution["dry_run"] is True
            assert [trace["node_id"] for trace in execution["node_traces"]] == [
                "n1",
                "n2",
                "n3",
                "n4",
            ]
            assert all(trace["status"] == "succeeded" for trace in execution["node_traces"])
            assert execution["node_traces"][3]["request_payload"]["recipient"] == "ops@example.com"
            assert set(execution["final_outputs"]) == {"n4"}

            # /execute also accepts a query and composes + executes in one call.
            from_query = await client.post(
                "/v1/execute",
                json={"query": DEMO_QUERY, "top_k": 2, "dry_run": True},
            )
            assert from_query.status_code == 200
            combined = from_query.json()
            assert combined["plan"]["plan_id"] != plan["plan_id"]
            assert combined["execution"]["status"] == "completed"
            assert len(combined["execution"]["node_traces"]) == 4
    finally:
        await app.state.runtime.close()


async def test_api_lifespan_initializes_and_closes_owned_runtime(settings: Settings) -> None:
    app = create_api_app(settings)
    runtime: OrchestratorAgent = app.state.runtime
    assert app.state.owns_runtime is True
    assert runtime.is_initialized is False
    async with app.router.lifespan_context(app):
        assert runtime.is_initialized is True
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://servio.test") as client:
            response = await client.get("/v1/health")
            assert response.status_code == 200
    assert runtime.is_initialized is False


async def test_api_rejects_invalid_bodies_and_typed_failures(settings: Settings) -> None:
    app = create_api_app(settings)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://servio.test") as client:
            missing_query = await client.post("/v1/discover", json={})
            assert missing_query.status_code == 422
            payload = missing_query.json()
            assert payload["error"] == "invalid_request"
            assert payload["error_type"] == "RequestValidationError"
            assert payload["details"]["errors"]

            short_query = await client.post("/v1/discover", json={"query": "x"})
            assert short_query.status_code == 422
            assert short_query.json()["error"] == "invalid_request"

            bad_constraint = await client.post(
                "/v1/compose", json={"query": DEMO_QUERY, "constraints": {"bogus": 1}}
            )
            assert bad_constraint.status_code == 422
            assert bad_constraint.json()["error"] == "invalid_request"

            neither = await client.post("/v1/execute", json={"dry_run": True})
            assert neither.status_code == 422
            assert neither.json()["error"] == "invalid_request"

            both = await client.post(
                "/v1/execute",
                json={
                    "query": DEMO_QUERY,
                    "plan": {
                        "plan_id": "p",
                        "query": "q",
                        "nodes": [],
                        "execution_order": [],
                        "confidence_score": 0.1,
                    },
                },
            )
            assert both.status_code == 422
            assert both.json()["error"] == "invalid_request"

            no_plan = await client.post(
                "/v1/compose",
                json={"query": DEMO_QUERY, "constraints": {"required_compliance": ["hipaa"]}},
            )
            assert no_plan.status_code == 422
            error = no_plan.json()
            assert error["error"] == "no_feasible_plan"
            assert error["error_type"] == "NoFeasiblePlanError"
            assert (
                error["details"]["subtasks_without_candidates"]
                or error["details"].get("rejections") is not None
            )

            # Real execution without credentials fails loudly with typed detail.
            plan = (await client.post("/v1/compose", json={"query": DEMO_QUERY, "top_k": 3})).json()
            no_creds = await client.post(
                "/v1/execute",
                json={
                    "plan": plan,
                    "dry_run": False,
                    "inputs": {"content_base64": "aGVsbG8=", "recipient": "ops@example.com"},
                },
            )
            assert no_creds.status_code == 422
            cred_error = no_creds.json()
            assert cred_error["error"] == "missing_credential"
            assert cred_error["error_type"] == "MissingCredentialError"
            assert "SERVIO_AUTH_API_KEY" in cred_error["message"]

            # Structurally invalid JSON Schema passes shape validation but fails executor checks.
            broken = json.loads(json.dumps(plan))
            broken["nodes"][0]["input_schema"] = {"type": "not-a-json-type"}
            invalid_plan = await client.post("/v1/execute", json={"plan": broken, "dry_run": True})
            assert invalid_plan.status_code == 422
            assert invalid_plan.json()["error"] == "plan_validation_error"
            assert invalid_plan.json()["error_type"] == "PlanValidationError"
            assert "not a valid JSON Schema" in invalid_plan.json()["message"]
    finally:
        await app.state.runtime.close()


async def test_api_execute_real_missing_inputs_is_typed(settings: Settings) -> None:
    real_settings = settings.model_copy(
        update={
            "auth_api_key": SecretStr("test-api-key"),
            "auth_oauth2_token": SecretStr("test-oauth-token"),
            "auth_jwt_token": SecretStr("test-jwt-token"),
        }
    )
    app = create_api_app(real_settings)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://servio.test") as client:
            plan = (await client.post("/v1/compose", json={"query": DEMO_QUERY})).json()
            response = await client.post(
                "/v1/execute", json={"plan": plan, "dry_run": False, "inputs": {}}
            )
            assert response.status_code == 422
            payload = response.json()
            assert payload["error"] == "execution_input_error"
            assert payload["error_type"] == "ExecutionInputError"
            assert "content_base64" in payload["message"]
            assert payload["details"]["missing_inputs"]
    finally:
        await app.state.runtime.close()


# ---------------------------------------------------------------------------
# Mock registries
# ---------------------------------------------------------------------------
async def test_mock_registry_serves_catalog_specs_and_health(repo_root: Path) -> None:
    finance = create_registry_app(
        "finance", specs_dir=repo_root / "specs", public_url="http://registry-finance:8101"
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=finance), base_url="http://registry-finance:8101"
    ) as client:
        health = (await client.get("/health")).json()
        assert health == {
            "status": "ok",
            "registry_id": "finance",
            "services": [
                "invoice-ocr",
                "tax-id-validator",
                "invoice-archiver",
                "legacy-erp-bridge",
            ],
        }

        catalog_response = await client.get("/registry.json")
        assert catalog_response.status_code == 200
        catalog = catalog_response.json()
        assert catalog["registry_id"] == "finance"
        assert len(catalog["services"]) == 4
        entry = catalog["services"][0]
        assert entry["openapi"] == "invoice-ocr/openapi.json"

        openapi_response = await client.get(f"/{entry['openapi']}")
        assert openapi_response.status_code == 200
        openapi = openapi_response.json()
        assert openapi["servers"][0]["url"] == "http://registry-finance:8101/services/invoice-ocr"
        assert "x-servio-registry" in openapi["info"]

        aspects_response = await client.get(f"/{entry['aspects']}")
        assert aspects_response.status_code == 200
        assert aspects_response.headers["content-type"].startswith("application/xml")
        assert 'serviceId="invoice-ocr"' in aspects_response.text

        missing = await client.get("/unknown-service/openapi.json")
        assert missing.status_code == 404
        assert missing.json()["error"] == "not_found"


async def test_registry_loader_consumes_mock_registry_over_http(
    settings: Settings, repo_root: Path
) -> None:
    finance_app = create_registry_app(
        "finance", specs_dir=repo_root / "specs", public_url="http://registry-finance:8101"
    )
    http_settings = settings.model_copy(
        update={
            "registry_ids": ["finance"],
            "registry_urls": {"finance": "http://registry-finance:8101"},
        }
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=finance_app), base_url="http://registry-finance:8101"
    ) as client:
        registry = await load_registry("finance", http_settings, client=client)

    assert registry.source == "http://registry-finance:8101"
    assert [record.service_id for record in registry.services] == [
        "invoice-ocr",
        "tax-id-validator",
        "invoice-archiver",
        "legacy-erp-bridge",
    ]
    ocr = registry.services[0]
    assert ocr.base_url == "http://registry-finance:8101/services/invoice-ocr"
    assert ocr.registry == "finance"
    assert ocr.endpoints[0].operation_id == "extractInvoiceText"


async def test_mock_registry_simulates_json_and_xml_services(repo_root: Path) -> None:
    finance = create_registry_app("finance", specs_dir=repo_root / "specs")
    engagement = create_registry_app("engagement", specs_dir=repo_root / "specs")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=finance), base_url="http://localhost:8101"
    ) as client:
        ocr = await client.post(
            "/services/invoice-ocr/v1/documents/extract-text",
            json={"content_base64": "aGVsbG8=", "mime_type": "application/pdf"},
        )
        assert ocr.status_code == 200
        ocr_payload = ocr.json()
        assert ocr_payload["language"] == "en"
        assert ocr_payload["confidence"] == 0.97
        assert ocr_payload["text"].startswith("Dry-run text")
        assert ocr_payload["extracted_fields"]["tax_id"].startswith("TAX-")

        invalid_ocr = await client.post(
            "/services/invoice-ocr/v1/documents/extract-text", json={"mime_type": "application/pdf"}
        )
        assert invalid_ocr.status_code == 422
        assert invalid_ocr.json()["error"] == "invalid_request"
        assert "content_base64" in " ".join(invalid_ocr.json()["details"]["errors"])

        bad_json = await client.post(
            "/services/invoice-ocr/v1/documents/extract-text",
            content=b"{not json",
            headers={"content-type": "application/json"},
        )
        assert bad_json.status_code == 400
        assert bad_json.json()["error"] == "invalid_json"

        tax = await client.post(
            "/services/tax-id-validator/v1/tax-ids/verify", json={"tax_id": "TAX-42"}
        )
        assert tax.status_code == 200
        tax_payload = tax.json()
        assert tax_payload["tax_id"] == "TAX-42"
        assert tax_payload["valid"] is True
        assert tax_payload["country_code"] == "DE"

        archived = await client.put(
            "/services/invoice-archiver/v1/archive/documents",
            json={"document_id": "doc-1", "text": "hello"},
        )
        assert archived.status_code == 200
        assert archived.json()["document_id"] == "doc-1"
        assert archived.json()["retention_until"]

        erp_request = encode_xml_payload(
            {
                "invoice_number": "INV-42",
                "tax_id": "TAX-42",
                "total_amount": 1250.5,
                "currency": "EUR",
                "summary": "demo entry",
            }
        )
        erp = await client.post(
            "/services/legacy-erp-bridge/erp/ledger/entries",
            content=erp_request,
            headers={"content-type": "application/xml"},
        )
        assert erp.status_code == 200
        assert erp.headers["content-type"].startswith("application/xml")
        decoded_erp = decode_xml_payload(erp.content)
        assert decoded_erp["entry_id"].startswith("dryrun-entry-id")
        assert decoded_erp["status"].startswith("Dry-run status")
        assert decoded_erp["posted_at"].endswith("Z")

        bad_xml = await client.post(
            "/services/legacy-erp-bridge/erp/ledger/entries",
            content=b"<request><invoice_number>INV-1</invoice_number></request>",
            headers={"content-type": "application/xml"},
        )
        assert bad_xml.status_code == 422
        assert bad_xml.json()["error"] == "invalid_request"

        malformed_xml = await client.post(
            "/services/legacy-erp-bridge/erp/ledger/entries",
            content=b"<request><unclosed></request>",
            headers={"content-type": "application/xml"},
        )
        assert malformed_xml.status_code == 400
        assert malformed_xml.json()["error"] == "invalid_xml"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=engagement), base_url="http://localhost:8102"
    ) as client:
        alert = await client.post(
            "/services/alert-dispatcher/v1/notifications/dispatch",
            json={"recipient": "ops@example.com", "message": "Invoice processed"},
        )
        assert alert.status_code == 200
        alert_payload = alert.json()
        assert alert_payload["recipient"] == "ops@example.com"
        assert alert_payload["channel"] == "email"
        assert alert_payload["status"]

        summary = await client.post(
            "/services/text-summarizer/v1/briefs/condense",
            json={"text": "A very long invoice description" * 20},
        )
        assert summary.status_code == 200
        summary_payload = summary.json()
        assert summary_payload["summary"]
        assert summary_payload["word_count"] == 12

        contact = await client.post(
            "/services/contact-directory/v1/contacts/lookup", json={"email": "ops@example.com"}
        )
        assert contact.status_code == 200
        assert contact.json()["email"] == "ops@example.com"

        sms_request = encode_xml_payload({"phone_number": "+15550109999", "message": "Alert"})
        sms = await client.post(
            "/services/legacy-sms-gateway/gateway/sms/send",
            content=sms_request,
            headers={"content-type": "application/xml"},
        )
        assert sms.status_code == 200
        assert sms.headers["content-type"].startswith("application/xml")
        decoded_sms = decode_xml_payload(sms.content)
        assert decoded_sms["message_id"].startswith("dryrun-message-id")


async def test_real_execution_against_mock_registries_end_to_end(
    settings: Settings, repo_root: Path
) -> None:
    finance_app = create_registry_app("finance", specs_dir=repo_root / "specs")
    engagement_app = create_registry_app("engagement", specs_dir=repo_root / "specs")
    real_settings = settings.model_copy(
        update={
            "auth_api_key": SecretStr("test-api-key"),
            "auth_oauth2_token": SecretStr("test-oauth-token"),
            "auth_jwt_token": SecretStr("test-jwt-token"),
        }
    )
    transport = _PortDispatchTransport(
        {
            8101: httpx.ASGITransport(app=finance_app),
            8102: httpx.ASGITransport(app=engagement_app),
        }
    )

    # JSON demo workflow: 4 nodes, all called over real HTTP through the executor.
    agent = OrchestratorAgent(settings)
    try:
        plan = await agent.compose(DEMO_QUERY)
    finally:
        await agent.close()
    executor = PlanExecutor(real_settings, transport=transport)
    execution = await executor.execute(
        plan,
        inputs={"content_base64": "aGVsbG8=", "recipient": "ops@example.com"},
        dry_run=False,
    )
    assert execution.status == "completed", execution.error
    assert [trace.node_id for trace in execution.node_traces] == ["n1", "n2", "n3", "n4"]
    assert all(
        trace.status == "succeeded" and trace.http_status == 200 for trace in execution.node_traces
    )
    assert all(trace.dry_run is False for trace in execution.node_traces)
    assert (
        execution.node_traces[0].response_payload["extracted_fields"]["tax_id"].startswith("TAX-")
    )
    assert execution.node_traces[1].response_payload["valid"] is True
    assert execution.node_traces[2].request_payload["tax_valid"] is True
    assert execution.node_traces[3].request_payload["recipient"] == "ops@example.com"
    assert (
        execution.node_traces[3].request_payload["message"]
        == (execution.node_traces[2].response_payload["summary"])
    )
    assert execution.final_outputs["n4"]["alert_id"].startswith("dryrun-alert-id")

    # XML legacy workflow: format is XML end-to-end, request XML decoded and coerced
    # (total_amount becomes a number), response XML decoded and schema-validated.
    agent = OrchestratorAgent(settings)
    try:
        xml_plan = await agent.compose("Post a ledger entry to the legacy ERP bridge using XML")
    finally:
        await agent.close()
    assert [node.service_id for node in xml_plan.nodes] == ["legacy-erp-bridge"]
    xml_execution = await executor.execute(
        xml_plan,
        inputs={"invoice_number": "INV-42", "tax_id": "TAX-42", "total_amount": 1250.5},
        dry_run=False,
    )
    assert xml_execution.status == "completed", xml_execution.error
    trace = xml_execution.node_traces[0]
    assert trace.status == "succeeded" and trace.http_status == 200
    assert trace.request_payload == {
        "invoice_number": "INV-42",
        "tax_id": "TAX-42",
        "total_amount": 1250.5,
        "currency": "EUR",
    }
    assert trace.response_payload["entry_id"].startswith("dryrun-entry-id")
    assert trace.response_payload["posted_at"].endswith("Z")
