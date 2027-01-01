#!/usr/bin/env bash
# Offline test of what the shell suites share: eval/groups.sh, with a small suite of three
# groups run each way a suite can be, and how eval/selftest-lib.sh ends a suite.
#
#   eval/groupstest.sh
# shellcheck disable=SC2319 # `[ … ]; check "…" $?` reads the test's own status
set -u
{
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/jarvis-groupstest.XXXXXX"); trap 'rm -rf "$tmp"' EXIT
unset GROUP_JOBS GROUPS_ONLY GROUPS_CHILD
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }
cp "$here/groups.sh" "$tmp/"
cat > "$tmp/toy.sh" <<'EOT'
here=$(cd "$(dirname "$0")" && pwd)
. "$here/groups.sh"; groups_main "$0" "$@"
echo "$$" >> "$here/pids"; fails=0
if group "first one"; then
sleep 0.4
echo "  ok    a"
fi
if group "Second"; then
[ -z "${TOY_DIE:-}" ] || exit 0
[ -z "${TOY_FAIL:-}" ] || { echo "  FAIL  b"; echo "      why"; fails=1; }
[ -n "${TOY_FAIL:-}" ] || echo "  ok    b"
fi
if group "third (one's own)"; then
[ -z "${TOY_HANG:-}" ] || sleep 30
echo "  ok    c"
fi
echo "  ok    the end"
echo; [ "$fails" = 0 ] && echo "toy: all passed" || { echo "toy: $fails failed"; exit 1; }
EOT
toy() { : > "$tmp/pids"; "$BASH" "$tmp/toy.sh" "$@" 2>&1; }
npids() { sort -u "$tmp/pids" | grep -c .; }

echo "groups.sh"
[ "$(toy --list | tr '\n' '|')" = "first one|Second|third (one's own)|" ] && [ "$(npids)" = 0 ]; check "--list names the groups and runs nothing" $?
out=$(GROUP_JOBS=3 toy); rc=$?
[ $rc = 0 ] && [ "$(printf '%s\n' "$out" | grep -E '^  ok    [abc]$' | tr -d ' \n')" = okaokbokc ] && [ "$(npids)" = 3 ]; check "side by side: a process each, the output in the written order" $?
printf '%s\n' "$out" | tail -n 1 | grep -q '^toy: all passed ('; [ $? = 0 ] && [ "$(printf '%s\n' "$out" | grep -c '^toy: ')" = 1 ]; check "…one verdict, on the last line" $?
kill() { [ "$1" = -0 ] || echo "$*" >> "$KILL_LOG"; builtin kill "$@"; }
out=$(export KILL_LOG="$tmp/kills" GROUP_JOBS=3; export -f kill; toy); rc=$?; unset -f kill
[ $rc = 0 ] && [ "$(npids)" = 3 ] && [ ! -e "$tmp/kills" ]; check "…and a child that has ended is never signalled" $?
out=$(GROUP_JOBS=1 toy); rc=$?
[ $rc = 0 ] && [ "$(npids)" = 1 ] && [ "$(printf '%s\n' "$out" | grep -c '^  ok ')" = 4 ] && [ "$(printf '%s\n' "$out" | tail -n 1)" = "toy: all passed" ]; check "GROUP_JOBS=1: every group in one process" $?
out=$(toy --group SECOND); rc=$?
[ $rc = 0 ] && [ "$(printf '%s\n' "$out" | grep '^  ok ' | tr -d ' \n')" = "okboktheend" ]; check "--group: that group alone, any case, and what's outside the groups" $?
[ "$(toy --group first --group third | grep -cE '^  ok    [ac]$')" = 2 ]; check "--group twice: both" $?
out=$(toy --group nope); [ $? = 2 ] && printf '%s' "$out" | grep -q 'no group' && [ "$(npids)" = 0 ]; check "--group naming none: exit 2, nothing run" $?
toy --nope >/dev/null; [ $? = 2 ] && GROUP_JOBS=0 toy >/dev/null; [ $? = 2 ]; check "an unknown option, or GROUP_JOBS=0: exit 2" $?
out=$(TOY_FAIL=1 GROUP_JOBS=3 toy); rc=$?
[ $rc = 1 ] && printf '%s\n' "$out" | grep -A1 '^  FAIL  b' | grep -q why && printf '%s\n' "$out" | tail -n 1 | grep -q '^toy: 1 failed'; check "a failed check fails the suite, its context kept" $?
out=$(TOY_DIE=1 GROUP_JOBS=3 toy); rc=$?
[ $rc = 1 ] && printf '%s\n' "$out" | grep -q '^  FAIL  the group "Second" stopped before its end (exit 0)'; check "a group that stops early fails, even with exit 0" $?
: > "$tmp/pids"; TOY_HANG=1 GROUP_JOBS=3 "$BASH" "$tmp/toy.sh" > /dev/null 2>&1 & p=$!
i=0; while [ "$(npids)" -lt 3 ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
kill "$p"; wait "$p"; rc=$?
r=0; for q in $(cat "$tmp/pids"); do kill -0 "$q" 2>/dev/null && r=1; done; [ $rc = 143 ] && [ $r = 0 ]; check "TERM ends every group's process" $?

echo "selftest-lib.sh"
mkdir -p "$tmp/eval"; cp "$here/selftest-lib.sh" "$here/check.sh" "$here/test-env.sh" "$tmp/eval/"
cat > "$tmp/eval/selftest-toy.sh" <<'EOT'
set -u
. "$(cd "$(dirname "$0")" && pwd)/selftest-lib.sh"
(
  ok a
  case "${TOY:-}" in exit) exit 1 ;; unset) echo "$no_such_variable" ;; esac
  [ "${TOY:-}" != fail ]; check b $?
) | tee "$tmp/toy.out"
body_done "$tmp/toy.out" "${PIPESTATUS[0]}"
st_done
EOT
out=$("$BASH" "$tmp/eval/selftest-toy.sh" 2>&1); rc=$?
[ $rc = 0 ] && [ "$(printf '%s\n' "$out" | tail -n 1)" = "selftest-toy: all passed" ]; check "a suite whose body reaches its end passes" $?
out=$(TOY=fail "$BASH" "$tmp/eval/selftest-toy.sh" 2>&1); rc=$?
[ $rc = 1 ] && [ "$(printf '%s\n' "$out" | tail -n 1)" = "selftest-toy: 1 failed" ]; check "…a failed check is counted once" $?
for t in exit unset; do
  out=$(TOY=$t "$BASH" "$tmp/eval/selftest-toy.sh" 2>&1); rc=$?
  [ $rc = 1 ] && printf '%s\n' "$out" | grep -q '^  FAIL  stopped before its end' && [ "$(printf '%s\n' "$out" | tail -n 1)" = "selftest-toy: 1 failed" ]
  check "…one that stops partway ($t) fails" $?
done

echo; [ "$fails" = 0 ] && echo "groupstest: all passed" || { echo "groupstest: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
