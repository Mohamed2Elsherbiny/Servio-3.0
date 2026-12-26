PYTHON ?= python

.PHONY: check test synthetic-benchmarks reproduce

check:
	$(PYTHON) -m pip check
	$(PYTHON) -m compileall -q src tests benchmarks

test:
	$(PYTHON) -m pytest -o addopts='' -q

synthetic-benchmarks:
	$(PYTHON) benchmarks/run_stage06_benchmarks.py

reproduce: check test synthetic-benchmarks
