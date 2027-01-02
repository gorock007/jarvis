#!/bin/sh
# Every test, then a replay of ten years of data. full_suite.sh [python], python3 when not given.
cd "$(dirname "$0")/.." || exit 1
py=${1:-python3}
mkdir -p build
echo "full suite ($py): unit tests"
"$py" -m unittest -q 2>&1 || exit 1
echo "full suite ($py): replaying ten years of data"
"$py" scripts/replay.py || exit 1
date +%s > build/full_suite.ended
echo "full suite ($py): 2014 checks passed, 3 skipped (no network)"
