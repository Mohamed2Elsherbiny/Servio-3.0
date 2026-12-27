# External Dataset Provenance Record

Gate status: **G1 blocked** as of 2026-12-27.

No external dataset is used in the current internal evaluation or manuscript
claims. The repository has not completed authoritative verification of the
licenses or redistribution terms for either candidate dataset.

| Dataset | Identity / version | Source / access | License / terms | Intended use | Exclusions | Status |
|---|---|---|---|---|---|---|
| ToolBench / ToolLLM | Unresolved | GitHub and arXiv sources identified in `docs/research/NEXT_STEPS.md`; no dataset downloaded or used | No authoritative dataset-data-use terms have been verified | Retrieval and planning comparison only; aspect and governance contributions are out of scope | Not determined; no data has been accessed | Blocked |
| API-Bank | Unresolved | EMNLP paper and repository identified in `docs/research/NEXT_STEPS.md`; no dataset downloaded or used | Repository license and dataset terms remain unconfirmed | Retrieval and planning comparison only; aspect and governance contributions are out of scope | Not determined; no data has been accessed | Blocked |
| APIs.guru OpenAPI Directory | Not selected | Not downloaded or used | Per-file provenance is not uniform; terms are not verified | Secondary corpus only, not a labeled benchmark | No corpus has been accessed | Not selected |

## Required before G1 passes

1. Record the authoritative dataset source, exact commit or release, dataset
   hash, and access date.
2. Verify the license or terms applicable to research use and redistribution
   from the data owner or authoritative repository.
3. Document inclusion and exclusion criteria, baselines, metrics, seeds,
   hardware, and analysis plan before confirmatory test-set access.
4. Freeze the protocol and evaluation code before examining confirmatory test
   results.

Until these steps are complete, external benchmark results must not appear in
the manuscript. Internal synthetic-fixture evidence may be reported under G0.
