#!/usr/bin/env bash
# V0-TRACE-03: the traceability report. Fails if any requirement lacks a passing test.
source "$(dirname "$0")/lib.sh"

docker run --rm -v "$ROOT:/repo" -w /repo "$PYTHON_IMAGE" python tools/traceability.py report \
  --requirements docs/requirements-v0.md --results reports --out reports/traceability.md --require-all
