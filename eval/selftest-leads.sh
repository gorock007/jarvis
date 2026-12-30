#!/usr/bin/env bash
# Offline tests on throwaway checkouts and the fake `superset`: a merge in a repo that keeps
# handoffs/ local, agy workers on Superset, and Jarvis itself on agy, codex or opencode
# (jarvis lead) through fake CLIs.
#
#   eval/selftest-leads.sh   (eval/selftest.sh runs it as "bin/jarvis git-ignored handoffs, agy and non-Claude leads (eval/selftest-leads.sh)")
# `[ … ]; check "…" $?` reads the test's own status, and the single-quoted scripts
# expand in the shell they're written for, not this one.
# shellcheck disable=SC2016,SC2034,SC2030,SC2031
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
. "$(cd "$(dirname "$0")" && pwd)/selftest-lib.sh"
need jq
sb_env
{
    # a repo that keeps handoffs/ local: git add would refuse those paths
    (
      mkdir -p "$tmp/ignored" && cd "$tmp/ignored" || exit 1
      git init -q; cp -R "$tpl/handoffs" .; echo t > tracked.txt; git add tracked.txt; git commit -qm init
      echo 'handoffs/' >> .git/info/exclude; $J start >/dev/null
      echo t2 > tracked.txt
      printf '# Ignored\nstatus: done\nagent: codex x\n## Files\n- tracked.txt — modified\n- handoffs/hi.md — this handoff\n' > handoffs/hi.md
      $J merge handoffs/hi.md --check >/dev/null 2>&1; check "merge --check: a listed git-ignored file isn't a mismatch" $?
      out=$($J merge handoffs/hi.md --no-push 2>&1); rc=$?
      [ $rc = 0 ] && [ "$(git show --name-only --format= HEAD)" = tracked.txt ] && [ -f handoffs/merged/hi.md ] \
        && printf '%s' "$out" | grep -q '^merge: not committed (git-ignored): .*handoffs/merged/hi.md'
      check "merge skips git-ignored untracked paths, commits the rest and names what it skipped" $?
      echo x > handoffs/note.txt; head=$(git rev-parse HEAD)
      printf '# Ignored brief\nworker: codex\nmodel: x\neffort: high\nstarted: <x> · terminal: ignored-run\n\n## Goal\nx\n' > handoffs/briefs/ignored.md
      mkdir -p handoffs/.jarvis/runs
      printf 'run: ignored-run\nbrief: handoffs/briefs/ignored.md\nagent: codex\nhost: superset\nstate: running\n' > handoffs/.jarvis/runs/ignored-run
      printf '%s\n' '- now · codex/x high · term ignored-run · handoffs/briefs/ignored.md · ignored' >> handoffs/OPEN.md
      printf '# Only ignored\nstatus: done\nagent: codex x\nbrief: handoffs/briefs/ignored.md\n## Files\n- handoffs/note.txt — created\n' > handoffs/hj.md
      : > "$FAKE_LOG"; out=$($J merge handoffs/hj.md --no-push 2>&1); rc=$?
      [ $rc = 0 ] && [ "$(git rev-parse HEAD)" = "$head" ] && [ ! -f handoffs/hj.md ] && [ -f handoffs/merged/hj.md ] \
        && ! grep -q 'ignored.md\|hj.md' handoffs/OPEN.md && grep -qx 'state: merged' handoffs/.jarvis/runs/ignored-run \
        && grep -q 'terminals close --workspace ws --terminal ignored-run' "$FAKE_LOG" \
        && printf '%s' "$out" | grep -q '^merge: filed handoffs/merged/hj.md with no commit (every path is git-ignored):'
      check "…and files an all-ignored handoff, updates OPEN, closes its run and leaves HEAD unchanged" $?
    ) || stopped $?

    # agy on Superset uses a plain terminal and a launch script, bypassing the preset's
    # model allowlist; a model id that names its effort takes no --effort.
    (
      mkdir -p "$tmp/agy-ss" && cd "$tmp/agy-ss" || exit 1
      export FAKE_LOG="$tmp/agy-ss.log"
      git init -q; cp -R "$tpl/handoffs" .; sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
      echo a > a.txt; git add -A; git commit -qm init; $J start >/dev/null
      mk g1 agy gemini-4-neon-high high; mk g2 agy gemini-4-neon medium
      $J spawn handoffs/briefs/g1.md >/dev/null 2>&1 && grep -q 'terminals create --workspace ws --command sh ' "$FAKE_LOG" \
        && ! grep -q 'agents create' "$FAKE_LOG" && [ -f handoffs/.jarvis/launch/g1.sh ] \
        && grep -q "JARVIS_MODEL='gemini-4-neon-high' JARVIS_EFFORT=''" handoffs/.jarvis/launch/g1.sh \
        && grep -q 'JARVIS_RUN="${SUPERSET_TERMINAL_ID:-}"' handoffs/.jarvis/launch/g1.sh \
        && grep -q 'Touch only the files it lists. Never run git commands that change state.' handoffs/.jarvis/launch/g1.sh \
        && grep -q '^agy() { command agy --add-dir ' handoffs/.jarvis/launch/g1.sh \
        && grep -q 'trustedWorkspaces' handoffs/.jarvis/launch/g1.sh \
        && grep -q 'hook event ended </dev/null' handoffs/.jarvis/launch/g1.sh \
        && jq -e '."jarvis-events" | has("PreInvocation") and has("Stop")' handoffs/.jarvis/launch/agy/.agents/hooks.json >/dev/null
      check "agy on Superset: terminal launch without a config, with model, prompt, hooks, trust and ended event" $?
      : > "$FAKE_LOG"; $J spawn handoffs/briefs/g2.md >/dev/null 2>&1 \
        && grep -q "JARVIS_MODEL='gemini-4-neon' JARVIS_EFFORT='medium'" handoffs/.jarvis/launch/g2.sh \
        && grep -q 'terminals create' "$FAKE_LOG" && ! grep -q 'agents create' "$FAKE_LOG"
      check "…a bare model id keeps the brief's effort" $?
      mkdir -p bin
      cat > bin/agy <<'EOT'
#!/bin/sh
printf 'agy %s\n' "$*" >> "$FAKE_LOG"
EOT
      cat > bin/tail <<'EOT'
#!/bin/sh
exit 0
EOT
      chmod +x bin/agy bin/tail
      PATH="$(pwd)/bin:$PATH" SUPERSET_TERMINAL_ID=term-1 sh handoffs/.jarvis/launch/g1.sh >/dev/null 2>&1
      grep '^agy ' "$FAKE_LOG" | grep -q -- '--add-dir .* --settings .*trustedWorkspaces.* --dangerously-skip-permissions --model gemini-4-neon-high -i ' \
        && ! grep '^agy ' "$FAKE_LOG" | grep -q -- '--effort' \
        && grep -q '"kind":"ended","run":"term-1"' handoffs/.jarvis/events/g1.jsonl
      check "…the launch runs agy with hooks, trust, permissions, model and prompt, then writes ended" $?
      echo g > g.txt; printf '# G\nstatus: done\nagent: agy gemini-4-neon-high\nbrief: handoffs/briefs/g1.md\n## Files\n- g.txt — created\n' > handoffs/hg.md
      $J merge handoffs/hg.md --no-push >/dev/null 2>&1 && git log -1 --format=%B | grep -qx 'Co-Authored-By: Antigravity <gemini-4-neon-high> worker'
      check "merge: an agy handoff gets the Antigravity worker trailer" $?
    ) || stopped $?

    # Jarvis itself on agy (JARVIS_LEAD_AGENT=agy): jarvis lead starts it with its own hooks,
    # it isn't a Claude session for the caps, its idle time comes from those hooks, the
    # watcher clears it with agy's /clear, and a 429 on its screen or in its Stop is loud
    (
      mkdir -p "$tmp/lead/bin" && cd "$tmp/lead" || exit 1
      # a short JARVIS_HOME: an agy lead runs under the supervisor, whose socket path has a limit
      jhl=$(mktemp -d /tmp/jl.XXXXXX) || exit 1; trap 'rm -rf "$jhl"' EXIT
      export FAKE_LOG="$tmp/lead.log" JARVIS_HOME="$jhl" PATH="$tmp/lead/bin:$PATH"
      unset CLAUDECODE ANTIGRAVITY_AGENT OPENCODE CODEX_THREAD_ID CODEX_SHELL JARVIS_ROLE
      cat > bin/agy <<'EOT'
#!/bin/sh
[ "$1" = plugin ] && { printf '%s\n' "${FAKE_AGY_PLUGINS:-[]}"; exit 0; }
echo "agy $*" >> "$FAKE_LOG"
EOT
      chmod +x bin/agy
      git init -q; cp -R "$tpl/handoffs" .; sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
      printf '%s\n' JARVIS_BATCH_SEC=0 JARVIS_AMBER_GLOBAL=4 JARVIS_AGY_QUOTA_REFRESH_MIN=0 >> handoffs/jarvis.conf   # status's background agy -p /quota would race the checks that agy never ran
      echo a > a.txt; git add -A; git commit -qm init
      out=$($J lead --print 2>&1) && printf '%s' "$out" | grep -q '^managed: ' && grep -q "^  command claude --settings '.*/launch/lead/preview/claude-settings.json' --dangerously-skip-permissions" handoffs/.jarvis/launch/lead/preview/lead.sh \
        && grep -q 'export JARVIS_AGENT=.claude. JARVIS_MODEL=.claude-opus-5-5. JARVIS_EFFORT=.high.' handoffs/.jarvis/launch/lead/preview/lead.sh \
        && jq -e '.hooks | (.UserPromptSubmit[0].hooks[0].command | test("hook lead working claude preview")) and (.Stop[0].hooks[0].command | test("hook lead stop claude preview")) and (.SessionEnd[0].hooks[0].command | test("hook lead unknown claude preview"))' handoffs/.jarvis/launch/lead/preview/claude-settings.json >/dev/null \
        && [ ! -e handoffs/.jarvis/lead-owner.json ] && [ ! -e handoffs/.jarvis/lead.launch ]
      check "lead=claude: jarvis lead --print previews a managed Claude (its own settings hooks, opus/high), and owns nothing" $?
      $J hook lead stop < "$here/hook-payloads/agy-stop.json"; [ ! -e handoffs/.jarvis/lead.stamp ]; check "…and jarvis hook lead writes nothing" $?
      echo 'JARVIS_LEAD_AGENT=agy' >> handoffs/jarvis.conf
      $J start >/dev/null && grep -qx 'Jarvis session: jarvis-t · agy/gemini-4-neon-high' handoffs/OPEN.md; check "lead=agy: start records the terminal, agent and model in OPEN.md" $?
      CLAUDECODE=1 $J start >/dev/null 2>&1; [ $? = 1 ]; check "…and Claude Code can't claim it without --force" $?
      mk l1 claude sonnet low; mk l2 claude sonnet low; mk l3 claude sonnet low; mk l4 claude sonnet low
      $J spawn handoffs/briefs/l1.md >/dev/null 2>&1 && $J spawn handoffs/briefs/l2.md >/dev/null 2>&1 && $J spawn handoffs/briefs/l3.md >/dev/null 2>&1
      check "caps: an agy Jarvis isn't a Claude session (3 Claude workers at cap 3)" $?
      out=$($J spawn handoffs/briefs/l4.md 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q '3 running Claude worker(s) (Jarvis runs on agy)'; check "…a fourth is refused, and the message says why" $?
      out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'agy has no jarvis plugin' && ! grep -q '^agy -' "$FAKE_LOG"; check "jarvis lead: refused while agy lacks the jarvis plugin" $?
      FAKE_AGY_PLUGINS='[{"name":"jarvis","enabled":true}]' $J lead >/dev/null 2>&1
      ld=$(ls -d handoffs/.jarvis/launch/lead/m-1-*)   # a managed lead: a folder per generation
      grep -F -- "agy --add-dir $(git rev-parse --show-toplevel)/$ld --settings {\"trustedWorkspaces\":[\"" "$FAKE_LOG" \
        | grep -F -- '--dangerously-skip-permissions --model gemini-4-neon-high -i You are Jarvis, on agy' | grep -q 'run handoffs/bin/jarvis start' \
        && ! grep '^agy ' "$FAKE_LOG" | grep -q -- '--effort' \
        && jq -e '."jarvis-lead" | (.PreInvocation[0].command | test("hook lead working agy 1")) and (.Stop[0].command | test("hook lead stop agy 1"))' "$ld/.agents/hooks.json" >/dev/null \
        && jq -e '.phase == "active" and .active.agent == "agy" and .active.generation == 1 and .supervisor == null' handoffs/.jarvis/lead-owner.json >/dev/null
      check "…with it: agy under the supervisor (gone with it), its hooks dir for generation 1, session trust, the model and the start prompt" $?
      lh() { (cd "$ld/.agents" && sh -c "$(jq -r --arg e "$1" '."jarvis-lead"[$e][0].command' hooks.json)"); } # run one, as agy does
      lh PreInvocation </dev/null && grep -q ' working$' handoffs/.jarvis/lead.stamp && $J status | grep -qx 'jarvis: agy/gemini-4-neon-high · not counted toward the Claude caps · idle 0 min'
      check "its PreInvocation hook stamps working; status shows it idle 0 min" $?
      lh Stop < "$here/hook-payloads/agy-stop.json" && grep -q ' stop$' handoffs/.jarvis/lead.stamp; check "…its Stop hook stamps stop" $?
      echo "$(( $(date +%s) - 70 * 60 )) working" > handoffs/.jarvis/lead.stamp; : > "$FAKE_LOG"
      printf '# t\nstatus: done\nbrief: handoffs/briefs/l1.md\n## Files\n- x\n' > handoffs/hl1.md
      $J watch --once >/dev/null; ! grep -q 'text /clear' "$FAKE_LOG" && grep -q 'send .*--text \[jarvis watch\] handoff handoffs/hl1.md' "$FAKE_LOG"
      check "watch: an agy Jarvis mid-turn (last stamp working) is woken, never cleared" $?
      echo "$(( $(date +%s) - 70 * 60 )) stop" > handoffs/.jarvis/lead.stamp; : > "$FAKE_LOG"
      printf '# t\nstatus: done\nbrief: handoffs/briefs/l1b.md\n## Files\n- x\n' > handoffs/hl1b.md
      $J watch --once >/dev/null; ! grep -q 'text /clear' "$FAKE_LOG" && grep -q 'send .*--text \[jarvis watch\] handoff handoffs/hl1b.md' "$FAKE_LOG"
      check "…idle 70 min after its Stop, agy is woken, not cleared (JARVIS_AGY_IDLE_CLEAR defaults to 0)" $?
      echo 'JARVIS_AGY_IDLE_CLEAR=1' >> handoffs/jarvis.conf
      echo "$(( $(date +%s) - 70 * 60 )) stop" > handoffs/.jarvis/lead.stamp; : > "$FAKE_LOG"
      printf '# t\nstatus: done\nbrief: handoffs/briefs/l2.md\n## Files\n- x\n' > handoffs/hl2.md
      $J watch --once >/dev/null; grep -q 'send .*--text /clear' "$FAKE_LOG" && grep -q 'send .*Fresh session.*You are Jarvis, on agy.*hl2.md' "$FAKE_LOG" \
        && grep -q ' cleared$' handoffs/.jarvis/lead.stamp && tail -n 1 handoffs/.jarvis/watch.log | grep -q "$(printf '\tcleared\thandoff\t1')"
      check "…with JARVIS_AGY_IDLE_CLEAR=1, idle 70 min after its Stop: agy's /clear, then the start prompt with the handoff; the idle clock restarts" $?
      # the watcher's clear is no turn: idle stays unknown (never cleared again) until a real one
      echo "$(( $(date +%s) - 70 * 60 )) cleared" > handoffs/.jarvis/lead.stamp; : > "$FAKE_LOG"
      $J status | grep -qx 'jarvis: idle unknown; automatic clear disabled until turn signals arrive'; check "…a 70-min-old cleared stamp is unknown idle in status" $?
      printf '# t\nstatus: done\nbrief: handoffs/briefs/l3.md\n## Files\n- x\n' > handoffs/hl3.md
      $J watch --once >/dev/null; ! grep -q 'text /clear' "$FAKE_LOG" && grep -q 'send .*--text \[jarvis watch\] handoff handoffs/hl3.md' "$FAKE_LOG"
      check "…and the watcher wakes it without another /clear" $?
      lh PreInvocation </dev/null && lh Stop < "$here/hook-payloads/agy-stop.json" && grep -q ' stop$' handoffs/.jarvis/lead.stamp \
        && echo "$(( $(date +%s) - 70 * 60 )) stop" > handoffs/.jarvis/lead.stamp; : > "$FAKE_LOG"
      printf '# t\nstatus: done\nbrief: handoffs/briefs/l4.md\n## Files\n- x\n' > handoffs/hl4.md
      $J watch --once >/dev/null; grep -q 'send .*--text /clear' "$FAKE_LOG" && grep -q ' cleared$' handoffs/.jarvis/lead.stamp
      check "…after a real turn (working, then stop) 70 min ago, it clears again" $?
      # a lead.launch from another terminal than OPEN.md's: its hooks aren't this Jarvis's
      sed 's/^terminal: .*/terminal: other-t/' handoffs/.jarvis/lead.launch > handoffs/.jarvis/ll && mv handoffs/.jarvis/ll handoffs/.jarvis/lead.launch
      echo "$(( $(date +%s) - 70 * 60 )) stop" > handoffs/.jarvis/lead.stamp; : > "$FAKE_LOG"
      out=$($J status)
      printf '%s' "$out" | grep -q "^jarvis: jarvis lead last started Jarvis in terminal other-t, not OPEN.md's jarvis-t: .*handoffs/bin/jarvis lead" \
        && printf '%s' "$out" | grep -qx 'jarvis: idle unknown; automatic clear disabled until turn signals arrive' \
        && ! printf '%s' "$out" | grep -q 'idle 70 min'
      check "a lead.launch from another terminal: status names the mismatch, idle unknown" $?
      printf '# t\nstatus: done\nbrief: handoffs/briefs/l1.md\n## Files\n- x\n' > handoffs/hl5.md
      $J watch --once >/dev/null; ! grep -q 'text /clear' "$FAKE_LOG" && grep -q 'send .*--text \[jarvis watch\] handoff handoffs/hl5.md' "$FAKE_LOG"
      check "…the watcher wakes it without a /clear" $?
      $J start >/dev/null && grep -q ' unknown$' handoffs/.jarvis/lead.stamp; check "…jarvis start in this terminal resets the old launch's stop stamp to unknown" $?
      sed 's/^terminal: .*/terminal: jarvis-t/' handoffs/.jarvis/lead.launch > handoffs/.jarvis/ll && mv handoffs/.jarvis/ll handoffs/.jarvis/lead.launch
      echo "$(( $(date +%s) - 70 * 60 )) stop" > handoffs/.jarvis/lead.stamp
      $J start >/dev/null && grep -q ' stop$' handoffs/.jarvis/lead.stamp; check "…a start in the launch's own terminal keeps its stamp" $?
      echo "$(date +%s) cleared" > handoffs/.jarvis/lead.stamp
      FAKE_SCREEN='he said `RESOURCE_EXHAUSTED (code 429)` once' $J watch --once >/dev/null; [ ! -e handoffs/.jarvis/lead-limit ]; check "watch: a 429 quoted in backticks on Jarvis's screen isn't one" $?
      out=$(FAKE_SCREEN=$(printf 'Model unavailable (attempt 9/9)\n⚠ RESOURCE_EXHAUSTED (code 429)\n>') $J watch --once)
      printf '%s' "$out" | grep -q 'JARVIS IS LIMITED' && grep -qx 'source: screen' handoffs/.jarvis/lead-limit \
        && tail -n 1 handoffs/.jarvis/watch.log | grep -q "$(printf '\tjarvis-limit\tscreen\t1')"
      check "watch: a 429 on an agy Jarvis's screen: said loudly, logged as jarvis-limit" $?
      $J status | grep -q '^JARVIS IS LIMITED: its screen showed "⚠ RESOURCE_EXHAUSTED (code 429)"'; check "…status shows it" $?
      out=$(FAKE_SCREEN=$(printf 'Model unavailable (attempt 9/9)\n⚠ RESOURCE_EXHAUSTED (code 429)\n>') $J watch --once); ! printf '%s' "$out" | grep -q 'JARVIS IS LIMITED'
      check "…once an hour, not every tick" $?
      $J watch --once | grep -q 'no longer shows the quota error' && [ ! -e handoffs/.jarvis/lead-limit ] && ! $J status | grep -q 'JARVIS IS LIMITED'; check "…and lifts when the screen moves on" $?
      g=$(sed -n 's/^generation: //p' handoffs/.jarvis/lead.launch)   # the hooks name their launch
      jq '.error = "RESOURCE_EXHAUSTED (code 429): Resource has been exhausted"' "$here/hook-payloads/agy-stop.json" | $J hook lead stop agy "$g"
      grep -qx 'source: hook' handoffs/.jarvis/lead-limit && $J watch --once | grep -q 'JARVIS IS LIMITED'; check "a Stop whose error is a 429 marks Jarvis limited; the watcher says so" $?
      $J hook lead stop agy "$g" < "$here/hook-payloads/agy-stop.json"; [ ! -e handoffs/.jarvis/lead-limit ]; check "…a clean Stop lifts it" $?
    ) || stopped $?

    # Jarvis on codex or opencode (and agy) through lib/lead.sh's adapter rows: fake CLIs run
    # what jarvis lead hands them (codex's -c hooks parsed as TOML and run; opencode's plugin
    # imported from OPENCODE_CONFIG_CONTENT by node and fed events without awaiting them), in
    # a checkout whose path has a space, an apostrophe, a double quote and a #
    (
      unset CLAUDECODE ANTIGRAVITY_AGENT OPENCODE CODEX_THREAD_ID CODEX_SHELL JARVIS_ROLE OPENCODE_CONFIG_CONTENT
      lb="$tmp/lead-bin"; mkdir -p "$lb"
      export FAKE_LOG="$tmp/ld.log" FAKE_DIR="$tmp/ld-fake" PATH="$lb:$PATH" JARVIS_LEAD_SETTLE_SEC=0
      mkdir -p "$FAKE_DIR"
      py=$(command -v python3)
      # fake codex: argv, the role's env and each -c hooks.<Event> (parsed as TOML) saved; nothing run
      cat > "$lb/codex" <<EOF
#!$py
import json, os, sys, tomllib
a = sys.argv[1:]; hooks = {}
for i, x in enumerate(a[:-1]):
    if x == "-c" and a[i + 1].startswith("hooks."):
        k, v = a[i + 1][6:].split("=", 1)
        hooks[k] = tomllib.loads("v = " + v)["v"]
d = os.environ["FAKE_DIR"]
json.dump({"argv": a, "role": os.environ.get("JARVIS_ROLE"), "launched": os.environ.get("JARVIS_LEAD_LAUNCHED_AGENT")}, open(d + "/codex-argv.json", "w"))
json.dump(hooks, open(d + "/codex-hooks.json", "w"))
open(os.environ["FAKE_LOG"], "a").write("codex ran\n")
EOF
      # fake opencode: argv and OPENCODE_CONFIG_CONTENT saved; oc-drive.mjs then plays events into its plugin
      cat > "$lb/opencode" <<'EOF'
#!/bin/sh
node -e 'require("fs").writeFileSync(process.env.FAKE_DIR + "/oc-argv.json", JSON.stringify(process.argv.slice(1)))' -- "$@"
printf '%s' "${OPENCODE_CONFIG_CONTENT:-}" > "$FAKE_DIR/oc-config.json"
echo "opencode ran" >> "$FAKE_LOG"
EOF
      cat > "$lb/agy" <<'EOF'
#!/bin/sh
[ "$1" = plugin ] && { echo '[{"name":"jarvis","enabled":true}]'; exit 0; }
echo "agy $*" >> "$FAKE_LOG"
EOF
      chmod +x "$lb/codex" "$lb/opencode" "$lb/agy"
      # the plugin, as OpenCode's bus calls it: chat.message and event, none awaited; then the queue drained
      cat > "$FAKE_DIR/oc-drive.mjs" <<'EOF'
import { readFileSync } from "node:fs";
const cfg = JSON.parse(readFileSync(process.env.FAKE_DIR + "/oc-config.json", "utf8"));
const url = cfg.plugin.find((u) => u.includes("lead-opencode.mjs"));
const hooks = await (await import(url)).JarvisLeadEvents({});
let last = Promise.resolve();
for (const l of readFileSync(process.argv[2], "utf8").split("\n").filter(Boolean)) {
  const s = JSON.parse(l);
  if (s.chat) last = hooks["chat.message"]({ sessionID: s.chat.sid, agent: s.chat.agent ?? "build" }, { parts: [{ type: "text", text: s.chat.text }] });
  else last = hooks.event({ event: s.event });
}
await last;
EOF
      fire() { # $1 = Codex event: its saved hook commands run with $2 as the payload, as Codex does
        "$py" - "$1" "$2" <<'EOF'
import json, os, subprocess, sys
for g in json.load(open(os.environ.get("FIRE_HOOKS") or os.environ["FAKE_DIR"] + "/codex-hooks.json")).get(sys.argv[1], []):
    for h in g["hooks"]:
        r = subprocess.run(h["command"], shell=True, input=sys.argv[2], text=True, capture_output=True, timeout=h.get("timeout", 10))
        if sys.argv[1] == "Stop": assert json.loads(r.stdout) == {}, r.stdout
EOF
      }
      oc() { printf '%s\n' "$@" > "$FAKE_DIR/steps.jsonl"; node "$FAKE_DIR/oc-drive.mjs" "$FAKE_DIR/steps.jsonl"; }
      ups() { printf '{"session_id":"%s","hook_event_name":"UserPromptSubmit","prompt":"%s"}' "$1" "$2"; }
      cstop() { printf '{"session_id":"%s","hook_event_name":"Stop","stop_hook_active":false,"last_assistant_message":"%s"}' "$1" "${2:-ok}"; }
      noran() { ! grep -q ' ran$' "$FAKE_LOG"; }   # no fake CLI was started
      kind() { awk '{print $2}' handoffs/.jarvis/lead.stamp; }
      ago() { echo "$(( $(date +%s) - $1 * 60 )) $2" > handoffs/.jarvis/lead.stamp; }
      st() { sed -n "s/^$1: //p" handoffs/.jarvis/lead.state 2>/dev/null; }
      gen() { sed -n 's/^generation: //p' handoffs/.jarvis/lead.launch; }
      argv() { jq -r '.argv | join("\n")' "$FAKE_DIR/codex-argv.json"; }
      mkrepo() { # $1 = name, then jarvis.conf lines; leaves the shell in it
        r="$tmp/ld $1 o'q\"#/repo"; mkdir -p "$r" && cd "$r" || exit 1
        git init -q; cp -R "$tpl/handoffs" .; sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
        shift; printf '%s\n' JARVIS_BATCH_SEC=0 JARVIS_AMBER_GLOBAL=4 "$@" >> handoffs/jarvis.conf
        mkdir -p handoffs/skills/jarvis-run && cp -R "$here/../plugins/jarvis/skills/run/." handoffs/skills/jarvis-run/
        echo a > a.txt; git add -A; git commit -qm init; : > "$FAKE_LOG"; rm -f "$FAKE_DIR"/*.json
        export JARVIS_HOME="$tmp/jh-ld-$1"
      }

      mkrepo typo JARVIS_LEAD_AGENT=gemini
      out=$($J status 2>&1); printf '%s' "$out" | grep -q 'JARVIS_LEAD_AGENT=gemini is not claude, agy, codex or opencode: Jarvis is treated as Claude' \
        && printf '%s' "$out" | grep -q '^claude sessions:'; check "lead=unknown: status warns and counts it as Claude" $?
      out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'give claude, agy, codex or opencode' && noran; check "…and jarvis lead refuses it" $?

      if [ -n "$py" ] && "$py" -c 'import tomllib' 2>/dev/null; then
        mkrepo codex JARVIS_LEAD_AGENT=codex; $J start >/dev/null
        grep -qx 'Jarvis session: jarvis-t · codex/gpt-6.3-astra' handoffs/OPEN.md; check "lead=codex: start records codex/gpt-6.3-astra in OPEN.md" $?
        $J lead >/dev/null 2>&1
        a=$(argv); p=$(jq -r '.argv[-1]' "$FAKE_DIR/codex-argv.json")
        printf '%s\n' "$a" | grep -qx -- --no-daemon && printf '%s\n' "$a" | grep -qx gpt-6.3-astra && printf '%s\n' "$a" | grep -qx 'model_reasoning_effort=high' \
          && [ "$(printf '%s\n' "$a" | grep -cx -- --dangerously-bypass-approvals-and-sandbox)" = 1 ] && printf '%s\n' "$a" | grep -qx -- --dangerously-bypass-hook-trust \
          && [ "$(printf '%s\n' "$a" | tail -n 2 | head -n 1)" = -- ] && jq -e '.role == "lead" and .launched == "codex"' "$FAKE_DIR/codex-argv.json" >/dev/null
        check "jarvis lead (codex): gpt-6.3-astra, effort high, no daemon, both bypass flags once, the prompt one argument after --, JARVIS_ROLE=lead" $?
        case "$p" in "You are Jarvis, on codex"*"Read handoffs/skills/jarvis-run/SKILL.md in full"*"handoffs/OPEN.md"*"run handoffs/bin/jarvis start, then tell the user what is open.") true ;; *) false ;; esac
        check "…its prompt: the role first, the skill's file, OPEN.md, then jarvis start" $?
        jq -e '[keys[]] == ["Interrupt","SessionEnd","Stop","UserPromptSubmit"] and .Interrupt[0].hooks[0].timeout == 3 and .SessionEnd[0].hooks[0].timeout == 3
          and .Stop[0].hooks[0].timeout == 10 and .UserPromptSubmit[0].hooks[0].timeout == 10
          and all(.[][0].hooks[0].command; test("hook lead (working|stop|unknown) codex [0-9]"))' "$FAKE_DIR/codex-hooks.json" >/dev/null \
          && ! argv | grep -q '^notify' && [ "$(kind)" = unknown ]
        check "…its hooks: UserPromptSubmit, Stop, Interrupt, SessionEnd, naming codex and the launch (TOML parsed); no notify; idle unknown at first" $?
        $J status | grep -qx 'jarvis: idle unknown; automatic clear disabled until turn signals arrive'; check "…status says idle is unknown and nothing clears it" $?
        g=$(gen); fire UserPromptSubmit "$(ups S1 'say hi')"; [ "$(kind)" = unknown ] && [ -z "$(st root)" ]; check "codex hooks: a prompt without the role binds no session" $?
        fire UserPromptSubmit "$(ups S1 'You are Jarvis, on codex (x)')"; [ "$(kind)" = working ] && [ "$(st root)" = S1 ] \
          && $J status | grep -qx 'jarvis: codex/gpt-6.3-astra high · not counted toward the Claude caps · idle 0 min'
        check "…the role prompt binds its session: working, status idle 0 min" $?
        fire Stop "$(cstop S2)"; [ "$(kind)" = working ]; check "…another session's Stop (a subagent) changes nothing" $?
        fire Stop "$(cstop S1 'you have hit your usage limit, quota exceeded')"; [ "$(kind)" = stop ] && [ ! -e handoffs/.jarvis/lead-limit ]
        check "…its own Stop (output {}) stamps stop; quota words in its last message aren't a limit" $?
        ago 70 stop; fire Stop "$(cstop S1)"; [ "$(awk '{print $1}' handoffs/.jarvis/lead.stamp)" -le $(( $(date +%s) - 69 * 60 )) ]; check "…a second Stop keeps the first one's time" $?
        ago 70 working; [ "$($J status | grep -c 'idle 0 min')" = 1 ]; check "…working 70 min ago is still idle 0" $?
        echo "$(( $(date +%s) + 600 )) stop" > handoffs/.jarvis/lead.stamp; $J status | grep -q 'idle unknown'; check "…a stamp from the future is unknown" $?
        ago 5 stop; for x in "working codex bogus" "working opencode $g" "working codex"; do
          # shellcheck disable=SC2086
          $J hook lead $x < <(ups S1 'You are Jarvis, on codex'); done
        JARVIS_ROLE=worker $J hook lead working codex "$g" < <(ups S1 'You are Jarvis, on codex')
        [ "$(kind)" = stop ] && [ ! -d handoffs/.jarvis/events ]; check "…a wrong generation, a wrong agent, no generation, a worker's call: dropped; no worker event file" $?
        fire Interrupt '{"session_id":"S1","hook_event_name":"Interrupt"}'; [ "$(kind)" = unknown ] && [ -z "$($J status | grep -o 'idle [0-9]* min')" ]; check "…Interrupt makes idle unknown" $?
        fire UserPromptSubmit "$(ups S1 'next')"; fire Stop "$(cstop S1)"; ago 70 stop; : > "$FAKE_LOG"
        printf '# t\nstatus: done\nbrief: handoffs/briefs/c1.md\n## Files\n- x\n' > handoffs/hc1.md
        FAKE_SEND_FAIL_RE='^/clear$' $J watch --once >/dev/null; [ -f handoffs/.jarvis/watch.pending ] && [ "$(st root)" = S1 ] && [ -z "$(st reset)" ] && [ "$(kind)" = stop ]
        check "watch (codex): a /clear that can't be sent keeps the batch and the session as they were" $?
        : > "$FAKE_LOG"; $J watch --once >/dev/null
        grep -q 'send .*--text /clear' "$FAKE_LOG" && grep 'send .*--text' "$FAKE_LOG" | tail -n 1 | grep -q -- "--text You are Jarvis, on codex.*SKILL.md.*handoffs/OPEN.md.*\[jarvis watch\] Fresh session.*hc1.md" \
          && [ "$(st reset)" = requested ] && [ "$(st oldroot)" = S1 ] && ! cut -f2 handoffs/.jarvis/watch.log | grep -qx cleared \
          && cut -f2 handoffs/.jarvis/watch.log | grep -qx reset-requested && [ ! -e handoffs/.jarvis/watch.pending ]
        check "…idle 70 min: /clear, then the role prompt with the handoff; only reset-requested is logged, nothing claims it cleared" $?
        $J status | grep -q 'waits for a new session to confirm it'; check "…status: waiting for a new session" $?
        fire Stop "$(cstop S1)"; [ "$(kind)" = unknown ]; check "…a late Stop of the old session can't make it idle" $?
        fire UserPromptSubmit "$(ups S3 'You are Jarvis, on codex (fresh)')"; [ "$(st root)" = S3 ] && [ -z "$(st reset)" ] && [ "$(kind)" = working ] \
          && tail -n 1 handoffs/.jarvis/watch.log | cut -f2 | grep -qx reset-confirmed
        check "…the role prompt from a new session confirms the clear" $?
        fire Stop "$(cstop S3)"; ago 70 stop; printf '# t\nstatus: done\nbrief: handoffs/briefs/c2.md\n## Files\n- x\n' > handoffs/hc2.md; : > "$FAKE_LOG"
        FAKE_SEND_FAIL_RE='^You are Jarvis' $J watch --once >/dev/null; [ "$(st prompt)" = pending ] && [ -f handoffs/.jarvis/watch.pending ]
        check "…a fresh prompt that can't be sent stays owed, and the batch with it" $?
        : > "$FAKE_LOG"; $J watch --once >/dev/null; ! grep -q 'text /clear' "$FAKE_LOG" && grep -q 'send .*--text You are Jarvis, on codex.*hc2.md' "$FAKE_LOG" && [ -z "$(st prompt)" ]
        check "…next tick: the prompt again, never a second /clear" $?
        fire UserPromptSubmit "$(ups S3 'You are Jarvis, on codex (same)')"; [ "$(st reset)" = unconfirmed ] && $J status | grep -q 'reset unconfirmed'
        check "…the role prompt from the old session: reset unconfirmed, status says so" $?
        fire Stop "$(cstop S3)"; ago 70 stop; printf '# t\nstatus: done\nbrief: handoffs/briefs/c3.md\n## Files\n- x\n' > handoffs/hc3.md; : > "$FAKE_LOG"
        $J watch --once >/dev/null; ! grep -q 'text /clear' "$FAKE_LOG" && grep -q 'send .*--text \[jarvis watch\] handoff handoffs/hc3.md' "$FAKE_LOG"
        check "…and then it is woken, not cleared again" $?
        # limits on the screen
        out=$(FAKE_SCREEN=$(printf '\033[31m■ You’ve hit your usage limit. Try again at 5pm.\033[0m\n›') $J watch --once)
        printf '%s' "$out" | grep -q 'JARVIS IS LIMITED: codex/gpt-6.3-astra: its screen showed ■ You’ve hit your usage limit' && grep -qx 'source: screen' handoffs/.jarvis/lead-limit \
          && $J status | grep -q "^JARVIS IS LIMITED: its screen showed .* (codex/gpt-6.3-astra). Codex's /status"
        check "codex limit: its usage-limit screen (colour codes stripped): loud, with codex's advice in status" $?
        : > "$tmp/ld-empty"; FAKE_SCREEN_FILE="$tmp/ld-empty" $J watch --once >/dev/null
        fire Stop "$(cstop S3)"; [ -f handoffs/.jarvis/lead-limit ]; check "…an empty screen read and a clean Stop don't lift it" $?
        ago 70 stop; printf '# t\nstatus: done\nbrief: handoffs/briefs/c4.md\n## Files\n- x\n' > handoffs/hc4.md; : > "$FAKE_LOG"
        FAKE_SCREEN='■ You’ve hit your usage limit.' $J watch --once >/dev/null; ! grep -q 'text /clear' "$FAKE_LOG"; check "…a limited Jarvis isn't cleared" $?
        $J watch --once | grep -q 'no longer shows the quota error' && [ ! -e handoffs/.jarvis/lead-limit ]; check "…a screen without it lifts it" $?
        FAKE_SCREEN="You've hit your usage limit." $J watch --once | grep -q 'JARVIS IS LIMITED'; check "…the same error again rings again (straight apostrophe too)" $?
        $J watch --once >/dev/null
        for s in 'he said `You’ve hit your usage limit` once' 'HTTP 429 from the proxy' 'grep -E "rate limit (reached|exceeded)" src/limits.rs'; do
          FAKE_SCREEN=$s $J watch --once >/dev/null; [ ! -e handoffs/.jarvis/lead-limit ] || { rm -f handoffs/.jarvis/lead-limit; false; }; check "…not a limit: $s" $?
        done
        # the same checkout, one more launch: generations, nesting, ask
        old=$(gen); : > "$FAKE_LOG"; $J lead --print > "$tmp/ld-print" 2>&1; [ "$(gen)" = "$old" ] && noran && grep -q 'launch/lead/preview/lead.sh' "$tmp/ld-print" \
          && grep -q "hook lead working codex preview" handoffs/.jarvis/launch/lead/preview/lead.sh
        check "lead --print: runs nothing, keeps the running launch, writes a preview of its own" $?
        for v in CODEX_THREAD_ID=x CODEX_SHELL=1 OPENCODE=1 ANTIGRAVITY_AGENT=1 CLAUDECODE=1 JARVIS_ROLE=worker; do
          : > "$FAKE_LOG"; out=$(env "$v" "$J" lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'runs inside an agent' && noran; check "lead refused inside an agent: $v" $?
        done
        cp "$FAKE_DIR/codex-hooks.json" "$FAKE_DIR/old-hooks.json"
        CODEX_HOME="$tmp/ch" $J lead >/dev/null 2>&1; [ "$(gen)" != "$old" ]; check "…CODEX_HOME alone is no agent" $?
        FIRE_HOOKS="$FAKE_DIR/old-hooks.json" fire UserPromptSubmit "$(ups S9 'You are Jarvis, on codex')"; [ -z "$(st root)" ] && [ "$(kind)" = unknown ]; check "…the old launch's hooks are stale after a relaunch" $?
        (rm "$FAKE_DIR/codex-hooks.json"; printf '%s\n' JARVIS_LEAD_MODEL=gpt-5.6-sol JARVIS_LEAD_EFFORT=medium JARVIS_LEAD_PERMISSIONS=ask >> handoffs/jarvis.conf; $J lead >/dev/null 2>&1)
        a=$(argv); printf '%s\n' "$a" | grep -qx gpt-5.6-sol && printf '%s\n' "$a" | grep -qx 'model_reasoning_effort=medium' \
          && ! printf '%s\n' "$a" | grep -q -- --dangerously-bypass-approvals && printf '%s\n' "$a" | grep -qx -- --dangerously-bypass-hook-trust
        check "lead=codex, PERMISSIONS=ask: its model and effort, no approvals bypass (hook trust kept)" $?
        for l in 'codex --yolo -- "$JARVIS_PROMPT"' 'codex -a never --sandbox danger-full-access -- "$JARVIS_PROMPT"' 'env X=1 codex -- "$JARVIS_PROMPT"' '/usr/local/bin/codex -- "$JARVIS_PROMPT"'; do
          printf "JARVIS_AGENT_codex='%s'\n" "$l" >> handoffs/jarvis.conf; : > "$FAKE_LOG"
          out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'JARVIS_AGENT_codex' && noran; check "…ask refuses a launch line that would skip approvals or miss the wrapper: ${l% --*}" $?
          sed -i.bak '/^JARVIS_AGENT_codex=/d' handoffs/jarvis.conf
        done
        printf '%s\n' JARVIS_LEAD_PERMISSIONS=full 'JARVIS_LEAD_MODEL=OpenAI/Claude-FABLE-5' >> handoffs/jarvis.conf
        : > "$FAKE_LOG"; out=$($J lead --force 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'Fable never runs Jarvis' && noran; check "…a Fable model in any case, behind a provider, refused even with --force" $?
        printf '%s\n' JARVIS_LEAD_MODEL= >> handoffs/jarvis.conf
        FAKE_OPEN=other-t; export FAKE_OPEN; sed -i.bak 's/^Jarvis session: .*/Jarvis session: other-t · codex\/gpt-6-astra/' handoffs/OPEN.md
        : > "$FAKE_LOG"; out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'another Jarvis (other-t) is still open' && noran; check "…another live Jarvis terminal: refused, not taken over" $?
        unset FAKE_OPEN; $J start >/dev/null && $J start >/dev/null; check "…jarvis start again in its own terminal is fine" $?
        JARVIS_LEAD_LAUNCHED_AGENT=agy $J start 2>&1 >/dev/null | grep -q 'started as agy, and handoffs/jarvis.conf now says codex'; check "…a Jarvis started as another agent is told" $?
        $J doctor 2>/dev/null | grep -q 'Jarvis runs on codex: it is never among them'; check "doctor names codex" $?
        ! $J status | grep -qi agy; check "status for a codex Jarvis says nothing of agy" $?
        mk m1 claude sonnet low; mk m2 claude sonnet low; mk m3 claude sonnet low; mk m4 claude sonnet low
        $J spawn handoffs/briefs/m1.md >/dev/null 2>&1 && $J spawn handoffs/briefs/m2.md >/dev/null 2>&1 && $J spawn handoffs/briefs/m3.md >/dev/null 2>&1
        check "caps: a codex Jarvis isn't a Claude session (3 Claude workers at cap 3)" $?
        out=$($J spawn handoffs/briefs/m4.md 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q '3 running Claude worker(s) (Jarvis runs on codex)'; check "…a fourth is refused, and says why" $?
        # instructions: the file copy is required, --force or not
        : > handoffs/skills/jarvis-run/references/hosts.md; : > "$FAKE_LOG"
        out=$($J lead --force 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'references/hosts.md is missing or empty' && noran; check "lead: an empty reference of the skill copy refuses, --force too" $?
        rm handoffs/skills/jarvis-run/SKILL.md; out=$($J lead --print 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'SKILL.md is missing or empty.*Re-run jarvis:setup'; check "…so does a missing SKILL.md" $?
        mv "$lb/codex" "$lb/codex.off"; cp -R "$here/../plugins/jarvis/skills/run/." handoffs/skills/jarvis-run/
        out=$(PATH="$lb:/usr/bin:/bin" "$BASH" "$J" lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'no codex on PATH'; check "…no codex on PATH: named" $?
        mv "$lb/codex.off" "$lb/codex"
      else
        echo "  (codex lead checks skipped: python3 has no tomllib)"
      fi

      if command -v node >/dev/null 2>&1; then
        mkrepo opencode JARVIS_LEAD_AGENT=opencode; $J start >/dev/null
        out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'JARVIS_LEAD_MODEL is empty: an OpenCode Jarvis needs one' && noran
        check "lead=opencode: no model refuses, nothing started" $?
        echo JARVIS_LEAD_MODEL=gpt >> handoffs/jarvis.conf; $J lead >/dev/null 2>&1; [ $? = 1 ] && noran; check "…a model that isn't provider/model refuses" $?
        echo JARVIS_LEAD_MODEL=prov//m-1 >> handoffs/jarvis.conf; $J lead >/dev/null 2>&1; [ $? = 1 ] && noran; check "…nor does one with an empty part" $?
        printf '%s\n' JARVIS_LEAD_MODEL=openrouter/org/m-1 JARVIS_LEAD_EFFORT=high >> handoffs/jarvis.conf
        out=$($J lead 2>&1); printf '%s' "$out" | grep -q 'takes no effort setting'; check "…a model id with a / of its own (openrouter/org/model) is taken" $?
        printf '%s\n' JARVIS_LEAD_MODEL=prov/m-1 JARVIS_LEAD_EFFORT=high >> handoffs/jarvis.conf
        out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'takes no effort setting'; check "…an effort refuses" $?
        echo JARVIS_LEAD_EFFORT= >> handoffs/jarvis.conf
        out=$(OPENCODE_CONFIG_CONTENT='{"plugin":' $J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q "OPENCODE_CONFIG_CONTENT can't take the lead plugin" && noran
        check "…an OPENCODE_CONFIG_CONTENT that isn't JSON refuses, nothing started" $?
        OPENCODE_CONFIG_CONTENT='{"plugin":"x"}' $J lead >/dev/null 2>&1; [ $? = 1 ] && noran; check "…nor one whose plugin isn't a list" $?
        OPENCODE_CONFIG_CONTENT='{"theme":"t","plugin":["file:///elsewhere/p.js"]}' $J lead >/dev/null 2>&1
        [ "$(jq -r 'join(" ")' "$FAKE_DIR/oc-argv.json" | sed 's/ --prompt .*//')" = '--agent build --auto -m prov/m-1' ] \
          && jq -r '.[-1]' "$FAKE_DIR/oc-argv.json" | grep -q '^You are Jarvis, on opencode .*jarvis-run/SKILL.md.*run handoffs/bin/jarvis start, then tell the user what is open\.$' \
          && jq -e '.theme == "t" and (.plugin | length) == 2 and .plugin[0] == "file:///elsewhere/p.js" and (.plugin[1] | test("lead-opencode.mjs$"))' "$FAKE_DIR/oc-config.json" >/dev/null
        check "jarvis lead (opencode): build agent, --auto, its model, the role prompt; the plugin added to the user's config, the rest kept" $?
        g=$(gen); P='You are Jarvis, on opencode (x)'
        oc '{"chat":{"sid":"R","text":"'"$P"'"}}' '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"busy"}}}}' \
          '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"busy"}}}}' \
          '{"event":{"type":"session.created","properties":{"sessionID":"C","info":{"id":"C","parentID":"R"}}}}' \
          '{"event":{"type":"session.status","properties":{"sessionID":"C","status":{"type":"busy"}}}}' \
          '{"event":{"type":"session.status","properties":{"sessionID":"C","status":{"type":"idle"}}}}' \
          '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"idle"}}}}' '{"event":{}}' '{"event":{"type":"session.status"}}' '{"event":{"type":"session.error","properties":{}}}'
        [ "$(st root)" = R ] && [ "$(kind)" = stop ]; check "opencode plugin: the role prompt binds the root; busy, a subagent's turn, then idle, unawaited: stop lands last" $?
        oc '{"chat":{"sid":"R","text":"go"}}' '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"busy"}}}}' \
          '{"event":{"type":"session.status","properties":{"sessionID":"U","status":{"type":"busy"}}}}' '{"event":{"type":"session.status","properties":{"sessionID":"U","status":{"type":"idle"}}}}' \
          '{"chat":{"sid":"V","agent":"plan","text":"'"$P"'"}}'
        [ "$(kind)" = working ] && [ "$(st root)" = R ]; check "…another root's idle and a plan agent's role prompt don't touch the working lead" $?
        oc '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"busy"}}}}' \
          '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"retry","attempt":1,"message":"Too Many Requests","next":1}}}}'
        grep -qx 'source: hook' handoffs/.jarvis/lead-limit && [ "$(kind)" = working ]; check "…a retry with Too Many Requests: limited, still working" $?
        oc '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"busy"}}}}' \
          '{"event":{"type":"session.error","properties":{"sessionID":"R","error":{"name":"APIError","data":{"message":"","statusCode":429}}}}}' \
          '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"idle"}}}}'
        [ -f handoffs/.jarvis/lead-limit ] && [ "$(kind)" = stop ]; check "…an error (HTTP 429) then idle: stopped, the limit kept" $?
        $J status | grep -q '^JARVIS IS LIMITED: its hook showed .* (opencode/prov/m-1). check the quota and billing'; check "…status says so, with opencode's advice" $?
        oc '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"busy"}}}}' '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"idle"}}}}'
        [ ! -e handoffs/.jarvis/lead-limit ]; check "…a clean turn lifts it" $?
        oc '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"busy"}}}}' \
          '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"retry","attempt":1,"message":"Provider is overloaded","next":1}}}}' \
          '{"event":{"type":"session.error","properties":{"sessionID":"R","error":{"name":"APIError","data":{"message":"Service Unavailable","statusCode":503}}}}}'
        [ ! -e handoffs/.jarvis/lead-limit ] && [ "$(kind)" = unknown ]; check "…overload and a 503 aren't limits; an error leaves idle unknown" $?
        oc '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"idle"}}}}'; ago 70 stop; : > "$FAKE_LOG"
        printf '# t\nstatus: done\nbrief: handoffs/briefs/o1.md\n## Files\n- x\n' > handoffs/ho1.md
        $J watch --once >/dev/null; grep -q 'send .*--text /new' "$FAKE_LOG" && grep -q 'send .*--text You are Jarvis, on opencode.*\[jarvis watch\] Fresh session.*ho1.md' "$FAKE_LOG" \
          && [ "$(st reset)" = requested ] && ! grep -q 'terminals close\|text /clear' "$FAKE_LOG"
        check "watch (opencode): idle 70 min: /new, then the role prompt; no host clear" $?
        oc '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"busy"}}}}' '{"event":{"type":"session.status","properties":{"sessionID":"R","status":{"type":"idle"}}}}'
        [ "$(kind)" = unknown ]; check "…the old root's late turn can't make it idle" $?
        oc '{"chat":{"sid":"N","text":"'"$P"' fresh"}}' '{"event":{"type":"session.status","properties":{"sessionID":"N","status":{"type":"busy"}}}}'
        [ "$(st root)" = N ] && [ -z "$(st reset)" ] && [ "$(kind)" = working ]; check "…the new root's role prompt confirms it" $?
        for s in 'Too Many Requests' 'Quota exceeded. Check your plan and billing details.'; do
          out=$(FAKE_SCREEN=$s $J watch --once); printf '%s' "$out" | grep -q 'JARVIS IS LIMITED: opencode/prov/m-1'; check "opencode limit on its screen: $s" $?
          $J watch --once >/dev/null
        done
        FAKE_SCREEN='error 429' $J watch --once >/dev/null; [ ! -e handoffs/.jarvis/lead-limit ]; check "…a bare 429 on its screen isn't one" $?
        printf '%s\n' JARVIS_LEAD_PERMISSIONS=ask >> handoffs/jarvis.conf; $J lead >/dev/null 2>&1
        [ "$(jq -r 'join(" ")' "$FAKE_DIR/oc-argv.json" | sed 's/ --prompt .*//')" = '--agent build -m prov/m-1' ]; check "lead=opencode, PERMISSIONS=ask: no --auto" $?
        [ "$(ls -d handoffs/.jarvis/launch/lead/g-* | wc -l | tr -d ' ')" = 1 ]; check "…one launch folder: the old launch's is gone" $?
        mk n1 claude sonnet low; mk n2 claude sonnet low; mk n3 claude sonnet low; mk n4 claude sonnet low
        $J spawn handoffs/briefs/n1.md >/dev/null 2>&1 && $J spawn handoffs/briefs/n2.md >/dev/null 2>&1 && $J spawn handoffs/briefs/n3.md >/dev/null 2>&1 \
          && $J spawn handoffs/briefs/n4.md 2>&1 | grep -q '(Jarvis runs on opencode)'; check "caps: an opencode Jarvis isn't a Claude session; the fourth is refused and says why" $?
      else
        echo "  (opencode lead checks skipped: no node)"
      fi

      mkrepo agy JARVIS_LEAD_AGENT=agy; $J start >/dev/null
      jhl=$(mktemp -d /tmp/jl.XXXXXX) || exit 1; trap 'rm -rf "$jhl"' EXIT; export JARVIS_HOME="$jhl"   # the supervisor's socket: a short path
      $J lead >/dev/null 2>&1; grep '^agy ' "$FAKE_LOG" | grep -q -- '--dangerously-skip-permissions' && ! grep '^agy ' "$FAKE_LOG" | grep -q -- '--mode accept-edits'
      check "lead=agy, PERMISSIONS=full: skip-permissions" $?
      : > "$FAKE_LOG"; echo JARVIS_LEAD_PERMISSIONS=ask >> handoffs/jarvis.conf; $J lead >/dev/null 2>&1
      grep '^agy ' "$FAKE_LOG" | grep -q -- '--mode accept-edits' && ! grep '^agy ' "$FAKE_LOG" | grep -q -- '--dangerously-skip-permissions'; check "…ask: --mode accept-edits instead" $?
      printf '%s\n' JARVIS_LEAD_PERMISSIONS=sometimes >> handoffs/jarvis.conf; out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'full or ask'; check "…anything else refuses" $?
      printf '%s\n' JARVIS_LEAD_PERMISSIONS=full JARVIS_LEAD_EFFORT=high >> handoffs/jarvis.conf; out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'takes no effort setting'; check "…an agy Jarvis takes no effort" $?
      echo JARVIS_LEAD_EFFORT= >> handoffs/jarvis.conf; : > "$FAKE_LOG"; $J lead >/dev/null 2>&1; g=$(gen)
      sh -c "$(jq -r '."jarvis-lead".PreInvocation[0].command' handoffs/.jarvis/launch/lead/m-"$g"-*/.agents/hooks.json)"
      $J hook lead stop < "$here/hook-payloads/agy-stop.json"; [ "$(kind)" = working ]; check "agy: the old one-argument hook is dropped once a launch is recorded" $?
      FAKE_SCREEN=$(printf 'Model unavailable\n\033[2KRESOURCE_EXHAUSTED (code 429)\n>') $J watch --once >/dev/null; grep -qx 'source: screen' handoffs/.jarvis/lead-limit
      check "watch: an erase-line escape right before agy's 429 on its screen still raises the limit" $?
    ) 2>&1 || stopped $?

    # Managed leads: agy and Claude under the lead supervisor (lib/jarvis_core/lead_supervisor.py),
    # started by jarvis lead in this "terminal" and handed over in place through jarvis handover:
    # agy -> Claude -> agy -> Claude with --to (each outgoing lead's own --exec, each incoming
    # one's --accept), then jarvis lead --primary back to agy through the grace deadline (the
    # handover written from OPEN.md). The fakes run what is typed into their PTY as !<command>,
    # log their argv and lead environment, and fail loudly on any other call. The checkout's
    # path has a space, quotes, a # and a $.
    (
      unset CLAUDECODE ANTIGRAVITY_AGENT OPENCODE CODEX_THREAD_ID CODEX_SHELL JARVIS_ROLE CLAUDE_CODE_SESSION_ID
      jhl=$(mktemp -d /tmp/jl.XXXXXX) || exit 1   # short: the supervisor's socket path has a limit
      fd="$tmp/mg-fake"; mkdir -p "$fd/bin"; sup=""
      # this block's own processes only: the supervisor it started (its TERM stops its child), then
      # any fake still alive, by the PID it wrote and only while that PID still runs our fake
      trap 'if [ -n "$sup" ]; then kill -TERM "$sup" 2>/dev/null; wait "$sup" 2>/dev/null; fi
        for f in "$fd"/pid-*; do p=$(cat "$f" 2>/dev/null) && ps -p "$p" -o command= 2>/dev/null | grep -q "$fd/bin/" && kill -KILL "$p" 2>/dev/null; done
        rm -rf "$jhl"' EXIT
      export JARVIS_HOME="$jhl" FAKE_DIR="$fd" PATH="$fd/bin:$PATH" FAKE_LOG="$tmp/mg.log"
      cat > "$fd/bin/agy" <<'EOT'
#!/bin/sh
# a fake agy or claude for a managed lead
n=${0##*/}
case "$n ${1:-}" in "agy plugin") printf '[{"name":"jarvis","enabled":true}]\n'; exit 0 ;; esac
[ -n "${JARVIS_LEAD_GENERATION:-}" ] || { echo "UNEXPECTED $n $*" >> "$FAKE_DIR/unexpected"; exit 99; }
g=$JARVIS_LEAD_GENERATION
for a; do printf '%s\n' "$a"; done > "$FAKE_DIR/$n-$g.argv"
env | grep -E '^(JARVIS_ROLE|JARVIS_LEAD_[A-Z_]*|JARVIS_AGENT|CLAUDECODE|CLAUDE_CODE_SESSION_ID|ANTIGRAVITY_AGENT)=' | sort > "$FAKE_DIR/$n-$g.env"
case "$*" in *"handover --accept "*)
  [ "$n" != claude ] || export CLAUDE_CODE_SESSION_ID="fake-sess-$g"
  rid=$(printf '%s' "$*" | sed -n 's/.*handover --accept \([0-9a-f]*\).*/\1/p')
  handoffs/bin/jarvis handover --accept "$rid" > "$FAKE_DIR/accept-$g" 2>&1; echo "rc=$?" >> "$FAKE_DIR/accept-$g" ;;
esac
echo $$ > "$FAKE_DIR/pid-$g"
while IFS= read -r line; do
  case "$line" in '!'*) sh -c "${line#!}" >> "$FAKE_DIR/out-$g" 2>&1; echo "rc=$?" >> "$FAKE_DIR/out-$g" ;; esac
done
EOT
      chmod +x "$fd/bin/agy"; cp "$fd/bin/agy" "$fd/bin/claude"
      r="$tmp/mg o'q\"#\$x/repo"; mkdir -p "$r" && cd "$r" || exit 1
      git init -q; cp -R "$tpl/handoffs" .; sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
      printf '%s\n' JARVIS_LEAD_AGENT=agy JARVIS_AGY_QUOTA_REFRESH_MIN=0 JARVIS_LEAD_HANDOVER_GRACE_SEC=10 >> handoffs/jarvis.conf
      echo a > a.txt; git add -A; git commit -qm init
      now=$(date +%s)   # both agents fresh and healthy, an intact (empty) provider ledger: the target checks pass
      echo "{\"five_hour\":{\"used_percentage\":10,\"resets_at\":$((now + 3600))},\"seven_day\":{\"used_percentage\":10,\"resets_at\":$((now + 86400))},\"ts\":$now}" > "$JARVIS_HOME/usage.json"
      printf '{"schema":1,"ts":%s,"gemini":{"five_hour":{"remaining_pct":80,"resets":null},"weekly":{"remaining_pct":80,"resets":null}}}\n' "$now" > "$JARVIS_HOME/agy-quota.json"
      mkdir -m 700 -p "$JARVIS_HOME/telemetry" && : > "$JARVIS_HOME/telemetry/events.jsonl"
      root=$(git rev-parse --show-toplevel); S=handoffs/.jarvis
      send() { $J _core lead-supervisor rpc send "$(jq -cn --arg t "$1" '{text: $t, enter: true}')" >/dev/null; }
      body() { { echo '# Lead handover'; for h in 'Current objective' 'User decisions and authorization' 'Work completed and evidence' \
          'Next actions in order' 'Running workers and ownership' 'Pending questions and external actions' 'Files and unfinished changes' \
          'Processes and long-running operations' 'Recovery limits'; do printf '## %s\n%s\n' "$h" "$1"; done; } > "$S/lead body #\$x.md"; }
      # the outgoing lead's whole handover, typed into generation $1: the request, then --exec twice (the second a
      # duplicate), its body at a path with a space, a # and a $
      handover() { body "$3"; send '!rid=$(handoffs/bin/jarvis handover --to '"$2"' | sed -n "s/^handover \([0-9a-f]*\) requested.*/\1/p") && echo "rid=$rid" && handoffs/bin/jarvis handover --exec "$rid" --body "handoffs/.jarvis/lead body #\$x.md" && handoffs/bin/jarvis handover --exec "$rid" --body "handoffs/.jarvis/lead body #\$x.md"'; }
      accepted() { wait_until 40 grep -sqx rc=0 "$fd/accept-$1" && wait_until 10 jq -e --argjson g "$1" '.phase == "active" and .active.generation == $g' $S/lead-owner.json >/dev/null; }
      st() { $J handover --status --json | jq -r "$1"; }

      : > "$FAKE_LOG"; $J lead --print > "$tmp/mg-print" 2>&1 && grep -q '^managed: ' "$tmp/mg-print" && [ -f $S/launch/lead/preview/lead.sh ] \
        && [ ! -e $S/lead-owner.json ] && [ ! -e $S/lead.launch ] && ! ls -d $S/launch/lead/m-* >/dev/null 2>&1 && [ ! -e "$fd/unexpected" ]
      check "managed lead --print: preview files only (no owner state, no lead.launch, no generation folder), nothing run" $?

      CLAUDE_CODE_SESSION_ID=stale-sid $J lead > "$tmp/mg-sup" 2>&1 &
      sup=$!
      wait_until 20 test -s "$fd/pid-1"
      d1=$(ls -d $S/launch/lead/m-1-*)
      [ "$(sed -n 2p "$fd/agy-1.argv")" = "$root/$d1" ] && [ "$(sed -n 1p "$fd/agy-1.argv")" = --add-dir ] \
        && [ "$(sed -n 4p "$fd/agy-1.argv")" = "$(jq -cn --arg r "$root" '{trustedWorkspaces: [$r]}')" ] \
        && grep -qx -- --dangerously-skip-permissions "$fd/agy-1.argv" && grep -qx gemini-4-neon-high "$fd/agy-1.argv" \
        && tail -n 1 "$fd/agy-1.argv" | grep -q '^You are Jarvis, on agy.*run handoffs/bin/jarvis start' \
        && grep -qx JARVIS_ROLE=lead "$fd/agy-1.env" && grep -qx JARVIS_LEAD_GENERATION=1 "$fd/agy-1.env" && ! grep -q CLAUDE_CODE_SESSION_ID "$fd/agy-1.env" \
        && [ "$(stat -c %a "$d1" 2>/dev/null || stat -f %Lp "$d1")" = 700 ]
      check "jarvis lead (agy, managed): generation 1 in its own folder, exact arguments in a path with quotes, # and \$, no inherited session id" $?
      out=$($J lead 2>&1); [ $? = 0 ] && printf '%s' "$out" | grep -q 'a managed lead already runs here' && [ "$(ls "$fd"/pid-* | wc -l | tr -d ' ')" = 1 ] \
        && [ "$(st .supervisor.pid)" = "$(jq -r .supervisor.pid $S/lead-owner.json)" ]
      check "…a second jarvis lead reports the running supervisor and starts nothing" $?
      # waited to its end: it writes OPEN.md again after this row, and a grep meanwhile can find the file empty
      rm -f "$tmp/mg-started"; send "!handoffs/bin/jarvis start >/dev/null; : > '$tmp/mg-started'"
      wait_until 20 test -e "$tmp/mg-started"
      grep -qx 'Jarvis session: jarvis-t · agy/gemini-4-neon-high' handoffs/OPEN.md; check "…its own jarvis start writes the row as the supervisor writes it" $?
      out=$($J start --force 2>&1); rc=$?
      [ $rc = 1 ] && printf '%s' "$out" | grep -q -- '--force included' && grep -qx 'Jarvis session: jarvis-t · agy/gemini-4-neon-high' handoffs/OPEN.md; ok=$?
      [ $ok = 0 ] || printf '%s\n' "exit $rc" "$out" "$(grep '^Jarvis session' handoffs/OPEN.md)" | sed 's/^/        | /'
      check "…jarvis start --force from anyone else can't take the managed lead" $ok
      out=$(JARVIS_ROLE=worker $J handover --to claude 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'JARVIS_ROLE=worker' && [ "$(st .phase)" = active ]
      check "…a worker's jarvis handover is refused" $?

      echo '{"session_id":"agy-was-here"}' > $S/session.json
      handover 1 claude 'Ship the parser.'
      accepted 2; check "handover --to claude from agy: the old lead's --exec, the stop, generation 2 launched, its --accept" $?
      rid=$(sed -n 's/^rid=//p' "$fd/out-1")
      d2=$(ls -d $S/launch/lead/m-2-*); ho="$S/handovers/$rid/handover.md"
      grep -qx 'Jarvis session: jarvis-t · claude/claude-opus-5-5' handoffs/OPEN.md && grep -c 'already ready with this content' "$fd/out-1" | grep -qx 1 \
        && [ "$(st '.effective.agent + " " + .effective.model + " " + (.effective.generation|tostring)')" = 'claude claude-opus-5-5 2' ] \
        && [ "$(jq -r .active.native_session $S/lead-owner.json)" = fake-sess-2 ] && [ -f "$S/handovers/$rid/request.json" ]
      check "…OPEN's row is claude's, --exec twice is one handover, the session --accept bound, the request archived" $?
      [ "$(sed -n 1p "$fd/claude-2.argv")" = --settings ] && [ "$(sed -n 2p "$fd/claude-2.argv")" = "$root/$d2/claude-settings.json" ] \
        && grep -qx -- --dangerously-skip-permissions "$fd/claude-2.argv" && grep -qx claude-opus-5-5 "$fd/claude-2.argv" && grep -qx high "$fd/claude-2.argv" \
        && tail -n 1 "$fd/claude-2.argv" | grep -q "^You are Jarvis, on claude (a handover from agy made you the lead in this terminal).*Your first command, before anything else: handoffs/bin/jarvis handover --accept $rid\. .*$ho" \
        && jq -e '.hooks | (.UserPromptSubmit[0].hooks[0].command | test("hook lead working claude 2$")) and (.Stop[0].hooks[0].command | test("hook lead stop claude 2$"))' "$d2/claude-settings.json" >/dev/null \
        && grep -qx "JARVIS_LEAD_REQUEST=$rid" "$fd/claude-2.env" && ! grep -q CLAUDE_CODE_SESSION_ID "$fd/claude-2.env" && ! grep -q '^CLAUDECODE' "$fd/claude-2.env"
      check "…claude: its settings hooks for generation 2, opus/high, the prompt: --accept first, then the handover file; no session id carried" $?
      grep -qx 'mode: graceful' "$ho" && grep -A1 -x '## Current objective' "$ho" | grep -qx 'Ship the parser.' \
        && [ ! -e $S/session.json ] && grep -q agy-was-here "$d2/previous/session.json" && grep -qx 'generation: 1' "$d2/previous/lead.launch" \
        && grep -qx 'agent: claude' $S/lead.launch && grep -qx 'generation: 2' $S/lead.launch && [ -f "$d1/.agents/hooks.json" ]
      check "…projections: the old ones archived in generation 2's folder (session.json no longer live), generation 1's folder kept" $?

      handover 2 agy 'Back to agy.'
      accepted 3; check "handover --to agy from claude: generation 3 accepted" $?
      grep -qx 'Jarvis session: jarvis-t · agy/gemini-4-neon-high' handoffs/OPEN.md && [ "$(st .effective.agent)" = agy ] \
        && tail -n 1 "$fd/agy-3.argv" | grep -q 'You are Jarvis, on agy (a handover from claude' \
        && ! ps -p "$(cat "$fd/pid-2")" >/dev/null 2>&1 && ! ps -p "$(cat "$fd/pid-1")" >/dev/null 2>&1
      check "…OPEN's row is agy's again, and no earlier generation still runs" $?
      handover 3 claude 'Claude again.'
      accepted 4; check "…and agy to claude again: generation 4" $?

      # Run the actual per-launch Claude settings hook in its own managed environment.
      send '!settings=$(find handoffs/.jarvis/launch/lead -path "*/m-4-*/claude-settings.json"); printf "{}" | sh -c "$(jq -r .hooks.Stop[0].hooks[0].command "$settings")"'
      wait_until 10 grep -q ' stop$' $S/lead.stamp && grep -qx 'generation: 4' $S/lead.stamp
      check "managed Claude settings Stop stamps idle for generation 4" $?
      out=$($J lead --primary 2>&1); [ $? = 0 ] && printf '%s' "$out" | grep -q 'requested: claude/claude-opus-5-5 generation 4 -> agy/gemini-4-neon-high (primary)' \
        && printf '%s' "$out" | grep -q "preparation typed into the lead"
      check "jarvis lead --primary after Claude Stop: preparation typed into the idle lead, not queued" $?
      accepted 5; rid=$(st '.effective.generation'); p=$(ls -t $S/handovers/*/handover.md | head -n 1)
      grep -qx 'mode: emergency' "$p" && grep -qx 'reason: primary' "$p" && grep -q 'no handover published by the deadline' "$p" \
        && grep -qx 'Jarvis session: jarvis-t · agy/gemini-4-neon-high' handoffs/OPEN.md && [ "$rid" = 5 ]
      check "…no --exec by the grace deadline: the handover written from OPEN.md (mode: emergency), generation 5 on agy accepted" $?

      # the lead's terminal on Superset: read and typed into through its supervisor (lib/hosts.sh), never the host
      mg_screen() { $J read jarvis-t 200 2>/dev/null | grep -q SCREEN-MARK; }
      JARVIS_SEND_CHECK_SEC=0 $J send jarvis-t '!echo via-send > via-send.out; echo SCREEN-MARK > /dev/tty' >/dev/null 2>&1 \
        && wait_until 10 test -s via-send.out && wait_until 10 mg_screen
      check "jarvis read and jarvis send on the managed lead's terminal reach generation 5 through its supervisor" $?
      JARVIS_LEAD_EXPECT_GENERATION=4 $J _bridge host send jarvis-t '!touch stale.out' >/dev/null 2>&1; rc=$?; sleep 1
      [ $rc = 76 ] && [ ! -e stale.out ]; check "…a send pinned to generation 4 is refused (exit 76) and types nothing" $?
      grep -q '^superset terminals list' "$FAKE_LOG" && ! grep -q -- '--terminal jarvis-t' "$FAKE_LOG" \
        && ! grep -Eq '^superset (terminals|agents) (create|close)' "$FAKE_LOG"
      check "Superset: four handovers, the lead's reads and sends: no host read or send of jarvis-t, no create or close" $?

      $J _core lead-supervisor rpc stop '{}' >/dev/null; wait "$sup"; rc=$?; sup=""
      [ $rc = 0 ] && jq -e '.supervisor == null and .phase == "active" and .active.agent == "agy"' $S/lead-owner.json >/dev/null \
        && [ "$(ls $S/launch/lead | grep -c '^m-')" -le 4 ] && ! $J _core lead-supervisor rpc status >/dev/null 2>&1
      check "stop: the supervisor ends its lead and exits 0; the owner stays agy with no supervisor; old folders pruned to the newest" $?
      out=$($J lead --recover 2>&1); [ $? = 0 ] && printf '%s' "$out" | grep -q 'recover: recovered'; check "jarvis lead --recover with nothing left running" $?

      # the owner state left behind (agy, no supervisor) is stale: jarvis.conf's lead stands again
      conf() { sed -i.bak "s/^JARVIS_LEAD_AGENT=.*/JARVIS_LEAD_AGENT=$1/" handoffs/jarvis.conf; }
      printf '#!/bin/sh\nprintf "%%s\\n" "$*" > "$FAKE_DIR/codex.ran"\n' > "$fd/bin/codex"; chmod +x "$fd/bin/codex"
      mkdir -p handoffs/skills/jarvis-run && cp -R "$here/../plugins/jarvis/skills/run/." handoffs/skills/jarvis-run/
      conf claude; out=$(CLAUDECODE=1 $J start 2>&1); rc=$?
      [ $rc = 0 ] && grep -qx 'Jarvis session: jarvis-t' handoffs/OPEN.md && [ "$(st .effective.source)" = primary ] && $J status 2>/dev/null | grep -q '(1 of 3 here '
      check "stale agy owner, lead=claude: a hand-opened Claude's jarvis start works and counts as the Claude lead" $?
      for next in claude agy; do
        conf "$next"
        g=$(jq -r '.last_generation + 1' $S/lead-owner.json)
        $J lead > "$tmp/mg-restart-$next" 2>&1 & sup=$!
        wait_until 20 test -s "$fd/pid-$g" && jq -e --arg a "$next" --argjson g "$g" '.active.agent == $a and .active.generation == $g' $S/lead-owner.json >/dev/null \
          && [ -f "$fd/$next-$g.argv" ]
        check "stale owner of the other agent: jarvis.conf's $next starts in generation $g" $?
        $J _core lead-supervisor rpc stop '{}' >/dev/null; wait "$sup"; sup=""
      done
      conf codex; ls -d $S/launch/lead/m-* > "$tmp/mg-dirs"; cp $S/lead-owner.json "$tmp/mg-owner"
      out=$($J lead 2>&1); [ $? = 0 ] && [ -f "$fd/codex.ran" ] && ! $J _core lead-supervisor rpc status >/dev/null 2>&1 \
        && cmp -s $S/lead-owner.json "$tmp/mg-owner" && ls -d $S/launch/lead/m-* | cmp -s - "$tmp/mg-dirs" && [ ! -e "$fd/unexpected" ]
      check "…lead=codex: jarvis lead starts codex the old way, never the managed agy (owner state and folders untouched)" $?
      conf opencode; echo JARVIS_LEAD_MODEL=prov/m-1 >> handoffs/jarvis.conf
      out=$($J lead --print 2>&1); [ $? = 0 ] && ! printf '%s' "$out" | grep -q '^managed: ' && grep -q opencode $S/launch/lead/preview/lead.sh
      check "…lead=opencode: jarvis lead --print previews opencode, unmanaged" $?
      conf codex; sed -i.bak '$d' handoffs/jarvis.conf; rm -f "$fd/codex.ran"
      PYTHONPATH= python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); from jarvis_core import lead_state as L
s = sys.argv[2]; t = {"agent": "claude", "model": "claude-opus-5-5", "effort": "high"}; r = L.new_id()
L.update(s, lambda d: L.open_request(d, t, "zero", True, {}, 1, 120, rid=r)); L.update(s, lambda d: L.begin_start(d, r))
L.update(s, lambda d: L.fail(d, r, "test"))' "$tpl/handoffs/bin/lib" "$S"
      out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'jarvis lead --primary' && [ ! -f "$fd/codex.ran" ] && [ ! -e "$fd/unexpected" ]
      check "…a failed handover left behind, lead=codex: jarvis lead refuses, naming jarvis lead --primary" $?
      out=$($J lead --primary 2>&1); [ $? = 0 ] && [ -f "$fd/codex.ran" ] && [ ! -e $S/lead-owner.json ] && ls $S/lead-run/lead-owner.*.json >/dev/null 2>&1 \
        && [ -z "$($J _core lead-projection)" ]
      check "…jarvis lead --primary (codex): the managed state archived and removed, codex started unmanaged" $?

      # headless (no host in the environment): jarvis lead --detach starts the supervisor in an OS session of its own
      # and returns once it has registered; the lead's id is jl-…, which read and send reach through the supervisor
      conf agy; hj() { env -u SUPERSET_WORKSPACE_ID -u SUPERSET_TERMINAL_ID JARVIS_SEND_CHECK_SEC=0 "$J" "$@"; }
      rm -f "$fd/pid-1"; out=$(hj lead --detach 2>&1); rc=$?
      dpid=$(printf '%s\n' "$out" | sed -n 's/.*runs detached: pid \([0-9]*\), terminal jl-.*/\1/p')
      jl=$(printf '%s\n' "$out" | sed -n 's/.*runs detached: pid [0-9]*, terminal \(jl-[0-9a-f]*\), log .*/\1/p')
      [ -z "$dpid" ] || sup=$dpid   # the trap stops it by its PID
      [ $rc = 0 ] && [ -n "$jl" ] && [ "$(jq -r .pid $S/lead-run/supervisor.json)" = "$dpid" ] && [ "$(jq -r .terminal $S/lead-owner.json)" = "$jl" ] \
        && [ -f "$S/launch/lead/$(jq -r .boot_id $S/lead-run/supervisor.json)/supervisor.log" ] \
        && python3 -I -c 'import os, sys; p = int(sys.argv[1]); sys.exit(os.getsid(p) != p)' "$dpid" && wait_until 20 test -s "$fd/pid-1"
      check "jarvis lead --detach (headless): registered before it returns, its PID and jl id printed, its own session, its log under launch/lead/<boot>" $?
      hj send "$jl" '!handoffs/bin/jarvis start >/dev/null' >/dev/null 2>&1 \
        && wait_until 10 grep -qx "Jarvis session: $jl · agy/gemini-4-neon-high" handoffs/OPEN.md && hj read "$jl" 40 | grep -q 'jarvis start'
      check "…its own jarvis start writes the jl row; jarvis read and send reach it" $?
      hj _core lead-supervisor rpc stop '{}' >/dev/null; wait_until 20 sh -c "! kill -0 $dpid 2>/dev/null"; rc=$?; sup=""
      [ $rc = 0 ] && jq -e --arg t "$jl" '.supervisor == null and .terminal == $t' $S/lead-owner.json >/dev/null
      check "…it stops with an rpc stop; the owner keeps its jl id with no supervisor" $?
      [ ! -e "$fd/unexpected" ] && [ -z "$(find "$tpl" "$here" -name __pycache__ 2>/dev/null)" ]; check "no unexpected CLI call, no bytecode left" $?
    ) 2>&1 || stopped $?
} | tee "$tmp/leads.out"
body_done "$tmp/leads.out" "${PIPESTATUS[0]}"
st_done
exit # inside the group: bash never reads past it
}
