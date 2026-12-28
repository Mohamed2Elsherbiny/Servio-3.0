from pathlib import Path

from benchmarks.runners.run_stage06_benchmarks import run_stage06


async def test_stage06_runner_emits_reproducible_local_evaluation(repo_root: Path):
    result = await run_stage06()
    assert result["benchmark"] == "Servio 3.0 evidence-governed Stage 06 evaluation"
    assert result["provider"] == "deterministic-local"
    assert result["evidence_status"] == "internal_synthetic_fixtures"
    assert result["external_evaluation_status"] == "blocked_g1"

    outputs = result["outputs"]
    assert outputs["intent_discovery"]["metrics"]["hard_constraint_violation_rate"] == 0.0
    assert outputs["composition"]["plan_valid"] is True
    assert outputs["governance"]["hard_policy_violation_rate"] == 0.0
    assert outputs["studio"]["canonical_graph_round_trip"] is True
    assert outputs["runtime_adaptation"]["results"]
    assert outputs["ablations"]["ablations"]
    assert outputs["composition"]["evidence_governance"]["selected_nodes"] >= 1

    target = repo_root / "benchmarks" / "stage06_results.json"
    assert target.parent.is_dir()
