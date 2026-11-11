#!/usr/bin/env bash
# V0-TRACE-03: the traceability report over every release's requirements. Fails on any failing test, any
# unknown ID, and any requirement not withdrawn that lacks a passing test. v0 and all three v1 slices are
# built, so every requirement is required, including the hub's own (V1-HUB-02 and V1-HUB-04, from hub.sh).
# v2's requirements are listed, so its tests' IDs are known and reported, but not yet required: its live
# tests (Cloudflare, Resend) need keys that only ahi-dev01 holds, and skip here.
source "$(dirname "$0")/lib.sh"

docker run --rm -v "$ROOT:/repo" -w /repo "$PYTHON_IMAGE" python tools/traceability.py report \
  --requirements docs/requirements-v0.md docs/requirements-v1.md docs/requirements-v2.md --results reports \
  --out reports/traceability.md --require V0- V1-
