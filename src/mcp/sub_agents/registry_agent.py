"""Registry sub-agent: loads disjoint service registries and indexes/searches them.

A registry is an isolated catalog (``registry.json``) that references one OpenAPI
document and one XSD-validated aspect XML document per service. Catalogs can be loaded
from disk (``specs/sample_services/<registry_id>/``) or over HTTP when
``SERVIO_REGISTRY_URLS`` maps a registry id to a base URL. Every spec is parsed strictly:

* OpenAPI structural problems raise :class:`OpenAPIParseError`.
* JSON Schema problems raise :class:`SchemaValidationError` / :class:`SchemaUnsupportedError`.
* Aspect XML problems raise the typed aspect exceptions from ``aspect_parser``.
* Unreachable/invalid catalogs raise :class:`RegistryLoadError`.

Each registry owns its own Qdrant collection. Searches query every disjoint registry
collection and fuse the resulting vector scores through one :class:`HybridRanker`, so
services in different registries compete in a single ranked candidate list.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from servio.aspects.models import (
    CapabilityModel,
    CompatibilityAspect,
    FunctionalAspect,
    GovernanceAspect,
    OperationalAspect,
    build_documented_evidence,
)
from servio.composition.schema_matcher import flatten_schema_fields
from servio.core.exceptions import (
    AspectSpecMismatchError,
    OpenAPIParseError,
    RegistryLoadError,
    SchemaUnsupportedError,
)
from servio.core.models import (
    AspectConstraints,
    AspectSpec,
    DataFormat,
    EndpointSpec,
    RegistryInfo,
    ScoredCandidate,
    ServiceRecord,
)
from servio.retrieval.aspect_parser import load_aspect_spec, parse_aspect_xml
from servio.retrieval.hybrid_ranker import HybridRanker
from servio.retrieval.vector_store import (
    MultiRegistryVectorIndex,
    QdrantVectorStore,
    build_service_search_text,
)

if TYPE_CHECKING:
    from servio.core.config import Settings
    from servio.core.contracts import RejectionRecord
    from servio.core.llm_adapter import EmbeddingProvider
    from servio.retrieval.wordnet_scorer import WordNetScorer

_HTTP_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch"})
_EMPTY_REQUEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}


@dataclass
class LoadedRegistry:
    """One fully parsed disjoint registry catalog."""

    registry_id: str
    display_name: str
    description: str
    source: str
    services: list[ServiceRecord] = field(default_factory=list)


# ---------------------------------------------------------------------------
# JSON Schema / OpenAPI reference resolution
# ---------------------------------------------------------------------------
def _resolve_json_pointer(document: Any, ref: str) -> Any:
    """Resolve a local ``#/...`` JSON Pointer inside *document*."""

    if not isinstance(ref, str) or not ref.startswith("#"):
        raise SchemaUnsupportedError(
            f"only local JSON pointer references are supported (got {ref!r})"
        )
    pointer = ref[1:]
    if pointer in ("", "/"):
        return document
    if not pointer.startswith("/"):
        raise SchemaUnsupportedError(f"malformed JSON pointer reference {ref!r}")
    current: Any = document
    for raw_token in pointer.lstrip("/").split("/"):
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.isdigit() and int(token) < len(current):
            current = current[int(token)]
        else:
            raise SchemaUnsupportedError(f"unresolvable JSON pointer reference {ref!r}")
    return current


def _inline_schema_refs(
    node: Any,
    document: Mapping[str, Any],
    *,
    stack: frozenset[str] = frozenset(),
    context: str = "schema",
) -> Any:
    """Return a deep copy of *node* with local ``$ref`` objects inlined.

    Inlining happens before deterministic schema flattening so referenced component
    schemas are handled exactly like inline schemas. Recursive references are rejected
    with :class:`SchemaUnsupportedError` because Servio only composes finite DAGs.
    """

    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            if not isinstance(ref, str):
                raise SchemaUnsupportedError(f"{context}: $ref must be a string")
            if ref in stack:
                raise SchemaUnsupportedError(f"{context}: recursive $ref {ref!r} is not supported")
            target = _resolve_json_pointer(document, ref)
            inlined = _inline_schema_refs(target, document, stack=stack | {ref}, context=context)
            siblings = {key: value for key, value in node.items() if key != "$ref"}
            if siblings:
                if not isinstance(inlined, dict):
                    raise SchemaUnsupportedError(
                        f"{context}: $ref {ref!r} with siblings does not resolve to an object"
                    )
                merged = dict(inlined)
                for key, value in siblings.items():
                    merged[key] = _inline_schema_refs(
                        value, document, stack=stack | {ref}, context=context
                    )
                return merged
            return inlined
        return {
            key: _inline_schema_refs(value, document, stack=stack, context=context)
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_inline_schema_refs(item, document, stack=stack, context=context) for item in node]
    return node


def _format_matches(data_format: DataFormat, media_type: str) -> bool:
    lowered = media_type.lower()
    if data_format == DataFormat.JSON:
        return "json" in lowered
    if data_format == DataFormat.XML:
        return "xml" in lowered
    if data_format == DataFormat.PROTOBUF:
        return "protobuf" in lowered or "proto" in lowered
    return False


def _select_content(
    content: Any,
    *,
    data_format: DataFormat,
    operation_id: str,
    direction: str,
    source: str,
) -> tuple[str, dict[str, Any]]:
    """Pick the media object matching the aspect data format, failing loudly if absent."""

    if not isinstance(content, dict) or not content:
        raise OpenAPIParseError(
            f"{source}: operation '{operation_id}' {direction} does not declare any media content",
            details={"operation_id": operation_id, "direction": direction},
        )
    for media_type, media in content.items():
        if isinstance(media_type, str) and _format_matches(data_format, media_type):
            if not isinstance(media, dict) or not isinstance(media.get("schema"), dict):
                raise OpenAPIParseError(
                    f"{source}: operation '{operation_id}' {direction} media type '{media_type}' "
                    "must contain an inline JSON Schema object under 'schema'",
                    details={
                        "operation_id": operation_id,
                        "media_type": media_type,
                        "direction": direction,
                    },
                )
            return media_type, media
    declared = ", ".join(str(key) for key in content)
    raise OpenAPIParseError(
        f"{source}: operation '{operation_id}' declares aspect dataFormat '{data_format.value}' but its "
        f"{direction} only offers [{declared}]",
        details={
            "operation_id": operation_id,
            "direction": direction,
            "expected_format": data_format.value,
        },
    )


def _parse_schema(
    schema: Any,
    *,
    document: Mapping[str, Any],
    data_format: DataFormat,
    operation_id: str,
    direction: str,
    source: str,
) -> tuple[dict[str, Any], list[Any]]:
    """Inline refs and flatten *schema*, returning (resolved schema, flattened fields)."""

    if not isinstance(schema, dict):
        raise OpenAPIParseError(
            f"{source}: operation '{operation_id}' {direction} schema must be an object",
            details={"operation_id": operation_id, "direction": direction},
        )
    resolved = _inline_schema_refs(
        schema, document, context=f"{source}:{operation_id} {direction} schema"
    )
    if not isinstance(resolved, dict):  # pragma: no cover - guarded by caller
        raise OpenAPIParseError(
            f"{source}: operation '{operation_id}' {direction} schema did not resolve to an object"
        )
    if resolved.get("type") == "object" and not resolved.get("properties"):
        # Allow bodyless operations by giving them an explicit, flattenable empty object schema.
        resolved = {**resolved, "properties": {}}
        resolved.pop("required", None)
        fields: list[Any] = []
        return resolved, fields
    fields = flatten_schema_fields(resolved, context=f"{source}:{operation_id} {direction} schema")
    return resolved, fields


# ---------------------------------------------------------------------------
# OpenAPI -> ServiceRecord
# ---------------------------------------------------------------------------
def parse_openapi_document(
    document: Any,
    *,
    service_id: str,
    aspects: AspectSpec,
    registry: str,
    source: str = "<openapi>",
    aspects_source: str | None = None,
) -> ServiceRecord:
    """Parse one OpenAPI 3.x document into a canonical :class:`ServiceRecord`.

    Raises:
        OpenAPIParseError: the document is structurally invalid or misses required
            OpenAPI fields/media types for the declared aspect data format.
        SchemaValidationError / SchemaUnsupportedError: an endpoint schema is invalid
            or uses constructs the deterministic flattening layer cannot represent.
        AspectSpecMismatchError: the aspect spec belongs to another service id.
    """

    if not isinstance(service_id, str) or not service_id.strip():
        raise OpenAPIParseError(f"{source}: service_id must be a non-empty string")
    if aspects.service_id != service_id:
        raise AspectSpecMismatchError(
            f"{source}: aspect serviceId '{aspects.service_id}' does not match catalog service '{service_id}'",
            details={"expected_service_id": service_id, "actual_service_id": aspects.service_id},
        )
    if not isinstance(document, Mapping):
        raise OpenAPIParseError(
            f"OpenAPI document for service '{service_id}' at {source} must be a JSON object"
        )

    openapi_version = document.get("openapi")
    if not isinstance(openapi_version, str) or not openapi_version.startswith("3."):
        raise OpenAPIParseError(
            f"{source}: service '{service_id}' must declare OpenAPI 3.x (got openapi={openapi_version!r})",
            details={"service_id": service_id, "openapi": openapi_version},
        )

    info = document.get("info")
    if not isinstance(info, Mapping):
        raise OpenAPIParseError(
            f"{source}: service '{service_id}' is missing the required 'info' object"
        )
    title = info.get("title")
    version = info.get("version")
    if not isinstance(title, str) or not title.strip():
        raise OpenAPIParseError(f"{source}: service '{service_id}' is missing info.title")
    if not isinstance(version, str) or not version.strip():
        raise OpenAPIParseError(f"{source}: service '{service_id}' is missing info.version")
    description = info.get("description", "")
    if description is None:
        description = ""
    if not isinstance(description, str):
        raise OpenAPIParseError(
            f"{source}: service '{service_id}' info.description must be a string"
        )
    raw_tags = info.get("x-servio-tags", [])
    if not isinstance(raw_tags, list) or not all(isinstance(tag, str) for tag in raw_tags):
        raise OpenAPIParseError(
            f"{source}: service '{service_id}' x-servio-tags must be a list of strings"
        )

    servers = document.get("servers")
    if not isinstance(servers, list) or not servers or not isinstance(servers[0], Mapping):
        raise OpenAPIParseError(
            f"{source}: service '{service_id}' must declare at least one server in 'servers'"
        )
    base_url = servers[0].get("url")
    if not isinstance(base_url, str) or not base_url.strip().startswith(("http://", "https://")):
        raise OpenAPIParseError(
            f"{source}: service '{service_id}' servers[0].url must be an absolute http(s) URL "
            f"(got {base_url!r})"
        )
    base_url = base_url.strip().rstrip("/")

    paths = document.get("paths")
    if not isinstance(paths, Mapping) or not paths:
        raise OpenAPIParseError(f"{source}: service '{service_id}' must declare at least one path")

    endpoints: list[EndpointSpec] = []
    seen_operation_ids: set[str] = set()
    for path, path_item in paths.items():
        if not isinstance(path, str) or not path.startswith("/"):
            raise OpenAPIParseError(
                f"{source}: service '{service_id}' has invalid path key {path!r}"
            )
        if not isinstance(path_item, Mapping):
            raise OpenAPIParseError(
                f"{source}: service '{service_id}' path '{path}' must be an object"
            )
        for method, operation in path_item.items():
            if method.lower() not in _HTTP_METHODS:
                continue
            if not isinstance(operation, Mapping):
                raise OpenAPIParseError(
                    f"{source}: service '{service_id}' operation {method.upper()} {path} must be an object"
                )
            operation_id = operation.get("operationId")
            if not isinstance(operation_id, str) or not operation_id.strip():
                raise OpenAPIParseError(
                    f"{source}: service '{service_id}' operation {method.upper()} {path} is missing operationId"
                )
            if operation_id in seen_operation_ids:
                raise OpenAPIParseError(
                    f"{source}: service '{service_id}' declares duplicate operationId '{operation_id}'",
                    details={"service_id": service_id, "operation_id": operation_id},
                )
            seen_operation_ids.add(operation_id)

            summary = operation.get("summary") or operation_id
            if not isinstance(summary, str):
                raise OpenAPIParseError(
                    f"{source}: operation '{operation_id}' summary must be a string"
                )
            op_description = operation.get("description", "")
            if op_description is None:
                op_description = ""
            if not isinstance(op_description, str):
                raise OpenAPIParseError(
                    f"{source}: operation '{operation_id}' description must be a string"
                )
            op_tags = operation.get("tags", [])
            if not isinstance(op_tags, list) or not all(isinstance(tag, str) for tag in op_tags):
                raise OpenAPIParseError(
                    f"{source}: operation '{operation_id}' tags must be a list of strings"
                )

            request_body = operation.get("requestBody")
            if not isinstance(request_body, Mapping):
                raise OpenAPIParseError(
                    f"{source}: operation '{operation_id}' must declare a 'requestBody' object"
                )
            request_content_type, request_media = _select_content(
                request_body.get("content"),
                data_format=aspects.data_format,
                operation_id=operation_id,
                direction="request body",
                source=source,
            )
            resolved_input, input_fields = _parse_schema(
                request_media.get("schema"),
                document=document,
                data_format=aspects.data_format,
                operation_id=operation_id,
                direction="request body",
                source=source,
            )

            responses = operation.get("responses")
            if not isinstance(responses, Mapping) or not responses:
                raise OpenAPIParseError(
                    f"{source}: operation '{operation_id}' must declare at least one response"
                )
            success_key: str | None = None
            for status_key in responses:
                if isinstance(status_key, str) and status_key.startswith("2"):
                    success_key = status_key
                    break
            if success_key is None:
                raise OpenAPIParseError(
                    f"{source}: operation '{operation_id}' declares no 2xx success response",
                    details={
                        "operation_id": operation_id,
                        "responses": [str(k) for k in responses],
                    },
                )
            success_response = responses[success_key]
            if not isinstance(success_response, Mapping):
                raise OpenAPIParseError(
                    f"{source}: operation '{operation_id}' response '{success_key}' must be an object"
                )
            response_content_type, response_media = _select_content(
                success_response.get("content"),
                data_format=aspects.data_format,
                operation_id=operation_id,
                direction="success response",
                source=source,
            )
            resolved_output, output_fields = _parse_schema(
                response_media.get("schema"),
                document=document,
                data_format=aspects.data_format,
                operation_id=operation_id,
                direction="success response",
                source=source,
            )

            endpoints.append(
                EndpointSpec(
                    operation_id=operation_id,
                    method=method.upper(),
                    path=path,
                    summary=summary,
                    description=op_description,
                    tags=list(op_tags),
                    request_content_type=request_content_type,
                    response_content_type=response_content_type,
                    input_schema=resolved_input,
                    output_schema=resolved_output,
                    input_fields=input_fields,
                    output_fields=output_fields,
                )
            )

    if not endpoints:
        raise OpenAPIParseError(
            f"{source}: service '{service_id}' declares no HTTP operations under 'paths'",
            details={"service_id": service_id},
        )

    openapi_version = document.get("openapi") if isinstance(document, Mapping) else None
    evidence = build_documented_evidence(
        source=source,
        service_id=service_id,
        service_version=version.strip(),
        openapi_version=openapi_version if isinstance(openapi_version, str) else None,
        aspects_source=aspects_source or source,
        aspect_schema_version=aspects.schema_version,
        tags=list(raw_tags),
    )
    capability = CapabilityModel(
        service_id=service_id,
        service_version=version.strip(),
        functional=FunctionalAspect(
            capabilities=[endpoint.operation_id for endpoint in endpoints],
            domains=list(raw_tags),
            input_formats=sorted(
                {
                    endpoint.request_content_type.removesuffix("; charset=utf-8")
                    for endpoint in endpoints
                }
            ),
            output_formats=sorted(
                {
                    endpoint.response_content_type.removesuffix("; charset=utf-8")
                    for endpoint in endpoints
                }
            ),
            evidence=evidence,
        ),
        operational=OperationalAspect(
            p95_latency_ms=aspects.p95_latency_ms,
            throughput_rpm=aspects.rate_limit,
            evidence=evidence,
        ),
        governance=GovernanceAspect(
            authentication=aspects.authentication.value,
            permissions=[],
            compliance=aspects.compliance,
            evidence=evidence,
        ),
        compatibility=CompatibilityAspect(
            api_version=openapi_version if isinstance(openapi_version, str) else None,
            protocol="https" if base_url.startswith("https://") else "http",
            dependencies=[],
            supported_schemas=["json-schema:draft-2020-12"],
            evidence=evidence,
        ),
    )
    record = ServiceRecord(
        service_id=service_id,
        name=title.strip(),
        registry=registry,
        version=version.strip(),
        description=description,
        base_url=base_url,
        endpoints=endpoints,
        aspects=aspects,
        tags=list(raw_tags),
        search_text="",
        capability=capability,
        evidence=evidence,
    )
    return record.model_copy(update={"search_text": build_service_search_text(record)})


# ---------------------------------------------------------------------------
# Registry catalog loading (disk + HTTP)
# ---------------------------------------------------------------------------
def _parse_registry_catalog(
    catalog: Any, *, registry_id: str, source: str
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    if not isinstance(catalog, Mapping):
        raise RegistryLoadError(f"registry catalog at {source} must be a JSON object")
    declared_id = catalog.get("registry_id")
    if not isinstance(declared_id, str) or not declared_id.strip():
        raise RegistryLoadError(f"registry catalog at {source} is missing registry_id")
    if declared_id != registry_id:
        raise RegistryLoadError(
            f"registry catalog at {source} declares registry_id '{declared_id}' but '{registry_id}' was requested",
            details={"requested": registry_id, "declared": declared_id},
        )
    display_name = catalog.get("display_name", registry_id)
    description = catalog.get("description", "")
    if not isinstance(display_name, str) or not display_name.strip():
        raise RegistryLoadError(f"registry '{registry_id}' display_name must be a non-empty string")
    if not isinstance(description, str):
        raise RegistryLoadError(f"registry '{registry_id}' description must be a string")
    services = catalog.get("services")
    if not isinstance(services, list):
        raise RegistryLoadError(f"registry '{registry_id}' catalog must contain a 'services' list")
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, entry in enumerate(services):
        if not isinstance(entry, Mapping):
            raise RegistryLoadError(f"registry '{registry_id}' services[{index}] must be an object")
        service_id = entry.get("service_id")
        openapi_rel = entry.get("openapi")
        aspects_rel = entry.get("aspects")
        if not isinstance(service_id, str) or not service_id.strip():
            raise RegistryLoadError(
                f"registry '{registry_id}' services[{index}] is missing service_id"
            )
        if not isinstance(openapi_rel, str) or not openapi_rel.strip():
            raise RegistryLoadError(
                f"registry '{registry_id}' service '{service_id}' is missing the openapi path"
            )
        if not isinstance(aspects_rel, str) or not aspects_rel.strip():
            raise RegistryLoadError(
                f"registry '{registry_id}' service '{service_id}' is missing the aspects path"
            )
        if service_id in seen:
            raise RegistryLoadError(
                f"registry '{registry_id}' declares duplicate service_id '{service_id}'"
            )
        for label, relative in (("openapi", openapi_rel), ("aspects", aspects_rel)):
            if relative.startswith(("http://", "https://")) or "://" in relative:
                raise RegistryLoadError(
                    f"registry '{registry_id}' service '{service_id}' {label} path must be relative to the registry "
                    f"(got {relative!r})"
                )
            if Path(relative).is_absolute() or ".." in Path(relative).parts:
                raise RegistryLoadError(
                    f"registry '{registry_id}' service '{service_id}' {label} path escapes the registry directory: "
                    f"{relative!r}"
                )
        seen.add(service_id)
        entries.append({"service_id": service_id, "openapi": openapi_rel, "aspects": aspects_rel})
    meta = {"display_name": display_name.strip(), "description": description}
    return meta, entries


def _load_registry_from_disk(registry_id: str, settings: Settings) -> LoadedRegistry:
    directory = (settings.sample_services_dir / registry_id).resolve()
    catalog_path = directory / "registry.json"
    if not catalog_path.is_file():
        raise RegistryLoadError(
            f"registry catalog for '{registry_id}' was not found at {catalog_path}; "
            "set SERVIO_REGISTRY_URLS or SERVIO_SPECS_DIR appropriately",
            details={"registry_id": registry_id, "catalog_path": str(catalog_path)},
        )
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RegistryLoadError(
            f"unable to read registry catalog at {catalog_path}: {type(exc).__name__}: {exc}",
            details={"registry_id": registry_id, "source": str(catalog_path)},
        ) from exc
    source = str(directory)
    meta, entries = _parse_registry_catalog(catalog, registry_id=registry_id, source=source)
    services: list[ServiceRecord] = []
    for entry in entries:
        openapi_path = (directory / entry["openapi"]).resolve()
        aspects_path = (directory / entry["aspects"]).resolve()
        if not openapi_path.is_relative_to(directory) or not aspects_path.is_relative_to(directory):
            raise RegistryLoadError(
                f"registry '{registry_id}' service '{entry['service_id']}' references a file outside {directory}"
            )
        try:
            openapi_document = json.loads(openapi_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise OpenAPIParseError(
                f"unable to read OpenAPI document for service '{entry['service_id']}' at {openapi_path}: {exc}",
                details={"service_id": entry["service_id"], "path": str(openapi_path)},
            ) from exc
        except ValueError as exc:
            raise OpenAPIParseError(
                f"OpenAPI document for service '{entry['service_id']}' at {openapi_path} is not valid JSON: {exc}",
                details={"service_id": entry["service_id"], "path": str(openapi_path)},
            ) from exc
        aspects = load_aspect_spec(
            aspects_path,
            xsd_path=settings.aspect_schema_path,
            expected_service_id=entry["service_id"],
        )
        record = parse_openapi_document(
            openapi_document,
            service_id=entry["service_id"],
            aspects=aspects,
            registry=registry_id,
            source=str(openapi_path),
            aspects_source=str(aspects_path),
        )
        services.append(record)
    return LoadedRegistry(
        registry_id=registry_id,
        display_name=meta["display_name"],
        description=meta["description"],
        source=source,
        services=services,
    )


async def _fetch_text(
    client: httpx.AsyncClient,
    url: str,
    *,
    timeout: float,
    what: str,
) -> str:
    try:
        response = await client.get(url, timeout=timeout)
    except httpx.HTTPError as exc:
        raise RegistryLoadError(
            f"failed to fetch {what} from {url}: {type(exc).__name__}: {exc}",
            details={"url": url, "resource": what},
        ) from exc
    if response.status_code >= 400:
        raise RegistryLoadError(
            f"failed to fetch {what} from {url}: HTTP {response.status_code}",
            details={"url": url, "resource": what, "status_code": response.status_code},
        )
    return response.text


async def _load_registry_from_http(
    registry_id: str, base_url: str, settings: Settings, client: httpx.AsyncClient
) -> LoadedRegistry:
    base = base_url.rstrip("/")
    source = base
    timeout = settings.registry_timeout_seconds
    catalog_text = await _fetch_text(
        client, f"{base}/registry.json", timeout=timeout, what=f"registry catalog '{registry_id}'"
    )
    try:
        catalog = json.loads(catalog_text)
    except ValueError as exc:
        raise RegistryLoadError(
            f"registry catalog at {base}/registry.json is not valid JSON: {exc}",
            details={"registry_id": registry_id, "url": f"{base}/registry.json"},
        ) from exc
    meta, entries = _parse_registry_catalog(catalog, registry_id=registry_id, source=source)
    services: list[ServiceRecord] = []
    for entry in entries:
        service_id = entry["service_id"]
        openapi_url = f"{base}/{entry['openapi'].lstrip('/')}"
        aspects_url = f"{base}/{entry['aspects'].lstrip('/')}"
        openapi_text = await _fetch_text(
            client,
            openapi_url,
            timeout=timeout,
            what=f"OpenAPI document for service '{service_id}'",
        )
        try:
            openapi_document = json.loads(openapi_text)
        except ValueError as exc:
            raise OpenAPIParseError(
                f"OpenAPI document for service '{service_id}' at {openapi_url} is not valid JSON: {exc}",
                details={"service_id": service_id, "url": openapi_url},
            ) from exc
        aspects_text = await _fetch_text(
            client, aspects_url, timeout=timeout, what=f"aspect spec for service '{service_id}'"
        )
        aspects = parse_aspect_xml(
            aspects_text,
            xsd_path=settings.aspect_schema_path,
            expected_service_id=service_id,
        )
        record = parse_openapi_document(
            openapi_document,
            service_id=service_id,
            aspects=aspects,
            registry=registry_id,
            source=openapi_url,
            aspects_source=aspects_url,
        )
        services.append(record)
    return LoadedRegistry(
        registry_id=registry_id,
        display_name=meta["display_name"],
        description=meta["description"],
        source=source,
        services=services,
    )


async def load_registry(
    registry_id: str,
    settings: Settings,
    *,
    client: httpx.AsyncClient | None = None,
) -> LoadedRegistry:
    """Load one registry from ``SERVIO_REGISTRY_URLS`` (HTTP) or from disk."""

    url = settings.registry_urls.get(registry_id)
    if not url:
        return await asyncio.to_thread(_load_registry_from_disk, registry_id, settings)
    if client is not None:
        return await _load_registry_from_http(registry_id, url, settings, client)
    async with httpx.AsyncClient(
        timeout=settings.registry_timeout_seconds, trust_env=False, follow_redirects=False
    ) as owned:
        return await _load_registry_from_http(registry_id, url, settings, owned)


# ---------------------------------------------------------------------------
# Registry agent
# ---------------------------------------------------------------------------
class RegistryAgent:
    """Owns loaded registries, their vector collections and cross-registry search."""

    def __init__(
        self,
        *,
        settings: Settings,
        embedder: EmbeddingProvider,
        wordnet: WordNetScorer,
        store: QdrantVectorStore,
        index: MultiRegistryVectorIndex,
    ) -> None:
        self.settings = settings
        self.embedder = embedder
        self.wordnet = wordnet
        self.store = store
        self.index = index
        self.ranker = HybridRanker(wordnet=wordnet, weights=settings.fusion_weights)
        self.registries: dict[str, LoadedRegistry] = {}
        self.registry_order: list[str] = []
        self.collections: dict[str, str] = {}
        self.records_by_id: dict[str, ServiceRecord] = {}

    # ------------------------------------------------------------------
    # Loading / indexing
    # ------------------------------------------------------------------
    async def load(self, registry_ids: Sequence[str] | None = None) -> None:
        """Load, validate and index every configured registry (lazily, once)."""

        if self.registries:
            return
        ids = list(registry_ids if registry_ids is not None else self.settings.registry_ids)
        if not ids:
            raise RegistryLoadError("no registry ids configured; set SERVIO_REGISTRY_IDS")
        if len(set(ids)) != len(ids):
            raise RegistryLoadError(f"duplicate registry ids configured: {ids}")

        async with httpx.AsyncClient(
            timeout=self.settings.registry_timeout_seconds, trust_env=False, follow_redirects=False
        ) as client:
            loaded = await asyncio.gather(
                *(load_registry(rid, self.settings, client=client) for rid in ids)
            )

        seen_services: dict[str, str] = {}
        for registry in loaded:
            for record in registry.services:
                previous = seen_services.get(record.service_id)
                if previous is not None and previous != registry.registry_id:
                    raise RegistryLoadError(
                        f"service '{record.service_id}' is declared by both registry '{previous}' and "
                        f"registry '{registry.registry_id}'; disjoint registries must own unique service ids",
                        details={
                            "service_id": record.service_id,
                            "registries": [previous, registry.registry_id],
                        },
                    )
                seen_services[record.service_id] = registry.registry_id

        for registry in loaded:
            collection = self.index.index_registry(
                registry.registry_id, registry.services, self.embedder
            )
            self.registries[registry.registry_id] = registry
            self.registry_order.append(registry.registry_id)
            self.collections[registry.registry_id] = collection
            for record in registry.services:
                self.records_by_id[record.service_id] = record

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------
    def records(self) -> list[ServiceRecord]:
        """All loaded services in deterministic registry/catalog order."""

        result: list[ServiceRecord] = []
        for registry_id in self.registry_order:
            result.extend(self.registries[registry_id].services)
        return result

    def registry_infos(self) -> list[RegistryInfo]:
        """Registry metadata for health/list endpoints."""

        infos: list[RegistryInfo] = []
        for registry_id in self.registry_order:
            registry = self.registries[registry_id]
            infos.append(
                RegistryInfo(
                    registry_id=registry.registry_id,
                    display_name=registry.display_name,
                    description=registry.description,
                    source=registry.source,
                    service_ids=[record.service_id for record in registry.services],
                    collection=self.collections.get(registry_id, ""),
                )
            )
        return infos

    def total_services(self) -> int:
        return len(self.records_by_id)

    def collection_counts(self) -> dict[str, dict[str, Any]]:
        counts: dict[str, dict[str, Any]] = {}
        for registry_id in self.registry_order:
            collection = self.collections[registry_id]
            counts[registry_id] = {
                "collection": collection,
                "services": len(self.registries[registry_id].services),
                "indexed": self.index.count(collection),
            }
        return counts

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------
    async def search(
        self,
        query: str,
        *,
        top_k: int | None = None,
        constraints: AspectConstraints | None = None,
        matched_subtask_id: str | None = None,
        ranking_policy: str = "weighted",
    ) -> tuple[list[ScoredCandidate], list[RejectionRecord]]:
        """Rank services across all disjoint registries for *query*."""

        if not self.registries:
            raise RegistryLoadError(
                "no registries have been loaded; start the registry agent first"
            )
        return await asyncio.to_thread(
            self._search_sync,
            query,
            top_k=top_k,
            constraints=constraints,
            matched_subtask_id=matched_subtask_id,
            ranking_policy=ranking_policy,
        )

    def _search_sync(
        self,
        query: str,
        *,
        top_k: int | None = None,
        constraints: AspectConstraints | None = None,
        matched_subtask_id: str | None = None,
        ranking_policy: str = "weighted",
    ) -> tuple[list[ScoredCandidate], list[RejectionRecord]]:
        resolved_top_k = self.settings.default_top_k if top_k is None else top_k
        if resolved_top_k < 1:
            raise ValueError(f"top_k must be >= 1 (got {resolved_top_k})")
        constraints = constraints or AspectConstraints()
        query_vector = self.embedder.embed_query(query)
        pool_size = max(self.settings.candidate_pool_size, resolved_top_k)

        vector_scores: dict[str, float] = {}
        for registry_id in self.registry_order:
            collection = self.collections[registry_id]
            for hit in self.index.search(collection, query_vector, pool_size):
                previous = vector_scores.get(hit.service_id)
                if previous is None or hit.score > previous:
                    vector_scores[hit.service_id] = hit.score

        return self.ranker.rank_with_rejections(
            query,
            self.records(),
            vector_scores,
            constraints,
            resolved_top_k,
            matched_subtask_id=matched_subtask_id,
            policy=ranking_policy,
        )
