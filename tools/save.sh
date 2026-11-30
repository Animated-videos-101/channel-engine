#!/usr/bin/env bash
# Commit what a job changed in the channel's private repo (./data) and push it, retrying through rebases.
# Usage: tools/save.sh "<commit message>" <paths...>   Fails the job if the push never lands (a lost publish log re-posts).
set -u
msg="$1"; shift
cd data
git add -A "$@" 2>/dev/null
git diff --cached --quiet && { echo "save: nothing to commit"; exit 0; }
git commit -q -m "$msg [skip ci]"
for i in 1 2 3 4 5; do
  git rebase --abort 2>/dev/null || true
  git pull --rebase -q && git push -q && { echo "save: pushed"; exit 0; }
  sleep $((i * 4))
done
echo "::error::could not push to the channel repo"; exit 1
