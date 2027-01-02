#!/bin/sh
# inbox.sh <folder>: prints the totals of every expense file in the folder. Cron runs it every ten minutes, so
# it looks at the names itself first and starts Python only when there is something to do.
dir=$(cd "$1" && pwd) || exit 1
cd "$(dirname "$0")/.." || exit 1
for f in "$dir"/*.csv; do
  [ -f "$f" ] || continue
  python3 -c 'import sys; from tally.inbox import wanted; sys.exit(not wanted(sys.argv[1]))' "$f" || continue
  echo "== $(basename "$f")"
  python3 -m tally report "$f"
done
