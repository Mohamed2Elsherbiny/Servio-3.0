import pytest

from servio.composition.canonical import (
    add_approval_gate,
    composition_plan_to_graph,
    missing_capabilities,
    platform_graph_to_plan,
    rewire_graph_edge,
    swap_graph_service,
)
from servio.core.models import (
    CompositionPlan,
    ExecutionLevel,
    FieldMapping,
    MismatchCode,
    PlanEdge,
    WovenAspect,
    WovenAspectKind,
)
from servio.platform.models import IntentObjective


@pytest.fixture
def demo_plan(records_by_id, make_plan_node):
    nodes = [
        make_plan_node(records_by_id["invoice-ocr"], "n1"),
        make_plan_node(records_by_id["tax-id-validator"], "n2"),
        make_plan_node(records_by_id["text-summarizer"], "n3"),
        make_plan_node(records_by_id["alert-dispatcher"], "n4"),
    ]
    edge = PlanEdge(
        id="e1",
        source_node_id="n1",
        target_node_id="n2",
        mappings=[
            FieldMapping(
                source_node_id="n1",
                source_path="text",
                source_type="string",
                target_node_id="n2",
                target_path="text",
                target_type="string",
                transform="identity",
                rule="exact_name",
                confidence=1.0,
            )
        ],
    )
    edges = [edge]
    for edge_id, source_id, target_id in (
        ("e2", "n2", "n3"),
        ("e3", "n3", "n4"),
    ):
        edges.append(
            PlanEdge(
                id=edge_id,
                source_node_id=source_id,
                target_node_id=target_id,
                mappings=[
                    FieldMapping(
                        source_node_id=source_id,
                        source_path="result",
                        source_type="string",
                        target_node_id=target_id,
                        target_path="text",
                        target_type="string",
                        transform="identity",
                        rule="exact_name",
                        confidence=1.0,
                    )
                ],
            )
        )
    woven = WovenAspect(
        id="w1",
        kind=WovenAspectKind.IDEMPOTENCY_GUARD,
        attach_to="node",
        target_node_id="n4",
        code=MismatchCode.IDEMPOTENCY_GAP,
        config={"key_header": "Idempotency-Key"},
        reason="Stage 03 fixture approval and recovery guard",
    )
    return CompositionPlan(
        plan_id="stage03-support",
        query="Classify, retrieve, generate, and escalate customer support requests",
        nodes=nodes,
        edges=edges,
        woven_aspects=[woven],
        execution_order=[
            ExecutionLevel(level=0, node_ids=["n1"]),
            ExecutionLevel(level=1, node_ids=["n2"]),
            ExecutionLevel(level=2, node_ids=["n3"]),
            ExecutionLevel(level=3, node_ids=["n4"]),
        ],
        confidence_score=0.95,
    )


def test_stage03_plan_round_trips_through_canonical_platform_graph(demo_plan):
    graph = composition_plan_to_graph(demo_plan)
    assert graph.schema_version == "3.0"
    assert graph.graph_id == f"graph_{demo_plan.plan_id}"
    assert len([vertex for vertex in graph.vertices if vertex.kind == "service"]) == 4

    reparsed = type(graph).model_validate_json(graph.model_dump_json())
    round_trip = platform_graph_to_plan(reparsed)
    assert round_trip.plan_id == demo_plan.plan_id
    assert [node.service_id for node in round_trip.nodes] == [
        node.service_id for node in demo_plan.nodes
    ]
    assert round_trip.edges
    assert round_trip.woven_aspects


def test_stage03_canonical_edits_swap_rewire_and_add_approval_gate(demo_plan):
    graph = composition_plan_to_graph(demo_plan)
    swapped = swap_graph_service(
        graph,
        vertex_id="n1",
        replacement_service_id="alternative-ocr",
        replacement_name="Alternative OCR",
    )
    assert swapped.vertices[1].sir is not None
    assert swapped.vertices[1].sir.service_id == "alternative-ocr"

    first_edge = next(edge for edge in graph.edges if edge.kind == "produces")
    rewired = rewire_graph_edge(
        swapped,
        edge_id=first_edge.id,
        source_id=first_edge.source,
        target_id=first_edge.target,
    )
    assert rewired.edges

    gated = add_approval_gate(
        rewired,
        gate_id="human-review",
        after_vertex_id="n3",
        before_vertex_id="n4",
    )
    assert any(
        vertex.id == "human-review" and vertex.kind == "gate"
        for vertex in gated.vertices
    )
    assert any(
        edge.source == "n3" and edge.target == "human-review"
        for edge in gated.edges
    )
    gated_round_trip = platform_graph_to_plan(gated)
    assert gated_round_trip.approval_gates
    gate = gated_round_trip.approval_gates[0]
    assert gate.gate_id == "human-review"
    assert gate.status == "pending"


def test_stage03_rewire_rejects_unknown_vertices_and_cycles(demo_plan):
    graph = composition_plan_to_graph(demo_plan)
    try:
        rewire_graph_edge(
            graph,
            edge_id="e1",
            source_id="n4",
            target_id="n2",
        )
    except ValueError:
        pass
    else:
        raise AssertionError("rewiring to an unknown or cyclic endpoint should fail")


def test_stage03_missing_capability_detection(demo_plan):
    graph = composition_plan_to_graph(demo_plan)
    graph.intent.objectives = [
        IntentObjective(
            id="objective-escalate",
            description="escalate sensitive customer complaints",
            priority="required",
        )
    ]
    missing = missing_capabilities(graph)
    assert missing == ["escalate sensitive customer complaints"]
