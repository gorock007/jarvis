#!/usr/bin/env bash
# The tmux host, on a tmux server of its own (its own socket), with a stand-in agent that
# echoes its launch and each line typed into it. The user's tmux sessions are never touched.
#
#   eval/selftest-tmux.sh   (eval/selftest.sh runs it as "tmux host (eval/selftest-tmux.sh)")
# `[ … ]; check "…" $?` reads the test's own status, and the single-quoted scripts
# expand in the shell they're written for, not this one.
# shellcheck disable=SC2016,SC2034,SC2030,SC2031
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
. "$(cd "$(dirname "$0")" && pwd)/selftest-lib.sh"
need tmux jq
  tb="$tmp/tb"; mkdir -p "$tb"
  (
    cd "$tb" || exit 1
    git init -q && git commit -q --allow-empty -m init
    cp -R "$tpl/handoffs" . && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    rm -f handoffs/bin/jev.sh
    # shellcheck disable=SC2016
    printf '%s\n' 'JARVIS_PUSH=0' 'JARVIS_BATCH_SEC=0' \
      'JARVIS_AGENT_fake='"'"'echo "fake model=$JARVIS_MODEL effort=$JARVIS_EFFORT"; echo "prompt=$JARVIS_PROMPT"; while read -r l; do echo "got: $l"; done'"'" \
      >> handoffs/jarvis.conf
    printf '# t\nworker: fake\nmodel: m1\neffort: low\nstarted: <x>\n' > handoffs/briefs/2026-10-20-1200-tw.md
    git add -A && git commit -q -m setup
    sock="jarvis-selftest-$$"
    tmux_started=1
    cleanup_tmux() {
      [ -z "$tmux_started" ] || tmux -L "$sock" kill-server >/dev/null 2>&1 || :
      [ -z "${tenv:-}" ] || rm -f "${tenv%%,*}"
      tmux_started=
    }
    trap cleanup_tmux EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    env -u SUPERSET_WORKSPACE_ID -u SUPERSET_TERMINAL_ID -u TMUX -u TMUX_PANE tmux -L "$sock" new-session -d -c "$tb" -x 160 -y 40
    tenv=$(tmux -L "$sock" display-message -p '#{socket_path},#{pid},0')
    T() { env -u SUPERSET_WORKSPACE_ID -u SUPERSET_TERMINAL_ID TMUX="$tenv" TMUX_PANE=%0 handoffs/bin/jarvis "$@"; }
    shows() { T read %1 "$1" | grep -q -- "$2"; } # the worker's last $1 lines match $2
    shows_t() { T read "$1" 10 | grep -q -- "$2"; } # terminal $1's last 10 lines match $2
    poll() { for _ in $(seq 40); do "$@" && return 0; sleep 0.25; done; return 1; } # up to 10 s, not a fixed sleep

    T start >/dev/null && grep -qx 'Jarvis session: %0' handoffs/OPEN.md; check "start records the tmux pane" $?
    echo hi > note.txt
    T spawn handoffs/briefs/2026-10-20-1200-tw.md --attach note.txt | grep -q '^spawned %1 fake/m1 low'; check "spawn opens a window for any configured agent" $?
    [ "$(tmux -L "$sock" display-message -p -t %1 '#{window_name} #{@jarvis}')" = "tw tw" ]; check "…named after the brief and tagged" $?
    grep -q '^started:.*terminal: %1' handoffs/briefs/2026-10-20-1200-tw.md && grep -q '· term %1 ·' handoffs/OPEN.md; check "…and recorded in the brief and OPEN.md" $?
    poll shows 10 '^fake model=m1 effort=low'; check "read shows the screen; model and effort reach the agent" $?
    poll shows 10 'Read this attached file first: note.txt'; check "--attach names the file in the prompt" $?
    if [ "$(id -u)" != 0 ]; then
      printf '# t\nworker: fake\nmodel: m1\neffort: low\nstarted: <x>\n' > handoffs/briefs/2026-10-20-1201-ro.md
      n=$(tmux -L "$sock" list-windows -a | wc -l); chmod 500 handoffs/.jarvis/launch
      T spawn handoffs/briefs/2026-10-20-1201-ro.md >/dev/null 2>&1; rc=$?; chmod 700 handoffs/.jarvis/launch
      [ $rc != 0 ] && [ "$(tmux -L "$sock" list-windows -a | wc -l)" = "$n" ]; check "a launch script that can't be written: spawn fails, no window opened" $?
      rm -f handoffs/briefs/2026-10-20-1201-ro.md
    fi
    T send %1 "Answers: 1. yes
2. no" && poll shows 5 '^got: Answers: 1\. yes 2\. no$'; check "send types one line and presses Enter" $?
    T send %1 --keys "a,b,enter" && poll shows 5 '^got: ab$'; check "send --keys presses keys" $?
    out=$(T send %1 --keys return 2>&1); [ $? != 0 ] && printf '%s' "$out" | grep -q "tmux: no key 'return'" && ! T send %1 --keys ctrl+shift+a >/dev/null 2>&1
    check "…a name tmux doesn't know is refused, not typed as text" $?
    T send %1 --keys '?,*,enter' && poll shows 5 '^got: ?\*$'; check "…and ? and * are themselves (nothing of a refused name before them)" $?
    # A long send, to a raw-mode reader (a cooked tty line stops at 1024 bytes on macOS)
    # through a tmux that logs each send-keys and can fail the n-th piece
    tw="$tmp/tb-wrap"; mkdir -p "$tw"
    printf '%s\n' '#!/bin/sh' \
      'if [ "$1" = send-keys ] && [ "$4" = -l ]; then' \
      '  c=$(( $(cat "$TW_LOG.n" 2>/dev/null || echo 0) + 1 )); echo "$c" > "$TW_LOG.n"' \
      '  [ "$c" = "${TW_FAIL_AT:-}" ] && exit 1' \
      '  printf "piece %s\n" "$6" >> "$TW_LOG"' \
      'elif [ "$1" = send-keys ]; then [ -n "${TW_ENTER_FAIL:-}" ] && [ "$4" = Enter ] && exit 1; printf "key %s\n" "$4" >> "$TW_LOG"; fi' \
      "exec $(command -v tmux) \"\$@\"" > "$tw/tmux"
    chmod +x "$tw/tmux"
    printf '%s\n' 'import os, sys, tty' 'tty.setraw(0)' 'b = b""' \
      'while not b.endswith(b"\r"):' '    b += os.read(0, 4096)' \
      'open(sys.argv[1], "wb").write(b[:-1])' 'sys.stdout.write("got %d\r\n" % (len(b) - 1)); sys.stdout.flush()' \
      'os.read(0, 1)' > "$tw/raw.py"
    TL() { env -u SUPERSET_WORKSPACE_ID -u SUPERSET_TERMINAL_ID PATH="$tw:$PATH" TW_LOG="$tw/log" TMUX="$tenv" TMUX_PANE=%0 handoffs/bin/jarvis "$@"; }
    rawpane() { tmux -L "$sock" new-window -d -P -F '#{pane_id}' "python3 $tw/raw.py $1"; }
    long=$(i=1; while [ $i -le 40 ]; do printf '%s. réponse «%s» ✓ text long enough to pass the paste threshold\n' $i $i; i=$((i + 1)); done)
    wide=$(i=0; while [ $i -lt 200 ]; do printf 'é✓'; i=$((i + 1)); done)
    for m in long wide; do
      if [ "$m" = long ]; then msg=$long; else msg=$wide; fi
      rm -f "$tw/log" "$tw/log.n"; rp=$(rawpane "$tw/$m.out")
      sleep 0.5; TL send "$rp" "$msg" >/dev/null 2>&1
      wait_until 5 test -s "$tw/$m.out"
      printf '%s' "$msg" | tr '\n' ' ' > "$tw/$m.want"
      sed -n 's/^piece //p' "$tw/log" > "$tw/$m.pieces"
      cmp -s "$tw/$m.out" "$tw/$m.want" \
        && [ "$(wc -l < "$tw/$m.pieces")" -gt 1 ] \
        && LC_ALL=C awk 'length($0) > 256 {bad = 1} END {exit bad}' "$tw/$m.pieces" \
        && [ "$(grep -c '^key ' "$tw/log")" = 1 ] && [ "$(tail -n 1 "$tw/log")" = "key Enter" ]; rc=$?
      check "send ($m, $(wc -c < "$tw/$m.want" | tr -d ' ') bytes) arrives whole and in order, in pieces of at most 256 bytes, then one Enter" $rc
      tmux -L "$sock" kill-pane -t "$rp" 2>/dev/null
    done
    iconv -f UTF-8 -t UTF-8 < "$tw/wide.pieces" >/dev/null 2>&1   # a piece per line: a cut character is invalid there
    check "…and multibyte text with no spaces is cut between characters" $?
    rm -f "$tw/log" "$tw/log.n"; rp=$(rawpane "$tw/fail.out"); sleep 0.5
    err=$(TW_FAIL_AT=2 TL send "$rp" "$long" 2>&1 >/dev/null); rc=$?
    sleep 0.5
    [ "$rc" = 74 ] && [ "$(grep -c '^piece ' "$tw/log")" = 1 ] && ! grep -q '^key ' "$tw/log" && [ ! -e "$tw/fail.out" ] \
      && printf '%s' "$err" | grep -q "sits unsubmitted in $rp's input: look with jarvis read $rp before sending again" \
      && ! printf '%s' "$err" | grep -q 'nothing was sent'
    check "a piece that fails mid-message stops the send: exit 74, no Enter, nothing resent, the text said to sit in the input" $?
    tmux -L "$sock" kill-pane -t "$rp" 2>/dev/null
    rm -f "$tw/log" "$tw/log.n"; rp=$(rawpane "$tw/enter.out"); sleep 0.5
    err=$(TW_ENTER_FAIL=1 TL send "$rp" "$long" 2>&1 >/dev/null); rc=$?
    sleep 0.5
    [ "$rc" = 74 ] && [ "$(grep -c '^piece ' "$tw/log")" -gt 1 ] && ! grep -q '^key ' "$tw/log" && [ ! -e "$tw/enter.out" ] \
      && printf '%s' "$err" | grep -q "typed but Enter wasn't pressed" && printf '%s' "$err" | grep -q "sits unsubmitted in $rp's input"
    check "an Enter that fails after the text: exit 74, the text said to sit in the input" $?
    tmux -L "$sock" kill-pane -t "$rp" 2>/dev/null
    np=$(tmux -L "$sock" new-window -d -P -F '#{pane_id}' cat); err=$(T close "$np" 2>&1)
    [ $? = 1 ] && printf '%s' "$err" | grep -q "$np is not a window jarvis spawn opened" && tmux -L "$sock" list-panes -a -F '#{pane_id}' | grep -qx "$np"; check "close refuses a pane Jarvis didn't open" $?
    tmux -L "$sock" kill-pane -t "$np"
    T send %1 --keys ctrl+d && poll shows 3 'exited (0)'; check "an agent that exits leaves its window up" $?
    printf '# done\nstatus: done\nbrief: handoffs/briefs/2026-10-20-1200-tw.md\nagent: fake m1\n\n## Files\n- note.txt\n' > handoffs/htw.md
    T watch --once | grep -q 'woke Jarvis: handoff handoffs/htw.md'; check "the watcher wakes Jarvis's pane" $?
    T merge handoffs/htw.md --no-push | grep -q 'closed %1' && ! tmux -L "$sock" list-panes -a -F '#{pane_id}' | grep -qx %1; check "merge closes the worker's window" $?
    err=$(env -u SUPERSET_WORKSPACE_ID -u TMUX -u TMUX_PANE handoffs/bin/jarvis read %0 2>&1); [ $? = 1 ] && printf '%s' "$err" | grep -q '%0 is not a headless run id'; check "outside tmux the host is headless, and a pane id isn't one of its runs" $?
    # a Claude worker's launch script gives its hooks JARVIS_ROLE and JARVIS_BRIEF; others' don't
    # shellcheck disable=SC2016
    printf '%s\n' 'JARVIS_AGENT_claude='"'"'echo "role=$JARVIS_ROLE brief=$JARVIS_BRIEF run=$JARVIS_RUN"'"'" >> handoffs/jarvis.conf
    printf '# c\nworker: claude\nmodel: claude-haiku-5-5\neffort: low\nstarted: <x>\n' > handoffs/briefs/2026-10-20-1200-tc.md
    # a JARVIS_HOME of its own: the pending spawns of the sections above would fill the amber caps
    tc=$(JARVIS_HOME="$tmp/jh-tc" T spawn handoffs/briefs/2026-10-20-1200-tc.md 2>/dev/null | sed -n 's/^spawned \([^ ]*\) .*/\1/p')
    grep -qx "export JARVIS_ROLE=worker JARVIS_BRIEF='handoffs/briefs/2026-10-20-1200-tc.md'" handoffs/.jarvis/launch/tc.sh \
      && grep -q '^unset .*JARVIS_ROLE JARVIS_BRIEF' handoffs/.jarvis/launch/tw.sh && ! grep -q 'export JARVIS_ROLE' handoffs/.jarvis/launch/tw.sh
    check "spawn on tmux: a Claude worker's launch script sets JARVIS_ROLE=worker and JARVIS_BRIEF; another agent's only unsets them" $?
    [ -n "$tc" ] && poll shows_t "$tc" "^role=worker brief=handoffs/briefs/2026-10-20-1200-tc.md run=$tc\$"; check "…and the worker sees them, with JARVIS_RUN its pane (the run id)" $?
    # Codex and OpenCode workers get per-run hooks: stand-in binaries, with the
    # captured payloads, run what the launch script hands them. The agent lines set PATH
    # themselves (the user's shell startup files can reset the server's) and refuse to
    # run anything but the stand-in, so a real agent never starts here.
    fb="$tmp/tb-bin"; mkdir -p "$fb"
    # shellcheck disable=SC2016
    for a in codex opencode agy; do
      printf 'JARVIS_AGENT_%s='"'"'export PATH="%s:$PATH"; [ -x "%s/%s" ] && %s'"'"'\n' \
        "$a" "$fb" "$fb" "$a" "$(sed -n "s/^JARVIS_AGENT_$a='\\(.*\\)'\$/\\1/p" "$tpl/handoffs/bin/lib/defaults.sh")"
    done >> handoffs/jarvis.conf
    evs() { jq -r '.kind + ":" + .detail' "handoffs/.jarvis/events/$1.jsonl" 2>/dev/null | tr '\n' ' '; }
    py=$(command -v python3)
    if [ -n "$py" ] && "$py" -c 'import tomllib' 2>/dev/null; then
      # fake codex: each -c hooks.<Event> parsed as TOML, its commands run with the event's payload.
      # The python3 just checked, by path: the pane's PATH can name an older one without tomllib.
      cat > "$fb/codex" <<EOF
#!$py
import json, subprocess, sys, tomllib
hooks, a = {}, sys.argv[1:]
for i, x in enumerate(a[:-1]):
    if x == "-c" and a[i + 1].startswith("hooks."):
        k, v = a[i + 1][6:].split("=", 1)
        try:
            hooks[k] = tomllib.loads("v = " + v)["v"]
        except Exception:
            print("fake codex: unparsable -c value: " + repr(v)); raise
print("fake codex hooks: " + " ".join(sorted(hooks)) + " | " + " ".join(x for x in a if x.startswith("--dangerously-bypass-hook")))
for ev, f in (("UserPromptSubmit", "user-prompt-submit"), ("Stop", "stop"), ("PermissionRequest", ""), ("SessionEnd", "session-end")):
    stdin = open("$here/hook-payloads/codex-%s.json" % f).read() if f else "{}"
    for g in hooks.get(ev, []):
        for h in g["hooks"]:
            subprocess.run(h["command"], shell=True, input=stdin, text=True, timeout=h.get("timeout", 10))
print("fake codex done")
EOF
      chmod +x "$fb/codex"
      printf '# x\nworker: codex\nmodel: gpt-5.6-terra\neffort: low\nstarted: <x>\n' > handoffs/briefs/2026-10-20-1200-tx.md
      tx=$(JARVIS_HOME="$tmp/jh-tx" CODEX_HOME="$tmp/codex-tx" T spawn handoffs/briefs/2026-10-20-1200-tx.md 2>/dev/null | sed -n 's/^spawned \([^ ]*\) .*/\1/p')
      grep -qx "export JARVIS_ROLE=worker JARVIS_BRIEF='handoffs/briefs/2026-10-20-1200-tx.md'" handoffs/.jarvis/launch/tx.sh \
        && grep -q "^codex() { command codex -c 'hooks.UserPromptSubmit=" "handoffs/.jarvis/launch/tx.sh"
      check "spawn on tmux: a Codex worker's launch script sets its role and wraps codex with -c hooks" $?
      [ -n "$tx" ] && poll shows_t "$tx" '^fake codex done'
      shows_t "$tx" '^fake codex hooks: PermissionRequest SessionEnd Stop UserPromptSubmit | --dangerously-bypass-hook-trust$' \
        && [ "$(evs 2026-10-20-1200-tx)" = 'working: stop:ok permission: ended:other ' ] \
        && [ "$(jq -r .run "handoffs/.jarvis/events/2026-10-20-1200-tx.jsonl" | sort -u)" = "$tx" ]
      rc=$?; check "…its hooks reach jarvis hook event with Codex's payloads: working, stop, permission, ended" $rc
      # on a failure, what the fake codex printed and what reached the events file
      [ $rc = 0 ] || { [ -n "$tx" ] && T read "$tx" 40 | sed 's/^/        | /'; echo "        events: $(evs 2026-10-20-1200-tx)"; grep '^codex()' handoffs/.jarvis/launch/tx.sh | sed 's/^/        launch: /'; }
    else
      echo "  (Codex hook checks skipped: python3 has no tomllib)"
    fi
    # The node binary itself, not a version manager's shim (vite-plus, volta, nvm…): a shim
    # looks for its runtimes under $HOME, which is a throwaway here, so it downloads one in
    # the pane instead, well past any poll. Asked with the user's own home, as passwd has
    # it; a shim still fetching after 10 s skips the checks.
    oc_node=
    if command -v node >/dev/null 2>&1; then
      oc_node=$(HOME=$(perl -e 'print((getpwuid $<)[7])') perl -e 'alarm 10; exec @ARGV' node -p process.execPath 2>/dev/null)
      [ -x "$oc_node" ] || { oc_node=; echo "  (OpenCode plugin checks skipped: node didn't say where its binary is)"; }
    else
      echo "  (OpenCode plugin checks skipped: no node)"
    fi
    if [ -n "$oc_node" ]; then
      # fake opencode: loads the plugin OPENCODE_CONFIG_CONTENT names, feeds it the events
      cat > "$fb/oc-driver.mjs" <<EOF
import { readFileSync } from "node:fs";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const url = JSON.parse(process.env.OPENCODE_CONFIG_CONTENT).plugin[0];
const hooks = await (await import(url)).JarvisEvents({});
console.log("fake opencode plugin: " + (hooks.event ? "on" : "off"));
for (const l of readFileSync("$here/hook-payloads/opencode-events.jsonl", "utf8").split("\n").filter(Boolean)) {
  await hooks.event?.({ event: JSON.parse(l) }); await sleep(400);
}
console.log("fake opencode done");
EOF
      printf '#!/bin/sh\nexec "%s" "%s/oc-driver.mjs"\n' "$oc_node" "$fb" > "$fb/opencode"; chmod +x "$fb/opencode"
      printf '# o\nworker: opencode\nmodel: \neffort: \nstarted: <x>\n' > handoffs/briefs/2026-10-20-1200-to.md
      to=$(JARVIS_HOME="$tmp/jh-to" T spawn handoffs/briefs/2026-10-20-1200-to.md 2>/dev/null | sed -n 's/^spawned \([^ ]*\) .*/\1/p')
      grep -q '^\[ -n "${OPENCODE_CONFIG_CONTENT:-}" \] || export OPENCODE_CONFIG_CONTENT=' handoffs/.jarvis/launch/to.sh \
        && [ -f handoffs/.jarvis/launch/opencode-events.js ] && grep -q "jarvis' hook event ended </dev/null$" handoffs/.jarvis/launch/to.sh
      check "spawn on tmux: an OpenCode worker gets the events plugin through OPENCODE_CONFIG_CONTENT, and ended after it exits" $?
      oc_done() { [ "$(evs 2026-10-20-1200-to)" = 'working: stop: working: permission: waiting: stop: ended: ' ]; }
      [ -n "$to" ] && poll oc_done && shows_t "$to" '^fake opencode plugin: on' \
        && [ "$(jq -r .run "handoffs/.jarvis/events/2026-10-20-1200-to.jsonl" | sort -u)" = "$to" ]
      rc=$?; check "…the plugin maps busy, idle, permission and question (a subagent's ignored) and the exit is ended" $rc
      # on a failure, what the fake opencode printed, what reached the events file, and the run ids
      [ $rc = 0 ] || { [ -n "$to" ] && T read "$to" 40 | sed 's/^/        | /'; echo "        events: $(evs 2026-10-20-1200-to)"
        echo "        runs: $(jq -r .run "handoffs/.jarvis/events/2026-10-20-1200-to.jsonl" 2>/dev/null | sort -u | tr '\n' ' ') (want $to)"; }
      ! grep -q 'export JARVIS_ROLE\|OPENCODE_CONFIG_CONTENT\|^codex()\|^agy()' handoffs/.jarvis/launch/tw.sh; check "…another agent gets none of them" $?
      # The plugin's hook calls, against a stand-in jarvis: a stop that takes 0.3 s (a busy
      # machine) still lands before the next working, and one that hangs holds the rest
      # about 5 s, never OpenCode: event() returns at once.
      oq="$tmp/oc-queue"; mkdir -p "$oq/handoffs/.jarvis/launch" "$oq/handoffs/bin"
      cp handoffs/.jarvis/launch/opencode-events.js "$oq/handoffs/.jarvis/launch/"
      printf '%s\n' '#!/bin/sh' 'd=$(dirname "$0")' \
        '[ "$3" = working ] && [ -n "${OQ_HANG:-}" ] && [ ! -e "$d/hung" ] && { echo $$ > "$d/hung"; exec sleep 8; }' \
        '[ "$3" = stop ] && sleep 0.3' 'echo "$3" >> "$d/log"' > "$oq/handoffs/bin/jarvis"
      chmod +x "$oq/handoffs/bin/jarvis"
      cat > "$oq/drive.mjs" <<'EOF'
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
const [plugin, log, wait, ...kinds] = process.argv.slice(2);
const hooks = await (await import(pathToFileURL(plugin).href)).JarvisEvents({});
const t0 = Date.now();
for (const k of kinds) await hooks.event({ event: { type: "session.status", properties: { sessionID: "s", status: { type: k } } } });
const took = Date.now() - t0;
setTimeout(() => {
  let l = ""; try { l = readFileSync(log, "utf8"); } catch {}
  console.log((took < 200 ? "fast" : "slow " + took) + " " + l.trim().split("\n").join(" "));
  process.exit(0);
}, Number(wait));
EOF
      oq_run() { # $1 = OQ_HANG=…, $2 = ms to wait, then the statuses
        local h=$1; shift
        (cd "$oq" && rm -f handoffs/bin/log && env JARVIS_ROLE=worker JARVIS_BRIEF=x "$h" "$oc_node" drive.mjs handoffs/.jarvis/launch/opencode-events.js handoffs/bin/log "$@")
      }
      [ "$(oq_run OQ_HANG= 1500 busy idle busy idle)" = 'fast working stop working stop' ]
      check "…its hook calls run one at a time, in order: a slow stop still lands before the next working" $?
      oq_unhang() { [ -s "$oq/handoffs/bin/hung" ] && kill "$(cat "$oq/handoffs/bin/hung")" 2>/dev/null; rm -f "$oq/handoffs/bin/hung"; }
      early=$(oq_run OQ_HANG=1 3500 busy idle); oq_unhang
      late=$(oq_run OQ_HANG=1 6500 busy idle); oq_unhang
      [ "$early" = 'fast ' ] && [ "$late" = 'fast stop' ]
      check "…and a hook call that hangs holds the next one about 5 s, never OpenCode's event()" $?
    fi
    # fake agy: runs the hooks.json in its --add-dir folder's .agents/ as agy does (sh -c,
    # in that folder, the payload on stdin): a turn's first model call, the next, the stop
    # shellcheck disable=SC2016
    sed "s#@HERE@#$here#" > "$fb/agy" <<'EOF'
#!/bin/sh
d=""; s=""; f=""
while [ $# -gt 0 ]; do
  case "$1" in --add-dir) d=$2; shift ;; --settings) s=$2; shift ;; -i|--dangerously-skip-permissions) f="$f $1" ;; esac
  shift
done
h="$d/.agents/hooks.json"
echo "fake agy hooks: $(jq -r '[.[] | keys[]] | sort | join(" ")' "$h") |$f | trust=$(printf '%s' "$s" | jq -r '.trustedWorkspaces | join(",")')"
run() { jq -r --arg e "$1" '.[][$e][]?.command' "$h" | while IFS= read -r c; do (cd "$d/.agents" && sh -c "$c" < "@HERE@/hook-payloads/agy-$2.json"); done; }
run PreInvocation pre-invocation; sleep 0.3; run PreInvocation pre-invocation-next; sleep 0.3; run Stop stop
echo "fake agy done"
EOF
    chmod +x "$fb/agy"
    printf '# a\nworker: agy\nmodel: gemini-4-neon-high\neffort: high\nstarted: <x>\n' > handoffs/briefs/2026-10-20-1200-ta.md
    ta=$(JARVIS_HOME="$tmp/jh-ta" T spawn handoffs/briefs/2026-10-20-1200-ta.md 2>/dev/null | sed -n 's/^spawned \([^ ]*\) .*/\1/p')
    grep -qx "export JARVIS_ROLE=worker JARVIS_BRIEF='handoffs/briefs/2026-10-20-1200-ta.md'" handoffs/.jarvis/launch/ta.sh \
      && grep -qF "agy() { command agy --add-dir '$(pwd -P)/handoffs/.jarvis/launch/agy' --settings '{\"trustedWorkspaces\":[\"" handoffs/.jarvis/launch/ta.sh \
      && jq -e '."jarvis-events" | has("PreInvocation") and has("Stop")' handoffs/.jarvis/launch/agy/.agents/hooks.json >/dev/null \
      && grep -q "jarvis' hook event ended </dev/null$" handoffs/.jarvis/launch/ta.sh
    check "spawn on tmux: an agy worker's launch script sets its role, wraps agy with --add-dir hooks and session-only trust, then ended" $?
    ta_done() { [ "$(evs 2026-10-20-1200-ta)" = 'working: stop: ended: ' ]; }
    [ -n "$ta" ] && poll ta_done && shows_t "$ta" "^fake agy hooks: PreInvocation Stop | --dangerously-skip-permissions -i | trust=.*$(pwd -P)" \
      && [ "$(jq -r .run "handoffs/.jarvis/events/2026-10-20-1200-ta.jsonl" | sort -u)" = "$ta" ] && grep -qx 'effort: -' "handoffs/.jarvis/runs/$ta"
    rc=$?; check "…its hooks reach jarvis hook event with agy's payloads: working once a turn, stop, then ended; no effort beside -high" $rc
    [ $rc = 0 ] || { [ -n "$ta" ] && T read "$ta" 40 | sed 's/^/        | /'; echo "        events: $(evs 2026-10-20-1200-ta)"; grep '^agy()' handoffs/.jarvis/launch/ta.sh | sed 's/^/        launch: /'; }
  ) | tee "$tmp/tmux.out"
  body_done "$tmp/tmux.out" "${PIPESTATUS[0]}"
st_done
exit # inside the group: bash never reads past it
}
