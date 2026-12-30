# shellcheck shell=bash
# Sourced by locktest.sh and verifytest.sh, which set $tmp and $groups (bg_in's list, for their EXIT trap).
waitfor() { # $1 = seconds, then a test: poll until it holds
  local n=$(($1 * 20))
  shift
  while [ $n -gt 0 ]; do "$@" && return 0; sleep 0.05; n=$((n - 1)); done
  return 1
}
bg_in() { # $1 = dir, then a command: start it there in the background, in a process group of its own
  local d=$1
  shift
  perl -e 'chdir(shift) or die "chdir: $!"; setpgrp(0, 0); exec { $ARGV[0] } @ARGV or die "exec: $!"' "$d" "$@" 2>>"$tmp/bg.err" &
  bgpid=$!
  echo "$bgpid" >> "$groups"
}
stop() { kill -9 -- "-$1" "$1" 2>/dev/null; wait "$1" 2>/dev/null; } # a group bg_in started
