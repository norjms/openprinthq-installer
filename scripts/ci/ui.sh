#!/usr/bin/env bash
# V0-SCAF-03: docker compose up from a clean checkout gives a working dev environment, no manual steps.
# V0-TEST-02: Playwright runs against that running development frontend.
source "$(dirname "$0")/lib.sh"

project="ahi-ci-${RUN_ID}"
compose=(docker compose -p "$project" -f "$ROOT/compose.yaml")
# Nothing here is reached from the host: Docker picks the dev environment's host ports, so jobs run side by side.
export AHI_MANAGER_HOST_PORT="" AHI_WEB_HOST_PORT=""
cleanup() { "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true; }
trap cleanup EXIT

"${compose[@]}" up -d --build --wait --wait-timeout 300
record "docker compose up from a clean checkout" V0-SCAF-03

# The installer's screens are tested against the real install API over the unit tests' fakes, so nothing
# here touches Docker beyond these containers (backend/tests/support/uiserver.py).
img="$(dev_image)"
fake="${project}-fake-manager"
cleanup() {
  docker rm -f "$fake" >/dev/null 2>&1 || true
  "${compose[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
}
docker run -d --rm --name "$fake" --network "${project}_default" --network-alias fake-manager \
  -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -v "$ROOT:/repo" -w /repo/backend "$img" \
  python -m tests.support.uiserver --port 18368 >/dev/null

docker run --rm --network "${project}_default" -e HOME=/tmp -e CI=1 \
  -e AHI_UI_URL=http://web:5173 -e AHI_FAKE_MANAGER_URL=http://fake-manager:18368 \
  -e AHI_TRACE_UI=/repo/reports/trace-ui.json -e AHI_SHOTS="${AHI_SHOTS:-}" \
  -v "$ROOT:/repo" -v /repo/frontend/node_modules -w /repo/frontend "$(pw_image)" npx playwright test
record "Playwright against the running dev frontend" V0-TEST-02
