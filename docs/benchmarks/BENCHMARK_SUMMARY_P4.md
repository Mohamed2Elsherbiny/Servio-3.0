# P4 Runtime and Fault-Injection Summary

## Runtime capabilities

- Existing execution timeouts and bounded retries remain in place.
- Retries and fallback are restricted to idempotent or explicitly guarded operations.
- Compatible fallback endpoints require matching input/output schemas and aspect contracts.
- Per-service circuit breakers open after a configurable consecutive transient-failure threshold.
- Successful node outputs are checkpointed in process memory. Resume requires the same plan,
  inputs, and execution mode. No durable checkpoint database is introduced.
- Traces identify checkpoint replay and fallback use.

## Fault-injection command

```bash
pytest -o addopts='' -q tests/test_service_composition.py tests/test_p1_registry_ingestion.py tests/test_hybrid_retrieval.py -k 'stale_and_contradictory or idempotent_fallback or retries_only_idempotent or authentication_failure or latency_spike or composer_hard_and_soft_constraints or real_mode_failure_marks_downstream_skipped or misleading_conflicting_evidence'
```

Result: **8 passed**, 0 failed, 42 deselected in 5.76 seconds.
Scenario-to-test mapping and machine-readable results are in
`benchmarks/results/p4_fault_injection_results.json`.

Checkpoint replay and circuit-breaker-specific tests additionally pass in the full
suite. Full verification: **95 passed** in 17.93 seconds.

## Limitations

- Checkpoints and circuit-breaker state are process-local and are lost on restart.
- Fallback is permitted only for exactly schema/aspect-compatible and safely repeatable
  service alternatives; it does not perform a new discovery request mid-execution.
- Failure behavior is deterministic fixture injection, not production reliability data.
- No benchmark claim is made about recovery performance beyond the recorded test run.
