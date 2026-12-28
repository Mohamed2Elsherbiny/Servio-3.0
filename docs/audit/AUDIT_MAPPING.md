# Stage 01 - Foundation Audit and 3.0 Reuse Mapping

## Baseline

- Repository snapshot: `Mohamed2Elsherbiny/Servio-3.0`
- Current implementation: Servio 2.x P0-P6 baseline
- Baseline verification: `100 passed`
- Foundation preserved: FastAPI, MCP, registry ingestion, deterministic retrieval,
  XSD/XML aspects, NetworkX composition, execution tracing, and Pydantic contracts

## Reuse-to-3.0 mapping

| Existing module/asset | 3.0 disposition | 3.0 use |
|---|---|---|
| `src/core/models.py` | Extend in place | Retain service, candidate, plan, and execution wire types until migrated through Platform Graph adapters |
| `src/core/contracts.py` | Preserve | Evidence, provenance, rejection, selection, infeasibility, and runtime feedback |
| `src/aspects/models.py` | Preserve and complete | Base capability model and hard/soft constraint evaluation |
| `src/retrieval/aspect_parser.py` | Preserve | XSD XML parsing and constraint/aspect validation |
| `src/retrieval/hybrid_ranker.py` | Reuse | Hybrid retrieval baseline in Stage 02 |
| `src/retrieval/vector_store.py` | Reuse | Local deterministic/dense index foundation |
| `src/composition/graph_builder.py` | Reuse | DAG construction and topological execution |
| `src/composition/schema_matcher.py` | Reuse | Deterministic I/O field compatibility |
| `src/composition/aspect_weaver.py` | Reuse | Format/auth/idempotency/rate-limit adaptation |
| `src/composition/executor.py` | Reuse | Governed execution, traces, retries, checkpoints, and fallbacks |
| `src/mcp/*` | Reuse as developer interface | MCP remains an adapter and SDK surface, not the canonical user model |
| `src/api/main.py` | Reuse and extend | Conversational and SDK HTTP boundaries over canonical Platform Graph |
| `src/adapters/descriptors.py` | Extend | REST, MCP, XML/OpenAPI normalization |
| `src/mock_registries/*` | Preserve | Low-cost deterministic evaluation and fixtures |
| `Dockerfile`, `docker-compose.yml` | Preserve | Local/mock deployment and Ollama/vLLM-compatible portability |
| `specs/aspect_schema.xsd` | Preserve | Existing XML metadata compatibility |
| `benchmarks/*` | Preserve and extend | Reproducible Stage 02-06 metrics |

## Canonicalization decision

The Servio 3.0 canonical artifact is `PlatformGraph G=(V,E)`. `BusinessIntent` is the
versioned user/SDK input model. `ServiceIntelligence` is the versioned normalized
representation of every discovered capability across eight dimensions. Existing
`CompositionPlan`, `ServiceRecord`, and MCP/REST descriptor types are adapters or views
of the same graph, not independent canonical backends.

## Scope and non-goals

- No n8n/Kubernetes/LangGraph replacement.
- No general-purpose agent coordination layer replacing AMX-FL.
- No paid-API requirement; hashing, local Ollama, mock registries, and stubbed APIs remain supported.
- No non-deterministic discovery, filtering, or DAG validation in the canonical 3.0 core.
- Human approval and policy gates remain first-class graph concepts and runtime obligations.

## Stage 01 artifacts

- SIR, BIM, and Platform Graph Pydantic source: `src/platform/models.py`
- Shared descriptor contract: `src/adapters/contracts.py`
- JSON schemas: `specs/schemas/*.schema.json`
- Canonical BIM fixture: `specs/schemas/business_intent.example.yaml`
- Contract tests: `tests/test_stage01_foundation.py`

## Stage 02 discovery boundary

- BIM extraction and approval: `src/discovery/intent.py`
- Side-by-side trade-off explanations: `src/discovery/tradeoffs.py`
- Configurable weighted/Pareto ranking remains behind the existing hard-valid set.
- HTTP clarification/approval endpoints: `/intent/extract`, `/intent/approve`
- Reproducible fixture harness: `benchmarks/runners/run_discovery_benchmark.py`

## Stage 03 composition boundary

- CompositionPlan to canonical PlatformGraph: `src/composition/canonical.py`
- Canonical graph swap, rewire, approval-gate, and missing-capability operations:
  `src/composition/canonical.py`
- Existing DAG, I/O schema matching, aspect weaving, and infeasibility search are
  retained in `src/composition/*`.
- Customer-support round-trip fixture: `tests/test_stage03_composition.py`

## Stage 04 governance boundary

- Deterministic action-policy classification: `src/runtime/policy.py`
- Approval gates: `CompositionPlan.approval_gates` (pending/approved/rejected)
- Execution API accepts explicit approval decisions.
- Every node trace carries `policy_decision`.
- Existing retries, fallbacks, checkpoints, and circuit breakers remain in
  `src/composition/executor.py`.

## Stage 05 Studio boundary

- Thin Studio adapters: `src/platform/studio.py`
- Conversational, graph, comparison, and developer export HTTP endpoints:
  `src/api/main.py`
- MCP graph composition and manifest export: `src/mcp/orchestrator_server.py`
- Canonical plan/graph operations remain in `src/composition/canonical.py`.
- Round-trip fixture: `benchmarks/results/p5_studio_roundtrip_fixture.json`

## Stage 06 evaluation boundary

- Reproducible runner: `benchmarks/runners/run_stage06_benchmarks.py`
- Consolidated output: `benchmarks/results/stage06_results.json`
- Manuscript-ready evidence and limitations: `RESULTS.md`
- Component ablations remain in `benchmarks/runners/run_ablation_benchmark.py`.
- Governance, runtime, and Studio fixtures are process-local or mock-based and are
  explicitly excluded from production reliability claims.
