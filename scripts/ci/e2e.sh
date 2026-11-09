#!/usr/bin/env bash
# End to end tests against real Docker: the driver contract, the two-container stack (V0-TEST-03) and the
# flagship restore (V0-FLAG-04). Everything they create is labelled and torn down.
source "$(dirname "$0")/lib.sh"

img="$(dev_image)"
in_dev -v /var/run/docker.sock:/var/run/docker.sock \
  -e AHI_E2E_RUN="$RUN_ID" -e AHI_TRACE_OUT=/repo/reports/trace-e2e.json \
  "$img" pytest -p no:cacheprovider -m e2e_docker
