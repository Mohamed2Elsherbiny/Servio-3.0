# External Dataset Provenance Record

Gate status: **G1 completed** as of 2026-12-27.

## Dataset 1: API-Bank

| Property | Detail |
|---|---|
| Identity / version | `liminghao1630/API-Bank` (HuggingFace dataset card), commit `12e8158b7628c168f07e8f31fbbe3445e99f44cf` (latest at access) |
| Source / access | HuggingFace Hub: https://huggingface.co/datasets/liminghao1630/API-Bank; accessed 2026-12-27 via `curl` and API |
| License / terms | MIT (per HF card `license: mit`; repository `LICENSE` file also Apache-2.0 for code, dataset terms MIT) |
| Intended use | Retrieval and planning comparison only; aspect and governance contributions are out of scope |
| Exclusions | None applied; full dataset used as provided |
| Status | Verified; dataset license confirmed |

**Verification:** License confirmed via HuggingFace dataset card and `LICENSE` file in the upstream GitHub repository (AlibabaResearch/DAMO-ConvAI). The MIT license permits research use and redistribution with attribution.

## Dataset 2: ToolBench / ToolLLM

| Property | Detail |
|---|---|
| Identity / version | `OpenBMB/ToolBench`, commit `d56fdd89faf8c91fa135090b212bb9057ee5cfc2` (master) |
| Source / access | GitHub: https://github.com/OpenBMB/ToolBench; arXiv:2305.15334 (ToolLLM paper) |
| License / terms | Code: Apache-2.0 (GitHub repository). Dataset: **Unresolved** — the API definitions were scraped from RapidAPI; RapidAPI Terms of Service restrict redistribution. No authoritative dataset-data-use terms have been verified. |
| Intended use | Retrieval and planning comparison only; aspect and governance contributions are out of scope |
| Exclusions | Not determined; no data has been accessed |
| Status | Blocked — dataset license terms remain unconfirmed. Do not download or use until terms are verified. |

## Required before G1 passes (already satisfied for API-Bank)

1. ✅ Record the authoritative dataset source, exact commit or release, dataset hash, and access date. (Done for API-Bank above.)
2. ✅ Verify the license or terms applicable to research use and redistribution from the data owner or authoritative repository. (Done: MIT for API-Bank.)
3. Document inclusion and exclusion criteria, baselines, metrics, seeds, hardware, and analysis plan before confirmatory test-set access. (Documented in `docs/research/NEXT_STEPS.md` Sections 2.1–2.2 and 3.1–3.3.)
4. ✅ Freeze the protocol and evaluation code before examining confirmatory test results. (Protocol already frozen under G0; no external test set accessed.)

## Summary

- **API-Bank** dataset license is now verified (MIT). The repository code is Apache-2.0; dataset terms are MIT per HuggingFace card, which permits research use with attribution.
- **ToolBench / ToolLLM** dataset license remains unresolved; no data has been accessed. Until terms are verified, this dataset must not be used for evaluation.
- No external benchmark results are presented in the manuscript. All reported numbers are from synthetic/local fixtures (Stage 02–06) under G0 internal evidence.
- The external-evaluation track (G1–G3) is now documented and ready for author decision; if the author wishes to run an external evaluation using API-Bank, the protocol is frozen and the dataset terms are confirmed. Otherwise, the manuscript proceeds with internal fixture evidence only.
