#!/usr/bin/env bash
# Always runs last. Removes what this job left behind, acting only on labelled resources and this job's own
# names (RUN_ID, lib.sh), and hands the workspace back to the runner user so the next checkout can clean it.
# Other jobs, of this run and of others, run beside it on the same machine, so their resources are left alone
# unless they are more than two hours old: no job runs that long, so those were left by a run that was
# cancelled or lost its runner before its own clean-up.
source "$(dirname "$0")/lib.sh"

# Give the workspace back to the runner first, so a failure below never leaves files the next checkout cannot
# remove. Each removal then tolerates what is already gone or going (a container still stopping, say).
docker run --rm -v "$ROOT:/repo" alpine:3.20 chown -R "$(id -u):$(id -g)" /repo

now="$(date +%s)"
stale=$((now - 7200))
# Ours when the name or the install label carries this job's ID; anyone's when it is more than two hours old.
due() {
  local name="$1" install="$2" created="$3" when
  case "$name|$install" in *"$RUN_ID"*) return 0 ;; esac
  when="$(date -d "${created% UTC}" +%s 2>/dev/null || echo "$now")"
  [ "$when" -lt "$stale" ]
}

docker ps -aq --filter label=artisanhub.managed | while read -r id; do
  IFS='|' read -r name install created < <(docker inspect -f \
    '{{.Name}}|{{index .Config.Labels "artisanhub.install"}}|{{.Created}}' "$id" 2>/dev/null || true)
  if [ -n "$name" ] && due "$name" "$install" "$created"; then docker rm -f "$id" >/dev/null 2>&1 || true; fi
done
# The build stage's network predates its label, so it is also found by name.
{
  docker network ls -q --filter label=artisanhub.managed
  docker network ls -q --filter name=ahi-build-
} | sort -u | while read -r id; do
  IFS='|' read -r name install created < <(docker network inspect -f \
    '{{.Name}}|{{index .Labels "artisanhub.install"}}|{{.Created}}' "$id" 2>/dev/null || true)
  if [ -n "$name" ] && due "$name" "$install" "$created"; then docker network rm "$id" >/dev/null 2>&1 || true; fi
done
docker volume ls -q --filter label=artisanhub.managed | while read -r id; do
  IFS='|' read -r name install created < <(docker volume inspect -f \
    '{{.Name}}|{{index .Labels "artisanhub.install"}}|{{.CreatedAt}}' "$id" 2>/dev/null || true)
  if [ -n "$name" ] && due "$name" "$install" "$created"; then docker volume rm "$id" >/dev/null 2>&1 || true; fi
done
docker compose -p "ahi-ci-${RUN_ID}" -f "$ROOT/compose.yaml" down -v --remove-orphans >/dev/null 2>&1 || true
docker image rm "ahi-manager:source-${RUN_ID}" "ahi-manager:compiled-${RUN_ID}" >/dev/null 2>&1 || true
