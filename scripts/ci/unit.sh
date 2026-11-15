#!/usr/bin/env bash
# V0-TEST-01: the unit suite, with no Docker socket and no network at all. Spread over workers by module
# (AHI_UNIT_WORKERS, 4 by default: the CI machine runs other jobs beside this one), since a module's tests
# share its fixtures.
source "$(dirname "$0")/lib.sh"

img="$(dev_image)"
in_dev --network none -e AHI_TRACE_OUT=/repo/reports/trace-unit.json "$img" \
  pytest -p no:cacheprovider -n "${AHI_UNIT_WORKERS:-4}" --dist loadfile

record "unit suite with no Docker and no network" V0-TEST-01
