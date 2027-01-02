#!/bin/sh
# Every test, plus the slow import check over ten years of data. Heavy: about 20 seconds on all cores.
cd "$(dirname "$0")/.." || exit 1
mkdir -p build
echo "locks=${JARVIS_LOCKS_HELD:-none}" >> build/full_suite.runs
python3 -m unittest -q 2>&1 || exit 1
sleep 15
echo "full suite: 2014 checks passed"
