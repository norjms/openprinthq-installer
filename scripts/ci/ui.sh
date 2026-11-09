#!/usr/bin/env bash
# V0-SCAF-03: docker compose up from a clean checkout gives a working dev environment, no manual steps.
# V0-TEST-02: Playwright runs against that running development frontend.
source "$(dirname "$0")/lib.sh"

project="ahi-ci-${RUN_ID}"
compose=(docker compose -p "$project" -f "$ROOT/compose.yaml")
cleanup() { "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true; }
trap cleanup EXIT

"${compose[@]}" up -d --build --wait --wait-timeout 300
record "docker compose up from a clean checkout" V0-SCAF-03

docker run --rm --network "${project}_default" -e HOME=/tmp -e CI=1 \
  -e AHI_UI_URL=http://web:5173 -e AHI_TRACE_UI=/repo/reports/trace-ui.json \
  -v "$ROOT:/repo" -w /repo/frontend "$PW_IMAGE" \
  sh -c "npm ci --no-audit --no-fund && npx playwright test"
record "Playwright against the running dev frontend" V0-TEST-02
