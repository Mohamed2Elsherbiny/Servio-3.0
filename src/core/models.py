"""Canonical Pydantic v2 models shared by Servio's retrieval, composition and API layers.

All public data crossing a layer boundary (services, scores, plans, execution traces)
is defined here so the FastAPI layer, the MCP server and the tests speak one schema.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from servio.aspects.models import CapabilityModel
from servio.core.contracts import (
    EvidenceGovernanceSummary,
    EvidenceKind,
    EvidenceRecord,
    ProvenanceRecord,
    RejectionRecord,
)

JsonType = Literal["string", "number", "integer", "boolean", "object", "array", "null"]


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""

    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    """Return a short, prefixed, URL-safe identifier."""

    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------------------
# Aspect enums & specs
# ---------------------------------------------------------------------------
class AuthenticationType(StrEnum):
    """Authentication scheme declared by a service's aspect spec."""

    NONE = "none"
    API_KEY = "api_key"
    OAUTH2 = "oauth2"
    JWT = "jwt"


class DataFormat(StrEnum):
    """Primary wire format declared by a service's aspect spec."""

    JSON = "json"
    XML = "xml"
    PROTOBUF = "protobuf"

    @property
    def media_type(self) -> str:
        """Return the HTTP media type for this format."""

        return {
            DataFormat.JSON: "application/json",
            DataFormat.XML: "application/xml",
            DataFormat.PROTOBUF: "application/x-protobuf",
        }[self]


class LatencyTier(StrEnum):
    """Coarse p95 latency tier declared by a service's aspect spec."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @property
    def rank(self) -> int:
        """Return the ordering rank (low=0, medium=1, high=2)."""

        return {LatencyTier.LOW: 0, LatencyTier.MEDIUM: 1, LatencyTier.HIGH: 2}[self]


class MismatchCode(StrEnum):
    """Deterministic codes emitted by the aspect compatibility matrix."""

    DATA_FORMAT = "DATA_FORMAT_MISMATCH"
    AUTHENTICATION = "AUTHENTICATION_MISMATCH"
    IDEMPOTENCY_GAP = "IDEMPOTENCY_GAP"
    IDEMPOTENCY_RISK = "IDEMPOTENCY_RISK"
    RATE_LIMIT_DROP = "RATE_LIMIT_DROP"
    LATENCY_TIER_DEGRADED = "LATENCY_TIER_DEGRADED"
    COMPLIANCE = "COMPLIANCE_GAP"


class MismatchSeverity(StrEnum):
    """Severity of an aspect mismatch between two chained services."""

    ADAPTER_REQUIRED = "adapter_required"  # resolvable by weaving middleware
    WARNING = "warning"  # recorded but requires no adapter
    HARD_CONFLICT = "hard_conflict"  # unresolvable: reject the edge / candidate


class WovenAspectKind(StrEnum):
    """Kinds of middleware / adapters the aspect weaver can inject."""

    FORMAT_TRANSFORM = "format_transform"
    AUTH_BRIDGE = "auth_bridge"
    IDEMPOTENCY_GUARD = "idempotency_guard"
    RATE_LIMIT_GUARD = "rate_limit_guard"
    TIMEOUT_BUDGET = "timeout_budget"


class AspectSpec(BaseModel):
    """Cross-cutting aspect metadata parsed from an XSD-validated XML aspect spec."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    service_id: str = Field(
        description="Service identifier; must match the paired OpenAPI service."
    )
    schema_version: str = Field(
        default="2.0", description="Aspect XML schema version (fixed at 2.0)."
    )
    authentication: AuthenticationType = Field(
        description="Authentication scheme the service requires."
    )
    data_format: DataFormat = Field(description="Primary request/response wire format.")
    idempotency: bool = Field(description="Whether repeated calls with the same key are safe.")
    rate_limit: int = Field(gt=0, description="Sustained request budget in requests per minute.")
    rate_limit_burst: int | None = Field(
        default=None, gt=0, description="Optional burst allowance."
    )
    latency_tier: LatencyTier = Field(description="Coarse p95 latency tier.")
    p95_latency_ms: int | None = Field(
        default=None, ge=0, description="Optional p95 latency in ms."
    )
    compliance: list[str] = Field(
        default_factory=list, description="Compliance standards the service satisfies."
    )
    idempotency_key_header: str = Field(
        default="Idempotency-Key", description="Header used for idempotency keys."
    )

    @field_validator("compliance")
    @classmethod
    def _normalize_compliance(cls, values: list[str]) -> list[str]:
        return sorted({value.strip().lower() for value in values if value.strip()})


class AspectConstraints(BaseModel):
    """User (or orchestrator) cross-cutting requirements used to score and filter services.

    Hard constraints reject a candidate when violated (compliance, authentication,
    rate limit, latency). Soft constraints only reduce the aspect score because the
    aspect weaver can bridge them with adapters (format transforms, idempotency guards).
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    required_compliance: list[str] = Field(
        default_factory=list, description="Standards every service must satisfy (hard)."
    )
    allowed_authentication: list[AuthenticationType] | None = Field(
        default=None, description="Authentication schemes permitted for each service (hard)."
    )
    preferred_data_format: DataFormat | None = Field(
        default=None, description="Preferred wire format (soft; mismatches are woven)."
    )
    require_idempotency: bool = Field(
        default=False, description="Whether services should be idempotent (soft)."
    )
    min_rate_limit: int | None = Field(
        default=None, gt=0, description="Minimum requests/minute per service (hard)."
    )
    max_latency_tier: LatencyTier | None = Field(
        default=None, description="Maximum latency tier per service (hard)."
    )
    required_permissions: list[str] = Field(
        default_factory=list, description="Permissions every selected service must expose (hard)."
    )
    allowed_data_residency: list[str] | None = Field(
        default=None,
        description="Permitted data residency regions; service residency must be known and allowed (hard).",
    )
    max_cost_per_service: float | None = Field(
        default=None, ge=0.0, description="Maximum known cost per selected service invocation."
    )
    max_total_cost: float | None = Field(
        default=None, ge=0.0, description="Maximum sum of known service costs in the composed plan."
    )

    @field_validator("required_compliance")
    @classmethod
    def _normalize_required_compliance(cls, values: list[str]) -> list[str]:
        return sorted({value.strip().lower() for value in values if value.strip()})

    def is_empty(self) -> bool:
        """Return True when no constraint is active."""

        return not (
            self.required_compliance
            or self.required_permissions
            or self.allowed_data_residency is not None
            or self.allowed_authentication is not None
            or self.preferred_data_format
            or self.require_idempotency
            or self.min_rate_limit is not None
            or self.max_latency_tier is not None
            or self.max_cost_per_service is not None
            or self.max_total_cost is not None
        )

    def merged_with(self, override: AspectConstraints | None) -> AspectConstraints:
        """Return a new constraint set where explicitly-set fields of *override* win.

        Compliance requirements are unioned so callers can only add, never silently drop,
        standards detected in the natural-language query.
        """

        if override is None:
            return self.model_copy(deep=True)
        merged = self.model_dump()
        for field_name in override.model_fields_set:
            value = getattr(override, field_name)
            if field_name in {"required_compliance", "required_permissions"}:
                merged[field_name] = sorted(set(getattr(self, field_name)) | set(value or []))
            else:
                merged[field_name] = value
        return AspectConstraints.model_validate(merged)


class ConstraintEvaluation(BaseModel):
    """Result of evaluating global aspect constraints against one service."""

    score: float = Field(
        ge=0.0,
        le=1.0,
        description="Fraction of active constraints satisfied; 0 if a hard failure exists.",
    )
    eligible: bool = Field(description="False when at least one hard constraint is violated.")
    satisfied: list[str] = Field(
        default_factory=list, description="Constraint keys that are satisfied."
    )
    unmet: list[str] = Field(
        default_factory=list, description="Soft constraints that are not satisfied."
    )
    hard_failures: list[str] = Field(
        default_factory=list, description="Human-readable hard constraint violations."
    )


class AspectMismatch(BaseModel):
    """A deterministic compatibility finding for a Service A -> Service B transition."""

    code: MismatchCode = Field(description="Stable mismatch code.")
    aspect: str = Field(description="Aspect field that differs (data_format, authentication, ...).")
    source_value: str = Field(description="Aspect value of the upstream service.")
    target_value: str = Field(description="Aspect value of the downstream service.")
    severity: MismatchSeverity = Field(description="Whether an adapter can resolve the mismatch.")
    resolvable: bool = Field(description="True when weaving an adapter makes the edge sound.")
    adapter_kind: WovenAspectKind | None = Field(
        default=None, description="Adapter kind that resolves the mismatch."
    )
    resolution: str | None = Field(
        default=None, description="Short deterministic resolution strategy."
    )
    description: str = Field(description="Human-readable explanation.")


# ---------------------------------------------------------------------------
# JSON Schema field descriptors & services
# ---------------------------------------------------------------------------
class FieldSpec(BaseModel):
    """A flattened leaf field (or free-form object/array) of a JSON Schema."""

    path: str = Field(
        description="Dot-separated path from the schema root, e.g. 'extracted_fields.tax_id'."
    )
    name: str = Field(description="Leaf field name, e.g. 'tax_id'.")
    type: JsonType = Field(description="JSON Schema primitive/container type.")
    required: bool = Field(
        default=False, description="True when the field and all its ancestors are required."
    )
    description: str = Field(default="", description="Field description from the JSON Schema.")
    format: str | None = Field(default=None, description="Optional JSON Schema format hint.")
    enum: list[Any] | None = Field(
        default=None, description="Optional enumeration of allowed values."
    )
    default: Any = Field(default=None, description="Default value when has_default is True.")
    has_default: bool = Field(
        default=False, description="Whether the schema declares a default value."
    )
    items_type: str | None = Field(default=None, description="Item type for array fields.")


class EndpointSpec(BaseModel):
    """One operation of a service derived from its OpenAPI document."""

    operation_id: str = Field(description="OpenAPI operationId.")
    method: str = Field(description="Uppercase HTTP method.")
    path: str = Field(description="Path template relative to the service base URL.")
    summary: str = Field(description="Short operation summary.")
    description: str = Field(default="", description="Longer operation description.")
    tags: list[str] = Field(default_factory=list, description="OpenAPI tags.")
    request_content_type: str = Field(
        default="application/json", description="Request media type supported by the service."
    )
    response_content_type: str = Field(
        default="application/json", description="Response media type returned by the service."
    )
    input_schema: dict[str, Any] = Field(description="JSON Schema for the request body.")
    output_schema: dict[str, Any] = Field(description="JSON Schema for the success response body.")
    input_fields: list[FieldSpec] = Field(
        default_factory=list, description="Flattened request fields."
    )
    output_fields: list[FieldSpec] = Field(
        default_factory=list, description="Flattened response fields."
    )

    @field_validator("method")
    @classmethod
    def _upper_method(cls, value: str) -> str:
        return value.upper()

    def searchable_text(self) -> str:
        """Return the lexical/embedding text describing this operation."""

        return " ".join(
            part
            for part in (self.operation_id, self.summary, self.description, " ".join(self.tags))
            if part
        )


class ServiceRecord(BaseModel):
    """Canonical service record loaded from a registry catalog (OpenAPI + aspect XML)."""

    service_id: str = Field(description="Unique service identifier within its registry.")
    name: str = Field(description="Human-readable service name.")
    registry: str = Field(description="Registry that owns this service (disjoint catalog).")
    version: str = Field(description="Service version from OpenAPI info.version.")
    description: str = Field(description="Service description from OpenAPI info.description.")
    base_url: str = Field(description="Base URL for the service (without the endpoint path).")
    endpoints: list[EndpointSpec] = Field(
        min_length=1, description="Operations exposed by the service."
    )
    aspects: AspectSpec = Field(description="Cross-cutting aspects for the service.")
    tags: list[str] = Field(default_factory=list, description="Service-level tags.")
    search_text: str = Field(
        default="", description="Indexed text combining metadata, operations and aspects."
    )
    capability: CapabilityModel | None = Field(
        default=None,
        description="Unified functional, operational, governance, and compatibility capability model.",
    )
    evidence: list[EvidenceRecord] = Field(
        default_factory=list,
        description="Evidence records associated with descriptor and aspect claims.",
    )

    @model_validator(mode="after")
    def _check_aspect_service_id(self) -> ServiceRecord:
        if self.aspects.service_id != self.service_id:
            raise ValueError(
                f"aspect spec serviceId '{self.aspects.service_id}' does not match service '{self.service_id}'"
            )
        return self

    def endpoint(self, operation_id: str) -> EndpointSpec:
        """Return the endpoint with *operation_id* or raise ``KeyError``."""

        for endpoint in self.endpoints:
            if endpoint.operation_id == operation_id:
                return endpoint
        known = ", ".join(ep.operation_id for ep in self.endpoints)
        raise KeyError(
            f"service '{self.service_id}' has no operation '{operation_id}' (known: {known})"
        )


class RegistryInfo(BaseModel):
    """Summary of a loaded disjoint registry."""

    registry_id: str = Field(description="Registry identifier.")
    display_name: str = Field(description="Human-readable registry name.")
    description: str = Field(default="", description="Registry description.")
    source: str = Field(
        description="Where the catalog was loaded from (directory path or HTTP URL)."
    )
    service_ids: list[str] = Field(
        default_factory=list, description="Service identifiers owned by this registry."
    )
    collection: str = Field(
        default="", description="Vector index collection backing this registry."
    )


class FusionWeights(BaseModel):
    """Weights of the hybrid score formula (alpha, beta, gamma must sum to 1.0)."""

    model_config = ConfigDict(extra="forbid")

    alpha: float = Field(ge=0.0, description="Weight of dense vector similarity.")
    beta: float = Field(ge=0.0, description="Weight of WordNet lexical similarity.")
    gamma: float = Field(ge=0.0, description="Weight of aspect constraint satisfaction.")

    @model_validator(mode="after")
    def _weights_sum_to_one(self) -> FusionWeights:
        total = self.alpha + self.beta + self.gamma
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"fusion weights alpha+beta+gamma must sum to 1.0 (got {total:.6f})")
        return self


class ScoreBreakdown(BaseModel):
    """Explainable score decomposition for one candidate service."""

    vector_score: float = Field(ge=0.0, le=1.0, description="Cosine similarity mapped to [0, 1].")
    wordnet_score: float = Field(
        ge=0.0, le=1.0, description="WordNet lexical similarity mapped to [0, 1]."
    )
    aspect_score: float = Field(
        ge=0.0, le=1.0, description="Constraint-satisfaction score in [0, 1]."
    )
    weights: FusionWeights = Field(description="Fusion weights used for this score.")
    final_score: float = Field(
        ge=0.0, le=1.0, description="alpha*vector + beta*wordnet + gamma*aspect."
    )
    eligible: bool = Field(
        default=True, description="False when hard aspect constraints are violated."
    )
    hard_failures: list[str] = Field(
        default_factory=list, description="Hard constraint failures, if any."
    )
    justification: str = Field(default="", description="Human-readable explanation of the score.")


class ScoredCandidate(BaseModel):
    """A service candidate returned by hybrid retrieval, including its score breakdown."""

    service: ServiceRecord = Field(description="Full canonical service record.")
    score: ScoreBreakdown = Field(description="Explainable retrieval score.")
    matched_subtask_id: str | None = Field(
        default=None, description="Sub-task this candidate was retrieved for."
    )
    provenance: ProvenanceRecord | None = Field(
        default=None,
        description="Evidence and policy provenance for this verification and ranking decision.",
    )
    evidence_status: Literal[
        "declared", "documented", "observed", "verified", "conflicting", "uncertain"
    ] = Field(
        default="documented",
        description="Strongest/effective evidence status for the selected capability claim.",
    )

    @property
    def service_id(self) -> str:
        return self.service.service_id

    @property
    def registry(self) -> str:
        return self.service.registry


# ---------------------------------------------------------------------------
# Orchestration: sub-tasks & discovery
# ---------------------------------------------------------------------------
class SubTask(BaseModel):
    """An abstract capability request produced by intent decomposition."""

    id: str = Field(description="Stable sub-task id, e.g. 'st-1'.")
    description: str = Field(min_length=1, description="Natural-language capability description.")
    action: str = Field(
        default="process", description="Primary action verb detected in the sub-task."
    )
    obj: str = Field(default="", description="Primary object phrase of the sub-task.")
    order: int = Field(default=0, ge=0, description="Zero-based position in the decomposed intent.")
    depends_on: list[str] = Field(
        default_factory=list, description="Optional planner dependency hints (advisory)."
    )


class IntentPlan(BaseModel):
    """Result of task decomposition: ordered sub-tasks plus global aspect constraints."""

    query: str = Field(description="Original natural-language query.")
    subtasks: list[SubTask] = Field(min_length=1, description="Ordered abstract sub-tasks.")
    constraints: AspectConstraints = Field(
        default_factory=AspectConstraints, description="Global cross-cutting constraints."
    )
    planner_mode: str = Field(
        description="Planner that produced this decomposition, e.g. 'deterministic' or 'llm:ollama:...'."
    )
    notes: list[str] = Field(
        default_factory=list, description="Planner diagnostics (e.g. explicit fallbacks)."
    )


class SubtaskCandidates(BaseModel):
    """Ranked candidates for a single sub-task."""

    subtask: SubTask = Field(description="The sub-task that was searched.")
    candidates: list[ScoredCandidate] = Field(
        default_factory=list, description="Top-k candidates in descending rank order."
    )
    rejections: list[RejectionRecord] = Field(
        default_factory=list,
        description="Infeasible candidates rejected before or during ranking.",
    )
    tradeoffs: dict[str, Any] = Field(
        default_factory=dict,
        description="Side-by-side cost, latency, privacy, limitation, and rejection explanations.",
    )


class DiscoveryResult(BaseModel):
    """Discovery-phase output across all registries."""

    query: str = Field(description="Original query.")
    planner_mode: str = Field(description="Planner mode used for decomposition.")
    constraints: AspectConstraints = Field(description="Effective global aspect constraints.")
    subtasks: list[SubTask] = Field(description="Decomposed sub-tasks.")
    results: list[SubtaskCandidates] = Field(
        description="Per-sub-task candidate lists with score breakdowns."
    )


# ---------------------------------------------------------------------------
# Composition plan
# ---------------------------------------------------------------------------
class InputBinding(BaseModel):
    """Binds a target input field to a constant or to a caller-supplied external input."""

    target_path: str = Field(description="Dot path of the input field on the target node.")
    kind: Literal["external", "constant"] = Field(
        description="'external' reads execution inputs (with optional default); 'constant' is fixed."
    )
    value: Any = Field(
        default=None, description="Constant value, or default value for external inputs."
    )
    required: bool = Field(
        default=True, description="Whether a value must be present at execution time."
    )
    description: str = Field(default="", description="Why this binding exists.")


class FieldMapping(BaseModel):
    """Explicit data-flow mapping from one source node output to one target node input."""

    source_node_id: str = Field(description="Upstream plan node id.")
    source_path: str = Field(description="Dot path of the source output field.")
    source_type: JsonType = Field(description="JSON type of the source field.")
    target_node_id: str = Field(description="Downstream plan node id.")
    target_path: str = Field(description="Dot path of the target input field.")
    target_type: JsonType = Field(description="JSON type of the target field.")
    transform: Literal["identity", "rename", "cast", "cast_and_rename", "semantic_fallback"] = (
        Field(description="Deterministic runtime transformation.")
    )
    rule: Literal["exact_name", "name_token_overlap", "lexical_synonym", "type_fallback"] = Field(
        description="Why the mapping was selected."
    )
    confidence: float = Field(
        ge=0.0, le=1.0, description="Heuristic confidence of the mapping in [0, 1]."
    )


class PlanEdge(BaseModel):
    """Directed data-flow edge between two plan nodes."""

    id: str = Field(description="Edge id, e.g. 'e1'.")
    source_node_id: str = Field(description="Node producing the data.")
    target_node_id: str = Field(description="Node consuming the data.")
    mappings: list[FieldMapping] = Field(
        min_length=1, description="Field-level mappings carried by the edge."
    )
    mismatches: list[AspectMismatch] = Field(
        default_factory=list, description="Detected aspect transitions on this edge."
    )
    woven_aspect_ids: list[str] = Field(
        default_factory=list, description="Woven adapters attached to this edge."
    )

    @model_validator(mode="after")
    def _consistent_endpoints(self) -> PlanEdge:
        if self.source_node_id == self.target_node_id:
            raise ValueError(f"edge '{self.id}' is a self-loop")
        for mapping in self.mappings:
            if (
                mapping.source_node_id != self.source_node_id
                or mapping.target_node_id != self.target_node_id
            ):
                raise ValueError(f"edge '{self.id}' has a mapping with mismatched node endpoints")
        return self


class FallbackService(BaseModel):
    """Schema- and aspect-compatible alternative endpoint for runtime recovery."""

    service_id: str
    name: str
    registry: str
    base_url: str
    operation_id: str
    method: str
    path: str
    aspects: AspectSpec
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    input_fields: list[FieldSpec]
    output_fields: list[FieldSpec]
    request_content_type: str
    response_content_type: str
    capability: CapabilityModel | None = None
    provenance: ProvenanceRecord | None = None


class WovenAspect(BaseModel):
    """Middleware / adapter injected to resolve an aspect mismatch."""

    id: str = Field(description="Woven aspect id, e.g. 'w1'.")
    kind: WovenAspectKind = Field(description="Adapter kind.")
    attach_to: Literal["edge", "node"] = Field(
        description="Whether the adapter wraps an edge or a node invocation."
    )
    source_node_id: str | None = Field(
        default=None, description="Source node for edge-scoped adapters."
    )
    target_node_id: str = Field(
        description="Node that receives the adapted request (or owns the node-scoped guard)."
    )
    code: MismatchCode = Field(description="Mismatch code this adapter resolves.")
    config: dict[str, Any] = Field(
        default_factory=dict, description="Deterministic adapter configuration."
    )
    reason: str = Field(description="Human-readable justification.")


class PlanNode(BaseModel):
    """One service invocation in a composition plan."""

    id: str = Field(description="Plan-local node id, e.g. 'n1'.")
    subtask_id: str = Field(description="Sub-task this node fulfils.")
    service_id: str = Field(description="Selected service id.")
    name: str = Field(description="Selected service name.")
    registry: str = Field(description="Registry owning the selected service.")
    base_url: str = Field(description="Service base URL (protocol + host + service prefix).")
    operation_id: str = Field(description="Selected endpoint operationId.")
    method: str = Field(description="HTTP method.")
    path: str = Field(description="Endpoint path relative to base_url.")
    description: str = Field(description="What this node does (from the endpoint summary).")
    aspects: AspectSpec = Field(description="Selected service aspects.")
    input_schema: dict[str, Any] = Field(description="Endpoint request JSON Schema.")
    output_schema: dict[str, Any] = Field(description="Endpoint response JSON Schema.")
    input_fields: list[FieldSpec] = Field(description="Flattened request fields.")
    output_fields: list[FieldSpec] = Field(description="Flattened response fields.")
    bindings: list[InputBinding] = Field(
        default_factory=list, description="External/constant input bindings."
    )
    candidate_score: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Retrieval final score of the chosen candidate."
    )
    request_content_type: str = Field(
        default="application/json", description="Request media type for the endpoint."
    )
    response_content_type: str = Field(
        default="application/json", description="Response media type for the endpoint."
    )
    capability: CapabilityModel | None = Field(
        default=None, description="Unified selected service capabilities."
    )
    provenance: ProvenanceRecord | None = Field(
        default=None, description="Evidence provenance for this selection."
    )
    fallbacks: list[FallbackService] = Field(
        default_factory=list,
        description="Compatible alternatives allowed for deterministic runtime recovery.",
    )
    action_policy: Literal[
        "automatic",
        "approval_required",
        "policy_prohibited",
        "human_escalation",
        "retry_fallback",
    ] = Field(
        default="automatic",
        description="Governance classification controlling runtime authorization.",
    )


class ExecutionLevel(BaseModel):
    """One topological level of the DAG; all nodes in a level may execute concurrently."""

    level: int = Field(ge=0, description="Zero-based level index.")
    node_ids: list[str] = Field(min_length=1, description="Node ids at this level.")


class UnmetConstraint(BaseModel):
    """A user constraint that the final plan could not fully satisfy."""

    constraint: str = Field(description="Constraint key, e.g. 'preferred_data_format'.")
    detail: str = Field(description="What was required versus what was achieved.")
    severity: Literal["soft", "hard"] = Field(
        description="Hard constraints are only emitted when no candidate satisfied them."
    )
    node_id: str | None = Field(
        default=None, description="Node the unmet constraint relates to, if any."
    )


class RejectedAttempt(BaseModel):
    """A candidate combination rejected during conflict resolution (kept for explainability)."""

    selection: dict[str, str] = Field(
        description="Mapping of sub-task id -> service id for the rejected combination."
    )
    code: str = Field(description="Machine-readable rejection reason.")
    reason: str = Field(description="Human-readable rejection reason.")
    provenance: ProvenanceRecord | None = Field(
        default=None,
        description="Evidence supporting the attempted services and reason for rejection.",
    )


class ApprovalGate(BaseModel):
    """Human checkpoint attached to a canonical execution target."""

    model_config = ConfigDict(extra="forbid")

    gate_id: str = Field(min_length=1)
    target_node_id: str = Field(min_length=1)
    status: Literal["pending", "approved", "rejected"] = "pending"
    reason: str = ""


class CompositionPlan(BaseModel):
    """Executable, self-contained DAG plan produced by the composition engine."""

    plan_id: str = Field(description="Unique plan id.")
    query: str = Field(description="Original natural-language query.")
    nodes: list[PlanNode] = Field(
        min_length=1, description="Selected services with bound endpoints and aspects."
    )
    edges: list[PlanEdge] = Field(
        default_factory=list, description="Data-flow edges with explicit field mappings."
    )
    woven_aspects: list[WovenAspect] = Field(
        default_factory=list, description="Adapters/middleware injected by the aspect weaver."
    )
    execution_order: list[ExecutionLevel] = Field(
        min_length=1, description="Topological levels (level-by-level execution order)."
    )
    unmet_constraints: list[UnmetConstraint] = Field(
        default_factory=list, description="Constraints the plan could not satisfy."
    )
    confidence_score: float = Field(
        ge=0.0, le=1.0, description="Overall plan confidence in [0, 1]."
    )
    constraints: AspectConstraints = Field(
        default_factory=AspectConstraints, description="Effective global constraints."
    )
    planner_mode: str = Field(
        default="deterministic", description="Planner mode that decomposed the query."
    )
    created_at: datetime = Field(
        default_factory=utc_now, description="Plan creation timestamp (UTC)."
    )
    warnings: list[str] = Field(default_factory=list, description="Non-fatal planning warnings.")
    rejections: list[RejectedAttempt] = Field(
        default_factory=list,
        description="Candidate combinations rejected during conflict resolution.",
    )
    approval_gates: list[ApprovalGate] = Field(
        default_factory=list,
        description="Human or policy approval checkpoints in canonical execution order.",
    )
    evidence_governance: EvidenceGovernanceSummary | None = Field(
        default=None,
        description="Aggregate evidence and governance decisions attached to the plan.",
    )

    @model_validator(mode="after")
    def _validate_dag_structure(self) -> CompositionPlan:
        node_ids = [node.id for node in self.nodes]
        if len(set(node_ids)) != len(node_ids):
            raise ValueError("plan node ids must be unique")
        known = set(node_ids)
        level_of: dict[str, int] = {}
        for index, level in enumerate(self.execution_order):
            if level.level != index:
                raise ValueError(
                    f"execution_order levels must be contiguous from 0 (got level {level.level} at index {index})"
                )
            for node_id in level.node_ids:
                if node_id not in known:
                    raise ValueError(f"execution_order references unknown node '{node_id}'")
                if node_id in level_of:
                    raise ValueError(f"node '{node_id}' appears in more than one execution level")
                level_of[node_id] = level.level
        if set(level_of) != known:
            missing = sorted(known - set(level_of))
            raise ValueError(f"execution_order is missing nodes: {missing}")
        edge_ids: set[str] = set()
        for edge in self.edges:
            if edge.id in edge_ids:
                raise ValueError(f"duplicate edge id '{edge.id}'")
            edge_ids.add(edge.id)
            for endpoint in (edge.source_node_id, edge.target_node_id):
                if endpoint not in known:
                    raise ValueError(f"edge '{edge.id}' references unknown node '{endpoint}'")
            if level_of[edge.source_node_id] >= level_of[edge.target_node_id]:
                raise ValueError(
                    f"edge '{edge.id}' ({edge.source_node_id} -> {edge.target_node_id}) violates topological order; "
                    "the graph must be acyclic and edges must point to a strictly later level"
                )
        woven_ids = [woven.id for woven in self.woven_aspects]
        if len(set(woven_ids)) != len(woven_ids):
            raise ValueError("woven aspect ids must be unique")
        for edge in self.edges:
            for woven_id in edge.woven_aspect_ids:
                if woven_id not in woven_ids:
                    raise ValueError(
                        f"edge '{edge.id}' references unknown woven aspect '{woven_id}'"
                    )
        provenance_covered = sum(
            1
            for node in self.nodes
            if node.provenance is not None and bool(node.provenance.evidence)
        )
        conflicting = sum(
            1
            for node in self.nodes
            if node.provenance is not None
            and any(
                evidence.kind == EvidenceKind.CONFLICTING or evidence.conflicting
                for evidence in node.provenance.evidence
            )
        )
        uncertain = sum(
            1
            for node in self.nodes
            if node.provenance is not None
            and any(
                evidence.kind == EvidenceKind.UNCERTAIN for evidence in node.provenance.evidence
            )
        )
        policy_gate_count = len(self.approval_gates) + sum(
            1
            for node in self.nodes
            if node.action_policy
            in {
                "policy_prohibited",
                "approval_required",
                "human_escalation",
            }
        )
        self.evidence_governance = EvidenceGovernanceSummary(
            selected_nodes=len(self.nodes),
            provenance_coverage=round(provenance_covered / len(self.nodes), 6),
            conflicting_evidence_nodes=conflicting,
            uncertain_evidence_nodes=uncertain,
            rejected_attempts=len(self.rejections),
            woven_adapters=len(self.woven_aspects),
            policy_gate_count=policy_gate_count,
        )
        return self

    def node(self, node_id: str) -> PlanNode:
        """Return the node with *node_id* or raise ``KeyError``."""

        for node in self.nodes:
            if node.id == node_id:
                return node
        raise KeyError(f"plan '{self.plan_id}' has no node '{node_id}'")


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------
class NodeTrace(BaseModel):
    """Per-node execution record (dry-run or real HTTP)."""

    node_id: str = Field(description="Plan node id.")
    service_id: str = Field(description="Executed service id.")
    level: int = Field(ge=0, description="Topological level of the node.")
    status: Literal["succeeded", "failed", "skipped"] = Field(description="Node outcome.")
    dry_run: bool = Field(description="True for simulated execution.")
    request_url: str = Field(description="URL that was (or would be) called.")
    request_payload: dict[str, Any] = Field(
        description="Payload after adapters and mappings were applied."
    )
    response_payload: dict[str, Any] | None = Field(
        default=None, description="Node output (mock or real)."
    )
    adaptations: list[str] = Field(
        default_factory=list,
        description="Woven adapters applied while preparing/sending the request.",
    )
    started_at: datetime = Field(description="UTC start time.")
    duration_ms: float = Field(ge=0.0, description="Wall-clock duration of the node execution.")
    error: str | None = Field(default=None, description="Error message when the node failed.")
    http_status: int | None = Field(default=None, description="HTTP status code for real calls.")
    replayed: bool = Field(
        default=False, description="True when restored from an execution checkpoint."
    )
    fallback_from: str | None = Field(
        default=None, description="Primary service id when a fallback was used."
    )
    policy_decision: dict[str, Any] = Field(
        default_factory=dict,
        description="Traceable policy classification and approval/recovery decision.",
    )


class ExecutionCheckpoint(BaseModel):
    """Safe checkpoint reference; payloads stay in the executor's process-local store."""

    checkpoint_id: str
    plan_id: str
    completed_node_ids: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)


class ExecutionResult(BaseModel):
    """Result of executing a CompositionPlan."""

    execution_id: str = Field(description="Unique execution id.")
    plan_id: str = Field(description="Executed plan id.")
    dry_run: bool = Field(description="True when no real HTTP calls were made.")
    status: Literal["completed", "failed"] = Field(description="Overall execution status.")
    node_traces: list[NodeTrace] = Field(
        default_factory=list, description="Trace records ordered by completion."
    )
    final_outputs: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="Outputs of sink nodes (by node id)."
    )
    started_at: datetime = Field(default_factory=utc_now, description="UTC start time.")
    duration_ms: float = Field(ge=0.0, description="Wall-clock duration of the whole run.")
    error: str | None = Field(default=None, description="Top-level error when the run failed.")
    checkpoint: ExecutionCheckpoint | None = Field(
        default=None, description="Process-local resume checkpoint reference."
    )


# ---------------------------------------------------------------------------
# API / MCP request & response envelopes
# ---------------------------------------------------------------------------
class DiscoverRequest(BaseModel):
    """Request body for ``POST /discover``."""

    query: str = Field(min_length=2, description="Natural-language capability query.")
    top_k: int = Field(default=3, ge=1, le=20, description="Maximum candidates per sub-task.")
    constraints: AspectConstraints | None = Field(
        default=None, description="Explicit constraints merged over parsed ones."
    )
    ranking_policy: Literal["weighted", "pareto"] = Field(
        default="weighted",
        description="Configurable ranking policy; hard constraints are always applied before ranking.",
    )


class ComposeRequest(DiscoverRequest):
    """Request body for ``POST /compose``."""

    inputs: dict[str, Any] = Field(
        default_factory=dict, description="Caller input hints used for external bindings."
    )


class ExecuteRequest(BaseModel):
    """Request body for ``POST /execute``: provide either a plan or a query."""

    plan: CompositionPlan | None = Field(
        default=None, description="Plan to execute (from /compose)."
    )
    query: str | None = Field(default=None, description="Query to compose then execute.")
    top_k: int = Field(
        default=3, ge=1, le=20, description="Top-k per sub-task when composing from a query."
    )
    constraints: AspectConstraints | None = Field(
        default=None, description="Explicit constraints when composing from a query."
    )
    inputs: dict[str, Any] = Field(
        default_factory=dict, description="External inputs for execution."
    )
    dry_run: bool = Field(
        default=True, description="When true, simulate with deterministic mock payloads."
    )
    resume: bool = Field(
        default=False,
        description="Resume completed nodes from a process-local checkpoint for the same plan and inputs.",
    )
    approvals: dict[str, bool] = Field(
        default_factory=dict,
        description="Explicit human decisions for approval-required execution gates.",
    )

    @model_validator(mode="after")
    def _exactly_one_source(self) -> ExecuteRequest:
        has_plan = self.plan is not None
        has_query = self.query is not None and self.query.strip() != ""
        if has_plan == has_query:
            raise ValueError("provide exactly one of 'plan' or 'query'")
        return self


class ExecuteResponse(BaseModel):
    """Response body for ``POST /execute``."""

    plan: CompositionPlan = Field(description="Executed plan.")
    execution: ExecutionResult = Field(description="Execution result and per-node trace.")


class HealthStatus(BaseModel):
    """Response body for ``GET /health``."""

    status: Literal["ok", "degraded"] = Field(description="Overall health.")
    app: str = Field(description="Application name.")
    version: str = Field(description="Application version.")
    registries: list[RegistryInfo] = Field(default_factory=list, description="Loaded registries.")
    llm: dict[str, Any] = Field(
        default_factory=dict, description="Resolved LLM provider information."
    )
    embedding: dict[str, Any] = Field(
        default_factory=dict, description="Resolved embedding provider information."
    )
    vector_store: dict[str, Any] = Field(
        default_factory=dict, description="Vector store information."
    )
    wordnet: dict[str, Any] = Field(
        default_factory=dict, description="WordNet availability information."
    )
    services_indexed: int = Field(
        default=0, ge=0, description="Total services indexed across registries."
    )


# Rebuild models that use forward references (kept explicit for Pydantic v2 safety).
for _model in (
    AspectSpec,
    AspectConstraints,
    AspectMismatch,
    FieldSpec,
    EndpointSpec,
    ServiceRecord,
    ScoreBreakdown,
    ScoredCandidate,
    DiscoveryResult,
    FieldMapping,
    PlanEdge,
    WovenAspect,
    PlanNode,
    CompositionPlan,
    NodeTrace,
    ExecutionResult,
    DiscoverRequest,
    ComposeRequest,
    ExecuteRequest,
    ExecuteResponse,
    HealthStatus,
    ApprovalGate,
):
    _model.model_rebuild()
