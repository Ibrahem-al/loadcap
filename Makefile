PY ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.PHONY: test unit suites lint dashboard build clean

test: unit suites            ## everything: unit tests + every regression suite (isolated instances)

unit:
	$(PY) -m pytest -q

suites:
	$(PY) tests/run_all.py

lint:
	$(PY) -m ruff check .

dashboard:                   ## build the dashboard into loadcap/dashboard (needs node)
	cd web && npm ci && npm run build

build: dashboard             ## wheel + sdist with the dashboard inside
	$(PY) -m pip wheel --no-deps -w dist . || $(PY) -m build

clean:                       ## build outputs and caches (loadcap/dashboard is committed: `make dashboard` rebuilds it)
	rm -rf dist build relay/dist .pytest_cache .ruff_cache
