from __future__ import annotations

import pytest

from servio.core.contracts import RuntimeFeedbackRecord
from servio.core.config import Settings
from servio.composition.executor import PlanExecutor
from servio.runtime.feedback import RuntimeFeedbackStore


def test_feedback_store_tracks_ewma_and_failure_rate() -> None:
    store = RuntimeFeedbackStore(ewma_alpha=0.5)
    store.ingest(RuntimeFeedbackRecord(service_id="svc", success=True, latency_ms=100))
    summary = store.ingest(
        RuntimeFeedbackRecord(service_id="svc", success=False, latency_ms=300, status_code=503)
    )

    assert summary.observations == 2
    assert summary.failures == 1
    assert summary.failure_rate == 0.5
    assert summary.latency_ewma_ms == pytest.approx(200)


def test_feedback_order_preserves_cold_start_order_and_is_stable() -> None:
    store = RuntimeFeedbackStore(failure_penalty_ms=100)
    store.ingest(RuntimeFeedbackRecord(service_id="slow", success=False, latency_ms=100))
    store.ingest(RuntimeFeedbackRecord(service_id="fast", success=True, latency_ms=20))

    assert store.order(["cold", "slow", "fast"]) == ["fast", "slow", "cold"]
    assert store.order(["cold", "slow", "fast"], minimum_observations=2) == [
        "cold",
        "slow",
        "fast",
    ]


def test_executor_can_disable_runtime_feedback_collection() -> None:
    executor = PlanExecutor(Settings(_env_file=None, runtime_feedback_enabled=False))
    executor.ingest_runtime_feedback(
        RuntimeFeedbackRecord(service_id="svc", success=True, latency_ms=12)
    )

    assert executor.feedback.summary("svc").observations == 0
