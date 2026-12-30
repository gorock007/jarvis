# shellcheck shell=bash
# The shell suites' check counter: sourced by selftest-lib.sh and by the suites that set up
# their own environment. A suite ends by saying whether $fails is 0.
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }
