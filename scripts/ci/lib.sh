#!/usr/bin/env bash
# Shared helpers for the CI scripts. Every stage runs inside containers, so the only host requirement is
# Docker with compose v2, on the CI runner and on a developer's machine alike.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REPORTS="$ROOT/reports"
RUN_ID="${GITHUB_RUN_ID:-local}"
PYTHON_IMAGE="python:3.12-slim-bookworm"
PW_IMAGE="mcr.microsoft.com/playwright:v1.65.0-noble"
GITLEAKS_IMAGE="zricethezav/gitleaks:v8.30.1"
mkdir -p "$REPORTS"

# The test image, tagged by a hash of what goes into it, so it is rebuilt only when dependencies change.
dev_image() {
  local tag
  tag="ahi-dev:$(cat "$ROOT/backend/Dockerfile.dev" "$ROOT/backend/requirements.txt" "$ROOT/backend/requirements-dev.txt" | sha256sum | cut -c1-12)"
  if ! docker image inspect "$tag" >/dev/null 2>&1; then
    docker build --quiet -t "$tag" -f "$ROOT/backend/Dockerfile.dev" "$ROOT/backend" >/dev/null
  fi
  echo "$tag"
}

# Run a command in the test image with the repository at /repo and the backend as working directory.
in_dev() {
  docker run --rm -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e AHI_CI="${CI:-}" -v "$ROOT:/repo" -w /repo/backend "$@"
}

# Record that a CI step proved requirements: record "<name>" ID...
record() {
  local name="$1"
  shift
  local slug
  slug="$(echo "$name" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9' '-' | sed 's/-*$//')"
  docker run --rm -v "$ROOT:/repo" -w /repo "$PYTHON_IMAGE" \
    python tools/traceability.py record --out "reports/ci-$slug.json" --name "$name" --outcome passed "$@"
}
