"""Tests for the deterministic aspect compatibility matrix and the aspect weaver."""

from __future__ import annotations

import pytest
from servio.composition.aspect_weaver import AspectWeaver
from servio.core.exceptions import AspectConflictError
from servio.core.models import (
    AspectConstraints,
    AspectSpec,
    AuthenticationType,
    DataFormat,
    LatencyTier,
    MismatchCode,
    MismatchSeverity,
    WovenAspectKind,
)
from servio.retrieval.aspect_parser import (
    adapter_requirements,
    evaluate_constraints,
    evaluate_transition,
    hard_conflicts,
)


def _aspect(
    service_id: str = "svc",
    *,
    auth: str = "oauth2",
    data_format: str = "json",
    idem: bool = False,
    rate: int = 60,
    tier: str = "low",
    compliance: tuple[str, ...] = ("gdpr",),
    p95: int | None = None,
) -> AspectSpec:
    return AspectSpec(
        service_id=service_id,
        authentication=AuthenticationType(auth),
        data_format=DataFormat(data_format),
        idempotency=idem,
        rate_limit=rate,
        latency_tier=LatencyTier(tier),
        compliance=list(compliance),
        p95_latency_ms=p95,
    )


def test_identical_aspects_have_no_mismatches() -> None:
    aspect = _aspect()
    assert evaluate_transition(aspect, aspect.model_copy()) == []


def test_data_format_mismatch_is_resolvable_by_format_transform() -> None:
    source = _aspect("a", data_format="json")
    target = _aspect("b", data_format="xml")
    mismatches = evaluate_transition(source, target)
    assert [m.code for m in mismatches] == [MismatchCode.DATA_FORMAT]
    mismatch = mismatches[0]
    assert mismatch.severity == MismatchSeverity.ADAPTER_REQUIRED
    assert mismatch.resolvable is True
    assert mismatch.adapter_kind == WovenAspectKind.FORMAT_TRANSFORM
    assert mismatch.resolution == "convert_json_to_xml"
    assert mismatch.source_value == "json"
    assert mismatch.target_value == "xml"

    reverse = evaluate_transition(target, source)[0]
    assert reverse.resolution == "convert_xml_to_json"


def test_authentication_transitions_produce_credential_bridges() -> None:
    source = _aspect("a", auth="oauth2")
    api_key = _aspect("b", auth="api_key")
    mismatches = evaluate_transition(source, api_key)
    assert len(mismatches) == 1
    mismatch = mismatches[0]
    assert mismatch.code == MismatchCode.AUTHENTICATION
    assert mismatch.adapter_kind == WovenAspectKind.AUTH_BRIDGE
    assert mismatch.resolution == "inject_api_key"
    assert "credential-bridging" in mismatch.description.lower()

    oauth_to_jwt = evaluate_transition(source, _aspect("c", auth="jwt"))[0]
    assert oauth_to_jwt.resolution == "token_exchange_oauth2_to_jwt"

    to_none = evaluate_transition(source, _aspect("d", auth="none"))[0]
    assert to_none.resolution == "strip_credentials"

    to_oauth = evaluate_transition(_aspect("e", auth="api_key"), source)[0]
    assert to_oauth.resolution == "client_credentials_bridge"

    to_jwt_from_key = evaluate_transition(api_key, _aspect("f", auth="jwt"))[0]
    assert to_jwt_from_key.resolution == "inject_jwt"


def test_idempotency_rate_limit_and_latency_rules() -> None:
    non_idem = _aspect("a", idem=False, rate=120, tier="low")
    idem_slow = _aspect("b", idem=True, rate=60, tier="medium")
    mismatches = evaluate_transition(non_idem, idem_slow)
    by_code = {m.code: m for m in mismatches}
    assert set(by_code) == {
        MismatchCode.IDEMPOTENCY_GAP,
        MismatchCode.RATE_LIMIT_DROP,
        MismatchCode.LATENCY_TIER_DEGRADED,
    }
    assert by_code[MismatchCode.IDEMPOTENCY_GAP].adapter_kind == WovenAspectKind.IDEMPOTENCY_GUARD
    assert by_code[MismatchCode.RATE_LIMIT_DROP].adapter_kind == WovenAspectKind.RATE_LIMIT_GUARD
    assert by_code[MismatchCode.RATE_LIMIT_DROP].description.count("60 req/min") == 1
    assert (
        by_code[MismatchCode.LATENCY_TIER_DEGRADED].adapter_kind == WovenAspectKind.TIMEOUT_BUDGET
    )
    assert all(m.severity == MismatchSeverity.ADAPTER_REQUIRED for m in mismatches)

    # Idempotent upstream -> non-idempotent downstream is only a warning.
    reverse = evaluate_transition(idem_slow, non_idem)
    by_code = {m.code: m for m in reverse}
    assert MismatchCode.IDEMPOTENCY_GAP not in by_code
    risk = by_code[MismatchCode.IDEMPOTENCY_RISK]
    assert risk.severity == MismatchSeverity.WARNING
    assert risk.adapter_kind is None
    assert risk.resolution == "disable_automatic_retry"
    # Downstream is faster and has a higher rate limit: no adapter mismatches.
    assert adapter_requirements(reverse) == []
    assert hard_conflicts(reverse) == []


def test_compliance_gap_is_an_unresolvable_hard_conflict() -> None:
    ocr = _aspect("invoice-ocr", compliance=("gdpr",))
    legacy_sms = _aspect("legacy-sms-gateway", auth="jwt", data_format="xml", compliance=("soc2",))
    mismatches = evaluate_transition(ocr, legacy_sms)
    hard = hard_conflicts(mismatches)
    assert len(hard) == 1
    gap = hard[0]
    assert gap.code == MismatchCode.COMPLIANCE
    assert gap.severity == MismatchSeverity.HARD_CONFLICT
    assert gap.resolvable is False
    assert gap.adapter_kind is None
    assert "gdpr" in gap.description

    # Both directions are gaps when standards differ in either direction.
    both = _aspect(
        "legacy-erp-bridge",
        auth="jwt",
        data_format="xml",
        idem=True,
        rate=30,
        tier="high",
        compliance=("pci_dss", "soc2"),
    )
    assert hard_conflicts(evaluate_transition(ocr, both))
    assert hard_conflicts(evaluate_transition(both, ocr))
    # A downstream target with a superset of standards is fine...
    assert (
        hard_conflicts(
            evaluate_transition(
                _aspect("a", compliance=("gdpr",)), _aspect("b", compliance=("gdpr", "soc2"))
            )
        )
        == []
    )
    # ...but dropping a standard downstream is always a hard gap.
    assert hard_conflicts(
        evaluate_transition(
            _aspect("a", compliance=("gdpr", "soc2")), _aspect("b", compliance=("gdpr",))
        )
    )


def test_mismatch_order_is_deterministic() -> None:
    ocr = _aspect(
        "invoice-ocr",
        auth="oauth2",
        data_format="json",
        idem=False,
        rate=120,
        tier="low",
        compliance=("gdpr",),
    )
    legacy = _aspect(
        "legacy-erp-bridge",
        auth="jwt",
        data_format="xml",
        idem=True,
        rate=30,
        tier="high",
        compliance=("pci_dss", "soc2"),
    )
    codes = [m.code for m in evaluate_transition(ocr, legacy)]
    assert codes == [
        MismatchCode.DATA_FORMAT,
        MismatchCode.AUTHENTICATION,
        MismatchCode.IDEMPOTENCY_GAP,
        MismatchCode.RATE_LIMIT_DROP,
        MismatchCode.LATENCY_TIER_DEGRADED,
        MismatchCode.COMPLIANCE,
    ]
    assert codes == [m.code for m in evaluate_transition(ocr, legacy)]


def test_constraint_evaluation_flag_summary() -> None:
    aspects = _aspect(
        auth="jwt", data_format="xml", idem=False, rate=30, tier="high", compliance=("soc2",)
    )
    constraints = AspectConstraints(
        required_compliance=["gdpr"],
        allowed_authentication=[AuthenticationType.OAUTH2, AuthenticationType.API_KEY],
    )
    evaluation = evaluate_constraints(constraints, aspects)
    assert evaluation.eligible is False
    assert evaluation.score == 0.0
    assert len(evaluation.hard_failures) == 2


# ---------------------------------------------------------------------------
# Aspect weaver
# ---------------------------------------------------------------------------
def test_weaver_attaches_edge_and_dedupes_node_scoped_adapters(
    make_plan_node, records_by_id
) -> None:
    ocr = make_plan_node(records_by_id["invoice-ocr"], "n1")
    summarizer = make_plan_node(records_by_id["text-summarizer"], "n2")
    alert = make_plan_node(records_by_id["alert-dispatcher"], "n3")

    weaver = AspectWeaver(api_key_header="X-API-Key")
    node_keys: set[tuple[str, str]] = set()

    mismatches = evaluate_transition(ocr.aspects, summarizer.aspects)
    woven_1, warnings_1 = weaver.weave_edge(
        edge_id="e1",
        source=ocr,
        target=summarizer,
        mismatches=mismatches,
        node_guard_keys=node_keys,
    )
    assert warnings_1 == []  # no idempotency risk: summarizer is not idempotent, OCR is not either
    kinds_1 = [w.kind for w in woven_1]
    assert kinds_1 == [
        WovenAspectKind.AUTH_BRIDGE,
        WovenAspectKind.RATE_LIMIT_GUARD,
        WovenAspectKind.TIMEOUT_BUDGET,
    ]
    auth_bridge = woven_1[0]
    assert auth_bridge.attach_to == "edge"
    assert auth_bridge.source_node_id == "n1" and auth_bridge.target_node_id == "n2"
    assert auth_bridge.config["strategy"] == "inject_api_key"
    assert auth_bridge.config["from_auth"] == "oauth2"
    assert auth_bridge.config["to_auth"] == "api_key"
    assert auth_bridge.config["target_header"] == "X-API-Key"
    assert auth_bridge.config["credential_setting"] == "AUTH_API_KEY"
    rate_guard = woven_1[1]
    assert rate_guard.attach_to == "node"
    assert rate_guard.source_node_id is None and rate_guard.target_node_id == "n2"
    assert rate_guard.config["requests_per_minute"] == 60
    assert rate_guard.config["burst"] == 10
    assert rate_guard.config["upstream_requests_per_minute"] == 120
    timeout_guard = woven_1[2]
    assert timeout_guard.config["timeout_seconds"] == 5.0
    assert timeout_guard.config["from_tier"] == "low"
    assert timeout_guard.config["to_tier"] == "medium"

    # A second edge into the same node must not duplicate node-scoped guards.
    mismatches_2 = evaluate_transition(ocr.aspects, summarizer.aspects)
    woven_2, _ = weaver.weave_edge(
        edge_id="e2",
        source=ocr,
        target=summarizer,
        mismatches=mismatches_2,
        node_guard_keys=node_keys,
    )
    assert [w.kind for w in woven_2] == [WovenAspectKind.AUTH_BRIDGE]
    assert woven_2[0].config["edge_id"] == "e2"
    all_ids = [w.id for w in woven_1 + woven_2]
    assert len(set(all_ids)) == len(all_ids) == 4
    assert all(identifier.startswith("w") for identifier in all_ids)

    # summarizer (api_key, non-idempotent) -> alert-dispatcher (api_key, idempotent): only node guard.
    woven_3, _ = weaver.weave_edge(
        edge_id="e3",
        source=summarizer,
        target=alert,
        mismatches=evaluate_transition(summarizer.aspects, alert.aspects),
        node_guard_keys=node_keys,
    )
    assert [w.kind for w in woven_3] == [WovenAspectKind.IDEMPOTENCY_GUARD]
    assert woven_3[0].attach_to == "node" and woven_3[0].target_node_id == "n3"
    assert woven_3[0].config["key_header"] == "Idempotency-Key"
    # auth_bridge for oauth2 -> jwt uses the Authorization header and token exchange strategy.
    jwt_aspect = _aspect("jwt-svc", auth="jwt")
    jwt_account = make_plan_node(records_by_id["alert-dispatcher"], "n4", aspects=jwt_aspect)
    woven_4, _ = weaver.weave_edge(
        edge_id="e4",
        source=ocr,
        target=jwt_account,
        mismatches=evaluate_transition(ocr.aspects, jwt_aspect),
        node_guard_keys=node_keys,
    )
    bridge = next(w for w in woven_4 if w.kind == WovenAspectKind.AUTH_BRIDGE)
    assert bridge.config["strategy"] == "token_exchange_oauth2_to_jwt"
    assert bridge.config["target_header"] == "Authorization"
    assert bridge.config["credential_setting"] == "AUTH_JWT_TOKEN"


def test_weaver_reports_warnings_and_rejects_hard_conflicts(make_plan_node, records_by_id) -> None:
    tax = make_plan_node(records_by_id["tax-id-validator"], "n1")  # idempotent
    summarizer = make_plan_node(records_by_id["text-summarizer"], "n2")  # not idempotent
    weaver = AspectWeaver(api_key_header="X-API-Key")
    woven, warnings = weaver.weave_edge(
        edge_id="e1",
        source=tax,
        target=summarizer,
        mismatches=evaluate_transition(tax.aspects, summarizer.aspects),
        node_guard_keys=set(),
    )
    assert len(warnings) == 1
    assert "IDEMPOTENCY_RISK" in warnings[0]
    assert WovenAspectKind.IDEMPOTENCY_GUARD not in [w.kind for w in woven]

    ocr = make_plan_node(records_by_id["invoice-ocr"], "n1")
    legacy = make_plan_node(records_by_id["legacy-erp-bridge"], "n2")
    with pytest.raises(AspectConflictError) as excinfo:
        weaver.weave_edge(
            edge_id="e2",
            source=ocr,
            target=legacy,
            mismatches=evaluate_transition(ocr.aspects, legacy.aspects),
            node_guard_keys=set(),
        )
    assert excinfo.value.code == "aspect_conflict"
    assert "COMPLIANCE_GAP" in str(excinfo.value)


def test_constraint_guards_cover_non_idempotent_nodes_only(make_plan_node, records_by_id) -> None:
    ocr = make_plan_node(records_by_id["invoice-ocr"], "n1")  # non-idempotent
    tax = make_plan_node(records_by_id["tax-id-validator"], "n2")  # idempotent
    weaver = AspectWeaver()
    node_keys: set[tuple[str, str]] = set()
    first = weaver.weave_constraint_guards(
        nodes=[ocr, tax],
        constraints=AspectConstraints(require_idempotency=True),
        node_guard_keys=node_keys,
    )
    assert [w.target_node_id for w in first] == ["n1"]
    guard = first[0]
    assert guard.kind == WovenAspectKind.IDEMPOTENCY_GUARD
    assert guard.attach_to == "node"
    assert guard.config["source"] == "constraint:require_idempotency"
    assert guard.code == MismatchCode.IDEMPOTENCY_GAP
    # Already-guarded node is not wrapped twice.
    second = weaver.weave_constraint_guards(
        nodes=[ocr, tax],
        constraints=AspectConstraints(require_idempotency=True),
        node_guard_keys=node_keys,
    )
    assert second == []
    # No constraint -> no guards.
    assert (
        weaver.weave_constraint_guards(
            nodes=[ocr], constraints=AspectConstraints(), node_guard_keys=set()
        )
        == []
    )
