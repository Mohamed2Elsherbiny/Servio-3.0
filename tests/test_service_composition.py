"""Tests for the composition engine: schema matching, DAG validation, planning and execution."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from jsonschema import Draft202012Validator
from pydantic import SecretStr
from servio.aspects.models import (
    CapabilityModel,
    CompatibilityAspect,
    FunctionalAspect,
    GovernanceAspect,
    OperationalAspect,
)
from servio.composition.executor import (
    PlanExecutor,
    decode_xml_payload,
    encode_xml_payload,
    generate_mock_payload,
)
from servio.composition.graph_builder import CompositionEngine, CompositionGraphBuilder
from servio.composition.schema_matcher import (
    SchemaMatcher,
    cast_value,
    flatten_schema_fields,
    name_token_overlap,
    type_compatible,
)
from servio.core.contracts import RuntimeFeedbackRecord
from servio.core.exceptions import (
    CompositionError,
    CompositionSearchError,
    CycleDetectedError,
    ExecutionCheckpointNotFoundError,
    ExecutionError,
    ExecutionInputError,
    MissingCredentialError,
    NoFeasiblePlanError,
    PlanValidationError,
    SchemaUnsupportedError,
    SchemaValidationError,
    UnsupportedTransformError,
)
from servio.core.models import (
    AspectConstraints,
    AuthenticationType,
    CompositionPlan,
    DataFormat,
    ExecutionLevel,
    FieldSpec,
    FusionWeights,
    NodeTrace,
    PlanNode,
    ServiceRecord,
    SubTask,
    WovenAspectKind,
    new_id,
    utc_now,
)
from servio.retrieval.hybrid_ranker import HybridRanker
from servio.retrieval.wordnet_scorer import WordNetScorer

if TYPE_CHECKING:
    from servio.core.config import Settings

DEMO_QUERY = "Extract text from an uploaded invoice, validate tax ID, and send a summary alert"


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def wordnet() -> WordNetScorer:
    return WordNetScorer(metric="wup", floor=0.45)


@pytest.fixture(scope="module")
def matcher(wordnet: WordNetScorer) -> SchemaMatcher:
    return SchemaMatcher(wordnet)


@pytest.fixture
def engine(settings: Settings, matcher: SchemaMatcher) -> CompositionEngine:
    return CompositionEngine(settings=settings, matcher=matcher)


def _demo_subtasks() -> list[SubTask]:
    descriptions = [
        "extract text from an uploaded invoice",
        "validate tax ID",
        "summarize the extracted invoice text",
        "send a summary alert notification",
    ]
    return [
        SubTask(
            id=f"st-{index + 1}",
            description=text,
            action=text.split()[0],
            obj=" ".join(text.split()[1:]),
            order=index,
        )
        for index, text in enumerate(descriptions)
    ]


def _demo_candidates(records_by_id, make_candidate) -> dict[str, list]:
    spec = {
        "st-1": [("invoice-ocr", 0.72), ("invoice-archiver", 0.55), ("text-summarizer", 0.54)],
        "st-2": [
            ("tax-id-validator", 0.70),
            ("text-summarizer", 0.56),
            ("legacy-erp-bridge", 0.47),
        ],
        "st-3": [("invoice-ocr", 0.67), ("text-summarizer", 0.61), ("invoice-archiver", 0.60)],
        "st-4": [
            ("alert-dispatcher", 0.69),
            ("text-summarizer", 0.57),
            ("contact-directory", 0.54),
        ],
    }
    return {
        subtask_id: [
            make_candidate(records_by_id[service_id], score, subtask_id=subtask_id)
            for service_id, score in items
        ]
        for subtask_id, items in spec.items()
    }


@pytest.fixture
def demo_plan(engine: CompositionEngine, records_by_id, make_candidate) -> CompositionPlan:
    subtasks = _demo_subtasks()
    candidates = _demo_candidates(records_by_id, make_candidate)
    return engine.compose(
        query=DEMO_QUERY, subtasks=subtasks, candidates=candidates, constraints=AspectConstraints()
    )


def _single_node_plan(node: PlanNode) -> CompositionPlan:
    return CompositionPlan(
        plan_id=new_id("plan"),
        query="single node test",
        nodes=[node],
        edges=[],
        woven_aspects=[],
        execution_order=[ExecutionLevel(level=0, node_ids=[node.id])],
        unmet_constraints=[],
        confidence_score=0.9,
    )


def _fallback_ready_record(make_record, service_id: str, base_url: str):
    input_fields = [FieldSpec(path="request", name="request", type="string", required=False)]
    output_fields = [FieldSpec(path="result", name="result", type="string", required=False)]
    record = make_record(
        service_id=service_id,
        auth="none",
        idempotency=True,
        input_fields=input_fields,
        output_fields=output_fields,
    )
    endpoint = record.endpoints[0].model_copy(
        update={
            "input_schema": {
                "type": "object",
                "properties": {"request": {"type": "string"}},
                "additionalProperties": False,
            },
            "output_schema": {
                "type": "object",
                "properties": {"result": {"type": "string"}},
                "additionalProperties": False,
            },
        }
    )
    return record.model_copy(update={"base_url": base_url, "endpoints": [endpoint]})


def _real_settings(settings: Settings, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "auth_api_key": SecretStr("test-api-key"),
        "auth_oauth2_token": SecretStr("oauth2-token"),
        "auth_jwt_token": SecretStr("jwt-token"),
        "retry_backoff_seconds": 0.0,
        "http_max_attempts": 2,
    }
    values.update(overrides)
    return settings.model_copy(update=values)


# ---------------------------------------------------------------------------
# Schema matcher
# ---------------------------------------------------------------------------
def test_flatten_schema_fields_handles_nesting_required_and_defaults() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "meta": {
                "type": "object",
                "properties": {
                    "tag": {"type": "string"},
                    "count": {"type": "integer", "default": 3},
                },
                "required": ["tag"],
            },
            "optional_obj": {
                "type": "object",
                "properties": {"x": {"type": "string"}},
                "required": ["x"],
            },
            "tags": {"type": "array", "items": {"type": "string"}},
            "free": {"type": "object"},
            "kind": {"type": "string", "enum": ["a", "b"], "default": "a"},
        },
        "required": ["id", "meta", "tags"],
        "additionalProperties": False,
    }
    fields = flatten_schema_fields(schema)
    by_path = {field.path: field for field in fields}
    assert list(by_path) == [
        "id",
        "meta.tag",
        "meta.count",
        "optional_obj.x",
        "tags",
        "free",
        "kind",
    ]
    assert by_path["id"].type == "string" and by_path["id"].required is True
    # tag is required inside a required parent -> required; count is not required.
    assert by_path["meta.tag"].required is True
    assert by_path["meta.count"].required is False
    assert by_path["meta.count"].has_default is True and by_path["meta.count"].default == 3
    # required child inside an optional parent stays optional.
    assert by_path["optional_obj.x"].required is False
    assert by_path["tags"].type == "array" and by_path["tags"].items_type == "string"
    assert by_path["free"].type == "object" and by_path["free"].required is False
    assert by_path["kind"].enum == ["a", "b"] and by_path["kind"].has_default is True
    assert by_path["kind"].default == "a"


def test_flatten_resolves_local_refs_and_rejects_bad_schemas() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"tax": {"$ref": "#/$defs/TaxId"}},
        "required": ["tax"],
        "$defs": {
            "TaxId": {
                "type": "object",
                "properties": {"value": {"type": "string", "description": "VAT number"}},
                "required": ["value"],
            }
        },
    }
    fields = flatten_schema_fields(schema)
    assert [(f.path, f.type, f.required, f.description) for f in fields] == [
        ("tax.value", "string", True, "VAT number")
    ]

    with pytest.raises(SchemaValidationError) as excinfo:
        flatten_schema_fields({"type": "not-a-type"})
    assert excinfo.value.code == "schema_validation_error"
    assert "not a valid JSON Schema" in str(excinfo.value)

    with pytest.raises(SchemaUnsupportedError):
        flatten_schema_fields({"type": "object"})  # no declared properties
    with pytest.raises(SchemaUnsupportedError) as excinfo:
        flatten_schema_fields(
            {
                "type": "object",
                "properties": {"x": {"oneOf": [{"type": "string"}, {"type": "integer"}]}},
            }
        )
    assert "oneOf" in str(excinfo.value)
    with pytest.raises(SchemaUnsupportedError):
        flatten_schema_fields(
            {"type": "object", "properties": {"x": {"$ref": "https://example.com/remote.json"}}}
        )
    recursive: dict[str, Any] = {
        "type": "object",
        "properties": {"child": {"$ref": "#/$defs/Node"}},
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {"child": {"$ref": "#/$defs/Node"}},
            }
        },
    }
    with pytest.raises(SchemaUnsupportedError) as excinfo:
        flatten_schema_fields(recursive)
    assert "recursive" in str(excinfo.value)
    with pytest.raises(SchemaValidationError):
        flatten_schema_fields("not a schema")  # type: ignore[arg-type]


def test_name_overlap_type_compatibility_and_casting() -> None:
    assert name_token_overlap("valid", "tax_valid") == pytest.approx(0.875)
    assert name_token_overlap("tax_id", "tax_valid") == pytest.approx(0.75 * 0.5 + 0.25 * (1 / 3))
    assert name_token_overlap("tax_id", "tax_id") == 1.0
    assert name_token_overlap("amount", "recipient") == 0.0
    assert name_token_overlap("taxId", "tax_id") == 1.0  # camelCase splits too

    assert type_compatible("string", "string") == (True, False)
    assert type_compatible("integer", "number") == (True, False)
    assert type_compatible("integer", "string") == (True, True)
    assert type_compatible("boolean", "string") == (True, True)
    assert type_compatible("string", "boolean") == (False, False)
    assert type_compatible("array", "string") == (False, False)
    assert type_compatible("object", "string") == (False, False)

    assert cast_value(5, "integer", "string") == "5"
    assert cast_value(True, "boolean", "string") == "true"
    assert cast_value(False, "boolean", "string") == "false"
    assert cast_value(3, "integer", "number") == 3
    with pytest.raises(UnsupportedTransformError):
        cast_value("text", "string", "boolean")


def test_schema_matcher_maps_fields_with_rules_and_type_fallback(
    matcher: SchemaMatcher, records_by_id
) -> None:
    ocr = records_by_id["invoice-ocr"].endpoints[0]
    tax = records_by_id["tax-id-validator"].endpoints[0]
    summarizer = records_by_id["text-summarizer"].endpoints[0]

    # summarizer inputs <- tax-validator outputs
    result = matcher.build_mappings(
        source_node_id="n2",
        target_node_id="n3",
        source_fields=tax.output_fields,
        target_fields=summarizer.input_fields,
        allow_type_fallback=False,
    )
    by_target = {mapping.target_path: mapping for mapping in result.mappings}
    assert set(by_target) == {"tax_id", "tax_valid"}
    assert by_target["tax_id"].rule == "exact_name"
    assert by_target["tax_id"].transform == "identity"
    assert by_target["tax_id"].confidence == 1.0
    assert by_target["tax_valid"].rule == "name_token_overlap"
    assert by_target["tax_valid"].confidence == pytest.approx(0.875)
    assert by_target["tax_valid"].source_path == "valid"
    assert by_target["tax_valid"].transform == "rename"
    # The summarizer's required `text` input cannot be supplied by the tax-validator.
    assert [field.path for field in result.unresolved_required] == ["text"]

    # Required `text` maps from OCR exactly; max_words has no source and is only defaulted.
    result = matcher.build_mappings(
        source_node_id="n1",
        target_node_id="n3",
        source_fields=ocr.output_fields,
        target_fields=summarizer.input_fields,
    )
    assert [(m.target_path, m.source_path, m.rule) for m in result.mappings] == [
        ("text", "text", "exact_name"),
        ("tax_id", "extracted_fields.tax_id", "exact_name"),
    ]
    assert result.unresolved_required == []  # text was mapped; optional max_words is not required

    # Type fallback is best-effort, flagged semantic_fallback, and can be disabled.
    source_fields = [FieldSpec(path="blob", name="blob", type="string", required=True)]
    target_fields = [FieldSpec(path="message", name="message", type="string", required=True)]
    fallback = matcher.build_mappings(
        source_node_id="n1",
        target_node_id="n2",
        source_fields=source_fields,
        target_fields=target_fields,
    )
    assert len(fallback.mappings) == 1
    mapping = fallback.mappings[0]
    assert (mapping.rule, mapping.transform, mapping.confidence) == (
        "type_fallback",
        "semantic_fallback",
        0.5,
    )
    assert fallback.unresolved_required == []
    strict = matcher.build_mappings(
        source_node_id="n1",
        target_node_id="n2",
        source_fields=source_fields,
        target_fields=target_fields,
        allow_type_fallback=False,
    )
    assert strict.mappings == []
    assert [f.path for f in strict.unresolved_required] == ["message"]

    # Casting is recorded when the types differ but are compatible.
    cast_result = matcher.build_mappings(
        source_node_id="n1",
        target_node_id="n2",
        source_fields=[
            FieldSpec(path="word_count", name="word_count", type="integer", required=True)
        ],
        target_fields=[
            FieldSpec(path="word_count", name="word_count", type="string", required=True)
        ],
    )
    assert cast_result.mappings[0].transform == "cast"
    assert cast_result.mappings[0].rule == "exact_name"

    # Optional fields below the confidence floor are left unmapped: "language" -> "message"
    # is a weak WordNet synonym (confidence ~0.675 < 0.70 optional floor).
    optional_result = matcher.build_mappings(
        source_node_id="n1",
        target_node_id="n2",
        source_fields=[FieldSpec(path="language", name="language", type="string", required=True)],
        target_fields=[FieldSpec(path="message", name="message", type="string", required=False)],
    )
    assert optional_result.mappings == []
    assert optional_result.unresolved_required == []
    # ...but required fields accept that lexical synonym at full confidence.
    required_result = matcher.build_mappings(
        source_node_id="n1",
        target_node_id="n2",
        source_fields=[FieldSpec(path="language", name="language", type="string", required=True)],
        target_fields=[FieldSpec(path="message", name="message", type="string", required=True)],
    )
    assert required_result.mappings[0].rule == "lexical_synonym"
    assert required_result.mappings[0].confidence == pytest.approx(0.675, abs=0.005)


# ---------------------------------------------------------------------------
# DAG builder
# ---------------------------------------------------------------------------
def test_graph_builder_levels_and_cycle_rejection() -> None:
    builder = CompositionGraphBuilder(["n1", "n2", "n3", "n10"])
    builder.add_edge("n1", "n2", data={"tag": "a"})
    builder.add_edge("n1", "n3")
    assert builder.is_acyclic() is True
    assert builder.edge_data("n1", "n2") == {"tag": "a"}
    levels = builder.execution_levels()
    # n10 has no predecessors, so it belongs to level 0; n2 and n3 depend on n1.
    assert [(level.level, level.node_ids) for level in levels] == [
        (0, ["n1", "n10"]),
        (1, ["n2", "n3"]),
    ]
    # Kahn's algorithm with natural node ordering: n1, then n2/n3 unlock before n10 is chosen last.
    assert builder.topological_order() == ["n1", "n2", "n3", "n10"]

    with pytest.raises(CycleDetectedError) as excinfo:
        builder.add_edge("n2", "n1")
    cycle = excinfo.value.details["cycle"]
    assert cycle[0] == "n2" and cycle[-1] == "n2"
    assert set(cycle) == {"n1", "n2"}
    assert "would create a cycle" in str(excinfo.value)
    assert builder.is_acyclic() is True
    assert builder.has_edge("n2", "n1") is False

    with pytest.raises(CycleDetectedError):
        builder.add_edge("n3", "n3")
    with pytest.raises(CompositionError):
        builder.add_edge("n1", "n2")  # duplicate
    with pytest.raises(CompositionError):
        builder.add_edge("n1", "n404")
    with pytest.raises(CompositionError):
        builder.add_node("n1")
    with pytest.raises(CompositionError):
        builder.would_create_cycle("n1", "n404")

    # Tampering with the underlying graph is still caught by verify_acyclic / levels.
    builder.add_edge("n3", "n2")  # n1->n3->n2 and n1->n2: still acyclic
    assert builder.is_acyclic() is True
    builder.graph.add_edge("n2", "n3")  # force a 2-cycle
    assert builder.is_acyclic() is False
    with pytest.raises(CycleDetectedError) as excinfo:
        builder.verify_acyclic()
    assert excinfo.value.code == "cycle_detected"
    with pytest.raises(CycleDetectedError):
        builder.execution_levels()
    with pytest.raises(CompositionError):
        CompositionGraphBuilder(["a", "a"])


# ---------------------------------------------------------------------------
# Composition engine
# ---------------------------------------------------------------------------
def test_demo_plan_has_expected_dag_mappings_and_woven_aspects(demo_plan: CompositionPlan) -> None:
    plan = demo_plan
    assert plan.plan_id.startswith("plan_")
    assert plan.query == DEMO_QUERY
    assert [node.id for node in plan.nodes] == ["n1", "n2", "n3", "n4"]
    assert [node.service_id for node in plan.nodes] == [
        "invoice-ocr",
        "tax-id-validator",
        "text-summarizer",
        "alert-dispatcher",
    ]
    assert [node.registry for node in plan.nodes] == [
        "finance",
        "finance",
        "engagement",
        "engagement",
    ]
    assert [node.operation_id for node in plan.nodes] == [
        "extractInvoiceText",
        "verifyTaxId",
        "condenseBrief",
        "dispatchAlert",
    ]
    assert [node.candidate_score for node in plan.nodes] == pytest.approx([0.72, 0.70, 0.61, 0.69])

    # Execution levels are the four sequential stages.
    assert [(level.level, level.node_ids) for level in plan.execution_order] == [
        (0, ["n1"]),
        (1, ["n2"]),
        (2, ["n3"]),
        (3, ["n4"]),
    ]

    # Bindings: required external inputs, schema defaults as constants, optional external fields.
    def bindings(node_id: str) -> list[tuple[str, str, Any, bool]]:
        node = plan.node(node_id)
        return [(b.target_path, b.kind, b.value, b.required) for b in node.bindings]

    assert bindings("n1") == [
        ("content_base64", "external", None, True),
        ("mime_type", "constant", "application/pdf", False),
        ("language", "constant", "en", False),
    ]
    assert bindings("n2") == [("country_code", "external", None, False)]
    assert bindings("n3") == [("max_words", "constant", 80, False)]
    assert bindings("n4") == [
        ("recipient", "external", None, True),
        ("channel", "constant", "email", False),
        ("subject", "constant", "Servio workflow alert", False),
    ]

    edges = {edge.id: edge for edge in plan.edges}
    assert list(edges) == ["e1", "e2", "e3", "e4"]
    assert [(edge.source_node_id, edge.target_node_id) for edge in plan.edges] == [
        ("n1", "n2"),
        ("n1", "n3"),
        ("n2", "n3"),
        ("n3", "n4"),
    ]

    def mapping_tuples(edge_id: str) -> list[tuple[str, str, str, str, float]]:
        return [
            (m.source_path, m.target_path, m.transform, m.rule, m.confidence)
            for m in edges[edge_id].mappings
        ]

    assert mapping_tuples("e1") == [
        ("extracted_fields.tax_id", "tax_id", "rename", "exact_name", 1.0)
    ]
    assert mapping_tuples("e2") == [("text", "text", "identity", "exact_name", 1.0)]
    assert mapping_tuples("e3") == [
        ("tax_id", "tax_id", "identity", "exact_name", 1.0),
        ("valid", "tax_valid", "rename", "name_token_overlap", 0.875),
    ]
    assert mapping_tuples("e4") == [("summary", "message", "rename", "lexical_synonym", 0.72)]

    # Aspect mismatch codes per edge (deterministic order from evaluate_transition).
    edge_codes = {
        edge_id: [m.code.value for m in edge.mismatches] for edge_id, edge in edges.items()
    }
    assert edge_codes["e1"] == ["AUTHENTICATION_MISMATCH", "IDEMPOTENCY_GAP"]
    assert edge_codes["e2"] == [
        "AUTHENTICATION_MISMATCH",
        "RATE_LIMIT_DROP",
        "LATENCY_TIER_DEGRADED",
    ]
    assert edge_codes["e3"] == ["IDEMPOTENCY_RISK", "RATE_LIMIT_DROP", "LATENCY_TIER_DEGRADED"]
    assert edge_codes["e4"] == ["IDEMPOTENCY_GAP"]

    woven = {woven.id: woven for woven in plan.woven_aspects}
    assert list(woven) == ["w1", "w2", "w3", "w4", "w5", "w6"]
    assert [
        (w.kind, w.attach_to, w.source_node_id, w.target_node_id) for w in plan.woven_aspects
    ] == [
        (WovenAspectKind.AUTH_BRIDGE, "edge", "n1", "n2"),
        (WovenAspectKind.IDEMPOTENCY_GUARD, "node", None, "n2"),
        (WovenAspectKind.AUTH_BRIDGE, "edge", "n1", "n3"),
        (WovenAspectKind.RATE_LIMIT_GUARD, "node", None, "n3"),
        (WovenAspectKind.TIMEOUT_BUDGET, "node", None, "n3"),
        (WovenAspectKind.IDEMPOTENCY_GUARD, "node", None, "n4"),
    ]
    assert woven["w1"].config["strategy"] == "inject_api_key"
    assert (
        woven["w1"].config["from_auth"] == "oauth2" and woven["w1"].config["to_auth"] == "api_key"
    )
    assert woven["w2"].config["key_header"] == "Idempotency-Key"
    assert woven["w4"].config["requests_per_minute"] == 60 and woven["w4"].config["burst"] == 10
    assert woven["w5"].config["timeout_seconds"] == 5.0
    assert edges["e1"].woven_aspect_ids == ["w1"]
    assert edges["e2"].woven_aspect_ids == ["w3"]
    assert edges["e3"].woven_aspect_ids == []
    assert edges["e4"].woven_aspect_ids == []

    # Explainability: the duplicate OCR combination was skipped, the risk warning recorded.
    assert len(plan.rejections) == 1
    rejection = plan.rejections[0]
    assert rejection.code == "duplicate_service"
    assert rejection.selection == {
        "st-1": "invoice-ocr",
        "st-2": "tax-id-validator",
        "st-3": "invoice-ocr",
        "st-4": "alert-dispatcher",
    }
    assert plan.unmet_constraints == []
    assert len(plan.warnings) == 1 and "IDEMPOTENCY_RISK" in plan.warnings[0]
    assert "not idempotent" in plan.warnings[0]

    # Confidence formula: 0.6*mean(candidate) + 0.4*mean(mapping) - min(0.2, 0.02*woven + 0.01*unmet).
    mean_candidate = (0.72 + 0.70 + 0.61 + 0.69) / 4
    mean_mapping = (1.0 + 1.0 + 1.0 + 0.875 + 0.72) / 5
    expected_confidence = 0.6 * mean_candidate + 0.4 * mean_mapping - 0.02 * 6
    assert plan.confidence_score == pytest.approx(expected_confidence, abs=1e-4)
    assert 0.0 <= plan.confidence_score <= 1.0


def test_compliance_conflict_is_rejected_and_falls_back_to_alternative(
    engine: CompositionEngine, records_by_id, make_candidate
) -> None:
    subtasks = [
        SubTask(
            id="st-1",
            description="extract text from an uploaded invoice",
            action="extract",
            obj="text",
            order=0,
        ),
        SubTask(
            id="st-2",
            description="send an SMS alert message",
            action="send",
            obj="SMS alert",
            order=1,
        ),
    ]
    candidates = {
        "st-1": [
            make_candidate(records_by_id["invoice-ocr"], 0.70, subtask_id="st-1"),
            make_candidate(records_by_id["invoice-archiver"], 0.50, subtask_id="st-1"),
        ],
        "st-2": [
            make_candidate(records_by_id["legacy-sms-gateway"], 0.80, subtask_id="st-2"),
            make_candidate(records_by_id["alert-dispatcher"], 0.60, subtask_id="st-2"),
        ],
    }
    plan = engine.compose(
        query="extract invoice then send SMS alert", subtasks=subtasks, candidates=candidates
    )

    # Highest-scoring combination (OCR + legacy-sms) violates GDPR compliance; fallback picks alert-dispatcher.
    assert [node.service_id for node in plan.nodes] == ["invoice-ocr", "alert-dispatcher"]
    assert len(plan.rejections) == 1
    rejection = plan.rejections[0]
    assert rejection.code == "aspect_conflict"
    assert rejection.selection == {"st-1": "invoice-ocr", "st-2": "legacy-sms-gateway"}
    assert "COMPLIANCE_GAP" in rejection.reason
    assert "gdpr" in rejection.reason

    # The fallback still carries explicit data flow (OCR output -> alert message) plus adapters.
    assert len(plan.edges) == 1
    edge = plan.edges[0]
    assert (edge.source_node_id, edge.target_node_id) == ("n1", "n2")
    mapping = edge.mappings[0]
    assert mapping.target_path == "message"
    assert mapping.source_path == "language"
    assert mapping.rule == "lexical_synonym"
    assert mapping.confidence == pytest.approx(0.675, abs=0.005)
    assert [m.code.value for m in edge.mismatches] == [
        "AUTHENTICATION_MISMATCH",
        "IDEMPOTENCY_GAP",
        "LATENCY_TIER_DEGRADED",
    ]
    kinds = [(w.kind, w.attach_to, w.target_node_id) for w in plan.woven_aspects]
    assert kinds == [
        (WovenAspectKind.AUTH_BRIDGE, "edge", "n2"),
        (WovenAspectKind.IDEMPOTENCY_GUARD, "node", "n2"),
        (WovenAspectKind.TIMEOUT_BUDGET, "node", "n2"),
    ]
    assert edge.woven_aspect_ids == ["w1"]
    bindings = [(b.target_path, b.kind) for b in plan.node("n2").bindings]
    assert bindings == [("recipient", "external"), ("channel", "constant"), ("subject", "constant")]
    assert [(level.level, level.node_ids) for level in plan.execution_order] == [
        (0, ["n1"]),
        (1, ["n2"]),
    ]


def test_infeasible_combinations_raise_typed_errors(
    engine: CompositionEngine, records_by_id, make_candidate
) -> None:
    alert = records_by_id["alert-dispatcher"]
    subtask = SubTask(
        id="st-1", description="send an alert notification", action="send", obj="alert", order=0
    )

    # alert-dispatcher requires `message`, which is not an external binding field and has no source.
    with pytest.raises(NoFeasiblePlanError) as excinfo:
        engine.compose(
            query="send an alert",
            subtasks=[subtask],
            candidates={"st-1": [make_candidate(alert, 0.8, subtask_id="st-1")]},
        )
    assert excinfo.value.code == "no_feasible_plan"
    assert excinfo.value.details["evaluated_combinations"] == 1
    rejection = excinfo.value.details["rejections"][0]
    assert rejection["code"] == "unresolved_schema"
    assert "message" in rejection["reason"]

    # Caller hints turn `message` into an external binding.
    plan = engine.compose(
        query="send an alert",
        subtasks=[subtask],
        candidates={"st-1": [make_candidate(alert, 0.8, subtask_id="st-1")]},
        caller_inputs={"message": "Invoice 42 is overdue"},
    )
    assert [(b.target_path, b.kind, b.required) for b in plan.nodes[0].bindings] == [
        ("recipient", "external", True),
        ("message", "external", True),
        ("channel", "constant", False),
        ("subject", "constant", False),
    ]
    assert plan.edges == []
    assert [(level.level, level.node_ids) for level in plan.execution_order] == [(0, ["n1"])]

    # Only ineligible candidates -> no eligible candidates error.
    with pytest.raises(NoFeasiblePlanError) as excinfo:
        engine.compose(
            query="send an alert",
            subtasks=[subtask],
            candidates={"st-1": [make_candidate(alert, 0.8, subtask_id="st-1", eligible=False)]},
        )
    assert excinfo.value.details["subtasks_without_candidates"] == ["st-1"]

    # Empty task list.
    with pytest.raises(NoFeasiblePlanError):
        engine.compose(query="nothing", subtasks=[], candidates={})


def test_composer_hard_and_soft_constraints_and_search_bound(
    records_by_id, make_candidate, settings: Settings, matcher: SchemaMatcher
) -> None:
    engine = CompositionEngine(settings=settings, matcher=matcher)
    ocr = records_by_id["invoice-ocr"]
    subtask = SubTask(
        id="st-1", description="extract text from an invoice", action="extract", obj="text", order=0
    )

    # Hard constraint violated by the only candidate: evaluate_constraints is re-checked by the composer.
    with pytest.raises(NoFeasiblePlanError) as excinfo:
        engine.compose(
            query="extract invoice",
            subtasks=[subtask],
            candidates={"st-1": [make_candidate(ocr, 0.9, subtask_id="st-1")]},
            constraints=AspectConstraints(required_compliance=["hipaa"]),
        )
    rejection = excinfo.value.details["rejections"][0]
    assert rejection["code"] == "hard_constraint"
    assert "hipaa" in rejection["reason"]

    # Soft constraints: data format stays unmet; idempotency is mitigated by a woven guard.
    plan = engine.compose(
        query="extract invoice",
        subtasks=[subtask],
        candidates={"st-1": [make_candidate(ocr, 0.9, subtask_id="st-1")]},
        constraints=AspectConstraints(
            preferred_data_format=DataFormat.XML, require_idempotency=True
        ),
    )
    assert [(w.kind, w.target_node_id) for w in plan.woven_aspects] == [
        (WovenAspectKind.IDEMPOTENCY_GUARD, "n1")
    ]
    assert len(plan.unmet_constraints) == 1
    unmet = plan.unmet_constraints[0]
    assert (unmet.constraint, unmet.severity, unmet.node_id) == (
        "preferred_data_format",
        "soft",
        "n1",
    )
    assert any("mitigated by a woven idempotency guard" in warning for warning in plan.warnings)

    # Search bound: 2x2 combinations where the best one is rejected and max=1 -> CompositionSearchError.
    bounded_settings = settings.model_copy(update={"max_composition_combinations": 1})
    bounded_engine = CompositionEngine(settings=bounded_settings, matcher=matcher)
    subtasks = [
        SubTask(
            id="st-1",
            description="extract invoice text",
            action="extract",
            obj="invoice text",
            order=0,
        ),
        SubTask(id="st-2", description="send SMS alert", action="send", obj="SMS alert", order=1),
    ]
    candidates = {
        "st-1": [
            make_candidate(records_by_id["invoice-ocr"], 0.7),
            make_candidate(records_by_id["invoice-archiver"], 0.5),
        ],
        "st-2": [
            make_candidate(records_by_id["legacy-sms-gateway"], 0.8),
            make_candidate(records_by_id["alert-dispatcher"], 0.5),
        ],
    }
    with pytest.raises(CompositionSearchError) as excinfo:
        bounded_engine.compose(query="bounded", subtasks=subtasks, candidates=candidates)
    assert excinfo.value.code == "composition_search_exhausted"
    assert excinfo.value.details["evaluated_combinations"] == 1
    assert excinfo.value.details["total_combinations"] == 4
    assert excinfo.value.details["rejections"][0]["code"] == "aspect_conflict"

    # Single subtask OCR composes standalone with external inputs and schema defaults.
    single = engine.compose(
        query="extract invoice text",
        subtasks=[subtask],
        candidates={"st-1": [make_candidate(ocr, 0.8, subtask_id="st-1")]},
    )
    assert [(b.target_path, b.kind, b.value, b.required) for b in single.nodes[0].bindings] == [
        ("content_base64", "external", None, True),
        ("mime_type", "constant", "application/pdf", False),
        ("language", "constant", "en", False),
    ]
    assert single.confidence_score == pytest.approx(0.6 * 0.8 + 0.4 * 1.0, abs=1e-4)


# ---------------------------------------------------------------------------
# Executor: dry-run
# ---------------------------------------------------------------------------
async def test_dry_run_executes_demo_plan_with_deterministic_trace(
    demo_plan: CompositionPlan, settings: Settings
) -> None:
    executor = PlanExecutor(settings)
    result = await executor.execute(demo_plan, inputs={}, dry_run=True)
    assert result.status == "completed"
    assert result.dry_run is True
    assert result.error is None
    assert result.plan_id == demo_plan.plan_id
    assert result.execution_id.startswith("exec_")
    assert [trace.node_id for trace in result.node_traces] == ["n1", "n2", "n3", "n4"]
    assert [trace.level for trace in result.node_traces] == [0, 1, 2, 3]
    assert all(
        trace.status == "succeeded" and trace.dry_run is True for trace in result.node_traces
    )
    assert all(trace.duration_ms >= 0.0 for trace in result.node_traces)

    traces = {trace.node_id: trace for trace in result.node_traces}
    n1, n2, n3, n4 = (traces[f"n{i}"] for i in range(1, 5))

    assert n1.request_url == "http://localhost:8101/services/invoice-ocr/v1/documents/extract-text"
    assert n1.request_payload["content_base64"].startswith("Dry-run content base64")
    assert n1.request_payload["mime_type"] == "application/pdf"
    assert n1.request_payload["language"] == "en"
    assert n1.adaptations == []
    ocr_response = n1.response_payload
    assert ocr_response is not None
    assert ocr_response["confidence"] == 0.97
    assert ocr_response["extracted_fields"]["tax_id"].startswith("TAX-")
    assert ocr_response["extracted_fields"]["total_amount"] == 1250.0

    # n2 consumes OCR's extracted tax id; guard/auth adapters are recorded.
    assert n2.request_payload == {
        "tax_id": ocr_response["extracted_fields"]["tax_id"],
        "country_code": "DE",
    }
    assert n2.adaptations == [
        "edge e1 (n1->n2) auth_bridge: inject_api_key (oauth2 -> api_key, header X-API-Key)",
        "node n2 idempotency_guard: derive 'Idempotency-Key' (sha256(plan_id:node_id:canonical_payload))",
    ]
    tax_response = n2.response_payload
    assert tax_response is not None and tax_response["valid"] is True
    assert tax_response["tax_id"] == n2.request_payload["tax_id"]

    # n3 receives OCR text + validated tax fields and schema default max_words.
    assert n3.request_payload == {
        "text": ocr_response["text"],
        "tax_id": tax_response["tax_id"],
        "tax_valid": True,
        "max_words": 80,
    }
    assert n3.adaptations == [
        "edge e2 (n1->n3) auth_bridge: inject_api_key (oauth2 -> api_key, header X-API-Key)",
        "edge e3 (n2->n3) idempotency_risk: automatic retries disabled for non-idempotent target",
        "node n3 rate_limit_guard: 60 req/min burst 10 with exponential backoff",
        "node n3 timeout_budget: 5.0s (p95 1500ms, tier low -> medium)",
    ]
    summary_response = n3.response_payload
    assert summary_response is not None
    assert summary_response["word_count"] == 12

    # n4's message comes from the summary; recipient defaults to a deterministic mock.
    assert n4.request_payload["message"] == summary_response["summary"]
    assert n4.request_payload["channel"] == "email"
    assert n4.request_payload["subject"] == "Servio workflow alert"
    assert n4.request_payload["recipient"] == "Dry-run recipient from alert-dispatcher (89a3)"
    assert n4.adaptations == [
        "node n4 idempotency_guard: derive 'Idempotency-Key' (sha256(plan_id:node_id:canonical_payload))"
    ]
    alert_response = n4.response_payload
    assert alert_response is not None and alert_response["alert_id"].startswith("dryrun-alert-id-")

    # Sink outputs only, schema-valid.
    assert list(result.final_outputs) == ["n4"]
    assert result.final_outputs["n4"] == alert_response
    Draft202012Validator(demo_plan.node("n4").output_schema).validate(alert_response)

    # Determinism: a second run produces identical payloads and trace structure.
    second = await executor.execute(demo_plan, inputs={}, dry_run=True)
    signature = lambda res: [  # noqa: E731
        (t.node_id, t.status, t.request_url, t.request_payload, t.response_payload, t.adaptations)
        for t in res.node_traces
    ]
    assert signature(second) == signature(result)
    assert second.execution_id != result.execution_id

    # Caller inputs override external bindings (but not constants).
    overridden = await executor.execute(
        demo_plan,
        inputs={
            "content_base64": "BASE64DATA",
            "recipient": "ops@example.test",
            "mime_type": "image/png",
        },
        dry_run=True,
    )
    by_id = {trace.node_id: trace for trace in overridden.node_traces}
    assert by_id["n1"].request_payload["content_base64"] == "BASE64DATA"
    assert by_id["n1"].request_payload["mime_type"] == "application/pdf"
    assert by_id["n4"].request_payload["recipient"] == "ops@example.test"
    assert by_id["n4"].request_payload["message"] == by_id["n3"].response_payload["summary"]


async def test_mock_payloads_validate_for_all_sample_services(
    sample_records, make_plan_node
) -> None:
    seen = set()
    for record in sample_records:
        node = make_plan_node(record, "n1")
        payload = generate_mock_payload(node)
        Draft202012Validator(node.output_schema).validate(payload)
        assert generate_mock_payload(node) == payload  # deterministic
        seen.add(record.service_id)
        for key in payload:
            assert payload[key] is not None
    assert len(seen) == 8


# ---------------------------------------------------------------------------
# Executor: real-mode validation, retries, HTTP behaviour
# ---------------------------------------------------------------------------
async def test_real_mode_requires_credentials_and_inputs(
    demo_plan: CompositionPlan, settings: Settings
) -> None:
    executor = PlanExecutor(settings)  # no credentials configured
    with pytest.raises(MissingCredentialError) as excinfo:
        await executor.execute(
            demo_plan, inputs={"content_base64": "x", "recipient": "r@example.test"}, dry_run=False
        )
    assert excinfo.value.code == "missing_credential"
    missing = excinfo.value.details["missing_credentials"]
    assert any("SERVIO_AUTH_API_KEY" in item for item in missing)
    assert any("SERVIO_AUTH_OAUTH2_TOKEN" in item for item in missing)
    assert len(missing) == 4  # n1 oauth2 + n2/n3/n4 api_key

    real_executor = PlanExecutor(
        _real_settings(settings), transport=httpx.MockTransport(lambda request: httpx.Response(500))
    )
    with pytest.raises(ExecutionInputError) as excinfo:
        await real_executor.execute(demo_plan, inputs={}, dry_run=False)
    assert excinfo.value.code == "execution_input_error"
    missing_inputs = excinfo.value.details["missing_inputs"]
    assert len(missing_inputs) == 2
    assert any("content_base64" in item for item in missing_inputs)
    assert any("recipient" in item for item in missing_inputs)
    # Real mode does not silently mock missing inputs; dry-run still works with none.
    dry = await PlanExecutor(settings).execute(demo_plan, inputs={}, dry_run=True)
    assert dry.status == "completed"


async def test_real_mode_executes_demo_plan_with_headers_and_adapters(
    demo_plan: CompositionPlan, settings: Settings
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path.endswith("/v1/documents/extract-text"):
            return httpx.Response(
                200,
                json={
                    "document_id": "doc-1",
                    "text": "Invoice 42 total 1250",
                    "language": "en",
                    "confidence": 0.99,
                    "extracted_fields": {
                        "tax_id": "DE123",
                        "invoice_number": "INV-1",
                        "total_amount": 1250.0,
                    },
                },
            )
        if path.endswith("/v1/tax-ids/verify"):
            return httpx.Response(
                200,
                json={
                    "tax_id": "DE123",
                    "valid": True,
                    "country_code": "DE",
                    "registered_name": "Acme GmbH",
                    "checked_at": "2026-01-01T00:00:00Z",
                },
            )
        if path.endswith("/v1/briefs/condense"):
            return httpx.Response(
                200, json={"summary": "Invoice 42 from Acme GmbH; tax valid.", "word_count": 7}
            )
        if path.endswith("/v1/notifications/dispatch"):
            return httpx.Response(
                200,
                json={
                    "alert_id": "alert-1",
                    "status": "delivered",
                    "channel": "email",
                    "recipient": "ops@example.test",
                    "sent_at": "2026-01-01T00:00:01Z",
                },
            )
        return httpx.Response(404, text="unknown route")

    executor = PlanExecutor(_real_settings(settings), transport=httpx.MockTransport(handler))
    result = await executor.execute(
        demo_plan,
        inputs={"content_base64": "BASE64DATA", "recipient": "ops@example.test"},
        dry_run=False,
    )
    assert result.status == "completed"
    assert result.dry_run is False
    assert result.error is None
    assert all(
        trace.status == "succeeded" and trace.http_status == 200 for trace in result.node_traces
    )
    assert [request.url.path for request in seen] == [
        "/services/invoice-ocr/v1/documents/extract-text",
        "/services/tax-id-validator/v1/tax-ids/verify",
        "/services/text-summarizer/v1/briefs/condense",
        "/services/alert-dispatcher/v1/notifications/dispatch",
    ]
    ocr_request, tax_request, summary_request, alert_request = seen
    # n1: oauth2 bearer token, JSON payload with caller input + defaults.
    assert ocr_request.headers["authorization"] == "Bearer oauth2-token"
    assert ocr_request.headers["content-type"].startswith("application/json")
    assert "idempotency-key" not in ocr_request.headers
    assert json.loads(ocr_request.content) == {
        "content_base64": "BASE64DATA",
        "mime_type": "application/pdf",
        "language": "en",
    }
    # n2: api_key header + woven idempotency guard; tax_id came from the real OCR response.
    assert tax_request.headers["x-api-key"] == "test-api-key"
    assert len(tax_request.headers["idempotency-key"]) == 64
    assert json.loads(tax_request.content) == {"tax_id": "DE123"}
    # n3: api_key; no idempotency guard (risk warning only); receives OCR text + tax validation.
    assert summary_request.headers["x-api-key"] == "test-api-key"
    assert "idempotency-key" not in summary_request.headers
    assert json.loads(summary_request.content) == {
        "text": "Invoice 42 total 1250",
        "tax_id": "DE123",
        "tax_valid": True,
        "max_words": 80,
    }
    # n4: api_key + idempotency guard; message is the real summarizer output.
    assert alert_request.headers["x-api-key"] == "test-api-key"
    assert len(alert_request.headers["idempotency-key"]) == 64
    assert json.loads(alert_request.content) == {
        "message": "Invoice 42 from Acme GmbH; tax valid.",
        "recipient": "ops@example.test",
        "channel": "email",
        "subject": "Servio workflow alert",
    }
    assert result.final_outputs["n4"]["alert_id"] == "alert-1"
    assert result.final_outputs["n4"]["status"] == "delivered"
    assert {trace.node_id: trace.response_payload for trace in result.node_traces}["n3"] == {
        "summary": "Invoice 42 from Acme GmbH; tax valid.",
        "word_count": 7,
    }


async def test_real_mode_failure_marks_downstream_skipped(
    engine: CompositionEngine, records_by_id, make_candidate, settings: Settings
) -> None:
    subtasks = [
        SubTask(
            id="st-1",
            description="extract text from an uploaded invoice",
            action="extract",
            obj="text",
            order=0,
        ),
        SubTask(id="st-2", description="validate tax ID", action="validate", obj="tax ID", order=1),
    ]
    candidates = {
        "st-1": [make_candidate(records_by_id["invoice-ocr"], 0.7)],
        "st-2": [make_candidate(records_by_id["tax-id-validator"], 0.7)],
    }
    plan = engine.compose(query="extract then validate", subtasks=subtasks, candidates=candidates)
    assert [node.service_id for node in plan.nodes] == ["invoice-ocr", "tax-id-validator"]

    calls: list[str] = []

    def failing_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(503, text="upstream unavailable")

    executor = PlanExecutor(
        _real_settings(settings), transport=httpx.MockTransport(failing_handler)
    )
    result = await executor.execute(plan, inputs={"content_base64": "BASE64DATA"}, dry_run=False)
    # OCR is non-idempotent and has no woven guard, so it is attempted only once.
    assert len(calls) == 1
    assert result.status == "failed"
    assert result.error is not None and "node n1" in result.error
    traces = {trace.node_id: trace for trace in result.node_traces}
    assert traces["n1"].status == "failed"
    assert traces["n1"].http_status == 503
    assert "HTTP 503" in (traces["n1"].error or "")
    assert traces["n2"].status == "skipped"
    assert "upstream node(s) n1" in (traces["n2"].error or "")
    assert traces["n2"].request_payload == {}
    assert result.final_outputs == {}


async def test_real_mode_retries_only_idempotent_or_guarded_nodes(
    engine: CompositionEngine, records_by_id, make_candidate, settings: Settings
) -> None:
    subtask = SubTask(
        id="st-1", description="validate tax ID", action="validate", obj="tax ID", order=0
    )
    tax_plan = engine.compose(
        query="validate tax id",
        subtasks=[subtask],
        candidates={"st-1": [make_candidate(records_by_id["tax-id-validator"], 0.8)]},
    )
    tax_node = tax_plan.nodes[0]
    assert [(b.target_path, b.kind) for b in tax_node.bindings] == [
        ("tax_id", "external"),
        ("country_code", "external"),
    ]
    attempts = {"count": 0}

    def flaky_tax_handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(503, json={"error": "try again"})
        request_body = json.loads(request.content)
        assert request_body == {"tax_id": "DE123"}
        assert request.headers["x-api-key"] == "test-api-key"
        return httpx.Response(
            200,
            json={
                "tax_id": "DE123",
                "valid": True,
                "country_code": "DE",
                "registered_name": "Acme GmbH",
                "checked_at": "2026-01-01T00:00:00Z",
            },
        )

    executor = PlanExecutor(
        _real_settings(settings), transport=httpx.MockTransport(flaky_tax_handler)
    )
    result = await executor.execute(tax_plan, inputs={"tax_id": "DE123"}, dry_run=False)
    assert result.status == "completed"
    assert attempts["count"] == 2  # idempotent target retried after 503
    assert result.node_traces[0].http_status == 200
    assert result.final_outputs["n1"]["valid"] is True

    # Non-idempotent summarizer (no guard) is not retried and failing schema validation is loud.
    summarize_subtask = SubTask(
        id="st-1", description="summarize text", action="summarize", obj="text", order=0
    )
    summary_plan = engine.compose(
        query="summarize text",
        subtasks=[summarize_subtask],
        candidates={"st-1": [make_candidate(records_by_id["text-summarizer"], 0.8)]},
    )
    summary_calls = {"count": 0}

    def bad_summary_handler(request: httpx.Request) -> httpx.Response:
        summary_calls["count"] += 1
        return httpx.Response(503, text="down")

    executor = PlanExecutor(
        _real_settings(settings), transport=httpx.MockTransport(bad_summary_handler)
    )
    result = await executor.execute(
        summary_plan, inputs={"text": "some invoice text"}, dry_run=False
    )
    assert summary_calls["count"] == 1  # non-idempotent, no guard -> retries disabled
    assert result.status == "failed"

    schema_calls = {"count": 0}

    def wrong_schema_handler(request: httpx.Request) -> httpx.Response:
        schema_calls["count"] += 1
        return httpx.Response(200, json={"summary": "ok"})  # misses required word_count

    executor = PlanExecutor(
        _real_settings(settings), transport=httpx.MockTransport(wrong_schema_handler)
    )
    result = await executor.execute(
        summary_plan, inputs={"text": "some invoice text"}, dry_run=False
    )
    assert schema_calls["count"] == 1
    assert result.status == "failed"
    assert "violates its output schema" in (result.node_traces[0].error or "")


async def test_real_mode_xml_legacy_service_roundtrip(
    engine: CompositionEngine, records_by_id, make_candidate, settings: Settings
) -> None:
    subtask = SubTask(
        id="st-1", description="send an SMS alert message", action="send", obj="SMS alert", order=0
    )
    plan = engine.compose(
        query="send an SMS alert",
        subtasks=[subtask],
        candidates={"st-1": [make_candidate(records_by_id["legacy-sms-gateway"], 0.8)]},
        caller_inputs={"phone_number": "+15550100", "message": "Invoice ready"},
    )
    node = plan.nodes[0]
    assert node.aspects.data_format == DataFormat.XML
    assert node.aspects.authentication == AuthenticationType.JWT
    assert [(b.target_path, b.kind) for b in node.bindings] == [
        ("phone_number", "external"),
        ("message", "external"),
    ]
    captured: list[httpx.Request] = []

    def xml_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            content=encode_xml_payload(
                {"message_id": "msg-1", "status": "queued", "sent_at": "2026-01-01T00:00:00Z"},
                root_tag="response",
            ),
            headers={"content-type": "application/xml"},
        )

    executor = PlanExecutor(_real_settings(settings), transport=httpx.MockTransport(xml_handler))
    result = await executor.execute(
        plan, inputs={"phone_number": "+15550100", "message": "Invoice ready"}, dry_run=False
    )
    assert result.status == "completed"
    assert len(captured) == 1
    request = captured[0]
    assert request.headers["content-type"].startswith("application/xml")
    assert request.headers["authorization"] == "Bearer jwt-token"
    assert "idempotency-key" not in request.headers
    assert decode_xml_payload(request.content, root_tag="request") == {
        "phone_number": "+15550100",
        "message": "Invoice ready",
    }
    assert result.final_outputs["n1"] == {
        "message_id": "msg-1",
        "status": "queued",
        "sent_at": "2026-01-01T00:00:00Z",
    }
    assert (
        result.node_traces[0].request_url
        == "http://localhost:8102/services/legacy-sms-gateway/gateway/sms/send"
    )


async def test_plan_validation_and_unsupported_wire_format(
    demo_plan: CompositionPlan, settings: Settings, make_record, make_plan_node
) -> None:
    executor = PlanExecutor(settings)
    broken_levels = demo_plan.model_copy(deep=True)
    broken_levels.execution_order = [
        ExecutionLevel(level=0, node_ids=["n1", "n2", "n3", "n4"]),
    ]
    with pytest.raises(PlanValidationError) as excinfo:
        await executor.execute(broken_levels, dry_run=True)
    assert "strictly later execution level" in str(excinfo.value)

    missing_node = demo_plan.model_copy(deep=True)
    missing_node.execution_order = missing_node.execution_order[:-1]
    with pytest.raises(PlanValidationError) as excinfo:
        await executor.execute(missing_node, dry_run=True)
    assert "missing nodes" in str(excinfo.value)

    bad_schema = demo_plan.model_copy(deep=True)
    bad_schema.nodes[0].input_schema = {"type": "nonsense"}
    with pytest.raises(PlanValidationError) as excinfo:
        await executor.execute(bad_schema, dry_run=True)
    assert "not a valid JSON Schema" in str(excinfo.value)

    # Unknown woven reference.
    bad_woven = demo_plan.model_copy(deep=True)
    bad_woven.edges[0].woven_aspect_ids = ["w-nope"]
    with pytest.raises(PlanValidationError) as excinfo:
        await executor.execute(bad_woven, dry_run=True)
    assert "unknown woven aspect" in str(excinfo.value)

    # Protobuf cannot be sent in real mode -> typed error before any HTTP call.
    proto_record = make_record(
        service_id="proto-service",
        auth="none",
        data_format="protobuf",
        idempotency=True,
        compliance=(),
    )
    proto_node = make_plan_node(proto_record, "n1")
    proto_plan = _single_node_plan(proto_node)
    with pytest.raises(UnsupportedTransformError) as excinfo:
        await executor.execute(proto_plan, dry_run=False)
    assert excinfo.value.code == "unsupported_transform"
    assert "protobuf" in str(excinfo.value)


def test_xml_helpers_roundtrip_and_reject_malformed() -> None:
    payload = {
        "invoice_number": "INV-1",
        "tax_id": "DE123",
        "summary": "A short note",
        "lines": ["one", "two"],
        "nested": {"alpha": "a", "beta": "b"},
    }
    encoded = encode_xml_payload(payload, root_tag="request")
    assert b"<request>" in encoded
    assert decode_xml_payload(encoded, root_tag="request") == payload
    with pytest.raises(ExecutionError) as excinfo:
        decode_xml_payload(encoded, root_tag="response")
    assert "expected XML root" in str(excinfo.value)
    with pytest.raises(ExecutionError):
        decode_xml_payload(b"<response><a></response>")
    with pytest.raises(ExecutionError):
        decode_xml_payload(b"   ")
    # XXE-style external entity declarations must not be resolved.
    xxe = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><r><a>&x;</a></r>'
    with pytest.raises(ExecutionError):
        decode_xml_payload(xxe)


async def test_p3_governed_extract_translate_summarize_store_workflow(
    settings: Settings, matcher: SchemaMatcher, make_record, make_candidate
) -> None:
    def field(path: str, *, required: bool = True) -> FieldSpec:
        return FieldSpec(path=path, name=path, type="string", required=required)

    def capability(service_id: str, cost: float) -> CapabilityModel:
        return CapabilityModel(
            service_id=service_id,
            service_version="1.0.0",
            functional=FunctionalAspect(capabilities=[service_id]),
            operational=OperationalAspect(cost_per_request=cost, p95_latency_ms=100),
            governance=GovernanceAspect(
                authentication="none",
                permissions=["documents:process"],
                data_residency=["EU"],
            ),
            compatibility=CompatibilityAspect(protocol="https", supported_schemas=["json-schema"]),
        )

    def service(service_id: str, input_name: str, output_name: str) -> ServiceRecord:
        input_fields = [field(input_name)]
        output_fields = [field(output_name)]
        record = make_record(
            service_id=service_id,
            description=service_id,
            input_fields=input_fields,
            output_fields=output_fields,
            operation_id=f"run_{service_id}",
        )

        def schema(name: str) -> dict[str, Any]:
            return {
                "type": "object",
                "properties": {name: {"type": "string"}},
                "required": [name],
                "additionalProperties": False,
            }

        endpoint = record.endpoints[0].model_copy(
            update={
                "input_schema": schema(input_name),
                "output_schema": schema(output_name),
            }
        )
        return record.model_copy(
            update={
                "endpoints": [endpoint],
                "capability": capability(service_id, 0.01),
            }
        )

    services = [
        service("extract", "content_base64", "text"),
        service("translate", "text", "text"),
        service("summarize", "text", "summary"),
        service("store", "summary", "stored_id"),
    ]
    subtasks = [
        SubTask(id=f"st-{index + 1}", description=name, action=name, obj="document", order=index)
        for index, name in enumerate(
            ("extract document", "translate text", "summarize text", "store summary")
        )
    ]
    candidates = {
        subtask.id: [make_candidate(services[index], 0.9, subtask_id=subtask.id)]
        for index, subtask in enumerate(subtasks)
    }
    constraints = AspectConstraints(
        required_permissions=["documents:process"],
        allowed_data_residency=["EU"],
        max_cost_per_service=0.02,
        max_total_cost=0.05,
    )
    engine = CompositionEngine(settings=settings, matcher=matcher)
    plan = engine.compose(
        query="extract translate summarize store",
        subtasks=subtasks,
        candidates=candidates,
        constraints=constraints,
    )
    assert [node.service_id for node in plan.nodes] == [
        "extract",
        "translate",
        "summarize",
        "store",
    ]
    assert [(edge.source_node_id, edge.target_node_id) for edge in plan.edges] == [
        ("n1", "n2"),
        ("n2", "n3"),
        ("n3", "n4"),
    ]
    assert all(node.provenance is not None for node in plan.nodes)
    assert all(node.capability is not None for node in plan.nodes)

    execution = await PlanExecutor(settings).execute(
        plan,
        inputs={"content_base64": "fixture"},
        dry_run=True,
    )
    assert execution.status == "completed"
    assert [trace.node_id for trace in execution.node_traces] == ["n1", "n2", "n3", "n4"]

    unauthorized = plan.model_copy(
        update={
            "constraints": constraints.model_copy(
                update={"required_permissions": ["admin:execute"]}
            )
        }
    )
    with pytest.raises(PlanValidationError) as excinfo:
        await PlanExecutor(settings).execute(
            unauthorized, inputs={"content_base64": "fixture"}, dry_run=True
        )
    assert excinfo.value.details["code"] == "hard_constraint_conflict"

    over_budget = plan.model_copy(
        update={"constraints": constraints.model_copy(update={"max_total_cost": 0.03})}
    )
    with pytest.raises(PlanValidationError) as excinfo:
        await PlanExecutor(settings).execute(
            over_budget, inputs={"content_base64": "fixture"}, dry_run=True
        )
    assert excinfo.value.details["code"] == "budget_exceeded"


def test_p3_composition_fails_closed_for_unknown_permissions_and_cost(
    settings: Settings, matcher: SchemaMatcher, records_by_id, make_candidate
) -> None:
    engine = CompositionEngine(settings=settings, matcher=matcher)
    task = SubTask(
        id="st-1", description="extract invoice text", action="extract", obj="text", order=0
    )
    with pytest.raises(NoFeasiblePlanError) as excinfo:
        engine.compose(
            query="extract invoice",
            subtasks=[task],
            candidates={"st-1": [make_candidate(records_by_id["invoice-ocr"], 0.9)]},
            constraints=AspectConstraints(
                required_permissions=["documents:read"],
                max_total_cost=1.0,
            ),
        )
    assert excinfo.value.details["code"] == "no_eligible_candidate"
    rejection = excinfo.value.details["rejections"][0]
    assert rejection["code"] == "hard_constraint"
    assert rejection["provenance"]["evidence"]


async def test_p4_checkpoint_resume_replays_completed_nodes(
    demo_plan: CompositionPlan, settings: Settings
) -> None:
    class FailSecondOnceExecutor(PlanExecutor):
        def __init__(self, configured: Settings) -> None:
            super().__init__(configured)
            self.fail_second = True
            self.calls: list[str] = []

        async def _execute_single(self, **kwargs: Any) -> NodeTrace:
            node = kwargs["node"]
            self.calls.append(node.id)
            if node.id == "n2" and self.fail_second:
                self.fail_second = False
                return NodeTrace(
                    node_id=node.id,
                    service_id=node.service_id,
                    level=kwargs["level"],
                    status="failed",
                    dry_run=True,
                    request_url=node.base_url + node.path,
                    request_payload={},
                    started_at=utc_now(),
                    duration_ms=0.0,
                    error="injected partial failure",
                )
            return await super()._execute_single(**kwargs)

    executor = FailSecondOnceExecutor(settings)
    first = await executor.execute(demo_plan, inputs={}, dry_run=True)
    assert first.status == "failed"
    assert first.checkpoint is not None
    assert first.checkpoint.completed_node_ids == ["n1"]

    resumed = await executor.execute(demo_plan, inputs={}, dry_run=True, resume=True)
    assert resumed.status == "completed"
    assert resumed.checkpoint is not None
    assert resumed.checkpoint.checkpoint_id == first.checkpoint.checkpoint_id
    assert resumed.node_traces[0].replayed is True
    assert executor.calls.count("n1") == 1

    with pytest.raises(ExecutionCheckpointNotFoundError) as excinfo:
        await PlanExecutor(settings).execute(demo_plan, inputs={}, dry_run=True, resume=True)
    assert excinfo.value.code == "execution_checkpoint_not_found"


async def test_p4_circuit_breaker_opens_after_configured_transient_failure(
    settings: Settings, make_record, make_plan_node
) -> None:
    node = make_plan_node(
        make_record(service_id="breaker-service", auth="none", idempotency=True), "n1"
    )
    plan = _single_node_plan(node)
    calls = {"count": 0}

    def unavailable(_: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(503, text="unavailable")

    configured = settings.model_copy(
        update={
            "http_max_attempts": 1,
            "circuit_breaker_failure_threshold": 1,
        }
    )
    executor = PlanExecutor(configured, transport=httpx.MockTransport(unavailable))
    first = await executor.execute(plan, dry_run=False)
    second = await executor.execute(plan, dry_run=False)
    assert first.node_traces[0].status == "failed"
    assert first.node_traces[0].http_status == 503
    assert "CircuitBreakerOpenError" in (second.node_traces[0].error or "")
    assert calls["count"] == 1


async def test_p4_idempotent_fallback_recovers_from_service_downtime(
    settings: Settings, matcher: SchemaMatcher, make_record, make_candidate
) -> None:
    primary = _fallback_ready_record(make_record, "primary", "http://primary.example.test")
    fallback = _fallback_ready_record(make_record, "fallback", "http://fallback.example.test")
    task = SubTask(
        id="st-1", description="process request", action="process", obj="request", order=0
    )
    engine = CompositionEngine(settings=settings, matcher=matcher)
    plan = engine.compose(
        query="process request",
        subtasks=[task],
        candidates={
            "st-1": [
                make_candidate(primary, 0.9, subtask_id="st-1"),
                make_candidate(fallback, 0.8, subtask_id="st-1"),
            ]
        },
    )
    assert [item.service_id for item in plan.nodes[0].fallbacks] == ["fallback"]
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "primary.example.test":
            return httpx.Response(503, text="down")
        return httpx.Response(200, json={})

    executor = PlanExecutor(
        settings.model_copy(
            update={"http_max_attempts": 1, "circuit_breaker_failure_threshold": 1}
        ),
        transport=httpx.MockTransport(handler),
    )
    result = await executor.execute(plan, dry_run=False)
    recovered_while_open = await executor.execute(plan, dry_run=False)
    trace = result.node_traces[0]
    assert result.status == "completed"
    assert trace.service_id == "fallback"
    assert trace.fallback_from == "primary"
    assert recovered_while_open.status == "completed"
    assert recovered_while_open.node_traces[0].fallback_from == "primary"
    assert calls == [
        "primary.example.test",
        "fallback.example.test",
        "fallback.example.test",
    ]


async def test_p5_adaptive_routing_reorders_only_safe_fallbacks(
    settings: Settings, matcher: SchemaMatcher, make_record, make_candidate
) -> None:
    primary = _fallback_ready_record(
        make_record, "adaptive-primary", "http://adaptive-primary.example.test"
    )
    fallback = _fallback_ready_record(
        make_record, "adaptive-fallback", "http://adaptive-fallback.example.test"
    )
    task = SubTask(
        id="st-1", description="process request", action="process", obj="request", order=0
    )
    plan = CompositionEngine(settings=settings, matcher=matcher).compose(
        query="process request",
        subtasks=[task],
        candidates={
            "st-1": [
                make_candidate(primary, 0.9, subtask_id="st-1"),
                make_candidate(fallback, 0.8, subtask_id="st-1"),
            ]
        },
    )
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        return httpx.Response(200, json={})

    adaptive_settings = settings.model_copy(update={"adaptive_routing_enabled": True})
    adaptive_executor = PlanExecutor(
        adaptive_settings,
        transport=httpx.MockTransport(handler),
    )
    adaptive_executor.ingest_runtime_feedback(
        RuntimeFeedbackRecord(
            service_id="adaptive-primary", success=False, latency_ms=1000, status_code=503
        )
    )
    adaptive_executor.ingest_runtime_feedback(
        RuntimeFeedbackRecord(service_id="adaptive-fallback", success=True, latency_ms=10)
    )
    adaptive_result = await adaptive_executor.execute(plan, dry_run=False)
    assert adaptive_result.status == "completed"
    assert adaptive_result.node_traces[0].service_id == "adaptive-fallback"
    assert adaptive_result.node_traces[0].fallback_from == "adaptive-primary"
    assert calls == ["adaptive-fallback.example.test"]

    calls.clear()
    static_executor = PlanExecutor(
        settings.model_copy(update={"adaptive_routing_enabled": False}),
        transport=httpx.MockTransport(handler),
    )
    static_executor.ingest_runtime_feedback(
        RuntimeFeedbackRecord(
            service_id="adaptive-primary", success=False, latency_ms=1000, status_code=503
        )
    )
    static_executor.ingest_runtime_feedback(
        RuntimeFeedbackRecord(service_id="adaptive-fallback", success=True, latency_ms=10)
    )
    static_result = await static_executor.execute(plan, dry_run=False)
    assert static_result.status == "completed"
    assert static_result.node_traces[0].service_id == "adaptive-primary"
    assert static_result.node_traces[0].fallback_from is None
    assert calls == ["adaptive-primary.example.test"]


async def test_p4_authentication_failure_does_not_trigger_fallback(
    settings: Settings, matcher: SchemaMatcher, make_record, make_candidate
) -> None:
    primary = _fallback_ready_record(
        make_record, "auth-primary", "http://auth-primary.example.test"
    )
    fallback = _fallback_ready_record(
        make_record, "auth-fallback", "http://auth-fallback.example.test"
    )
    task = SubTask(
        id="st-1", description="process request", action="process", obj="request", order=0
    )
    plan = CompositionEngine(settings=settings, matcher=matcher).compose(
        query="process request",
        subtasks=[task],
        candidates={
            "st-1": [
                make_candidate(primary, 0.9, subtask_id="st-1"),
                make_candidate(fallback, 0.8, subtask_id="st-1"),
            ]
        },
    )
    calls: list[str] = []

    def unauthorized(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        return httpx.Response(401, text="unauthorized")

    executor = PlanExecutor(
        settings.model_copy(update={"http_max_attempts": 1}),
        transport=httpx.MockTransport(unauthorized),
    )
    result = await executor.execute(plan, dry_run=False)
    assert result.status == "failed"
    assert result.node_traces[0].http_status == 401
    assert calls == ["auth-primary.example.test"]


async def test_p4_latency_spike_retries_idempotent_node_with_bound(
    settings: Settings, make_record, make_plan_node
) -> None:
    node = make_plan_node(
        make_record(service_id="slow-service", auth="none", idempotency=True), "n1"
    )
    plan = _single_node_plan(node)
    calls = {"count": 0}

    def timeout(_: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        raise httpx.ReadTimeout("injected latency timeout")

    executor = PlanExecutor(
        settings.model_copy(update={"http_max_attempts": 2, "retry_backoff_seconds": 0.0}),
        transport=httpx.MockTransport(timeout),
    )
    result = await executor.execute(plan, dry_run=False)
    assert result.status == "failed"
    assert calls["count"] == 2
    assert "_TransportFailure" in (result.node_traces[0].error or "")


def test_p4_misleading_conflicting_evidence_is_ineligible(make_record, wordnet) -> None:
    from servio.core.contracts import EvidenceKind, EvidenceRecord

    record = make_record(service_id="misleading-service").model_copy(
        update={
            "evidence": [
                EvidenceRecord(
                    kind=EvidenceKind.CONFLICTING,
                    source="observed-health-check",
                    claim="The service does not provide the declared capability",
                    conflicting=True,
                )
            ]
        }
    )
    candidate = HybridRanker(
        wordnet=wordnet,
        weights=FusionWeights(alpha=0.55, beta=0.25, gamma=0.20),
    ).score_candidate(
        "run declared capability",
        record,
        vector_score=1.0,
        constraints=AspectConstraints(),
    )
    assert candidate.score.eligible is False
    assert candidate.evidence_status == "conflicting"
    assert "capability evidence is conflicting" in candidate.score.hard_failures
