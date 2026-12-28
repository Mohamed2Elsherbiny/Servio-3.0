# Contributing to Servio 3.0

Thank you for considering a contribution to Servio! This guide covers how to
report issues, propose changes, and submit pull requests.

## Table of Contents

1. [Code of Conduct](#code-of-conduct)
2. [Getting Started](#getting-started)
3. [Development Workflow](#development-workflow)
4. [Coding Standards](#coding-standards)
5. [Testing](#testing)
6. [Submitting a Pull Request](#submitting-a-pull-request)
7. [Release Process](#release-process)
8. [License](#license)

## Code of Conduct

Servio follows a respectful, inclusive community standard. Harassment,
discrimination, and disruptive behavior are not tolerated. If you experience or
witness unacceptable behavior, please contact the maintainer at
melsherbiny0924@gmail.com.

## Getting Started

### Prerequisites

- Python 3.11 or later (Python 3.14 recommended)
- `pip` and `venv`
- Git
- Docker (optional, for containerized deployment)

### Clone and Install

```bash
git clone https://github.com/Mohamed2Elsherbiny/Servio-3.0.git
cd Servio
python -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[dev]"
```

### Verify the Installation

```bash
# Run the full test suite
python -m pytest -o addopts='' -q

# Run compilation checks
python -m compileall -q src tests benchmarks scripts

# Check dependency consistency
python -m pip check
```

All 126 tests should pass.

## Development Workflow

Servio follows a branch-based workflow:

1. Fork the repository (if you are not a maintainer).
2. Create a feature branch from `main`:
   ```bash
   git checkout -b feature/your-feature-name
   ```
3. Make your changes.
4. Run tests and checks locally:
   ```bash
   make check
   make test
   ```
5. Commit your changes with a descriptive message.
6. Push your branch and open a pull request.

### Commit Message Convention

Use imperative, lowercase, concise messages:

```
fix: resolve schema flattener recursion for oneOf combinators
feat: add BM25 channel to hybrid ranker
docs: add SECURITY and CONTRIBUTING files
test: add governance gate ablation to P6 suite
```

## Coding Standards

- **Type hints:** All public functions must have type hints (PEP 484).
- **Docstrings:** All public modules, classes, and functions must have docstrings.
- **Line length:** Keep lines under 100 characters where practical.
- **Exceptions:** Use the typed exception hierarchy in `src/core/exceptions.py`;
  do not raise generic `Exception`.
- **Configuration:** Add new settings as `SERVIO_*` environment variables in
  `src/core/config.py` and `.env.example`; never hardcode values.
- **Tests:** Every new feature or bug fix must include corresponding tests in
  `tests/`.
- **Imports:** Group standard library, third-party, and first-party imports;
  use absolute imports from `servio.*`.

## Testing

### Local Test Run

```bash
python -m pytest -o addopts='' -q
```

### Specific Test Files

```bash
python -m pytest -o addopts='' -q tests/test_service_composition.py tests/test_api_mcp.py
```

### Benchmark Runners

Benchmark runners live in `benchmarks/runners/` and write results to
`benchmarks/results/`:

```bash
python benchmarks/runners/run_retrieval_benchmark.py
python benchmarks/runners/run_ablation_benchmark.py
python benchmarks/runners/run_stage06_benchmarks.py
```

All benchmarks use deterministic synthetic fixtures and require no paid APIs.

## Submitting a Pull Request

1. Ensure all tests pass:
   ```bash
   make test
   ```
2. Ensure compilation checks pass:
   ```bash
   make check
   ```
3. Update documentation if your change affects user-facing behavior:
   - `README.md` for feature or usage changes
   - `docs/` for architectural decisions (add an ADR if needed)
   - `benchmarks/docs/` for benchmark behavior changes
4. Open a pull request against `main`.
5. A maintainer will review your PR. Address review comments before merging.

### Pull Request Checklist

- [ ] Tests pass (`make test`)
- [ ] Compilation checks pass (`make check`)
- [ ] Code follows coding standards
- [ ] Documentation updated (if applicable)
- [ ] Commit messages follow convention
- [ ] No secrets or credentials committed

## Release Process

Servio uses semantic versioning (MAJOR.MINOR.PATCH). Releases are created by
the maintainer after:

1. All tests pass on Python 3.11 and 3.14 (CI).
2. Benchmark results are recorded in `benchmarks/results/`.
3. The manuscript (`paper/main.tex`) is finalized and reviewed.
4. A Git tag is created (e.g., `v3.0.1`).
5. Release notes are drafted summarizing changes.
6. Publish the GitHub release and confirm Zenodo processes it. If Zenodo marks the
   release as failed, inspect the release's **Errors** panel and correct metadata
   before publishing a new version. `.zenodo.json` license values must use Zenodo's
   lowercase SPDX identifier (for example, `mit`).
7. Add the minted Zenodo DOI to `CITATION.cff` and update the publication status.

### Version Branches

- `main` — current development line
- `release/vX.Y.Z` — release candidate branch (created before a release)
- `maintenance/vX.Y` — backport fixes for older releases (if needed)

## License

The entire repository, including the manuscript (`paper/`) and benchmark outputs
(`benchmarks/results/`, `docs/benchmarks/`), is licensed under the [MIT License](LICENSE).

## Questions

Open an issue or contact the maintainer at melsherbiny0924@gmail.com.