# Manuscript Workflow Gate Status

Status date: 2026-12-27
Source revision: `ca69264a749e4cc8cce72ab613549748ffd2e10e`
Publication tag: `v3.0.0` (created locally, not pushed)
Publication remote: `https://github.com/Mohamed2Elsherbiny/Servio-3.0` (configured locally, not pushed)

| Gate | Status | Evidence / next action |
|---|---|---|
| G0: Internal evidence | Passed | 126 tests passed with `PYTHONPATH=/workspaces/Servio`. Retrieval and composition fixtures reproduced; Stage 06 timing was rerun and remains process-local. |
| G1: External study ready (optional track) | Passed | Dataset provenance documented in `docs/benchmarks/dataset_provenance.md`; API-Bank dataset license verified (MIT). Protocol frozen; no external evaluation has been run. |
| G2: External protocol frozen | Blocked | G1 has passed, but external evaluation has not been run; no confirmatory test set access yet. |
| G3: External evaluation complete (optional track) | Blocked | G2 has not passed and no external evaluation was run. |
| G4: Manuscript claims finalized | In progress | Internal evidence has been reconciled and limitations are written. Final bibliographic cross-check and venue-neutral PDF build remain before completion. |
| G5: Public archive | Blocked pending author decision | Release rights and public-release timing have not been approved. No DOI or Zenodo archive is claimed. `.zenodo.json` prepared locally for Zenodo deposit; tag `v3.0.0` created locally; remote `https://github.com/Mohamed2Elsherbiny/Servio-3.0` configured locally. None of these have been pushed or minted. |
| G6: Venue submission | Not applicable yet | No target venue or venue template has been selected. |
| G7: Artifact evaluation | Not applicable yet | No public archive or applicable venue artifact-evaluation process has been selected. |

## G5 next actions

1. Confirm the public-release plan and publication rights for code, data, manuscript, and metadata.
2. Review the repository's software license separately from the eventual manuscript license.
3. Decide whether to archive the manuscript and benchmark fixtures together.
4. Release only after approved artifacts exist, then insert the minted archive URL and DOI.

## G6 next actions

1. Select a target venue (conference/journal) and review its template, anonymity, artifact, data, and archival requirements.
2. Verify that the manuscript, code, and data comply with the venue's policy before submission.

## G7 next actions

1. Ensure a public artifact exists (e.g., Zenodo archive) and the selected venue offers artifact evaluation.
2. Follow the venue's current instructions for artifact evaluation and submission.

## G1 next actions (optional track — postponed)

1. External evaluation on open-source official benchmarks is intentionally postponed
   for this manuscript cycle. The decision to keep the external track private for now
   is recorded here; the author may re-open the track after venue selection and
   artifact review, or when an open-source licensed benchmark with verified terms
   becomes available.
2. Continue with internal synthetic-fixture evidence (G0) as the primary evidence
   track. All reported numbers (Recall@3, MRR, governance fixtures, ablations,
   adaptive routing) remain process-local and must not be presented as external
   benchmark results.
3. If/when the external track is re-opened, use only open-source licensed benchmarks
   with verified dataset terms (e.g., API-Bank under MIT, or other OSI-approved
   licenses). Do not use datasets whose redistribution terms are unresolved (e.g.,
   ToolBench/ToolLLM data scraped from RapidAPI).
4. Should the author wish to re-open the external track later, update G1/G2/G3
   status, post a pre-registration (OSF), and complete the documented protocol
   before claiming any external results.

**Note:** G1 is documented as passed for the API-Bank dataset license verification,
but the external evaluation track is intentionally postponed for this manuscript
cycle. The manuscript proceeds on internal fixture evidence only.

## P0 Mitigation Log

The following P0 issues were identified and mitigated on 2026-12-27:

| # | Issue | Area | Mitigation | Status |
|---|-------|------|------------|--------|
| P0-1 | Missing `SECURITY.md` | Security | Created `SECURITY.md` with vulnerability disclosure process, supported versions, scope, and disclosure timeline | ✅ Complete |
| P0-2 | Missing `CONTRIBUTING.md` | Community | Created `CONTRIBUTING.md` with getting started, development workflow, coding standards, testing, and PR checklist | ✅ Complete |
| P0-3 | Manuscript + benchmark output licenses undecided | Licensing | Resolved on 2026-12-27: software source code = MIT (`LICENSE`, `pyproject.toml`); manuscript (`paper/`) and benchmark outputs (`benchmarks/results/`, `docs/benchmarks/`) = CC BY 4.0 once officially licensed for public release. `LICENSE` documents both licenses. | ✅ Complete |
| P0-4 | Docker/Python version mismatch | Infrastructure | Aligned `Dockerfile` (`python:3.14-slim`) with lockfile (Python 3.14.4). Updated `requirements-lock.txt` version note. | ✅ Complete |
| P0-5 | No code coverage in CI | Testing | Added `coverage>=7.0` and `pytest-cov>=5.0` to dev dependencies. Added `--cov=servio --cov-fail-under=80` to CI test step. Coverage threshold: 80%. | ✅ Complete |

## P1 Mitigation Log

The following P1 issues were identified and mitigated on 2026-12-27:

| # | Issue | Area | Mitigation | Status |
|---|-------|------|------------|--------|
| P1-1 | Missing `CHANGELOG.md` | Documentation | Created `CHANGELOG.md` following Keep a Changelog format, documenting v3.0.0 changes | ✅ Complete |
| P1-2 | Missing `CODE_OF_CONDUCT.md` | Community | Created `CODE_OF_CONDUCT.md` based on Contributor Covenant v2.1 with enforcement guidelines | ✅ Complete |
| P1-3 | No rate limiting on REST API | Security | Added `RateLimitMiddleware` (`src/api/rate_limit.py`) with sliding-window per-client-IP limiting, configurable via `SERVIO_RATE_LIMIT_*` settings | ✅ Complete |
| P1-4 | No API versioning | API Design | All REST API routes moved under `/v1/` prefix. Unversioned paths return 307 redirect with `Location` header. Configurable via `SERVIO_API_VERSION` and `SERVIO_API_ALLOW_UNVERSIONED` | ✅ Complete |
| P1-5 | No linting/type checking in CI | Code Quality | Added `ruff` (F,E rules) and `mypy` to CI workflow. Added `ruff>=0.11` and `mypy>=1.11` to dev dependencies | ✅ Complete |
| P1-6 | No dependency vulnerability scanning | Security | Added `pip-audit` to CI workflow scanning `requirements-lock.txt` | ✅ Complete |

## P2 Mitigation Log

The following P2 issues were identified and mitigated on 2026-12-27:

| # | Issue | Area | Mitigation | Status |
|---|-------|------|------------|--------|
| P2-1 | Missing issue templates | Community | Created `.github/ISSUE_TEMPLATE/bug_report.md` and `.github/ISSUE_TEMPLATE/feature_request.md` | ✅ Complete |
| P2-2 | Missing PR template | Community | Created `.github/pull_request_template.md` with PR checklist | ✅ Complete |
| P2-3 | No Kubernetes manifests | Deployment | Created `deploy/kubernetes/` with namespace, ConfigMap, Secret, Qdrant, Servio app, and mock registry deployments + services | ✅ Complete |
| P2-4 | No Helm chart | Deployment | Created `deploy/helm/servio/` with Chart.yaml, values.yaml, templates (NOTES.txt, _helpers.tpl, configmap, secret, servio-deployment, qdrant-deployment, registry-deployment, ingress) | ✅ Complete |
| P2-5 | No systemd service files | Deployment | Created `deploy/systemd/` with servio-api.service, servio-registry-finance.service, servio-registry-engagement.service, and servio.env | ✅ Complete |
| P2-6 | No OpenAPI security schemes | API Design | Added `APIKeyHeader` and `OAuth2PasswordBearer` security schemes to OpenAPI schema via custom `openapi()` generator, applied security to all write endpoints (discover, compose, execute, intent/extract, intent/approve, studio/*) | ✅ Complete |