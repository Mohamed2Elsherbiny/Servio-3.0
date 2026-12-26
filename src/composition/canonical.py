"""Adapters between executable CompositionPlan views and the canonical PlatformGraph."""

from __future__ import annotations

from typing import Any

from servio.core.contracts import EvidenceKind, EvidenceRecord, ProvenanceRecord
from servio.core.models import (
    AspectConstraints,
    ApprovalGate,
    CompositionPlan,
    ExecutionLevel,
    PlanEdge,
    PlanNode,
    WovenAspect,
)
from servio.platform.models import (
    ContextualDimension,
    EconomicDimension,
    FunctionalDimension,
    GovernanceDimension,
    HistoricalDimension,
    OperationalDimension,
    PlatformEdge,
    PlatformGraph,
    PlatformVertex,
    SemanticDimension,
    ServiceIntelligence,
    TechnicalDimension,
)
from servio.platform.models import BusinessIntent


def _sir_for_node(node: PlanNode) -> ServiceIntelligence:
    evidence = [
        EvidenceRecord(
            kind=EvidenceKind.DOCUMENTED,
            source=f"{node.registry}/{node.service_id}",
            claim=f"{node.name} operation {node.operation_id} is part of the composed platform",
        )
    ]
    capability = node.capability
    if capability is not None:
        evidence.extend(capability.functional.evidence)
        evidence.extend(capability.operational.evidence)
        evidence.extend(capability.governance.evidence)
        evidence.extend(capability.compatibility.evidence)
    return ServiceIntelligence(
        service_id=node.service_id,
        service_version=capability.service_version if capability is not None else "unknown",
        semantic=SemanticDimension(
            summary=node.description,
            capabilities=capability.functional.capabilities if capability is not None else [],
            evidence=evidence,
        ),
        functional=FunctionalDimension(
            operations=[node.operation_id],
            inputs=node.input_schema,
            outputs=node.output_schema,
            evidence=evidence,
        ),
        technical=TechnicalDimension(
            protocol="http" if node.base_url.startswith("http://") else "https",
            api_version=capability.compatibility.api_version if capability is not None else None,
            formats=[node.request_content_type, node.response_content_type],
            schemas=["json-schema"],
            dependencies=capability.compatibility.dependencies if capability is not None else [],
            authentication=node.aspects.authentication.value,
            evidence=evidence,
        ),
        operational=OperationalDimension(
            p95_latency_ms=node.aspects.p95_latency_ms,
            throughput_rpm=node.aspects.rate_limit,
            evidence=evidence,
        ),
        economic=EconomicDimension(
            cost_per_request=(
                capability.operational.cost_per_request
                if capability is not None
                else None
            ),
            evidence=evidence,
        ),
        governance=GovernanceDimension(
            authentication=node.aspects.authentication.value,
            permissions=capability.governance.permissions if capability is not None else [],
            privacy_mode=capability.governance.privacy_mode if capability is not None else None,
            data_residency=capability.governance.data_residency if capability is not None else [],
            compliance=node.aspects.compliance,
            evidence=evidence,
        ),
        contextual=ContextualDimension(evidence=evidence),
        historical=HistoricalDimension(evidence=evidence),
    )


def composition_plan_to_graph(plan: CompositionPlan) -> PlatformGraph:
    """Export an executable plan as the canonical PlatformGraph."""

    intent = BusinessIntent(
        intent_id=f"intent_{plan.plan_id}",
        natural_language=plan.query,
        objectives=[],
        constraints=[],
        clarification_status="approved",
        approval_required=True,
    )
    intent_id = "intent"
    vertices = [
        PlatformVertex(
            id=intent_id,
            kind="intent",
            label=plan.query,
            data={
                "intent": intent.model_dump(mode="json"),
                "execution_order": [
                    level.model_dump(mode="json") for level in plan.execution_order
                ],
                "woven_aspects": [
                    woven.model_dump(mode="json") for woven in plan.woven_aspects
                ],
                "unmet_constraints": [
                    unmet.model_dump(mode="json") for unmet in plan.unmet_constraints
                ],
                "confidence_score": plan.confidence_score,
                "constraints": plan.constraints.model_dump(mode="json"),
                "planner_mode": plan.planner_mode,
                "warnings": plan.warnings,
                "rejections": [
                    rejected.model_dump(mode="json") for rejected in plan.rejections
                ],
                "approval_gates": [
                    gate.model_dump(mode="json") for gate in plan.approval_gates
                ],
            },
        )
    ]
    node_by_id = {node.id: node for node in plan.nodes}
    for node in plan.nodes:
        vertices.append(
            PlatformVertex(
                id=node.id,
                kind="service",
                label=node.name,
                sir=_sir_for_node(node),
                data={"plan_node": node.model_dump(mode="json")},
            )
        )
    edges = [
        PlatformEdge(
            id=f"{intent_id}:{plan.nodes[0].id}",
            source=intent_id,
            target=plan.nodes[0].id,
            kind="implements",
        )
    ]
    for plan_edge in plan.edges:
        edges.append(
            PlatformEdge(
                id=plan_edge.id,
                source=plan_edge.source_node_id,
                target=plan_edge.target_node_id,
                kind="produces",
                mappings=[
                    mapping.model_dump(mode="json")
                    for mapping in plan_edge.mappings
                ],
                data={"plan_edge": plan_edge.model_dump(mode="json")},
            )
        )
    for woven in plan.woven_aspects:
        if woven.attach_to == "edge" and woven.source_node_id:
            edges.append(
                PlatformEdge(
                    id=f"adapter:{woven.id}",
                    source=woven.source_node_id,
                    target=woven.target_node_id,
                    kind="governed_by",
                    data={"woven_aspect": woven.model_dump(mode="json")},
                )
            )
    return PlatformGraph(
        graph_id=f"graph_{plan.plan_id}",
        name=plan.query,
        intent=intent,
        vertices=vertices,
        edges=edges,
        provenance=ProvenanceRecord(
            evidence=[
                EvidenceRecord(
                    kind=EvidenceKind.OBSERVED,
                    source="composition-plan",
                    claim=f"Graph exported from validated plan {plan.plan_id}",
                )
            ],
            policy_id="servio-stage03-canonical",
            policy_version="3.0.0",
        ),
    )


def platform_graph_to_plan(graph: PlatformGraph) -> CompositionPlan:
    """Import a canonical graph back to the executable plan view."""

    nodes: list[PlanNode] = []
    for vertex in graph.vertices:
        plan_node_data = vertex.data.get("plan_node")
        if vertex.kind == "service" and plan_node_data:
            nodes.append(PlanNode.model_validate(plan_node_data))

    node_ids = {node.id for node in nodes}
    edges: list[PlanEdge] = []
    woven_aspects: list[WovenAspect] = []
    execution_order: list[ExecutionLevel] = []
    unmet_constraints: list[Any] = []
    confidence_score = 1.0
    constraints = AspectConstraints()
    planner_mode = "deterministic"
    warnings: list[str] = []
    rejections: list[Any] = []
    approval_gates: list[ApprovalGate] = []
    intent_vertex = next(
        (vertex for vertex in graph.vertices if vertex.kind == "intent"),
        None,
    )
    if intent_vertex:
        execution_order = [
            ExecutionLevel.model_validate(level)
            for level in intent_vertex.data.get("execution_order", [])
        ]
        woven_aspects = [
            WovenAspect.model_validate(woven)
            for woven in intent_vertex.data.get("woven_aspects", [])
        ]
        from servio.core.models import UnmetConstraint, RejectedAttempt
        unmet_constraints = [
            UnmetConstraint.model_validate(item)
            for item in intent_vertex.data.get("unmet_constraints", [])
        ]
        rejections = [
            RejectedAttempt.model_validate(item)
            for item in intent_vertex.data.get("rejections", [])
        ]
        approval_gates = [
            ApprovalGate.model_validate(item)
            for item in intent_vertex.data.get("approval_gates", [])
        ]
        confidence_score = float(intent_vertex.data.get("confidence_score", 1.0))
        if intent_vertex.data.get("constraints"):
            constraints = AspectConstraints.model_validate(
                intent_vertex.data["constraints"]
            )
        planner_mode = str(intent_vertex.data.get("planner_mode", "deterministic"))
        warnings = list(intent_vertex.data.get("warnings", []))

    if not approval_gates:
        for vertex in graph.vertices:
            if vertex.kind != "gate":
                continue
            target_vertex_id = next(
                (
                    edge.target
                    for edge in graph.edges
                    if edge.source == vertex.id and edge.kind == "approval"
                ),
                None,
            )
            if target_vertex_id:
                approval_gates.append(
                    ApprovalGate(
                        gate_id=vertex.id,
                        target_node_id=target_vertex_id,
                        status="pending",
                        reason=str(vertex.label or "Human approval required"),
                    )
                )

    for gate in approval_gates:
        nodes = [
            node.model_copy(update={"action_policy": "approval_required"})
            if node.id == gate.target_node_id
            else node
            for node in nodes
        ]
    for edge in graph.edges:
        plan_edge_data = edge.data.get("plan_edge")
        if plan_edge_data:
            edges.append(PlanEdge.model_validate(plan_edge_data))

    if not nodes:
        raise ValueError("canonical graph contains no service nodes")
    known_ids = {node.id for node in nodes}
    if not known_ids.issubset(node_ids):
        raise ValueError("canonical graph node set is inconsistent")

    if not execution_order:
        execution_order = [
            ExecutionLevel(level=0, node_ids=[node.id])
            if len(nodes) == 1
            else ExecutionLevel(level=index, node_ids=[node.id])
            for index, node in enumerate(nodes)
        ]

    return CompositionPlan(
        plan_id=graph.graph_id.removeprefix("graph_"),
        query=graph.intent.natural_language,
        nodes=nodes,
        edges=edges,
        woven_aspects=woven_aspects,
        execution_order=execution_order,
        unmet_constraints=unmet_constraints,
        confidence_score=confidence_score,
        constraints=constraints,
        planner_mode=planner_mode,
        warnings=warnings,
        rejections=rejections,
        approval_gates=approval_gates,
    )


def swap_graph_service(
    graph: PlatformGraph,
    *,
    vertex_id: str,
    replacement_service_id: str,
    replacement_name: str | None = None,
) -> PlatformGraph:
    """Swap a service vertex and its plan view while preserving canonical graph identity."""

    vertices = []
    found = False
    for vertex in graph.vertices:
        if vertex.id != vertex_id:
            vertices.append(vertex)
            continue
        if vertex.kind != "service":
            raise ValueError(f"vertex '{vertex_id}' is not a service")
        found = True
        replacement = vertex.model_copy(deep=True)
        replacement.label = replacement_name or replacement_service_id
        replacement.data = dict(replacement.data)
        plan_node = dict(replacement.data.get("plan_node", {}))
        plan_node["service_id"] = replacement_service_id
        plan_node["name"] = replacement_name or replacement_service_id
        replacement.data["plan_node"] = plan_node
        if replacement.sir is not None:
            replacement.sir = replacement.sir.model_copy(
                update={"service_id": replacement_service_id}
            )
        vertices.append(replacement)
    if not found:
        raise ValueError(f"unknown platform graph vertex '{vertex_id}'")
    return PlatformGraph.model_validate(
        graph.model_copy(update={"vertices": vertices}).model_dump(mode="json")
    )


def rewire_graph_edge(
    graph: PlatformGraph,
    *,
    edge_id: str,
    source_id: str,
    target_id: str,
) -> PlatformGraph:
    """Rewire one canonical edge and reject unknown vertices or cycles."""

    known = {vertex.id for vertex in graph.vertices}
    if source_id not in known or target_id not in known:
        raise ValueError("rewired edge references an unknown vertex")
    adjacency: dict[str, list[str]] = {vertex_id: [] for vertex_id in known}
    for edge in graph.edges:
        if edge.id != edge_id:
            adjacency[edge.source].append(edge.target)

    stack = [target_id]
    visited: set[str] = set()
    while stack:
        vertex_id = stack.pop()
        if vertex_id == source_id:
            raise ValueError("rewired edge would create a cycle")
        if vertex_id in visited:
            continue
        visited.add(vertex_id)
        stack.extend(adjacency.get(vertex_id, []))
    edges = []
    found = False
    for edge in graph.edges:
        if edge.id != edge_id:
            edges.append(edge)
            continue
        found = True
        replacement = edge.model_copy(deep=True)
        replacement.source = source_id
        replacement.target = target_id
        plan_edge = dict(replacement.data.get("plan_edge", {}))
        if plan_edge:
            plan_edge["source_node_id"] = source_id
            plan_edge["target_node_id"] = target_id
            replacement.data["plan_edge"] = plan_edge
        edges.append(replacement)
    if not found:
        raise ValueError(f"unknown platform graph edge '{edge_id}'")
    return PlatformGraph.model_validate(
        graph.model_copy(update={"edges": edges}).model_dump(mode="json")
    )


def add_approval_gate(
    graph: PlatformGraph,
    *,
    gate_id: str,
    after_vertex_id: str,
    before_vertex_id: str,
    label: str = "Human approval required",
) -> PlatformGraph:
    """Insert an explicit human-approval vertex between two canonical vertices."""

    known = {vertex.id for vertex in graph.vertices}
    if after_vertex_id not in known or before_vertex_id not in known:
        raise ValueError("approval gate endpoints reference unknown vertices")
    vertices = list(graph.vertices)
    vertices.append(
        PlatformVertex(
            id=gate_id,
            kind="gate",
            label=label,
            data={"action_policy": "approval_required"},
        )
    )
    edges = [
        edge
        for edge in graph.edges
        if not (
            edge.source == after_vertex_id
            and edge.target == before_vertex_id
        )
    ]
    edges.extend([
        PlatformEdge(
            id=f"{after_vertex_id}:{gate_id}",
            source=after_vertex_id,
            target=gate_id,
            kind="approval",
        ),
        PlatformEdge(
            id=f"{gate_id}:{before_vertex_id}",
            source=gate_id,
            target=before_vertex_id,
            kind="approval",
        ),
    ])
    return PlatformGraph.model_validate(
        graph.model_copy(update={"vertices": vertices, "edges": edges}).model_dump(mode="json")
    )


def missing_capabilities(graph: PlatformGraph) -> list[str]:
    """Report objective capabilities not represented by service vertices."""

    represented: set[str] = set()
    for vertex in graph.vertices:
        if vertex.sir is not None:
            represented.update(
                capability.lower()
                for capability in vertex.sir.semantic.capabilities
            )
            represented.update(
                operation.lower()
                for operation in vertex.sir.functional.operations
            )
    missing: list[str] = []
    for objective in graph.intent.objectives:
        words = objective.description.lower().split()
        if not any(word in represented for word in words):
            missing.append(objective.description)
    return missing
