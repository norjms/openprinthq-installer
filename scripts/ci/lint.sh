#!/usr/bin/env bash
# V0-SCAF-04: Python lint and format with ruff; frontend checked with svelte-check and prettier.
# V0-SCAF-07: no em dashes in any Markdown file or script.
source "$(dirname "$0")/lib.sh"

img="$(dev_image)"
in_dev -w /repo "$img" sh -c "ruff check backend tools && ruff format --check backend tools"
in_dev -w /repo "$img" python tools/check_em_dash.py /repo
docker run --rm -e HOME=/tmp -v "$ROOT/frontend:/app" -w /app "$PW_IMAGE" \
  sh -c "npm ci --no-audit --no-fund && npm run check && npm run format:check"

record "lint and format" V0-SCAF-04
record "em dash check" V0-SCAF-07
