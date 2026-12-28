from servio.aspects.models import (
    CapabilityModel,
    CompatibilityAspect,
    FunctionalAspect,
    GovernanceAspect,
    OperationalAspect,
)
from servio.core.contracts import (
    EvidenceGovernanceSummary,
    EvidenceKind,
    EvidenceRecord,
    InfeasibilityCode,
    InfeasibilityRecord,
    ProvenanceRecord,
)


def test_p0_evidence_and_provenance_contracts_validate():
    evidence = EvidenceRecord(
        kind=EvidenceKind.DOCUMENTED,
        source="openapi.json",
        source_ref="#/info/version",
        claim="Service version is 1.0.0",
    )
    provenance = ProvenanceRecord(
        evidence=[evidence],
        policy_id="servio-selection",
        policy_version="2.0.0",
    )
    infeasible = InfeasibilityRecord(
        code=InfeasibilityCode.HARD_CONSTRAINT_CONFLICT,
        reason="Local processing and external provider residency are mutually exclusive",
        evidence=[evidence],
    )
    assert provenance.evidence[0].kind == EvidenceKind.DOCUMENTED
    assert infeasible.code == InfeasibilityCode.HARD_CONSTRAINT_CONFLICT


def test_p0_evidence_governance_summary_contract_validates():
    summary = EvidenceGovernanceSummary(
        selected_nodes=3,
        provenance_coverage=1.0,
        conflicting_evidence_nodes=0,
        uncertain_evidence_nodes=0,
        rejected_attempts=2,
        woven_adapters=1,
        policy_gate_count=1,
    )
    assert summary.provenance_coverage == 1.0
    assert summary.rejected_attempts == 2


def test_p0_unified_capability_model_validates_all_aspect_categories():
    capability = CapabilityModel(
        service_id="translator",
        service_version="1.2.0",
        functional=FunctionalAspect(
            capabilities=["translate"],
            domains=["document"],
            input_formats=["text/plain"],
            output_formats=["text/plain"],
        ),
        operational=OperationalAspect(p95_latency_ms=400, availability=0.99),
        governance=GovernanceAspect(
            authentication="oauth2",
            permissions=["documents:translate"],
            privacy_mode="local",
            data_residency=["EU"],
        ),
        compatibility=CompatibilityAspect(
            api_version="v1",
            protocol="https",
            dependencies=[],
            supported_schemas=["json-schema:draft-2020-12"],
        ),
    )
    assert capability.operational.p95_latency_ms == 400
    assert capability.governance.data_residency == ["EU"]
