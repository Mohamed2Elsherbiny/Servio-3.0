# Manuscript Workflow Gate Status

Status date: 2026-12-27
Source revision: `ca69264a749e4cc8cce72ab613549748ffd2e10e`

| Gate | Status | Evidence / next action |
|---|---|---|
| G0: Internal evidence | Passed | 126 tests passed with `PYTHONPATH=/workspaces/Servio`. Retrieval and composition fixtures reproduced; Stage 06 timing was rerun and remains process-local. |
| G1: External study ready | Blocked | `benchmarks/dataset_provenance.md` records no verified dataset license or terms. Do not access or run an external corpus until authoritative provenance is documented. |
| G2: External protocol frozen | Blocked | G1 has not passed, so no external test protocol is frozen. |
| G3: External evaluation complete | Blocked | G1/G2 have not passed and no external evaluation was run. |
| G4: Manuscript claims finalized | In progress | Internal evidence has been reconciled and limitations are written. Final bibliographic cross-check and venue-neutral PDF build remain before completion. |
| G5: Public archive | Blocked pending author decision | Release rights and public-release timing have not been approved. No DOI or Zenodo archive is claimed. |
| G6: Venue submission | Not applicable yet | No target venue or venue template has been selected. |
| G7: Artifact evaluation | Not applicable yet | No public archive or applicable venue artifact-evaluation process has been selected. |

## G5 next actions

1. Confirm the public-release plan and publication rights for code, data, manuscript, and metadata.
2. Review the repository's software license separately from the eventual manuscript license.
3. Decide whether to archive the manuscript and benchmark fixtures together.
4. Release only after approved artifacts exist, then insert the minted archive URL and DOI.
