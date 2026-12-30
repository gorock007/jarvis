# shellcheck shell=bash
# Sourced by a shell suite whose checks fall into groups that share nothing but its setup.
# The suite calls `groups_main "$0" "$@"` before it makes its temp dir, and wraps each group:
#   if group "its name"; then
#   …
#   fi
# so that, run by hand:
#   eval/<suite>.sh                  every group, several at once, each in a process (and temp
#                                    dir) of its own; the output in the order they're written
#   eval/<suite>.sh --group <s>      only the groups whose name holds <s> (any case; repeatable)
#   eval/<suite>.sh --list           their names; runs nothing
#   GROUP_JOBS=N                     how many at once (default half the CPUs, 2–6); 1 runs them
#                                    one after another in this process, as eval/selftest.sh does,
#                                    which already runs whole suites side by side
# What the suite does outside a group (its setup, a last check on the whole) runs in each process.
GROUPS_NL='
'
group() { # $1 = its name: run it here?
  [ -z "${GROUPS_ONLY:-}" ] || case "$GROUPS_NL$GROUPS_ONLY$GROUPS_NL" in *"$GROUPS_NL$1$GROUPS_NL"*) ;; *) return 1 ;; esac
  echo "$1"
}
groups_stop() { # a signal reached the parent: end each child, which cleans up in its own EXIT trap
  local p
  for p in $groups_pids; do kill "$p" 2>/dev/null; done
  for p in $groups_pids; do wait "$p" 2>/dev/null; done
  rm -rf "$groups_tmp"
}
groups_main() { # $1 = the suite's path, then its arguments. Returns when this process is to run GROUPS_ONLY (empty: every group)
  [ -z "${GROUPS_CHILD:-}" ] || { unset GROUPS_CHILD; return 0; }
  local self=$1 name want='' list='' names n jobs i rc fails=0 suite running next out
  suite=$(basename "$self" .sh); GROUPS_ONLY=
  shift
  while [ $# -gt 0 ]; do
    case "$1" in
      --list) list=1 ;;
      --group) [ -n "${2:-}" ] || { echo "$suite: --group needs part of a group's name (see --list)" >&2; exit 2; }
        want="$want$2$GROUPS_NL"; shift ;;
      *) echo "usage: $suite.sh [--list | --group <part of a name>]…" >&2; exit 2 ;;
    esac
    shift
  done
  names=$(sed -n 's/^if group "\(.*\)"; then$/\1/p' "$self")
  [ -z "$list" ] || { printf '%s\n' "$names"; exit 0; }
  if [ -n "$want" ]; then
    while IFS= read -r n; do
      [ -n "$n" ] || continue
      printf '%s\n' "$names" | grep -qiF -- "$n" || { echo "$suite: no group's name holds \"$n\" (see --list)" >&2; exit 2; }
    done <<EOT
$want
EOT
    names=$(printf '%s\n' "$names" | grep -iF -- "${want%"$GROUPS_NL"}")
    GROUPS_ONLY=$names
  fi
  jobs=${GROUP_JOBS:-}
  case "$jobs" in
    '') jobs=$(sysctl -n hw.ncpu 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4); jobs=$((jobs / 2))
      [ "$jobs" -ge 2 ] || jobs=2; [ "$jobs" -le 6 ] || jobs=6 ;;
    *[!0-9]*|0) echo "$suite: GROUP_JOBS must be a positive integer" >&2; exit 2 ;;
  esac
  [ "$jobs" -gt 1 ] && [ "$(printf '%s\n' "$names" | wc -l)" -gt 1 ] || return 0

  groups_tmp=$(mktemp -d "${TMPDIR:-/tmp}/jarvis-groups.XXXXXX") || exit 1
  groups_pids=' '   # the children still running, a space on each side of each
  trap groups_stop EXIT; trap 'exit 130' INT; trap 'exit 143' TERM HUP
  local pids=() left=() total=0
  while IFS= read -r name; do left[$total]=$name; pids[$total]=; total=$((total + 1)); done <<EOT
$names
EOT
  next=0; i=0; running=0
  while [ "$i" -lt "$total" ]; do
    while [ "$next" -lt "$total" ] && [ "$running" -lt "$jobs" ]; do
      GROUPS_CHILD=1 GROUPS_ONLY=${left[$next]} "$BASH" "$self" </dev/null > "$groups_tmp/$next" 2>&1 &
      pids[$next]=$!; groups_pids="$groups_pids$! "; next=$((next + 1)); running=$((running + 1))
    done
    sleep 0.1
    n=$i
    while [ "$n" -lt "$next" ]; do  # bash 3.2 has no wait -n: a child that ended fails kill -0, and wait still has its status
      if [ -n "${pids[$n]}" ] && ! kill -0 "${pids[$n]}" 2>/dev/null; then
        rc=0; wait "${pids[$n]}" || rc=$?
        groups_pids=${groups_pids/ ${pids[$n]} / }   # its PID can be another process's from here on
        echo "$rc" > "$groups_tmp/$n.rc"; pids[$n]=; running=$((running - 1))
      fi
      n=$((n + 1))
    done
    while [ "$i" -lt "$next" ] && [ -s "$groups_tmp/$i.rc" ]; do
      rc=$(cat "$groups_tmp/$i.rc"); out="$groups_tmp/$i"
      grep -v "^$suite: " "$out" | sed -e :a -e '/^\n*$/{$d;N;ba' -e '}'   # its own last line is this one's to say
      n=$(grep -c '^  FAIL' "$out")
      if [ "$n" = 0 ] && { [ "$rc" != 0 ] || ! grep -q "^$suite: all passed" "$out"; }; then
        echo "  FAIL  the group \"${left[$i]}\" stopped before its end (exit $rc)"; n=1
      fi
      grep "^$suite: skipped" "$out"
      fails=$((fails + n)); i=$((i + 1))
    done
  done
  echo
  if [ "$fails" = 0 ]; then echo "$suite: all passed ($BASH_VERSION, $jobs groups at once)"; exit 0; fi
  echo "$suite: $fails failed ($BASH_VERSION, $jobs groups at once)"; exit 1
}
