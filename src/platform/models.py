"""Canonical Service Intelligence, Business Intent, and Platform Graph models.

These Pydantic models are the in-process representation for all 3.0 Studio modes.
JSON Schema exports are the cross-language exchange representation.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from servio.core.contracts import EvidenceRecord, ProvenanceRecord


def utc_now() -> datetime:
    return datetime.now(UTC)


class SemanticDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = ""
    capabilities: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    synonyms: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class FunctionalDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operations: list[str] = Field(default_factory=list)
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    missing_capabilities: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class TechnicalDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    protocol: str = "https"
    api_version: str | None = None
    formats: list[str] = Field(default_factory=list)
    schemas: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    authentication: str = "none"
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class OperationalDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    p95_latency_ms: int | None = Field(default=None, ge=0)
    availability: float | None = Field(default=None, ge=0.0, le=1.0)
    throughput_rpm: int | None = Field(default=None, ge=0)
    retry_policy: dict[str, Any] = Field(default_factory=dict)
    fallback_eligible: bool = True
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class EconomicDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cost_per_request: float | None = Field(default=None, ge=0.0)
    currency: str | None = None
    pricing_model: str | None = None
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class GovernanceDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authentication: str = "none"
    permissions: list[str] = Field(default_factory=list)
    privacy_mode: str | None = None
    data_residency: list[str] = Field(default_factory=list)
    compliance: list[str] = Field(default_factory=list)
    action_policy: Literal[
        "automatic", "approval_required", "policy_prohibited", "human_escalation", "retry_fallback"
    ] = "automatic"
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class ContextualDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    environments: list[str] = Field(default_factory=list)
    tenants: list[str] = Field(default_factory=list)
    channels: list[str] = Field(default_factory=list)
    locales: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class HistoricalDimension(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lifecycle_status: Literal["experimental", "active", "deprecated", "retired"] = "active"
    first_seen: datetime | None = None
    last_observed: datetime | None = None
    deprecation_note: str | None = None
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class ServiceIntelligence(BaseModel):
    """The complete eight-dimension SIR record for a service."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["3.0"] = "3.0"
    service_id: str = Field(min_length=1)
    service_version: str = Field(min_length=1)
    semantic: SemanticDimension
    functional: FunctionalDimension
    technical: TechnicalDimension
    operational: OperationalDimension
    economic: EconomicDimension
    governance: GovernanceDimension
    contextual: ContextualDimension
    historical: HistoricalDimension
    provenance: ProvenanceRecord | None = None


class IntentObjective(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    outcome: str = ""
    priority: Literal["required", "preferred", "optional"] = "required"


class IntentConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1)
    value: Any
    type: Literal[
        "privacy",
        "residency",
        "security",
        "compatibility",
        "authorization",
        "cost",
        "latency",
        "other",
    ]
    hard: bool = True
    rationale: str = ""


class BusinessIntent(BaseModel):
    """Versioned business intent extracted from conversational or SDK input."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["3.0"] = "3.0"
    intent_id: str = Field(min_length=1)
    natural_language: str = Field(min_length=1)
    objectives: list[IntentObjective] = Field(default_factory=list)
    constraints: list[IntentConstraint] = Field(default_factory=list)
    inputs: dict[str, Any] = Field(default_factory=dict)
    expected_outputs: list[str] = Field(default_factory=list)
    clarification_status: Literal["complete", "needs_clarification", "approved"] = (
        "needs_clarification"
    )
    clarification_questions: list[str] = Field(default_factory=list)
    approval_required: bool = False
    provenance: ProvenanceRecord | None = None


class PlatformVertex(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    kind: Literal["intent", "capability", "service", "workflow", "gate", "adapter", "evidence"]
    label: str = ""
    sir: ServiceIntelligence | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class PlatformEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    kind: Literal[
        "depends_on", "produces", "consumes", "governed_by", "implements", "fallback", "approval"
    ]
    mappings: list[dict[str, Any]] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _no_self_edge(self) -> PlatformEdge:
        if self.source == self.target:
            raise ValueError("platform graph edges cannot be self-loops")
        return self


class PlatformGraph(BaseModel):
    """The canonical G=(V,E) platform graph shared by every Studio mode."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["3.0"] = "3.0"
    graph_id: str = Field(min_length=1)
    name: str = ""
    intent: BusinessIntent
    vertices: list[PlatformVertex] = Field(default_factory=list)
    edges: list[PlatformEdge] = Field(default_factory=list)
    provenance: ProvenanceRecord | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_graph(self) -> PlatformGraph:
        vertex_ids = [vertex.id for vertex in self.vertices]
        if len(set(vertex_ids)) != len(vertex_ids):
            raise ValueError("platform graph vertex ids must be unique")
        known = set(vertex_ids)
        for edge in self.edges:
            if edge.source not in known or edge.target not in known:
                raise ValueError(f"edge '{edge.id}' references an unknown vertex")

        adjacency: dict[str, list[str]] = {vertex_id: [] for vertex_id in vertex_ids}
        indegree = dict.fromkeys(vertex_ids, 0)
        for edge in self.edges:
            adjacency[edge.source].append(edge.target)
            indegree[edge.target] += 1
        queue = [vertex_id for vertex_id, degree in indegree.items() if degree == 0]
        visited = 0
        while queue:
            vertex_id = queue.pop(0)
            visited += 1
            for target in adjacency[vertex_id]:
                indegree[target] -= 1
                if indegree[target] == 0:
                    queue.append(target)
        if visited != len(vertex_ids):
            raise ValueError("platform graph must be acyclic")
        return self
