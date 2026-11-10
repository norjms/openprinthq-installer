#!/usr/bin/env bash
# V0-SCAF-06: secret scan over the full git history, not just the current tree.
source "$(dirname "$0")/lib.sh"

# The repository is mounted from the host, so its owner can differ from the user the scan runs as. Git
# then refuses it as of "dubious ownership", gitleaks scans no commits and still reports no leaks. Mark the
# mount safe, and fail outright if no commit was scanned, so the scan can never pass by scanning nothing.
# In a git worktree, .git is a file naming a folder in the main repository: mount that at its own path too.
extra=()
common="$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)"
case "$common" in "$ROOT"/*) ;; *) extra=(-v "$common:$common:ro") ;; esac
out="$(docker run --rm --user "$(id -u):$(id -g)" -v "$ROOT:/repo" "${extra[@]}" \
  -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/repo \
  "$GITLEAKS_IMAGE" git /repo --redact --no-banner --no-color --exit-code 1 2>&1)" || {
  echo "$out"
  exit 1
}
echo "$out"
scanned="$(echo "$out" | sed -n 's/.*INF \([0-9][0-9]*\) commits scanned.*/\1/p' | tail -1)"
if [ -z "$scanned" ] || [ "$scanned" -eq 0 ]; then
  echo "the secret scan scanned no commits, so it proves nothing"
  exit 1
fi

record "secret scan over full history" V0-SCAF-06
