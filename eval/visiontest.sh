#!/usr/bin/env bash
# Offline test of bin/jarvis's Vision integration against throwaway repos, with a stub
# `vision` (JARVIS_VISION_BIN) that records its argv and stdin, plus slow, failing, noisy
# and missing ones: the disabled baseline (acceptance test 1), feedback capture from a
# Claude Jarvis (hook prompt) and an agy Jarvis (hook lead working) with its skips and the
# idle guard's resend (3), hook isolation when vision is missing, slow or failing (4) and
# the `jarvis vision` pass-through. No model, no network, no real vision.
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
  exit "$fails"
) || fails=$((fails + $?))

echo "capture from an agy Jarvis (acceptance test 3)"
(
  mkdir -p "$tmp/lead/bin" && cd "$tmp/lead" || exit 1
  export FAKE_LOG="$tmp/lead.log" JARVIS_HOME="$tmp/jh-lead" PATH="$tmp/lead/bin:$PATH"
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
  hj=handoffs/.jarvis/launch/lead/.agents/hooks.json
  [ -f "$hj" ] && ! jq -r '."jarvis-lead".PreInvocation[0].command' "$hj" | grep -q '/dev/null'; check "agy's PreInvocation callback now reads its payload (no </dev/null)" $?
  lh() { (cd handoffs/.jarvis/launch/lead/.agents && sh -c "$(jq -r '."jarvis-lead".PreInvocation[0].command' hooks.json)"); } # as agy runs it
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
  pl "failing one" | lh; [ $? = 0 ] && [ "$(kind)" = working ]; check "a failing vision: exit 0, stamp written" $?
  vconf "JARVIS_VISION=1" "JARVIS_VISION_BIN=$tmp/no-such-vision"
  pl "missing one" | lh; [ $? = 0 ] && [ "$(kind)" = working ]; check "no vision: exit 0, stamp written" $?
  exit "$fails"
) || fails=$((fails + $?))
st_done
exit
}
