import httpx
import pytest

from servio.api.main import create_app
from servio.composition.canonical import (
    composition_plan_to_graph,
    platform_graph_to_plan,
    rewire_graph_edge,
    swap_graph_service,
)
from servio.platform.studio import (
    developer_manifest_to_graph,
    developer_manifest_to_plan,
    graph_comparison,
    graph_to_developer_manifest,
)
from servio.core.models import (
    CompositionPlan,
    ExecutionLevel,
    FieldMapping,
    PlanEdge,
)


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
    return CompositionPlan(
        plan_id="stage05-support",
        query="Classify, retrieve, generate, and escalate customer support requests",
        nodes=nodes,
        edges=[edge],
        execution_order=[
            ExecutionLevel(level=0, node_ids=["n1"]),
            ExecutionLevel(level=1, node_ids=["n2"]),
            ExecutionLevel(level=2, node_ids=["n3"]),
            ExecutionLevel(level=3, node_ids=["n4"]),
        ],
        confidence_score=0.95,
    )


def test_stage05_manifest_round_trip_preserves_graph_and_plan(demo_plan):
    graph = composition_plan_to_graph(demo_plan)
    manifest = graph_to_developer_manifest(graph)

    imported_graph = developer_manifest_to_graph(manifest)
    imported_plan = developer_manifest_to_plan(manifest)
    assert imported_graph.graph_id == graph.graph_id
    assert imported_plan.plan_id == demo_plan.plan_id
    assert [node.service_id for node in imported_plan.nodes] == [
        node.service_id for node in demo_plan.nodes
    ]


def test_stage05_visual_edit_round_trips_to_developer_export(demo_plan):
    graph = composition_plan_to_graph(demo_plan)
    swapped = swap_graph_service(
        graph,
        vertex_id="n1",
        replacement_service_id="alternative-ocr",
        replacement_name="Alternative OCR",
    )
    edge = next(candidate for candidate in swapped.edges if candidate.kind == "produces")
    rewired = rewire_graph_edge(
        swapped,
        edge_id=edge.id,
        source_id=edge.source,
        target_id=edge.target,
    )
    manifest = graph_to_developer_manifest(rewired)
    reparsed_graph = developer_manifest_to_graph(manifest)
    reparsed_plan = platform_graph_to_plan(reparsed_graph)

    assert reparsed_plan.nodes[0].service_id == "alternative-ocr"
    assert reparsed_graph.graph_id == graph.graph_id
    assert graph_comparison(reparsed_graph).alternatives


@pytest.mark.asyncio
async def test_stage05_api_modes_share_the_canonical_graph(settings):
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://servio.test",
        ) as client:
            conversation = await client.post(
                "/v1/studio/conversation",
                json={
                    "query": "Extract text from an invoice and send a summary alert",
                    "top_k": 2,
                    "inputs": {"recipient": "ops@example.test"},
                },
            )
            assert conversation.status_code == 200
            graph = conversation.json()
            assert graph["schema_version"] == "3.0"
            assert graph["intent"]["natural_language"]

            round_trip = await client.post("/v1/studio/graph", json=graph)
            assert round_trip.status_code == 200
            assert round_trip.json()["graph_id"] == graph["graph_id"]

            comparison = await client.post("/v1/studio/graph/compare", json=graph)
            assert comparison.status_code == 200
            assert comparison.json()["alternatives"]

            exported = await client.post("/v1/studio/graph/export", json=graph)
            assert exported.status_code == 200
            assert exported.json()["schema_version"] == "3.0"
            assert set(exported.json()["exports"]) == {
                "composition_plan",
                "platform_graph",
            }
    finally:
        await app.state.runtime.close()
