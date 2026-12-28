# P5 Adaptive Routing Summary

## Reproduction

```bash
python benchmarks/runners/run_adaptive_routing_benchmark.py
```

The harness uses `httpx.MockTransport` with a three-request warm-up regime
(primary succeeds in 3 ms, fallback in 8 ms), followed by ten requests where the
primary returns HTTP 503 after 20 ms and the fallback succeeds after 3 ms.
No model or paid provider is used. The generated measurements are in
`benchmarks/results/p5_adaptive_routing_results.json`.

## Measured result

| Policy | Mean shift latency | First recovery latency | Primary calls after shift | Completed |
|---|---:|---:|---:|---:|
| Static, feedback collected | 26.061 ms | 25.253 ms | 10 | 10/10 |
| Adaptive, feedback collected | 7.245 ms | 25.518 ms | 1 | 10/10 |
| Adaptive, feedback disabled | 25.675 ms | 25.142 ms | 10 | 10/10 |

All policies had zero route-eligibility violations and zero token overhead. Adaptive
routing improved mean latency only after observing the first degraded primary call;
first recovery latency was similar across policies. Static routing remains the default.

## Runtime and limitations

- Runtime: Python 3.14.2, Linux x86_64, Intel Xeon Platinum 8370C @ 2.80GHz.
- Feedback is process-local and uses deterministic EWMA latency plus a failure-rate
  penalty. It only orders existing safe fallbacks; it does not perform discovery or
  weaken hard constraints.
- Synthetic single-process fixture; results are not production reliability data and
  should not be generalized beyond this scenario.
