"""P0 typed contracts for evidence, provenance, infeasibility, and selection decisions."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class EvidenceKind(str, Enum):
    DECLARED = "declared"
    DOCUMENTED = "documented"
    OBSERVED = "observed"
    VERIFIED = "verified"
    CONFLICTING = "conflicting"
    UNCERTAIN = "uncertain"


class EvidenceRecord(BaseModel):
    """A citeable evidence claim with explicit provenance."""

    model_config = ConfigDict(extra="forbid")

    kind: EvidenceKind
    source: str = Field(min_length=1)
    source_ref: str | None = None
    observed_at: datetime | None = None
    claim: str = Field(min_length=1)
    conflicting: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProvenanceRecord(BaseModel):
    """Structured provenance attached to discovery and composition decisions."""

    model_config = ConfigDict(extra="forbid")

    evidence: list[EvidenceRecord] = Field(default_factory=list)
    policy_id: str
    policy_version: str


class ConstraintResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    constraint: str
    satisfied: bool
    hard: bool
    evidence: list[EvidenceRecord] = Field(default_factory=list)
    reason: str


class RejectionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str
    code: str
    reason: str
    provenance: ProvenanceRecord


class SelectionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str
    selected: bool
    rank: int | None = Field(default=None, ge=1)
    score: float | None = Field(default=None, ge=0.0)
    constraints: list[ConstraintResult] = Field(default_factory=list)
    provenance: ProvenanceRecord


class InfeasibilityCode(str, Enum):
    HARD_CONSTRAINT_CONFLICT = "hard_constraint_conflict"
    NO_ELIGIBLE_CANDIDATE = "no_eligible_candidate"
    SCHEMA_INCOMPATIBLE = "schema_incompatible"
    ASPECT_CONFLICT = "aspect_conflict"
    PERMISSION_DENIED = "permission_denied"
    BUDGET_EXCEEDED = "budget_exceeded"
    VERSION_INCOMPATIBLE = "version_incompatible"


class InfeasibilityRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: InfeasibilityCode
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class EvidenceGovernanceSummary(BaseModel):
    """Typed aggregate of evidence and governance decisions in a composed plan."""

    model_config = ConfigDict(extra="forbid")

    selected_nodes: int = Field(ge=0)
    provenance_coverage: float = Field(ge=0.0, le=1.0)
    conflicting_evidence_nodes: int = Field(ge=0)
    uncertain_evidence_nodes: int = Field(ge=0)
    rejected_attempts: int = Field(ge=0)
    woven_adapters: int = Field(ge=0)
    policy_gate_count: int = Field(ge=0)


class RuntimeFeedbackRecord(BaseModel):
    """One deterministic observation of a service invocation."""

    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(min_length=1)
    success: bool
    latency_ms: float = Field(ge=0.0)
    status_code: int | None = Field(default=None, ge=100, le=599)
    source: str = "execution"
    observed_at: datetime | None = None


class RuntimeFeedbackSummary(BaseModel):
    """Aggregated runtime observations used by deterministic routing policies."""

    model_config = ConfigDict(extra="forbid")

    service_id: str
    observations: int = Field(ge=0)
    failures: int = Field(ge=0)
    failure_rate: float = Field(ge=0.0, le=1.0)
    latency_ewma_ms: float | None = Field(default=None, ge=0.0)
