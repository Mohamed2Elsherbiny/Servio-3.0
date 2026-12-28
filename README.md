# Servio 3.0 - Evidence-Governed Composition of MCP-Exposed Services

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25706400.svg)](https://doi.org/10.5281/zenodo.25706400)

Servio turns a natural-language capability request such as
_"Extract text from an uploaded invoice, validate tax ID, and send a summary alert"_
into a verified, executable service workflow discovered dynamically across disjoint,
MCP-exposed registries.

It combines four evidence-governed capability layers:

1. **MCP-based multi-agent orchestration** - an orchestrator agent delegates to
   `registry`, `aspect` and `composer` sub-agents and exposes discovery, composition
   and execution as MCP tools (official MCP Python SDK, `stdio` or `streamable-http`).
2. **Hybrid semantic + XML aspect-oriented retrieval** - every candidate is ranked by
   `Score(q, s) = alpha * S_vector + beta * S_wordnet + gamma * S_aspect` and returned
   with a full score breakdown. Service aspects are strict XSD-validated XML.
3. **Aspect-aware service composition** - interface/type/semantic field matching,
   aspect compatibility checks with woven adapters, executable DAG synthesis, and an
   async level-by-level executor with deterministic dry-run traces or real HTTP calls.
4. **Execution governance** - policy-prohibited and human-approval gates, provenance
   records, candidate rejection explanations, and runtime fallback reporting.

Everything works offline. LLM/embedding adapters default to **local Ollama**; failures
fall back to the deterministic hashing embedder / rule-based planner **only when
allowed and always reported** in metadata. OpenAI-compatible providers are explicit
opt-in only and never silently fall back. No paid API is required.

---

## Architecture

```
                       +-------------------------------+
   natural language -->|        OrchestratorAgent       |
                       |  deterministic / LLM planner   |
                       +----+----------+-----------+----+
                            |          |           |
               +------------v--+  +----v------+  +-v----------------+
               |  RegistryAgent |  |AspectAgent|  |  ComposerAgent   |
               |  (per-registry |  | constrain |  |  CompositionEngine|
               |  Qdrant index) |  | parsing   |  |  + PlanExecutor   |
               +-------+--------+  +-----------+  +------------------+
                       |                                   ^
        +--------------+---------------+                   |
        | finance registry             |  hybrid ranking   |
        | (8101, disjoint Qdrant coll) |  + aspect eval    |
        | engagement registry          |-------------------+
        | (8102, disjoint Qdrant coll) |
        +------------------------------+

  Interfaces: FastAPI (:8000)  and  MCP server (:8300/mcp or stdio)
```

- `src/core` - settings (`SERVIO_*`), typed Pydantic models, typed exception hierarchy,
  provider adapters (Ollama, hashing, sentence-transformers, OpenAI-compatible).
- `src/retrieval` - strict XSD aspect parsing + compatibility matrix, WordNet similarity
  scorer (Wu-Palmer or path, with morphology fallback), Qdrant wrapper with one
  collection per registry, and weighted hybrid ranker.
- `src/composition` - deterministic schema matcher, aspect weaver, NetworkX DAG builder
  / k-best candidate search (`CompositionEngine`), async executor with JSON/XML wire
  support and dry-run mock generation.
- `src/mcp` - orchestrator agent, MCP server, and `registry_agent`, `aspect_agent`,
  `composer_agent` sub-agents.
- `src/api` - FastAPI service.
- `src/mock_registries` - deterministic mock registry + simulated service servers used
  by Docker Compose and the demo (serve catalogs/OpenAPI/aspects and emulate all 8
  sample services over JSON or XML).

---

## Quick start (Docker Compose)

```bash
cp .env.example .env
docker compose up --build -d
./demo.sh
```

- API + docs: <http://localhost:8000> (`/docs` for OpenAPI)
- MCP streamable HTTP: `http://localhost:8300/mcp`
- Mock registries: `http://localhost:8101` (finance), `http://localhost:8102` (engagement)
- Qdrant: `http://localhost:6333`

Compose defaults to local Ollama (`SERVIO_LLM_PROVIDER=ollama`,
`SERVIO_EMBEDDING_PROVIDER=ollama`). If no Ollama server/models are reachable,
Servio logs the fallback, reports `status: "degraded"` on `/health`, and uses
deterministic hashing embeddings + rule-based planning so the demo still works.

To use containerised Ollama:

```bash
docker compose --profile ollama up -d
docker compose exec ollama ollama pull nomic-embed-text
docker compose exec ollama ollama pull qwen2.5:3b
```

To force a fully offline run with no fallback warnings:

```bash
SERVIO_LLM_PROVIDER=deterministic SERVIO_EMBEDDING_PROVIDER=hashing docker compose up -d
```

`docker compose down -v` removes Qdrant and Ollama volumes.

---

## Publication status

The repository is public at
`https://github.com/Mohamed2Elsherbiny/Servio-3.0`. GitHub release `v3.0.1` is
published and archived on Zenodo at DOI
[`10.5281/zenodo.25706400`](https://doi.org/10.5281/zenodo.25706400); the concept
DOI for all versions is
[`10.5281/zenodo.25706399`](https://doi.org/10.5281/zenodo.25706399). The earlier
`v3.0.0` Zenodo auto-archive failed because its `.zenodo.json` used an invalid
license identifier and relation; `v3.0.1` corrects both.

The entire repository, including the manuscript and benchmark outputs, is licensed
under MIT. Bundled benchmark fixtures are synthetic and must not be presented as
results on an external benchmark. External evaluation remains postponed; the
manuscript is a draft and is not submitted to a venue. Related research references
and verified open-source projects are mapped in
[`docs/research/RELATED_WORK.md`](./docs/research/RELATED_WORK.md).

## Citation

Author and version metadata are maintained in [`CITATION.cff`](./CITATION.cff).
Cite the archived version `3.0.1` using DOI
[`10.5281/zenodo.25706400`](https://doi.org/10.5281/zenodo.25706400), or use the
concept DOI [`10.5281/zenodo.25706399`](https://doi.org/10.5281/zenodo.25706399)
to refer to all versions.

---

## Demo script

`demo.sh` drives the complete chain with `curl`:

```bash
./demo.sh
# or with your own request:
./demo.sh "Post a ledger entry to the legacy ERP bridge using XML"
SERVIO_API_URL=http://localhost:8000 ./demo.sh
```

1. `GET /health` - providers, registries, vector collections, WordNet, indexed count.
2. `POST /discover` - ordered sub-tasks with top-k candidates per sub-task, each with
   `vector_score`, `wordnet_score`, `aspect_score`, weights, `final_score`, eligibility
   and a human-readable justification.
3. `POST /compose` - the highest-confidence feasible `CompositionPlan`: nodes, edges
   with field mappings/transforms, woven aspects, topological execution levels, unmet
   constraints, rejected attempts, warnings and `confidence_score`.
4. `POST /execute` (`dry_run=true`) - level-by-level trace with deterministic,
   schema-valid mock payloads, woven adaptation log and final outputs.

---

## HTTP API

| Method | Path        | Body model       | Response model            |
|--------|-------------|------------------|---------------------------|
| GET    | `/health`   | -                | `HealthStatus`            |
| POST   | `/discover` | `DiscoverRequest`| `DiscoveryResult`         |
| POST   | `/compose`  | `ComposeRequest` | `CompositionPlan`         |
| POST   | `/execute`  | `ExecuteRequest` | `ExecuteResponse` (plan + execution) |

```bash
# Discover
curl -fsS -X POST http://localhost:8000/discover -H 'Content-Type: application/json' -d '{
  "query": "Extract text from an uploaded invoice, validate tax ID, and send a summary alert",
  "top_k": 3
}'

# Compose (natural language + optional explicit constraints and caller inputs)
curl -fsS -X POST http://localhost:8000/compose -H 'Content-Type: application/json' -d '{
  "query": "Extract text from an uploaded invoice, validate tax ID, and send a summary alert",
  "constraints": {"required_compliance": ["gdpr"], "require_idempotency": true}
}' > plan.json

# Execute dry-run with a plan
curl -fsS -X POST http://localhost:8000/execute -H 'Content-Type: application/json' -d "{
  \"plan\": $(cat plan.json), \"dry_run\": true, \"inputs\": {\"recipient\": \"ops@example.com\"}
}"

# Or compose + execute from a query in one call
curl -fsS -X POST http://localhost:8000/execute -H 'Content-Type: application/json' -d '{
  "query": "Extract text from an uploaded invoice, validate tax ID, and send a summary alert",
  "dry_run": true
}'
```

`ExecuteRequest` requires exactly one of `plan` or `query`. `dry_run` defaults to
`true`. Real execution (`dry_run=false`) requires credentials for the selected
services' auth schemes (`SERVIO_AUTH_API_KEY`, `SERVIO_AUTH_OAUTH2_TOKEN`,
`SERVIO_AUTH_JWT_TOKEN`) and all required external inputs (`content_base64`,
`recipient`, ...). Set `"resume": true` with the same plan and inputs to resume
completed nodes from a checkpoint held in the current process. Checkpoints are
process-local and are not durable across restarts.

### Typed errors

All failures are returned as JSON with stable codes and HTTP status hints:

```json
{
  "error": "no_feasible_plan",
  "error_type": "NoFeasiblePlanError",
  "message": "...",
  "details": {"evaluated_combinations": 64, "reason": "..."}
}
```

Request validation errors (Pydantic body/schema issues) return `422` with
`"error": "invalid_request"`. Spec handlers fail loudly with `OpenAPIParseError`,
`SchemaValidationError`, `SchemaUnsupportedError`, `AspectParseError`,
`AspectValidationError`, `AspectSpecMismatchError`, and `RegistryLoadError`.

---

## MCP server

Run with stdio (default) or streamable HTTP:

```bash
servio-mcp                                             # stdio
SERVIO_MCP_TRANSPORT=streamable-http servio-mcp        # http://localhost:8300/mcp
```

Example MCP client configuration (stdio):

```json
{
  "mcpServers": {
    "servio": {
      "command": "/absolute/path/to/Servio/.venv/bin/servio-mcp",
      "env": {
        "SERVIO_SPECS_DIR": "/absolute/path/to/Servio/specs",
        "SERVIO_EMBEDDING_PROVIDER": "hashing",
        "SERVIO_LLM_PROVIDER": "deterministic"
      }
    }
  }
}
```

Tools:

| Tool | Purpose |
|------|---------|
| `get_system_info` | Health, registries, provider resolution, collection stats, WordNet, config summary |
| `list_registries` | Loaded disjoint registries, service ids, backing collection |
| `discover_services` | Query -> sub-tasks + top-k candidates with score breakdowns |
| `compose_services` | Query (+ optional constraints/inputs) -> `CompositionPlan` |
| `execute_composition` | Plan (+ inputs, `dry_run`) -> `ExecutionResult` trace |
| `run_workflow` | One-shot discover -> compose -> execute from a query |

The runtime (providers, WordNet, Qdrant collections) is created lazily on the first
tool call and shared process-wide. Typed `ServioError`s are surfaced to MCP clients as
`isError` results containing JSON `{error, code, message, details}` (the SDK's
anticipated `ToolError` path), so invalid inputs and spec failures are actionable
rather than opaque crashes.

---

## Composition and aspects

### Aspect model (`specs/aspect_schema.xsd`)

`authentication` (`none` / `api_key` / `oauth2` / `jwt`), `data_format`
(`json` / `xml` / `protobuf`), `idempotency` (bool), `rate_limit` (requests/min +
burst), `latency_tier` (`low` / `medium` / `high`, p95 ms), and `compliance`
(`gdpr`, `pci_dss`, `hipaa`, `soc2`, `iso27001`).

### Compatibility matrix (`src/retrieval/aspect_parser.py`)

- `data_format` change -> `format_transform` adapter (`convert_<src>_to_<tgt>`).
- authentication change -> `auth_bridge` adapter (strip creds, inject API key,
  OAuth2-to-JWT exchange, inject JWT, client-credentials bridge).
- `idempotency false -> true` -> `idempotency_guard` (sha256 deterministic key header);
  `true -> false` -> warning + automatic retries disabled downstream.
- target rate limit lower -> `rate_limit_guard` (throttle with backoff).
- target latency tier higher -> `timeout_budget` (extended p95-derived timeout).
- missing compliance standard -> hard `COMPLIANCE_GAP` (unresolvable conflict; the
  composer backtracks to the next candidate combination in the k-best search).

Global constraints are either hard (compliance, allowed authentication, min rate,
max latency) or soft (preferred data format, idempotency). Soft ones are bridged by
woven node guards or reported as `unmet_constraints`.

### Schema matching and weaving

Inputs/outputs are flattened from Draft 2020-12 JSON Schemas (local `$ref` inlined,
unsupported constructs rejected loudly). Field mappings use exact names, token
overlap, WordNet lexical synonyms, and type fallback, with explicit confidence.
`AspectWeaver` attaches edge-scoped transforms/auth bridges and node-scoped guards
(idempotency, rate limit, timeout budget) deduplicated per node.

### Plan and execution

`CompositionPlan` includes `plan_id`, `nodes`, `edges` (with mappings + transforms),
`woven_aspects`, `execution_order` (topological levels), `unmet_constraints`,
`confidence_score`, `constraints`, `rejections`, `warnings`, and timestamps. Cycles
are rejected via NetworkX and structurally validated by both the model and executor.
The executor runs levels concurrently with `httpx`, injects woven headers/timeouts,
retries idempotent calls, supports JSON and XML payloads (XXE-safe XML), and produces
per-node `NodeTrace` records. `dry_run=true` generates deterministic schema-valid mock
payloads that echo compatible request values so traces stay coherent. Runtime recovery
uses schema/aspect-compatible fallback services only for idempotent or explicitly
guarded nodes. A per-service circuit breaker limits repeated transient failures.
Optional deterministic adaptive routing reorders only those prevalidated fallbacks
using process-local EWMA latency and failure-rate feedback. It is disabled by default
(`SERVIO_ADAPTIVE_ROUTING_ENABLED=true` enables it); cold-start routes preserve their
declared order, and adaptive routing never relaxes schema, aspect, or governance checks.
Execution checkpoints retain outputs in memory only; API responses expose checkpoint
identifiers and completed node ids, not a separate persisted checkpoint store.

### Sample services

| Registry | Service | Format / Auth | Capability |
|----------|---------|---------------|------------|
| finance (`:8101`) | `invoice-ocr` | JSON / oauth2 | Extract text + fields from uploaded invoice |
| finance | `tax-id-validator` | JSON / api_key | Validate tax ID |
| finance | `invoice-archiver` | JSON / api_key | Archive invoice document |
| finance | `legacy-erp-bridge` | XML / jwt | Post ledger entry (PCI DSS + SOC 2, no GDPR) |
| engagement (`:8102`) | `text-summarizer` | JSON / api_key | Condense text into brief |
| engagement | `alert-dispatcher` | JSON / api_key | Dispatch notification (email/SMS/Slack/webhook) |
| engagement | `contact-directory` | JSON / api_key | Look up recipient contact details |
| engagement | `legacy-sms-gateway` | XML / jwt | Send legacy SMS (SOC 2) |

For the demo query the planner produces four sub-tasks and the composer builds:
`invoice-ocr -> tax-id-validator -> text-summarizer -> alert-dispatcher`, with woven
auth, idempotency, rate-limit and timeout guards plus semantic field mappings
(`summary -> message`, `valid -> tax_valid`, `extracted_fields.tax_id -> tax_id`).

---

## Configuration

All env vars use `SERVIO_` prefix; see `.env.example` for the full annotated list.
Highlights:

- Providers: `SERVIO_LLM_PROVIDER` (`ollama` default, `deterministic`,
  `openai_compatible`), `SERVIO_EMBEDDING_PROVIDER` (`ollama` default, `hashing`,
  `sentence_transformers`, `openai_compatible`, `auto`),
  `SERVIO_ALLOW_DETERMINISTIC_FALLBACK` (default `true`, applies only to local
  fallbacks and is always reported in health/plan metadata).
- Ollama: `SERVIO_OLLAMA_BASE_URL` (default `http://localhost:11434`),
  `SERVIO_OLLAMA_LLM_MODEL`, `SERVIO_OLLAMA_EMBEDDING_MODEL`.
- Explicit OpenAI-compatible (opt-in; incomplete config raises
  `ProviderConfigurationError` listing missing vars, never falls back):
  `SERVIO_OPENAI_COMPATIBLE_BASE_URL`, `_API_KEY`, `_LLM_MODEL`,
  `_EMBEDDING_MODEL`, `_EMBEDDING_DIMENSION`.
- Registries: `SERVIO_REGISTRY_IDS`,
  `SERVIO_REGISTRY_URLS` (`{"finance":"http://...","engagement":"http://..."}`; empty
  loads from `SERVIO_SPECS_DIR/sample_services/<id>`).
- Retrieval weights: `SERVIO_VECTOR_WEIGHT=0.55`, `SERVIO_WORDNET_WEIGHT=0.25`,
  `SERVIO_ASPECT_WEIGHT=0.20` (must sum to 1.0),
  `SERVIO_WORDNET_SIMILARITY=wup` (or `path`),
  `SERVIO_WORDNET_SIMILARITY_FLOOR=0.45`.
- Vector store: `SERVIO_VECTOR_STORE_MODE` (`memory` / `path` / `server`),
  `SERVIO_QDRANT_URL`, `SERVIO_QDRANT_PATH`, `SERVIO_QDRANT_COLLECTION_PREFIX`.
- Composition: `SERVIO_MAX_COMPOSITION_COMBINATIONS`,
  `SERVIO_EXTERNAL_BINDING_FIELDS`.
- Execution: `SERVIO_EXECUTION_TIMEOUT_SECONDS`, `SERVIO_HTTP_MAX_ATTEMPTS`,
  `SERVIO_RETRY_BACKOFF_SECONDS`, `SERVIO_AUTH_API_KEY`,
  `SERVIO_AUTH_OAUTH2_TOKEN`, `SERVIO_AUTH_JWT_TOKEN`, `SERVIO_API_KEY_HEADER`,
  `SERVIO_RUNTIME_FEEDBACK_ENABLED` (default `true`),
  `SERVIO_ADAPTIVE_ROUTING_ENABLED` (default `false`),
  `SERVIO_ADAPTIVE_ROUTING_MIN_OBSERVATIONS`,
  `SERVIO_ADAPTIVE_ROUTING_FAILURE_PENALTY_MS`.
- Servers: `SERVIO_API_HOST`/`SERVIO_API_PORT` (8000),
  `SERVIO_MCP_TRANSPORT` (`stdio` / `streamable-http`),
  `SERVIO_MCP_HOST`/`SERVIO_MCP_PORT` (8300)/`SERVIO_MCP_PATH` (`/mcp`).
- WordNet: `SERVIO_NLTK_DATA_DIR` defaults to
  `~/.local/share/servio/nltk_data` (private `chmod 700` directory; NLTK 3.10+
  refuses group/world-writable data dirs).

---

## Local development (without Docker)

Requires Python 3.11+ and `uv` (or pip).

```bash
uv venv .venv --python 3.12        # or any Python >= 3.11
uv pip install --python .venv/bin/python -e ".[dev]"
# WordNet corpus (downloaded automatically on first run if missing):
.venv/bin/python -c "from servio.retrieval.wordnet_scorer import ensure_wordnet; from pathlib import Path; ensure_wordnet(Path.home()/'.local/share/servio/nltk_data')"
```

Run the three processes locally (terminals or background):

```bash
# Mock registries
SERVIO_REGISTRY_ID=finance    SERVIO_SPECS_DIR=specs .venv/bin/servio-registry    # :8101
SERVIO_REGISTRY_ID=engagement SERVIO_SPECS_DIR=specs SERVIO_REGISTRY_PORT=8102 .venv/bin/servio-registry  # :8102

# Orchestrator API + MCP (in-memory Qdrant, loading specs from disk)
SERVIO_SPECS_DIR=specs SERVIO_EMBEDDING_PROVIDER=hashing SERVIO_LLM_PROVIDER=deterministic \
  .venv/bin/servio-api

# Or with MCP streamable HTTP:
SERVIO_SPECS_DIR=specs SERVIO_EMBEDDING_PROVIDER=hashing SERVIO_LLM_PROVIDER=deterministic \
SERVIO_MCP_TRANSPORT=streamable-http .venv/bin/servio-mcp

./demo.sh
```

To load registries over HTTP locally, also set:

```bash
SERVIO_REGISTRY_URLS='{"finance":"http://localhost:8101","engagement":"http://localhost:8102"}'
```

To try real (non-dry-run) execution against the mock registries:

```bash
SERVIO_AUTH_API_KEY=local-key SERVIO_AUTH_OAUTH2_TOKEN=local-oauth \
SERVIO_AUTH_JWT_TOKEN=local-jwt SERVIO_SPECS_DIR=specs \
SERVIO_EMBEDDING_PROVIDER=hashing SERVIO_LLM_PROVIDER=deterministic \
  .venv/bin/servio-api
```

Then call `/execute` with `"dry_run": false` and inputs such as
`{"content_base64": "aGVsbG8=", "recipient": "ops@example.com"}` (plus
`invoice_number`, `tax_id`, `total_amount` for the legacy ERP workflow).

---

## Tests

```bash
.venv/bin/python -m pytest
```

The suite is offline and deterministic (hashing embeddings, deterministic planner,
in-memory Qdrant, local WordNet corpus) and covers hybrid retrieval, aspect
compatibility/weaving, schema matching, composition search, dry-run and real executor
paths with mock transports, registry loading from disk and HTTP with typed spec
failures, deterministic and LLM planner paths (including fallback policies), MCP server
tools via the official in-process client, FastAPI endpoints and typed errors, mock
registry simulation (JSON + XML), and real-mode end-to-end execution against the mock
registries.

## Reproducible evaluation

From an editable install with development dependencies, run the local tests and
synthetic benchmark suite with:

```bash
make reproduce
```

`make reproduce` runs dependency and compilation checks, pytest, and
`benchmarks/runners/run_stage06_benchmarks.py`. The benchmark runner regenerates JSON result
files in `benchmarks/results/`; its timing values vary by run. These commands use local
fixtures and deterministic/stubbed providers. Exact environment notes, results, and
limitations are summarized in [`BENCHMARK_SUMMARY.md`](./docs/benchmarks/BENCHMARK_SUMMARY.md).
GitHub Actions runs tests and the CPU-only retrieval/ablation harnesses.

All current reported retrieval and routing measurements use small synthetic fixtures
or local mock transports. They are engineering checks, not external-benchmark or
production-performance results. Evaluation against a real-world tool/API benchmark is
not yet complete.

---

## Project layout

```
 docs/audit/                 # repository audit reports and component mapping
 docs/benchmarks/            # benchmark summaries and reproduction guidance
 docs/research/              # research, related-work, patent, and next-step planning
 paper/                      # manuscript source and research-writing prompt
 benchmarks/                 # raw results and benchmark runners
 docker-compose.yml          # qdrant, 2 mock registries, orchestrator (API+MCP), optional ollama
 Dockerfile                  # shared runtime image with WordNet corpus baked in
 demo.sh                     # curl walkthrough: health -> discover -> compose -> execute
 specs/aspect_schema.xsd     # strict aspect XSD
 specs/sample_services/      # finance/ and engagement/ disjoint registries
 src/core/                   # config, models, exceptions, provider adapters
 src/retrieval/              # aspect_parser, wordnet_scorer, vector_store, hybrid_ranker
 src/composition/            # schema_matcher, aspect_weaver, graph_builder, executor
 src/mcp/                    # orchestrator_agent, orchestrator_server, sub_agents/
 src/api/main.py             # FastAPI app
 src/mock_registries/app.py  # mock registry + simulated service servers
 tests/                      # test_hybrid_retrieval, test_aspect_compatibility,
                             # test_service_composition, test_mcp_orchestration, test_api_mcp
 paper/                      # venue-neutral, incomplete LaTeX manuscript scaffold
```

### Known limitations

- The deterministic schema flattener supports object/array/scalar schemas with local
  `$ref`; combinators (`oneOf`/`anyOf`/`allOf`/`not`), recursive refs, and non-local
  refs are rejected with `SchemaUnsupportedError` rather than guessed.
- Real HTTP execution supports JSON and XML wire formats; `protobuf` aspects require a
  format adapter and are rejected with `UnsupportedTransformError` in real mode.
- Mock registries return deterministic simulated payloads (prefixed `Dry-run ...` in
  string fields) and do not enforce auth headers; they are a spec-faithful test double,
  not production services.
- Docker Compose is intended for local/demo use; for production, provide real registry
  URLs, Qdrant persistence/backups, and TLS/auth at the ingress.
