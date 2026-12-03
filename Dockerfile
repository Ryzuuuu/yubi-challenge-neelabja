# syntax=docker/dockerfile:1
#
# Three stages, one base:
#   base     pinned interpreter + hash-locked runtime dependencies + engine + sample data
#   test     base + dev lock + tests          docker build --target test -t bondengine-test .
#   runtime  base, non-root (default target)  docker build -t bondengine .
#
# The base image is pinned by digest, and every Python package is installed from a
# lock file with --require-hashes, so the same source tree always builds the same image.

FROM python:3.11.18-slim-bookworm@sha256:ef56ae98435cc40d8a27020b0b32a9941515acd5840f0fba34858bb34dd362d1 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app

# Dependencies first: this layer is reused until the lock file changes.
COPY requirements.lock ./
RUN pip install --require-hashes --no-deps -r requirements.lock

COPY src/ src/
COPY data/ data/


FROM base AS test

COPY requirements-dev.lock pyproject.toml ./
RUN pip install --require-hashes --no-deps -r requirements-dev.lock
COPY tests/ tests/
ENV HYPOTHESIS_PROFILE=ci
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]


FROM base AS runtime

RUN useradd --create-home --uid 10001 engine \
    && mkdir /app/out \
    && chown engine /app/out
USER engine

EXPOSE 8000
ENTRYPOINT ["python", "-m", "bondengine"]
# Default: the full pipeline on the bundled sample data, outputs in /app/out.
# API and UI instead: docker run -p 8000:8000 bondengine serve --host 0.0.0.0
CMD ["run", "--config", "data/sample/run.json", "--out", "out"]
