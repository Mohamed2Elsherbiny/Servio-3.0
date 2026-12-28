"""Run the local deterministic E3 composition benchmark.

Command:
    python benchmarks/run_composition_benchmark.py
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from servio.core.config import Settings
from servio.mcp.orchestrator_agent import OrchestratorAgent

REPO_ROOT = Path(__file__).resolve().parents[2]
QUERY = "Extract text from an uploaded invoice, validate tax ID, and send a summary alert"


async def run() -> dict[str, object]:
    settings = Settings(
        _env_file=None,
        environment="benchmark",
        llm_provider="deterministic",
        embedding_provider="hashing",
        vector_store_mode="memory",
        hashing_dimension=128,
        specs_dir=REPO_ROOT / "specs",
        registry_ids=["finance", "engagement"],
        registry_urls={},
        allow_deterministic_fallback=False,
    )
    agent = OrchestratorAgent(settings)
    started = time.perf_counter()
    try:
        result = await agent.run_workflow(QUERY, dry_run=True)
        duration_ms = (time.perf_counter() - started) * 1000
        return {
            "query": QUERY,
            "research_scope": "evidence_governed_composition",
            "evidence_status": "internal_synthetic_fixture",
            "external_evaluation_status": "blocked_g1",
            "provider": "deterministic",
            "embedding": "hashing-v1:128",
            "duration_ms": round(duration_ms, 3),
            "plan_valid": True,
            "node_count": len(result.plan.nodes),
            "edge_count": len(result.plan.edges),
            "rejection_count": len(result.plan.rejections),
            "evidence_governance": (
                result.plan.evidence_governance.model_dump(mode="json")
                if result.plan.evidence_governance is not None
                else None
            ),
            "execution_status": result.execution.status,
            "execution_trace_nodes": len(result.execution.node_traces),
            "constraint_violations": sum(
                1
                for trace in result.execution.node_traces
                if trace.status not in {"succeeded", "skipped"}
            ),
            "limitations": [
                "One deterministic dry-run composition over the bundled 8-service fixture.",
                "The bundled registry has no translation service; a separate unit fixture verifies extract/translate/summarize/store.",
                "Runtime is a single local measurement and is not a comparative performance claim.",
            ],
        }
    finally:
        await agent.close()


def main() -> None:
    output = asyncio.run(run())
    target = Path(__file__).resolve().parents[1] / "results" / "p3_composition_baseline.json"
    target.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
