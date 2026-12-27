# Stage 04 Governed Execution Evaluation

Run the governance and fault-recovery coverage:

```bash
python -m pytest -o addopts='' -q \
  tests/test_stage04_governance.py \
  tests/test_service_composition.py \
  tests/test_runtime_feedback.py
```

The Stage 04 fixture verifies:

- pending approval gates block execution fail-closed;
- explicit approval permits execution;
- rejected and policy-prohibited actions remain blocked;
- approved executions emit traceable policy decisions;
- existing retries, fallbacks, checkpoints, and circuit breakers remain active.

Process-local fault-injection results are recorded in
`benchmarks/p4_fault_injection_results.json`. The fixture does not claim production
incident rates or distributed approval durability.
