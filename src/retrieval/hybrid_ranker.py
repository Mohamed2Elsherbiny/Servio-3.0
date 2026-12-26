"""Weighted fusion of dense-vector, WordNet lexical and aspect-constraint scores.

    Score(q, s) = alpha * S_vector(q, s) + beta * S_wordnet(q, s) + gamma * S_aspect(c, s)

Every returned candidate carries a :class:`ScoreBreakdown` (raw component scores, the
weights used, the fused score, eligibility and a human-readable justification) so the
composer and MCP clients can explain why a service was selected.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from servio.core.models import (
    AspectConstraints,
    FusionWeights,
    ScoreBreakdown,
    ScoredCandidate,
    ServiceRecord,
)
from servio.retrieval.aspect_parser import evaluate_constraints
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
        aspect_score = round(clamp_unit(evaluation.score), 6)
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
            f"hard failures: {evaluation.hard_failures or 'none'}"
        )

        breakdown = ScoreBreakdown(
            vector_score=vector,
            wordnet_score=wordnet_score,
            aspect_score=aspect_score,
            weights=weights,
            final_score=final_score,
            eligible=evaluation.eligible,
            hard_failures=list(evaluation.hard_failures),
            justification=justification,
        )
        return ScoredCandidate(service=record, score=breakdown, matched_subtask_id=matched_subtask_id)

    def rank(
        self,
        query: str,
        records: Sequence[ServiceRecord],
        vector_scores: Mapping[str, float],
        constraints: AspectConstraints,
        top_k: int,
        *,
        matched_subtask_id: str | None = None,
    ) -> list[ScoredCandidate]:
        """Fuse all signals and return up to *top_k* candidates.

        Eligible candidates always rank before ineligible ones (hard constraint
        violations). Ineligible candidates are only included to fill remaining slots
        when fewer than *top_k* eligible candidates exist, and remain flagged
        ``eligible=False`` so the composer never selects them silently.
        """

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
        scored.sort(
            key=lambda candidate: (
                0 if candidate.score.eligible else 1,
                -candidate.score.final_score,
                candidate.service.service_id,
            )
        )
        if len(scored) <= top_k:
            return scored
        eligible = [candidate for candidate in scored if candidate.score.eligible]
        ineligible = [candidate for candidate in scored if not candidate.score.eligible]
        if len(eligible) >= top_k:
            return eligible[:top_k]
        return eligible + ineligible[: top_k - len(eligible)]


def _fallback_text(record: ServiceRecord) -> str:
    # Local import avoids a module-level cycle between vector_store and hybrid_ranker.
    from servio.retrieval.vector_store import build_service_search_text

    return build_service_search_text(record)
