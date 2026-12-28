import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError
from servio.adapters.contracts import DescriptorKind, NormalizedDescriptor
from servio.core.contracts import EvidenceKind, EvidenceRecord
from servio.platform.models import (
    BusinessIntent,
    ContextualDimension,
    EconomicDimension,
    FunctionalDimension,
    GovernanceDimension,
    HistoricalDimension,
    IntentConstraint,
    IntentObjective,
    OperationalDimension,
    PlatformEdge,
    PlatformGraph,
    PlatformVertex,
    SemanticDimension,
    ServiceIntelligence,
    TechnicalDimension,
)


def _minimal_sir(service_id: str = "classifier") -> ServiceIntelligence:
    evidence = EvidenceRecord(
        kind=EvidenceKind.DOCUMENTED,
        source="fixture://openapi.json",
        source_ref="#/info",
        claim="Service is documented by a fixture descriptor",
    )
    return ServiceIntelligence(
        service_id=service_id,
        service_version="1.0.0",
        semantic=SemanticDimension(
            summary="Classify support requests", capabilities=["classify"], evidence=[evidence]
        ),
        functional=FunctionalDimension(operations=["classify"], evidence=[evidence]),
        technical=TechnicalDimension(protocol="https", formats=["json"], evidence=[evidence]),
        operational=OperationalDimension(p95_latency_ms=250, evidence=[evidence]),
        economic=EconomicDimension(cost_per_request=0.01, currency="USD", evidence=[evidence]),
        governance=GovernanceDimension(
            permissions=["support:read"],
            data_residency=["EU"],
            compliance=["gdpr"],
            action_policy="automatic",
            evidence=[evidence],
        ),
        contextual=ContextualDimension(environments=["test"], evidence=[evidence]),
        historical=HistoricalDimension(lifecycle_status="active", evidence=[evidence]),
    )


def test_stage01_sir_contains_all_eight_dimensions():
    sir = _minimal_sir()
    assert sir.semantic.summary
    assert sir.functional.operations
    assert sir.technical.protocol
    assert sir.operational.p95_latency_ms == 250
    assert sir.economic.cost_per_request == 0.01
    assert sir.governance.data_residency == ["EU"]
    assert sir.contextual.environments == ["test"]
    assert sir.historical.lifecycle_status == "active"


def test_stage01_bim_validates_and_requires_clarification_or_approval():
    intent = BusinessIntent(
        intent_id="support-1",
        natural_language="Handle customer tickets",
        objectives=[IntentObjective(id="resolve", description="Resolve customer requests")],
        constraints=[
            IntentConstraint(
                key="data_residency",
                value=["EU"],
                type="residency",
                hard=True,
            )
        ],
        clarification_status="approved",
        approval_required=True,
    )
    assert intent.schema_version == "3.0"
    assert intent.constraints[0].hard is True


def test_stage01_platform_graph_is_canonical_and_rejects_cycles():
    intent = BusinessIntent(
        intent_id="support-1",
        natural_language="Handle customer tickets",
        clarification_status="approved",
    )
    graph = PlatformGraph(
        graph_id="graph-support-1",
        name="Customer support",
        intent=intent,
        vertices=[
            PlatformVertex(id="v1", kind="intent", label="Customer support"),
            PlatformVertex(id="v2", kind="service", label="Classifier", sir=_minimal_sir()),
        ],
        edges=[PlatformEdge(id="e1", source="v1", target="v2", kind="implements")],
    )
    assert graph.schema_version == "3.0"
    assert graph.model_dump()["vertices"][1]["sir"]["service_id"] == "classifier"

    with pytest.raises(ValidationError):
        PlatformGraph(
            graph_id="cycle",
            intent=intent,
            vertices=[
                PlatformVertex(id="v1", kind="service"),
                PlatformVertex(id="v2", kind="service"),
            ],
            edges=[
                PlatformEdge(id="e1", source="v1", target="v2", kind="depends_on"),
                PlatformEdge(id="e2", source="v2", target="v1", kind="depends_on"),
            ],
        )


def test_stage01_exported_json_schemas_validate_core_documents(repo_root: Path):
    schema_dir = repo_root / "specs" / "schemas"
    expected = {
        "business_intent": "business_intent.schema.json",
        "service_intelligence": "service_intelligence.schema.json",
        "platform_graph": "platform_graph.schema.json",
    }
    for title_fragment, filename in expected.items():
        document = json.loads((schema_dir / filename).read_text())
        assert document["$schema"]
        assert document["title"]
        assert title_fragment.replace("_", "") in document["title"].lower().replace(" ", "")
        Draft202012Validator.check_schema(document)


@pytest.mark.parametrize(
    "kind", [DescriptorKind.REST, DescriptorKind.MCP, DescriptorKind.XML, DescriptorKind.AGENT]
)
def test_stage01_adapter_contract_accepts_every_supported_descriptor_kind(kind: DescriptorKind):
    normalized = NormalizedDescriptor(
        kind=kind,
        source=f"fixture://{kind.value}/classifier",
        service=_minimal_sir(),
    )
    assert normalized.kind == kind
