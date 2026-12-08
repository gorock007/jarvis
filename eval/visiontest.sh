#!/usr/bin/env bash
# Offline test of bin/jarvis's Vision integration against throwaway repos, with a stub
# `vision` (JARVIS_VISION_BIN) that records its argv and stdin, plus slow, failing, noisy
# and missing ones: the disabled baseline (acceptance test 1) and the `jarvis vision`
# pass-through. No model, no network, no real vision.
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
  exit "$fails"
) || fails=$((fails + $?))
st_done
exit
}
