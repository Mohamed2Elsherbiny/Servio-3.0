# Stage 02 Discovery Evaluation

Run:

```bash
python benchmarks/run_discovery_benchmark.py
```

Output:

- `benchmarks/stage02_discovery_results.json`

The harness uses deterministic hashing embeddings, the Stage 01/02 BIM extractor,
and synthetic local fixture queries. It reports Recall@K, MRR, nDCG, requirement
extraction accuracy, and a hard-constraint violation-rate probe.

The metrics are lower-confidence fixture measurements, not production or external
benchmark claims. Ambiguous intent, paid providers, and real registry behavior require
human-judged evaluation and broader datasets before generalization.
