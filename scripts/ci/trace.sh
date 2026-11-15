#!/usr/bin/env bash
# V0-TRACE-03: the traceability report over every release's requirements. Fails on any failing test, any
# unknown ID, and any requirement not withdrawn that lacks a passing test. v0 and all three v1 slices are
# built, so every requirement is required, including the hub's own (V1-HUB-02 and V1-HUB-04, from hub.sh).
# v2's requirements are known, so its tests' IDs are reported, but not yet required: its live tests
# (Cloudflare, Resend) need keys that only ahi-dev01 holds, and skip here.
#
# AHI_TRACE_SCOPE=partial, when the change needed no UI or end to end run (tools/ci_scope.py), still fails on
# any failing test or unknown ID but does not require full coverage: that run's tests did not run here. The
# pull request run on the same code, or the nightly run on main, required it.
source "$(dirname "$0")/lib.sh"

coverage=(--require-all)
[ "${AHI_TRACE_SCOPE:-full}" = full ] || coverage=()

docker run --rm -v "$ROOT:/repo" -w /repo "$PYTHON_IMAGE" python tools/traceability.py report \
  --requirements docs/requirements-v0.md docs/requirements-v1.md --known docs/requirements-v2.md \
  --results reports --out reports/traceability.md "${coverage[@]}"
