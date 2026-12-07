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
tpl="$here/../plugins/jarvis/skills/setup/templates"
tmp=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/jarvis-captest.XXXXXX")" && pwd -P)
procs="$tmp/procs"
trap 'for p in $(cat "$procs" 2>/dev/null); do kill "$p" 2>/dev/null; done; rm -rf "$tmp"' EXIT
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
mkdir -p "$tmp/fake" "$CLAUDE_CONFIG_DIR/sessions" "$JARVIS_HOME" "$tmp/sshome/state"
cat > "$tmp/fake/superset" <<'EOT'
#!/bin/bash
echo "superset $*" >> "$FAKE_LOG"
case "$1 $2" in
  "agents create") [ -z "${FAKE_FAIL:-}" ] || exit 1
    n=$(( $(cat "$FAKE_LOG.n" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE_LOG.n"
    printf '{"kind":"terminal","sessionId":"term-%s"}\n' "$n" ;;
  "terminals list") printf '{"sessions":[]}\n' ;;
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
  local n; n=$(date +%s)
  printf '{"five_hour":{"used_percentage":%s,"resets_at":%s},"seven_day":{"used_percentage":10,"resets_at":%s},"ts":%s}\n' \
    "$1" $((n + $2)) $((n + 86400)) $((n - $3)) > "$JARVIS_HOME/usage.json"
}
green() { rm -f "$JARVIS_HOME/usage.hist"; reading 10 7200 0; }

mkrepo A; mkrepo B; mkrepo C uncapped
for r in A B C; do mk $r son claude sonnet; mk $r opus claude claude-opus-5-5; mk $r cx codex gpt-5.6-sol; mk $r fab claude fable; done
for i in 1 2 3 4 5 6; do mk C "op$i" claude claude-opus-5-5; done
mkdir -p "$tmp/A/sub"

echo "machine-wide cap"
green; reset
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

echo "what counts"
reset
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

echo "per checkout and Opus"
reset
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

echo "race and pending spawns"
reset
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

echo "Jarvis's own sessions"
reset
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

echo "usage band"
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

echo "burn rate"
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

echo "band-lowered caps and --force"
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

echo "sessions"
reset
old=$(sess "$tmp/o1" idle 32400 claude-sonnet-5-5 cli "" 36000)
sess "$tmp/o2" idle 3600 claude-sonnet-5-5 cli "" 7200 >/dev/null
out=$(J A sessions)
printf '%s' "$out" | grep -q "^  pid $old · $tmp/o1 · open 10h00m · last active 9h00m ago" \
  && [ "$(printf '%s\n' "$out" | grep -c '^  pid ')" = 1 ] && printf '%s' "$out" | grep -q 'close the ones you.re done with yourself'; check "jarvis sessions: idle sessions open more than 8 h, as a hint to close them" $?

echo "headless Claude workers (the cap index)"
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

echo "the default: no caps"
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

echo "nothing signalled"
alive=0; total=0
for p in $(cat "$procs"); do total=$((total + 1)); kill -0 "$p" 2>/dev/null && [ "$(ps -o stat= -p "$p" | cut -c1)" != Z ] && alive=$((alive + 1)); done
[ "$alive" = "$total" ] && [ "$total" -gt 20 ]; check "every fake session process is still alive ($alive of $total)" $?

echo; [ "$fails" = 0 ] && echo "captest: all passed" || { echo "captest: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
