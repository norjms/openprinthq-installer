#!/usr/bin/env bash
# V0-TRACE-03: the traceability report over every release's requirements. Fails on any failing test or
# unknown ID, and on any uncovered requirement among those required so far. v0 is complete; v1 is built in
# three slices, and REQUIRED grows with each until it is "--require-all".
source "$(dirname "$0")/lib.sh"

# v1 slices 1 and 2: manager, preflight, farm, database, Spoolman, the hub as seen from outside, the
# reverse proxy with its certificates, and Authentik.
REQUIRED=(V0- V1-ENV- V1-MGR- V1-PRE- V1-FARM- V1-DB- V1-SPOOL- V1-PROXY- V1-AUTH- V1-BACK- V1-DOC- V1-UI- V1-HUB-01 V1-HUB-03 V1-HUB-05)

docker run --rm -v "$ROOT:/repo" -w /repo "$PYTHON_IMAGE" python tools/traceability.py report \
  --requirements docs/requirements-v0.md docs/requirements-v1.md --results reports \
  --out reports/traceability.md --require "${REQUIRED[@]}"
