# Servio 3.0 Evaluation Summary

## Research scope

Servio is evaluated here as an evidence-governed composition system, not only
as a semantic retrieval or tool-calling model. The internal fixtures measure
candidate eligibility, provenance attachment, rejected combinations,
adapter synthesis, policy decisions, and DAG execution. These are synthetic
engineering measurements. External evaluation remains blocked until a
licensed benchmark and pre-registration are available.

## Reproduction

From the repository root, with Python 3.11+:

```bash
python -m pip install -e ".[dev]"
python -m pytest -o addopts='' -q
python benchmarks/runners/run_retrieval_benchmark.py
python benchmarks/runners/run_composition_benchmark.py
python benchmarks/runners/run_adaptive_routing_benchmark.py
python benchmarks/runners/run_ablation_benchmark.py
```

All harnesses use local fixtures and deterministic/stubbed providers; no paid API is
required. Retrieval uses seed `0` and `hashing-v1:128`. The P6 ablation harness uses
five matched queries and six synthetic service descriptions. The runtime fault/shift
fixtures use `httpx.MockTransport`. GitHub Actions runs tests on Python 3.11 and 3.14,
plus the retrieval and ablation harnesses.

## Verified results

- Historical P6 run: **100 passed** with `python -m pytest -o addopts='' -q`.
  A current internal-evaluation run of the checkout passed **126 tests**; rerun
  the suite against the exact archived commit before release.
- E0/E1/E2 retrieval fixture: each reported Recall@3 `1.0`, MRR `0.9` on five queries.
  Raw output: [`benchmarks/results/p2_retrieval_baseline.json`](../../benchmarks/results/p2_retrieval_baseline.json).
- E3 composition: recorded local run produced a valid four-node/four-edge plan and
  four successful dry-run traces. It is a single measurement, not a latency claim.
  See [`BENCHMARK_SUMMARY_P3.md`](./BENCHMARK_SUMMARY_P3.md).
- E4 fault injection: eight named scenarios passed in the recorded P4 run. See
  [`BENCHMARK_SUMMARY_P4.md`](./BENCHMARK_SUMMARY_P4.md) and
  [`benchmarks/results/p4_fault_injection_results.json`](../../benchmarks/results/p4_fault_injection_results.json).
- E5 controlled regime shift: static primary-first averaged `30.464 ms` per shifted
  request; adaptive feedback averaged `12.689 ms`; adaptive with feedback disabled
  averaged `30.301 ms`. Each completed 10/10 requests; adaptive routing used one primary
  call after the shift versus ten for the controls. First recovery latency remained
  similar across policies. Raw output:
  [`benchmarks/results/p5_adaptive_routing_results.json`](../../benchmarks/results/p5_adaptive_routing_results.json).
- P6 ablations: removing aspect reasoning changed Recall@1 from `0.8` to `0.6`, MRR
  from `0.9` to `0.8`, and hard-constraint violation rate from `0.0` to `0.2` on this
  small fixture. Removing the dense hash-vector score did not change its retrieval
  metrics. The compatibility counterfactual would accept two incompatible I/O pairs;
  provenance coverage on synthetic typed selection records changed from `1.0` to `0.0`.
  Results are recorded in
  [`benchmarks/results/p6_ablation_results.json`](../../benchmarks/results/p6_ablation_results.json).

## Runtime and limitations

- Recorded environment: Python 3.14.2, Linux x86_64, Intel Xeon Platinum 8370C
  @ 2.80GHz. Timing measurements are noisy single-process observations.
- The hashing embedder captures lexical/morphological features; E1 and the dense-channel
  ablation do **not** establish semantic-embedding lift. A representative semantic
  retrieval evaluation remains open.
- Aspect and retrieval ablations use five synthetic queries; compatibility uses four
  type pairs; provenance measures typed-record coverage rather than explanation quality.
- Runtime results use injected delays and one compatible fallback, not production
  reliability measurements. No statistical significance or generalized performance
  claim is made.
- Fresh-process E3 reproduction exposed and fixed concurrent lxml XSD compilation
  during parallel registry loads; one standalone four-node dry run completed in
  `12783.486 ms`; a separate Stage 06 composition run completed in `10728.075 ms`.
