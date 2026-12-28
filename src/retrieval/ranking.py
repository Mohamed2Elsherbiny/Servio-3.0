"""Pluggable P2 ranking policies.

P2 starts with deterministic weighted and Pareto baselines. Policies receive only
the feasible set; hard constraints are enforced before ranking.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

    from servio.core.models import ScoredCandidate

RankingPolicyName = Literal["weighted", "pareto"]


class RankingPolicy(Protocol):
    name: RankingPolicyName

    def rank(self, candidates: Sequence[ScoredCandidate]) -> list[ScoredCandidate]: ...


class WeightedRankingPolicy:
    name: RankingPolicyName = "weighted"

    def rank(self, candidates: Sequence[ScoredCandidate]) -> list[ScoredCandidate]:
        return sorted(
            candidates,
            key=lambda candidate: (
                -candidate.score.final_score,
                -candidate.score.aspect_score,
                -candidate.score.vector_score,
                candidate.service.service_id,
            ),
        )


class ParetoRankingPolicy:
    name: RankingPolicyName = "pareto"

    def rank(self, candidates: Sequence[ScoredCandidate]) -> list[ScoredCandidate]:
        """Pareto-baseline ranking: lexicographic Pareto fronts, then weighted final score."""

        remaining = list(candidates)
        fronts: list[list[ScoredCandidate]] = []
        while remaining:
            dominated = set()
            for index, candidate in enumerate(remaining):
                vector = candidate.score.vector_score
                lexical = candidate.score.wordnet_score
                aspect = candidate.score.aspect_score
                for other_index, other in enumerate(remaining):
                    if index == other_index:
                        continue
                    if (
                        other.score.vector_score >= vector
                        and other.score.wordnet_score >= lexical
                        and other.score.aspect_score >= aspect
                        and (
                            other.score.vector_score > vector
                            or other.score.wordnet_score > lexical
                            or other.score.aspect_score > aspect
                        )
                    ):
                        dominated.add(index)
                        break
            front = [
                candidate for index, candidate in enumerate(remaining) if index not in dominated
            ]
            front.sort(
                key=lambda candidate: (
                    -candidate.score.final_score,
                    candidate.service.service_id,
                )
            )
            fronts.append(front)
            remaining = [candidate for candidate in remaining if candidate not in front]

        return [candidate for front in fronts for candidate in front]


def ranking_policy(name: RankingPolicyName = "weighted") -> RankingPolicy:
    if name == "weighted":
        return WeightedRankingPolicy()
    if name == "pareto":
        return ParetoRankingPolicy()
    raise ValueError(f"unsupported ranking policy: {name}")
