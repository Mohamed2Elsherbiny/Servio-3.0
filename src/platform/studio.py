"""Thin Platform Studio adapters over the canonical PlatformGraph."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from servio.composition.canonical import (
    composition_plan_to_graph,
    platform_graph_to_plan,
)
from servio.core.models import CompositionPlan
from servio.platform.models import PlatformGraph


class StudioComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    graph_id: str
    alternatives: list[dict[str, object]] = Field(default_factory=list)
    rejected: list[dict[str, object]] = Field(default_factory=list)


class DeveloperManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["3.0"] = "3.0"
    graph_id: str
    name: str
    intent: dict[str, object]
    nodes: list[dict[str, object]]
    edges: list[dict[str, object]]
    approval_gates: list[dict[str, object]]
    exports: dict[str, str]


def graph_comparison(graph: PlatformGraph) -> StudioComparison:
    alternatives: list[dict[str, object]] = []
    rejected: list[dict[str, object]] = []
    for vertex in graph.vertices:
        if vertex.kind != "service":
            continue
        sir = vertex.sir
        alternatives.append(
            {
                "vertex_id": vertex.id,
                "service_id": sir.service_id if sir is not None else None,
                "label": vertex.label,
                "cost": (
                    sir.economic.cost_per_request
                    if sir is not None
                    else None
                ),
                "latency_ms": (
                    sir.operational.p95_latency_ms
                    if sir is not None
                    else None
                ),
                "privacy": (
                    sir.governance.privacy_mode
                    if sir is not None
                    else None
                ),
                "limitations": [],
            }
        )
    return StudioComparison(
        graph_id=graph.graph_id,
        alternatives=alternatives,
        rejected=rejected,
    )


def graph_to_developer_manifest(graph: PlatformGraph) -> DeveloperManifest:
    plan = platform_graph_to_plan(graph)
    return DeveloperManifest(
        graph_id=graph.graph_id,
        name=graph.name,
        intent=graph.intent.model_dump(mode="json"),
        nodes=[
            {
                "id": node.id,
                "service_id": node.service_id,
                "operation_id": node.operation_id,
                "method": node.method,
                "path": node.path,
                "base_url": node.base_url,
                "action_policy": node.action_policy,
                "input_schema": node.input_schema,
                "output_schema": node.output_schema,
            }
            for node in plan.nodes
        ],
        edges=[
            edge.model_dump(mode="json")
            for edge in plan.edges
        ],
        approval_gates=[
            gate.model_dump(mode="json")
            for gate in plan.approval_gates
        ],
        exports={
            "composition_plan": json.dumps(
                plan.model_dump(mode="json"),
                sort_keys=True,
            ),
            "platform_graph": json.dumps(
                graph.model_dump(mode="json"),
                sort_keys=True,
            ),
        },
    )


def developer_manifest_to_plan(manifest: DeveloperManifest) -> CompositionPlan:
    plan_payload = json.loads(manifest.exports["composition_plan"])
    return CompositionPlan.model_validate(plan_payload)


def developer_manifest_to_graph(manifest: DeveloperManifest) -> PlatformGraph:
    graph_payload = json.loads(manifest.exports["platform_graph"])
    return PlatformGraph.model_validate(graph_payload)


def plan_to_developer_manifest(plan: CompositionPlan) -> DeveloperManifest:
    return graph_to_developer_manifest(composition_plan_to_graph(plan))
