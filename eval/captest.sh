#!/usr/bin/env bash
# Offline test of the machine-wide Claude caps and the usage band in bin/jarvis: every
# active Claude session on the machine counts (busy or recently updated; idle, dead,
# reused-PID and sdk-* ones don't, unless the headless host registered one in its cap
# index), per checkout and Opus caps, the spawn lease (two
# repos racing for the last slot), pending spawns, the band failing closed (no reading,
# stale), the burn rate, band-lowered caps and --force. Two throwaway repos with the
# template's handoffs/, a fake superset, fake session records for `sleep` processes this
# test starts, and a throwaway HOME, JARVIS_HOME and CLAUDE_CONFIG_DIR: ~/.jarvis and
# ~/.claude are never touched. Nothing launches a model, and nothing here is signalled
# until the test checks at the end that every fake session process is still alive.
#
#   eval/captest.sh
# `[ … ]; check "…" $?` reads the test's own status.
# shellcheck disable=SC2319,SC2012,SC2013
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
here=$(cd "$(dirname "$0")" && pwd)
. "$here/groups.sh"; groups_main "$0" "$@"
tpl="$here/../plugins/jarvis/skills/setup/templates"
tmp=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/jarvis-captest.XXXXXX")" && pwd -P)
procs="$tmp/procs"
trap 'for p in $(cat "$procs" 2>/dev/null); do kill "$p" 2>/dev/null; done; rm -rf "$tmp" 2>/dev/null || { sleep 1; rm -rf "$tmp"; }' EXIT  # again: a status's background job may still be writing there
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }
command -v jq >/dev/null 2>&1 || { echo "captest: skipped (jq not installed)"; echo "captest: all passed"; exit 0; }

export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" CLAUDE_CONFIG_DIR="$tmp/home/.claude" CODEX_HOME="$tmp/codex" SUPERSET_HOME_DIR="$tmp/sshome"
export GIT_AUTHOR_NAME=captest GIT_AUTHOR_EMAIL=captest@example.invalid GIT_COMMITTER_NAME=captest GIT_COMMITTER_EMAIL=captest@example.invalid
export FAKE_LOG="$tmp/fake.log" SUPERSET_WORKSPACE_ID=ws SUPERSET_TERMINAL_ID=jarvis-t PATH="$tmp/fake:$PATH"
unset TYPESAFE_API_KEY TMUX TMUX_PANE ULTRON_SESSION_ID REX_BLOCK JARVIS_HOST JARVIS_LOCK_DIR ANTHROPIC_MODEL ANTHROPIC_DEFAULT_OPUS_MODEL \
  ANTHROPIC_DEFAULT_SONNET_MODEL ANTHROPIC_DEFAULT_HAIKU_MODEL ANTHROPIC_SMALL_FAST_MODEL CLAUDE_CODE_SUBAGENT_MODEL
mkdir -p "$tmp/fake" "$CLAUDE_CONFIG_DIR/sessions" "$JARVIS_HOME" "$tmp/sshome/state" "$tmp/agy"
# A fake agy, off PATH, so nothing here ever runs the host's agy; status and band refresh
# it in the background only where a test asks. It is an agy older than 1.5.22: `usage
# --json` fails, so each refresh falls back to `agy -p /quota`.
export JARVIS_AGY_BIN="$tmp/agy/agy" JARVIS_AGY_QUOTA_REFRESH_MIN=0
cat > "$JARVIS_AGY_BIN" <<'EOT'
#!/bin/sh
echo "agy $*" >> "${JARVIS_AGY_BIN%/agy}/calls"
[ "$1" = usage ] && { echo "error: unknown command usage" >&2; exit 2; }
cat "${JARVIS_AGY_BIN%/agy}/out" 2>/dev/null
EOT
chmod +x "$JARVIS_AGY_BIN"
cat > "$tmp/fake/superset" <<'EOT'
#!/bin/bash
echo "superset $*" >> "$FAKE_LOG"
case "$1 $2" in
  "agents create") [ -z "${FAKE_FAIL:-}" ] || exit 1
    n=$(( $(cat "$FAKE_LOG.n" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE_LOG.n"
    printf '{"kind":"terminal","sessionId":"term-%s"}\n' "$n" ;;
  "terminals list") printf '{"sessions":[]}\n' ;;
  "terminals create") n=$(( $(cat "$FAKE_LOG.n" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE_LOG.n"   # agy's launch script
    printf '{"terminalId":"term-%s"}\n' "$n" ;;
esac
EOT
chmod +x "$tmp/fake/superset"

# the caps every section but the last opts into (by default each is unlimited)
CAPS='JARVIS_MAX_CLAUDE=3 JARVIS_MAX_CLAUDE_GLOBAL=4 JARVIS_MAX_OPUS=2 JARVIS_AMBER_GLOBAL=3 JARVIS_AMBER_OPUS=2 JARVIS_RED_GLOBAL=2 JARVIS_RED_OPUS=0'
mkrepo() { # $1 = name, $2 = uncapped to keep the defaults: a checkout with the template's handoffs/ and Jarvis started in it
  mkdir -p "$tmp/$1" && (
    cd "$tmp/$1" && git init -q && cp -R "$tpl/handoffs" . \
      && sed -e 's/{{MAX_CLAUDE}}/unlimited/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf \
      && { [ "${2:-}" = uncapped ] || printf '%s\n' $CAPS >> handoffs/jarvis.conf; } \
      && echo 'JARVIS_BUDGET_ATTEMPTS=100' >> handoffs/jarvis.conf \
      && git add -A && git commit -qm init && handoffs/bin/jarvis start >/dev/null 2>&1
  )
}
mk() { # $1 repo, $2 brief name, $3 worker, $4 model
  printf '# %s\nworker: %s\nmodel: %s\neffort: high\n\n## Goal\nx\n' "$2" "$3" "$4" > "$tmp/$1/handoffs/briefs/$2.md"
}
J() { local r=$1; shift; (cd "$tmp/$r" && handoffs/bin/jarvis "$@"); }
spawn() { local r=$1 b=$2; shift 2; J "$r" spawn "handoffs/briefs/$b.md" "$@"; }

# sess <cwd> <status> <updated, seconds ago> [model|-] [entrypoint] [procStart] [started, seconds ago] → its pid
# A `sleep` this test starts stands in for the claude process; its session record is
# written as Claude Code writes them, and a transcript names its model unless it's -.
sess() {
  local p st n
  sleep 900 >/dev/null 2>&1 &
  p=$!; echo "$p" >> "$procs"; disown "$p" 2>/dev/null   # stopped by the EXIT trap, without a job notice
  st=${6:-$(TZ=UTC LC_ALL=C ps -o lstart= -p "$p" | tr -s ' ' | sed 's/ $//')}
  n=$(date +%s)
  mkdir -p "$1"
  printf '{"pid":%s,"sessionId":"s%s","cwd":"%s","procStart":"%s","status":"%s","updatedAt":%s000,"statusUpdatedAt":%s000,"startedAt":%s000,"entrypoint":"%s","kind":"interactive","version":"2.1.311"}\n' \
    "$p" "$p" "$1" "$st" "$2" $((n - $3)) $((n - $3)) $((n - ${7:-0})) "${5:-cli}" > "$CLAUDE_CONFIG_DIR/sessions/$p.json"
  if [ "${4:--}" != - ]; then
    mkdir -p "$CLAUDE_CONFIG_DIR/projects/$(printf '%s' "$1" | sed 's#[^A-Za-z0-9]#-#g')"
    printf '{"type":"assistant","message":{"model":"%s","role":"assistant","content":[{"type":"tool_use","input":{"model":"haiku"}}]}}\n' "$4" \
      > "$CLAUDE_CONFIG_DIR/projects/$(printf '%s' "$1" | sed 's#[^A-Za-z0-9]#-#g')/s$p.jsonl"
  fi
  echo "$p"
}
reset() { # no session records, no pending spawns, no running workers in either repo
  rm -f "$CLAUDE_CONFIG_DIR"/sessions/*.json; rm -rf "$JARVIS_HOME/spawning" "$JARVIS_HOME/headless-active"
  for r in A B C; do sed -i.bak '/ · term /d' "$tmp/$r/handoffs/OPEN.md" && rm -f "$tmp/$r/handoffs/OPEN.md.bak"; done
}
reading() { # $1 5h %, $2 resets in (s), $3 age (s): the machine-wide reading
  # the weekly reset is well past a whole day: exactly 24h away reads "1d0h", then "23h59m" a second later
  local n; n=$(date +%s)
  printf '{"five_hour":{"used_percentage":%s,"resets_at":%s},"seven_day":{"used_percentage":10,"resets_at":%s},"ts":%s}\n' \
    "$1" $((n + $2)) $((n + 86400 + 1800)) $((n - $3)) > "$JARVIS_HOME/usage.json"
}
green() { rm -f "$JARVIS_HOME/usage.hist"; reading 10 7200 0; }

mkrepo A; mkrepo B; mkrepo C uncapped
for r in A B C; do mk $r son claude sonnet; mk $r opus claude claude-opus-5-5; mk $r cx codex gpt-5.6-sol; mk $r fab claude fable; done
for i in 1 2 3 4 5 6; do mk C "op$i" claude claude-opus-5-5; done
mkdir -p "$tmp/A/sub"

if group "machine-wide cap"; then
green
for i in 1 2 3 4; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
out=$(spawn A son 2>&1); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | grep -q 'Claude cap reached: machine-wide, 4 of 4'; check "4 active sessions in other projects → refused (Jarvis here not counted)" $?
printf '%s' "$out" | grep -q "pid [0-9]* · $tmp/o1 · sonnet · busy" && printf '%s' "$out" | grep -q 'Options: queue it under To-do' \
  && printf '%s' "$out" | grep -q 'close one of your own idle sessions'; check "…naming the sessions (pid, project, model) and the options" $?
[ ! -d "$JARVIS_HOME/spawning" ] || [ -z "$(ls "$JARVIS_HOME/spawning")" ]; check "…and leaves no pending entry" $?
out=$(spawn A cx 2>&1); check "a Codex worker isn't held by the Claude caps" $?
reset
for i in 1 2; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
sess "$tmp/o3" busy 5 claude-sonnet-5-5 >/dev/null
spawn A son >/dev/null 2>&1; check "3 elsewhere + Jarvis here → spawned (4th slot)" $?
fi

if group "what counts"; then
green; reset
for i in 1 2 3 4 5; do sess "$tmp/o$i" idle 10800 claude-sonnet-5-5 >/dev/null; done
spawn A son >/dev/null 2>&1; check "sessions idle for hours don't count" $?
reset
for i in 1 2 3 4 5; do sess "$tmp/o$i" idle 10800 claude-sonnet-5-5 >/dev/null; done
for i in 6 7 8 9; do sess "$tmp/o$i" busy 10800 claude-sonnet-5-5 >/dev/null; done
spawn A son >/dev/null 2>&1; [ $? = 1 ]; check "a busy one does, however long ago it was updated (4 busy)" $?
reset
for i in 1 2 3 4; do sess "$tmp/o$i" idle 120 claude-sonnet-5-5 >/dev/null; done
spawn A son >/dev/null 2>&1; [ $? = 1 ]; check "an idle one updated 2 min ago counts (recent)" $?
reset
true & dead=$!; wait "$dead"
printf '{"pid":%s,"sessionId":"sdead","cwd":"%s/o1","procStart":"Thu Jan  1 00:00:00 2026","status":"busy","updatedAt":%s000,"entrypoint":"cli"}\n' \
  "$dead" "$tmp" "$(date +%s)" > "$CLAUDE_CONFIG_DIR/sessions/$dead.json"
reused=$(sess "$tmp/o2" busy 5 claude-sonnet-5-5 cli "Thu Jan  1 00:00:00 2026")
for i in 3 4 5; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
out=$(J B sessions)
! printf '%s' "$out" | grep -q "^  $dead " && ! printf '%s' "$out" | grep -q "^  $reused "; check "a dead PID and a reused one (procStart differs) aren't listed" $?
spawn A son >/dev/null 2>&1; check "…and don't count (3 real → spawned)" $?
reset
for i in 1 2 3 4; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 sdk-py >/dev/null; done
sess "$tmp/o5" busy 5 claude-sonnet-5-5 sdk-ts >/dev/null
spawn A son >/dev/null 2>&1; check "sdk-* sessions (hooks, print runs) are ignored" $?
fi

if group "per checkout and Opus"; then
green; reset
sess "$tmp/A" busy 5 claude-sonnet-5-5 >/dev/null; sess "$tmp/A" busy 5 claude-sonnet-5-5 >/dev/null
sess "$tmp/A/sub" busy 5 claude-sonnet-5-5 >/dev/null
out=$(spawn A son 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'Claude cap reached: this checkout, 3 of 3'; check "3 active sessions in this checkout (one in a subfolder) → refused (per checkout)" $?
sess "$tmp/o1" busy 5 claude-sonnet-5-5 >/dev/null
out=$(spawn B son 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'machine-wide, 4 of 4'; check "…and the other repo counts them machine-wide (3 + 1 elsewhere = 4 → refused)" $?
reset
sess "$tmp/o1" busy 5 claude-opus-5-5 >/dev/null; unk=$(sess "$tmp/o2" busy 5 -)
out=$(spawn A opus 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'Claude cap reached: Opus, 2 of 2'; check "Opus 2: one opus + one whose model can't be told → refused" $?
printf '%s' "$out" | grep -q "pid $unk · .* · unknown · busy" && printf '%s' "$out" | grep -q 'model: sonnet'; check "…the unknown one named, and sonnet offered" $?
spawn A son >/dev/null 2>&1; check "…a Sonnet worker still spawns" $?
reset
sess "$tmp/o1" busy 5 '<synthetic>' >/dev/null
J B sessions | grep -q ' busy    unknown '; check "a transcript whose last model is <synthetic> reads unknown" $?
fi

if group "race and pending spawns"; then
green; reset
for i in 1 2 3; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
(spawn A son > "$tmp/ra" 2>&1; echo $? > "$tmp/ra.rc") & pa=$!
(spawn B son > "$tmp/rb" 2>&1; echo $? > "$tmp/rb.rc") & pb=$!
wait "$pa" "$pb"
[ "$(cat "$tmp/ra.rc")$(cat "$tmp/rb.rc")" = 01 ] || [ "$(cat "$tmp/ra.rc")$(cat "$tmp/rb.rc")" = 10 ]; check "two repos racing for the last slot: exactly one spawns" $?
cat "$tmp/ra" "$tmp/rb" | grep -q 'pending spawn son\.'; check "…the other is refused by the winner's pending spawn" $?
reset
for i in 1 2 3; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
spawn A son >/dev/null 2>&1
J B sessions | grep -q "^  -       pending sonnet  $tmp/A  son\."; check "a spawn counts as pending, machine-wide" $?
spawn B son >/dev/null 2>&1; [ $? = 1 ]; check "…and holds its slot (B refused)" $?
pf=$(ls "$JARVIS_HOME"/spawning/* | head -n 1)
grep -q '^run: term-' "$pf"; check "…the entry records the run once launched" $?
sed -i.bak "s/^epoch: .*/epoch: $(( $(date +%s) - 200 ))/" "$pf" && rm -f "$pf.bak"
sed -i.bak '/ · term /d' "$tmp/A/handoffs/OPEN.md" && rm -f "$tmp/A/handoffs/OPEN.md.bak"
! J B sessions | grep -q pending && spawn B son >/dev/null 2>&1; check "…until 180 s pass" $?
reset
for i in 1 2; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
spawn A son >/dev/null 2>&1
sess "$tmp/A" busy 1 claude-sonnet-5-5 >/dev/null
out=$(J B sessions); ! printf '%s' "$out" | grep -q pending && [ "$(printf '%s\n' "$out" | grep -c "  $tmp/A  ")" = 1 ]; check "…or until the new session's record appears (counted once)" $?
reset
spawn A son >/dev/null 2>&1
run=$(sed -n 's/^run: //p' "$JARVIS_HOME"/spawning/*)
sed -i.bak 's/^state: running/state: merged/' "$tmp/A/handoffs/.jarvis/runs/$run" && rm -f "$tmp/A/handoffs/.jarvis/runs/$run.bak"
! J B sessions | grep -q pending; check "…or until its run has ended" $?
reset
FAKE_FAIL=1 spawn A son >/dev/null 2>&1; [ $? = 1 ] && [ -z "$(ls "$JARVIS_HOME/spawning" 2>/dev/null)" ]; check "a launch that fails gives its slot back" $?
fi

if group "Jarvis's own sessions"; then
green; reset
jp=$(sess "$tmp/A" idle 10800 claude-opus-5-5)
mkdir -p "$tmp/A/handoffs/.jarvis/sessions" && echo "s$jp" > "$tmp/A/handoffs/.jarvis/sessions/jarvis-t"
spawn A son >/dev/null 2>&1
wt=$(sed -n 's/.*terminal: //p' "$tmp/A/handoffs/briefs/son.md")
wp=$(sess "$tmp/A" idle 10800 -); echo "s$wp" > "$tmp/A/handoffs/.jarvis/sessions/$wt"
out=$(J A sessions)
printf '%s' "$out" | grep -q "^  $jp  *jarvis  opus " && printf '%s' "$out" | grep -q "^  $wp  *jarvis  sonnet "; check "Jarvis and its running worker count while idle, the worker on its registry model" $?
! J B sessions | grep -q "^  $jp "; check "…but another repo's idle Jarvis doesn't count there" $?

echo "the machine-wide and Opus caps count workers, not Jarvis"
jt() { echo "s$2" > "$tmp/$1/handoffs/.jarvis/sessions/jarvis-t"; } # $1 repo, $2 pid: that repo's Jarvis session
js() { sess "$tmp/$1" busy 5 claude-opus-5-5 cli "" 3600; } # a Jarvis on Opus, started an hour ago (not a new worker's)
mkdir -p "$tmp/B/handoffs/.jarvis/sessions"; mk A opus2 claude claude-opus-5-5; mk A opus3 claude claude-opus-5-5
reset; jp=$(js A); jt A "$jp"
echo 'JARVIS_MAX_CLAUDE=10' >> "$tmp/A/handoffs/jarvis.conf"  # isolate the Opus cap from the per-checkout one
spawn A opus >/dev/null 2>&1 && spawn A opus2 >/dev/null 2>&1; check "this checkout's Jarvis on Opus (busy) + 1 Opus worker → a 2nd Opus worker spawns" $?
out=$(spawn A opus3 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'Claude cap reached: Opus, 2 of 2' && ! printf '%s' "$out" | grep -q "pid $jp "
check "…a 3rd is refused, Jarvis not named among the holders" $?
sed -i.bak '$d' "$tmp/A/handoffs/jarvis.conf" && rm -f "$tmp/A/handoffs/jarvis.conf.bak"
reset; jt B "$(js B)"; sess "$tmp/o1" busy 5 claude-opus-5-5 >/dev/null
spawn A opus >/dev/null 2>&1; check "another repo's Jarvis on Opus (its sessions file) doesn't count toward Opus" $?
reset; rm -f "$tmp/B/handoffs/.jarvis/sessions/jarvis-t"; bj=$(js B)
jq -n --arg s "s$bj" '{terminal: "jarvis-t", session_id: $s}' > "$tmp/B/handoffs/.jarvis/session.json"
sess "$tmp/o1" busy 5 claude-opus-5-5 >/dev/null
spawn A opus >/dev/null 2>&1; check "…nor one named by its session.json" $?
rm -f "$tmp/B/handoffs/.jarvis/session.json"
reset; jt B 0; sess "$tmp/B" busy 5 claude-opus-5-5 >/dev/null; sess "$tmp/o1" busy 5 claude-opus-5-5 >/dev/null
out=$(spawn A opus 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'Opus, 2 of 2'; check "a non-Jarvis Opus session in another Jarvis repo (the user's own) still counts" $?
reset; jt A "$(js A)"; sess "$tmp/A" busy 5 claude-sonnet-5-5 >/dev/null; sess "$tmp/A" busy 5 claude-sonnet-5-5 >/dev/null
out=$(spawn A son 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'this checkout, 3 of 3'; check "Jarvis's Opus session still counts per checkout" $?
reset; rm -f "$tmp/A/handoffs/.jarvis/sessions/jarvis-t"; jt B "$(js B)"
for i in 1 2; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
spawn A son >/dev/null 2>&1; check "…but no repo's Jarvis counts machine-wide (2 others + 2 Jarvis → spawned)" $?
reset; jp=$(js A); jt A "$jp"; for i in 1 2 3 4; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
out=$(spawn A son 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'machine-wide, 4 of 4' && ! printf '%s' "$out" | grep -q "pid $jp "
check "this checkout's Jarvis + 4 non-Jarvis sessions elsewhere → refused, Jarvis not named" $?
reset; jt A "$(js A)"; jt B "$(js B)"; for i in 1 2 3; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
spawn A son >/dev/null 2>&1; check "3 others + Jarvis here + another repo's Jarvis → a 4th is allowed" $?
reset; jt A "$(js A)"; sess "$tmp/o1" busy 5 claude-opus-5-5 >/dev/null
J A status | grep -q '^claude sessions: 1 of 4 machine-wide (1 of 3 here · opus 1 of 2)$'; check "status shows 1 machine-wide and opus 1 of 2, without Jarvis" $?
reset; reading 80 7200 0; jt A "$(js A)"
out=$(spawn A opus 2>&1); [ $? = 1 ]; check "red: Opus cap 0 still refuses a new Opus worker with only Jarvis on Opus" $?
green; reset; rm -f "$tmp/A/handoffs/.jarvis/sessions/jarvis-t" "$tmp/B/handoffs/.jarvis/sessions/jarvis-t"
fi

if group "usage band"; then
green
reset; rm -f "$JARVIS_HOME/usage.json" "$JARVIS_HOME/usage.hist"
J A band | grep -q '^amber unknown band, treated as amber: no statusline reading'; check "no reading → amber, saying why" $?
reading 10 7200 2400
J A band | grep -q '^amber stale reading (40 min old), treated as amber'; check "a 40-min-old reading, window not reset → amber (stale)" $?
reading 10 -600 3600
J A band | grep -q '^green the 5-hour window has reset'; check "window reset since a 1 h old reading → green" $?
reading 10 -600 21600
J A band | grep -q '^amber unknown band'; check "…but a 6 h old one → amber (unknown)" $?
printf '{"five_hour":{"used_percentage":10,"resets_at":%s}}\n' $(( $(date +%s) + 3600 )) > "$JARVIS_HOME/usage.json"
J A band | grep -q '^amber unknown band'; check "a reading without a time → amber" $?
rm -f "$JARVIS_HOME/usage.json"; mkdir -p "$tmp/A/handoffs/.jarvis"
printf '{"five_hour":{"used_percentage":10,"resets_at":%s},"ts":%s}\n' $(( $(date +%s) + 7200 )) "$(date +%s)" > "$tmp/A/handoffs/.jarvis/usage.json"
J A band | grep -q '^green'; check "no machine-wide reading → the repo's own" $?
rm -f "$tmp/A/handoffs/.jarvis/usage.json"
n=$(date +%s)
echo "{\"model\":{},\"rate_limits\":{\"five_hour\":{\"used_percentage\":20,\"resets_at\":$((n + 7200))}}}" | JARVIS_STATUSLINE_CMD='cat >/dev/null' J A statusline
echo "{\"model\":{},\"rate_limits\":{\"five_hour\":{\"used_percentage\":21,\"resets_at\":$((n + 7200))}}}" | JARVIS_STATUSLINE_CMD='cat >/dev/null' J B statusline
jq -e '.five_hour.used_percentage == 21' "$JARVIS_HOME/usage.json" >/dev/null && [ -s "$tmp/A/handoffs/.jarvis/usage.json" ]; check "statusline writes the machine-wide reading (and the repo's copy)" $?
[ "$(wc -l < "$JARVIS_HOME/usage.hist" | tr -d ' ')" = 1 ] && grep -q "^[0-9]* 20 - $((n + 7200))\$" "$JARVIS_HOME/usage.hist"; check "…and one history line a minute at most" $?
awk -v n="$n" 'BEGIN { for (i = 600; i > 0; i--) print n - i * 70, 5, 1, n + 7200 }' > "$JARVIS_HOME/usage.hist"
echo "{\"model\":{},\"rate_limits\":{\"five_hour\":{\"used_percentage\":21,\"resets_at\":$((n + 7200))}}}" | JARVIS_STATUSLINE_CMD='cat >/dev/null' J A statusline
[ "$(wc -l < "$JARVIS_HOME/usage.hist" | tr -d ' ')" = 500 ] && tail -n 1 "$JARVIS_HOME/usage.hist" | grep -q ' 21 '; check "…keeping the last 500" $?
fi

if group "burn rate"; then
green
hist() { n=$(date +%s); printf '%s %s 10 %s\n' "$@" > "$JARVIS_HOME/usage.hist"; }
n=$(date +%s); reading 20 10800 0; hist $((n - 1500)) 20 $((n + 10800)) $((n - 600)) 20 $((n + 10800))
J A band | grep -q '^green .*burning 0 pts/20 min'; check "a flat history → green" $?
reading 38 10800 0; hist $((n - 1260)) 20 $((n + 10800))
J A band | grep -q '^amber .*burning 17 pts/20 min'; check "a burst (18 points in 21 min) → amber" $?
reading 60 10800 0; hist $((n - 1200)) 30 $((n + 10800))
J A band | grep -q '^red .*burning 30 pts/20 min (100% in 26 min)'; check "a bigger one at 60% → red (100% within 30 min)" $?
reading 30 10800 0; hist $((n - 1200)) 22 $((n + 10800))
J A band | grep -q '^amber .*burning 8 pts/20 min (100% in 175 min)'; check "a slow burn that empties the window before it resets → amber" $?
reading 60 10800 0; hist $((n - 1200)) 30 $((n - 7200))
J A band | grep -q '^amber' && ! J A band | grep -q burning; check "history from an earlier window is ignored" $?
fi

if group "band-lowered caps and --force"; then
green
rm -f "$JARVIS_HOME/usage.hist"; reset; reading 55 7200 0
for i in 1 2 3; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
out=$(spawn A son 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'machine-wide, 3 of 3 (band amber: caps lowered)'; check "amber: machine-wide cap 3" $?
J A status | grep -q '^claude sessions: 3 of 3 machine-wide (1 of 3 here · opus 0 of 2) — band amber caps$'; check "status shows the effective caps" $?
reset; sess "$tmp/o1" busy 5 claude-opus-5-5 >/dev/null
spawn A opus >/dev/null 2>&1; check "amber: one existing Opus plus a new Opus reaches the cap of 2" $?
reset; sess "$tmp/o1" busy 5 claude-opus-5-5 >/dev/null; sess "$tmp/o2" busy 5 claude-opus-5-5 >/dev/null
echo 'JARVIS_AMBER_GLOBAL=50' >> "$tmp/A/handoffs/jarvis.conf"  # isolate the Opus cap from amber's lower global cap
out=$(spawn A opus 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'Opus, 2 of 2'; check "amber: Opus cap 2 refuses the next one" $?
sed -i.bak '$d' "$tmp/A/handoffs/jarvis.conf" && rm -f "$tmp/A/handoffs/jarvis.conf.bak"
reset; reading 80 7200 0; sess "$tmp/o1" busy 5 claude-sonnet-5-5 >/dev/null; sess "$tmp/o2" busy 5 claude-sonnet-5-5 >/dev/null
out=$(spawn A son 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'machine-wide, 2 of 2 (band red'; check "red: machine-wide cap 2" $?
out=$(spawn A opus 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'band is red'; check "red: no new Opus work" $?
green; reset
for i in 1 2 3 4; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
out=$(spawn A son --force 2>&1) && printf '%s' "$out" | grep -q -- '--force: past the machine-wide Claude cap (4 of 4'; check "--force passes the machine-wide cap" $?
grep -q 'cap-force run=- brief=handoffs/briefs/son.md cap=machine-wide n=4 limit=4 band=green result=passed' "$tmp/A/handoffs/.jarvis/audit.log"; check "…logged in the audit log" $?
out=$(spawn A fab --force 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'fable'; check "…but never Fable" $?
reset; sess "$tmp/A" busy 5 claude-sonnet-5-5 >/dev/null; sess "$tmp/A" busy 5 claude-sonnet-5-5 >/dev/null; sess "$tmp/A" busy 5 claude-sonnet-5-5 >/dev/null
spawn A son --force >/dev/null 2>&1; check "--force passes the per-checkout cap" $?
fi

if group "sessions"; then
green; reset
old=$(sess "$tmp/o1" idle 32400 claude-sonnet-5-5 cli "" 36000)
sess "$tmp/o2" idle 3600 claude-sonnet-5-5 cli "" 7200 >/dev/null
out=$(J A sessions)
printf '%s' "$out" | grep -q "^  pid $old · $tmp/o1 · open 10h00m · last active 9h00m ago" \
  && [ "$(printf '%s\n' "$out" | grep -c '^  pid ')" = 1 ] && printf '%s' "$out" | grep -q 'close the ones you.re done with yourself'; check "jarvis sessions: idle sessions open more than 8 h, as a hint to close them" $?
fi

if group "headless Claude workers (the cap index)"; then
green
# a headless worker's claude: the real jarvis-headless.py supervises it; it runs FAKE_CLAUDE_SEC seconds
printf '#!/bin/bash\nsleep "${FAKE_CLAUDE_SEC:-0}"\n' > "$tmp/fake/claude"; chmod +x "$tmp/fake/claude"
hlon() { echo 'JARVIS_HOST=headless' >> "$tmp/$1/handoffs/jarvis.conf"; }
hloff() { sed -i.bak '/^JARVIS_HOST=headless$/d' "$tmp/$1/handoffs/jarvis.conf" && rm -f "$tmp/$1/handoffs/jarvis.conf.bak"; }
hlid() { sed -n 's/^headless run \(hl-[0-9a-f]\{16\}\):.*/\1/p'; }
phase() { python3 -I "$tmp/$1/handoffs/bin/jarvis-headless.py" describe --root "$tmp/$1" --run "$2" 2>/dev/null | jq -r .phase; }
exited() { local i=0; while [ $i -lt 100 ] && [ "$(phase "$1" "$2")" != exited ]; do sleep 0.1; i=$((i + 1)); done; [ "$(phase "$1" "$2")" = exited ]; }
green; reset; hlon B
live=$(FAKE_CLAUDE_SEC=120 spawn B son 2>&1 | hlid)
idx=$(ls "$JARVIS_HOME"/headless-active/*".$live.1" 2>/dev/null)
[ -n "$live" ] && [ -f "$idx" ] && [ -z "$(ls "$JARVIS_HOME/spawning" 2>/dev/null)" ]; check "a headless Claude spawn publishes its cap index entry and gives its pending slot back" $?
clipid=$(sed -n 's/^cli_pid: //p' "$idx")
# its CLI's own session record, as claude -p writes it (sdk-cli): left out; the index, 1000 s old (past the pending TTL), counts it
printf '{"pid":%s,"sessionId":"%s","cwd":"%s","procStart":"%s","status":"busy","updatedAt":%s000,"startedAt":%s000,"entrypoint":"sdk-cli"}\n' \
  "$clipid" "$(sed -n 's/^session: //p' "$idx")" "$tmp/B" "$(TZ=UTC LC_ALL=C ps -o lstart= -p "$clipid" | tr -s ' ' | sed 's/ $//')" \
  "$(date +%s)" "$(date +%s)" > "$CLAUDE_CONFIG_DIR/sessions/$clipid.json"
sed -i.bak "s/^epoch: .*/epoch: $(( $(date +%s) - 1000 ))/" "$idx" && rm -f "$idx.bak"
out=$(J A sessions)
[ "$(printf '%s\n' "$out" | grep -c "^  $clipid ")" = 1 ] && printf '%s\n' "$out" | grep -Eq "^  $clipid +busy +sonnet +$tmp/B "; check "…counted machine-wide from the other repo, past the pending TTL, its sdk-cli record left out" $?
for i in 1 2 3; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
out=$(spawn A son 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'machine-wide, 4 of 4'; check "…and it fills the machine-wide cap (3 + the headless one)" $?
sed -i.bak 's/"entrypoint":"sdk-cli"/"entrypoint":"cli"/' "$CLAUDE_CONFIG_DIR/sessions/$clipid.json" && rm -f "$CLAUDE_CONFIG_DIR/sessions/$clipid.json.bak"
[ "$(J A sessions | grep -c "^  $clipid ")" = 1 ]; check "a session record and the index naming one process count it once" $?
printf 'epoch: %s\nproject: %s\nmodel: sonnet\nbrief: handoffs/briefs/son.md\nrun: %s\ninvocation: 1\n' "$(date +%s)" "$tmp/B" "$live" > "$JARVIS_HOME/spawning/son.x"
! J A sessions | grep -q pending; check "a pending slot whose invocation is in the index isn't counted again" $?
rm -f "$JARVIS_HOME/spawning/son.x"
sdk=$(sess "$tmp/o9" busy 5 claude-sonnet-5-5 sdk-cli)
! J A sessions | grep -q "^  $sdk "; check "an unregistered sdk-cli process stays out" $?
sh -c 'exit 0' & dead=$!; wait "$dead"
other=$(sess "$tmp/o8" idle 99999 -)
for e in "dead:$dead:Thu_Jan__1_00:00:00_2026" "reused:$other:Thu_Jan__1_00:00:00_2026"; do
  printf 'root: %s\nrun: hl-%s\ninvocation: 1\ngeneration: 0\nmodel: opus\nuid: %s\ncli_pid: %s\ncli_start: %s\nsession: \nepoch: 1\n' \
    "$tmp/A" "$(printf '%s' "${e%%:*}" | cksum | cut -c1-8)00000000" "$(id -u)" "$(echo "$e" | cut -d: -f2)" "$(echo "$e" | cut -d: -f3-)" \
    > "$JARVIS_HOME/headless-active/x.${e%%:*}.1"
done
out=$(J A sessions)
! printf '%s' "$out" | grep -Eq "^  ($dead|$other) " && [ ! -f "$JARVIS_HOME/headless-active/x.dead.1" ] && [ ! -f "$JARVIS_HOME/headless-active/x.reused.1" ]
check "an index entry whose CLI is gone, or whose PID was reused, isn't counted and is dropped" $?
J B close "$live" >/dev/null 2>&1 && ! kill -0 "$clipid" 2>/dev/null && [ -z "$(ls "$JARVIS_HOME/headless-active" 2>/dev/null)" ]
check "closing the run stops its CLI and drops its entry" $?
reset; hloff B; hlon A
r1=$(spawn A son 2>&1 | hlid); r2=$(spawn A son 2>&1 | hlid)
[ -n "$r1" ] && [ -n "$r2" ] && exited A "$r1" && exited A "$r2"; check "two headless Claude workers, their turns over" $?
out=$(spawn A son 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'this checkout, 3 of 3'; check "…still hold their OPEN.md slots (Jarvis + 2 = 3 of 3)" $?
out=$(J A send "$r1" "go on" 2>&1) && printf '%s' "$out" | grep -q "^resumed $r1: invocation 2"; check "a resume replaces its own slot: allowed at 3 of 3" $?
exited A "$r1"
for i in 1 2 3 4; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
out=$(J A send "$r2" "go on" 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'machine-wide, 5 of 4'; check "…but is no exemption: the machine-wide cap still refuses it" $?
[ "$(phase A "$r2")" = exited ] && [ -z "$(ls "$JARVIS_HOME/spawning" 2>/dev/null)" ]; check "…and the refused one started nothing and left no slot" $?
out=$(J A _claim sonnet 0 handoffs/briefs/son.md "$tmp/x.pend" hl-0123456789abcdef 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q "can't take its own slot" && [ ! -f "$tmp/x.pend" ]
check "a continuation that isn't a dead headless Claude run of this checkout is refused" $?
J A close "$r1" >/dev/null 2>&1; J A close "$r2" >/dev/null 2>&1; hloff A
fi

if group "the default: no caps"; then
green
green; reset
grep -q '^JARVIS_MAX_CLAUDE=unlimited$' "$tmp/C/handoffs/jarvis.conf" && ! grep -qE '^JARVIS_(MAX_CLAUDE_GLOBAL|MAX_OPUS|AMBER_GLOBAL|AMBER_OPUS|RED_GLOBAL|RED_OPUS)=' "$tmp/C/handoffs/jarvis.conf"
check "a repo set up with the defaults sets no numeric cap" $?
for i in 1 2 3 4 5; do sess "$tmp/o$i" busy 5 claude-opus-5-5 >/dev/null; done
n=0; for i in 1 2 3 4 5; do spawn C "op$i" >/dev/null 2>&1 && n=$((n + 1)); done
[ $n = 5 ]; check "green: 5 Opus 5.5 workers spawn at once beside 5 busy Opus sessions elsewhere, no --force ($n of 5)" $?
J C status | grep -q '^claude sessions: 10 machine-wide (6 here · opus 10) — uncapped$'; check "status says uncapped, counts without limits" $?
J C sessions | head -n 1 | grep -q '^claude sessions: 10 machine-wide (6 here · opus 10) — uncapped$'; check "…and so does jarvis sessions" $?
! grep -q 'cap-force' "$tmp/C/handoffs/.jarvis/audit.log" 2>/dev/null; check "…with no cap-force in the audit log" $?
reset; reading 55 7200 0
for i in 1 2 3 4 5; do sess "$tmp/o$i" busy 5 claude-opus-5-5 >/dev/null; done
n=0; for i in 1 2 3 4 5; do spawn C "op$i" >/dev/null 2>&1 && n=$((n + 1)); done
[ $n = 5 ]; check "amber: 5 Opus 5.5 workers still spawn, no --force ($n of 5)" $?
J C status | grep -q '^claude sessions: 10 machine-wide (6 here · opus 10) — uncapped$'; check "…and amber adds no band caps to the summary" $?
reset; reading 80 7200 0
out=$(spawn C op6 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'band is red' && ! printf '%s' "$out" | grep -q 'Claude cap'
check "red: a new Opus worker is still sent to Codex (spawn.sh), with no cap involved" $?
out=$(spawn C op6 --force 2>&1) && ! printf '%s' "$out" | grep -q 'Claude cap'; check "…--force passes the band without hitting a cap" $?
spawn C son >/dev/null 2>&1; check "…and a Sonnet worker spawns in red without --force" $?
out=$(spawn C fab --force 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'fable'; check "…Fable stays refused, uncapped or not" $?
green; reset
echo 'JARVIS_MAX_OPUS=1' >> "$tmp/C/handoffs/jarvis.conf"
sess "$tmp/o1" busy 5 claude-opus-5-5 >/dev/null; for i in 2 3 4 5 6 7; do sess "$tmp/o$i" busy 5 claude-sonnet-5-5 >/dev/null; done
out=$(spawn C op1 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'Claude cap reached: Opus, 1 of 1$'; check "one opt-in cap (JARVIS_MAX_OPUS=1) refuses the 2nd Opus worker" $?
spawn C son >/dev/null 2>&1; check "…and holds nothing else back (7 others, Sonnet spawns)" $?
J C status | grep -q '^claude sessions: 8 machine-wide (2 here · opus 1 of 1)$'; check "…the summary gives that one limit alone" $?
reading 55 7200 0
J C status | grep -q '^claude sessions: 8 machine-wide (2 here · opus 1 of 1) — band amber caps$'; check "…and names the band when a band-capped cap is set" $?
green; sed -i.bak '$d' "$tmp/C/handoffs/jarvis.conf" && rm -f "$tmp/C/handoffs/jarvis.conf.bak"
reset; echo 'JARVIS_MAX_CLAUDE_GLOBAL=lots' >> "$tmp/C/handoffs/jarvis.conf"
out=$(spawn C son 2>&1); [ $? != 0 ] && printf '%s' "$out" | grep -q 'JARVIS_MAX_CLAUDE_GLOBAL=lots: give a whole number or unlimited' \
  && [ -z "$(ls "$JARVIS_HOME/spawning" 2>/dev/null)" ]; check "an invalid cap fails the spawn cleanly, naming the setting, no slot taken" $?
out=$(J C sessions 2>&1); [ $? != 0 ] && printf '%s' "$out" | grep -q 'give a whole number or unlimited'; check "…and jarvis sessions" $?
sed -i.bak '$d' "$tmp/C/handoffs/jarvis.conf" && rm -f "$tmp/C/handoffs/jarvis.conf.bak"
reset
fi

if group "provider reducer and tap diagnosis"; then
green
PROVIDER_TEST_BASH="$BASH" "${JARVIS_TEST_PYTHON:-python3}" -I -B - "$tpl/handoffs/bin" "$tmp/provider" <<'PYTEST'
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

BIN = Path(sys.argv[1]).resolve()
BASE = Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("provider", BIN / "jarvis-provider.py")
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
tm = p.telemetry()
N = 2000000000000


class Provider(unittest.TestCase):
    def setUp(self):
        self.root = BASE / self._testMethodName
        self.home = self.root / "home"
        self.state = self.root / "handoffs/.jarvis"
        self.home.mkdir(parents=True)
        self.state.mkdir(parents=True)

    def e(self, event="provider.limit", at=N, agent="codex", **kw):
        row = dict(event=event, observed_at_ms=at, agent=agent, run_id="run-a", checkout_id="checkout-a",
                   invocation=1, generation="g1", model="model-a", source="headless", quality="observed")
        if event == "provider.limit":
            row["limit"] = dict(kind="rate", code="RATE_LIMITED", status_code=429, evidence="structured")
        row.update(kw)
        return tm.normalize(row, at)

    def reduced(self, rows, at=N, **kw):
        return p.reduce_providers(rows, at, **kw)

    def one(self, rows, at=N, **kw):
        return self.reduced(rows, at, **kw)[0]

    def mirror(self, rows, local=()):
        for directory, data in ((self.home / "telemetry", [tm.mirror_event(e) for e in rows]),
                                (self.state / "telemetry", local)):
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "write.lock").touch()
            (directory / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in data))

    def report(self, now=N, **kw):
        return p.report(self.root, self.home, self.state, now, "red", "weekly/burn reason", **kw)

    def reading(self, age=0):
        return {"ts": (N-age)//1000, "five_hour": {"used_percentage": 90, "resets_at": N//1000+3600}}

    def tap(self, rows=(), reading=None, error="missing", at=N, **kw):
        return p.tap_state(rows, reading, error, at, **kw)

    def activity(self, at=N, kind="request", **kw):
        return self.e("claude.activity", at, "claude", activity={"kind": kind, "evidence_at_ms": at}, **kw)

    def callback(self, at=N, status="saved", **kw):
        return self.e("tap.observed", at, "claude", tap={"received_at_ms": at, "valid_window": status=="saved",
                      "save_status": status, "error_code": "write" if status=="failed" else None}, **kw)

    def test_cooldown_and_decay_boundaries(self):
        e = self.e()
        for delta, band in ((0,"red"), (899999,"red"), (900000,"amber"), (2699999,"amber"), (2700000,"green")):
            self.assertEqual(self.one([e], N+delta)["band"], band)
        for kind in ("quota", "credits"):
            e["limit"]["kind"] = kind
            self.assertEqual(self.one([e], N+3599999)["band"], "red")
            self.assertEqual(self.one([e], N+3600000)["band"], "amber")
            r = self.one([e], N+5400000)
            self.assertEqual(r["band"], "green")
            self.assertEqual(r["last_failure"]["kind"], kind)
            self.assertEqual(r["recovery"], "unverified")

    def test_quota_code_and_partial_cross_source_status(self):
        for code in ("RESOURCE_EXHAUSTED", "insufficient_quota", "quota_exceeded", "credits_exhausted"):
            e = self.e(); e["limit"].update(kind=None,code=code)
            self.assertEqual(self.one([e])["red_until_ms"], N+3600000)
        a = self.e(); a["limit"]["status_code"] = None
        b = self.e(at=N+1000,source="watch"); b["limit"]["evidence"]="screen"
        r = self.one([a,b],N+2000)
        self.assertEqual((r["episodes_429"],r["episodes_other"]),(1,0))
        self.assertEqual(r["source_confidence"],"structured")

    def test_retry_formats_and_bad_metadata(self):
        from datetime import datetime, timezone
        from email.utils import format_datetime
        date = format_datetime(datetime.fromtimestamp((N+120000)/1000, timezone.utc), usegmt=True)
        for value, kind in ((120, "retry_after"), ("120", "retry_after"), (date, "retry_after"),
                            ((N+120000)//1000, "reset_at"), (N+120000, "resets_at")):
            retry = tm.parse_retry_after(value, N, kind)
            self.assertEqual(retry, N+120000)
            e = self.e(); e["limit"]["retry_at_ms"] = retry
            self.assertEqual(self.one([e], N+119999)["band"], "red")
            self.assertEqual(self.one([e], N+120000)["band"], "amber")
        for retry in (N, N-1, N+p.DAY7+1, "tomorrow", True):
            e = self.e(); e["limit"]["retry_at_ms"] = retry
            r = self.one([e])
            self.assertEqual(r["red_until_ms"], N+900000)
            self.assertTrue(r["coverage_incomplete"])
        e = self.e(); e["limit"]["retry_at_ms"] = N+p.DAY7
        self.assertEqual(self.one([e])["red_until_ms"], N+p.DAY7)
        e = self.e(quality="incomplete")
        self.assertTrue(self.one([e])["coverage_incomplete"])

    def test_dedup_sources_native_ids_invocations_and_models(self):
        a = self.e(); b = self.e(at=N+30000, source="watch")
        b["limit"]["evidence"] = "screen"
        r = self.one([b, a, a], N+30000)
        self.assertEqual(r["episodes_429"], 1)
        self.assertEqual(r["red_until_ms"], N+900000)
        self.assertEqual(r["last_failure"]["source_confidence"], "structured")
        self.assertEqual(len(r["last_failure"]["evidence_ids"]), 2)
        for field, value in (("invocation",2), ("generation","g2"), ("model","model-b"), ("run_id","run-b"), ("turn_id","t2")):
            a = self.e(turn_id="t1"); b = self.e(at=N+30000, source="watch", turn_id="t1")
            b[field] = value
            self.assertEqual(self.one([a,b], N+30000)["episodes_429"], 2, field)
        a = self.e(); b = self.e(at=N+60001, source="watch")
        self.assertEqual(self.one([a,b], N+60001)["episodes_429"], 2)
        a["limit"]["episode_id"] = "request-a"; b["limit"]["episode_id"] = "request-a"
        self.assertEqual(self.one([a,b], N+60001)["episodes_429"], 1)
        b["limit"]["episode_id"] = "request-b"
        self.assertEqual(self.one([a,b], N+60001)["episodes_429"], 2)
        b["limit"]["status_code"] = None
        r = self.one([a,b], N+60001)
        self.assertEqual((r["episodes_429"], r["episodes_other"]), (1,1))

    def test_anonymous_cannot_bridge_distinct_native_errors(self):
        a = self.e(); a["limit"]["episode_id"] = "r1"
        b = self.e(at=N+1000, source="watch")
        c = self.e(at=N+2000); c["limit"]["episode_id"] = "r2"
        self.assertEqual(self.one([c,b,a], N+3000)["episodes_429"], 2)
        a["invocation"] = b["invocation"] = None
        a["generation"] = b["generation"] = None
        self.assertEqual(self.one([a,b], N+3000)["episodes_429"], 2)

    def test_verified_recovery_order_and_scope(self):
        e = self.e()
        success = self.e("provider.recovered", at=N+1000)
        r = self.one([e, success], N+1000)
        self.assertEqual((r["band"],r["recovery"],r["expires_at_ms"]), ("amber","verified",N+1801000))
        self.assertEqual(self.one([e,success], N+1801000)["band"], "green")
        for at in (N-1, N):
            self.assertEqual(self.one([e,self.e("provider.recovered", at=at)])["band"], "red")
        later = self.e(at=N+2000)
        self.assertEqual(self.one([success,e,later],N+3000)["band"], "red")
        e["limit"]["scope_model"] = "model-a"
        wrong = self.e("provider.recovered", at=N+1000, model="model-b")
        self.assertEqual(next(r for r in self.reduced([e,wrong],N+2000) if ":model:" in r["bucket"])["band"], "red")
        self.assertEqual(next(r for r in self.reduced([e,success],N+2000) if ":model:" in r["bucket"])["band"], "amber")
        e["limit"]["evidence"] = "screen"
        self.assertNotIn(":model:", self.one([e])["bucket"])

    def test_unverified_events_do_not_recover(self):
        for event in ("turn.end", "invocation.end", "turn.start", "model.observed"):
            e = self.e(event, at=N+1000, outcome="completed")
            self.assertEqual(self.one([self.e(),e],N+2000)["band"], "red")
        for source, quality in (("watch","observed"),("hook","incomplete"),("registry","observed")):
            e = self.e("provider.recovered", at=N+1000, source=source, quality=quality)
            self.assertEqual(self.one([self.e(),e],N+2000)["band"], "red")
        for agent in ("claude","codex","agy","opencode"):
            a = self.e(agent=agent, model="vendor/model" if agent=="opencode" else "model-a")
            b = self.e("provider.recovered",at=N+1000,agent=agent,model=a["model"])
            self.assertEqual(self.one([a,b],N+2000)["band"], "amber")

    def test_provider_isolation_unknown_routes_and_green(self):
        a = self.e(agent="opencode", model="openai/a")
        b = self.e("provider.recovered", at=N+1000, agent="codex")
        c = self.e("provider.recovered", at=N+1000, agent="opencode", model="google/b")
        r = {e["bucket"]:e["band"] for e in self.reduced([a,b,c], N+2000)}
        self.assertEqual(r, {"opencode:openai:default":"red","codex:openai:default":"green","opencode:google:default":"green"})
        a = self.e(agent="opencode", model=None)
        b = self.e(agent="opencode", model=None, run_id="another")
        self.assertEqual(len(self.reduced([a,b])),2)
        self.assertIn("unknown:run-",self.one([a])["bucket"])
        self.assertEqual(self.one([],routes=[{"agent":"codex"}])["band"],"unknown")
        self.assertEqual(self.one([c],N+2000,damaged=True)["band"],"unknown")
        self.assertEqual(self.one([a],damaged=True)["band"],"red")

    def test_never_seen_missing_invalid_grace(self):
        self.assertEqual(self.tap()["state"],"never-seen")
        self.assertEqual(self.tap([self.callback(N-10000)])["state"],"reading-missing")
        self.assertEqual(self.tap(error="invalid")["state"],"reading-invalid")
        act = self.activity()
        self.assertEqual(self.tap([act],at=N+119999)["state"],"awaiting-first-reading")
        self.assertEqual(self.tap([act],at=N+120000)["state"],"tap-suspect")
        self.assertEqual(self.tap([self.activity(kind="prompt")],at=N+120000)["reason"],"no callback after prompt")

    def test_fresh_failure_no_window_and_tap_error(self):
        failure = self.callback(status="failed")
        r = self.tap([failure],self.reading(1000))
        self.assertEqual(r["state"],"fresh")
        self.assertEqual(r["save_failure"]["error_code"],"write")
        self.assertEqual(self.tap([failure])["state"],"tap-error")
        rows = [self.activity(N-200000),self.callback(status="no-window")]
        self.assertEqual(self.tap(rows)["state"],"tap-receiving/no-window")
        self.assertEqual(self.tap(rows,self.reading(1900000))["state"],"tap-receiving/no-window")
        self.assertEqual(self.tap(rows,self.reading())["state"],"fresh")
        self.assertEqual(self.tap([failure], self.reading(1900000))["state"],"tap-error")

    def test_idle_requires_activity_and_cross_checkout_blocks_it(self):
        reading = self.reading(6000000)
        lead = {"agent":"agy","activity_at_ms":N-10000}
        self.assertEqual(self.tap([self.callback(N-6000000)],reading,lead=lead)["state"],"idle/unrefreshed")
        self.assertEqual(self.tap([],reading)["state"],"stale/unknown-activity")
        self.assertEqual(self.tap([],reading,lead=lead)["state"],"stale/unknown-activity")
        for kw in ({"damaged":True}, {"starts":[N-119999]}, {"lead":{"agent":"agy","activity_at_ms":N-1800001}}):
            args = dict(lead=lead); args.update(kw)
            self.assertEqual(self.tap([self.callback(N-6000000)],reading,**args)["state"],"stale/unknown-activity")
        other = self.activity(N-120000, checkout_id="checkout-other")
        self.assertEqual(self.tap([other],reading,lead=lead)["state"],"tap-suspect")
        self.assertEqual(self.tap([self.activity()],reading,lead=lead)["state"],"stale/unknown-activity")
        self.assertEqual(self.tap([self.activity(N+1000)],reading,lead=lead)["state"],"stale/unknown-activity")
        self.assertEqual(self.tap([],self.reading(-1000),lead=lead)["state"],"stale/unknown-activity")

    def test_local_lead_activity_not_configuration_or_start_alone(self):
        ledger = tm.Ledger(self.root, self.home, now_ms=N-100000)
        ledger.emit({"event":"run.start","role":"lead","agent":"agy","source":"registry",
                     "binding":{"verified":True,"lead_generation":"lead-g"}})
        rows = tm.read_events(self.root)["events"]
        routes, lead, starts = p.local_context(rows,N,tm)
        self.assertEqual(routes[0]["role"],"lead")
        self.assertIsNone(lead)
        tm.Ledger(self.root,self.home,now_ms=N-10000).emit({"transition":"working","agent":"agy",
                     "binding":{"lead_generation":"lead-g"}})
        rows = tm.read_events(self.root)["events"]
        self.assertEqual(p.local_context(rows,N,tm)[1]["agent"],"agy")
        tm.Ledger(self.root,self.home,now_ms=N).emit({"event":"run.start","role":"lead","agent":"codex","source":"registry",
                     "binding":{"verified":True,"lead_generation":"lead-new"}})
        self.assertIsNone(p.local_context(tm.read_events(self.root)["events"],N,tm)[1])

    def test_selection_malformed_mirror_readonly_and_cli(self):
        local = self.reading(5000)
        (self.state / "usage.json").write_text(json.dumps(local))
        self.assertEqual(p.selected_reading(self.home,self.state)[0],local)
        (self.home / "usage.json").write_text("{")
        self.assertEqual(p.selected_reading(self.home,self.state)[1],"invalid")
        (self.home / "usage.json").write_text("")
        self.assertEqual(p.selected_reading(self.home,self.state)[0],local)
        self.mirror([self.e()])
        argv = [sys.executable,"-I","-B",str(BIN / "jarvis-provider.py"),"--root",str(self.root),"--home",str(self.home),
                "--state",str(self.state),"--now",str(N//1000),"--agent","codex","--band","red","--reason","weekly/burn reason"]
        before = {str(x):x.read_bytes() for x in self.root.rglob("*") if x.is_file()}
        d = json.loads(subprocess.check_output(argv))
        self.assertEqual(d["claude_enforcement"],{"band":"red","reason":"weekly/burn reason"})
        self.assertEqual(d["providers"][0]["band"],"red")
        self.assertEqual(before,{str(x):x.read_bytes() for x in self.root.rglob("*") if x.is_file()})
        ledger = self.home / "telemetry/events.jsonl"
        ledger.write_text("bad json\n")
        self.assertEqual(self.report(query={"agent":"codex"})["providers"][0]["band"],"unknown")
        ledger.unlink(); ledger.mkdir()
        self.assertEqual(self.report(query={"agent":"codex"})["providers"][0]["band"],"unknown")

    def test_pending_mirror_cannot_report_green(self):
        self.mirror([self.e("provider.recovered")])
        self.assertEqual(self.report()["providers"][0]["band"], "green")
        pending = self.state / "telemetry/mirror-pending"
        pending.mkdir()
        (pending / "fixture.json").write_text("{}")
        self.assertEqual(self.report()["providers"][0]["band"], "unknown")

    def test_shell_settings_fallback_and_single_scoped_warning(self):
        self.mirror([self.e()])
        script = '\n'.join([
            '. "$L/band.sh"', 'have() { command -v "$1" >/dev/null 2>&1; }',
            'TAB=$(printf "\\t")', 'JARVIS_LIB="$L"', 'JARVIS_STALE_MIN=30',
            'JARVIS_PROVIDER_COOLDOWN_MIN=""', 'JARVIS_PROVIDER_QUOTA_COOLDOWN_MIN=10081',
            'JARVIS_PROVIDER_DECAY_MIN=--bad',
            'provider_report json "$(printf "red\\tlegacy reason")" --now=2000000000 --agent=codex'])
        env = dict(os.environ,L=str(BIN / "lib"),ROOTP=str(self.root),JHOME=str(self.home),STATE=str(self.state))
        r = subprocess.run([os.environ.get("PROVIDER_TEST_BASH") or "bash","-c",script],env=env,text=True,capture_output=True)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(r.stderr.count("using "),3)
        d = json.loads(r.stdout)
        self.assertEqual(d["providers"][0]["red_until_ms"],N+900000)
        e = self.e(); e["limit"]["scope_model"]="model-a"
        self.mirror([e])
        argv = [sys.executable,"-I","-B",str(BIN / "jarvis-provider.py"),"--root",str(self.root),"--home",str(self.home),
                "--state",str(self.state),"--now",str(N//1000),"--agent","codex","--model","model-a","--format","advice"]
        out = subprocess.check_output(argv,text=True)
        self.assertEqual(out.count("provider warning:"),1)
        self.assertIn(":model:model-a: red",out)

    def shell(self, script, **extra):
        env = dict(os.environ,L=str(BIN / "lib"),JARVIS_LIB=str(BIN / "lib"),ROOTP=str(self.root),ROOT=str(self.root),
                   JHOME=str(self.home),STATE=str(self.state),JARVIS_ROLE="lead",CLAUDECODE="",CLAUDE_CODE_SESSION_ID="fixture-session")
        env.update(extra)
        r = subprocess.run([os.environ.get("PROVIDER_TEST_BASH") or "bash","-c",script],env=env,text=True,capture_output=True)
        self.assertEqual(r.returncode,0,r.stderr)
        return r

    def test_explicit_start_binds_once_without_inventing_activity(self):
        script = r'''
. "$L/telemetry.sh"
. "$L/runs.sh"
. "$L/status.sh"
have() { command -v "$1" >/dev/null 2>&1; }
now() { echo 2000000000; }
rec_get() { awk -v k="$2" 'index($0,k ": ")==1 {print substr($0,length(k)+3); exit}' "$1" 2>/dev/null; }
lead_agent() { echo agy; }
lead_model() { echo model-a; }
jarvis_terminal() { echo external; }
provider_start_binding
provider_start_binding
'''
        self.shell(script)
        rows = tm.read_events(self.root)["events"]
        self.assertEqual(len([e for e in rows if e["event"]=="run.start"]),1)
        self.assertFalse([e for e in rows if e["event"].startswith("turn.")])
        self.assertIsNone(p.local_context(rows,N+1000,tm)[1])
        script = script.replace('lead_agent() { echo agy; }','lead_agent() { echo claude; }')
        self.shell(script)
        rows = tm.read_events(self.root)["events"]
        self.assertEqual(len([e for e in rows if e["event"]=="run.start"]),2)
        self.assertEqual(len([e for e in rows if e["event"]=="run.end" and e["outcome"]=="superseded"]),1)

    def test_shell_lead_watch_freezes_and_failed_read_cannot_rearm(self):
        tm.Ledger(self.root,self.home,now_ms=int(time.time()*1000)-10000).emit({"event":"run.start","role":"lead","agent":"codex","source":"registry",
                     "binding":{"verified":True,"lead_generation":"lead-g"}})
        (self.state / "lead.launch").write_text("agent: codex\ngeneration: lead-g\n")
        script = r'''
. "$L/watch.sh"
have() { command -v "$1" >/dev/null 2>&1; }
host() { printf '%s' "$SCREEN"; return "$READ_RC"; }
rec_get() { awk -v k="$2" 'index($0,k ": ")==1 {print substr($0,length(k)+3); exit}' "$1" 2>/dev/null; }
lead_agent() { echo codex; }
lead_model() { echo model-a; }
lead_attr() { echo rate_limit_exceeded; }
lead_limit_set() { printf 'source: screen\n' > "$STATE/lead-limit"; }
lead_limit_clear() { rm -f "$STATE/lead-limit"; }
mtime() { echo 0; }
now() { echo 1; }
watch_log() { :; }
watch_lead fixture-terminal
'''
        for text,rc in (("rate_limit_exceeded (429)","0"),("", "0"),("working", "1"),("rate_limit_exceeded (429)","0")):
            self.shell(script,SCREEN=text,READ_RC=rc)
        rows = [e for e in tm.read_events(self.root)["events"] if e["event"]=="provider.limit"]
        self.assertEqual(len(rows),1)
        self.shell(script,SCREEN="working",READ_RC="0")
        self.shell(script,SCREEN="rate_limit_exceeded (429)",READ_RC="0")
        rows = [e for e in tm.read_events(self.root)["events"] if e["event"]=="provider.limit"]
        self.assertEqual(len(rows),2)

    QUOTA = ("Quota:\n"
             "Gemini Models          Weekly Limit Remaining     36%   2026-12-13 08:54 AEDT\n"
             "Gemini Models          Five Hour Limit Remaining  71%   2026-12-08 12:12 AEDT\n"
             "Claude and GPT models  Weekly Limit Remaining     100%  1970-01-01 10:00 AEST\n"
             "Claude and GPT models  Five Hour Limit Remaining  100%  1970-01-01 10:00 AEST\n")

    def fake_agy(self, out, rc=0):
        bin_ = self.root / "agy-bin"
        bin_.mkdir(exist_ok=True)
        (bin_ / "out").write_text(out)
        agy = bin_ / "agy"
        agy.write_text('#!/bin/sh\necho "$@" >> "%s/calls"\ncat "%s/out"\nexit %d\n' % (bin_, bin_, rc))
        agy.chmod(0o755)
        return agy

    def refresh(self, agy, now=N//1000):
        env = dict(os.environ, JARVIS_AGY_BIN=str(agy))
        return subprocess.run([sys.executable, "-I", "-B", str(BIN / "jarvis-provider.py"), "--refresh-agy-quota",
                               "--home", str(self.home), "--now", str(now)], env=env, text=True, capture_output=True)

    def quota(self, fh=71, wk=36, age=0):
        (self.home / "agy-quota.json").write_text(json.dumps({"schema": 1, "ts": (N - age)//1000, "gemini": {
            "five_hour": None if fh is None else {"remaining_pct": fh, "resets": "5h-reset"},
            "weekly": None if wk is None else {"remaining_pct": wk, "resets": "7d-reset"}}}))

    def agy_row(self, **kw):
        return next((r for r in self.report(**kw)["providers"] if r["bucket"] == "agy:google:default"), None)

    def test_agy_quota_refresh_parses_and_keeps_good_cache(self):
        agy = self.fake_agy(self.QUOTA)
        r = self.refresh(agy)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        cache = self.home / "agy-quota.json"
        self.assertEqual(json.loads(cache.read_text()), {"schema": 1, "ts": N//1000, "gemini": {
            "five_hour": {"remaining_pct": 71, "resets": "2026-12-08 12:12 AEDT"},
            "weekly": {"remaining_pct": 36, "resets": "2026-12-13 08:54 AEDT"}}})
        self.assertEqual(cache.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.home / "agy-quota.tried").read_text().strip(), str(N//1000))
        self.assertEqual((self.root / "agy-bin/calls").read_text(), "usage --json\n-p /quota\n", "/quota after usage --json fails")
        good = cache.read_bytes()
        for out, rc in (("Quota:\nnothing here\n", 0), ("Gemini Models Weekly Limit Remaining 140% x\n", 0), (self.QUOTA, 1)):
            r = self.refresh(self.fake_agy(out, rc), N//1000 + 60)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
            self.assertEqual(cache.read_bytes(), good)
            self.assertEqual((self.home / "agy-quota.tried").read_text().strip(), str(N//1000 + 60))
        r = self.refresh(self.root / "no-such-agy")
        self.assertEqual((r.returncode, r.stdout, r.stderr, cache.read_bytes()), (0, "", "", good))
        r = self.refresh(self.fake_agy("  gemini models  five hour limit remaining 9 %\n"), N//1000 + 120)
        self.assertEqual(json.loads(cache.read_text())["gemini"], {"five_hour": {"remaining_pct": 9, "resets": None}, "weekly": None})
        self.assertEqual([x.name for x in self.home.iterdir() if x.name.startswith(".")], [])
        lock = self.home / "agy-quota.lock"
        lock.unlink(); lock.symlink_to(self.root / "elsewhere")
        r = self.refresh(agy, N//1000 + 180)
        self.assertEqual(r.returncode, 0)
        self.assertIn("symlink", r.stderr)
        self.assertFalse((self.root / "elsewhere").exists())
        self.assertEqual(json.loads(cache.read_text())["ts"], N//1000 + 120)

    USAGE = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.97, "reset_time": "2026-12-21T00:36:36Z"},
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.884, "reset_time": "2026-12-14T05:36:36Z"}]},
        {"name": "Claude and GPT models", "buckets": [
            {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.01, "reset_time": "2026-12-20T00:00:00Z"},
            {"id": "3p-5h", "window": "5h", "remaining_fraction": 0.02, "reset_time": "2026-12-14T01:00:00Z"}]}]}}}

    def fake_agy2(self, usage, usage_rc=0, quota=None, quota_rc=0):
        """An agy whose `usage --json` and `-p /quota` answer differently."""
        bin_ = self.root / "agy2-bin"
        bin_.mkdir(exist_ok=True)
        (bin_ / "usage").write_text(usage)
        (bin_ / "quota").write_text(self.QUOTA if quota is None else quota)
        agy = bin_ / "agy"
        agy.write_text('#!/bin/sh\necho "$@" >> "%s/calls"\nif [ "$1" = usage ]; then cat "%s/usage"; exit %d; fi\n'
                       'cat "%s/quota"\nexit %d\n' % (bin_, bin_, usage_rc, bin_, quota_rc))
        agy.chmod(0o755)
        with contextlib.suppress(FileNotFoundError):
            (bin_ / "calls").unlink()
        return agy

    def calls2(self):
        return (self.root / "agy2-bin/calls").read_text().splitlines()

    def test_agy_usage_json_refresh(self):
        cache = self.home / "agy-quota.json"
        r = self.refresh(self.fake_agy2(json.dumps(self.USAGE)))
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(json.loads(cache.read_text()), {"schema": 1, "ts": N//1000, "gemini": {
            "five_hour": {"remaining_pct": 88, "resets": "2026-12-14T05:36:36Z"},
            "weekly": {"remaining_pct": 97, "resets": "2026-12-21T00:36:36Z"}}}, "Gemini only; the 3p-* buckets ignored")
        self.assertEqual(self.calls2(), ["usage --json"], "/quota never runs once usage --json gave a reading")
        self.assertEqual((self.home / "agy-quota.tried").read_text().strip(), str(N//1000))
        row = self.agy_row(query={"agent": "agy"})
        self.assertEqual((row["quota"]["five_hour"]["remaining_pct"], row["quota"]["weekly"]["remaining_pct"]), (88, 97))
        # an epoch-0, empty or missing reset is no reset; a bucket by its gemini- id counts in any group
        u = json.loads(json.dumps(self.USAGE))
        g = u["command"]["data"]["groups"]
        g[0]["buckets"][0]["reset_time"] = "1970-01-01T00:00:00Z"
        g[0]["buckets"][1]["reset_time"] = ""
        g[1]["buckets"].insert(0, {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.5})
        g[0]["buckets"].pop(1)
        r = self.refresh(self.fake_agy2(json.dumps(u)), N//1000 + 60)
        self.assertEqual(json.loads(cache.read_text())["gemini"], {
            "five_hour": {"remaining_pct": 50, "resets": None}, "weekly": {"remaining_pct": 97, "resets": None}})
        self.assertEqual(self.calls2(), ["usage --json"])

    def test_agy_usage_json_parser_rejects(self):
        mod = p
        ok = json.dumps(self.USAGE)
        self.assertEqual(set(mod.parse_agy_usage_json(ok)), {"five_hour", "weekly"})
        for name, change in (
                ("not SUCCESS", lambda u: u.update(status="ERROR")),
                ("another command", lambda u: u["command"].update(name="models")),
                ("groups not a list", lambda u: u["command"]["data"].update(groups={})),
                ("no data", lambda u: u["command"].pop("data"))):
            u = json.loads(ok)
            change(u)
            self.assertEqual(mod.parse_agy_usage_json(json.dumps(u)), {}, name)
        for text in ("", "garbage", "[]", "null", "3", '"x"', '{"status": "SUCCESS", "command": "usage"}', None):
            self.assertEqual(mod.parse_agy_usage_json(text), {}, text)
        for bad in (True, 1.2, -0.1, "0.5", None, float("nan"), float("inf")):
            u = json.loads(ok)
            for b in u["command"]["data"]["groups"][0]["buckets"]:
                b["remaining_fraction"] = bad
            self.assertEqual(mod.parse_agy_usage_json(json.dumps(u)), {}, bad)
        u = json.loads(ok)
        u["command"]["data"]["groups"][0]["buckets"][0].update(remaining_fraction=1, window="monthly")
        u["command"]["data"]["groups"][0]["buckets"][1].update(remaining_fraction=0, reset_time="soon")
        self.assertEqual(mod.parse_agy_usage_json(json.dumps(u)), {"five_hour": {"remaining_pct": 0, "resets": None}},
                         "an unknown window is skipped; 0 is a reading; an unparseable reset is none")

    def test_agy_usage_json_falls_back_to_quota(self):
        cache = self.home / "agy-quota.json"
        want = {"five_hour": {"remaining_pct": 71, "resets": "2026-12-08 12:12 AEDT"},
                "weekly": {"remaining_pct": 36, "resets": "2026-12-13 08:54 AEDT"}}
        for i, (usage, rc) in enumerate(((json.dumps(self.USAGE), 2), ("garbage\n", 0), ("", 0),
                                         (json.dumps(dict(self.USAGE, status="ERROR")), 0))):
            with self.subTest(usage=usage[:20], rc=rc):
                with contextlib.suppress(FileNotFoundError):
                    cache.unlink()
                r = self.refresh(self.fake_agy2(usage, rc), N//1000 + i)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
                self.assertEqual(self.calls2(), ["usage --json", "-p /quota"])
                self.assertEqual(json.loads(cache.read_text()), {"schema": 1, "ts": N//1000 + i, "gemini": want})
        good = cache.read_bytes()
        for usage, urc, quota, qrc in (("garbage", 0, "Quota:\nnothing\n", 0), ("", 2, self.QUOTA, 1), ("{}", 1, "", 0)):
            r = self.refresh(self.fake_agy2(usage, urc, quota, qrc), N//1000 + 60)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
            self.assertEqual(self.calls2(), ["usage --json", "-p /quota"])
            self.assertEqual(cache.read_bytes(), good, "both failing leaves the prior cache")
            self.assertEqual((self.home / "agy-quota.tried").read_text().strip(), str(N//1000 + 60))

    def test_agy_quota_thresholds(self):
        for fh, wk, band in ((71, 50, "green"), (71, 41, "green"), (71, 36, "amber"), (50, 80, "amber"), (51, 80, "green"),
                             (71, 15, "red"), (20, 80, "red"), (21, 16, "amber"), (None, 36, "amber"), (20, None, "red")):
            self.quota(fh, wk)
            r = self.agy_row(query={"agent": "agy"})
            self.assertEqual((r["band"], r["source_confidence"], r["quota"]["band"]), (band, "quota", band), (fh, wk))
        self.quota(71, 36)
        r = self.agy_row(query={"agent": "agy"})
        self.assertEqual(r["reason"], "gemini quota tightening (5h 71% left, 7d 36% left, resets 7d-reset)")
        self.assertEqual(self.agy_row(query={"agent": "agy"}, limits={"amber_5h": 50, "red_5h": 20, "amber_7d": 30, "red_7d": 15})["band"], "green")
        self.quota(50, 80)
        self.assertIn("resets 5h-reset", self.agy_row(query={"agent": "agy"})["reason"])
        # Without an agy route, only a tight reading adds the row.
        self.assertEqual(self.agy_row()["band"], "amber")
        self.assertEqual(self.agy_row()["active_roles"], [])
        self.quota(71, 50)
        self.assertIsNone(self.agy_row())
        self.assertNotIn("quota", self.agy_row(query={"agent": "codex"}) or {})

    def test_agy_observed_limit_red_is_never_downgraded(self):
        self.mirror([self.e(agent="agy", model="gemini-a")])
        self.quota(90, 90)
        r = self.agy_row(query={"agent": "agy"})
        self.assertEqual((r["band"], r["source_confidence"]), ("red", "structured"))
        self.assertEqual(r["reason"], "observed provider limit; gemini quota healthy (5h 90% left, 7d 90% left)")
        self.quota(10, 90)
        r = self.agy_row(now=N+1800000, query={"agent": "agy"})  # past cooldown: event amber, quota red
        self.assertEqual((r["band"], r["source_confidence"]), ("red", "quota"))
        self.quota(45, 90)
        r = self.agy_row(now=N+1800000, query={"agent": "agy"})  # both amber: the event keeps its reason
        self.assertEqual((r["band"], r["source_confidence"]), ("amber", "structured"))
        self.assertIn("; gemini quota tightening", r["reason"])

    def test_agy_quota_iso_reset_countdown(self):
        from datetime import datetime, timezone
        # ISO UTC reset timestamp gets a relative countdown next to it (3d21h ahead of N).
        wk_reset = datetime.fromtimestamp((N + (3 * 86400 + 21 * 3600) * 1000) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        fh_reset = datetime.fromtimestamp((N + (2 * 3600 + 30 * 60) * 1000) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "agy-quota.json").write_text(json.dumps({"schema": 1, "ts": N//1000, "gemini": {
            "five_hour": {"remaining_pct": 24, "resets": fh_reset},
            "weekly": {"remaining_pct": 12, "resets": wk_reset}}}))
        r = self.agy_row(query={"agent": "agy"})
        self.assertEqual(r["band"], "red")
        self.assertIn("resets %s (in 3d21h)" % wk_reset, r["reason"])
        (self.home / "agy-quota.json").write_text(json.dumps({"schema": 1, "ts": N//1000, "gemini": {
            "five_hour": {"remaining_pct": 18, "resets": fh_reset},
            "weekly": {"remaining_pct": 80, "resets": wk_reset}}}))
        r = self.agy_row(query={"agent": "agy"})
        self.assertIn("resets %s (in 2h30m)" % fh_reset, r["reason"])

    def test_agy_stale_malformed_and_damaged_never_claim_green(self):
        for age in (60*60000 + 1, -60000):
            self.quota(90, 90, age)
            r = self.agy_row(query={"agent": "agy"})
            self.assertEqual(r["band"], "unknown")
            self.assertTrue(r["quota"]["stale"])
            self.assertIsNone(r["quota"]["band"])
            self.quota(5, 5, age)
            self.assertIsNone(self.agy_row())
        self.quota(90, 90, 60*60000)
        self.assertEqual(self.agy_row(query={"agent": "agy"})["band"], "green")
        cache = self.home / "agy-quota.json"
        for bad in ("{", "[]", '{"schema":1,"ts":"x","gemini":{}}', '{"schema":2,"ts":1,"gemini":{"weekly":{"remaining_pct":5}}}',
                    '{"schema":1,"ts":%d,"gemini":{"weekly":{"remaining_pct":101}}}' % (N//1000),
                    '{"schema":1,"ts":%d,"gemini":{"weekly":{"remaining_pct":true}}}' % (N//1000),
                    '{"schema":1,"ts":%d,"gemini":{"weekly":null,"five_hour":null}}' % (N//1000)):
            cache.write_text(bad)
            r = self.agy_row(query={"agent": "agy"})
            self.assertEqual(r["band"], "unknown", bad)
            self.assertNotIn("quota", r)
        cache.unlink(); cache.symlink_to(self.root / "target.json")
        (self.root / "target.json").write_text(json.dumps({"schema": 1, "ts": N//1000, "gemini": {"weekly": {"remaining_pct": 90}}}))
        self.assertNotIn("quota", self.agy_row(query={"agent": "agy"}))
        cache.unlink()
        self.mirror([self.e("provider.recovered", agent="agy")])
        pending = self.state / "telemetry/mirror-pending"
        pending.mkdir()
        (pending / "fixture.json").write_text("{}")
        for fh, band in ((90, "unknown"), (45, "unknown"), (10, "red")):
            self.quota(fh, 90)
            self.assertEqual(self.agy_row(query={"agent": "agy"})["band"], band)

    def test_agy_quota_formats_are_read_only(self):
        self.quota(71, 36)
        self.fake_agy(self.QUOTA)
        env = dict(os.environ, JARVIS_AGY_BIN=str(self.root / "agy-bin/agy"))
        base = [sys.executable, "-I", "-B", str(BIN / "jarvis-provider.py"), "--root", str(self.root), "--home", str(self.home),
                "--state", str(self.state), "--now", str(N//1000)]
        before = {str(x): x.read_bytes() for x in self.root.rglob("*") if x.is_file()}
        out = {}
        for fmt in ("json", "lines", "status", "advice", "availability", "agy-summary", "agy-gate"):
            out[fmt] = subprocess.check_output(base + ["--format", fmt, "--agent", "agy"], env=env, text=True)
        self.assertEqual(before, {str(x): x.read_bytes() for x in self.root.rglob("*") if x.is_file()})
        self.assertFalse((self.root / "agy-bin/calls").exists())
        self.assertEqual(out["advice"].count("provider warning:"), 1)
        self.assertIn("agy:google:default: amber · gemini quota tightening (5h 71% left, 7d 36% left, resets 7d-reset) · read 0 min ago · source quota", out["advice"])
        self.assertIn("provider agy:google:default: amber", subprocess.check_output(base + ["--format", "status"], text=True))
        self.quota(71, 80)
        self.assertEqual(subprocess.check_output(base + ["--format", "advice", "--agent", "agy"], text=True), "")
        self.assertNotIn("agy:", subprocess.check_output(base + ["--format", "status"], text=True))
        r = subprocess.run(base + ["--format", "json", "--agy-red-7d", "101"], text=True, capture_output=True)
        self.assertIn("JARVIS_AGY_QUOTA_RED_7D must be an integer percentage 0–100; using 15", r.stderr)

    def test_settings_validation(self):
        for value in ("", "0", "-1", "10081", "1.5", "lots", "999999999999999999999"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(p.minutes(value,15,"SETTING"),15)
            self.assertIn("using 15",err.getvalue())
        for value in ("1","10080","0015"):
            self.assertEqual(p.minutes(value,15,"SETTING"),int(value))


suite = unittest.defaultTestLoader.loadTestsFromTestCase(Provider)
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(not result.wasSuccessful())
PYTEST
check "provider reducer offline acceptance cases" $?

# Presentation and launch integration uses the same fake-host roots as the cap checks.
green; reset
legacy=$(J A band --claude)
[ "$(J A band | head -n 1)" = "$legacy" ]; check "band first line remains exactly --claude" $?
J A band --json | jq -e '.schema == 1 and .claude_enforcement.band == "green" and .claude_tap.state == "fresh"' >/dev/null
check "band --json separates enforcement from tap/provider state" $?
J A band --bogus >/dev/null 2>&1; [ $? != 0 ]; check "band rejects unknown options" $?
J A band --claude extra >/dev/null 2>&1; [ $? != 0 ]; check "band rejects extra arguments" $?
echo 'JARVIS_LEAD_AGENT=agy' >> "$tmp/A/handoffs/jarvis.conf"
reading 80 7200 0
J A band --claude | grep -q '^red '; check "non-Claude lead never changes Claude red enforcement" $?
J A status | grep -q '^claude caps: red · '; check "status headline explicitly labels Claude caps" $?
grep -q '^Usage band: red (Claude: ' "$tmp/A/handoffs/OPEN.md"; check "OPEN records the Claude enforcement band" $?
sed -i.bak '$d' "$tmp/A/handoffs/jarvis.conf"; rm -f "$tmp/A/handoffs/jarvis.conf.bak"
# Exact conservative legacy outputs with telemetry present and a non-Claude lead.
printf '{' > "$JARVIS_HOME/usage.json"
J A band --claude | grep -q '^amber unknown band, treated as amber: unreadable '; check "malformed reading stays legacy amber" $?
reading 10 7200 0
jq '.seven_day.used_percentage=96' "$JARVIS_HOME/usage.json" > "$tmp/reading"; mv "$tmp/reading" "$JARVIS_HOME/usage.json"
J A band --claude | grep -q '^red .*7d 96% (resets in '; check "weekly exhaustion remains red and shows reset countdown" $?
jq '.seven_day.used_percentage=70' "$JARVIS_HOME/usage.json" > "$tmp/reading"; mv "$tmp/reading" "$JARVIS_HOME/usage.json"
printf 'JARVIS_AMBER_7D=60\nJARVIS_RED_7D=85\n' >> "$tmp/A/handoffs/jarvis.conf"
J A band --claude | grep -q '^amber .*7d 70% (resets in '; check "configurable JARVIS_AMBER_7D turns 70% amber" $?
jq '.seven_day.used_percentage=86' "$JARVIS_HOME/usage.json" > "$tmp/reading"; mv "$tmp/reading" "$JARVIS_HOME/usage.json"
J A band --claude | grep -q '^red .*7d 86% (resets in '; check "configurable JARVIS_RED_7D turns 86% red" $?
sed -i.bak -E '/^JARVIS_(AMBER|RED)_7D=/d' "$tmp/A/handoffs/jarvis.conf"; rm -f "$tmp/A/handoffs/jarvis.conf.bak"
jq '.seven_day.used_percentage=70' "$JARVIS_HOME/usage.json" > "$tmp/reading"; mv "$tmp/reading" "$JARVIS_HOME/usage.json"
J A status >/dev/null
grep -q '^Usage band: green (Claude: 5h 10% used · 7d 70% (resets in ' "$tmp/A/handoffs/OPEN.md"
check "OPEN Usage band keeps Claude 7d weekly usage and reset countdown" $?
reading 10 -600 3600
jq '.seven_day.used_percentage=96' "$JARVIS_HOME/usage.json" > "$tmp/reading"; mv "$tmp/reading" "$JARVIS_HOME/usage.json"
J A band --claude | grep -q '^red the 5-hour window has reset.*7d 96%'; check "reset exception retains weekly red" $?
out=$(L="$tpl/handoffs/bin/lib" bash -c '. "$L/band.sh"; have() { return 1; }; band')
[ "$out" = "$(printf 'amber\tunknown band, treated as amber: jq not installed')" ]; check "missing jq retains exact amber enforcement" $?
reading 80 7200 0
# Emit a machine limit without invoking a provider, then show advisory-only spawning.
printf '%s\n' '{"event":"provider.limit","agent":"codex","source":"headless","limit":{"kind":"quota","code":"insufficient_quota","status_code":429,"evidence":"structured"}}' \
  | python3 -I -B "$tmp/A/handoffs/bin/jarvis-telemetry.py" emit --root "$tmp/A" --home "$JARVIS_HOME" >/dev/null
out=$(spawn A cx 2>&1); rc=$?
[ "$rc" = 0 ] && [ "$(printf '%s\n' "$out" | grep -c 'provider warning:')" = 1 ] && printf '%s' "$out" | grep -q 'codex:openai:default: red'
check "red Codex route warns exactly once and still spawns requested worker" $?
grep -q '^worker: codex$' "$tmp/A/handoffs/briefs/cx.md" && grep -q '^model: gpt-5.6-sol$' "$tmp/A/handoffs/briefs/cx.md"
check "provider advice leaves the requested agent/model unchanged" $?
out=$(spawn A opus 2>&1); rc=$?
[ "$rc" != 0 ] && printf '%s' "$out" | grep -q 'band is red' && printf '%s' "$out" | grep -q 'codex:openai:default: red'
check "Claude refusal holds and reports Codex red without recommending it" $?
out=$(spawn A fab --force 2>&1); rc=$?
[ "$rc" != 0 ] && printf '%s' "$out" | grep -qi fable; check "Fable still refuses with force despite advisory routes" $?
green
fi

if group "agy quota advisory"; then
green; reset
agycalls() { cat "$tmp/agy/calls" 2>/dev/null | grep -c '^agy -p /quota$'; }  # refreshes: each ends in the /quota fallback
printf '%s\n' 'Quota:' \
  'Gemini Models          Weekly Limit Remaining     36%   2026-12-13 08:54 AEDT' \
  'Gemini Models          Five Hour Limit Remaining  71%   2026-12-08 12:12 AEDT' \
  'Claude and GPT models  Weekly Limit Remaining     100%  1970-01-01 10:00 AEST' > "$tmp/agy/out"
echo 'JARVIS_LEAD_AGENT=agy' >> "$tmp/A/handoffs/jarvis.conf"
J A status >/dev/null 2>&1; J A band >/dev/null 2>&1; J A band --json >/dev/null 2>&1
[ ! -s "$tmp/agy/calls" ] && [ ! -e "$JARVIS_HOME/agy-quota.tried" ]
check "JARVIS_AGY_QUOTA_REFRESH_MIN=0: status and band never run agy" $?
legacy=$(J A band --claude)
out=$(J A band --refresh); rc=$?
[ "$rc" = 0 ] && [ "$(agycalls)" = 1 ] && [ "$(head -n 1 "$tmp/agy/calls")" = 'agy usage --json' ] \
  && [ "$(printf '%s\n' "$out" | head -n 1)" = "$legacy" ] \
  && printf '%s' "$out" | grep -q '^provider agy:google:default: amber · gemini quota tightening (5h 71% left, 7d 36% left, resets 2026-12-13 08:54 AEDT) · read 0 min ago · source quota$' \
  && [ "$(ls -l "$JARVIS_HOME/agy-quota.json" | cut -c1-10)" = '-rw-------' ]
check "band --refresh reads agy's quota now (usage --json, then /quota from an older agy) and prints the Gemini line under the legacy one" $?
J A band --json | jq -e '.claude_enforcement.band == "green" and ([.providers[] | select(.bucket == "agy:google:default")
  | .quota.five_hour.remaining_pct == 71 and .quota.weekly.remaining_pct == 36 and .quota.stale == false and .band == "amber"] == [true])' >/dev/null
check "band --json carries the quota on agy:google:default and leaves Claude enforcement alone" $?
out=$(J A band --claude); [ "$out" = "$legacy" ] && [ "$(printf '%s\n' "$out" | wc -l | tr -d ' ')" = 1 ] && [ "$(agycalls)" = 1 ]
check "band --claude stays the legacy line alone and never refreshes" $?
J A band --refresh extra >/dev/null 2>&1; rc1=$?; J A band --refreshx >/dev/null 2>&1; rc2=$?
[ "$rc1" = 2 ] && [ "$rc2" = 2 ]; check "band --refresh takes no arguments; unknown flags still exit 2" $?
J A status | grep -q '^provider agy:google:default: amber'; check "status shows a tight Gemini quota" $?
grep -q '^Usage band: green (Claude: .* · 7d .*; agy: amber 5h 71% left, 7d 36% left, resets 2026-12-13 08:54 AEDT, ' "$tmp/A/handoffs/OPEN.md"
check "OPEN Usage band surfaces both Claude 7d and agy 5h/7d quota" $?
# Background refresh: at most once per interval, and status never waits for it.
rm -f "$JARVIS_HOME/agy-quota.tried"
JARVIS_AGY_QUOTA_REFRESH_MIN=15 J A status >/dev/null 2>&1
i=0; while [ "$(agycalls)" != 2 ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
JARVIS_AGY_QUOTA_REFRESH_MIN=15 J A status >/dev/null 2>&1; JARVIS_AGY_QUOTA_REFRESH_MIN=15 J A band --json >/dev/null 2>&1; sleep 0.5
[ "$(agycalls)" = 2 ]; check "status refreshes in the background once per JARVIS_AGY_QUOTA_REFRESH_MIN" $?
echo "$(( $(date +%s) - 1000 ))" > "$JARVIS_HOME/agy-quota.tried"
JARVIS_AGY_QUOTA_REFRESH_MIN=15 J A band --claude >/dev/null 2>&1; sleep 0.5
[ "$(agycalls)" = 2 ]; check "…and band --claude never starts one" $?
JARVIS_AGY_QUOTA_REFRESH_MIN=15 J A band >/dev/null 2>&1
i=0; while [ "$(agycalls)" != 3 ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
[ "$(agycalls)" = 3 ]; check "…band does once the interval has passed" $?
out=$(JARVIS_AGY_QUOTA_REFRESH_MIN=soon J A band 2>&1 >/dev/null)
printf '%s' "$out" | grep -q 'JARVIS_AGY_QUOTA_REFRESH_MIN must be integer minutes 0–1440; using 15'; check "an invalid refresh interval warns and uses 15" $?
sed -i.bak '$d' "$tmp/A/handoffs/jarvis.conf"; rm -f "$tmp/A/handoffs/jarvis.conf.bak"
mk A agyw agy gemini-4-neon-high
out=$(spawn A agyw 2>&1); rc=$?
[ "$rc" = 0 ] && [ "$(printf '%s\n' "$out" | grep -c 'provider warning:')" = 1 ] \
  && printf '%s' "$out" | grep -q 'agy:google:default: amber · gemini quota tightening (5h 71% left, 7d 36% left, resets 2026-12-13 08:54 AEDT)' \
  && grep -q '^worker: agy$' "$tmp/A/handoffs/briefs/agyw.md" && grep -q '^model: gemini-4-neon-high$' "$tmp/A/handoffs/briefs/agyw.md"
check "an agy spawn warns once with Gemini 5h/7d remaining and still spawns as asked" $?
jq '.gemini.weekly.remaining_pct = 10' "$JARVIS_HOME/agy-quota.json" > "$tmp/q" && mv "$tmp/q" "$JARVIS_HOME/agy-quota.json"
mk A agyr agy gemini-4-neon-high
out=$(spawn A agyr 2>&1); rc=$?
[ "$rc" != 0 ] && printf '%s' "$out" | grep -q 'agy quota is red' && printf '%s' "$out" | grep -q '7d 10% left' && printf '%s' "$out" | grep -q 'Codex'
check "red Gemini weekly quota refuses worker: agy and names Codex fallback" $?
jq '.gemini.five_hour.remaining_pct = 15 | .gemini.weekly.remaining_pct = 80' "$JARVIS_HOME/agy-quota.json" > "$tmp/q" && mv "$tmp/q" "$JARVIS_HOME/agy-quota.json"
out=$(spawn A agyr 2>&1); rc=$?
[ "$rc" != 0 ] && printf '%s' "$out" | grep -q 'agy quota is red' && printf '%s' "$out" | grep -q '5h 15% left'
check "…red Gemini 5h quota refuses worker: agy too" $?
out=$(spawn A agyr --force 2>&1); rc=$?
[ "$rc" = 0 ] && grep -q 'agy-quota-force' "$tmp/A/handoffs/.jarvis/audit.log"
check "…--force overrides red Gemini quota and logs to audit.log" $?
jq --argjson old "$(( $(date +%s) - 4000 ))" '.ts = $old' "$JARVIS_HOME/agy-quota.json" > "$tmp/q" && mv "$tmp/q" "$JARVIS_HOME/agy-quota.json"
mk A agys agy gemini-4-neon-high
out=$(spawn A agys 2>&1); rc=$?
[ "$rc" = 0 ]; check "…stale (>60 min) red Gemini quota fails open (does not refuse)" $?
[ "$(agycalls)" = 3 ]; check "spawn never runs agy" $?
rm -f "$JARVIS_HOME"/agy-quota.* "$tmp/agy/calls"
reset
fi

echo "nothing signalled"
alive=0; total=0
for p in $(cat "$procs"); do total=$((total + 1)); kill -0 "$p" 2>/dev/null && [ "$(ps -o stat= -p "$p" | cut -c1)" != Z ] && alive=$((alive + 1)); done
[ "$alive" = "$total" ] && { [ -n "$GROUPS_ONLY" ] || [ "$total" -gt 20 ]; }; check "every fake session process is still alive ($alive of $total)" $?

echo; [ "$fails" = 0 ] && echo "captest: all passed" || { echo "captest: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
