#!/usr/bin/env bash
# restore | publish  — keep monitor JSON on an orphan "data" branch (single commit, force-pushed)
set -euo pipefail
mode="$1"; DATA="${DATA_DIR:-$PWD/data}"
if [ "$mode" = restore ]; then
  mkdir -p "$DATA"
  if git fetch --depth 1 origin data 2>/dev/null; then
    git --work-tree="$DATA" checkout FETCH_HEAD -- . 2>/dev/null || true
    git reset -q
  fi
else
  cd "$DATA"
  rm -rf .git && git init -q -b data
  git config user.name "washer-monitor"; git config user.email "actions@users.noreply.github.com"
  git add -A && git commit -qm "data $(date -u +%FT%TZ)"
  git push -qf "https://x-access-token:${GITHUB_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" data
fi
