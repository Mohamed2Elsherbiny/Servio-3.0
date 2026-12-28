"""In-memory runtime feedback aggregation and deterministic route ordering."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from servio.core.contracts import RuntimeFeedbackRecord, RuntimeFeedbackSummary

if TYPE_CHECKING:
    from collections.abc import Sequence


@dataclass
class _ServiceMetrics:
    observations: int = 0
    failures: int = 0
    latency_ewma_ms: float | None = None


class RuntimeFeedbackStore:
    """Aggregate observations without external infrastructure or nondeterministic policy."""

    def __init__(self, *, ewma_alpha: float = 0.3, failure_penalty_ms: float = 2000.0) -> None:
        if not 0.0 < ewma_alpha <= 1.0:
            raise ValueError("ewma_alpha must be within (0, 1]")
        if failure_penalty_ms < 0:
            raise ValueError("failure_penalty_ms must be non-negative")
        self.ewma_alpha = ewma_alpha
        self.failure_penalty_ms = failure_penalty_ms
        self._metrics: dict[str, _ServiceMetrics] = {}

    def ingest(self, record: RuntimeFeedbackRecord) -> RuntimeFeedbackSummary:
        metrics = self._metrics.setdefault(record.service_id, _ServiceMetrics())
        metrics.observations += 1
        if not record.success:
            metrics.failures += 1
        if metrics.latency_ewma_ms is None:
            metrics.latency_ewma_ms = record.latency_ms
        else:
            metrics.latency_ewma_ms = (
                self.ewma_alpha * record.latency_ms
                + (1.0 - self.ewma_alpha) * metrics.latency_ewma_ms
            )
        return self.summary(record.service_id)

    def summary(self, service_id: str) -> RuntimeFeedbackSummary:
        metrics = self._metrics.get(service_id, _ServiceMetrics())
        failure_rate = metrics.failures / metrics.observations if metrics.observations else 0.0
        return RuntimeFeedbackSummary(
            service_id=service_id,
            observations=metrics.observations,
            failures=metrics.failures,
            failure_rate=failure_rate,
            latency_ewma_ms=metrics.latency_ewma_ms,
        )

    def order(
        self,
        service_ids: Sequence[str],
        *,
        minimum_observations: int = 1,
    ) -> list[str]:
        """Rank observed services by failure-penalized EWMA latency; preserve cold-start order."""

        if minimum_observations < 1:
            raise ValueError("minimum_observations must be positive")

        def score(service_id: str) -> tuple[int, float, int]:
            summary = self.summary(service_id)
            if summary.observations < minimum_observations or summary.latency_ewma_ms is None:
                return (1, 0.0, service_ids.index(service_id))
            utility = summary.latency_ewma_ms + summary.failure_rate * self.failure_penalty_ms
            return (0, utility, service_ids.index(service_id))

        return sorted(dict.fromkeys(service_ids), key=score)
