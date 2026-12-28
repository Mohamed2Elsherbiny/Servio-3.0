# P3 Composition Benchmark Summary

## Command

```bash
python benchmarks/runners/run_composition_benchmark.py
```

## Local deterministic run

- Runtime: Python 3.14.2, Linux x86_64
- LLM/provider mode: deterministic
- Embedding: `hashing-v1:128`
- Query: extract invoice text, validate tax ID, summarize, and send an alert
- Result: valid 4-node / 4-edge plan; 4 successful dry-run traces; zero execution constraint violations
- Measured wall time: 6789.277 ms for the latest recorded run

Raw output is [`benchmarks/results/p3_composition_baseline.json`](../../benchmarks/results/p3_composition_baseline.json). This is one local run and
must not be interpreted as a stable latency estimate or comparative benchmark.

The bundled service fixture does not contain a translation service. A separate
schema-defined unit fixture verifies the required extract → translate → summarize →
store chain and exercises permission, residency, per-service budget, and total-budget
checks.
