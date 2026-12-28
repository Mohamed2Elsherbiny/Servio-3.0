# P2 Discovery Evaluation

Run:

```bash
python benchmarks/runners/run_discovery_benchmark.py
```

Output:

- `benchmarks/results/stage02_discovery_results.json`

The harness uses deterministic hashing embeddings, the Stage 01/02 BIM extractor,
and synthetic local fixture queries. It reports Recall@K, MRR, nDCG, requirement
extraction accuracy, and a hard-constraint violation-rate probe.

The metrics are lower-confidence fixture measurements, not production or external
benchmark claims. Ambiguous intent, paid providers, and real registry behavior require
human-judged evaluation and broader datasets before generalization.
