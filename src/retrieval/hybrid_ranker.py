"""Weighted fusion of dense-vector, WordNet lexical and aspect-constraint scores.

    Score(q, s) = alpha * S_vector(q, s) + beta * S_wordnet(q, s) + gamma * S_aspect(c, s)

Every returned candidate carries a :class:`ScoreBreakdown` (raw component scores, the
weights used, the fused score, eligibility and a human-readable justification) so the
composer and MCP clients can explain why a service was selected.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from servio.aspects.models import capability_constraint_failures
from servio.core.contracts import (
    EvidenceKind,
    EvidenceRecord,
    ProvenanceRecord,
    RejectionRecord,
)
from servio.core.models import (
    AspectConstraints,
    FusionWeights,
    ScoreBreakdown,
    ScoredCandidate,
    ServiceRecord,
)
from servio.retrieval.aspect_parser import evaluate_constraints
from servio.retrieval.ranking import RankingPolicyName, ranking_policy

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from servio.retrieval.wordnet_scorer import WordNetScorer


def clamp_unit(value: float) -> float:
    """Clamp a score to [0, 1]."""

    return max(0.0, min(1.0, float(value)))


def fuse_scores(
    vector_score: float,
    wordnet_score: float,
    aspect_score: float,
    weights: FusionWeights,
) -> float:
    """Apply the weighted fusion formula and return a score rounded to 6 decimals."""

    fused = (
        weights.alpha * clamp_unit(vector_score)
        + weights.beta * clamp_unit(wordnet_score)
        + weights.gamma * clamp_unit(aspect_score)
    )
    return round(clamp_unit(fused), 6)


class HybridRanker:
    """Scores and ranks service candidates for a (sub-)query with full explainability."""

    def __init__(self, *, wordnet: WordNetScorer, weights: FusionWeights) -> None:
        self.wordnet = wordnet
        self.weights = weights

    def score_candidate(
        self,
        query: str,
        record: ServiceRecord,
        *,
        vector_score: float,
        constraints: AspectConstraints,
        matched_subtask_id: str | None = None,
    ) -> ScoredCandidate:
        """Score one candidate and build its :class:`ScoreBreakdown`."""

        vector = round(clamp_unit(vector_score), 6)
        lexical = self.wordnet.score_detailed(query, record.search_text or _fallback_text(record))
        wordnet_score = round(clamp_unit(lexical.score), 6)
        evaluation = evaluate_constraints(constraints, record.aspects)
        capability_failures = capability_constraint_failures(record.capability, constraints)
        hard_failures = [*evaluation.hard_failures, *capability_failures]
        evidence = list(record.evidence)
        if record.capability is not None:
            evidence.extend(record.capability.functional.evidence)
            evidence.extend(record.capability.operational.evidence)
            evidence.extend(record.capability.governance.evidence)
            evidence.extend(record.capability.compatibility.evidence)
        evidence = list({item.model_dump_json(): item for item in evidence}.values())
        evidence_conflicts = any(
            item.kind == EvidenceKind.CONFLICTING or item.conflicting for item in evidence
        )
        if evidence_conflicts:
            hard_failures.append("capability evidence is conflicting")
        eligible = evaluation.eligible and not capability_failures and not evidence_conflicts
        aspect_score = 0.0 if not eligible else round(clamp_unit(evaluation.score), 6)
        final_score = fuse_scores(vector, wordnet_score, aspect_score, self.weights)

        matched_terms = [
            f"{match.query_term}~{match.matched_term}({match.method}:{match.similarity:.2f})"
            for match in lexical.matches
            if match.similarity > 0.0 and match.matched_term is not None
        ]
        lexical_text = ", ".join(matched_terms[:6]) if matched_terms else "none"
        weights = self.weights
        justification = (
            f"vector={vector:.3f}*{weights.alpha:.2f} + wordnet={wordnet_score:.3f}*{weights.beta:.2f} "
            f"+ aspect={aspect_score:.3f}*{weights.gamma:.2f} = {final_score:.3f} | "
            f"lexical matches: {lexical_text} | "
            f"aspects satisfied: {evaluation.satisfied or 'none'}; "
            f"unmet: {evaluation.unmet or 'none'}; "
            f"hard failures: {hard_failures or 'none'}"
        )

        breakdown = ScoreBreakdown(
            vector_score=vector,
            wordnet_score=wordnet_score,
            aspect_score=aspect_score,
            weights=weights,
            final_score=final_score,
            eligible=eligible,
            hard_failures=hard_failures,
            justification=justification,
        )
        if not evidence:
            evidence = [
                EvidenceRecord(
                    kind=EvidenceKind.UNCERTAIN,
                    source="registry",
                    claim="No descriptor evidence was attached to this service record",
                    conflicting=False,
                )
            ]
        evidence_status = "uncertain"
        status_rank = {
            "uncertain": 0,
            "declared": 1,
            "documented": 2,
            "observed": 3,
            "verified": 4,
            "conflicting": -1,
        }
        if any(item.kind == EvidenceKind.CONFLICTING or item.conflicting for item in evidence):
            evidence_status = "conflicting"
        for item in evidence:
            if evidence_status == "conflicting":
                break
            item_status = item.kind.value
            if status_rank.get(item_status, 0) > status_rank[evidence_status]:
                evidence_status = item_status
        provenance = ProvenanceRecord(
            evidence=evidence,
            policy_id="servio-p2-aspect-hybrid",
            policy_version="2.0.0",
        )
        return ScoredCandidate(
            service=record,
            score=breakdown,
            matched_subtask_id=matched_subtask_id,
            provenance=provenance,
            evidence_status=evidence_status,
        )

    def rank(
        self,
        query: str,
        records: Sequence[ServiceRecord],
        vector_scores: Mapping[str, float],
        constraints: AspectConstraints,
        top_k: int,
        *,
        matched_subtask_id: str | None = None,
        policy: RankingPolicyName = "weighted",
    ) -> list[ScoredCandidate]:
        candidates, _ = self.rank_with_rejections(
            query,
            records,
            vector_scores,
            constraints,
            top_k,
            matched_subtask_id=matched_subtask_id,
            policy=policy,
        )
        return candidates

    def rank_with_rejections(
        self,
        query: str,
        records: Sequence[ServiceRecord],
        vector_scores: Mapping[str, float],
        constraints: AspectConstraints,
        top_k: int,
        *,
        matched_subtask_id: str | None = None,
        policy: RankingPolicyName = "weighted",
    ) -> tuple[list[ScoredCandidate], list[RejectionRecord]]:
        """Filter to the valid set, emit rejections, then rank only feasible candidates."""

        if top_k <= 0:
            raise ValueError(f"top_k must be positive (got {top_k})")
        scored = [
            self.score_candidate(
                query,
                record,
                vector_score=float(vector_scores.get(record.service_id, 0.0)),
                constraints=constraints,
                matched_subtask_id=matched_subtask_id,
            )
            for record in records
        ]
        feasible = [candidate for candidate in scored if candidate.score.eligible]
        rejected = [
            RejectionRecord(
                service_id=candidate.service_id,
                code="hard_constraint_violation",
                reason="; ".join(candidate.score.hard_failures)
                if candidate.score.hard_failures
                else "candidate violated one or more hard constraints",
                provenance=candidate.provenance
                or ProvenanceRecord(
                    evidence=[],
                    policy_id="servio-p2-aspect-hybrid",
                    policy_version="2.0.0",
                ),
            )
            for candidate in scored
            if not candidate.score.eligible
        ]
        ranked = ranking_policy(policy).rank(feasible)
        return ranked[:top_k], rejected


def _fallback_text(record: ServiceRecord) -> str:
    # Local import avoids a module-level cycle between vector_store and hybrid_ranker.
    from servio.retrieval.vector_store import build_service_search_text

    return build_service_search_text(record)
