#!/usr/bin/env bash
# End to end tests against real Docker: the driver contract, the two-container stack (V0-TEST-03), the
# flagship restore (V0-FLAG-04), and v1's full install with throwaway services (V1-ENV-01). Everything
# they create is labelled and torn down.
source "$(dirname "$0")/lib.sh"

# The hub image is public, so it is pulled anonymously when it is not already here.
img="$(dev_image)"
hub_image="$(in_dev "$img" python -c 'from manager.components import HUB_IMAGE; print(HUB_IMAGE)')"
if ! docker image inspect "$hub_image" >/dev/null 2>&1; then
  docker pull -q "$hub_image" >/dev/null || { echo "could not pull $hub_image" >&2; exit 1; }
fi

in_dev -v /var/run/docker.sock:/var/run/docker.sock \
  -e AHI_E2E_RUN="$RUN_ID" -e AHI_TRACE_OUT=/repo/reports/trace-e2e.json \
  "$img" pytest -p no:cacheprovider -m e2e_docker
