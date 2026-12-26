#!/usr/bin/env bash
# The Ultron host, on a daemon of its own (its own ULTRON_HOME and socket) with a stand-in
# `claude` first on its PATH. A running Ultron is never touched. Needs an `ultron` binary:
# on PATH, or ULTRON_BIN=<path>; without one it says so and passes.
#
#   eval/selftest-ultron.sh   (eval/selftest.sh runs it as "ultron host (eval/selftest-ultron.sh)")
# `[ … ]; check "…" $?` reads the test's own status, and the single-quoted scripts
# expand in the shell they're written for, not this one.
# shellcheck disable=SC2016,SC2034,SC2030,SC2031
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
. "$(cd "$(dirname "$0")" && pwd)/selftest-lib.sh"
# A long send on a terminal session, against a fake `ultron` that logs each term send
# (and can fail the n-th): it runs with or without a real binary.
uf="$tmp/uf"; mkdir -p "$uf/bin"
printf '%s\n' '#!/bin/sh' \
  'case "$1 $2" in' \
  '  "term get") echo "{\"transport\":\"pty\"}" ;;' \
  '  "term send") c=$(( $(cat "$UF_LOG.n" 2>/dev/null || echo 0) + 1 )); echo "$c" > "$UF_LOG.n"' \
  '    [ "$c" = "${UF_FAIL_AT:-}" ] && exit 1' \
  '    ns=submit; for a in "$@"; do [ "$a" = --no-submit ] && ns=no-submit; done' \
  '    printf "%s|%s\n" "$ns" "$5" >> "$UF_LOG" ;;' \
  'esac' > "$uf/bin/ultron"
chmod +x "$uf/bin/ultron"
usend() { # <log> <text> [<fail at>]: ultron_send on session s_1, the libs sourced on their own
  rm -f "$1" "$1.n"
  PATH="$uf/bin:$PATH" UF_LOG=$1 UF_FAIL_AT=${3:-} bash -c '. "$1/hosts.sh"; . "$1/host-ultron.sh"
    have() { command -v "$1" >/dev/null 2>&1; }; ultron_send s_1 "$2"' _ "$tpl/handoffs/bin/lib" "$2"
}
long=$(i=1; while [ $i -le 30 ]; do printf '%s. réponse «%s» ✓ long enough to pass a paste threshold\n' $i $i; i=$((i + 1)); done)
wide=$(i=0; while [ $i -lt 200 ]; do printf 'é✓'; i=$((i + 1)); done)
usend "$uf/short" "Answers: 1. yes
2. no" && [ "$(cat "$uf/short")" = "submit|Answers: 1. yes 2. no" ]
check "ultron send (fake): a short message is one submitting term send, as before" $?
for m in long wide; do
  if [ "$m" = long ]; then msg=$long; else msg=$wide; fi
  usend "$uf/$m" "$msg"; rc=$?
  sed -n 's/^no-submit|//p' "$uf/$m" > "$uf/$m.pieces"
  [ "$rc" = 0 ] && [ "$(tr -d '\n' < "$uf/$m.pieces")" = "$(printf '%s' "$msg" | tr '\n' ' ')" ] \
    && [ "$(wc -l < "$uf/$m.pieces")" -gt 1 ] \
    && LC_ALL=C awk 'length($0) > 256 {bad = 1} END {exit bad}' "$uf/$m.pieces" \
    && [ "$(grep -c '^submit|' "$uf/$m")" = 1 ] && [ "$(tail -n 1 "$uf/$m")" = "submit|" ]
  check "ultron send (fake, $m): ordered --no-submit pieces of at most 256 bytes rejoin to the flattened text, then one empty submit" $?
done
while IFS= read -r p; do printf '%s' "$p" | iconv -f UTF-8 -t UTF-8 >/dev/null 2>&1 || exit 1; done < "$uf/wide.pieces"
check "ultron send (fake): multibyte text with no spaces is cut between characters" $?
usend "$uf/fail" "$long" 2 2>/dev/null; rc=$?
[ "$rc" = 74 ] && [ "$(wc -l < "$uf/fail")" -eq 1 ] && ! grep -q '^submit|' "$uf/fail"
check "ultron send (fake): a piece that fails mid-message stops it: 74, no submit, nothing resent" $?
n=$(wc -l < "$uf/long.pieces"); usend "$uf/sub" "$long" $((n + 1)) 2>/dev/null; rc=$?
[ "$rc" = 74 ] && ! grep -q '^submit|' "$uf/sub"
check "ultron send (fake): a submit that fails after every piece is 74" $?
usend "$uf/f1" "$long" 1 2>/dev/null; rc=$?; [ "$rc" = 1 ]
check "ultron send (fake): a first piece that fails is 1" $?
ub=${ULTRON_BIN:-$(command -v ultron 2>/dev/null)}
[ -n "$ub" ] && command -v jq >/dev/null 2>&1 || { echo "ultron host: live part skipped (no ultron binary: put it on PATH or set ULTRON_BIN; jq needed too)"; st_done; exit 0; }
  ux="$tmp/ux"; mkdir -p "$ux/home/bin" "$ux/shim" "$ux/repo"
  (
    cp "$ub" "$ux/home/bin/ultron"
    # shellcheck disable=SC2016
    printf '%s\n' '#!/bin/sh' 'm=""; p=""; while [ $# -gt 0 ]; do [ "$1" = --model ] && m=$2; p=$1; shift; done' \
      'echo "fake model=$m"; echo "prompt=$p"; while read -r l; do echo "got: $l"; done' > "$ux/shim/claude"
    chmod +x "$ux/shim/claude"
    export ULTRON_HOME="$ux/home" ULTRON_SOCKET="$ux/u.sock" PATH="$ux/home/bin:$ux/shim:$PATH"
    cd "$ux/repo" || exit 1
    git init -q && git commit -q --allow-empty -m init
    cp -R "$tpl/handoffs" . && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    rm -f handoffs/bin/jev.sh; printf '%s\n' 'JARVIS_PUSH=0' 'JARVIS_BATCH_SEC=0' >> handoffs/jarvis.conf
    printf '# u\nworker: claude\nmodel: claude-haiku-5-5\neffort: low\nstarted: <x>\n' > handoffs/briefs/2026-10-20-1200-uw.md
    git add -A && git commit -q -m setup
    ultron daemon run > "$ux/daemon.log" 2>&1 &
    for _ in $(seq 40); do ultron daemon status --json 2>/dev/null | grep -q '"pid"' && break; sleep 0.25; done
    ultron project add . --json >/dev/null
    J=$(ultron agent spawn --agent claude --role jarvis --transport pty --title jarvis --prompt "be jarvis" --json | jq -r .id)
    U() { env -u SUPERSET_WORKSPACE_ID -u SUPERSET_TERMINAL_ID -u TMUX -u TMUX_PANE ULTRON_SESSION_ID="$J" handoffs/bin/jarvis "$@"; }

    U start >/dev/null && grep -qx "Jarvis session: $J" handoffs/OPEN.md; check "start records the Ultron session" $?
    echo hi > note.txt
    U spawn handoffs/briefs/2026-10-20-1200-uw.md --attach note.txt >/dev/null
    W=$(grep -o 'term s_[0-9a-f]*' handoffs/OPEN.md | head -n 1 | cut -d' ' -f2)
    [ -n "$W" ] && [ "$(ultron term get "$W" --json | jq -r '.title + " " + .role')" = "uw worker" ]; check "spawn starts a worker session titled after the brief" $?
    sleep 1
    U read "$W" 20 | grep -q '^fake model=claude-haiku-5-5'; check "read shows the screen; the model reaches the agent" $?
    U read "$W" 40 | grep -q 'note.txt'; check "--attach hands the file over" $?
    U send "$W" "Answers: 1. yes
2. no" && sleep 1 && U read "$W" 5 | grep -q '^got: Answers: 1. yes 2. no *$'; check "send types one line and presses Enter" $?
    U send "$W" --keys "a,b,enter" && sleep 1 && U read "$W" 5 | grep -q '^got: ab *$'; check "send --keys presses keys" $?
    printf '# done\nstatus: done\nbrief: handoffs/briefs/2026-10-20-1200-uw.md\nagent: claude\n\n## Files\n- note.txt\n' > handoffs/hu.md
    U watch --once | grep -q 'woke Jarvis: handoff handoffs/hu.md' && sleep 1 && U read "$J" 5 | grep -q 'got: \[jarvis watch\] handoff'; check "the watcher wakes Jarvis's session" $?
    touch -t 202601010000 "$ux/old.jsonl"
    printf '{"transcript_path":"%s"}' "$ux/old.jsonl" > handoffs/.jarvis/session.json
    printf '# b\nstatus: blocked\nbrief: handoffs/briefs/x.md\n' > handoffs/hb.md
    U watch --once | grep -q 'cleared Jarvis' && ultron events --json 2>/dev/null | grep -q 'session.cleared'; check "after a long idle the watcher clears Jarvis with term clear" $?
    rm -f handoffs/hb.md
    U merge handoffs/hu.md --no-push | grep -q 'closed' && [ "$(ultron term get "$W" --json | jq -r .state)" = exited ]; check "merge closes the worker's session" $?
    ultron daemon stop --json >/dev/null 2>&1
  ) | tee "$tmp/ultron.out"
  n=$(grep -c '^  FAIL' "$tmp/ultron.out"); fails=$((fails + n))
st_done
exit # inside the group: bash never reads past it
}
