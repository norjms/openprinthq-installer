#!/usr/bin/env bash
# Before a push (decision 159): lint, the unit suite, the end to end modules a change touches and, when the
# screens changed, the UI suite, on this machine, so a failure costs a minute or two here rather than a CI run.
# CI still runs everything. Against origin/main by default: scripts/ci/precheck.sh [base]
# Set AHI_E2E_ALL=1 to run the whole end to end suite.
source "$(dirname "$0")/lib.sh"
here="$(dirname "$0")"
base="${1:-origin/main}"

changed="$(
  git -C "$ROOT" diff --name-only "$base"...HEAD
  git -C "$ROOT" diff --name-only HEAD
  git -C "$ROOT" ls-files --others --exclude-standard
)"

"$here/lint.sh"
"$here/unit.sh"
if [ -n "${AHI_E2E_ALL:-}" ]; then
  "$here/e2e.sh"
else
  files="$(echo "$changed" | grep -E '^backend/tests/test_[a-z0-9_]*e2e[a-z0-9_]*\.py$|^backend/tests/test_(driver_contract|flagship)\.py$' \
    | sed 's#^backend/##' | sort -u | tr '\n' ' ' || true)"
  if [ -n "${files// /}" ]; then AHI_E2E_FILES="$files" "$here/e2e.sh"; fi
fi
if echo "$changed" | grep -q '^frontend/'; then "$here/ui.sh"; fi
echo "precheck passed"
