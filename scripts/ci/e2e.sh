#!/usr/bin/env bash
# End to end tests against real Docker: the driver contract, the two-container stack (V0-TEST-03), the
# flagship restore (V0-FLAG-04), and v1's full install with throwaway services (V1-ENV-01). Everything
# they create is labelled and torn down.
source "$(dirname "$0")/lib.sh"

# The hub image is private until the hub repository goes public, so it is pulled here with the job's own
# short-lived token, in a throwaway Docker config, and the login is gone when this step ends.
img="$(dev_image)"
hub_image="$(in_dev "$img" python -c 'from manager.components import HUB_IMAGE; print(HUB_IMAGE)')"
if ! docker image inspect "$hub_image" >/dev/null 2>&1; then
  if [ -n "${GHCR_TOKEN:-}" ]; then
    cfg="$(mktemp -d)"
    trap 'rm -rf "$cfg"' EXIT
    echo "$GHCR_TOKEN" | DOCKER_CONFIG="$cfg" docker login ghcr.io -u "${GHCR_USER:-x-access-token}" --password-stdin >/dev/null 2>&1
    if ! DOCKER_CONFIG="$cfg" docker pull -q "$hub_image" >/dev/null; then
      echo "could not pull $hub_image. If the registry said permission_denied, the artisan-hub package" >&2
      echo "needs this repository added under Package settings, Manage Actions access, with Read." >&2
      exit 1
    fi
    DOCKER_CONFIG="$cfg" docker logout ghcr.io >/dev/null 2>&1
  else
    echo "hub image $hub_image is not present and no GHCR_TOKEN was given" >&2
    exit 1
  fi
fi

in_dev -v /var/run/docker.sock:/var/run/docker.sock \
  -e AHI_E2E_RUN="$RUN_ID" -e AHI_TRACE_OUT=/repo/reports/trace-e2e.json \
  "$img" pytest -p no:cacheprovider -m e2e_docker
