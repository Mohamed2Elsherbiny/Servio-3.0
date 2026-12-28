"""Mock registry HTTP servers for the sample finance and engagement registries.

Each registry server exposes:

* ``GET /health`` - liveness + service catalog summary.
* ``GET /registry.json`` - the registry catalog (``specs/sample_services/<id>/registry.json``).
* ``GET /{service_id}/openapi.json`` - the service OpenAPI document, with
  ``servers[0].url`` optionally rewritten to ``SERVIO_PUBLIC_URL/services/<service_id>``
  so the orchestrator can reach the registry by its container/host name.
* ``GET /{service_id}/aspects.xml`` - the XSD-validated aspect XML document.
* ``<METHOD> /services/<service_id><operation path>`` - a deterministic simulated
  implementation of every OpenAPI operation. JSON and XML request bodies are parsed,
  coerced to the declared schema types, validated against the request JSON Schema,
  and answered with a schema-valid deterministic payload. XML operations speak
  ``<request>``/``<response>`` documents.

The server is intentionally a faithful frontier: the orchestrator discovers it exactly
like a real registry (catalog -> OpenAPI + aspects), and the executor can call its
service endpoints in real (``dry_run=false``) mode.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from jsonschema import Draft202012Validator
from servio.composition.executor import (
    decode_xml_payload,
    encode_xml_payload,
    generate_mock_payload,
)
from servio.composition.schema_matcher import has_path, read_path, write_path
from servio.core.exceptions import ExecutionError, ServioError
from servio.core.models import EndpointSpec, PlanNode, ServiceRecord
from servio.mcp.sub_agents.registry_agent import parse_openapi_document
from servio.retrieval.aspect_parser import parse_aspect_xml

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger("servio.mock_registry")

_DEFAULT_PORTS: dict[str, int] = {"finance": 8101, "engagement": 8102}


# ---------------------------------------------------------------------------
# Spec helpers
# ---------------------------------------------------------------------------
def _resolve_specs_dir() -> Path:
    """Locate the ``specs`` directory from env, CWD, repo layout or ``/app/specs``."""

    env_dir = os.environ.get("SERVIO_SPECS_DIR", "").strip()
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.extend(
        [
            Path.cwd() / "specs",
            Path(__file__).resolve().parents[2] / "specs",
            Path("/app/specs"),
        ]
    )
    for candidate in candidates:
        if (candidate / "aspect_schema.xsd").is_file():
            return candidate
    if env_dir:
        return Path(env_dir)
    return Path("specs")


def _load_registry_records(
    registry_id: str, specs_dir: Path
) -> tuple[dict[str, Any], list[ServiceRecord]]:
    """Read the catalog and parse every service spec strictly (loud typed failures)."""

    registry_dir = (specs_dir / "sample_services" / registry_id).resolve()
    catalog_path = registry_dir / "registry.json"
    if not catalog_path.is_file():
        raise FileNotFoundError(f"mock registry catalog not found: {catalog_path}")
    catalog: dict[str, Any] = json.loads(catalog_path.read_text(encoding="utf-8"))
    declared_id = catalog.get("registry_id")
    if declared_id != registry_id:
        raise ValueError(
            f"catalog at {catalog_path} declares registry_id={declared_id!r}, expected {registry_id!r}"
        )
    xsd_path = specs_dir / "aspect_schema.xsd"
    records: list[ServiceRecord] = []
    for entry in catalog.get("services", []):
        service_id = str(entry["service_id"])
        openapi_path = (registry_dir / entry["openapi"]).resolve()
        aspects_path = (registry_dir / entry["aspects"]).resolve()
        document = json.loads(openapi_path.read_text(encoding="utf-8"))
        aspects = parse_aspect_xml(
            aspects_path.read_bytes(),
            xsd_path=xsd_path,
            expected_service_id=service_id,
        )
        record = parse_openapi_document(
            document,
            service_id=service_id,
            aspects=aspects,
            registry=registry_id,
            source=str(openapi_path),
            aspects_source=str(aspects_path),
        )
        records.append(record)
    return catalog, records


def _mock_node_for(record: ServiceRecord, endpoint: EndpointSpec) -> PlanNode:
    """Build a synthetic PlanNode so dry-run mock generation can be reused verbatim."""

    return PlanNode(
        id=f"mock-{record.service_id}",
        subtask_id=f"mock-{endpoint.operation_id}",
        service_id=record.service_id,
        name=record.name,
        registry=record.registry,
        base_url=record.base_url,
        operation_id=endpoint.operation_id,
        method=endpoint.method,
        path=endpoint.path,
        description=endpoint.summary,
        aspects=record.aspects,
        input_schema=endpoint.input_schema,
        output_schema=endpoint.output_schema,
        input_fields=endpoint.input_fields,
        output_fields=endpoint.output_fields,
        bindings=[],
        candidate_score=1.0,
        request_content_type=endpoint.request_content_type,
        response_content_type=endpoint.response_content_type,
    )


# ---------------------------------------------------------------------------
# Request coercion / validation
# ---------------------------------------------------------------------------
def _coerce_value(value: Any, field_type: str) -> Any:
    """Coerce XML string scalars to their declared JSON types (JSON already typed)."""

    if field_type == "string":
        return value if isinstance(value, str) else ("" if value is None else str(value))
    if field_type == "integer":
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            text = value.strip()
            try:
                return int(text)
            except ValueError:
                return value
        return value
    if field_type == "number":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, str):
            text = value.strip()
            try:
                return float(text)
            except ValueError:
                return value
        return value
    if field_type == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "1", "yes"}:
                return True
            if lowered in {"false", "0", "no"}:
                return False
        return value
    return value


def _prepare_payload(
    raw: Any,
    *,
    records_fields: list[Any],
    is_xml: bool,
) -> dict[str, Any]:
    """Apply schema defaults and XML type coercion for an incoming request body."""

    if not isinstance(raw, dict):
        raise ValueError("request body must decode to a JSON object")
    payload: dict[str, Any] = json.loads(json.dumps(raw))  # deep copy, JSON-compatible
    for field in records_fields:
        if has_path(payload, field.path):
            if is_xml:
                value = read_path(payload, field.path)
                write_path(payload, field.path, _coerce_value(value, field.type))
        elif field.has_default:
            write_path(payload, field.path, field.default)
    return payload


def _validation_errors(schema: Mapping[str, Any], payload: Mapping[str, Any]) -> list[str]:
    validator = Draft202012Validator(dict(schema))
    errors: list[str] = []
    for error in sorted(validator.iter_errors(payload), key=lambda item: list(item.absolute_path)):
        location = ".".join(str(part) for part in error.absolute_path) or "$"
        errors.append(f"{location}: {error.message}")
    return errors


def _error_response(
    status_code: int, code: str, message: str, *, details: dict[str, Any] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": code, "message": message, "details": details or {}},
    )


def _make_operation_handler(record: ServiceRecord, endpoint: EndpointSpec, node: PlanNode):
    """Create the FastAPI handler simulating one OpenAPI operation."""

    is_xml_request = "xml" in endpoint.request_content_type.lower()
    is_xml_response = "xml" in endpoint.response_content_type.lower()

    async def handler(request: Request) -> Response:
        body = await request.body()
        if is_xml_request:
            if not body.strip():
                return _error_response(400, "invalid_request", "XML request body is empty")
            try:
                decoded: Any = decode_xml_payload(body)
            except ExecutionError as exc:
                return _error_response(400, "invalid_xml", str(exc))
        else:
            if not body.strip():
                decoded = {}
            else:
                try:
                    decoded = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    return _error_response(
                        400, "invalid_json", f"request body is not valid JSON: {exc}"
                    )

        try:
            payload = _prepare_payload(
                decoded, records_fields=endpoint.input_fields, is_xml=is_xml_request
            )
        except (TypeError, ValueError) as exc:
            return _error_response(422, "invalid_request", str(exc))

        errors = _validation_errors(endpoint.input_schema, payload)
        if errors:
            return _error_response(
                422,
                "invalid_request",
                f"request to {record.service_id}.{endpoint.operation_id} does not match its input schema",
                details={"errors": errors},
            )

        response_payload = generate_mock_payload(node, payload)
        output_errors = _validation_errors(endpoint.output_schema, response_payload)
        if (
            output_errors
        ):  # pragma: no cover - deterministic mock generator should stay schema-valid
            return _error_response(
                500,
                "mock_output_invalid",
                f"mock response for {record.service_id}.{endpoint.operation_id} violates its output schema",
                details={"errors": output_errors},
            )

        if is_xml_response:
            return Response(
                content=encode_xml_payload(response_payload, root_tag="response"),
                media_type=endpoint.response_content_type or "application/xml",
            )
        return JSONResponse(
            content=response_payload,
            media_type=endpoint.response_content_type or "application/json",
        )

    handler.__name__ = f"{record.service_id.replace('-', '_')}_{endpoint.operation_id}"
    handler.__doc__ = f"Simulated implementation of {record.service_id}.{endpoint.operation_id}: {endpoint.summary}"
    return handler


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------
def create_app(
    registry_id: str | None = None,
    *,
    specs_dir: Path | str | None = None,
    public_url: str | None = None,
) -> FastAPI:
    """Create a mock registry app for ``finance`` or ``engagement``.

    Args:
        registry_id: Registry directory name. Defaults to ``SERVIO_REGISTRY_ID`` (or finance).
        specs_dir: Directory containing ``aspect_schema.xsd`` and ``sample_services/``.
        public_url: Optional base URL used to rewrite served OpenAPI ``servers[0].url``
            values (e.g. ``http://registry-finance:8101`` inside Docker Compose).
    """

    resolved_registry = (
        registry_id or os.environ.get("SERVIO_REGISTRY_ID", "finance").strip() or "finance"
    )
    resolved_specs = Path(specs_dir) if specs_dir is not None else _resolve_specs_dir()
    resolved_public = (
        (public_url if public_url is not None else os.environ.get("SERVIO_PUBLIC_URL", ""))
        .strip()
        .rstrip("/")
    )

    catalog, records = _load_registry_records(resolved_registry, resolved_specs)
    registry_dir = (resolved_specs / "sample_services" / resolved_registry).resolve()
    openapi_documents: dict[str, dict[str, Any]] = {}
    aspects_documents: dict[str, str] = {}
    for entry in catalog.get("services", []):
        service_id = str(entry["service_id"])
        document = json.loads((registry_dir / entry["openapi"]).read_text(encoding="utf-8"))
        if resolved_public:
            servers = document.get("servers")
            if isinstance(servers, list) and servers and isinstance(servers[0], dict):
                servers[0]["url"] = f"{resolved_public}/services/{service_id}"
        openapi_documents[service_id] = document
        aspects_documents[service_id] = (registry_dir / entry["aspects"]).read_text(
            encoding="utf-8"
        )

    app = FastAPI(
        title=f"Servio Mock Registry - {catalog.get('display_name', resolved_registry)}",
        version="2.0.0",
        description=(
            "Deterministic mock registry serving the catalog, OpenAPI + aspect specs and simulated "
            "service endpoints for discovery, composition and dry-run/real execution demos."
        ),
    )
    app.state.registry_id = resolved_registry
    app.state.specs_dir = resolved_specs
    app.state.public_url = resolved_public
    app.state.records = records
    app.state.catalog = catalog

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, Any]:
        """Liveness plus the list of simulated services."""

        return {
            "status": "ok",
            "registry_id": resolved_registry,
            "services": [record.service_id for record in records],
        }

    @app.get("/registry.json", tags=["specs"])
    async def registry_catalog() -> JSONResponse:
        """Return the registry catalog JSON."""

        return JSONResponse(content=catalog)

    @app.get("/{service_id}/openapi.json", tags=["specs"])
    async def service_openapi(service_id: str) -> JSONResponse:
        """Return one service's OpenAPI document (server URL rewritten when configured)."""

        document = openapi_documents.get(service_id)
        if document is None:
            return _error_response(
                404, "not_found", f"service '{service_id}' is not in registry '{resolved_registry}'"
            )
        return JSONResponse(content=document)

    @app.get("/{service_id}/aspects.xml", tags=["specs"])
    async def service_aspects(service_id: str) -> Response:
        """Return one service's XSD-validated aspect XML document."""

        document = aspects_documents.get(service_id)
        if document is None:
            return _error_response(
                404, "not_found", f"service '{service_id}' is not in registry '{resolved_registry}'"
            )
        return PlainTextResponse(content=document, media_type="application/xml")

    for record in records:
        for endpoint in record.endpoints:
            node = _mock_node_for(record, endpoint)
            full_path = f"/services/{record.service_id}{endpoint.path}"
            app.add_api_route(
                full_path,
                _make_operation_handler(record, endpoint, node),
                methods=[endpoint.method],
                name=f"{record.service_id}:{endpoint.operation_id}",
                tags=["services"],
                summary=f"{record.name} - {endpoint.summary}",
            )

    @app.exception_handler(ServioError)
    async def _handle_servio_error(_: Request, exc: ServioError) -> JSONResponse:
        return _error_response(exc.http_status, exc.code, exc.message, details=exc.details)

    logger.info(
        "mock registry '%s' ready with %d services (%d operations)",
        resolved_registry,
        len(records),
        sum(len(record.endpoints) for record in records),
    )
    return app


app = create_app()


def main() -> None:
    """Console entry point for ``servio-registry`` (uvicorn)."""

    registry_id = os.environ.get("SERVIO_REGISTRY_ID", "finance").strip() or "finance"
    host = os.environ.get("SERVIO_REGISTRY_HOST", "0.0.0.0").strip() or "0.0.0.0"
    raw_port = os.environ.get("SERVIO_REGISTRY_PORT", "").strip()
    if raw_port:
        port = int(raw_port)
    else:
        port = _DEFAULT_PORTS.get(registry_id, 8100)
    log_level = os.environ.get("SERVIO_LOG_LEVEL", "INFO").lower()
    logging.basicConfig(
        level=getattr(logging, log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    server_app = create_app(registry_id)
    logger.info("starting mock registry '%s' on %s:%s", registry_id, host, port)
    uvicorn.run(server_app, host=host, port=port, log_level=log_level)


if __name__ == "__main__":  # pragma: no cover
    main()
