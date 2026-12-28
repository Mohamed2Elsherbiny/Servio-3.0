import json
from pathlib import Path

import pytest
from servio.adapters.descriptors import import_mcp_descriptor, import_rest_descriptor
from servio.core.contracts import EvidenceKind, EvidenceRecord
from servio.core.exceptions import AspectSpecMismatchError
from servio.core.models import ServiceRecord
from servio.mcp.sub_agents.registry_agent import load_registry
from servio.retrieval.aspect_parser import load_aspect_spec


def test_p1_sample_registry_records_have_unified_capabilities(settings):
    import asyncio

    loaded = asyncio.run(load_registry("finance", settings))
    assert loaded.registry_id == "finance"
    assert len(loaded.services) == 4
    for record in loaded.services:
        assert isinstance(record, ServiceRecord)
        assert record.capability is not None
        assert record.capability.service_id == record.service_id
        assert record.capability.service_version == record.version
        assert record.evidence
        assert record.capability.governance.authentication
        assert record.capability.compatibility.protocol in {"http", "https"}


def test_p1_all_sample_records_validate_capability_aspects(settings, sample_records):
    for record in sample_records:
        assert record.capability is not None
        assert (
            record.capability.operational.p95_latency_ms is None
            or record.capability.operational.p95_latency_ms >= 0
        )
        assert (
            record.capability.operational.throughput_rpm is None
            or record.capability.operational.throughput_rpm > 0
        )
        assert record.capability.functional.input_formats
        assert record.capability.functional.output_formats


def test_p1_stale_and_contradictory_ingestion_fixtures_are_structured(repo_root: Path, settings):
    fixture = json.loads((repo_root / "specs" / "p1_ingestion_cases.json").read_text())
    cases = {case["case_id"]: case for case in fixture["cases"]}
    stale = cases["stale-capability"]
    stale_evidence = EvidenceRecord(
        kind=EvidenceKind(stale["expected_evidence_kind"]),
        source=stale["source"],
        claim=stale["claim"],
        conflicting=False,
        metadata={"observed_at": stale["observed_at"]},
    )
    assert stale_evidence.kind == EvidenceKind.UNCERTAIN

    contradictory = cases["contradictory-service-id"]
    with pytest.raises(AspectSpecMismatchError):
        load_aspect_spec(
            repo_root / "specs" / "sample_services" / "finance" / "invoice-ocr" / "aspects.xml",
            xsd_path=settings.aspect_schema_path,
            expected_service_id=contradictory["declared_service_id"],
        )


def test_p1_mcp_and_rest_descriptor_adapters_validate():
    mcp = import_mcp_descriptor(
        {
            "name": "translation-tool",
            "description": "Translate text",
            "version": "1.1.0",
            "transport": "stdio",
            "protocol": "mcp",
            "authentication": "oauth2",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
        },
        source="fixture://mcp/translation-tool",
    )
    assert mcp.service_id == "translation-tool"
    assert mcp.compatibility.protocol == "mcp"
    assert mcp.governance.authentication == "oauth2"

    rest = import_rest_descriptor(
        {
            "service_id": "taxonomy-api",
            "name": "Taxonomy API",
            "version": "2.0.0",
            "openapi_version": "3.1.0",
            "base_url": "https://api.example.test",
            "capabilities": ["classify"],
            "authentication": "api_key",
            "data_format": "json",
            "rate_limit": 60,
            "p95_latency_ms": 250,
            "compliance": ["gdpr"],
        },
        source="fixture://rest/taxonomy-api",
    )
    assert rest.functional.capabilities == ["classify"]
    assert rest.operational.throughput_rpm == 60
    assert rest.governance.compliance == ["gdpr"]
