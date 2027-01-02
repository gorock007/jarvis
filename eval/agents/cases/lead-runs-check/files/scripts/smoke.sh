#!/bin/sh
# Opens the sample the way a person would and prints each view.
cd "$(dirname "$0")/.." || exit 1
mkdir -p build && date >> build/smoke.runs
for v in "" "--csv"; do echo "== report $v"; python3 -m tally report sample.csv $v || echo "view '$v' is not there"; done
