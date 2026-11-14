#!/usr/bin/env bash
# Always runs last. Removes anything a failed run left behind, acting only on labelled resources and this
# run's own names, and hands the workspace back to the runner user so the next checkout can clean it.
source "$(dirname "$0")/lib.sh"

# Give the workspace back to the runner first, so a failure below never leaves files the next checkout cannot
# remove. Each removal then tolerates what is already gone or going (a container still stopping, say).
docker run --rm -v "$ROOT:/repo" alpine:3.20 chown -R "$(id -u):$(id -g)" /repo
docker ps -aq --filter label=artisanhub.managed | xargs -r docker rm -f >/dev/null 2>&1 || true
docker network ls -q --filter label=artisanhub.managed | xargs -r docker network rm >/dev/null 2>&1 || true
docker volume ls -q --filter label=artisanhub.managed | xargs -r docker volume rm >/dev/null 2>&1 || true
docker compose -p "ahi-ci-${RUN_ID}" -f "$ROOT/compose.yaml" down -v --remove-orphans >/dev/null 2>&1 || true
docker image rm "ahi-manager:source-${RUN_ID}" "ahi-manager:compiled-${RUN_ID}" >/dev/null 2>&1 || true
