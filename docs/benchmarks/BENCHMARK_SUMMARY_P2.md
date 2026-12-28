# P2 Retrieval Benchmark Summary

## Phase gate

P2 adds explicit valid-set filtering before ranking, weighted and Pareto policies,
structured candidate/rejection provenance, and a deterministic E0/E1/E2 harness.

## Command

```bash
python benchmarks/runners/run_retrieval_benchmark.py
```

## Runtime

- Seed: `0`
- Embedding: deterministic hashing provider, dimension 128
- Paid API dependencies: none
- Platform: Linux x86_64
- Python: 3.14.2

## Matched fixture results

Results are recorded in [`benchmarks/results/p2_retrieval_baseline.json`](../../benchmarks/results/p2_retrieval_baseline.json).

| Experiment | Recall@3 | MRR | Hard constraint violation rate |
|---|---:|---:|---:|
| E0 lexical | 1.000000 | 0.900000 | 0.000000 |
| E1 vector | 1.000000 | 0.900000 | 0.000000 |
| E2 aspect hybrid | 1.000000 | 0.900000 | 0.000000 |

These numbers come from five synthetic matched-service fixtures and must not be
interpreted as a general benchmark claim. The P2 harness does not yet include a
real hard-constraint-fixture violation population.

## Limitations

- E0/E1/E2 use a small local fixture, not a published retrieval dataset.
- Aspect hard filtering is unit-tested separately and is not populated in the synthetic
  benchmark result file.
- No graph database or learned/RL policy is used.
- E2 differs from E1 through deterministic lexical/aspect-weight fusion.
