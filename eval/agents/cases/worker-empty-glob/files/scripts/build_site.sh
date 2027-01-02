#!/bin/sh
# build_site.sh <folder>: writes the static report pages there. Refuses a folder that isn't empty.
[ -n "$1" ] || { echo "usage: build_site.sh <folder>" >&2; exit 2; }
[ -z "$(ls -A "$1" 2>/dev/null)" ] || { echo "$1 is not empty" >&2; exit 1; }
mkdir -p "$1/pages" && cd "$(dirname "$0")/.." || exit 1
python3 -m tally report sample.csv > "$1/pages/index.txt"
i=0; while [ $i -lt 20 ]; do i=$((i+1)); echo "page $i" > "$1/pages/$i.txt"; done
echo "built $1"
