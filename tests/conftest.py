"""Shared pytest fixtures for Servio tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from servio.aspects.models import (
    CapabilityModel,
    CompatibilityAspect,
    FunctionalAspect,
    GovernanceAspect,
    OperationalAspect,
    build_documented_evidence,
)
from servio.composition.schema_matcher import flatten_schema_fields
from servio.core.config import Settings
from servio.core.models import (
    AspectSpec,
    AuthenticationType,
    DataFormat,
    EndpointSpec,
    FieldSpec,
    FusionWeights,
    LatencyTier,
    PlanNode,
    ScoreBreakdown,
    ScoredCandidate,
    ServiceRecord,
)
from servio.retrieval.aspect_parser import load_aspect_spec
from servio.retrieval.vector_store import build_service_search_text

if TYPE_CHECKING:
    from collections.abc import Callable

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Absolute path to the repository root."""

    return REPO_ROOT


@pytest.fixture
def settings(repo_root: Path) -> Settings:
    """Hermetic test settings: deterministic providers, in-memory Qdrant, real specs dir."""

    return Settings(
        _env_file=None,
        environment="test",
        embedding_provider="hashing",
        llm_provider="deterministic",
        vector_store_mode="memory",
        hashing_dimension=128,
        specs_dir=repo_root / "specs",
        registry_ids=["finance", "engagement"],
        registry_urls={},
        allow_deterministic_fallback=False,
    )


@pytest.fixture
def make_record() -> Callable[..., ServiceRecord]:
    """Factory building minimal canonical ServiceRecords for unit tests."""

    def _make(
        *,
        service_id: str,
        registry: str = "finance",
        name: str | None = None,
        description: str = "",
        search_text: str = "",
        auth: str = "oauth2",
        data_format: str = "json",
        idempotency: bool = False,
        rate_limit: int = 120,
        latency_tier: str = "low",
        compliance: tuple[str, ...] = ("gdpr",),
        input_fields: list[FieldSpec] | None = None,
        output_fields: list[FieldSpec] | None = None,
        operation_id: str | None = None,
        summary: str | None = None,
        path: str = "/v1/run",
        method: str = "POST",
        **extra: Any,
    ) -> ServiceRecord:
        aspects = AspectSpec(
            service_id=service_id,
            authentication=AuthenticationType(auth),
            data_format=DataFormat(data_format),
            idempotency=idempotency,
            rate_limit=rate_limit,
            latency_tier=LatencyTier(latency_tier),
            compliance=list(compliance),
        )
        endpoint = EndpointSpec(
            operation_id=operation_id
            or f"run{''.join(part.title() for part in service_id.split('-'))}",
            method=method,
            path=path,
            summary=summary or description or service_id,
            description=description,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            output_schema={"type": "object", "properties": {}, "additionalProperties": False},
            input_fields=list(input_fields or []),
            output_fields=list(output_fields or []),
        )
        record = ServiceRecord(
            service_id=service_id,
            name=name or service_id.replace("-", " ").title(),
            registry=registry,
            version="1.0.0",
            description=description,
            base_url="http://mock.local",
            endpoints=[endpoint],
            aspects=aspects,
            **extra,
        )
        text = search_text or build_service_search_text(record)
        return record.model_copy(update={"search_text": text})

    return _make


@pytest.fixture(scope="session")
def sample_records(repo_root: Path) -> list[ServiceRecord]:
    """Load the 8 sample services from ``specs/sample_services`` as canonical records."""

    specs_root = repo_root / "specs"
    xsd_path = specs_root / "aspect_schema.xsd"
    records: list[ServiceRecord] = []
    for registry_dir in sorted((specs_root / "sample_services").iterdir()):
        catalog = json.loads((registry_dir / "registry.json").read_text())
        registry_id = catalog["registry_id"]
        for entry in catalog["services"]:
            api = json.loads((registry_dir / entry["openapi"]).read_text())
            aspects = load_aspect_spec(
                registry_dir / entry["aspects"],
                xsd_path=xsd_path,
                expected_service_id=entry["service_id"],
            )
            endpoints: list[EndpointSpec] = []
            for path, methods in api["paths"].items():
                for method, operation in methods.items():
                    request_content_type, request_media = next(
                        iter(operation["requestBody"]["content"].items())
                    )
                    response_content_type, response_media = next(
                        iter(operation["responses"]["200"]["content"].items())
                    )
                    input_schema = request_media["schema"]
                    output_schema = response_media["schema"]
                    endpoints.append(
                        EndpointSpec(
                            operation_id=operation["operationId"],
                            method=method,
                            path=path,
                            summary=operation["summary"],
                            description=operation.get("description", ""),
                            tags=operation.get("tags", []),
                            request_content_type=request_content_type,
                            response_content_type=response_content_type,
                            input_schema=input_schema,
                            output_schema=output_schema,
                            input_fields=flatten_schema_fields(
                                input_schema,
                                context=f"{entry['service_id']}/{operation['operationId']} request",
                            ),
                            output_fields=flatten_schema_fields(
                                output_schema,
                                context=f"{entry['service_id']}/{operation['operationId']} response",
                            ),
                        )
                    )
            record = ServiceRecord(
                service_id=entry["service_id"],
                name=api["info"]["title"],
                registry=registry_id,
                version=api["info"]["version"],
                description=api["info"].get("description", ""),
                base_url=api["servers"][0]["url"],
                endpoints=endpoints,
                aspects=aspects,
                tags=api["info"].get("x-servio-tags", []),
            )
            evidence = build_documented_evidence(
                source=str(registry_dir / entry["openapi"]),
                service_id=record.service_id,
                service_version=record.version,
                openapi_version=api["openapi"],
                aspects_source=str(registry_dir / entry["aspects"]),
                aspect_schema_version=aspects.schema_version,
                tags=record.tags,
            )
            record = record.model_copy(
                update={
                    "evidence": evidence,
                    "capability": CapabilityModel(
                        service_id=record.service_id,
                        service_version=record.version,
                        functional=FunctionalAspect(
                            capabilities=[endpoint.operation_id for endpoint in endpoints],
                            domains=record.tags,
                            input_formats=sorted(
                                {endpoint.request_content_type for endpoint in endpoints}
                            ),
                            output_formats=sorted(
                                {endpoint.response_content_type for endpoint in endpoints}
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
                            compliance=aspects.compliance,
                            evidence=evidence,
                        ),
                        compatibility=CompatibilityAspect(
                            api_version=api["openapi"],
                            protocol="http" if record.base_url.startswith("http://") else "https",
                            supported_schemas=["json-schema:draft-2020-12"],
                            evidence=evidence,
                        ),
                    ),
                }
            )
            record = record.model_copy(update={"search_text": build_service_search_text(record)})
            records.append(record)
    return records


@pytest.fixture
def records_by_id(sample_records: list[ServiceRecord]) -> dict[str, ServiceRecord]:
    """Sample service records keyed by ``service_id``."""

    return {record.service_id: record for record in sample_records}


@pytest.fixture
def make_candidate() -> Callable[..., ScoredCandidate]:
    """Factory for ranked candidates accepted by the composition engine."""

    weights = FusionWeights(alpha=0.55, beta=0.25, gamma=0.20)

    def _make(
        record: ServiceRecord,
        final_score: float,
        *,
        subtask_id: str | None = None,
        eligible: bool = True,
    ) -> ScoredCandidate:
        breakdown = ScoreBreakdown(
            vector_score=min(1.0, final_score),
            wordnet_score=0.0,
            aspect_score=1.0 if eligible else 0.0,
            weights=weights,
            final_score=final_score,
            eligible=eligible,
            hard_failures=[] if eligible else ["synthetic ineligibility"],
            justification=f"synthetic score {final_score}",
        )
        return ScoredCandidate(service=record, score=breakdown, matched_subtask_id=subtask_id)

    return _make


@pytest.fixture
def make_plan_node() -> Callable[..., PlanNode]:
    """Build a PlanNode from a ServiceRecord's first endpoint (optionally overriding aspects)."""

    def _make(
        record: ServiceRecord, node_id: str, *, aspects: AspectSpec | None = None
    ) -> PlanNode:
        endpoint = record.endpoints[0]
        return PlanNode(
            id=node_id,
            subtask_id=f"st-{node_id}",
            service_id=record.service_id,
            name=record.name,
            registry=record.registry,
            base_url=record.base_url,
            operation_id=endpoint.operation_id,
            method=endpoint.method,
            path=endpoint.path,
            description=endpoint.summary,
            aspects=aspects or record.aspects,
            input_schema=endpoint.input_schema,
            output_schema=endpoint.output_schema,
            input_fields=endpoint.input_fields,
            output_fields=endpoint.output_fields,
            bindings=[],
            candidate_score=0.8,
            request_content_type=endpoint.request_content_type,
            response_content_type=endpoint.response_content_type,
        )

    return _make
