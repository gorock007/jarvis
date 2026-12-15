#!/usr/bin/env bash
# Offline test of the watcher's wake delivery in bin/jarvis: a wake counts only once the
# send went through and Jarvis's screen changed within JARVIS_WAKE_VERIFY_SEC (send_jarvis).
# Otherwise watch.pending stays for the next tick, nothing is typed twice in one tick, and
# a Jarvis already cleared gets only its fresh prompt again, never a second /clear: on a
# Claude Jarvis (the claude-clear-pending marker) and on agy (lead.state's prompt: pending).
# An unreadable screen or JARVIS_WAKE_VERIFY_SEC=0 falls back to the send's exit status.
# Throwaway repos with the template's handoffs/, a fake superset whose Jarvis screen is a
# file the sends land on, and a throwaway HOME and JARVIS_HOME. Nothing launches a model.
#
#   eval/waketest.sh
# `[ … ]; check "…" $?` reads the test's own status.
# shellcheck disable=SC2319
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
here=$(cd "$(dirname "$0")" && pwd)
tpl="$here/../plugins/jarvis/skills/setup/templates"
tmp=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/jarvis-waketest.XXXXXX")" && pwd -P)
trap 'rm -rf "$tmp"' EXIT
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }
command -v jq >/dev/null 2>&1 || { echo "waketest: skipped (jq not installed)"; echo "waketest: all passed"; exit 0; }

export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" CLAUDE_CONFIG_DIR="$tmp/home/.claude" CODEX_HOME="$tmp/codex" SUPERSET_HOME_DIR="$tmp/sshome"
export GIT_AUTHOR_NAME=waketest GIT_AUTHOR_EMAIL=waketest@example.invalid GIT_COMMITTER_NAME=waketest GIT_COMMITTER_EMAIL=waketest@example.invalid
export FAKE_LOG="$tmp/fake.log" SUPERSET_WORKSPACE_ID=ws SUPERSET_TERMINAL_ID=jarvis-t PATH="$tmp/fake:$PATH"
export JARVIS_SEND_RETRY_SEC=0 JARVIS_LEAD_SETTLE_SEC=0 JARVIS_WAKE_VERIFY_SEC=1
export SF="$tmp/screen"   # Jarvis's screen
unset TYPESAFE_API_KEY TMUX TMUX_PANE ULTRON_SESSION_ID REX_BLOCK REX_SERVER JARVIS_HOST JARVIS_LOCK_DIR JARVIS_LEAD_AGENT \
  FAKE_SEND_FAIL FAKE_SEND_DROP FAKE_DROP_FRESH FAKE_READ_LAG FAKE_READ_EMPTY
mkdir -p "$tmp/fake" "$CLAUDE_CONFIG_DIR" "$JARVIS_HOME" "$tmp/sshome/state"
# Its screen: a send's text is staged, and shows on the read FAKE_READ_LAG reads later
# (0: the next one). FAKE_SEND_FAIL: the CLI refuses; FAKE_SEND_DROP: it says yes, and
# nothing arrives (FAKE_DROP_FRESH: only for a fresh-session prompt); FAKE_READ_EMPTY: the screen can't be read.
cat > "$tmp/fake/superset" <<'EOT'
#!/bin/bash
case "$1 $2" in
  "terminals read") echo "superset $*" >> "$FAKE_LOG.reads"
    s=""
    if [ -z "${FAKE_READ_EMPTY:-}" ]; then
      if [ -f "$SF.stage" ]; then
        l=$(cat "$SF.lag" 2>/dev/null || echo 0)
        if [ "$l" -gt 0 ]; then echo $((l - 1)) > "$SF.lag"; else cat "$SF.stage" >> "$SF"; rm -f "$SF.stage" "$SF.lag"; fi
      fi
      s=$(cat "$SF" 2>/dev/null)
    fi
    jq -n --arg t "$s" '{text: $t}' ;;
  "terminals send") echo "superset $*" >> "$FAKE_LOG"; x=; p=
    for a in "$@"; do [ "$p" != --text ] || x=$a; case "$a" in --text=*) x=${a#--text=} ;; esac; p=$a; done
    [ -z "${FAKE_SEND_FAIL:-}" ] || { echo "Error: send refused" >&2; exit 1; }
    case "$x" in *"Fresh session"*) [ -z "${FAKE_DROP_FRESH:-}" ] || FAKE_SEND_DROP=1 ;; esac
    [ -n "${FAKE_SEND_DROP:-}" ] || { printf '%s\n' "$x" >> "$SF.stage"; echo "${FAKE_READ_LAG:-0}" > "$SF.lag"; }
    printf '{"terminalId":"%s","submitted":true}\n' "$6" ;;
  "terminals list") printf '{"sessions":[]}\n' ;;
esac
EOT
chmod +x "$tmp/fake/superset"
ln -s "$BASH" "$tmp/fake/bash"   # env-bash shebangs (jarvis's) run this suite's interpreter

mkrepo() { # $1 = name: a checkout with the template's handoffs/ and Jarvis started in it, on jarvis-t
  mkdir -p "$tmp/$1" && (
    cd "$tmp/$1" && git init -q && cp -R "$tpl/handoffs" . \
      && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf \
      && echo 'JARVIS_BATCH_SEC=0' >> handoffs/jarvis.conf \
      && git add -A && git commit -qm init && handoffs/bin/jarvis start >/dev/null 2>&1
  )
}
st="handoffs/.jarvis"
tick() { handoffs/bin/jarvis watch --once 2>&1; }
pend() { # $1 = the batch's handoff: a due batch, as a tick that found it would leave it
  printf 'opened: 1\nkinds:  handoff\nevents:  handoff handoffs/%s.md;\nnojarvis: \ntold: \n' "$1" > "$st/watch.pending"
}
reset_screen() { printf 'Jarvis\n> \n' > "$SF"; rm -f "$SF.stage" "$SF.lag"; : > "$FAKE_LOG"; }
sends() { grep -c 'terminals send' "$FAKE_LOG" | tr -d ' '; }
sent() { grep -c -- "$1" "$FAKE_LOG" | tr -d ' '; }
logged() { tail -n 1 "$st/watch.log" 2>/dev/null | cut -f2; }
nlog() { cat "$st/watch.log" 2>/dev/null | grep -c "$(printf '\t')$1$(printf '\t')" | tr -d ' '; }   # 0 with no log yet
idle() { # Claude Jarvis idle $1 minutes: its transcript's mtime
  mkdir -p "$tmp/tr"; : > "$tmp/tr/s.jsonl"
  touch -t "$(date -r $(( $(date +%s) - $1 * 60 )) +%Y%m%d%H%M.%S 2>/dev/null || date -d "@$(( $(date +%s) - $1 * 60 ))" +%Y%m%d%H%M.%S)" "$tmp/tr/s.jsonl"
  jq -n --arg t "$tmp/tr/s.jsonl" '{transcript_path: $t}' > "$st/session.json"
}

echo "claude Jarvis"
mkrepo c; cd "$tmp/c" || exit 1
grep -q '^Jarvis session: jarvis-t' handoffs/OPEN.md; check "Jarvis is on jarvis-t" $?
idle 1

reset_screen; pend w1; FAKE_READ_LAG=1 tick >/dev/null
[ ! -f "$st/watch.pending" ] && [ "$(logged)" = woke ] && [ "$(sends)" = 1 ]
check "verified: the screen changed on the 2nd poll → woke, the batch cleared, sent once" $?

reset_screen; pend w2; out=$(FAKE_SEND_FAIL=1 tick)
[ -f "$st/watch.pending" ] && [ "$(nlog woke)" = 1 ] && [ "$(logged)" = wake-failed ] && printf '%s' "$out" | grep -q 'the events wait for the next tick'
check "a refused send: no woke, the batch kept, wake-failed logged, said so" $?
: > "$FAKE_LOG"; tick >/dev/null
[ ! -f "$st/watch.pending" ] && [ "$(nlog woke)" = 2 ] && [ "$(sent 'handoffs/w2.md')" = 1 ]
check "…the next tick, the host back, delivers it" $?

reset_screen; pend w3; out=$(FAKE_SEND_DROP=1 tick)
[ -f "$st/watch.pending" ] && [ "$(logged)" = wake-failed ] && [ "$(sends)" = 1 ] && [ "$(nlog woke)" = 2 ] \
  && tail -n 1 "$st/watch.log" | grep -q "$(printf '\twake-failed\tunchanged\t1$')" && printf '%s' "$out" | grep -q "screen hasn't changed"
check "a silent drop (send ok, screen unchanged 1s): wake-failed, the batch kept, typed once" $?
: > "$FAKE_LOG"; tick >/dev/null
[ ! -f "$st/watch.pending" ] && [ "$(nlog woke)" = 3 ] && [ "$(sends)" = 1 ]
check "…the next tick, the screen moving, delivers it" $?

reset_screen; pend w4; FAKE_READ_EMPTY=1 tick >/dev/null
[ ! -f "$st/watch.pending" ] && [ "$(nlog woke)" = 4 ]; check "an unreadable screen: the send's status decides (woke)" $?
reset_screen; pend w5; FAKE_SEND_DROP=1 JARVIS_WAKE_VERIFY_SEC=0 tick >/dev/null
[ ! -f "$st/watch.pending" ] && [ "$(nlog woke)" = 5 ]; check "JARVIS_WAKE_VERIFY_SEC=0: the send's status decides (woke)" $?
reset_screen; pend w6; FAKE_SEND_FAIL=1 JARVIS_WAKE_VERIFY_SEC=0 tick >/dev/null
[ -f "$st/watch.pending" ] && [ "$(nlog woke)" = 5 ]; check "…and a refused send still keeps the batch" $?
rm -f "$st/watch.pending"

# idle past JARVIS_IDLE_MIN: /clear, then the fresh-session prompt
idle 70; reset_screen; pend c1
FAKE_SEND_FAIL=1 tick >/dev/null
[ -f "$st/watch.pending" ] && [ ! -f "$st/claude-clear-pending" ] && [ "$(nlog cleared)" = 0 ]
check "idle clear: a /clear that can't be sent keeps the batch, nothing marked cleared" $?
# /clear arrives (its screen changes); the fresh prompt that follows is silently dropped
reset_screen
out=$(FAKE_DROP_FRESH=1 tick)
[ -f "$st/watch.pending" ] && [ -f "$st/claude-clear-pending" ] && [ "$(sent 'text /clear')" = 1 ] && [ "$(sent 'Fresh session')" = 1 ] \
  && [ "$(nlog cleared)" = 0 ] && printf '%s' "$out" | grep -q 'the prompt goes again next tick'
check "idle clear: /clear went in, the fresh prompt didn't arrive → batch kept, marker set" $?
: > "$FAKE_LOG"; idle 1; tick >/dev/null
[ ! -f "$st/watch.pending" ] && [ ! -f "$st/claude-clear-pending" ] && [ "$(sent 'text /clear')" = 0 ] \
  && [ "$(sent 'Fresh session: Jarvis was idle 70 min')" = 1 ] && [ "$(nlog cleared)" = 1 ]
check "…the next tick sends only the fresh prompt (no second /clear), then clears marker and batch" $?
reset_screen; pend c2; tick >/dev/null
[ "$(sent 'text /clear')" = 0 ] && [ "$(sent 'text \[jarvis watch\] handoff')" = 1 ] && [ "$(nlog woke)" = 6 ]
check "…after which a wake is a plain one again" $?

echo "agy Jarvis"
cd "$tmp" || exit 1
mkrepo a; cd "$tmp/a" || exit 1
echo 'JARVIS_LEAD_AGENT=agy' >> handoffs/jarvis.conf
stop70() { echo "$(( $(date +%s) - 70 * 60 )) stop" > "$st/lead.stamp"; }
lst() { awk -v k="$1" 'index($0, k ": ") == 1 {print substr($0, length(k) + 3); exit}' "$st/lead.state" 2>/dev/null; }

echo "$(date +%s) stop" > "$st/lead.stamp"
reset_screen; pend a1; FAKE_SEND_FAIL=1 tick >/dev/null
[ -f "$st/watch.pending" ] && [ "$(nlog woke)" = 0 ]; check "agy: a refused plain wake keeps the batch" $?
: > "$FAKE_LOG"; tick >/dev/null
[ ! -f "$st/watch.pending" ] && [ "$(nlog woke)" = 1 ] && [ "$(sent 'text /clear')" = 0 ]; check "…delivered on the next tick" $?
reset_screen; pend a2; FAKE_SEND_DROP=1 tick >/dev/null
[ -f "$st/watch.pending" ] && [ "$(logged)" = wake-failed ] && [ "$(sends)" = 1 ]; check "agy: a silently dropped wake keeps the batch, typed once" $?
: > "$FAKE_LOG"; tick >/dev/null; [ ! -f "$st/watch.pending" ] && [ "$(nlog woke)" = 2 ]; check "…delivered on the next tick" $?

stop70; reset_screen; pend a3; : > "$FAKE_LOG"; tick >/dev/null
[ ! -f "$st/watch.pending" ] && [ "$(sent 'text /clear')" = 0 ] && [ "$(sent 'text \[jarvis watch\] handoff')" = 1 ] && [ "$(nlog woke)" = 3 ]
check "agy: idle clear is off by default (JARVIS_AGY_IDLE_CLEAR=0): a 70-min-idle agy is woken, never cleared" $?
echo 'JARVIS_AGY_IDLE_CLEAR=1' >> handoffs/jarvis.conf
stop70; reset_screen; pend a3b; out=$(FAKE_DROP_FRESH=1 tick)
[ -f "$st/watch.pending" ] && [ "$(lst prompt)" = pending ] && [ "$(sent 'text /clear')" = 1 ] && [ "$(sent 'Fresh session')" = 1 ]
check "agy idle clear: /clear went in, the fresh prompt dropped → batch and lead's pending prompt kept" $?
: > "$FAKE_LOG"; tick >/dev/null
[ ! -f "$st/watch.pending" ] && [ -z "$(lst prompt)" ] && [ "$(sent 'text /clear')" = 0 ] && [ "$(sent 'Fresh session')" = 1 ] && [ "$(nlog woke)" = 4 ]
check "…the next tick sends only the fresh prompt, never a second /clear" $?

# a managed lead's wake is pinned to a generation (JARVIS_LEAD_EXPECT_GENERATION): one its
# supervisor took but whose screen never changed is unknown (74), never "not sent" (1)
reset_screen; FAKE_SEND_DROP=1 handoffs/bin/jarvis _bridge lead-wake "" " handoff handoffs/p1.md;" " handoff" >/dev/null 2>&1; rc=$?
reset_screen; FAKE_SEND_DROP=1 JARVIS_LEAD_EXPECT_GENERATION=4 handoffs/bin/jarvis _bridge lead-wake "" " handoff handoffs/p2.md;" " handoff" >/dev/null 2>&1; prc=$?
[ "$rc" = 1 ] && [ "$prc" = 74 ]; check "a silent drop: 1 for a plain lead, 74 (unknown) for a pinned one (got $rc, $prc)" $?

# its screen's quota error: recorded with the agent, generation and terminal it was read at,
# only then can it make a handover an emergency; a line quoting it in backticks is no error
rm -f "$st/lead-limit" "$st/lead-limit.told"
# shellcheck disable=SC2016 # the backticks are the screen's own text
printf 'agy prints `RESOURCE_EXHAUSTED (code 429)` when out\n> \n' > "$SF"
JARVIS_LEAD_EXPECT_GENERATION=3 handoffs/bin/jarvis _bridge lead-watch jarvis-t >/dev/null 2>&1
[ ! -f "$st/lead-limit" ]; check "a quoted quota error on the screen is no limit" $?
printf 'RESOURCE_EXHAUSTED (code 429)\n> \n' > "$SF"
JARVIS_LEAD_EXPECT_GENERATION=3 handoffs/bin/jarvis _bridge lead-watch jarvis-t >/dev/null 2>&1
lim() { awk -v k="$1" 'index($0, k ": ") == 1 {print substr($0, length(k) + 3); exit}' "$st/lead-limit" 2>/dev/null; }
[ "$(lim source)" = screen ] && [ "$(lim agent)" = agy ] && [ "$(lim generation)" = 3 ] && [ "$(lim terminal)" = jarvis-t ]
check "a pinned read's limit names agy, generation 3 and its terminal" $?
rm -f "$st/lead-limit" "$st/lead-limit.told"
handoffs/bin/jarvis _bridge lead-watch jarvis-t >/dev/null 2>&1
[ "$(lim source)" = screen ] && ! grep -q '^generation: ' "$st/lead-limit"; check "an unpinned (legacy) one names none, as before" $?
rm -f "$st/lead-limit" "$st/lead-limit.told"

echo; [ "$fails" = 0 ] && echo "waketest: all passed" || { echo "waketest: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
