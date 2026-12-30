#!/usr/bin/env bash
# Offline end-to-end test of the headless host: the real shell bridge (bin/jarvis,
# lib/host-headless.sh and the modules it reaches) and the real supervisor
# (jarvis-headless.py), with eval/headless_fakes.py standing in for claude, codex,
# opencode and agy. Design G's acceptance groups, through handoffs/bin/jarvis:
#   HL01 runtime host selection · HL02 launch and argv for all four agents · HL03 the
#   two-stage launch · HL04 read, list and status of exited runs · HL05 resume by send,
#   and its refusals · HL06 keys and close · HL07 events · HL08 the watcher's alerts,
#   nudge and escalation · HL11 doctor, leftovers and merge's kept processes · HL12 the
#   external lead and the background watcher · HL13 a run found after the host changes,
#   missing pieces · HL14 private state, no git change, nothing left running.
# HL01's installer half is eval/installtest.sh; HL09/HL10 (budgets, caps, Fable) are
# eval/budgettest.sh, eval/captest.sh and eval/fabletest.sh.
#
# Throwaway repos under one temp folder, a private HOME, JARVIS_HOME, TMPDIR and CLI
# config, and a PATH of only the fakes, the tools jarvis needs and the system folders:
# no real agent CLI can be reached, and nothing calls a model. Every process the test
# starts (supervisors, fake CLIs, their children, sentinels, the watcher job) is recorded
# by PID and start time and stopped by it on exit, pass or fail. Watcher thresholds are
# reached by moving a run's recorded times back (fixture input), never by sleeping.
#
#   eval/headlesstest.sh
# `[ … ]; check "…" $?` reads the test's own status.
# shellcheck disable=SC2319,SC2016  # $? after a test is the point; $ in single quotes is literal text
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
here=$(cd "$(dirname "$0")" && pwd)
. "$here/groups.sh"; groups_main "$0" "$@"
tpl="$here/../plugins/jarvis/skills/setup/templates"
fakes="$here/headless_fakes.py"
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }
for c in jq python3 perl git; do
  command -v $c >/dev/null 2>&1 || { echo "headlesstest: skipped ($c not installed)"; echo "headlesstest: all passed"; exit 0; }
done
tmp=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/jarvis-headlesstest.XXXXXX")" && pwd -P)

# ---------------------------------------------------------------- cleanup, by recorded PID and start
alive() { [ -n "${2:-}" ] && [ "$(python3 -I "$fakes" lstart "$1" 2>/dev/null)" = "$2" ]; }   # $1 pid, $2 its start
reap_file() { # $1 = a file of "<pid> <start>" lines: each one still that process gets TERM, then KILL
  local p s
  [ -f "$1" ] || return 0
  while read -r p s; do alive "$p" "$s" && kill "$p" 2>/dev/null; done < "$1"
  sleep 0.2
  while read -r p s; do alive "$p" "$s" && kill -9 "$p" 2>/dev/null; done < "$1"
  return 0
}
cleanup() {
  local r d f
  for r in "$tmp"/r-*; do
    [ -f "$r/handoffs/bin/jarvis-headless.py" ] || continue
    for d in "$r"/handoffs/.jarvis/jobs/jb-*; do
      [ -d "$d" ] && python3 -I "$r/handoffs/bin/jarvis-headless.py" job-stop --root "$r" --job "${d##*/}" --grace 1 --reap 1 >/dev/null 2>&1
    done
    for d in "$r"/handoffs/.jarvis/headless/hl-*; do
      [ -d "$d" ] && python3 -I "$r/handoffs/bin/jarvis-headless.py" close --root "$r" --run "${d##*/}" --grace 1 --reap 1 >/dev/null 2>&1
    done
  done
  for f in "$tmp"/fk/kids/* "$tmp/sentinels"; do reap_file "$f"; done
}
trap 'cleanup; rm -rf "$tmp"' EXIT
sentinel() { # $1 = name, then argv words: a test-owned process nobody else should ever signal; prints its pid
  local p
  python3 -I -c 'import time; time.sleep(600)' "hl-sentinel" "$@" </dev/null >/dev/null 2>&1 &
  p=$!
  sleep 0.1
  echo "$p $(python3 -I "$fakes" lstart "$p")" >> "$tmp/sentinels"
  echo "$p"
}
sent_alive() { alive "$1" "$(awk -v p="$1" '$1 == p {print $2; exit}' "$tmp/sentinels")"; }
kid_of() { cut -d' ' -f1 "$HL_FAKE_DIR/kids/$1" 2>/dev/null; }                     # $1 = <slug>.<name>
kid_alive() { [ -f "$HL_FAKE_DIR/kids/$1" ] && alive $(cat "$HL_FAKE_DIR/kids/$1"); } # $1 = <slug>.<name>
# $1 run, $2 <slug>.<name>, $3 invocation (default 1): alive and written to the invocation's processes.json
# (the supervisor snapshots every 250 ms; describe's live view would report it earlier)
kid_seen() { kid_alive "$2" && jq -r '.procs[].pid' "handoffs/.jarvis/headless/$1/invocations/${3:-1}/processes.json" 2>/dev/null | grep -qx "$(kid_of "$2")"; }

# ---------------------------------------------------------------- a private machine
mkdir -p "$tmp/home" "$tmp/jh" "$tmp/t" "$tmp/fbin" "$tmp/fbin2" "$tmp/tools" "$tmp/fk/mode" "$tmp/fk/release" "$tmp/fk/kids"
python3 -I "$fakes" install "$tmp/fbin" || { echo "headlesstest: can't install the fakes"; exit 1; }
for c in claude codex agy; do cp "$tmp/fbin/$c" "$tmp/fbin2/$c"; done   # a PATH without opencode
for c in jq python3 perl git; do ln -s "$(command -v $c)" "$tmp/tools/$c"; done
ln -s "$BASH" "$tmp/tools/bash"   # handoffs/bin/jarvis re-runs itself (`#!/usr/bin/env bash`): on this same bash
export PATH="$tmp/fbin:$tmp/tools:/usr/bin:/bin:/usr/sbin:/sbin"
for c in claude codex opencode agy; do
  [ "$(command -v $c)" = "$tmp/fbin/$c" ] || { echo "headlesstest: $c doesn't resolve to the fake: refusing to run"; exit 1; }
done
export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" TMPDIR="$tmp/t" CLAUDE_CONFIG_DIR="$tmp/home/.claude" CODEX_HOME="$tmp/codex" \
  JARVIS_MODELS_REFRESH_H=0 HL_FAKE_DIR="$tmp/fk" SUPERSET_HOME_DIR="$tmp/sshome" \
  GIT_AUTHOR_NAME=headlesstest GIT_AUTHOR_EMAIL=headlesstest@example.invalid \
  GIT_COMMITTER_NAME=headlesstest GIT_COMMITTER_EMAIL=headlesstest@example.invalid GIT_CONFIG_NOSYSTEM=1
unset TYPESAFE_API_KEY TMUX TMUX_PANE ULTRON_SESSION_ID REX_BLOCK SUPERSET_WORKSPACE_ID SUPERSET_TERMINAL_ID SUPERSET_PANE_ID \
  SUPERSET_TAB_ID JARVIS_HOST JARVIS_LOCK_DIR JARVIS_ROLE JARVIS_RUN JARVIS_BRIEF JARVIS_OPEN JARVIS_OWNER \
  JARVIS_LEAD_LAUNCHED_AGENT JARVIS_SPAWN_LEASE JARVIS_VERIFY_CONTEXT CLAUDECODE CLAUDE_CODE_SESSION_ID \
  CLAUDE_CODE_ENTRYPOINT CLAUDE_CODE_SSE_PORT CLAUDE_PROJECT_DIR CLAUDE_ENV_FILE ANTIGRAVITY_AGENT OPENCODE \
  CODEX_THREAD_ID CODEX_SHELL CODEX_SESSION_ID OPENCODE_SESSION_ID ANTHROPIC_MODEL ANTHROPIC_DEFAULT_OPUS_MODEL \
  ANTHROPIC_DEFAULT_SONNET_MODEL ANTHROPIC_DEFAULT_HAIKU_MODEL ANTHROPIC_SMALL_FAST_MODEL CLAUDE_CODE_SUBAGENT_MODEL \
  DISABLE_PROMPT_CACHING JARVIS_HEADLESS_PREPARE_SEC
mkdir -p "$CLAUDE_CONFIG_DIR/sessions"
now=$(date +%s)
echo "{\"five_hour\":{\"used_percentage\":10,\"resets_at\":$((now + 4 * 3600))},\"ts\":$now}" > "$JARVIS_HOME/usage.json"

mkrepo() { # $1 = name, then jarvis.conf lines: a fresh checkout set up as jarvis:setup leaves it; cd's into it
  local r="$tmp/r-$1" l
  shift
  mkdir -p "$r" && cd "$r" || exit 1
  git init -q && cp -R "$tpl/handoffs" . && cp "$tpl/AGENTS.md" AGENTS.md \
    && printf 'handoffs/.jev/\nhandoffs/.jarvis/\nhandoffs/jarvis.local.conf\n' > .gitignore \
    && sed -e 's/{{MAX_CLAUDE}}/50/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf \
    && printf 'JARVIS_MAX_CLAUDE_GLOBAL=50 JARVIS_MAX_OPUS=50 JARVIS_AMBER_GLOBAL=50 JARVIS_AMBER_OPUS=50\nJARVIS_BATCH_SEC=0 JARVIS_PUSH=0 JARVIS_STOP_GRACE=2\n' >> handoffs/jarvis.conf \
    || exit 1
  for l; do printf '%s\n' "$l" >> handoffs/jarvis.conf; done
  git add -A && git commit -qm init || exit 1
}
conf() { printf '%s\n' "$@" >> handoffs/jarvis.conf; }   # later lines win
J() { "$BASH" handoffs/bin/jarvis "$@"; }
HLP() { python3 -I handoffs/bin/jarvis-headless.py "$@"; }
hdesc() { HLP describe --root "$(pwd -P)" --run "$1" 2>/dev/null | jq -r "$2"; }   # $1 run, $2 jq path
until_() { # $1 = tenths of a second at most, then a command: until it passes
  local n=$1 i=0
  shift
  until "$@"; do i=$((i + 1)); [ $i -ge "$n" ] && return 1; sleep 0.1; done
}
phase_at() { # $1 run, $2 invocation, $3 phase. An ended turn counts once its supervisor is gone too: it
  # records the end first, then writes the "ended" event, and a resume is refused until it has exited
  case "$3" in
    exited|interrupted) [ "$(hdesc "$1" '"\(.invocation) \(.phase) \(.supervisor.alive)"')" = "$2 $3 false" ] ;;
    *) [ "$(hdesc "$1" '"\(.invocation) \(.phase)"')" = "$2 $3" ] ;;
  esac
}
hwait() { until_ 250 phase_at "$1" "${3:-1}" "$2"; }                         # $1 run, $2 phase, $3 invocation (1)
mk() { # $1 slug, $2 worker, $3 model, $4 effort: a brief in handoffs/briefs/
  { printf '# %s\nworker: %s\nmodel: %s\n' "$1" "$2" "$3"; [ -n "${4:-}" ] && printf 'effort: %s\n' "$4"
    printf '\n## Goal\nA headlesstest fixture.\n\n## Scope\n- May touch: `work/%s.txt`\n' "$1"; } > "handoffs/briefs/$1.md"
}
mode() { printf '%s\n' "$2" > "$HL_FAKE_DIR/mode/$1"; }   # $1 = <slug> or <slug>.<invocation>, $2 = the fake's mode
release() { : > "$HL_FAKE_DIR/release/$1"; }
tid() { sed -n 's/.*terminal: \([^ ]*\).*/\1/p' "handoffs/briefs/$1.md" | head -n 1; }
reg() { sed -n "s/^$2: //p" "handoffs/.jarvis/runs/$1" | head -n 1; }   # $1 run, $2 key
spawn() { # $1 slug, then spawn's flags: its run id on stdout, spawn's output in $tmp/out, its exit in $tmp/rc
  local s=$1 rc=0
  shift
  J spawn "handoffs/briefs/$s.md" "$@" > "$tmp/out" 2>&1 || rc=$?
  echo $rc > "$tmp/rc"
  [ $rc = 0 ] && tid "$s"
}
call() { # $1 slug, $2 invocation, $3 jq expression: from that turn's record in calls.jsonl
  jq -rs --arg s "$1" --arg i "$2" "map(select(.slug == \$s and .invocation == \$i)) | first | $3" "$HL_FAKE_DIR/calls.jsonl" 2>/dev/null
}
ncalls() { jq -r --arg s "$1" 'select(.slug == $s) | .invocation' "$HL_FAKE_DIR/calls.jsonl" 2>/dev/null | grep -c .; }   # $1 slug
ncalls_here() { jq -r --arg s "$1" --arg d "$(pwd -P)" 'select(.slug == $s and .cwd == $d) | .invocation' "$HL_FAKE_DIR/calls.jsonl" 2>/dev/null | grep -c .; }   # $1 slug: in this repo only
events() { jq -r '"\(.kind) \(.invocation) \(.generation)"' "handoffs/.jarvis/events/$1.jsonl" 2>/dev/null; }      # $1 slug
backdate() { # $1 run, $2 key (started | ended), $3 seconds: the helper's record of the run moved back (a fixture)
  local f="handoffs/.jarvis/headless/$1/current.json"
  jq --arg k "$2" --argjson s "$3" '.[$k] = (.[$k] - $s)' "$f" > "$f.t" && chmod 600 "$f.t" && mv "$f.t" "$f"
}
modeof() { python3 -I -c 'import os, sys; print(oct(os.lstat(sys.argv[1]).st_mode & 0o777))' "$1"; }
tick() { J watch --once 2>&1; }
pending_tok() { J status 2>/dev/null | sed -n 's/.*jarvis watch --ack \([0-9]*\)).*/\1/p' | head -n 1; }
done_handoff() { [ "$(sed -n 's/^status: //p' "handoffs/hf-$1.md" 2>/dev/null)" = "$2" ]; }   # $1 slug, $2 status

sh_() { printf '%s' "$1" | cut -c1-8; }

if group "HL01 host selection at runtime"; then
mkrepo sel
J doctor 2>/dev/null | grep -q '^terminals on headless:'; check "no Superset, Ultron or tmux around: headless, the last default" $?
TMUX=/tmp/hl-fake-tmux,1,0 J doctor 2>/dev/null | grep -q '^terminals on tmux:'; check "inside tmux: tmux, as before" $?
SUPERSET_WORKSPACE_ID=ws TMUX=/tmp/hl-fake-tmux,1,0 J doctor 2>/dev/null | grep -q '^terminals on superset:'; check "Superset before tmux, as before" $?
ULTRON_SESSION_ID=u1 TMUX=/tmp/hl-fake-tmux,1,0 J doctor 2>/dev/null | grep -q '^terminals on ultron:'; check "Ultron before tmux, as before" $?
conf JARVIS_HOST=headless
TMUX=/tmp/hl-fake-tmux,1,0 SUPERSET_WORKSPACE_ID=ws J doctor 2>/dev/null | grep -q '^terminals on headless:'; check "JARVIS_HOST=headless wins inside a terminal host" $?
fi

if group "HL02-HL06, HL13, HL14: one checkout's runs"; then
echo "HL02 launch: all four agents, their argv, environment, attachments and scratch"
mkrepo main JARVIS_HOST=headless
J start >/dev/null 2>&1
head0=$(git rev-parse HEAD)
mkdir -p "$tmp/att dir"
att="$tmp/att dir/it's \$(touch PWNED) \`touch PWNED2\` & a;b|c.txt"
: > "$att"
mk l-claude claude claude-sonnet-5-5 high
mk l-codex codex gpt-5.6-sol high
mk l-opencode opencode opencode/big-pickle high
mk l-agy agy gemini-4-neon-high ""
for a in claude codex opencode agy; do
  s=l-$a
  id=$(CLAUDECODE=1 CLAUDE_CODE_SESSION_ID=lead-session TMUX=/tmp/hl-fake-tmux,1,0 TMUX_PANE=%9 SUPERSET_TERMINAL_ID=t-lead \
    ULTRON_SESSION_ID=u-lead JARVIS_LEAD_LAUNCHED_AGENT=codex spawn "$s" --attach "$att")
  echo "$id" > "$tmp/id-$s"
  case "$id" in hl-????????????????) hwait "$id" exited ;; *) false ;; esac
  check "$a: spawned headless ($id), its turn exited" $?
  [ "$(call "$s" 1 '.error')" = null ]; check "$a: the fake took its argv (no unexpected flag)" $?
  case $a in
    claude) [ "$(call "$s" 1 '"\(.model) \(.effort) \(.resume)"')" = "claude-sonnet-5-5 high false" ] \
              && [ "$(call "$s" 1 .session)" = "$(cat "handoffs/.jarvis/sessions/$id")" ] ;;
    codex) [ "$(call "$s" 1 '"\(.model) \(.effort) \(.resume)"')" = "gpt-5.6-sol high false" ] ;;
    opencode) [ "$(call "$s" 1 '"\(.model) \(.effort) \(.resume)"')" = "opencode/big-pickle null false" ] ;;
    agy) [ "$(call "$s" 1 '"\(.model) \(.effort) \(.resume)"')" = "gemini-4-neon-high null false" ] ;;
  esac
  check "$a: model and effort as the brief says (none for opencode, none beside agy's -high), no resume flag" $?
  if [ $a = claude ]; then
    [ "$(call "$s" 1 .permissions)" = auto ] && call "$s" 1 .deny | grep -q '^Bash(git commit \*),.*Bash(git stash \*)' \
      && call "$s" 1 .prompt | grep -q 'name it in your handoff'
    check "claude: auto mode, Jarvis's git commands denied, told to report a refusal" $?
  fi
  [ "$(call "$s" 1 '"\(.cwd)|\(.stdin_null)"')" = "$(pwd -P)|true" ]; check "$a: runs in the checkout, stdin at EOF" $?
  [ "$(call "$s" 1 '.env | "\(.JARVIS_ROLE) \(.JARVIS_RUN) \(.JARVIS_BRIEF) \(.JARVIS_HEADLESS_EVENTS) \(.JARVIS_HEADLESS_INVOCATION) \(.FORCE_PROMPT_CACHING_5M)"')" \
    = "worker $id handoffs/briefs/$s.md 1 1 1" ] \
    && call "$s" 1 '.env.JARVIS_HEADLESS_GENERATION' | grep -Eqx '[0-9a-f]{16}'
  check "$a: worker role, its run, brief, invocation and generation; the 5-minute cache" $?
  [ "$(call "$s" 1 '[.env | (.CLAUDECODE, .CLAUDE_CODE_SESSION_ID, .TMUX, .TMUX_PANE, .SUPERSET_TERMINAL_ID, .ULTRON_SESSION_ID, .JARVIS_LEAD_LAUNCHED_AGENT)] | map(select(. != null)) | length')" = 0 ]
  check "$a: the lead's Claude session, tmux, Superset and Ultron ids aren't inherited" $?
  sc=$(call "$s" 1 .scratch)
  [ "$sc" = "$(call "$s" 1 .env.JARVIS_HEADLESS_SCRATCH)" ] && [ -d "$sc" ] \
    && case "$sc" in "$(pwd -P)/handoffs/.jarvis/headless/$id/invocations/1/scratch") true ;; *) false ;; esac
  check "$a: the prompt names its scratch folder, the one in JARVIS_HEADLESS_SCRATCH" $?
  p=$(call "$s" 1 .prompt)
  case "$p" in "You are a Jarvis worker. Read AGENTS.md, then do the task in handoffs/briefs/$s.md."*" Read this attached file first: $att") true ;; *) false ;; esac
  check "$a: the attachment's name, quotes, \$() and backticks and all, is one piece of the prompt" $?
  [ "$(events "$s" | awk '{print $1}' | tr '\n' ' ')" = "$( [ $a = opencode ] && echo 'working ended ' || echo 'working stop ended ')" ] \
    && [ "$(events "$s" | awk -v g="$(call "$s" 1 .env.JARVIS_HEADLESS_GENERATION)" '$2 != 1 || $3 != g' | grep -c .)" = 0 ]; rc=$?
  check "$a: events working, $( [ $a = opencode ] && echo 'no stop for its step_finish' || echo stop), ended, each with its invocation and generation" $rc
  J read "$id" 20 2>/dev/null | grep -q "^=== invocation 1 · $a/" && J read "$(printf '%s' "$id" | cut -c1-10)" 3 2>/dev/null | grep -q '· exited 0 ·'
  check "$a: jarvis read shows the invocation's boundaries and its exit (a short id works)" $?
done
[ ! -e PWNED ] && [ ! -e PWNED2 ] && [ ! -e "$tmp/att dir/PWNED" ]; check "no command in an attachment's name ran" $?
[ ! -e "$CODEX_HOME/config.toml" ]; check "a headless codex writes nothing into the user's Codex config" $?
[ "$(grep -c '· term hl-' handoffs/OPEN.md)" = 4 ]; check "OPEN.md lists the four runs" $?
st=$(J status 2>/dev/null)
ok4=0
for a in claude codex opencode agy; do
  id=$(cat "$tmp/id-l-$a")
  printf '%s\n' "$st" | grep -q "worker run $id · invocation 1 · exited (0) · resume: available" \
    && printf '%s\n' "$st" | grep -q "log: $(pwd -P)/handoffs/.jarvis/headless/$id/log.txt" || ok4=1
done
[ $ok4 = 0 ] && ! printf '%s\n' "$st" | grep -q 'workers still at it'
check "status: each run's invocation, exit, resume and log path; none 'still at it'" $?
printf '%s\n' "$st" | grep -A6 "worker run $(cat "$tmp/id-l-codex")" | grep -q '^        === invocation 1 · exited 0'; check "status: a run's last log lines" $?
lst=$(HLP list --root "$(pwd -P)" | jq -r '.runs[].run' | sort)
[ "$lst" = "$(cat "$tmp"/id-l-* | sort)" ]; check "exited runs stay listed until they're closed" $?

echo "HL03 the two-stage launch"
mk t-probe claude claude-sonnet-5-5 high; mode t-probe probe
id=$(spawn t-probe) && hwait "$id" exited && [ "$(call t-probe 1 '"\(.probe_record) \(.probe_open)"')" = "true true" ]
check "the CLI starts only after its run record and OPEN.md line exist" $?
[ -z "$(ls "$JARVIS_HOME/spawning" 2>/dev/null)" ]; check "…and its pending cap slot went once it started" $?
mk t-hold codex gpt-5.6-sol high; mode t-hold hold
s0=$(date +%s); id=$(spawn t-hold); s1=$(date +%s)
[ -n "$id" ] && [ $((s1 - s0)) -lt 15 ] && [ "$(hdesc "$id" .cli.alive)" = true ]; check "\$(jarvis spawn) returns promptly while the turn runs on" $?
release t-hold; hwait "$id" exited; check "…and the turn ends when the fake is released" $?
mk t-twin codex gpt-5.6-sol high
J spawn handoffs/briefs/t-twin.md > "$tmp/tw1" 2>&1 & p1=$!
J spawn handoffs/briefs/t-twin.md > "$tmp/tw2" 2>&1 & p2=$!
wait $p1; r1=$?; wait $p2; r2=$?
i1=$(sed -n 's/^headless run \(hl-[0-9a-f]*\):.*/\1/p' "$tmp/tw1"); i2=$(sed -n 's/^headless run \(hl-[0-9a-f]*\):.*/\1/p' "$tmp/tw2")
[ $r1 = 0 ] && [ $r2 = 0 ] && [ -n "$i1" ] && [ -n "$i2" ] && [ "$i1" != "$i2" ] && [ -f "handoffs/.jarvis/runs/$i1" ] && [ -f "handoffs/.jarvis/runs/$i2" ]
check "two spawns of one brief at once: two runs, two ids" $?
mk t-crash codex gpt-5.6-sol high; mode t-crash crash
id=$(spawn t-crash) && hwait "$id" exited && [ "$(hdesc "$id" .exit_code)" = 2 ] \
  && J status 2>/dev/null | grep -q "worker run $id · invocation 1 · exited (2)"
check "an immediate nonzero exit is recorded as it was (exited (2))" $?
mk t-ro claude claude-sonnet-5-5 high
chmod 444 handoffs/briefs/t-ro.md
spawn t-ro >/dev/null
chmod 644 handoffs/briefs/t-ro.md
ro=$(grep -l '^brief: handoffs/briefs/t-ro.md$' handoffs/.jarvis/runs/hl-* 2>/dev/null | head -n 1); ro=${ro##*/}
[ "$(cat "$tmp/rc")" != 0 ] && grep -q 'spawn failed on headless: recording the run failed' "$tmp/out" && [ -n "$ro" ] \
  && [ "$(reg "$ro" state)" = closed ] && ! grep -q "term $ro " handoffs/OPEN.md && [ "$(ncalls t-ro)" = 0 ]
check "a launch whose recording fails: refused, its run closed, no OPEN line, no CLI ever started" $?
[ -z "$(ls "$JARVIS_HOME/spawning" 2>/dev/null)" ] && ! ls "$JARVIS_HOME/headless-active/" 2>/dev/null | grep -q "\.$ro\." \
  && [ "$(hdesc "$ro" '"\(.phase) \(.supervisor.alive) \(.cli.pid)"')" = "closed false null" ]
check "…its cap slot given back, no cap index entry, its supervisor gone" $?
mk t-exp codex gpt-5.6-sol high
out=$(JARVIS_HEADLESS_PREPARE_SEC=0.5 HLP prepare --root "$(pwd -P)" --agent codex --brief handoffs/briefs/t-exp.md --model gpt-5.6-sol --prompt "never activated")
ex=$(printf '%s' "$out" | jq -r .run)
until_ 100 phase_at "$ex" 1 closed && [ "$(hdesc "$ex" .supervisor.alive)" = false ] && [ "$(ncalls t-exp)" = 0 ]
check "a prepared invocation nobody activates gives up at its deadline: closed, no CLI" $?

echo "HL04 read, list and status, whatever the stream holds"
mk t-big codex gpt-5.6-sol high; mode t-big big
id=$(spawn t-big) && hwait "$id" exited; check "a 1.5 MiB line, invalid UTF-8, unknown and partial records: the turn still ends" $?
inv="handoffs/.jarvis/headless/$id/invocations/1"
[ "$(wc -c < "$inv/stdout.jsonl" | tr -d ' ')" -gt 1572864 ] && grep -q '"partial$' "$inv/stdout.jsonl"; check "…the raw stdout keeps every byte" $?
J read "$id" 40 > "$tmp/big.log" 2>&1 && grep -q 'stdout line over 1 MiB not parsed' "$tmp/big.log" && grep -q '^\[stdout\] this is not json at all' "$tmp/big.log" \
  && grep -q 'fake codex did invocation 1' "$tmp/big.log" && [ "$(wc -c < "handoffs/.jarvis/headless/$id/log.txt" | tr -d ' ')" -lt 100000 ]
check "…the rendered log notes the cut line and the non-JSON one, and stays small" $?
mk t-inter agy gemini-4-neon-high ""; mode t-inter interleave
id=$(spawn t-inter) && hwait "$id" exited && J read "$id" 30 2>/dev/null | grep -q '^\[stderr\] err line 2' && J read "$id" 30 2>/dev/null | grep -q '^out line 2'
check "stdout and stderr in turns both reach the log" $?
mk t-nosid codex gpt-5.6-sol high; mode t-nosid nosession
nosid=$(spawn t-nosid) && hwait "$nosid" exited \
  && J status 2>/dev/null | grep -q "worker run $nosid · invocation 1 · exited (0) · resume: no usable native session id (no session id in the stream)"
check "a run with no session id: status says why it can't be resumed" $?

echo "HL05 resume by jarvis send"
text=$(printf -- '-q1: use "A" & $(touch PWNED3) `touch PWNED4` it'"'"'s fine\nsecond line')
mk r-claude claude claude-sonnet-5-5 high
mk r-codex codex gpt-5.6-sol high
mk r-opencode opencode opencode/big-pickle ""
mk r-agy agy gemini-4-neon-high ""
for a in claude codex opencode agy; do
  s=r-$a
  mode "$s.1" "handoff blocked"; mode "$s.2" "handoff done"
  id=$(spawn "$s") && hwait "$id" exited && done_handoff "$s" blocked; check "$a: the first turn hands off blocked" $?
  out=$(J send "$id" "$text" 2>&1); rc=$?
  [ $rc = 0 ] && printf '%s' "$out" | grep -q "^resumed $id: invocation 2 started (pid [0-9]*)"; check "$a: jarvis send resumes it: invocation 2 acknowledged" $?
  hwait "$id" exited 2 && done_handoff "$s" done; check "$a: the resumed turn answers with its done handoff" $?
  sess1=$( [ $a = claude ] && call "$s" 1 .session || cat "$HL_FAKE_DIR/sessions/$s")
  [ "$(call "$s" 2 '"\(.resume) \(.resume_ok)"')" = "true true" ] && [ "$(call "$s" 2 .session)" = "$sess1" ]; check "$a: it resumed exactly the first turn's conversation" $?
  if [ $a = claude ]; then
    [ "$(call "$s" 2 '"\(.permissions) \(.deny)"')" = "$(call "$s" 1 '"\(.permissions) \(.deny)"')" ] && [ "$(call "$s" 2 .permissions)" = auto ]
    check "claude: the resumed turn has the first one's permissions" $?
    cp handoffs/jarvis.conf "$tmp/conf.perm"; echo JARVIS_WORKER_PERMISSIONS=full >> handoffs/jarvis.conf
    mk r-full claude claude-sonnet-5-5 high; full=$(spawn r-full) && hwait "$full" exited
    [ "$(call r-full 1 '"\(.permissions) \(.deny)"')" = "full null" ] && ! call r-full 1 .prompt | grep -q 'permission check'
    check "claude: JARVIS_WORKER_PERMISSIONS=full skips the checks, as before" $?
    J close "$full" >/dev/null 2>&1
    cp "$tmp/conf.perm" handoffs/jarvis.conf
  fi
  [ "$(call "$s" 2 .prompt)" = "$text" ]; check "$a: the message, leading hyphen, newline, quotes and all, arrived as one argument" $?
  [ "$(grep -c "^brief: handoffs/briefs/$s.md$" handoffs/.jarvis/runs/hl-*  | awk -F: '{n += $NF} END {print n}')" = 1 ] \
    && [ "$(grep -c "term $id " handoffs/OPEN.md)" = 1 ] && [ "$(grep -c '^started:' "handoffs/briefs/$s.md")" = 1 ] \
    && [ "$(reg "$id" state) $(reg "$id" headless_invocation)" = "running 2" ]
  check "$a: the same run (one record, one OPEN line, one started: line), now at invocation 2" $?
done
[ ! -e PWNED3 ] && [ ! -e PWNED4 ]; check "no command in the message ran" $?

mk r-busy codex gpt-5.6-sol high; mode r-busy.2 hold; mode r-busy.4 ok
busy=$(spawn r-busy) && hwait "$busy" exited && J send "$busy" "go on" >/dev/null 2>&1 && hwait "$busy" running 2
check "a resumed turn that holds is running" $?
out=$(J send "$busy" "and again" 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q 'invocation 2 is running' && [ "$(ncalls r-busy)" = 2 ]; check "busy: a send while the turn runs is refused, nothing launched" $?
out=$(J send "$busy" --keys tab 2>&1); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | grep -q 'takes one key, esc or ctrl+c' && [ "$(hdesc "$busy" .cli.alive)" = true ]; check "--keys tab: refused, nothing signalled" $?
J send "$busy" --keys esc,esc >/dev/null 2>&1; [ $? = 1 ] && [ "$(hdesc "$busy" .cli.alive)" = true ]; check "--keys esc,esc (two keys): refused too" $?
# interrupt returns once the CLI is gone; its supervisor records the phase a moment later
out=$(J send "$busy" --keys esc 2>&1) && printf '%s' "$out" | grep -q "^interrupted $busy" && hwait "$busy" interrupted 2 && [ "$(hdesc "$busy" .exit_code)" = 130 ]
check "--keys esc interrupts the running turn (interrupted, 130)" $?
J send "$busy" --keys ctrl+c >/dev/null 2>&1; [ $? = 5 ]; check "…and with no turn running there is nothing to interrupt (exit 5)" $?
mode r-busy.3 ok
J send "$busy" "after the interrupt" >/dev/null 2>&1 && hwait "$busy" exited 3; check "an interrupted run takes the next message" $?

mk r-race codex gpt-5.6-sol high; mode r-race.2 hold; mode r-race.3 hold
race=$(spawn r-race) && hwait "$race" exited
J send "$race" "first" > "$tmp/s1" 2>&1 & p1=$!
J send "$race" "second" > "$tmp/s2" 2>&1 & p2=$!
wait $p1; r1=$?; wait $p2; r2=$?
[ $((r1 == 0)) -ne $((r2 == 0)) ] && [ "$(ncalls r-race)" = 2 ]; check "two sends at once: one invocation launched, the other refused" $?
release r-race; hwait "$race" exited 2

out=$(J send "$nosid" "hello" 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q "can't be resumed: no usable native session id" && [ "$(ncalls t-nosid)" = 1 ]
check "no session id: refused, with spawn --after as the way on" $?
mk r-bad codex gpt-5.6-sol high; mode r-bad badsession
bad_=$(spawn r-bad) && hwait "$bad_" exited && ! J send "$bad_" "hello" >/dev/null 2>&1 && [ "$(ncalls r-bad)" = 1 ] \
  && [ "$(hdesc "$bad_" .session_error)" = "malformed session id in thread.started" ]
check "a malformed session id: never resumed" $?
mk r-conf codex gpt-5.6-sol high; mode r-conf conflict
cf=$(spawn r-conf) && hwait "$cf" exited && ! J send "$cf" "hello" >/dev/null 2>&1 && [ "$(ncalls r-conf)" = 1 ]
check "two contradictory session ids: never resumed" $?
mk r-desc codex gpt-5.6-sol high; mode r-desc.1 child-hold
desc=$(spawn r-desc) && until_ 100 kid_seen "$desc" r-desc.child && release r-desc && hwait "$desc" exited \
  && until_ 100 eval '[ "$(hdesc "$desc" .supervisor.alive)" = false ]'   # phase exited comes first: a live supervisor is "busy", not "owned processes"
out=$(J send "$desc" "hello" 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q "owned processes still run: $(kid_of r-desc.child)" && [ "$(ncalls r-desc)" = 1 ]
check "a descendant of the last turn still runs: refused until it's dealt with" $?
mk r-budget codex gpt-5.6-sol high
bu=$(spawn r-budget) && hwait "$bu" exited && printf 'paused: %s\n' "$(date +%s)" >> "handoffs/.jarvis/runs/$bu"
out=$(J send "$bu" "hello" 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q 'its budget stopped it (paused)' && [ "$(ncalls r-budget)" = 1 ]; check "paused by its budget: refused" $?
J close "$bu" >/dev/null 2>&1
out=$(J send "$bu" "hello" 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q "$bu is closed, so it takes no new turn" && [ "$(ncalls r-budget)" = 1 ]; check "closed: refused" $?
mk r-root codex gpt-5.6-sol high
rt=$(spawn r-root) && hwait "$rt" exited
f="handoffs/.jarvis/headless/$rt/current.json"; cp -p "$f" "$tmp/cur.keep"
jq '.root = "/elsewhere"' "$f" > "$f.t" && chmod 600 "$f.t" && mv "$f.t" "$f"
out=$(J send "$rt" "hello" 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q "not this checkout's run" && [ "$(ncalls r-root)" = 1 ]; check "state that names another checkout: refused before any launch" $?
cp -p "$tmp/cur.keep" "$f"
mk r-fail agy gemini-4-neon-high ""; mode r-fail.2 fail
fl=$(spawn r-fail) && hwait "$fl" exited && J send "$fl" "hello" >/dev/null 2>&1 && hwait "$fl" exited 2 && sleep 1
[ "$(hdesc "$fl" .exit_code)" = 1 ] && [ "$(ncalls r-fail)" = 2 ] && [ "$(hdesc "$fl" '.result.diagnostics[0].kind')" = quota ]
check "a resumed turn that fails is recorded as failed; no automatic retry" $?
mk r-sc codex gpt-5.6-sol high; mode r-sc.2 hold
sc=$(spawn r-sc) && hwait "$sc" exited
J send "$sc" "racing the close" >/dev/null 2>&1 & p1=$!
J close "$sc" >/dev/null 2>&1 & p2=$!
wait $p1; wait $p2
J close "$sc" >/dev/null 2>&1   # if the send won, this closes what it started
[ "$(hdesc "$sc" '"\(.phase) \(.cli.alive) \(.supervisor.alive)"')" = "closed false false" ] && [ "$(reg "$sc" state)" = closed ]
check "a send racing a close: the run ends closed with nothing of it running" $?

echo "HL06 close"
id=$(cat "$tmp/id-l-codex")
J close "$id" >/dev/null 2>&1 && J close "$id" >/dev/null 2>&1; check "close is idempotent" $?
[ -s "handoffs/.jarvis/headless/$id/log.txt" ] && [ -f "handoffs/.jarvis/headless/$id/invocations/1/stdout.jsonl" ] && grep -q '=== run closed' "handoffs/.jarvis/headless/$id/log.txt" \
  && ! grep -q "term $id " handoffs/OPEN.md && [ "$(reg "$id" state)" = closed ] && ! HLP list --root "$(pwd -P)" | jq -e --arg r "$id" '.runs[] | select(.run == $r)' >/dev/null
check "…keeps the log and raw output, drops the OPEN line and the listing" $?
s1=$(sentinel unrelated)
mk c-mm codex gpt-5.6-sol high; mode c-mm child-hold
mm=$(spawn c-mm) && until_ 100 kid_seen "$mm" c-mm.child && release c-mm && hwait "$mm" exited
pf="handoffs/.jarvis/headless/$mm/invocations/1/processes.json"
jq --argjson p "$s1" '.procs += [{pid: $p, start: "Mon_Jan__1_00:00:00_2001", uid: (.cli.uid), ppid: 1, depth: 1, source: "test", alive: true}]' "$pf" > "$pf.t" \
  && chmod 600 "$pf.t" && mv "$pf.t" "$pf"
J close "$mm" >/dev/null 2>&1 && ! kid_alive c-mm.child && sent_alive "$s1"
check "close stops the recorded child; a recorded PID whose start time doesn't match is left alone" $?
mk c-sym codex gpt-5.6-sol high
sy=$(spawn c-sym) && hwait "$sy" exited
o="handoffs/.jarvis/headless/$sy/invocations/1/owner.json"; mv "$o" "$o.real"; ln -s owner.json.real "$o"
out=$(J close "$sy" 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q 'refusing a symlinked control file' && sent_alive "$s1"; check "a symlinked owner record: close refuses, signals nothing" $?
rm "$o"; mv "$o.real" "$o"
J close "$sy" >/dev/null 2>&1 && [ "$(hdesc "$sy" .phase)" = closed ]; check "…and closes once the record is sound again" $?
conf JARVIS_REAP=0
mk c-reap codex gpt-5.6-sol high; mode c-reap "child-hold stubborn"
rp=$(spawn c-reap) && until_ 100 kid_seen "$rp" c-reap.child
out=$(J close "$rp" 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q "pid $(kid_of c-reap.child) still running after close (JARVIS_REAP=0)" && kid_alive c-reap.child \
  && [ "$(hdesc "$rp" '"\(.phase) \(.cli.alive)"')" = "closing false" ] && [ "$(reg "$rp" headless_phase)" = closing ]
check "JARVIS_REAP=0 and a child that ignores TERM: close says so, the run stays closing" $?
J doctor 2>/dev/null | grep -q "$(printf '%s' "$rp" | cut -c1-8) · c-reap · CLOSING: a close left pid $(kid_of c-reap.child) running"; check "doctor shows it CLOSING" $?
conf JARVIS_REAP=1
J close "$rp" >/dev/null 2>&1 && ! kid_alive c-reap.child && [ "$(hdesc "$rp" .phase)" = closed ]; check "with JARVIS_REAP=1 a second close ends it (KILL after the grace)" $?

echo "HL13 another host, missing pieces"
id=$(cat "$tmp/id-l-agy")
conf JARVIS_HOST=tmux
J read "$id" 5 2>/dev/null | grep -q '=== invocation 1'; check "on tmux now: jarvis read still finds the headless run" $?
out=$(J send "$id" --keys tab 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'takes one key'; check "…send goes to the headless run too" $?
J close "$id" >/dev/null 2>&1 && [ "$(hdesc "$id" .phase)" = closed ]; check "…and so does close" $?
conf JARVIS_HOST=headless
out=$(J close hl-0123456789abcdef 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q 'no headless run of this checkout (nothing closed)' && [ ! -e handoffs/.jarvis/runs/hl-0123456789abcdef ]
check "an unknown hl- id: nothing closed, no record made up" $?
mk x-help codex gpt-5.6-sol high
mv handoffs/bin/jarvis-headless.py "$tmp/helper.keep"
spawn x-help >/dev/null
mv "$tmp/helper.keep" handoffs/bin/jarvis-headless.py
[ "$(cat "$tmp/rc")" != 0 ] && grep -q 're-run jarvis:setup, which copies jarvis-headless.py (nothing launched)' "$tmp/out" && [ "$(ncalls x-help)" = 0 ]
check "no helper: an actionable error, nothing launched" $?
mk x-oc opencode opencode/big-pickle ""
PATH="$tmp/fbin2:$tmp/tools:/usr/bin:/bin:/usr/sbin:/sbin" J spawn handoffs/briefs/x-oc.md > "$tmp/out" 2>&1; rc=$?
[ $rc != 0 ] && grep -q 'no opencode on PATH (nothing launched)' "$tmp/out" && [ "$(ncalls x-oc)" = 0 ]; check "no CLI on PATH: refused before anything is created, no other CLI tried" $?
mk x-aider aider some-model ""
spawn x-aider >/dev/null
[ "$(cat "$tmp/rc")" != 0 ] && grep -q "headless runs claude, codex, opencode and agy workers, not 'aider'" "$tmp/out"; check "another agent: pointed to a host of its own" $?

echo "HL14 private state, no git change"
id=$(cat "$tmp/id-l-claude")
d="handoffs/.jarvis/headless/$id"
[ "$(modeof handoffs/.jarvis/headless) $(modeof "$d") $(modeof "$d/invocations/1") $(modeof "$d/invocations/1/scratch")" = "0o700 0o700 0o700 0o700" ] \
  && [ "$(modeof "$d/current.json") $(modeof "$d/log.txt") $(modeof "$d/invocations/1/owner.json") $(modeof "$d/invocations/1/stdout.jsonl") $(modeof "$d/invocations/1/result.json")" = "0o600 0o600 0o600 0o600 0o600" ]
check "run folders 0700, its records and logs 0600" $?
git check-ignore -q handoffs/.jarvis/headless && ! git status --porcelain | grep -q 'handoffs/\.jarvis'; check "the runtime state is ignored by git" $?
[ "$(git rev-parse HEAD)" = "$head0" ] && [ -z "$(git stash list)" ] && [ "$(git branch --list | wc -l | tr -d ' ')" = 1 ]; check "launches and resumes changed no git state" $?
fi

if group "HL07/HL08 events and the watcher's alerts"; then
mkrepo events JARVIS_HOST=headless JARVIS_STALL_MIN=60 JARVIS_BUSY_STALL_MIN=60
J start >/dev/null 2>&1
JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/e-hook.md JARVIS_RUN=hl-00000000000000aa JARVIS_HEADLESS_EVENTS=1 J hook event working </dev/null
[ ! -e handoffs/.jarvis/events/e-hook.jsonl ]; check "a headless worker's own hooks write no event (its supervisor does)" $?
JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/e-hook.md JARVIS_RUN=hl-00000000000000aa J hook event working </dev/null
[ "$(events e-hook | awk '{print $1}')" = working ]; check "…while other workers' hooks still do" $?
mk e-nudge codex gpt-5.6-sol high
mk e-block claude claude-sonnet-5-5 high; mode e-block "handoff blocked"
mk e-silent codex gpt-5.6-sol high; mode e-silent silent
mk e-quota claude claude-sonnet-5-5 high; mode e-quota fail
mk e-prose codex gpt-5.6-sol high; mode e-prose prose
mk e-crash agy gemini-4-neon-high ""; mode e-crash crash
mk e-perm claude claude-sonnet-5-5 high; mode e-perm permission
mk e-oc opencode opencode/big-pickle ""
for s in e-nudge e-block e-silent e-quota e-prose e-crash e-perm e-oc; do spawn "$s" > "$tmp/id-$s"; done
for s in e-nudge e-block e-quota e-prose e-crash e-perm e-oc; do hwait "$(cat "$tmp/id-$s")" exited || bad "$s didn't exit"; done
n=$(cat "$tmp/id-e-nudge"); bl=$(cat "$tmp/id-e-block"); si=$(cat "$tmp/id-e-silent"); q=$(cat "$tmp/id-e-quota")
pr=$(cat "$tmp/id-e-prose"); cr=$(cat "$tmp/id-e-crash"); pe=$(cat "$tmp/id-e-perm"); oc=$(cat "$tmp/id-e-oc")
[ "$(events e-oc | awk '$1 == "stop"' | grep -c .) $(events e-oc | awk '$1 == "ended"' | grep -c .)" = "0 1" ] \
  && [ "$(J read "$oc" 30 2>/dev/null | grep -c '^\[step finished\]')" = 2 ]
check "OpenCode: two step_finish records, no stop event; its exit is the one ended" $?
out=$(tick)
printf '%s' "$out" | grep -q "worker $(sh_ "$n")'s turn exited (0) without a handoff — read its log"; check "an exit with no handoff: an alert at once" $?
printf '%s' "$out" | grep -q 'alerts for the external Jarvis (jarvis status shows them; ack: jarvis watch --ack [0-9]*)'; check "…held for the external Jarvis, not typed anywhere" $?
[ "$(ncalls e-nudge)" = 1 ]; check "…and no nudge before JARVIS_STALL_MIN" $?
printf '%s' "$out" | grep -q "handoff handoffs/hf-e-block.md (blocked)" && ! printf '%s' "$out" | grep -q "worker $(sh_ "$bl")'s turn exited"
check "a blocked handoff is reported as a handoff, not as an exit without one" $?
printf '%s' "$out" | grep -q "usage limit in worker $(sh_ "$q") (its CLI reported it)"; check "a structured quota error: a limit alert" $?
! printf '%s' "$out" | grep -q "usage limit in worker $(sh_ "$pr")" && ! printf '%s' "$out" | grep -q "worker $(sh_ "$pr") was refused"
check "assistant prose about limits and prompts: no limit alert, no prompt alert" $?
printf '%s' "$out" | grep -q "worker $(sh_ "$cr")'s turn exited (2) without a handoff" && ! printf '%s' "$out" | grep -q "usage limit in worker $(sh_ "$cr")"
check "a protocol failure with no quota wording: its nonzero exit, not a limit" $?
printf '%s' "$out" | grep -q "worker $(sh_ "$pe") was refused a permission or asked a question it couldn't"; check "a permission denial: an alert" $?
J read "$pe" 30 2>/dev/null | grep -q 'permission denied: Bash: git commit -m x'; check "…and its log says what was refused" $?
! printf '%s' "$out" | grep -q "worker $(sh_ "$si")"; check "a silent running turn under JARVIS_BUSY_STALL_MIN: nothing" $?
out=$(tick)
! printf '%s' "$out" | grep -q 'alerts for the external' && [ "$(ncalls e-nudge)" = 1 ]; check "the next tick repeats nothing" $?
backdate "$si" started 3700
out=$(tick)
printf '%s' "$out" | grep -q "worker $(sh_ "$si") has run 6[0-9] min with no output and no handoff — read its log" && [ "$(ncalls e-silent)" = 1 ] \
  && [ -z "$(reg "$si" nudged)" ] && [ "$(hdesc "$si" .cli.alive)" = true ]
check "silent past JARVIS_BUSY_STALL_MIN: one alert; no nudge, nothing sent to the running turn" $?
release e-silent
backdate "$n" ended 3700; backdate "$bl" ended 3700
tick >/dev/null
until_ 100 phase_at "$n" 2 exited
[ "$(call e-nudge 2 '"\(.resume) \(.resume_ok) \(.prompt)"')" = "true true Finish the phase or write your handoff now." ] && [ -n "$(reg "$n" nudged)" ] \
  && grep -q "auto-nudge run=$n" handoffs/.jarvis/audit.log
check "past JARVIS_STALL_MIN: the one nudge, as a resume of the same conversation" $?
[ "$(ncalls e-block)" = 1 ]; check "a blocked handoff is never nudged" $?
out=$(tick)
printf '%s' "$out" | grep -q "worker $(sh_ "$n") exited again (0) without a handoff after its nudge — no more nudges; read its log"; check "its nudged turn exits the same way: escalated to Jarvis" $?
backdate "$n" ended 3700; tick >/dev/null; tick >/dev/null
[ "$(ncalls e-nudge)" = 2 ]; check "…and never nudged again" $?
[ "$(events e-nudge | awk '$1 == "ended" {print $2}' | tr '\n' ' ')" = "1 2 " ] \
  && [ "$(events e-nudge | awk '$2 == 2' | awk '{print $3}' | sort -u)" = "$(hdesc "$n" .generation)" ]
check "each invocation's events carry its own invocation and generation" $?
fi

if group "HL11 doctor, leftovers and merge"; then
mkrepo doc JARVIS_HOST=headless
J start >/dev/null 2>&1
mk d-exit codex gpt-5.6-sol high
mk d-orph claude claude-sonnet-5-5 high; mode d-orph hold
mk d-gone codex gpt-5.6-sol high; mode d-gone hold
mk d-fin codex gpt-5.6-sol high
for s in d-exit d-orph d-gone d-fin; do spawn "$s" > "$tmp/id-$s"; done
ex=$(cat "$tmp/id-d-exit"); orph=$(cat "$tmp/id-d-orph"); gone=$(cat "$tmp/id-d-gone"); fin=$(cat "$tmp/id-d-fin")
hwait "$ex" exited; hwait "$fin" exited; hwait "$orph" running; hwait "$gone" running
kill -9 "$(hdesc "$orph" .supervisor.pid)"
gs=$(hdesc "$gone" .supervisor.pid); gc=$(hdesc "$gone" .cli.pid); kill -9 "$gs"; sleep 0.2; kill -9 "$gc"
J _run-set "$fin" state merged >/dev/null 2>&1
until_ 50 eval '[ "$(hdesc "$orph" .effective_phase)" = orphaned ] && [ "$(hdesc "$gone" .effective_phase)" = unknown ]'
out=$(J doctor 2>&1)
printf '%s' "$out" | grep -q "$(sh_ "$ex") · d-exit · turn over, awaiting review or a resume (not lost)"; check "doctor: an exited turn awaits review, not lost" $?
printf '%s' "$out" | grep -q "$(sh_ "$orph") · d-orph · ORPHANED: its supervisor is gone, its CLI runs (still counted in the caps"; check "doctor: supervisor gone, CLI alive: ORPHANED" $?
printf '%s' "$out" | grep -q "$(sh_ "$gone") · d-gone · UNKNOWN: its invocation vanished with no result; nothing of it alive: --apply marks it lost"; check "doctor: vanished with no result: UNKNOWN" $?
printf '%s' "$out" | grep -q "$(sh_ "$fin") · d-fin · FINISHED (merged) but its headless run is open: --apply closes it"; check "doctor: merged but its helper run open: FINISHED" $?
ls "$JARVIS_HOME/headless-active/" | grep -q "\.$orph\.1$"; check "the orphaned Claude CLI keeps its cap index entry" $?
J doctor --apply >/dev/null 2>&1
[ "$(reg "$ex" state)" = running ] && [ "$(hdesc "$orph" .cli.alive)" = true ] && [ "$(reg "$gone" state)" = lost ] && [ "$(hdesc "$fin" .phase)" = closed ]
check "doctor --apply: exited and orphaned left alone, vanished marked lost, finished closed" $?
osid=$(cat "handoffs/.jarvis/sessions/$orph")
J close "$orph" >/dev/null 2>&1 && [ "$(hdesc "$orph" .cli.alive)" = false ] && ! ls "$JARVIS_HOME/headless-active/" | grep -q "\.$orph\."
check "jarvis close ends the orphaned CLI and drops its cap index entry" $?
[ -n "${s1:-}" ] || s1=$(sentinel unrelated)
s2=$(sentinel claude --resume "$osid")   # the user resuming that conversation by hand, after the run closed
mk d-mine codex gpt-5.6-sol high; mode d-mine child-hold
mi=$(spawn d-mine) && until_ 100 kid_seen "$mi" d-mine.child
k=$(kid_of d-mine.child); gen=$(hdesc "$mi" .generation); cli=$(hdesc "$mi" .cli.pid); sup=$(hdesc "$mi" .supervisor.pid)
out=$(J leftovers 2>&1)
printf '%s' "$out" | grep -q "handoffs/briefs/d-mine.md (headless run $(sh_ "$mi"), its turn running)" && printf '%s' "$out" | grep -q "^ *pid $k "
check "leftovers lists a running headless turn's recorded child" $?
out=$(JARVIS_ROLE=worker JARVIS_RUN="$mi" JARVIS_HEADLESS_GENERATION="$gen" J leftovers --mine 2>&1)
printf '%s' "$out" | grep -q "^ *pid $k " && ! printf '%s' "$out" | grep -Eq "^ *pid ($cli|$sup) "; check "leftovers --mine: the worker's own child, never its CLI or supervisor" $?
out=$(JARVIS_ROLE=worker JARVIS_RUN="$mi" JARVIS_HEADLESS_GENERATION=0000000000000000 J leftovers --mine 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q 'is past this invocation'; check "…from another invocation's generation: refused" $?
out=$(J leftovers handoffs/briefs/d-mine.md --stop 2>&1)
printf '%s' "$out" | grep -q 'not stopped: its turn is running' && kid_alive d-mine.child; check "leftovers --stop leaves a running turn's child alone" $?
release d-mine; hwait "$mi" exited
J leftovers handoffs/briefs/d-mine.md --stop 2>&1 | grep -q 'stopped 1 process' && ! kid_alive d-mine.child; check "…and stops it once the turn is over" $?
mk d-keep codex gpt-5.6-sol high; mode d-keep leave-children
kp=$(spawn d-keep) && hwait "$kp" exited && kid_alive d-keep.declared && kid_alive d-keep.stray
check "a turn that leaves two processes, one declared in its handoff" $?
out=$(J merge handoffs/hf-d-keep.md --no-push 2>&1); rc=$?
[ $rc = 0 ] && printf '%s' "$out" | grep -q "closed $(sh_ "$kp") · kept pid $(kid_of d-keep.declared) (declared under Processes left running)" \
  && kid_alive d-keep.declared && ! kid_alive d-keep.stray && [ "$(reg "$kp" state)" = merged ]
check "merge keeps the declared process and stops the other" $?
git log -1 --name-only --format= | grep -qx work/d-keep.txt; check "…having committed the handoff's files" $?
out=$(J leftovers handoffs/briefs/d-keep.md --stop 2>&1)
printf '%s' "$out" | grep -q "kept $(kid_of d-keep.declared)" && kid_alive d-keep.declared; check "leftovers --stop keeps a declared one" $?
J leftovers handoffs/briefs/d-keep.md --stop --force >/dev/null 2>&1; ! kid_alive d-keep.declared; check "…--force ends it" $?
mk d-close codex gpt-5.6-sol high; mode d-close leave-children
dc=$(spawn d-close) && hwait "$dc" exited && J close "$dc" >/dev/null 2>&1 && ! kid_alive d-close.declared && ! kid_alive d-close.stray
check "jarvis close cancels everything, declared or not" $?
mk d-det codex gpt-5.6-sol high; mode d-det detached
dt=$(spawn d-det) && hwait "$dt" exited && kid_alive d-det.detached && ! hdesc "$dt" '.descendants[].pid' | grep -qx "$(kid_of d-det.detached)"
check "a double-forked child in its own session isn't recorded as the run's" $?
J leftovers --stop >/dev/null 2>&1; J doctor --apply >/dev/null 2>&1; J close "$dt" >/dev/null 2>&1
kid_alive d-det.detached && sent_alive "$s1" && sent_alive "$s2"
check "leftovers --stop, doctor --apply and close leave it, an unrelated process and the user's resumed session alone" $?
fi

if group "HL12 the external lead and the background watcher"; then
mkrepo lead JARVIS_HOST=headless JARVIS_WATCH_SEC=1 JARVIS_STALL_MIN=60
out=$(JARVIS_ROLE=worker J start 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q "a worker can't start as Jarvis"; check "a worker can't start as Jarvis" $?
out=$(CLAUDE_CODE_SESSION_ID=sess-lead-1 J start 2>&1); rc=$?
[ $rc = 0 ] && printf '%s' "$out" | grep -q '^Jarvis session: external (headless host)' && grep -qx 'Jarvis session: external · claude/default' handoffs/OPEN.md \
  && [ "$(jq -r .session_id handoffs/.jarvis/lead.external.json)" = sess-lead-1 ]
check "jarvis start with no terminal id: an external Jarvis, its Claude session bound" $?
printf '%s' "$out" | grep -q 'jarvis: external (headless host): no automatic wake, clear or reset'; check "…and status says nothing wakes or clears it" $?
tr="$tmp/lead-transcript.jsonl"
printf '{"type":"assistant","timestamp":"%s","message":{"model":"claude-opus-5-5","usage":{"input_tokens":1,"output_tokens":1}}}\n' "$(date -u +%Y-%m-%dT%H:%M:%S.000Z)" > "$tr"
hp() { jq -cn --arg s "$1" --arg t "$tr" '{session_id: $s, transcript_path: $t, prompt: "hello"}'; }
hp sess-lead-1 | J hook prompt >/dev/null 2>&1
[ "$(jq -r '"\(.terminal) \(.session_id)"' handoffs/.jarvis/session.json 2>/dev/null)" = "external sess-lead-1" ]; check "the bound session's prompt hook counts as Jarvis's" $?
rm -f handoffs/.jarvis/session.json
hp sess-other | J hook prompt >/dev/null 2>&1
[ ! -e handoffs/.jarvis/session.json ]; check "another Claude session's doesn't" $?
hp sess-lead-1 | JARVIS_ROLE=worker JARVIS_RUN=hl-00000000000000bb JARVIS_HEADLESS_INVOCATION=1 J hook prompt >/dev/null 2>&1
[ ! -e handoffs/.jarvis/session.json ] && grep -qx sess-lead-1 handoffs/.jarvis/sessions/hl-00000000000000bb; check "a headless worker's is recorded as its run's, never as Jarvis's" $?
mkdir -p handoffs/skills/jarvis-run && cp -R "$here/../plugins/jarvis/skills/run/." handoffs/skills/jarvis-run/
conf JARVIS_LEAD_AGENT=codex
# counted in this repo only: an earlier status's background `agy -p /quota` (another repo's) isn't lead --print's
n0=$(ncalls_here none)
out=$(J lead --print 2>&1); rc=$?
[ $rc = 0 ] && printf '%s' "$out" | grep -q 'launch/lead/preview/lead.sh' && [ "$(ncalls_here none)" = "$n0" ]; check "jarvis lead --print on headless: no terminal id needed, nothing run" $?
out=$(CLAUDECODE=1 J lead 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q 'this runs inside an agent'; check "jarvis lead from inside an agent: refused as before" $?
conf JARVIS_LEAD_AGENT=claude
tick >/dev/null
[ ! -e handoffs/.jarvis/watch.owner.json ] && [ ! -d handoffs/.jarvis/jobs ]; check "watch --once starts nothing in the background" $?
s3=$(sentinel not-a-watcher)
echo "$s3" > handoffs/.jarvis/watch.pid
J status 2>/dev/null | grep -q '^watcher: not running'; check "a stale watch.pid naming another process: not taken for a watcher" $?
out=$(J watch --start 2>&1)
printf '%s' "$out" | grep -q '^started jarvis watch in the background on headless (job jb-[0-9a-f]*, pid [0-9]*)' && sent_alive "$s3"
check "watch --start starts one anyway, and leaves that process alone" $?
wp=$(jq -r .pid handoffs/.jarvis/watch.owner.json); ws=$(jq -r .start handoffs/.jarvis/watch.owner.json)
out=$(J watch --start 2>&1)
printf '%s' "$out" | grep -q 'already running' && [ "$(HLP list --root "$(pwd -P)" | jq '.jobs | length')" = 1 ]; check "a second watch --start: still one watcher" $?
mk w-one codex gpt-5.6-sol high
w1=$(spawn w-one) && hwait "$w1" exited
until_ 200 grep -q "worker $(sh_ "$w1")'s turn exited" handoffs/.jarvis/watch.pending; check "the background watcher holds the alert in watch.pending" $?
t1=$(pending_tok)
[ -n "$t1" ] && [ "$(pending_tok)" = "$t1" ] && J status 2>/dev/null | grep -q "^  worker $(sh_ "$w1")'s turn exited"; check "status shows the alerts and their ack token, and reading them keeps them" $?
out=$(J watch --stop 2>&1)
printf '%s' "$out" | grep -q '^stopped jarvis watch (job jb-' && ! alive "$wp" "$ws" && [ ! -e handoffs/.jarvis/watch.owner.json ] && [ ! -e handoffs/.jarvis/watch.pid ]
check "watch --stop ends that watcher and its records" $?
J watch --stop 2>&1 | grep -q 'no background watcher recorded here'; check "…a second --stop has nothing to stop" $?
grep -q "worker $(sh_ "$w1")'s turn exited" handoffs/.jarvis/watch.pending; check "the alerts outlive the watcher" $?
mk w-two codex gpt-5.6-sol high
w2=$(spawn w-two) && hwait "$w2" exited && tick >/dev/null
out=$(J watch --ack "$t1" 2>&1); rc=$?
[ $rc != 0 ] && printf '%s' "$out" | grep -q 'stale ack' && grep -q "$(sh_ "$w1")" handoffs/.jarvis/watch.pending && grep -q "$(sh_ "$w2")" handoffs/.jarvis/watch.pending
check "an ack of an older batch is refused; both alerts are kept" $?
t2=$(pending_tok)
J watch --ack "$t2" 2>&1 | grep -q "acknowledged the alerts ($t2)" && [ ! -e handoffs/.jarvis/watch.pending ] && ! J status 2>/dev/null | grep -q 'alerts waiting for Jarvis'
check "the ack of what status showed clears it" $?
fi

echo "HL14 nothing left running"
r=0; for p in $(cut -d' ' -f1 "$tmp/sentinels" 2>/dev/null); do sent_alive "$p" || r=1; done; [ $r = 0 ]; check "every unrelated sentinel survived the whole suite" $?
cleanup
left=0
for r in "$tmp"/r-*; do
  for o in "$r"/handoffs/.jarvis/headless/hl-*/invocations/*/owner.json; do
    [ -f "$o" ] || continue
    for x in "$(jq -r '"\(.supervisor_pid) \(.supervisor_start)"' "$o")" "$(jq -r '"\(.cli_pid) \(.cli_start)"' "$o")"; do
      # shellcheck disable=SC2086
      alive $x && { echo "    still running: $x ($o)"; left=1; }
    done
  done
  for o in "$r"/handoffs/.jarvis/jobs/jb-*/owner.json; do
    [ -f "$o" ] && alive $(jq -r '"\(.pid) \(.start)"' "$o") && { echo "    job still running: $o"; left=1; }
  done
done
for f in "$HL_FAKE_DIR"/kids/* "$tmp/sentinels"; do
  [ -f "$f" ] || continue
  while read -r p s; do alive "$p" "$s" && { echo "    still running: $p ($f)"; left=1; }; done < "$f"
done
[ $left = 0 ]; check "after cleanup, no supervisor, CLI, child, job or sentinel of the test is running" $?

echo; [ "$fails" = 0 ] && echo "headlesstest: all passed" || { echo "headlesstest: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
