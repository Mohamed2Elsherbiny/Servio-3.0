"""Side-by-side candidate explanations with cost, latency, privacy, and limits."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from servio.core.contracts import RejectionRecord
from servio.core.models import ScoredCandidate


class CandidateAlternative(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str
    name: str
    score: float = Field(ge=0.0, le=1.0)
    cost_per_request: float | None = Field(default=None, ge=0.0)
    latency_ms: int | None = Field(default=None, ge=0)
    privacy_mode: str | None = None
    data_residency: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    why_selected_or_rejected: str


class DiscoveryTradeoffs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alternatives: list[CandidateAlternative] = Field(default_factory=list)
    rejected: list[RejectionRecord] = Field(default_factory=list)
    rejected_explanation: list[str] = Field(default_factory=list)


def explain_alternatives(
    candidates: list[ScoredCandidate],
    rejections: list[RejectionRecord],
) -> DiscoveryTradeoffs:
    alternatives: list[CandidateAlternative] = []
    for candidate in candidates:
        record = candidate.service
        capability = record.capability
        cost = capability.operational.cost_per_request if capability is not None else None
        latency = (
            capability.operational.p95_latency_ms
            if capability is not None
            else record.aspects.p95_latency_ms
        )
        privacy = capability.governance.privacy_mode if capability is not None else None
        residency = capability.governance.data_residency if capability is not None else []
        limitations: list[str] = []
        if record.aspects.idempotency is False:
            limitations.append("not declared idempotent")
        if record.aspects.rate_limit <= 30:
            limitations.append("low declared request rate")
        if not capability or not capability.operational.availability:
            limitations.append("availability is not verified")
        alternatives.append(
            CandidateAlternative(
                service_id=record.service_id,
                name=record.name,
                score=candidate.score.final_score,
                cost_per_request=cost,
                latency_ms=latency,
                privacy_mode=privacy,
                data_residency=residency,
                limitations=limitations,
                why_selected_or_rejected=candidate.score.justification,
            )
        )
    return DiscoveryTradeoffs(
        alternatives=alternatives,
        rejected=rejections,
        rejected_explanation=[
            f"{rejection.service_id}: {rejection.reason}" for rejection in rejections
        ],
    )
