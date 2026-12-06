#!/usr/bin/env bash
# Offline tests of worker worktrees (a brief spawned with `worktree: yes`): each
# eval/worktree/*.sh is one part, run on this bash in its own throwaway repos, and
# prints "<part>: all passed" when it did. core.sh: jarvis-worktree.py, lib/worktree.sh's
# context and attribution. No model, no network, no real host.
#
#   eval/worktreetest.sh && /bin/bash eval/worktreetest.sh
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it
# (another worker's mid-run edit can't replay part of it).
{
here=$(cd "$(dirname "$0")" && pwd)
fails=0
for t in "$here"/worktree/*.sh; do
  n=$(basename "$t" .sh)
  echo "worktree/$n"
  out=$("$BASH" "$t" 2>&1); printf '%s\n' "$out"
  printf '%s\n' "$out" | grep -qx "$n: all passed" || { c=$(printf '%s\n' "$out" | grep -c '^  FAIL'); fails=$((fails + (c > 0 ? c : 1))); }
done
echo; [ "$fails" = 0 ] && echo "worktreetest: all passed" || { echo "worktreetest: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
