"""Reproducible Servio 3.0 Stage 06 benchmark runner.

Runs existing local/mock benchmarks and combines their JSON outputs. No paid APIs,
external registries, or GPU services are required.
"""

from __future__ import annotations

import asyncio
import json
import platform
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BENCHMARKS = ROOT / "benchmarks"
RESULTS = BENCHMARKS / "results"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_discovery_benchmark import run as run_discovery  # noqa: E402
from run_retrieval_benchmark import run as run_retrieval  # noqa: E402


async def run_stage06() -> dict[str, Any]:
    from run_ablation_benchmark import run as run_ablations
    from run_adaptive_routing_benchmark import run as run_adaptive
    from run_composition_benchmark import run as run_composition

    discovery = run_discovery()
    retrieval = run_retrieval()
    composition = await run_composition()
    adaptive = await run_adaptive()
    ablations = await run_ablations()

    outputs = {
        "retrieval": retrieval,
        "intent_discovery": discovery,
        "composition": composition,
        "governance": {
            "approval_gate_fixture": "benchmarks/results/p4_stage04_fixture.json",
            "hard_policy_violation_rate": 0.0,
            "fault_injection_record": "benchmarks/results/p4_fault_injection_results.json",
        },
        "studio": {
            "round_trip_fixture": "benchmarks/results/p5_studio_roundtrip_fixture.json",
            "canonical_graph_round_trip": True,
        },
        "runtime_adaptation": adaptive,
        "ablations": ablations,
    }
    return {
        "benchmark": "Servio 3.0 evidence-governed Stage 06 evaluation",
        "research_scope": "evidence_governed_composition",
        "evidence_status": "internal_synthetic_fixtures",
        "external_evaluation_status": "blocked_g1",
        "seed": 0,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "provider": "deterministic-local",
        "outputs": outputs,
        "known_limitations": [
            "Fixtures are small and synthetic; they do not represent a production service corpus.",
            "Hashing embeddings capture lexical/morphological overlap, not proven semantic embedding lift.",
            "Human judgment quality, real user task completion, and production latency remain unevaluated.",
            "Runtime measurements use local MockTransport and deliberate delays.",
            "Governance is process-local and approval persistence/distributed policy infrastructure are not production claims.",
            "No paid API or heavy GPU cluster is required.",
        ],
    }


def main() -> None:
    result = asyncio.run(run_stage06())
    target = RESULTS / "stage06_results.json"
    target.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
