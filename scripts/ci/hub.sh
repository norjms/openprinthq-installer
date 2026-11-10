#!/usr/bin/env bash
# The hub's side of the contract (V1-HUB-02, V1-HUB-04), checked inside the pinned hub image itself: the
# installer's tests in tools/hub_contract run with the image's own Python and pytest, against the code the
# installer deploys, with no network. Nothing is fetched from the hub's repository (V1-ENV-03). Results go to
# reports/trace-hub.json for the traceability report.
source "$(dirname "$0")/lib.sh"

# The hub image is private until the hub repository goes public: pulled as in e2e.sh, when it is not already
# here, with the job's own short-lived token in a throwaway Docker config.
img="$(dev_image)"
hub_image="$(in_dev "$img" python -c 'from manager.components import HUB_IMAGE; print(HUB_IMAGE)')"
if ! docker image inspect "$hub_image" >/dev/null 2>&1; then
  if [ -n "${GHCR_TOKEN:-}" ]; then
    cfg="$(mktemp -d)"
    trap 'rm -rf "$cfg"' EXIT
    echo "$GHCR_TOKEN" | DOCKER_CONFIG="$cfg" docker login ghcr.io -u "${GHCR_USER:-x-access-token}" --password-stdin >/dev/null 2>&1
    DOCKER_CONFIG="$cfg" docker pull -q "$hub_image" >/dev/null
    DOCKER_CONFIG="$cfg" docker logout ghcr.io >/dev/null 2>&1
  else
    echo "hub image $hub_image is not present and no GHCR_TOKEN was given" >&2
    exit 1
  fi
fi

# The image runs as its own user, so it writes its results to a scratch folder it can write, copied after.
out="$(mktemp -d)"
trap 'rm -rf "$out" "${cfg:-}"' EXIT
chmod 777 "$out"
status=0
docker run --rm --network none --label artisanhub.managed=true --name "ahi-ci-${RUN_ID}-hub-contract" \
  -v "$ROOT/tools:/repo/tools:ro" -v "$ROOT/docs:/repo/docs:ro" -v "$out:/out" -w /repo \
  -e PYTHONPATH=/app:/repo/tools -e AHI_TRACE_OUT=/out/trace-hub.json \
  --entrypoint python "$hub_image" -m pytest -p no:cacheprovider -p pytest_trace -c /dev/null \
  --rootdir /repo -ra tools/hub_contract || status=$?
if [ -f "$out/trace-hub.json" ]; then
  cp "$out/trace-hub.json" "$REPORTS/trace-hub.json"
fi
echo "hub contract ran in $hub_image"
exit "$status"
