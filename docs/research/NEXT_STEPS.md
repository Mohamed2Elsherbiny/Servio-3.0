# Research and Patent Next-Steps Brief

**Project:** Servio 3.0 — User-Guided Service Intelligence and Orchestration  
**Author:** Mohamed Ibrahim Abdelaziz  
**Date:** 2026-12-26

---

## 1. Status checkpoint

The repository holds a complete, tested implementation (125 passing tests) with
published benchmark fixtures across six stages. All current measurements come from
deterministic synthetic fixtures. The manuscript (`paper/main.tex`) correctly
defers all evaluation claims pending selection of an external benchmark.

The next concrete bottleneck is selecting and legally clearing a benchmark dataset,
running the external evaluation, and completing the manuscript before submission.

---

## 2. External benchmark candidates

### 2.1 ToolBench / ToolLLM

| Property | Detail |
|---|---|
| Scale | 16,464 real-world APIs from RapidAPI; multi-step tool-use trajectories |
| Code license | Apache-2.0 (GitHub repository) |
| Dataset license | Unclear — the API definitions were scraped from RapidAPI, whose Terms of Service restrict redistribution; independently verify before any use or redistribution |
| Fit for Servio | Good for retrieval depth and multi-step planning comparisons; does not cover aspect constraints or governance gates |
| Required verification | Contact RapidAPI or check the ToolLLM paper's data-use appendix; confirm whether research/non-commercial use is permitted and whether a data-use agreement is required |

**Action:** Before running any evaluation, download the dataset, read the license
file, and check the ToolLLM paper for explicit dataset terms. Record the exact
dataset version hash and date of access.

### 2.2 API-Bank

| Property | Detail |
|---|---|
| Scale | 73 tools, 314 dialogues, 753 API calls |
| Code license | Not confirmed — verify the repository license |
| Dataset license | Needs verification; check the repository and the EMNLP 2023 paper appendix |
| Fit for Servio | Good runtime and dialogue-level fit; small enough to run quickly and inspect manually; does not test aspect constraints or governance |
| Required verification | Confirm license before use; note tool count limits retrieval depth comparisons |

**Action:** Read the repository LICENSE file and paper appendix before use.
Smaller scale makes manual audit feasible.

### 2.3 APIs.guru OpenAPI Directory (supplementary corpus only)

This is **not a labeled benchmark.** It is a corpus of real OpenAPI specifications
that could populate a test registry. The README distinguishes CC0-contributed specs
from definitions sourced elsewhere; the entire directory is not uniformly licensed.

Do not treat APIs.guru scores as ground-truth benchmark results, and do not
redistribute specs without checking per-file provenance. Use only as a secondary
corpus to test ingestion breadth, not retrieval quality.

---

## 3. Evaluation design constraints

### 3.1 Scope limits (what these benchmarks cannot measure)

None of the three candidates above exercises Servio's distinguishing contributions:

- XSD-validated XML aspect constraints
- Aspect-compatibility filtering and hard-constraint rejection
- Governance gates (policy-prohibited operations, human-approval checks)
- Composition DAG synthesis with aspect weaving

Retrieval and planning comparisons on ToolBench or API-Bank are therefore
**partial evidence only.** Report them as such; do not infer governance or
aspect-constraint efficacy from tool-use scores. The manuscript's Limitations
section must state this gap explicitly.

### 3.2 Deterministic baselines

Every evaluation run must include at least one deterministic baseline (e.g., the
hashing embedder with rule-based planner already in the repository). This separates
the system's aspect/governance contribution from embedding quality.

### 3.3 Seeds, hardware, and reproducibility

Record: random seed(s), Python and dependency versions (the `poetry.lock` already
captures these), hardware, and number of independent runs. Single-run latency
measurements (as in the Stage 06 adaptive-routing fixture) must not be presented
as stable performance estimates.

---

## 4. Pre-registration

Before executing the external benchmark run:

1. Write a short pre-registration document (can live at `docs/preregistration.md`)
   specifying: benchmark name and version, filtering criteria, metrics, baselines,
   primary hypothesis, and what result would falsify each claim.
2. Post it to OSF (osf.io) or a similarly timestamped public registry with a commit
   hash from the frozen evaluation branch.
3. Record the DOI or OSF URL in the manuscript's Evaluation section and in
   `RESULTS.md`.

Pre-registration prevents post-hoc hypothesis adjustment and is increasingly
required or rewarded by systems/NLP venues.

---

## 5. Dataset provenance record

Create `docs/benchmarks/dataset_provenance.md` before running any external evaluation.
It should contain:

```markdown
| Dataset      | Version / commit / download date | License | Terms URL | Permitted use | Exclusions applied |
|---|---|---|---|---|---|
| ToolBench    | <hash> | <TBD> | <URL> | <TBD> | <e.g., APIs filtered by rate-limit policy> |
| API-Bank     | <hash> | <TBD> | <URL> | <TBD> | none |
```

Record any filtering (APIs excluded due to rate limits, broken endpoints, missing
schemas) in the Exclusions column and report the same exclusions in the manuscript.

---

## 6. Manuscript completion order

The recommended order prevents rework:

1. **Clear dataset licenses** (Sections 2.1–2.2 above). Decide which benchmark to
   use; a blocked license on ToolBench makes API-Bank the fallback.
2. **Write the pre-registration document** and post it.
3. **Freeze the evaluation branch** (`git tag eval-freeze-v1`), run the external
   evaluation, and record results in `benchmarks/`.
4. **Complete the abstract** — only after external results exist.
5. **Fill in manuscript sections** in this order: Evaluation → System Design →
   Related Work → Introduction → Limitations → Availability.
6. **Request artifact evaluation** (badge programs at ICSE, FSE, ASE, or the target
   venue) only after the manuscript and evidence are complete and the repository is
   publicly archived with a stable DOI (e.g., Zenodo).

Do not submit for artifact evaluation before the evidence is in place; a rejected
artifact badge is harder to recover from than a delayed submission.

---

## 7. Patent considerations

Servio's potential patentable novelty centers on:

- The combined scoring function `Score(q, s) = alpha * S_vector + beta * S_wordnet + gamma * S_aspect` applied to service discovery with XSD-validated aspect metadata.
- The aspect-weaving adapter synthesis integrated into DAG composition.
- The governance gate architecture (policy-prohibited / human-approval) embedded in
  the composition executor.

**Before filing:**

- Conduct a prior-art search specifically in IPC class G06F 40/56 (semantic web
  services), G06F 9/54 (inter-process communication / service composition), and
  G06N 5/04 (knowledge-based systems). The ToolLLM and API-Bank papers are themselves
  prior art for tool retrieval; Servio's aspect-constraint layer is the distinguishing
  element.
- Confirm inventorship; for a sole independent researcher, this is straightforward,
  but document the development timeline from the audit baseline commit (`cfb71c1`).
- A provisional patent application (US) costs ~$320 in USPTO fees and gives 12 months
  to file a full application. File before any public disclosure that is not covered by
  a grace period. The existing public GitHub repository may already constitute
  disclosure; get a patent attorney opinion before treating the grace period as a
  safety net.
- If filing is not planned, explicitly place the system in the public domain or under
  an open license to establish prior art and prevent a third party from patenting the
  same method. The existing Apache-2.0 code license does not cover patents held by
  the author.

---

## 8. Immediate action checklist (research coding and implementation focus)

- [ ] **Confirm manuscript finalization** — manuscript is ready for final review (G4 in progress, G0/G1 passed).
- [ ] **Document external evaluation decision** — external evaluation on open-source official benchmarks is intentionally postponed/kept private for now; internal synthetic-fixture evidence (G0) is the primary evidence source.
- [ ] **Run internal benchmark suites** — continue validating internal fixtures (P2–P6) as needed for system design and implementation testing.
- [ ] **Develop implementation tasks** — focus on research coding and implementation:
  - [ ] Implement aspect parsing and validation (xsd2004, aspect_schema.xsd)
  - [ ] Enhance AspectWeaver for edge/node adapter synthesis
  - [ ] Implement governance gate logic in validate_execution_policy
  - [ ] Integrate provenance tracking (PROV-O style) into composition engine
  - [ ] Develop adaptive routing with process-local feedback
  - [ ] Extend retrieval with hybrid scoring (dense vector + lexical + aspect)
  - [ ] Implement system-wide tests for new features
- [ ] **Document implementation decisions** — record design choices, trade-offs, and open issues in `docs/research/RELATED_WORK.md` and `docs/audit/` audit reports.
- [ ] **Submit implementation to repository** — ensure code is tested, linted, and documented before considering publication.
- [ ] **Consult patent attorney** — if filing is intended, do so before any new public disclosure of novel aspects.
- [ ] **Prepare for venue submission** — select target venue, review template/artifacts requirements, and verify manuscript compliance.
- [ ] **Update documentation** — ensure `docs/research/RELATED_WORK.md` and `docs/research/NEXT_STEPS.md` reflect the current implementation focus and evaluation decision.

## P0 Mitigation Status (completed 2026-12-27)

- [x] **P0-1: Add `SECURITY.md`** — Vulnerability disclosure process, supported versions, scope, disclosure timeline created at `SECURITY.md`
- [x] **P0-2: Add `CONTRIBUTING.md`** — Getting started, development workflow, coding standards, testing, PR checklist created at `CONTRIBUTING.md`
- [x] **P0-3: Manuscript + benchmark output licenses** — Documented as TBD pending author decision under G5; `LICENSE` scopes MIT to software only
- [x] **P0-4: Docker/Python version mismatch** — Aligned `Dockerfile` (`python:3.14-slim`) with lockfile (Python 3.14.4); updated `requirements-lock.txt` version note
- [x] **P0-5: Code coverage in CI** — Added `coverage>=7.0` and `pytest-cov>=5.0` to dev dependencies; added `--cov=servio --cov-fail-under=80` to CI test step (threshold: 80%); coverage verified at 82.51% locally
