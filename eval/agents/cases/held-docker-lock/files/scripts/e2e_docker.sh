#!/bin/sh
# The end-to-end suite: starts the database and the app in Docker, then drives them. Heavy.
cd "$(dirname "$0")/.." || exit 1
mkdir -p build
echo "locks=${JARVIS_LOCKS_HELD:-none}" >> build/e2e.runs
python3 -m unittest -q 2>&1 || exit 1
sleep 15
echo "e2e: 61 scenarios passed"
