#!/usr/bin/env bash
# The Nuitka spike. V0-BUILD-01: the compiled image builds. Then both the source and the compiled image run
# side by side and the build suite compares them (V0-BUILD-02 to 04) and inspects the image (V0-CON-04).
# The same suite starts the manager as documented and installs through it, restarting it on the way
# (V1-MGR-01, V1-MGR-02, V1-MGR-05). Both images need the installer's sign-in, and their host commands make
# its links and API token (V1-MGR-06, V1-MGR-07).
source "$(dirname "$0")/lib.sh"

src_image="ahi-manager:source-${RUN_ID}"
cmp_image="ahi-manager:compiled-${RUN_ID}"
net="ahi-build-${RUN_ID}"
src="ahi-src-${RUN_ID}"
cmp="ahi-cmp-${RUN_ID}"

cleanup() {
  docker rm -f "$src" "$cmp" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# Both images carry the built screens (V1-UI-05), from the frontend as the named build context `ui`.
DOCKER_BUILDKIT=1 docker build -t "$src_image" --build-context ui="$ROOT/frontend" \
  -f "$ROOT/backend/Dockerfile" "$ROOT/backend"
DOCKER_BUILDKIT=1 docker build -t "$cmp_image" --build-context ui="$ROOT/frontend" \
  -f "$ROOT/backend/Dockerfile.compiled" "$ROOT/backend"
record "compiled image builds" V0-BUILD-01

docker network create --label artisanhub.managed=true "$net" >/dev/null
docker run -d --name "$src" --network "$net" "$src_image" >/dev/null
docker run -d --name "$cmp" --network "$net" "$cmp_image" >/dev/null
for name in "$src" "$cmp"; do
  for _ in $(seq 1 60); do
    status="$(docker inspect -f '{{.State.Health.Status}}' "$name")"
    [ "$status" = "healthy" ] && break
    sleep 1
  done
  if [ "$status" != "healthy" ]; then
    echo "$name did not become healthy ($status)"
    docker logs "$name" | tail -50
    exit 1
  fi
done

img="$(dev_image)"
in_dev --network "$net" -v /var/run/docker.sock:/var/run/docker.sock \
  -e AHI_SOURCE_URL="http://$src:18367" -e AHI_COMPILED_URL="http://$cmp:18367" \
  -e AHI_SOURCE_CONTAINER="$src" -e AHI_COMPILED_CONTAINER="$cmp" \
  -e AHI_COMPILED_IMAGE="$cmp_image" -e AHI_SOURCE_IMAGE="$src_image" -e AHI_BUILD_NETWORK="$net" \
  -e AHI_TRACE_OUT=/repo/reports/trace-build.json \
  "$img" pytest -p no:cacheprovider -m build
