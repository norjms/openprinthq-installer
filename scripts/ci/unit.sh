#!/usr/bin/env bash
# V0-TEST-01: the unit suite, with no Docker socket and no network at all.
source "$(dirname "$0")/lib.sh"

img="$(dev_image)"
in_dev --network none -e AHI_TRACE_OUT=/repo/reports/trace-unit.json "$img" pytest -p no:cacheprovider

record "unit suite with no Docker and no network" V0-TEST-01
