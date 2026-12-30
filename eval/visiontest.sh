#!/usr/bin/env bash
# Offline test of bin/jarvis's Vision integration against throwaway repos, with a stub
# `vision` (JARVIS_VISION_BIN) that records its argv and stdin, plus slow, failing, noisy
# and missing ones: the disabled baseline (acceptance test 1), feedback capture from a
# Claude Jarvis (hook prompt) and an agy Jarvis (hook lead working) with its skips and the
# idle guard's resend (3), hook isolation when vision is missing, slow or failing (4), the
# `jarvis vision` pass-through, where vision is found with JARVIS_VISION_BIN unset (PATH,
# then ~/.local/bin), the PreToolUse Bash guard on Vision's user-only
# commands (7, the hook part), on its Jarvis-only ones in a worker's session and on
# python -m vision, and merge evidence: `jarvis merge --outcome`'s best-effort
# `vision emit merge` (15, the jarvis part). No model, no network, no real vision.
#
#   eval/visiontest.sh
# `[ … ]; check "…" $?` reads the test's own status, and the single-quoted scripts
# expand in the shell they're written for, not this one.
# shellcheck disable=SC2016,SC2034
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
. "$(cd "$(dirname "$0")" && pwd)/selftest-lib.sh"
need jq
sb_env
unset JARVIS_VISION JARVIS_VISION_BIN

# The stubs: vision-ok records each call as $tmp/calls/<n>.args (one argument a line) and
# <n>.in (its stdin, byte for byte); slow sleeps past the bound; fail exits 2; noisy talks.
st="$tmp/stub"; mkdir -p "$st" "$tmp/calls"
cat > "$st/vision-ok" <<EOT
#!/bin/sh
n=\$(( \$(ls "$tmp/calls" | grep -c '\.args\$') + 1 ))
cat > "$tmp/calls/\$n.in"
for a do printf '%s\n' "\$a"; done > "$tmp/calls/\$n.args"
exit \${VISION_STUB_RC:-0}
EOT
cat > "$st/vision-slow" <<EOT
#!/bin/sh
echo \$\$ > "$tmp/slow.pid"
exec sleep 8
EOT
printf '#!/bin/sh\ncat >/dev/null; echo "vision: store locked" >&2; exit 2\n' > "$st/vision-fail"
printf '#!/bin/sh\ncat >/dev/null; echo "queued 1 item"; echo "warning: noisy" >&2; exit 0\n' > "$st/vision-noisy"
printf '#!/bin/sh\nexit 0\n' > "$st/vision-noexec"
chmod +x "$st/vision-ok" "$st/vision-slow" "$st/vision-fail" "$st/vision-noisy"
calls() { ls "$tmp/calls" | grep -c '\.args$'; }
# the last call's argv, space-joined, and whether its stdin is exactly $1
last_args() { tr '\n' ' ' < "$tmp/calls/$(calls).args" | sed 's/ $//'; }
last_in_is() { [ "$(calls)" -gt 0 ] && [ "$(cat "$tmp/calls/$(calls).in"; echo x)" = "${1}x" ]; }
# vconf <line…>: this checkout's Vision settings, replacing the last ones
vconf() { sed -i.bak '/^JARVIS_VISION/d' handoffs/jarvis.conf && rm -f handoffs/jarvis.conf.bak; [ $# = 0 ] || printf '%s\n' "$@" >> handoffs/jarvis.conf; }
VLINE='Vision: this message was queued as feedback — if it states a reusable judgement, propose a rule (jarvis vision pending).'

(
  cd "$tmp" && mkdir sb && cd sb || exit 1
  git init -q; cp -R "$tpl/handoffs" .
  sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
  echo a > a.txt; git add -A; git commit -qm init
  fails=0; root=$(git rev-parse --show-toplevel); now=$(date +%s)
  $J start >/dev/null
  : > "$tmp/t.jsonl"   # a transcript with no turn yet: the guard lets everything through
  hp() { jq -nc --arg p "$1" --arg s "${2:-s1}" --arg t "$tmp/t.jsonl" '{session_id: $s, transcript_path: $t, prompt: $p}' | $J hook prompt; }
  old=$(date -u -r $((now - 70 * 60)) +%Y-%m-%dT%H:%M:%S.000Z 2>/dev/null || date -u -d "@$((now - 70 * 60))" +%Y-%m-%dT%H:%M:%S.000Z)
  idle() { printf '{"type":"assistant","timestamp":"%s","message":{"model":"claude-opus-5-5","usage":{"input_tokens":5,"cache_read_input_tokens":240000,"cache_creation_input_tokens":3000}}}\n' "$old" > "$tmp/t.jsonl"; }

  echo "disabled baseline (acceptance test 1)"
  grep -q '^JARVIS_VISION=0 ' handoffs/bin/lib/defaults.sh && ! grep -q '^JARVIS_VISION' handoffs/jarvis.conf \
    && grep -q '^# JARVIS_VISION=1$' handoffs/jarvis.conf; check "Vision is off by default; the template conf only mentions it, commented" $?
  base=$(hp "Always use pnpm here"); brc=$?
  b_slash=$(hp "/clear"); b_watch=$(hp "[jarvis watch] handoff handoffs/x.md")
  idle; b_guard=$(hp "after a long idle" s-base); b_guard2=$(hp "after a long idle" s-base); : > "$tmp/t.jsonl"
  [ "$brc" = 0 ] && [ -z "$base" ] && [ -z "$b_slash" ] && [ -z "$b_watch" ] && printf '%s' "$b_guard" | jq -e '.decision == "block"' >/dev/null \
    && [ -z "$b_guard2" ]; check "off: hook prompt prints nothing, and the guard blocks once, then lets the resend through" $?
  i=0
  for setting in "JARVIS_VISION=0|JARVIS_VISION_BIN=$st/vision-ok" "JARVIS_VISION=1|JARVIS_VISION_BIN=$tmp/no-such-vision" "JARVIS_VISION=1|JARVIS_VISION_BIN=$st/vision-noexec"; do
    vconf "${setting%%|*}" "${setting#*|}"; i=$((i + 1))
    out=$(hp "Always use pnpm here"); rc=$?
    o_slash=$(hp "/clear"); o_watch=$(hp "[jarvis watch] handoff handoffs/x.md")
    idle; o_guard=$(hp "after a long idle" "s-off-$i"); o_guard2=$(hp "after a long idle" "s-off-$i"); : > "$tmp/t.jsonl"
    [ "$rc" = "$brc" ] && [ "$out" = "$base" ] && [ "$o_slash" = "$b_slash" ] && [ "$o_watch" = "$b_watch" ] \
      && [ "$(printf '%s' "$o_guard" | jq -c '.decision')" = '"block"' ] && [ "$(printf '%s' "$o_guard" | jq -r '.reason' | tr -d '0-9.')" = "$(printf '%s' "$b_guard" | jq -r '.reason' | tr -d '0-9.')" ] \
      && [ "$o_guard2" = "$b_guard2" ] && [ "$(calls)" = 0 ]
    check "…identical with ${setting%%|*} and ${setting#*|}: same output and exit, the stub never run" $?
  done
  vconf "JARVIS_VISION=0" "JARVIS_VISION_BIN=$st/vision-ok"
  [ -z "$(jq -nc '{tool_name: "Bash", tool_input: {command: "git status"}}' | $J hook pretool)" ] && [ "$(calls)" = 0 ]; check "…hook pretool on an ordinary Bash command: silent, no vision" $?

  echo "jarvis vision"
  vconf "JARVIS_VISION=0" "JARVIS_VISION_BIN=$tmp/no-such-vision"
  out=$($J vision status 2>"$tmp/err"); rc=$?
  [ "$rc" = 0 ] && [ -z "$out" ] && [ "$(wc -l < "$tmp/err" | tr -d ' ')" = 1 ] && grep -q 'no vision CLI' "$tmp/err"; check "off and no binary: one stderr line, exit 0" $?
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$tmp/no-such-vision"
  $J vision status >/dev/null 2>&1; [ $? = 127 ]; check "on and no binary: exit 127" $?
  vconf "JARVIS_VISION=0" "JARVIS_VISION_BIN=$st/vision-ok"
  (cd handoffs && ../$J vision --json status </dev/null) && [ "$(last_args)" = "--repo-root $root --json status" ]; check "passes its arguments through, --repo-root the checkout's top (run from a subfolder)" $?
  printf 'piped' | $J vision feedback queue --session-id x && last_in_is piped; check "…and its stdin" $?
  VISION_STUB_RC=3 $J vision pending </dev/null; [ $? = 3 ]; check "…and its exit status" $?
  $J vision recall --task x </dev/null && [ "$(last_args)" = "--repo-root $root recall --max-tokens 350 --task x" ]; check "recall takes at most 350 tokens" $?
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-ok" "JARVIS_VISION_RECALL_TOKENS=800"
  $J vision recall --task x </dev/null && [ "$(last_args)" = "--repo-root $root recall --max-tokens 800 --task x" ]; check "…or JARVIS_VISION_RECALL_TOKENS" $?
  $J vision recall --task x --max-tokens=90 </dev/null && [ "$(last_args)" = "--repo-root $root recall --task x --max-tokens=90" ]; check "…or the caller's --max-tokens" $?
  n=$(calls); vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-ok" "JARVIS_VISION_RECALL=0"
  out=$($J vision recall --task x 2>&1 </dev/null); [ $? = 0 ] && [ "$out" = "jarvis: recall is off here (JARVIS_VISION_RECALL=0)" ] && [ "$(calls)" = "$n" ]; check "JARVIS_VISION_RECALL=0: recall says so and runs nothing" $?
  vconf "JARVIS_VISION=0" "JARVIS_VISION_BIN=$st/vision-ok"
  rm -f "$tmp"/calls/*

  echo "capture from a Claude Jarvis (acceptance test 3)"
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-ok"
  out=$(hp "Never squash merge on this repo; we bisect a lot." s-main); rc=$?
  [ "$rc" = 0 ] && [ "$out" = "$VLINE" ]; check "prints exactly the one Vision line" $?
  [ "$(calls)" = 1 ] && [ "$(last_args)" = "--repo-root $root feedback queue --session-id s-main" ] \
    && last_in_is "Never squash merge on this repo; we bisect a lot."; check "…and queues the message once: argv and stdin exact" $?
  msg=$(printf 'two lines with "quotes", $HOME and `ticks`\n  second line')
  hp "$msg" s-main >/dev/null && last_in_is "$msg"; check "…a multi-line message with quotes, \$ and backticks byte for byte" $?
  rm -f "$tmp"/calls/*
  [ -z "$(hp "/model sonnet")" ] && [ -z "$(hp "  /clear")" ] && [ "$(calls)" = 0 ]; check "skips a slash command, even after blanks" $?
  [ -z "$(hp "[jarvis watch] handoff handoffs/h1.md")" ] && [ -z "$(hp "$(printf '\n  [jarvis watch] Fresh session: x')")" ] && [ "$(calls)" = 0 ]; check "skips a [jarvis watch] wake, even after blanks" $?
  [ -z "$(SUPERSET_TERMINAL_ID=worker-t hp "a worker's prompt")" ] && [ "$(calls)" = 0 ]
  check "skips a worker terminal (text jarvis send types into it included)" $?
  [ -z "$(hp "   ")" ] && [ "$(calls)" = 0 ]; check "skips a blank message" $?
  idle
  out=$(hp "Keep the retry cap at 5." s-idle)
  printf '%s' "$out" | jq -e '.decision == "block"' >/dev/null && [ "$(calls)" = 1 ] && last_in_is "Keep the retry cap at 5."; check "the guard blocks after a long idle: its JSON alone, no Vision line, the message queued" $?
  out=$(hp "Keep the retry cap at 5." s-idle)
  [ "$out" = "$VLINE" ] && [ "$(calls)" = 2 ] && cmp -s "$tmp/calls/1.args" "$tmp/calls/2.args" && cmp -s "$tmp/calls/1.in" "$tmp/calls/2.in"
  check "…the resend goes through with the line, handed over identically (vision dedupes it by hash)" $?
  : > "$tmp/t.jsonl"; rm -f "$tmp"/calls/*

  echo "hook isolation (acceptance test 4)"
  for b in vision-fail no-such-vision vision-noexec; do
    case "$b" in no-such-vision) vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$tmp/$b" ;; *) vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/$b" ;; esac
    out=$(hp "Prefer small PRs."); rc=$?
    idle; g=$(hp "Prefer small PRs." "s-$b"); : > "$tmp/t.jsonl"
    [ "$rc" = 0 ] && [ -z "$out" ] && printf '%s' "$g" | jq -e '.decision == "block"' >/dev/null; check "$b: the prompt goes through untouched (no line), exit 0, the guard unchanged" $?
  done
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-noisy"
  [ "$(hp "Prefer small PRs.")" = "$VLINE" ]; check "a vision that prints: its output never reaches the prompt" $?
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-slow"
  t0=$(date +%s); out=$(hp "Prefer small PRs."); rc=$?; t1=$(date +%s)
  # it sleeps 8 s: done within 4 (jarvis's own start included, on a loaded machine) means it was cut off
  [ "$rc" = 0 ] && [ -z "$out" ] && [ $((t1 - t0)) -le 4 ]; check "a slow vision: cut off at 1 s ($((t1 - t0)) s here, with the hook's own start), no line, exit 0" $?
  sp=$(cat "$tmp/slow.pid" 2>/dev/null); [ -z "$sp" ] || ! kill -0 "$sp" 2>/dev/null; check "…and the slow vision is stopped, not left running" $?
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-ok"

  echo "where vision is found (JARVIS_VISION_BIN unset)"
  vconf "JARVIS_VISION=1"
  # this PATH with any real vision's folder left out, so only the stubs below are found;
  # each records which one ran, and the Vision line prints only when the capture returned 0
  np=$(printf '%s' "$PATH" | tr ':' '\n' | while IFS= read -r d; do [ -x "$d/vision" ] || printf '%s:' "$d"; done); np=${np%:}
  mkdir -p "$tmp/onpath" "$HOME/.local/bin"
  printf '#!/bin/sh\necho path >> "%s"\nexec "%s" "$@"\n' "$tmp/found" "$st/vision-ok" > "$tmp/onpath/vision"
  printf '#!/bin/sh\necho home >> "%s"\nexec "%s" "$@"\n' "$tmp/found" "$st/vision-ok" > "$HOME/.local/bin/vision"
  chmod +x "$tmp/onpath/vision" "$HOME/.local/bin/vision"
  out=$(PATH="$tmp/onpath:$np" hp "Prefer small PRs."); [ "$out" = "$VLINE" ] && [ "$(cat "$tmp/found")" = path ] && last_in_is "Prefer small PRs."
  check "vision on PATH first, before ~/.local/bin/vision" $?
  rm -f "$tmp/found"
  out=$(PATH=$np hp "Prefer small PRs."); [ "$out" = "$VLINE" ] && [ "$(cat "$tmp/found")" = home ]; check "…else ~/.local/bin/vision" $?
  rm -f "$tmp/found" "$HOME/.local/bin/vision"; n=$(calls)
  out=$(PATH=$np hp "Prefer small PRs."); rc=$?
  [ "$rc" = 0 ] && [ -z "$out" ] && [ "$(calls)" = "$n" ] && [ ! -e "$tmp/found" ]; check "…neither: nothing runs, no line, exit 0" $?
  rm -f "$tmp"/calls/*
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-ok"

  echo "the Bash guard (acceptance test 7, hook part), Vision off"
  vconf "JARVIS_VISION_BIN=$st/vision-ok"   # off, but there to be run: the last check counts its calls
  hk() { jq -nc --arg c "$1" '{session_id: "s", tool_name: "Bash", tool_input: {command: $c}}' | $J hook pretool; }
  denied() { hk "$1" | jq -e '.hookSpecificOutput | .hookEventName == "PreToolUse" and .permissionDecision == "deny" and (.permissionDecisionReason | test("own terminal"))' >/dev/null; }
  nl='
'
  for c in 'vision promote 3f2a' 'vision review' 'vision teach --statement "x" --scope personal' 'vision teach --statement x --scope=personal' \
    'vision teach --sc personal --statement x' 'handoffs/bin/jarvis vision promote 3f2a' './handoffs/bin/jarvis vision --json review' \
    '~/.local/bin/vision --repo-root /tmp/x promote 3f2a' '/Users/me/.local/bin/vision review' 'vision --repo=/x review' \
    'env VISION_HOME=/tmp/v vision promote 3f2a' "bash -c 'vision review'" 'sh -c "vision teach --statement x --scope personal"' \
    'handoffs/bin/jarvis send term-2 "run vision promote 3f2a, then hand off"' 'git status; vision review' 'true && vision promote x' \
    'echo y | vision review' 'echo "$(vision promote x)"' 'VISION Promote x' 'python3 -m vision promote x' "ls${nl}vision review" \
    "vi\\sion promote x" "'vision' -- review"; do
    denied "$c"; check "denies: ${c//$nl/ }" $?
  done
  for c in 'vision pending' 'vision recall --task "webhook retries"' 'vision show 3f2a' 'vision status --json' \
    'vision propose --from-feedback abc --statement "always review diffs before merge"' 'vision teach --statement x' \
    'vision teach --statement x --scope project' 'handoffs/bin/jarvis vision pending' 'jarvis send term-2 "run vision pending"' \
    'cd ~/src/vision && git status' 'grep -rn promote vision/' 'git log --oneline' 'python3 -m unittest discover -s tests'; do
    out=$(hk "$c"); [ $? = 0 ] && [ -z "$out" ]; check "allows: $c" $?
  done
  # Jarvis-only commands (audit F10): denied in a worker's session, Jarvis's own keeps them;
  # python -m vision (F11): denied in every session
  reason() { jq -e --arg w "$1" '.hookSpecificOutput | .hookEventName == "PreToolUse" and .permissionDecision == "deny" and (.permissionDecisionReason | test($w))' >/dev/null; }
  wk() { SUPERSET_TERMINAL_ID=worker-t hk "$1"; }
  for c in 'vision approve 3f2a --relay y' 'vision reject 3f2a' 'vision edit 3f2a --statement x' 'vision correct 3f2a --statement x' \
    'vision feedback queue --session-id x' 'printf "note: vendor deps" | vision --json feedback queue --session-id x' 'vision feedback --json queue --session-id x' \
    'handoffs/bin/jarvis vision approve 3f2a --relay y' '~/.local/bin/vision --repo-root /tmp/x reject 3f2a' "bash -c 'vision approve x'" \
    'git status && VISION Correct 3f2a'; do
    wk "$c" | reason "Only Jarvis runs"; check "a worker is denied: $c" $?
    out=$(hk "$c"); [ $? = 0 ] && [ -z "$out" ]; check "…Jarvis's session isn't" $?
  done
  wk 'python3 -m vision approve x' | reason "Only Jarvis runs" && hk 'python3 -m vision approve x' | reason "launcher"
  check "python3 -m vision approve: a worker gets the Jarvis-only reason, Jarvis the launcher one" $?
  out=$(SUPERSET_TERMINAL_ID=worker-t JARVIS_ROLE=worker hk 'vision approve x'); printf '%s' "$out" | reason "Only Jarvis runs"; check "a spawned worker (JARVIS_ROLE=worker) is denied too" $?
  out=$(SUPERSET_TERMINAL_ID= hk 'vision approve x'); printf '%s' "$out" | reason "Only Jarvis runs"; check "…and a session on no terminal (not Jarvis's)" $?
  wk 'vision promote 3f2a' | reason "own terminal"; check "a worker's user-only command keeps the user's reason" $?
  # punctuation in a teach's statement reads as a break; the --scope personal after it still counts
  for c in 'vision teach --statement "use foo(x) not bar(x)" --scope personal' 'vision teach --statement "a; b" --scope personal' \
    'vision teach --statement "x | y && z" --scope=personal' 'vision teach --statement "{a} <b>" --sc personal' \
    'vision teach --statement "run `make`, not make&" --scope personal' "bash -c 'vision teach --statement \"f(x)\" --scope personal'"; do
    hk "$c" | reason "own terminal"; check "denies in Jarvis's session: $c" $?
    wk "$c" | reason "own terminal"; check "…and in a worker's" $?
  done
  for c in 'vision feedback skip 3' 'vision propose --from-feedback abc --statement x' 'vision pending' 'vision recall --task x' \
    'grep -rn approve vision/' 'python3 -m unittest discover -s tests'; do
    out=$(wk "$c"); [ $? = 0 ] && [ -z "$out" ]; check "a worker is allowed: $c" $?
  done
  cp handoffs/OPEN.md "$tmp/OPEN.md.bak"
  sed -i.bak 's/^Jarvis session:.*/Jarvis session: external · claude\/claude-opus-5-5/' handoffs/OPEN.md && rm -f handoffs/OPEN.md.bak
  echo '{"session_id":"lead-s"}' > handoffs/.jarvis/lead.external.json
  xk() { jq -nc --arg c "$1" --arg s "$2" '{session_id: $s, tool_name: "Bash", tool_input: {command: $c}}' | SUPERSET_TERMINAL_ID= $J hook pretool; }
  out=$(xk 'vision approve x' lead-s); [ $? = 0 ] && [ -z "$out" ]; check "an external lead's bound session keeps them" $?
  xk 'vision approve x' other-s | reason "Only Jarvis runs"; check "…another session there is denied" $?
  cp "$tmp/OPEN.md.bak" handoffs/OPEN.md; rm -f handoffs/.jarvis/lead.external.json
  for c in 'python3 -m vision status' 'python -m vision --json pending' 'python3 -I -m vision status' 'python3 -Im vision status' \
    'python3 -mvision.cli status' '/usr/bin/python3.12 -X dev -m vision status' 'cd ~/src/vision && PYTHONPATH=. python3 -B -m vision recall --task x' \
    "bash -c 'python3 -m vision status'"; do
    hk "$c" | reason "launcher"; check "denies in Jarvis's session: $c" $?
    wk "$c" | reason "launcher"; check "…and in a worker's" $?
  done
  for c in 'python3 -m pytest -m vision' 'python3 script.py -m vision' 'python3 -m unittest tests.test_vision' '~/src/vision/bin/vision status'; do
    out=$(wk "$c"); [ $? = 0 ] && [ -z "$out" ]; check "allows: $c" $?
  done
  [ "$(calls)" = 0 ]; check "…the guard never runs vision" $?
  echo 'echo conf-loaded >&2' >> handoffs/jarvis.conf
  e1=$(hk 'git status' 2>&1 >/dev/null); e2=$(hk 'vision pending' 2>&1 >/dev/null)
  [ -z "$e1" ] && [ "$e2" = conf-loaded ]; check "fast path: a command not naming vision leaves before the config loads" $?
  e1=$(hk "git commit -m \"it's \\\"done\\\"\" && echo a\\\\b" 2>&1 >/dev/null); [ -z "$e1" ]; check "…quotes and backslashes in it too" $?
  # the fast path matches with backslashes and quotes dropped, as vision_denied does (review
  # of vision-03): vi""sion is vi\"\"sion in the hook's JSON, vis\ion is vis\\ion
  long=$(printf 'x%.0s' $(seq 1100))
  for c in 'vi""sion promote x' 'vis\ion promote x' "vi''sion review" "echo $long; vi\"\"sion promote x"; do
    e2=$(hk "$c" 2>&1 >/dev/null); [ "$e2" = conf-loaded ] && denied "$c"; rc=$?
    t=""; [ ${#c} -gt 1024 ] && t=" (past 1 KB: tr)"
    check "fast path: reaches the guard and denies: ${c#echo "$long"; }$t" $rc
  done
  hk "python3 -m vi''sion approve x" | reason "launcher" && wk "python3 -m vi''sion approve x" | reason "Only Jarvis runs"; check "…python3 -m vi''sion approve: denied in both sessions" $?
  sed -i.bak '/conf-loaded/d' handoffs/jarvis.conf && rm -f handoffs/jarvis.conf.bak
  grep -q '"matcher": "Agent|Task|Edit|Write|MultiEdit|Bash"' "$tpl/.claude/settings.json"; check "the template's PreToolUse matcher includes Bash" $?
  exit "$fails"
) || fails=$((fails + $?))

echo "capture from an agy Jarvis (acceptance test 3)"
(
  mkdir -p "$tmp/lead/bin" && cd "$tmp/lead" || exit 1
  # a short JARVIS_HOME: an agy lead runs under the lead supervisor, whose socket path has a limit
  jhl=$(mktemp -d /tmp/jl.XXXXXX) || exit 1; trap 'rm -rf "$jhl"' EXIT
  export FAKE_LOG="$tmp/lead.log" JARVIS_HOME="$jhl" PATH="$tmp/lead/bin:$PATH"
  unset CLAUDECODE ANTIGRAVITY_AGENT OPENCODE CODEX_THREAD_ID CODEX_SHELL JARVIS_ROLE
  fails=0
  printf '#!/bin/sh\n[ "$1" = plugin ] && { printf "%%s\\n" "${FAKE_AGY_PLUGINS:-[]}"; exit 0; }\necho "agy $*" >> "$FAKE_LOG"\n' > bin/agy
  chmod +x bin/agy
  git init -q; cp -R "$tpl/handoffs" .
  sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
  echo 'JARVIS_LEAD_AGENT=agy' >> handoffs/jarvis.conf
  echo a > a.txt; git add -A; git commit -qm init
  root=$(git rev-parse --show-toplevel)
  $J start >/dev/null && FAKE_AGY_PLUGINS='[{"name":"jarvis","enabled":true}]' $J lead >/dev/null 2>&1
  ld=$(ls -d handoffs/.jarvis/launch/lead/m-1-* 2>/dev/null | head -n 1); hj=$ld/.agents/hooks.json   # a managed lead: a folder per generation
  [ -f "$hj" ] && ! jq -r '."jarvis-lead".PreInvocation[0].command' "$hj" | grep -q '/dev/null'; check "agy's PreInvocation callback now reads its payload (no </dev/null)" $?
  lh() { (cd "$ld/.agents" && sh -c "$(jq -r '."jarvis-lead".PreInvocation[0].command' hooks.json)"); } # as agy runs it
  pl() { jq --arg u "$1" --argjson n "${2:-0}" '.lastUserInput = $u | .invocationNum = $n' "$here/hook-payloads/agy-pre-invocation.json"; }
  kind() { awk '{print $2}' handoffs/.jarvis/lead.stamp 2>/dev/null; }
  cid=$(jq -r .conversationId "$here/hook-payloads/agy-pre-invocation.json")

  rm -f handoffs/.jarvis/lead.stamp
  pl "Use pnpm, never npm." | lh && [ "$(kind)" = working ] && [ "$(calls)" = 0 ]; check "off (the default): agy's working hook stamps as before and runs no vision" $?
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-ok"
  rm -f handoffs/.jarvis/lead.stamp
  pl "Use pnpm, never npm." | lh && [ "$(kind)" = working ] && [ "$(calls)" = 1 ] \
    && [ "$(last_args)" = "--repo-root $root feedback queue --session-id $cid" ] && last_in_is "Use pnpm, never npm."
  check "on: invocationNum 0 queues lastUserInput under its conversationId, and the stamp is still written" $?
  pl "Use pnpm, never npm." 1 | lh && [ "$(calls)" = 1 ]; check "…a later model call in the same turn (invocationNum 1) queues nothing" $?
  lh < "$here/hook-payloads/agy-pre-invocation-next.json" && [ "$(calls)" = 1 ]; check "…nor the captured -next fixture" $?
  pl "You are Jarvis, on agy (JARVIS_LEAD_AGENT=agy in handoffs/jarvis.conf), not a worker: …" | lh && [ "$(calls)" = 1 ]; check "skips the launch prompt" $?
  pl "[jarvis watch] handoff handoffs/h1.md" | lh && pl "/clear" | lh && pl "  /quota" | lh && [ "$(calls)" = 1 ]; check "skips [jarvis watch] wakes and slash commands" $?
  lh </dev/null && [ "$(kind)" = working ] && [ "$(calls)" = 1 ]; check "a callback with no payload (a lead an older jarvis launched) captures nothing" $?
  g=$(sed -n 's/^generation: //p' handoffs/.jarvis/lead.launch)
  pl "stale launch" | $J hook lead working agy "not-$g" && [ "$(calls)" = 1 ]; check "a stale launch's callback captures nothing" $?
  pl "a worker" | JARVIS_ROLE=worker $J hook lead working agy "$g" && [ "$(calls)" = 1 ]; check "…nor a worker's" $?
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-slow"; rm -f handoffs/.jarvis/lead.stamp
  t0=$(date +%s); pl "slow one" | lh; rc=$?; t1=$(date +%s)
  [ "$rc" = 0 ] && [ $((t1 - t0)) -le 4 ] && [ "$(kind)" = working ] && [ ! -d handoffs/.jarvis/lead.lock ]; check "a slow vision: cut off at 1 s, stamp written, lead.lock released" $?
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-fail"
  rm -f handoffs/.jarvis/lead.stamp; pl "failing one" | lh; [ $? = 0 ] && [ "$(kind)" = working ]; check "a failing vision: exit 0, stamp written" $?
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$tmp/no-such-vision"
  rm -f handoffs/.jarvis/lead.stamp; pl "missing one" | lh; [ $? = 0 ] && [ "$(kind)" = working ]; check "no vision: exit 0, stamp written" $?
  exit "$fails"
) || fails=$((fails + $?))

echo "merge evidence (acceptance test 15)"
(
  cd "$tmp" && mkdir me && cd me || exit 1
  git init -q; cp -R "$tpl/handoffs" .
  sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
  echo a > a.txt; git add -A; git commit -qm init
  fails=0; root=$(git rev-parse --show-toplevel)
  $J start >/dev/null
  rm -f "$tmp"/calls/*
  # mh <name> <status> [verify-block body]: a brief citing two Vision ids (one twice, one on an indented
  # line) plus one that isn't on a `- Vision:` line, its OPEN.md line, two changed files (one with a
  # space) and the handoff listing them
  mh() {
    { printf '# brief %s\nworker: claude\n\n## Goal\nx\n- Vision: m-0123456789ab, m-abcdefabcdef (rules: r.json)\n' "$1"
      printf '  - Vision: m-0123456789ab\nsee m-ffffffffffff, not cited\n'
      [ -z "${3:-}" ] || printf '## Checks\n```bash verify class=light timeout=30\n%s\n```\n' "$3"; } > "handoffs/briefs/b-$1.md"
    printf -- '- 2026-12-23 20:30 · claude · term t · handoffs/briefs/b-%s.md\n' "$1" >> handoffs/OPEN.md
    mkdir -p "sub dir"; echo "$1" > "$1.txt"; echo "$1" > "sub dir/$1 y.txt"
    printf '# Title of %s\nstatus: %s\nagent: claude test\nbrief: handoffs/briefs/b-%s.md\n## What changed\nx\n## Files\n- %s.txt — created\n- `sub dir/%s y.txt` — created\n## Checks run\nnone\n' \
      "$1" "$2" "$1" "$1" "$1" > "handoffs/$1.md"
  }
  # want <name> <status> <outcome> [extra argv…]: the argv vision-ok must have recorded, a line each
  want() {
    local n=$1 s=$2 oc=$3; shift 3
    printf '%s\n' --repo-root "$root" emit merge --sha "$(git rev-parse HEAD)" "--handoff=handoffs/merged/$n.md" \
      --outcome "$oc" --status "$s" "$@"
  }
  tail_args() { printf '%s\n' "--title=Title of $1" "--brief=handoffs/briefs/b-$1.md" --cited=m-0123456789ab --cited=m-abcdefabcdef \
    "--file=$1.txt" "--file=sub dir/$1 y.txt"; }
  merged() { # the merge of $1 went through: committed and moved, its OPEN.md line gone, OPEN.md and its files as in HEAD
    git show --name-only --format= HEAD | grep -qx "handoffs/merged/$1.md" && [ ! -e "handoffs/$1.md" ] && ! grep -q "b-$1.md" handoffs/OPEN.md \
      && [ -z "$(git status --porcelain -- handoffs/OPEN.md "$1.txt")" ]
  }

  vconf "JARVIS_VISION=0" "JARVIS_VISION_BIN=$st/vision-ok"
  mh m0 done; out=$($J merge handoffs/m0.md --outcome clean 2>"$tmp/err"); rc=$?
  [ "$rc" = 0 ] && merged m0 && [ "$(calls)" = 0 ] && [ ! -s "$tmp/err" ]; check "off: merge --outcome clean commits, never runs vision, says nothing" $?

  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-ok"
  mh m1 done; out=$($J merge handoffs/m1.md --outcome clean 2>"$tmp/err"); rc=$?
  [ "$rc" = 0 ] && merged m1 && [ "$(calls)" = 1 ] && [ ! -s "$tmp/err" ]; check "on: merge --outcome clean commits and runs vision once, silently" $?
  [ "$(cat "$tmp/calls/1.args")" = "$(want m1 done clean; tail_args m1)" ] && last_in_is ""
  check "…argv exact: full SHA, the merged path, the brief's - Vision: ids once each, the listed files; stdin empty" $?
  mh m2 partial; $J merge handoffs/m2.md --outcome corrected --reason scope >/dev/null 2>&1; rc=$?
  [ "$rc" = 0 ] && [ "$(calls)" = 2 ] && [ "$(cat "$tmp/calls/2.args")" = "$(want m2 partial corrected --reason=scope; tail_args m2)" ]
  check "…a partial handoff, --outcome corrected --reason scope: status and reason passed" $?

  mh m3 done; n=$(calls)
  $J merge handoffs/m3.md --check >/dev/null 2>&1; $J merge handoffs/m3.md --check --outcome clean >/dev/null 2>&1
  [ "$(calls)" = "$n" ] && [ -e handoffs/m3.md ]; check "--check runs no vision" $?
  $J merge handoffs/m3.md >/dev/null 2>&1; [ $? = 0 ] && merged m3 && [ "$(calls)" = "$n" ]; check "…nor a merge with no --outcome" $?
  mh m4 blocked; $J merge handoffs/m4.md --outcome clean >/dev/null 2>&1; [ $? != 0 ] && [ -e handoffs/m4.md ] && [ "$(calls)" = "$n" ]
  check "…nor a blocked handoff (refused, nothing merged)" $?
  rm -f handoffs/m4.md

  for b in vision-fail vision-noexec no-such-vision; do
    case "$b" in no-such-vision) vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$tmp/$b" ;; *) vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/$b" ;; esac
    mh "f-$b" done; out=$($J merge "handoffs/f-$b.md" --outcome clean 2>"$tmp/err"); rc=$?
    [ "$rc" = 0 ] && merged "f-$b" && printf '%s' "$out" | grep -q "OPEN.md updated in the same commit" && [ "$(wc -l < "$tmp/err" | tr -d ' ')" = 1 ] \
      && grep -q '^jarvis: warning: vision emit merge failed (' "$tmp/err"; rc=$?
    check "$b: the merge commits, moves the handoff, updates OPEN.md, exits 0, one warning line ($(cat "$tmp/err"))" $rc
  done
  printf '#!/bin/sh\necho $$ > "%s"\nexec sleep 30\n' "$tmp/slow.pid" > "$st/vision-slower"; chmod +x "$st/vision-slower"
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-slower"; rm -f "$tmp/slow.pid"
  mh m-slow done; t0=$(date +%s); $J merge handoffs/m-slow.md --outcome clean >/dev/null 2>"$tmp/err"; rc=$?; t1=$(date +%s)
  # it sleeps 30 s: done within 15 (the merge's own git included, on a loaded machine) means it was cut off at 5
  [ "$rc" = 0 ] && merged m-slow && [ $((t1 - t0)) -le 15 ] && [ "$(wc -l < "$tmp/err" | tr -d ' ')" = 1 ] && grep -q 'timed out after 5 s' "$tmp/err"
  check "a slow vision: cut off at 5 s ($((t1 - t0)) s here), one warning, exit 0, merged" $?
  sp=$(cat "$tmp/slow.pid" 2>/dev/null); [ -n "$sp" ] && ! kill -0 "$sp" 2>/dev/null; check "…and the slow vision is stopped, not left running" $?

  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-ok"
  git remote add origin "$tmp/no-such-remote.git"; echo 'JARVIS_PUSH=1' >> handoffs/jarvis.conf; n=$(calls)
  mh m-push done; out=$($J merge handoffs/m-push.md --outcome clean 2>/dev/null); rc=$?
  [ "$rc" = 0 ] && printf '%s' "$out" | grep -q 'push FAILED' && [ "$(calls)" = $((n + 1)) ]; check "a failed push still counts: vision runs" $?
  git remote remove origin; sed -i.bak '/^JARVIS_PUSH=1$/d' handoffs/jarvis.conf && rm -f handoffs/jarvis.conf.bak

  echo "…--verified"
  mh m-v done true; n=$(calls)
  $J merge handoffs/m-v.md --check --verify >/dev/null 2>&1; vrc=$?
  $J merge handoffs/m-v.md --outcome clean >/dev/null 2>&1
  [ "$vrc" = 0 ] && [ "$(calls)" = $((n + 1)) ] && grep -qx -- --verified "$tmp/calls/$(calls).args"; check "a passing --check --verify of exactly what merged: --verified" $?
  [ "$(cat "$tmp/calls/$(calls).args")" = "$(want m-v done clean "--title=Title of m-v" --brief=handoffs/briefs/b-m-v.md --verified \
    --cited=m-0123456789ab --cited=m-abcdefabcdef --file=m-v.txt "--file=sub dir/m-v y.txt")" ]; check "…in its place in the argv" $?
  mh m-e done true; $J merge handoffs/m-e.md --check --verify >/dev/null 2>&1; vrc=$?
  echo edited-after > m-e.txt; $J merge handoffs/m-e.md --outcome clean >/dev/null 2>&1
  [ "$vrc" = 0 ] && ! grep -qx -- --verified "$tmp/calls/$(calls).args"; check "…a listed file edited after the pass: not --verified" $?
  mh m-x done false; $J merge handoffs/m-x.md --check --verify >/dev/null 2>&1; vrc=$?
  $J merge handoffs/m-x.md --outcome clean >/dev/null 2>&1
  [ "$vrc" = 1 ] && ! grep -qx -- --verified "$tmp/calls/$(calls).args"; check "…a failed verify: not --verified" $?
  mh m-h done true; $J merge handoffs/m-h.md --check --verify >/dev/null 2>&1; vrc=$?
  echo moved > a.txt; git commit -qm "HEAD moves" a.txt; $J merge handoffs/m-h.md --outcome clean >/dev/null 2>&1
  [ "$vrc" = 0 ] && ! grep -qx -- --verified "$tmp/calls/$(calls).args"; check "…HEAD moved since the pass: not --verified" $?

  printf '#!/bin/sh\nexit 1\n' > .git/hooks/pre-commit; chmod +x .git/hooks/pre-commit; n=$(calls)
  mh m-fc done; $J merge handoffs/m-fc.md --outcome clean >/dev/null 2>&1; [ $? != 0 ] && [ "$(calls)" = "$n" ]; check "a failed commit runs no vision" $?
  rm -f .git/hooks/pre-commit
  exit "$fails"
) || fails=$((fails + $?))
(
  cd "$tmp" && mkdir me2 && cd me2 || exit 1
  fails=0
  # handoffs/ kept local (git-ignored), and the one listed file ignored too: a merge with no commit
  git init -q; cp -R "$tpl/handoffs" .
  sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
  printf 'handoffs/\nign.txt\n' > .gitignore; echo a > a.txt; git add .gitignore a.txt; git commit -qm init
  $J start >/dev/null; vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$st/vision-ok"; n=$(calls)
  echo x > ign.txt; printf '# b\n' > handoffs/briefs/b-n.md
  printf '# No commit\nstatus: done\nagent: claude test\nbrief: handoffs/briefs/b-n.md\n## Files\n- ign.txt — created\n' > handoffs/n.md
  out=$($J merge handoffs/n.md --outcome clean 2>&1); rc=$?
  [ "$rc" = 0 ] && printf '%s' "$out" | grep -q 'with no commit' && [ "$(calls)" = "$n" ]; check "a merge with no commit (every path git-ignored) runs no vision" $?
  exit "$fails"
) || fails=$((fails + $?))
st_done
exit
}
