#!/usr/bin/env bash
# Offline test of worker hook events (jarvis hook event) and the watcher reading them
# before the screen, on a throwaway checkout and the fake `superset`.
#
#   eval/selftest-events.sh   (eval/selftest.sh runs it as "bin/jarvis hook events (eval/selftest-events.sh)")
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
    # Worker hook events (jarvis hook event) and the watcher reading them before the
    # screen: a throwaway checkout of its own and the fake host above. Each watcher case
    # has one synthetic run (term ev) whose event lines are written by hand.
    (
      mkdir -p "$tmp/events" "$tmp/nojq" && cd "$tmp/events" || exit 1
      git init -q; cp -R "$tpl/handoffs" .
      unset JARVIS_ROLE JARVIS_BRIEF ULTRON_SESSION_ID
      exec </dev/null   # stop, notification and ended read stdin: never the caller's, which may stay open
      for c in git awk sed head tail tr cut date mkdir cat; do ln -s "$(command -v "$c")" "$tmp/nojq/$c"; done
      evf=handoffs/.jarvis/events/ev.jsonl
      W() { JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/ev.md JARVIS_RUN=%7 "$BASH" handoffs/bin/jarvis hook event "$@"; }
      evn() { cat "$evf" 2>/dev/null | wc -l | tr -d ' '; }
      evlast() { tail -n 1 "$evf" 2>/dev/null | grep -Eqx "[{]\"t\":[0-9]+,\"kind\":\"$1\",\"run\":\"%7\",\"detail\":\"$2\"[}]"; } # kind, detail

      out=$("$BASH" handoffs/bin/jarvis hook event working </dev/null 2>&1); rc=$?
      [ $rc = 0 ] && [ -z "$out" ] && [ ! -e handoffs/.jarvis/events ]; check "hook event: no worker env, in Jarvis's terminal (no run record): nothing, silent, exit 0" $?
      out=$(JARVIS_ROLE=worker "$BASH" handoffs/bin/jarvis hook event stop 2>&1; JARVIS_BRIEF=handoffs/briefs/ev.md "$BASH" handoffs/bin/jarvis hook event stop 2>&1)
      [ -z "$out" ] && [ ! -e handoffs/.jarvis/events ]; check "hook event: JARVIS_ROLE or JARVIS_BRIEF alone does nothing" $?
      # payloads shaped like Claude Code 2.1.311's (p3b's eval/hook-payloads), inline
      ups='{"session_id":"s","transcript_path":"/t.jsonl","cwd":"/c","permission_mode":"bypassPermissions","hook_event_name":"UserPromptSubmit","prompt":"do it"}'
      for k in working permission waiting; do
        n=$(evn); out=$(printf '%s' "$ups" | W "$k" 2>&1); rc=$?
        [ $rc = 0 ] && [ -z "$out" ] && [ "$(evn)" = $((n + 1)) ] && evlast "$k" ""; check "hook event $k: exit 0, silent, one line {t, kind $k, empty detail}" $?
      done
      xs=$(printf '%0250d' 0 | tr 0 x)
      stp='{"session_id":"s","transcript_path":"/t.jsonl","cwd":"/c","permission_mode":"bypassPermissions","hook_event_name":"Stop","stop_hook_active":false,"last_assistant_message":"Done: \"ok\" in a\\b\nnext line '"$xs"'"}'
      want=$(printf 'Done: "ok" in a\\b next line %s' "$xs"); want=${want:0:200}
      for p in "$PATH" "$tmp/nojq"; do
        n=$(evn); out=$(printf '%s\n' "$stp" | PATH="$p" W stop 2>&1); rc=$?
        [ $rc = 0 ] && [ -z "$out" ] && [ "$(evn)" = $((n + 1)) ] && [ "$(tail -n 1 "$evf" | jq -r 'select(.kind == "stop") | .detail')" = "$want" ]; rc=$?
        check "hook event stop: its last_assistant_message, one line, 200 chars, as the detail ($( [ "$p" = "$PATH" ] && echo jq || echo 'no jq'))" $rc
      done
      n=$(evn); out=$(W stop </dev/null 2>&1); rc=$?
      [ $rc = 0 ] && [ -z "$out" ] && [ "$(evn)" = $((n + 1)) ] && evlast stop ""; check "hook event stop: no message, an empty detail" $?
      for r in '' 'a"b' '../x' 'a b' .; do JARVIS_RUN=$r JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/ev.md "$BASH" handoffs/bin/jarvis hook event working; done
      [ "$(tail -n 5 "$evf" | jq -r '.run' | tr '\n' ,)" = ',,,,,' ]; check "hook event: no JARVIS_RUN, or one outside the run-id charset: an empty run (the line counts for no run)" $?
      for c in 'prompt_input_exit prompt_input_exit' 'logout logout' 'other other' 'clear -' 'resume -'; do
        set -- $c
        for p in "$PATH" "$tmp/nojq"; do
          n=$(evn); out=$(printf '{"session_id":"s","transcript_path":"/t.jsonl","cwd":"/c","hook_event_name":"SessionEnd","reason":"%s"}' "$1" | PATH="$p" W ended 2>&1); rc=$?
          if [ "$2" = - ]; then [ $rc = 0 ] && [ -z "$out" ] && [ "$(evn)" = "$n" ]
          else [ $rc = 0 ] && [ -z "$out" ] && [ "$(evn)" = $((n + 1)) ] && evlast ended "$1"; fi; rc=$?
          check "hook event ended: reason $1 → $( [ "$2" = - ] && echo 'no event (the terminal goes on)' || echo "ended, detail $1") ($( [ "$p" = "$PATH" ] && echo jq || echo 'no jq'))" $rc
        done
      done
      echo '{"session_id":"s","hook_event_name":"SessionEnd"}' | W ended; evlast ended ""; check "hook event ended: no reason → ended, empty detail" $?
      for c in 'permission_prompt permission' 'idle_prompt waiting' 'agent_needs_input waiting' 'elicitation_dialog waiting' 'elicitation_url_dialog waiting' \
               'auth_success -' 'elicitation_complete -' 'elicitation_response -' 'agent_completed -' 'quota_auto_resume_scheduled -' 'plugin_notification -' 'brand_new_type -'; do
        set -- $c
        for p in "$PATH" "$tmp/nojq"; do
          n=$(evn)
          printf '{\n  "session_id": "s",\n  "hook_event_name": "Notification",\n  "message": "m",\n  "notification_type": "%s"\n}\n' "$1" | PATH="$p" W notification >/dev/null 2>&1
          if [ "$2" = - ]; then [ "$(evn)" = "$n" ]; else [ "$(evn)" = $((n + 1)) ] && evlast "$2" "$1"; fi; rc=$?
          check "hook event notification: $1 → $( [ "$2" = - ] && echo 'no event' || echo "$2") ($( [ "$p" = "$PATH" ] && echo jq || echo 'no jq'))" $rc
        done
      done
      n=$(evn); echo 'not json {"' | W notification >/dev/null 2>&1; echo '{"message":"m"}' | W notification >/dev/null 2>&1
      [ "$(evn)" = "$n" ]; check "hook event notification: bad JSON or no type → no event" $?
      jq -c . "$evf" >/dev/null 2>&1 && [ "$(jq -s length "$evf")" = "$(evn)" ]; check "…and every line written parses as JSON" $?
      n=$(evn); out=$(W stop <&- 2>&1; W notification <&- 2>&1); rc=$?
      [ $rc = 0 ] && [ -z "$out" ] && [ "$(evn)" = $((n + 1)) ] && evlast stop ""; check "hook event: no stdin at all: stop still writes, notification doesn't, exit 0" $?
      n=$(evn); out=$(W bogus 2>&1; W 2>&1); rc=$?
      [ $rc = 0 ] && [ -z "$out" ] && [ "$(evn)" = "$n" ]; check "hook event: an unknown or missing kind does nothing, exit 0" $?
      chmod 500 handoffs/.jarvis/events
      out=$(JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/ro.md "$BASH" handoffs/bin/jarvis hook event stop 2>&1); rc=$?
      chmod 700 handoffs/.jarvis/events
      [ $rc = 0 ] && [ -z "$out" ] && [ ! -e handoffs/.jarvis/events/ro.jsonl ]; check "hook event: an unwritable events dir: silent, exit 0" $?
      chmod 400 "$evf"; out=$(W stop 2>&1); rc=$?; chmod 600 "$evf"
      [ $rc = 0 ] && [ -z "$out" ] && [ "$(evn)" = "$n" ]; check "hook event: an unwritable event file: silent, exit 0" $?
      out=$(mkdir -p "$tmp/rodir/handoffs" && chmod 500 "$tmp/rodir/handoffs" && cd "$tmp/rodir" && CLAUDE_PROJECT_DIR="$tmp/rodir" JARVIS_ROLE=worker JARVIS_BRIEF=x.md "$BASH" "$tmp/events/handoffs/bin/jarvis" hook event stop 2>&1); rc=$?
      chmod 700 "$tmp/rodir/handoffs"; [ $rc = 0 ] && [ -z "$out" ] && [ ! -e "$tmp/rodir/handoffs/.jarvis" ]; check "hook event: a checkout where handoffs/.jarvis can't be made: silent, exit 0" $?
      out=$(cd "$tmp" && JARVIS_ROLE=worker JARVIS_BRIEF=x.md "$BASH" "$tmp/events/handoffs/bin/jarvis" hook event stop 2>&1); rc=$?
      [ $rc = 0 ] && [ -z "$out" ]; check "hook event: outside any checkout: silent, exit 0" $?
      (cd / && CLAUDE_PROJECT_DIR="$tmp/events" JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/ev2.md "$BASH" "$tmp/events/handoffs/bin/jarvis" hook event stop)
      grep -q '"kind":"stop"' handoffs/.jarvis/events/ev2.jsonl; check "hook event: the checkout comes from CLAUDE_PROJECT_DIR" $?
      mkdir -p handoffs/bin/hosts
      printf 'touch "%s/conf-loaded"\nJARVIS_HOST=probe\n' "$tmp" > handoffs/jarvis.conf
      printf 'touch "%s/host-loaded"\n' "$tmp" > handoffs/bin/hosts/probe.sh
      W working; evlast working "" && [ ! -e "$tmp/conf-loaded" ] && [ ! -e "$tmp/host-loaded" ]; check "hook event: the fast path loads no config and no host" $?
      echo '{}' | "$BASH" handoffs/bin/jarvis hook prompt >/dev/null 2>&1; [ -e "$tmp/conf-loaded" ] && [ -e "$tmp/host-loaded" ]; check "…while hook prompt loads both (the probe works)" $?
      rm -rf handoffs/bin/hosts "$tmp/conf-loaded" "$tmp/host-loaded"
      # Superset and Ultron launch the agent themselves: the hook finds a worker's brief in
      # the run record named after its terminal
      rec() { printf 'run: %s\nbrief: handoffs/briefs/%s.md\nagent: %s\nspawned: 1\nstate: %s\n' "$1" "$2" "$3" "$4" > "handoffs/.jarvis/runs/$1"; }
      mkdir -p handoffs/.jarvis/runs
      rec term-s sf claude running; rec term-c sc codex running; rec term-m sm claude merged; rec s_u1 su claude running
      SUPERSET_TERMINAL_ID=term-s "$BASH" handoffs/bin/jarvis hook event stop
      [ "$(grep -c '"kind":"stop","run":"term-s"' handoffs/.jarvis/events/sf.jsonl 2>/dev/null)" = 1 ]; check "hook event: on Superset, no env: the run record of \$SUPERSET_TERMINAL_ID names the brief, and the terminal is the run" $?
      SUPERSET_TERMINAL_ID=term-c "$BASH" handoffs/bin/jarvis hook event stop; SUPERSET_TERMINAL_ID=term-m "$BASH" handoffs/bin/jarvis hook event stop
      [ ! -e handoffs/.jarvis/events/sc.jsonl ] && [ ! -e handoffs/.jarvis/events/sm.jsonl ]; check "…not a Codex run's, nor a finished one's" $?
      SUPERSET_TERMINAL_ID='../runs/term-s' "$BASH" handoffs/bin/jarvis hook event stop; SUPERSET_TERMINAL_ID='term-s/' "$BASH" handoffs/bin/jarvis hook event stop
      [ "$(grep -c . handoffs/.jarvis/events/sf.jsonl)" = 1 ]; check "…an id outside the run-id charset is ignored" $?
      env -u SUPERSET_TERMINAL_ID ULTRON_SESSION_ID=s_u1 "$BASH" handoffs/bin/jarvis hook event working
      grep -q '"kind":"working","run":"s_u1"' handoffs/.jarvis/events/su.jsonl; check "…on Ultron, the run record of \$ULTRON_SESSION_ID" $?
      rm -rf handoffs/.jarvis

      ev_setup() { # $1 = agent: one running run, term ev, spawned 10 minutes ago
        rm -rf handoffs/.jarvis; rm -f handoffs/ev-handoff.md
        mkdir -p handoffs/.jarvis/runs handoffs/.jarvis/events src
        printf 'JARVIS_BATCH_SEC=0\nJARVIS_STALL_MIN=1\nJARVIS_FASTPATH="trust edit nudge"\n' > handoffs/jarvis.conf
        printf '# ev\nworker: %s\n\n## Scope\n- May touch: `src/`\n- Must not touch: none\n' "$1" > handoffs/briefs/ev.md
        printf 'brief: handoffs/briefs/ev.md\nagent: %s\nspawned: %s\nstate: running\n' "$1" "$(( $(date +%s) - 600 ))" > handoffs/.jarvis/runs/ev
        printf '# Open\nJarvis session: jarvis-t\n## Running workers\n- now · %s/model · term ev · handoffs/briefs/ev.md\n' "$1" > handoffs/OPEN.md
      }
      ev_at() { printf '{"t":%s,"kind":"%s","run":"%s","detail":"%s"}\n' "$(( $(date +%s) - $1 ))" "$2" "${R-ev}" "${3:-}" >> "$evf"; } # seconds ago, kind, detail; $R = the writer (ev)
      ev_tick() { : > "$FAKE_LOG"; FAKE_SCREEN="${1:-Working… esc to interrupt}" "$BASH" handoffs/bin/jarvis watch --once >/dev/null; }
      ev_woke() { grep -q "terminal jarvis-t --text .*$1" "$FAKE_LOG"; }
      ev_quiet() { ! grep -q 'terminals send' "$FAKE_LOG"; }
      ev_nudge() { grep -q 'terminal ev --text Finish the phase or write your handoff now.' "$FAKE_LOG" && ! grep -q 'terminal jarvis-t --text' "$FAKE_LOG"; }
      ev_src() { grep -q "$(printf '\tsource\t%s\t1$' "$1")" handoffs/.jarvis/watch.log; } # the watch.log source tag
      ev_age() { touch -t "$(date -r "$1" +%Y%m%d%H%M.%S 2>/dev/null || date -d "@$1" +%Y%m%d%H%M.%S)" "$2"; } # epoch, file
      ev_handoff() { printf '# phase\nstatus: blocked\nbrief: %s\n' "${1:-handoffs/briefs/ev.md}" > handoffs/ev-handoff.md; }
      ev_frozen() { ev_tick "$@"; ev_age $(( $(date +%s) - 120 )) handoffs/.jarvis/screen-ev; } # a first look at the screen, then that look made 2 min old

      ev_setup claude; ev_at 30 working; ev_at 0 ended prompt_input_exit; ev_tick
      ev_woke 'ended without a handoff' && [ "$(wl)" = 'woke ended 1' ] && ev_src ended:event; check "events: ended without a handoff wakes Jarvis on the first tick (source ended:event)" $?
      ev_tick; ev_quiet; check "…once: the next tick is deduplicated" $?
      ev_setup claude; ev_at 30 working; ev_handoff; ev_at 0 ended; ev_tick
      ! grep -q 'ended without' "$FAKE_LOG" && ev_woke 'handoff handoffs/ev-handoff.md'; check "events: ended after writing its handoff doesn't (the handoff wakes Jarvis)" $?
      ev_setup claude; ev_handoff; ev_age $(( $(date +%s) - 120 )) handoffs/ev-handoff.md; ev_at 30 working; ev_at 0 ended; ev_tick
      ev_woke 'ended without a handoff'; check "events: a handoff from before its last turn doesn't count" $?

      ev_setup claude; ev_at 0 permission permission_prompt
      ev_tick && ev_woke 'waiting at a prompt' && [ "$(wl)" = 'woke prompt 1' ] && ev_src prompt:event; check "events: a permission event raises the prompt event on a screen PROMPT_RE doesn't match" $?
      ev_tick; ev_quiet; check "…once" $?
      ev_tick 'still working'; ev_quiet; check "…after which the screen decides" $?
      touch src/widget.py
      ev_setup claude; ev_at 0 permission permission_prompt; ev_tick "$(cat "$here"/terminals/41-*.txt)"
      grep -q 'terminal ev --keys enter --json$' "$FAKE_LOG" && [ "$(wl)" = 'auto edit 1' ] && ev_src edit:event; check "events: …and goes through the fast edit path (source edit:event)" $?

      ev_setup claude; ev_at 180 working; ev_at 120 stop; ev_tick; ev_quiet; check "events: an old stop on a screen not seen before: nothing yet (the first look is a change)" $?
      ev_age $(( $(date +%s) - 120 )) handoffs/.jarvis/screen-ev; ev_tick
      ev_nudge && [ "$(wl)" = 'auto nudge 1' ] && ev_src nudge:event && grep -Eq '^nudged: [0-9]+$' handoffs/.jarvis/runs/ev; check "events: stop older than JARVIS_STALL_MIN nudges once (source nudge:event)" $?
      ev_tick; ev_quiet; check "…no wake during the next interval" $?
      sed -i.bak 's/^nudged: .*/nudged: '"$(( $(date +%s) - 120 ))"'/' handoffs/.jarvis/runs/ev && rm -f handoffs/.jarvis/runs/ev.bak; ev_tick
      ev_woke 'finished its turn 2 min ago (hook event: stop) and has no handoff' && [ "$(wl)" = 'woke stall 1' ] && ev_src stall:event; check "…then wakes Jarvis (source stall:event)" $?
      ev_tick; ev_quiet; check "…once" $?
      ev_setup claude; ev_at 120 waiting idle_prompt; ev_frozen; ev_tick; ev_nudge; check "events: waiting older than JARVIS_STALL_MIN nudges too" $?
      # a worker that ended its turn to wait on a background job, then got back to work: no
      # prompt hook fires for that, but its screen moves
      ev_setup claude; ev_at 180 working; ev_at 120 stop; ev_frozen 'waiting on the job'; ev_tick 'job done, running tests 1'; ev_tick 'running tests 2'
      ev_quiet && ! grep -q '^nudged:' handoffs/.jarvis/runs/ev; check "events: a stop followed by a changing screen raises nothing (the worker is at work)" $?
      ev_age $(( $(date +%s) - 120 )) handoffs/.jarvis/screen-ev; ev_tick 'running tests 2'
      ev_nudge && ev_src nudge:event; check "…until that screen too has been frozen JARVIS_STALL_MIN" $?
      ev_setup claude; ev_at 180 working; ev_at 120 waiting idle_prompt; ev_frozen; ev_tick 'output moved'; ev_quiet; check "…the same after waiting" $?
      ev_setup claude; ev_at 0 stop; ev_tick frozen; ev_age $(( $(date +%s) - 120 )) handoffs/.jarvis/screen-ev; ev_tick frozen
      ev_quiet && ! grep -q '^nudged:' handoffs/.jarvis/runs/ev; check "events: a fresh stop doesn't, even on a screen frozen past JARVIS_STALL_MIN" $?
      ev_setup claude; ev_at 180 working; ev_handoff; ev_at 120 stop; ev_tick; ev_tick; ! grep -q 'Finish the phase\|finished its turn' "$FAKE_LOG"; check "events: a stop after a handoff written this turn doesn't" $?
      # mid-turn (last event working): a frozen screen waits for JARVIS_BUSY_STALL_MIN, then wakes Jarvis with no nudge
      ev_busy() { ev_setup claude; echo 'JARVIS_BUSY_STALL_MIN=3' >> handoffs/jarvis.conf; }
      ev_busy; ev_at 120 working; ev_tick frozen; ev_age $(( $(date +%s) - 120 )) handoffs/.jarvis/screen-ev; ev_tick frozen
      ev_quiet && ! grep -q '^nudged:' handoffs/.jarvis/runs/ev; check "events: working + a screen frozen past JARVIS_STALL_MIN but under JARVIS_BUSY_STALL_MIN: no nudge, no wake" $?
      ev_busy; ev_at 240 working; ev_tick frozen; ev_age $(( $(date +%s) - 240 )) handoffs/.jarvis/screen-ev; ev_tick frozen
      ev_woke 'has been mid-turn 4 min (last hook event: working) with a frozen screen and no handoff' && [ "$(wl)" = 'woke stall 1' ] && ev_src stall:busy \
        && ! grep -q 'Finish the phase' "$FAKE_LOG" && ! grep -q '^nudged:' handoffs/.jarvis/runs/ev; check "…past it: wakes Jarvis with no nudge (source stall:busy)" $?
      ev_tick frozen; ev_quiet; check "…once per event" $?
      ev_busy; ev_at 240 working; ev_tick frozen; ev_age $(( $(date +%s) - 240 )) handoffs/.jarvis/screen-ev; ev_tick 'output moved'; ev_tick 'output moved'
      ev_quiet; check "…a screen that changed after the event restarts the clock" $?
      ev_age $(( $(date +%s) - 180 )) handoffs/.jarvis/screen-ev; ev_tick 'output moved'
      ev_woke 'has been mid-turn 4 min' && ev_src stall:busy; check "…until that screen too has been frozen JARVIS_BUSY_STALL_MIN" $?
      ev_busy; ev_at 240 working; ev_handoff; ev_tick frozen; ev_age $(( $(date +%s) - 240 )) handoffs/.jarvis/screen-ev; ev_tick frozen
      ! grep -q 'mid-turn\|Finish the phase' "$FAKE_LOG"; check "…a handoff written this turn: no busy stall" $?
      ev_setup claude; ev_tick frozen; ev_age $(( $(date +%s) - 120 )) handoffs/.jarvis/screen-ev; ev_tick frozen
      ev_nudge && ev_src nudge:screen; check "events: no events file: today's screen check" $?
      for a in codex opencode agy; do
        ev_setup $a; ev_at 30 working; ev_at 0 ended; ev_tick
        ev_woke 'ended without a handoff' && ev_src ended:event; check "events: a $a run's events are read too (tmux writes them)" $?
        ev_setup $a; ev_at 180 working; ev_at 120 stop; ev_frozen; ev_tick; ev_nudge && ev_src nudge:event; check "…its stop drives the stall path" $?
      done
      ev_setup fake; ev_at 0 ended; ev_at 0 permission; ev_tick frozen; ev_age $(( $(date +%s) - 120 )) handoffs/.jarvis/screen-ev; ev_tick frozen
      ev_nudge && ev_src nudge:screen && ! grep -q 'ended without\|waiting at a prompt' "$FAKE_LOG"; check "events: another agent's events file is ignored" $?
      ev_setup claude; ev_at 900 ended; ev_at 700 permission; ev_tick; ev_quiet; check "events: lines older than the run's spawn are ignored" $?
      ev_setup claude; ev_at 900 working; ev_at 700 stop; ev_tick frozen; ev_age $(( $(date +%s) - 120 )) handoffs/.jarvis/screen-ev; ev_tick frozen
      ev_nudge && ev_src nudge:screen; check "…so the screen decides, as with no events" $?
      # a respawn: the old worker (term old) of the same brief writes into the same file
      # after the new run was spawned, e.g. its SessionEnd once jarvis close stops it
      ev_setup claude; R=old ev_at 30 working; R=old ev_at 0 ended prompt_input_exit; R=old ev_at 0 stop; ev_tick
      ev_quiet && ! grep -q 'ended without\|finished its turn' "$FAKE_LOG"; check "events: another run's lines of the same brief (a respawned brief's old worker) are ignored" $?
      ev_frozen frozen; ev_tick frozen; ev_nudge && ev_src nudge:screen; check "…so the screen decides" $?
      ev_setup claude; R=old ev_at 0 ended; ev_at 30 working; ev_at 120 stop; ev_frozen; ev_tick; ev_nudge && ev_src nudge:event && ! grep -q 'ended without' "$FAKE_LOG"
      check "…while its own lines still count" $?
      ev_setup claude; R='' ev_at 0 ended; printf '{"t":%s,"kind":"ended","detail":""}\n' "$(date +%s)" >> "$evf"; ev_tick; ev_quiet; check "events: a line with no run (or an older file's, with no run field) counts for no run" $?
      ev_setup claude; ev_at 30 working; ev_at 0 ended; ev_tick "$(printf 'You have hit your limit · resets 5pm\n> ')"
      ev_woke 'usage limit in worker' && ev_woke 'ended without a handoff'; check "events: ended still raises a usage limit on its final screen" $?
      for b in ./handoffs/briefs/ev.md 'handoffs/briefs/ev.md (rev 2, after the ruling)' '`handoffs/briefs/ev.md`'; do
        ev_setup claude; ev_at 30 working; ev_handoff "$b"; ev_at 0 ended; ev_tick
        ! grep -q 'ended without' "$FAKE_LOG" && ev_woke 'handoff handoffs/ev-handoff.md'; check "events: a handoff whose brief: is '$b' counts" $?
      done
      ev_setup claude; ev_handoff ./handoffs/briefs/ev.md; ev_frozen frozen; ev_tick frozen; ev_quiet; check "…and the frozen-screen check matches it the same way" $?
      ev_setup claude; ev_at 30 working; ev_handoff handoffs/briefs/ev.md.old; ev_at 0 ended; ev_tick; ev_woke 'ended without a handoff'; check "…while another brief's (ev.md.old) doesn't" $?
    )
} | tee "$tmp/events.out"
body_done "$tmp/events.out" "${PIPESTATUS[0]}"
st_done
exit # inside the group: bash never reads past it
}
