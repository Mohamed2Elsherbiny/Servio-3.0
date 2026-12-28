# Changelog

All notable changes to Servio 3.0 are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [3.0.0] — 2026-12-27

### Added
- Evidence-governed service composition with hybrid retrieval (vector + WordNet + aspect)
- MCP-based multi-agent orchestration (registry, aspect, composer sub-agents)
- XSD-validated aspect constraints with compatibility matrix and woven adapters
- Deterministic DAG composition engine with aspect-adapter synthesis
- Execution governance: policy-prohibited and human-approval gates with provenance tracing
- Aspect-oriented programming integration (weaving metaphor, edge/node-scoped adapters)
- BM25 lexical scoring channel alongside dense-vector and WordNet
- Protobuf wire-format support for real HTTP execution
- Mock registry authentication enforcement (API key, OAuth2, JWT)
- Qdrant persistence with daily backup service
- TLS/auth ingress (nginx) for production deployments
- Runtime feedback store with EWMA latency and adaptive route ordering
- Process-local checkpoints, circuit breakers, and fault injection suite
- 126 passing tests across Python 3.11 and 3.14
- CI/CD pipeline with coverage threshold (80%)

### Changed
- Schema flattener: combinators (oneOf/anyOf/allOf/not) now flattened into leaf fields
- Schema flattener: recursive $ref pointers handled gracefully
- Schema flattener: non-local refs resolved via $id/$anchor registry
- Registry agent: recursive $ref inlining handled gracefully
- Docker base image: python:3.14-slim (aligned with lockfile)
- Benchmark runners moved to `benchmarks/runners/`
- Benchmark results moved to `benchmarks/results/`
- Benchmark summaries renamed (P2_DISCOVERY, P4_GOVERNANCE, P5_STUDIO)

### Fixed
- Concurrent lxml XSD compilation during parallel registry loads (serialized cache access)
- Aspect weaver edge cases for node-scoped adapter deduplication

### Documentation
- Added `SECURITY.md` with vulnerability disclosure process
- Added `CONTRIBUTING.md` with development workflow and coding standards
- Added `docs/research/RELATED_WORK.md` with verified research references and projects
- Added `paper/GATE_STATUS.md` with workflow gate status (G0–G7)
- Added `docs/benchmarks/dataset_provenance.md` with verified dataset licenses

### License
- Software source code: MIT License
- Manuscript (`paper/`) and benchmark outputs (`benchmarks/results/`, `docs/benchmarks/`): CC BY 4.0 (pending public release)

## [3.0.1] — 2026-12-28

### Changed
- Standardize the repository license as MIT, including the manuscript and benchmarks.
- Modernize imports and Pydantic model resolution across the application.

### Fixed
- Correct Qdrant URL initialization order and lint/type-check issues.
- Use Zenodo's `mit` license identifier and valid `isSupplementTo` relation in release metadata.

### Documentation
- Clarify the GitHub release and Zenodo archive status, and record the minted DOI [`10.5281/zenodo.25706400`](https://doi.org/10.5281/zenodo.25706400).
