# One command: `make run` builds the pinned image and runs the full pipeline on the
# bundled sample data; results land in ./out. Everything else is for development.

IMAGE ?= bondengine
PY    ?= python
export PYTHONPATH := src

.PHONY: help run docker-build docker-test serve-docker install local-run test test-deep \
        lint typecheck check stress serve lock

help:  ## list targets
	@grep -E "^[a-z-]+:.*##" $(MAKEFILE_LIST) | sed "s/:.*## /\t/"

run: docker-build  ## build the image and run the pipeline on sample data (outputs in ./out)
	mkdir -p out
	docker run --rm --user "$$(id -u):$$(id -g)" -v "$(CURDIR)/out:/app/out" $(IMAGE)

docker-build:  ## build the runtime image
	docker build -t $(IMAGE) .

docker-test:  ## run the test suite inside the pinned image
	docker build --target test -t $(IMAGE)-test .
	docker run --rm $(IMAGE)-test

serve-docker: docker-build  ## API and web UI on http://localhost:8000
	docker run --rm -p 8000:8000 $(IMAGE) serve --host 0.0.0.0

install:  ## install the hash-locked dev requirements into the active Python 3.11
	$(PY) -m pip install --require-hashes --no-deps -r requirements-dev.lock

local-run:  ## pipeline without Docker
	$(PY) -m bondengine run --config data/sample/run.json --out out

test:  ## unit, parity, property and end-to-end tests with coverage
	$(PY) -m pytest -q --cov --cov-report=term

test-deep:  ## property tests with many more examples
	HYPOTHESIS_PROFILE=stress $(PY) -m pytest -q

lint:  ## ruff
	$(PY) -m ruff check src tests scripts

typecheck:  ## mypy --strict
	$(PY) -m mypy

check: lint typecheck test  ## everything CI runs before the Docker steps

stress:  ## 20,000 random bonds through the scalar and batch engines
	$(PY) -m bondengine stress --bonds 20000

serve:  ## API and web UI without Docker on http://127.0.0.1:8000
	$(PY) -m bondengine serve

lock:  ## regenerate both lock files (needs uv)
	uv pip compile pyproject.toml --python-version 3.11 --python-platform linux \
	    --generate-hashes -o requirements.lock
	uv pip compile pyproject.toml --extra dev --python-version 3.11 --python-platform linux \
	    --generate-hashes -o requirements-dev.lock
