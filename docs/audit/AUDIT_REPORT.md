# P0 Baseline Audit Report

## Baseline

- Repository: `Mohamed2Elsherbiny/Servio-3.0`
- Current branch at audit: `main`
- Baseline commit: `cfb71c1`
- Freeze tag: `baseline-servio-2.0-p0`
- Baseline tests: **79 passed**, 0 failed
- Baseline command: `pytest -o addopts='' -q`
- Baseline duration: 12.98 seconds
- Runtime: Python 3.14.2 on Linux x86_64
- CPU: Intel Xeon Platinum 8370C @ 2.80GHz

Raw baseline metrics are recorded in `benchmarks/baseline_metrics.json`.

## Architecture findings

Servio already implements substantial P1-P4 foundations. The audit therefore preserves
the existing package layout and performs incremental extraction rather than a big-bang
rewrite.

- FastAPI and MCP adapters expose discovery, composition, and execution.
- Registry loading ingests OpenAPI/JSON descriptors and XSD-valid XML aspect metadata.
- Retrieval combines deterministic hashing embeddings, vector search, WordNet lexical
  scoring, and aspect constraint evaluation.
- Composition checks field compatibility and aspect transitions, then builds NetworkX DAGs.
- Execution provides dry-run mocks and real HTTP calls with timeout, retry, credential,
  schema, and XML/JSON handling.
- Existing tests cover retrieval, aspect compatibility, composition, API, and MCP behavior.
- No repository GitHub Actions workflow is present.
- No provenance model or runtime evidence reconciliation is present.
- No circuit-breaker, checkpoint/replay, or fallback-state model is present.

## Component reuse matrix

| Target 2.0 component | Existing reusable component | P0 decision |
|---|---|---|
| `core/contracts` | `src/core/models.py`, `src/core/exceptions.py` | Extend and synchronize |
| `aspects/models` | `AspectSpec`, `AspectConstraints`, `AspectMismatch` | Preserve and broaden |
| `adapters/openapi` | `src/mcp/sub_agents/registry_agent.py` OpenAPI parser | Extract into adapter package |
| `adapters/xml` | `src/retrieval/aspect_parser.py` | Extract and preserve XSD validation |
| `discovery/retrieval` | `hybrid_ranker.py`, `vector_store.py`, `wordnet_scorer.py` | Reuse |
| `discovery/filtering` | `evaluate_constraints()` | Make valid-set filtering explicit |
| `discovery/ranking` | `HybridRanker` | Reuse weighted baseline; add policies later |
| `composition/planning` | `src/composition/graph_builder.py` | Reuse |
| `composition/compatibility` | `schema_matcher.py`, aspect compatibility matrix | Reuse |
| `composition/validation` | plan structure and DAG validation | Extend infeasibility reporting |
| `runtime/execution` | `src/composition/executor.py` | Reuse; add lifecycle controls |
| `runtime/recovery` | Existing bounded retry and woven timeout/idempotency guards | Extend selectively |
| `agents/` | orchestrator/sub-agent classes | Reuse orchestration only where interpretation is needed |
| `api/` | `src/api/main.py` | Reuse and extend response models |
| `adapters/mcp` | `src/mcp/*` | Reuse |
| `evaluation/` | Existing pytest suite only | Add reproducible benchmark harness |

## P0 contracts

P0 introduces evidence/provenance, selection, rejection, and infeasibility contracts in:

- `src/core/contracts.py`
- `src/aspects/models.py`

These contracts distinguish:

- `declared`
- `documented`
- `observed`
- `verified`
- `conflicting`
- `uncertain`

They do not yet replace runtime models. P1 will reconcile adapters and registry data with
the unified capability model and attach provenance to all selections and rejections.

## Deterministic boundary

LLM use remains limited to intent parsing and optional synthesis. Retrieval, hard filtering,
compatibility validation, DAG validation, checkpointing, circuit breakers, and telemetry
remain deterministic.

## P0 gate

- [x] Existing modules, entrypoints, tests, Docker/CI inventory complete
- [x] Baseline commit and tag frozen
- [x] Baseline metrics recorded
- [x] ADRs and typed P0 contracts drafted
- [x] Full post-contract test snapshot

Post-contract verification: `81 passed in 13.31s` using
`pytest -o addopts='' -q`.

## P1 unified representation gate

P1 adds a unified capability model to canonical service records:

- Functional capability, domains, and wire formats.
- Operational p95 latency and request throughput.
- Governance authentication, permissions, residency, and compliance.
- Compatibility API version, protocol, dependencies, and supported schemas.
- Documented/declared evidence records tied to OpenAPI and XML aspect sources.

OpenAPI and XML ingestion now attach this capability model in disk and HTTP registry
loading. MCP and REST descriptor adapters validate and convert compact descriptors
into the same typed model.

P1 verification:

- `85 passed in 13.38s` using `pytest -o addopts='' -q`
- Sample registry records expose schema-validated capability models.
- Stale metadata is represented as uncertain evidence.
- Contradictory aspect service IDs remain loud as `AspectSpecMismatchError`.
- Ingestion fixtures are in `specs/p1_ingestion_cases.json`.

## P2 constraint-aware hybrid retrieval gate

P2 introduces:

- A valid-set boundary that removes hard-ineligible candidates before ranking.
- Weighted and Pareto deterministic ranking policies.
- Provenance and effective evidence status on ranked candidates.
- Structured rejections for hard-ineligible candidates.
- A deterministic E0/E1/E2 retrieval benchmark using hashing and local fixtures.

P2 verification:

- Targeted API/MCP/discovery suite: `53 passed`
- Retrieval benchmark: `benchmarks/results/p2_retrieval_baseline.json`
- Benchmark summary: `../benchmarks/BENCHMARK_SUMMARY_P2.md`

## P3 governed composition gate

P3 extends composition and execution with:

- Hard permissions, data-residency, per-service budget, and aggregate plan budget
  requirements.
- Fail-closed feasibility for missing capability, permission, residency, or cost data
  when those constraints are requested.
- Capability and candidate evidence provenance on selected plan nodes and rejected
  attempts.
- Deterministic schema-path and type compatibility checks for submitted plan edges.
- Execution-time revalidation of governance and budget constraints for dry-run and
  real execution.

P3 verification:

- Full suite: `89 passed in 14.78s`
- Extract → translate → summarize → store composition and dry-run test passes.
- Bundled E3 workflow benchmark: 4 nodes, 4 edges, 4 successful traces, 0 constraint
  violations in one local deterministic run.
- Benchmark command/output: `benchmarks/runners/run_composition_benchmark.py` and
  `benchmarks/results/p3_composition_baseline.json`
- Limitations: the bundled registry lacks a translation service; the full chain uses
  schema-defined fixtures. Runtime output is a single measurement, not a generalized
  performance claim.

## P4 governed execution and fault-injection gate

P4 adds a process-local circuit breaker, resumable checkpoints keyed to the exact plan,
inputs, and execution mode, compatible fallback endpoints for idempotent/guarded
operations, and trace markers for replay/fallback. Existing timeout, retry, idempotency,
dependency skipping, and response validation are retained.

P4 verification:

- Full suite: `95 passed in 17.93s`
- Eight-scenario fault suite: `8 passed`, 0 failed, 42 deselected in 5.76s
- Checkpoint replay, circuit-breaker opening, and fallback recovery tests pass.
- Fault-injection results and command: `benchmarks/results/p4_fault_injection_results.json`
  and `../benchmarks/BENCHMARK_SUMMARY_P4.md`
- Checkpoints and circuit-breaker state are process-local; the checkpoint reference
  does not persist sensitive output payloads.

## P5 adaptive orchestration gate

P5 adds optional, disabled-by-default deterministic feedback routing. The executor
records completed invocation latency and transient failures in an in-memory EWMA store;
only already validated, schema/aspect-compatible fallbacks of idempotent or explicitly
guarded operations may be reordered. Cold starts preserve declared order. The runtime
also accepts typed feedback records through `PlanExecutor.ingest_runtime_feedback()`.

Verification:

- Focused P5/composition tests pass, including EWMA/failure-rate aggregation, stable
  cold-start ordering, adaptive reordering, and unchanged primary-first static mode.
- `python benchmarks/runners/run_adaptive_routing_benchmark.py` compares static and adaptive
  policies on a controlled local regime shift; exact output is recorded in
  `benchmarks/results/p5_adaptive_routing_results.json`.
- In the controlled fixture, adaptive mean shift latency was 7.245 ms versus 26.061 ms
  static with feedback collected; adaptive with feedback disabled measured 25.675 ms.
  First recovery latency was similar (25.518 ms adaptive, 25.253 ms static), showing
  that adaptation requires an initial observation. All policies completed 10/10 shift
  requests with 0 route-eligibility violations and 0 token overhead.
- This is a single-process MockTransport fixture with deliberate delays, not a
  production performance or reliability claim. Feedback and policy state are
  process-local; learned/RL routing remains out of scope.

## P6 ablations and reproducibility gate

P6 adds a deterministic six-factor ablation harness and makes runtime feedback
collection independently disableable with `SERVIO_RUNTIME_FEEDBACK_ENABLED`. It
adds a Python 3.11/3.14 GitHub Actions workflow that installs the package, provisions
the local WordNet corpus, runs the suite, and captures deterministic retrieval and
ablation outputs.

The E3 release rerun exposed concurrent lxml compilation of the same XSD during
parallel local registry loads. The `lru_cache` protected cache access but did not
prevent duplicate concurrent cache-miss computations; XSD compilation and cache
clearing are now serialized. A parallel registry-load regression test covers this
case, and the E3 benchmark completes in a fresh process.

Verification:

- Full suite: **100 passed** with `python -m pytest -o addopts='' -q`.
- `python benchmarks/runners/run_retrieval_benchmark.py` reproduced E0/E1/E2 fixture metrics.
- `python benchmarks/runners/run_ablation_benchmark.py` completed aspect, dense-vector,
  I/O-compatibility, provenance, runtime-feedback, and adaptive-routing ablations.
- Results and exact run instructions: `benchmarks/results/p6_ablation_results.json` and
  `../benchmarks/BENCHMARK_SUMMARY.md`.
- The synthetic aspect ablation raised hard-constraint violations from 0 to 0.2;
  removing the dense hash-vector score made no retrieval-metric difference. This
  hashing fixture is lexical/morphological, so it does not demonstrate semantic
  embedding lift. Other ablations are explicitly labeled as counterfactual or
  contract-coverage measurements where unsafe execution or human explanation
  evaluation would be required for stronger claims.
