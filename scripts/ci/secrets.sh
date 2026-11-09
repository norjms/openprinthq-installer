#!/usr/bin/env bash
# V0-SCAF-06: secret scan over the full git history, not just the current tree.
source "$(dirname "$0")/lib.sh"

docker run --rm --user "$(id -u):$(id -g)" -v "$ROOT:/repo" "$GITLEAKS_IMAGE" \
  git /repo --redact --no-banner --exit-code 1

record "secret scan over full history" V0-SCAF-06
