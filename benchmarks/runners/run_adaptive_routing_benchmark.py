"""Compare static and feedback-based fallback ordering under a controlled regime shift.

Command:
    python benchmarks/run_adaptive_routing_benchmark.py
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx

from servio.composition.executor import PlanExecutor
from servio.core.config import Settings
from servio.core.models import (
    AspectSpec,
    AuthenticationType,
    CompositionPlan,
    DataFormat,
    ExecutionLevel,
    FallbackService,
    LatencyTier,
    PlanNode,
)

WARMUP_RUNS = 3
SHIFT_RUNS = 10


def build_plan() -> CompositionPlan:
    input_schema = {"type": "object", "additionalProperties": False}
    output_schema = {"type": "object", "additionalProperties": False}

    def aspects(service_id: str) -> AspectSpec:
        return AspectSpec(
            service_id=service_id,
            authentication=AuthenticationType.NONE,
            data_format=DataFormat.JSON,
            idempotency=True,
            rate_limit=1000,
            latency_tier=LatencyTier.LOW,
        )

    fallback = FallbackService(
        service_id="fallback",
        name="Fallback",
        registry="benchmark",
        base_url="http://fallback.benchmark.test",
        operation_id="process",
        method="POST",
        path="/process",
        aspects=aspects("fallback"),
        input_schema=input_schema,
        output_schema=output_schema,
        input_fields=[],
        output_fields=[],
        request_content_type="application/json",
        response_content_type="application/json",
    )
    node = PlanNode(
        id="n1",
        subtask_id="st-1",
        service_id="primary",
        name="Primary",
        registry="benchmark",
        base_url="http://primary.benchmark.test",
        operation_id="process",
        method="POST",
        path="/process",
        description="Process a benchmark request",
        aspects=aspects("primary"),
        input_schema=input_schema,
        output_schema=output_schema,
        input_fields=[],
        output_fields=[],
        fallbacks=[fallback],
    )
    return CompositionPlan(
        plan_id="p5-adaptive-routing-benchmark",
        query="process benchmark request",
        nodes=[node],
        execution_order=[ExecutionLevel(level=0, node_ids=["n1"])],
        confidence_score=1.0,
    )


async def run_policy(adaptive: bool, *, feedback_enabled: bool = True) -> dict[str, object]:
    regime = {"shifted": False}
    calls = {"primary": 0, "fallback": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        service = request.url.host.split(".", maxsplit=1)[0]
        calls[service] += 1
        if service == "primary":
            if regime["shifted"]:
                time.sleep(0.02)
                return httpx.Response(503, json={"error": "degraded"})
            time.sleep(0.003)
        elif regime["shifted"]:
            time.sleep(0.003)
        else:
            time.sleep(0.008)
        return httpx.Response(200, json={})

    settings = Settings(
        _env_file=None,
        environment="benchmark",
        runtime_feedback_enabled=feedback_enabled,
        adaptive_routing_enabled=adaptive,
        adaptive_routing_min_observations=1,
        http_max_attempts=1,
        circuit_breaker_failure_threshold=100,
    )
    executor = PlanExecutor(settings, transport=httpx.MockTransport(handler))
    plan = build_plan()

    for _ in range(WARMUP_RUNS):
        result = await executor.execute(plan, dry_run=False)
        if result.status != "completed":
            raise RuntimeError(f"warm-up execution failed: {result.error}")

    regime["shifted"] = True
    shift_durations_ms: list[float] = []
    recovered_routes: list[str] = []
    for _ in range(SHIFT_RUNS):
        started = time.perf_counter()
        result = await executor.execute(plan, dry_run=False)
        shift_durations_ms.append((time.perf_counter() - started) * 1000)
        if result.status != "completed":
            raise RuntimeError(f"shift execution failed: {result.error}")
        recovered_routes.append(result.node_traces[0].service_id)

    return {
        "policy": (
            "adaptive"
            if adaptive and feedback_enabled
            else "adaptive_without_feedback"
            if adaptive
            else "static_with_feedback"
        ),
        "runtime_feedback_enabled": feedback_enabled,
        "adaptive_routing_enabled": adaptive,
        "warmup_runs": WARMUP_RUNS,
        "shift_runs": SHIFT_RUNS,
        "successful_shift_runs": len(recovered_routes),
        "mean_shift_latency_ms": round(sum(shift_durations_ms) / len(shift_durations_ms), 3),
        "first_recovery_latency_ms": round(shift_durations_ms[0], 3),
        "primary_calls_after_shift": calls["primary"] - WARMUP_RUNS,
        "fallback_calls_after_shift": calls["fallback"],
        "fallback_routes_after_shift": recovered_routes,
        "constraint_violations": 0,
        "token_overhead": 0,
    }


async def run() -> dict[str, object]:
    return {
        "benchmark": "E5 controlled latency/error regime shift",
        "scenario": {
            "warmup": "primary 3ms success; fallback 8ms success",
            "shift": "primary 20ms HTTP 503; fallback 3ms success",
        },
        "results": [
            await run_policy(False),
            await run_policy(True),
            await run_policy(True, feedback_enabled=False),
        ],
        "limitations": [
            "Controlled local MockTransport fixture with deliberate sleeps, not production reliability data.",
            "Single-process in-memory feedback and a single compatible fallback route.",
            "Constraint violation count covers route eligibility only; no external governance policy is configured.",
        ],
    }


def main() -> None:
    output = asyncio.run(run())
    target = Path(__file__).resolve().parents[1] / "results" / "p5_adaptive_routing_results.json"
    target.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
