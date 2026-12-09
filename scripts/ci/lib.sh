#!/usr/bin/env bash
# Shared helpers for the CI scripts. Every stage runs inside containers, so the only host requirement is
# Docker with compose v2, on the CI runner and on a developer's machine alike.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REPORTS="$ROOT/reports"
# One ID per CI job: the run's, then the job's tag (AHI_JOB, set in the workflow), since a run's jobs share the
# machine with each other and with other runs' jobs. Names and install IDs carry it, and cleanup.sh acts on it.
RUN_ID="${GITHUB_RUN_ID:-local}${AHI_JOB:-}"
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

# Playwright's image with the frontend's packages installed, tagged by a hash of what goes into it like the
# test image. Run it with an anonymous volume at /repo/frontend/node_modules, which Docker fills from the image.
pw_image() {
  local tag ctx
  tag="ahi-pw:$( (cat "$ROOT/frontend/package.json" "$ROOT/frontend/package-lock.json"; echo "$PW_IMAGE") | sha256sum | cut -c1-12)"
  if ! docker image inspect "$tag" >/dev/null 2>&1; then
    ctx="$(mktemp -d)"
    cp "$ROOT/frontend/package.json" "$ROOT/frontend/package-lock.json" "$ctx/"
    printf 'FROM %s\nWORKDIR /repo/frontend\nCOPY package.json package-lock.json ./\nRUN npm ci --no-audit --no-fund\n' \
      "$PW_IMAGE" | docker build --quiet -t "$tag" -f - "$ctx" >/dev/null
    rm -rf "$ctx"
  fi
  echo "$tag"
}

# Run a command in the test image with the repository at /repo and the backend as working directory.
# Labelled and named with the run's ID like everything else a job starts, so cleanup.sh stops it with the job. A
# cancelled job's docker run otherwise kept going in the runner's workspace and wrote its results into the next
# job's reports (a cancelled e2e shard's "failed" reached the next run's traceability report).
in_dev() {
  docker run --rm --label artisanhub.managed=true --name "ahi-ci-${RUN_ID}-dev-$$-${RANDOM}" \
    -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e AHI_CI="${CI:-}" -v "$ROOT:/repo" -w /repo/backend "$@"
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
