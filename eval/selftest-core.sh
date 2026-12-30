#!/usr/bin/env bash
# Offline test of bin/jarvis's core flow against a throwaway repo with a bare origin and a
# fake `superset`: spawn and the Claude cap, send, statusline and band, merge, OPEN.md
# hygiene, status, lessons, the idle guard and the watcher (wakes, batching, prompts,
# stalls, placeholder checks). No API key, no network, no real terminal.
#
#   eval/selftest-core.sh   (eval/selftest.sh runs it as "bin/jarvis (throwaway repo, fake superset) (eval/selftest-core.sh)")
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
  sb="$tmp/sb"; mkdir -p "$sb"
  git init -q --bare "$tmp/origin.git"
  fake_superset
  (
    cd "$sb" || exit 1
    export PATH="$tmp/fake:$PATH" FAKE_LOG="$tmp/fake.log" SUPERSET_WORKSPACE_ID=ws SUPERSET_TERMINAL_ID=jarvis-t JARVIS_SEND_RETRY_SEC=0
    export JARVIS_WAKE_VERIFY_SEC=0   # the fake screen is static: wake delivery is eval/waketest.sh's
    unset TYPESAFE_API_KEY
    git init -q && git remote add origin "$tmp/origin.git"
    cp -R "$tpl/handoffs" . && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    echo 'JARVIS_BATCH_SEC=0' >> handoffs/jarvis.conf   # the watcher tests below expect a send on the tick; the batch tests set their own
    echo a > app.txt && git add -A && git commit -qm init && git push -q -u origin HEAD 2>/dev/null
    J=handoffs/bin/jarvis
    mk() { printf '# %s\nworker: %s\nmodel: %s\neffort: %s\nstarted: <x> · terminal: <x>\n\n## Goal\nx\n' "$1" "$2" "$3" "$4" > "handoffs/briefs/$1.md"; }
    mk b1 claude claude-opus-5-5 high; mk b2 claude sonnet medium; mk b3 claude claude-opus-5-5 medium; mk b4 opencode "" ""; mk b5 claude fable high

    $J start >/dev/null; grep -q '^Jarvis session: jarvis-t' handoffs/OPEN.md; check "start records this terminal in OPEN.md" $?
    chmod 0644 handoffs/OPEN.md
    $J status >/dev/null && $J start >/dev/null
    mode=$(stat -c %a handoffs/OPEN.md 2>/dev/null || stat -f %Lp handoffs/OPEN.md 2>/dev/null)
    if [ "$mode" = 644 ] && [ -z "$(find handoffs -maxdepth 1 -name 'OPEN.md.tmp.*' -print)" ]; then test_rc=0; else test_rc=1; fi
    check "OPEN.md rewrites preserve 0644 and leave no adjacent temp files" "$test_rc"
    $J spawn handoffs/briefs/b1.md >/dev/null 2>&1 && $J spawn handoffs/briefs/b2.md >/dev/null 2>&1; check "spawns two Claude workers under the cap" $?
    grep -q 'terminal: term-1' handoffs/briefs/b1.md; check "spawn writes the terminal into the brief" $?
    grep -q -- '--model claude-opus-5-5 --effort high' "$FAKE_LOG"; check "spawn passes model and effort from the header" $?
    printf '# q\nstatus: done\nbrief: `./handoffs/briefs/b1.md`\n' > handoffs/hq.md
    out=$($J status 2>/dev/null); rm handoffs/hq.md
    printf '%s\n' "$out" | grep -q ' b1  → handoffs/hq.md (done)$' && ! printf '%s\n' "$out" | grep -q 'not tied to a running worker: handoffs/hq.md'; check "status ties a handoff to its worker when its brief: is in backticks" $?
    # Superset's launch takes no env: the worker's hooks find its brief through the run record
    (unset JARVIS_ROLE JARVIS_BRIEF; SUPERSET_TERMINAL_ID=term-1 $J hook event stop </dev/null)
    ! grep 'agents create' "$FAKE_LOG" | grep -q JARVIS_ && grep -q '"kind":"stop"' handoffs/.jarvis/events/b1.jsonl; check "spawn on Superset: the worker's hook event lands in its brief's event file" $?
    rm -rf handoffs/.jarvis/events
    out=$(perl -e 'alarm 20; exec @ARGV' "$J" spawn handoffs/briefs/b3.md --after 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q -- '--after needs the partial handoff'; check "spawn: --after with nothing behind it is refused" $?
    $J spawn handoffs/briefs/b3.md >/dev/null 2>&1; [ $? = 1 ]; check "refuses a third Claude worker (cap 3, Jarvis included)" $?
    mv handoffs/bin/jev.sh "$tmp/jev.real"; printf '#!/bin/sh\necho "jev: brief lint: 4 of 5 missing"; exit 1\n' > handoffs/bin/jev.sh; chmod +x handoffs/bin/jev.sh
    out=$($J spawn handoffs/briefs/b4.md 2>&1); check "OpenCode doesn't count toward the cap" $?
    printf '%s' "$out" | grep -q '4 of 5 missing' && printf '%s' "$out" | grep -q 'the brief lint only advises'; check "…and a brief the lint faults is spawned, with the lint's findings shown" $?
    printf '%s\n' "$out" | grep -qxF "note: spawn wrote handoffs/briefs/b4.md's started: line and handoffs/OPEN.md's Running workers line; re-read either before editing it"; check "…and spawn names the two files it wrote, to re-read before editing" $?
    mv "$tmp/jev.real" handoffs/bin/jev.sh
    ! grep 'agent opencode' "$FAKE_LOG" | grep -q -- '--effort'; check "OpenCode gets no --effort" $?

    # jarvis send on Superset: delivered and named, or a non-zero exit with the reason on stderr
    sf="$tmp/send-screen"; echo '› idle' > "$sf"; : > "$FAKE_LOG"
    out=$(FAKE_SCREEN_FILE=$sf $J send term-3 'Answers: 1. use $HOME "as is" 2. no' 2>&1)
    [ $? = 0 ] && grep -q 'terminal term-3 --text Answers: 1. use \$HOME "as is" 2. no --json$' "$FAKE_LOG" \
      && printf '%s' "$out" | grep -q '^sent to term-3 · opencode worker, running · handoffs/briefs/b4.md$'; check "send: delivered text exits 0 and names the worker it reached" $?
    FAKE_SCREEN_FILE=$sf $J send term-3 '--force is fine' >/dev/null 2>&1 && grep -q 'terminal term-3 --text=--force is fine --json$' "$FAKE_LOG"; check "send: a text starting with - goes as --text=…" $?
    [ "$(grep -c 'terminals send' "$FAKE_LOG")" = 2 ]; check "send: a normal send goes once (two sends, two calls)" $?
    out=$(FAKE_SEND_FAIL=1 FAKE_SCREEN_FILE=$sf $J send term-3 'lost' 2>&1 >/dev/null)
    [ $? = 1 ] && printf '%s' "$out" | grep -q 'Error: Terminal session "term-3" is not active'; check "send: the CLI's refusal exits 1 with its error on stderr" $?
    : > "$FAKE_LOG"; out=$(FAKE_SEND_FAIL_ONCE="$tmp/send-failed-once" FAKE_SCREEN_FILE=$sf $J send term-3 'retried' 2>&1)
    [ $? = 0 ] && [ "$(grep -c 'terminals send' "$FAKE_LOG")" = 2 ] && printf '%s' "$out" | grep -q '^sent to term-3'; check "send: a first \"not active\" refusal is retried once and delivered" $?
    : > "$FAKE_LOG"; out=$(FAKE_SEND_EMPTY=1 FAKE_SCREEN_FILE=$sf $J send term-3 'lost' 2>&1 >/dev/null)
    [ $? = 1 ] && [ "$(grep -c 'terminals send' "$FAKE_LOG")" = 2 ] && printf '%s' "$out" | grep -q 'superset took nothing into term-3: no output' && printf '%s' "$out" | grep -q 'nothing was sent to term-3'; check "send: no output twice is a failure" $?
    out=$(FAKE_SEND_UNSUBMITTED=1 FAKE_SCREEN_FILE=$sf $J send term-3 'lost' 2>&1 >/dev/null)
    [ $? = 1 ] && printf '%s' "$out" | grep -q 'superset took nothing into term-3'; check "send: JSON saying it wasn't submitted exits 1" $?
    out=$(FAKE_SEND_DROP=1 FAKE_SCREEN_FILE=$sf JARVIS_SEND_CHECK_SEC=1 $J send term-3 'lost' 2>&1 >/dev/null)
    [ $? = 1 ] && printf '%s' "$out" | grep -q "screen hasn't changed in 1 s: the text didn't arrive"; check "send: accepted but the screen never changed exits 1" $?
    FAKE_SCREEN_FILE=$sf $J send term-3 --keys esc >/dev/null && grep -q 'terminal term-3 --keys esc --json$' "$FAKE_LOG"; check "send --keys still goes through" $?
    FAKE_SCREEN_FILE=$sf $J send not-ours 'hi' 2>/dev/null | grep -q '^sent to not-ours · not a worker jarvis spawned$'; check "send: an id jarvis didn't spawn is named as such" $?
    : > "$FAKE_LOG"; out=$(FAKE_SCREEN_FILE=$sf $J send term-3 please run the tests 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'quote the text' \
      && ! FAKE_SCREEN_FILE=$sf $J send term-3 --keys a b 2>/dev/null && [ ! -s "$FAKE_LOG" ]; check "send: unquoted text is refused, never cut to its first word" $?
    # a short id, as status prints it, reaches the run it starts
    for r in term-9f00ba7 term-8aa term-8bb; do printf 'run: %s\nbrief: handoffs/briefs/b4.md\nagent: opencode\nhost: superset\nstate: running\n' "$r" > "handoffs/.jarvis/runs/$r"; done
    : > "$FAKE_LOG"; out=$(FAKE_SCREEN_FILE=$sf $J send term-9 'short' 2>&1)
    [ $? = 0 ] && grep -q 'terminals send --workspace ws --terminal term-9f00ba7 ' "$FAKE_LOG" && printf '%s' "$out" | grep -q '^sent to term-9f00ba7 · opencode worker'; check "send: a prefix of one run's id goes to its full id" $?
    : > "$FAKE_LOG"; out=$(FAKE_SCREEN_FILE=$sf $J send term-8 'which' 2>&1 >/dev/null)
    [ $? = 1 ] && printf '%s' "$out" | grep -q 'term-8 starts 2 runs: term-8aa term-8bb' && ! grep -q 'terminals send' "$FAKE_LOG"; check "send: a prefix of several runs dies naming them and sends nothing" $?
    : > "$FAKE_LOG"; FAKE_SCREEN_FILE=$sf $J send term-7 'hi' >/dev/null 2>&1 && grep -q 'terminals send --workspace ws --terminal term-7 ' "$FAKE_LOG"; check "send: an id no run starts goes as given" $?
    : > "$FAKE_LOG"; $J read term-9f >/dev/null && grep -q 'terminals read --workspace ws --terminal term-9f00ba7 ' "$FAKE_LOG"; check "read: a prefix reads the full id" $?
    $J budget term-9f min=5 >/dev/null 2>&1 && grep -qx 'limits: min=5' handoffs/.jarvis/runs/term-9f00ba7; check "budget: a prefix sets the full id's limits" $?
    $J close term-9f0 >/dev/null 2>&1 && grep -q 'terminals close --workspace ws --terminal term-9f00ba7$' "$FAKE_LOG" && grep -qx 'state: closed' handoffs/.jarvis/runs/term-9f00ba7 && [ ! -e handoffs/.jarvis/runs/term-9f0 ]; check "close: a prefix closes the full id's run" $?
    rm -f handoffs/.jarvis/runs/term-9f00ba7 handoffs/.jarvis/runs/term-8aa handoffs/.jarvis/runs/term-8bb

    now=$(date +%s)
    echo "{\"model\":{},\"rate_limits\":{\"five_hour\":{\"used_percentage\":40,\"resets_at\":$((now + 4 * 3600))}}}" \
      | JARVIS_STATUSLINE_CMD='cat >/dev/null; echo mine' $J statusline | grep -qx mine; check "statusline tap runs the user's statusline" $?
    mkdir -p "$tmp/sl" && echo '{"statusLine":{"command":"echo config-dir"}}' > "$tmp/sl/settings.json"
    echo '{}' | CLAUDE_CONFIG_DIR="$tmp/sl" $J statusline | grep -qx config-dir; check "…found in CLAUDE_CONFIG_DIR's settings when that is set" $?
    (cd handoffs && bin/jarvis usage --days 1 >/dev/null 2>&1); check "usage runs by a relative path from another folder" $?
    ln -s "$PWD/handoffs/bin/jarvis" "$tmp/linked-jarvis"
    "$tmp/linked-jarvis" usage --days 1 >/dev/null 2>&1 && [ "$("$tmp/linked-jarvis" lock docker -- echo ran 2>/dev/null)" = ran ]; check "…and through a symlink, as lock does" $?
    # the bytes Ultron is given for each key: ? and * never as file names
    ( JARVIS_LIB=handoffs/bin/lib; . "$JARVIS_LIB/hosts.sh"; . "$JARVIS_LIB/host-ultron.sh"
      ultron_chat() { return 1; }; ult() { printf '%s' "$5" | od -An -tx1 | tr -d ' \n' >> "$tmp/ukeys"; echo >> "$tmp/ukeys"; }
      ultron_send s --keys 'ctrl+j,ctrl+a,?,*' ); [ "$(tr '\n' ' ' < "$tmp/ukeys")" = "0a 01 3f 2a " ]; check "Ultron's keys: ctrl+j is a newline, ? and * themselves" $?
    $J band | grep -q '^amber .*on pace for 200%'; check "40% in the first hour is amber (pace)" $?
    echo "{\"five_hour\":{\"used_percentage\":30,\"resets_at\":$((now + 2 * 3600))},\"ts\":$now}" > "$JARVIS_HOME/usage.json"
    $J band | grep -q '^green'; check "30% three hours in is green" $?
    echo "{\"five_hour\":{\"used_percentage\":80,\"resets_at\":$((now + 3600))},\"ts\":$now}" > "$JARVIS_HOME/usage.json"
    $J band | grep -q '^red'; check "80% is red" $?
    echo "{\"five_hour\":{\"used_percentage\":55,\"resets_at\":$((now + 3600))},\"ts\":$now}" > "$JARVIS_HOME/usage.json"
    sed -i.bak '/b2.md/d' handoffs/OPEN.md && rm -f handoffs/OPEN.md.bak
    out=$(JARVIS_HOME="$tmp/jh" $J spawn handoffs/briefs/b5.md 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'fable'; check "an unauthorized fable worker is refused (eval/fabletest.sh tests the rest)" $?

    mkdir -p src && echo x > src/new.txt && echo b > app.txt && echo other > other.txt
    printf '# Add new\nstatus: done\nagent: claude claude-opus-5-5\nbrief: handoffs/briefs/b1.md\n## Files\n- `src/new.txt` — created\n- app.txt — modified\n- gone.txt — modified\n## Checks run\nnone\n' > handoffs/h1.md
    $J merge handoffs/h1.md --check >/dev/null; [ $? = 1 ]; check "merge --check flags a listed file that didn't change" $?
    sed -i.bak '/gone.txt/d' handoffs/h1.md && rm -f handoffs/h1.md.bak
    $J merge handoffs/h1.md --check | grep -q 'other.txt'; check "merge --check lists changes outside the handoff" $?
    $J merge handoffs/h1.md >/dev/null; check "merge succeeds" $?
    [ "$(git show --name-only --format= HEAD | LC_ALL=C sort | tr '\n' ' ')" = "app.txt handoffs/OPEN.md handoffs/briefs/b1.md handoffs/merged/h1.md src/new.txt " ]; check "commit holds exactly the listed files, the handoff, the brief and OPEN.md" $?
    git log -1 --format=%B | grep -q 'Co-Authored-By: Claude Code <claude-opus-5-5> worker'; check "worker trailer" $?
    git status --porcelain | grep -q 'other.txt'; check "another worker's file is left alone" $?
    [ "$(git rev-parse HEAD)" = "$(git -C "$tmp/origin.git" rev-parse HEAD)" ]; check "merge pushes" $?
    grep -q 'terminals close --workspace ws --terminal term-1' "$FAKE_LOG"; check "merge closes the worker" $?
    ! grep -q 'b1.md' handoffs/OPEN.md; check "merge drops the worker from OPEN.md" $?
    git remote remove origin
    echo no-remote > no-remote.txt
    printf '# No remote\nstatus: done\nagent: codex gpt-5.6-sol\n## Files\n- no-remote.txt — created\n' > handoffs/h-no-remote.md
    out=$($J merge handoffs/h-no-remote.md)
    [ $? = 0 ] && printf '%s' "$out" | grep -q 'not pushed (no remote)'; check "merge without a remote says it was not pushed" $?

    # OPEN.md hygiene: jarvis log, the size guard, the shape and stale-line checks
    lf="handoffs/log/$(date +%Y-%m).md"; rm -rf handoffs/log
    $J log 'first $(touch pwned) `touch pwned2` note' >/dev/null && $J log "second note" >/dev/null
    [ "$(head -n 1 "$lf")" = "# Jarvis log $(date +%Y-%m)" ] && [ "$(grep -c '^- [0-9-]* [0-9:]* · ' "$lf")" = 2 ]; check "jarvis log creates the month file and appends dated lines" $?
    grep -qF -- '· first $(touch pwned) `touch pwned2` note' "$lf" && [ ! -e pwned ] && [ ! -e pwned2 ]; check "…and writes \$(…) and backticks literally, never running them" $?
    $J log >/dev/null 2>&1; [ $? != 0 ]; check "…and refuses an empty note" $?
    echo log-merge > log-merge.txt
    printf '# Log merge\nstatus: done\nagent: codex gpt-5.6-sol\n## Files\n- log-merge.txt — created\n' > handoffs/h-log.md
    $J merge handoffs/h-log.md >/dev/null && git show --name-only --format= HEAD | grep -qxF "$lf"; check "merge commits this month's log file" $?
    st() { $J status 2>/dev/null; }
    # jarvis status: the terminal OPEN.md records for Jarvis is open and is this one
    cp handoffs/OPEN.md "$tmp/OPEN.term"
    out=$(FAKE_OPEN='jarvis-t' st); printf '%s' "$out" | grep -q 'no longer open\|not this terminal'; [ $? != 0 ]; check "status: no terminal warning when the recorded terminal is live and is this one" $?
    out=$(FAKE_OPEN='other-t' st); printf '%s' "$out" | grep -q 'no longer open' && printf '%s' "$out" | grep -q 'handoffs/bin/jarvis start'; check "status: warns when the recorded terminal is no longer open" $?
    sed -i.bak 's/^Jarvis session: .*/Jarvis session: other-t · claude\/claude-opus-5-5/' handoffs/OPEN.md; rm -f handoffs/OPEN.md.bak
    out=$(FAKE_OPEN='jarvis-t other-t' st); printf '%s' "$out" | grep -q 'not this terminal' && printf '%s' "$out" | grep -q 'handoffs/bin/jarvis start'; check "status: warns when the recorded terminal is live but not this one" $?
    out=$(JARVIS_ROLE=worker FAKE_OPEN='jarvis-t' st); printf '%s' "$out" | grep -q 'not this terminal\|no longer open'; [ $? != 0 ]; check "status: no terminal warning for a worker" $?
    sed -i.bak 's/^Jarvis session: .*/Jarvis session: external · codex\/gpt-6-astra/' handoffs/OPEN.md; rm -f handoffs/OPEN.md.bak
    out=$(FAKE_OPEN='x-t' st); printf '%s' "$out" | grep -q 'not this terminal\|no longer open'; [ $? != 0 ]; check "status: no terminal warning for an external Jarvis" $?
    cp "$tmp/OPEN.term" handoffs/OPEN.md
    out=$(st); printf '%s' "$out" | grep -Eq '^OPEN.md: .* to-do · [0-9]+ KB$' \
      && ! printf '%s' "$out" | grep -Eq 'OPEN.md is [0-9]+ KB|belongs in the log|over 300 characters|already merged'; check "status: a clean OPEN.md shows its size and none of the hygiene lines" $?
    cp handoffs/OPEN.md "$tmp/OPEN.hyg"
    awk 'BEGIN{l = "- "; for (i = 0; i < 40; i++) l = l "long to-do text "} {print} /^## To-do/{print l; print l; print "- check handoffs/briefs/b1.md again"; print "- review handoffs/h1.md"}' "$tmp/OPEN.hyg" > handoffs/OPEN.md
    printf '\n## 2026-11-05 · B1 landed\n- done\n' >> handoffs/OPEN.md
    echo 'JARVIS_OPEN_MAX_KB=1' >> handoffs/jarvis.conf
    out=$(st)
    printf '%s' "$out" | grep -Eq '^OPEN.md is [0-9]+ KB \(limit 1\): move finished notes to jarvis log; one line per item$'; check "status warns when OPEN.md is over JARVIS_OPEN_MAX_KB" $?
    printf '%s' "$out" | grep -qxF 'OPEN.md has a section that belongs in the log: "## 2026-11-05 · B1 landed"'; check "status flags a section that isn't one of the four" $?
    printf '%s' "$out" | grep -qx '2 to-do lines over 300 characters'; check "status counts to-do lines over 300 characters" $?
    printf '%s' "$out" | grep -Eq '^OPEN.md line [0-9]+ names handoffs/briefs/b1.md, already merged$' \
      && printf '%s' "$out" | grep -Eq '^OPEN.md line [0-9]+ names handoffs/h1.md, already merged$'; check "status flags to-do lines naming a merged brief or handoff" $?
    sed -i.bak '/^JARVIS_OPEN_MAX_KB=1$/d' handoffs/jarvis.conf && rm -f handoffs/jarvis.conf.bak
    st | grep -Eq 'OPEN.md is [0-9]+ KB'; [ $? != 0 ]; check "…and no size warning under the default limit" $?
    cp "$tmp/OPEN.hyg" handoffs/OPEN.md

    # jarvis lessons: dispatch and the status hint (10 merged handoffs, not 9)
    $J lessons status 2>/dev/null | grep -q '"new_handoffs":'; check "jarvis lessons status dispatches to jarvis-lessons.py" $?
    $J lessons bogus >/dev/null 2>&1; [ $? != 0 ]; check "…and an unknown lessons command fails" $?
    n=$(ls handoffs/merged/*.md 2>/dev/null | wc -l | tr -d ' ')
    mkdir -p handoffs/merged; for i in $(seq 1 $((9 - n))); do printf '# t\nstatus: done\n' > "handoffs/merged/zz-lessons-$i.md"; done
    st | grep -q '^lessons: '; [ $? != 0 ]; check "status: no lessons hint with 9 merged handoffs" $?
    printf '# t\nstatus: done\n' > handoffs/merged/zz-lessons-10.md
    st | grep -qx 'lessons: 10 handoffs since the last pass — jarvis lessons propose'; check "status: the lessons hint at 10 merged handoffs" $?
    mv handoffs/bin/jarvis-lessons.py "$tmp/lessons.real"; echo 'raise SystemExit(1)' > handoffs/bin/jarvis-lessons.py
    st | grep -qx 'lessons: 10 handoffs since the last pass — jarvis lessons propose'; check "…kept, without reading every handoff again, while nothing changed" $?
    mv "$tmp/lessons.real" handoffs/bin/jarvis-lessons.py; rm -f handoffs/merged/zz-lessons-10.md
    st | grep -q '^lessons: '; [ $? != 0 ]; check "…and worked out again once the merged handoffs change" $?
    mv handoffs/bin/jarvis-lessons.py "$tmp/lessons.real"; printf '%s\n' 'import sys' 'sys.exit("lessons: too much evidence")' > handoffs/bin/jarvis-lessons.py
    printf '# t\nstatus: done\n' > handoffs/merged/zz-lessons-10.md
    st | grep -qx "lessons: can't be checked (too much evidence) — jarvis lessons status"; check "…and a lessons check that fails says so" $?
    mv "$tmp/lessons.real" handoffs/bin/jarvis-lessons.py
    rm -f handoffs/merged/zz-lessons-*.md; rm -rf handoffs/.jarvis/lessons

    # handoffs/LESSONS.md and Ultron's NOTES.md are not handoffs: status doesn't name them, watch raises no event
    printf '# lessons\n- one\n' > handoffs/LESSONS.md
    st | grep -q 'LESSONS.md'; [ $? != 0 ]; check "status: handoffs/LESSONS.md isn't listed as a handoff" $?
    $J watch --once >/dev/null; : > "$FAKE_LOG"
    printf '# lessons\n- two\n' > handoffs/LESSONS.md; touch -t 203001010000 handoffs/LESSONS.md
    $J watch --once >/dev/null
    ! grep -q 'LESSONS.md' "$FAKE_LOG"; check "watch: a changed handoffs/LESSONS.md raises no handoff event" $?
    rm -f handoffs/LESSONS.md
    printf '# notes\n- one\n' > handoffs/NOTES.md
    if st | grep -q 'NOTES.md'; then test_rc=1; else test_rc=0; fi
    check "status: handoffs/NOTES.md isn't listed as a handoff" "$test_rc"
    : > "$FAKE_LOG"; $J watch --once >/dev/null
    ! grep -q 'NOTES.md' "$FAKE_LOG"; check "watch: handoffs/NOTES.md raises no handoff event" $?
    rm -f handoffs/NOTES.md

    old=$(date -u -r $((now - 70 * 60)) +%Y-%m-%dT%H:%M:%S.000Z 2>/dev/null || date -u -d "@$((now - 70 * 60))" +%Y-%m-%dT%H:%M:%S.000Z)
    printf '{"type":"assistant","timestamp":"%s","message":{"model":"claude-fable-5-1","usage":{"input_tokens":5,"cache_read_input_tokens":240000,"cache_creation_input_tokens":3000}}}\n' "$old" > "$tmp/t.jsonl"
    hp() { printf '{"session_id":"s","transcript_path":"%s","prompt":"%s"}' "$tmp/t.jsonl" "$1" | $J hook prompt; }
    hp "hello" | jq -e '.decision == "block"' >/dev/null; check "guard stops the first message after 70 min idle at 243k" $?
    [ -z "$(hp "hello")" ]; check "…and lets the same message through when sent again" $?
    [ -z "$(hp "/clear")" ]; check "…and never stops a slash command" $?
    [ -z "$(SUPERSET_TERMINAL_ID=worker-t hp "hello")" ]; check "guard ignores worker terminals" $?
    [ -z "$(echo '{}' | $J hook prompt)" ]; check "guard is quiet on empty input" $?

    touch -t "$(date -r $((now - 70 * 60)) +%Y%m%d%H%M 2>/dev/null || date -d "@$((now - 70 * 60))" +%Y%m%d%H%M)" "$tmp/t.jsonl"
    : > "$FAKE_LOG"
    printf '# t\nstatus: done\nbrief: handoffs/briefs/b4.md\n## Files\n- other.txt — created\n' > handoffs/h4.md
    $J watch --once >/dev/null
    grep -q 'send .*--text /clear' "$FAKE_LOG" && grep -q 'send .*Fresh session.*h4.md' "$FAKE_LOG"; check "watch clears an idle Jarvis, then wakes it with the handoff" $?
    wl() { tail -n 1 handoffs/.jarvis/watch.log | awk -F'\t' '{print $2 " " $3 " " $4}'; } # the last wake: how, reasons, events
    [ "$(wc -l < handoffs/.jarvis/watch.log | tr -d ' ')" = 1 ] && [ "$(wl)" = "cleared handoff 1" ] \
      && tail -n 1 handoffs/.jarvis/watch.log | grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z'$'\t'; check "…and logs one watch.log line: UTC time, cleared, handoff, 1 event" $?
    : > "$FAKE_LOG"; $J watch --once >/dev/null; ! grep -q 'terminals send' "$FAKE_LOG"; check "watch stays quiet when nothing changed" $?
    [ "$(wc -l < handoffs/.jarvis/watch.log | tr -d ' ')" = 1 ]; check "…and a quiet tick logs nothing" $?

    # batching: events wait JARVIS_BATCH_SEC after the first, then go out as one message
    echo 'JARVIS_BATCH_SEC=600' >> handoffs/jarvis.conf
    pend=handoffs/.jarvis/watch.pending; wn() { wc -l < handoffs/.jarvis/watch.log | tr -d ' '; }
    printf '# a\nstatus: done\n## Files\n- x\n' > handoffs/hba.md
    : > "$FAKE_LOG"; $J watch --once >/dev/null
    ! grep -q 'terminals send' "$FAKE_LOG" && grep -q 'hba.md' "$pend" && [ "$(wn)" = 1 ]; check "batch: a handoff tick sends nothing, logs nothing, leaves a pending batch" $?
    printf '# b\nstatus: blocked\n## Files\n- x\n' > handoffs/hbb.md
    $J watch --once >/dev/null
    ! grep -q 'terminals send' "$FAKE_LOG" && grep -q 'hba.md.*hbb.md' "$pend" && grep -qx 'kinds:  handoff handoff' "$pend"; check "batch: a second handoff on the next tick joins it" $?
    $J watch --once >/dev/null; [ "$(grep -o 'hba.md' "$pend" | wc -l | tr -d ' ')" = 1 ]; check "batch: an event already pending isn't added twice" $?
    sed -i.bak 's/^opened: .*/opened: 1000/' "$pend" && rm -f "$pend.bak"
    cp handoffs/OPEN.md "$tmp/OPEN.keep"; sed -i.bak '/^Jarvis session:/d' handoffs/OPEN.md && rm -f handoffs/OPEN.md.bak
    $J watch --once >/dev/null; $J watch --once >/dev/null
    ! grep -q 'terminals send' "$FAKE_LOG" && [ -f "$pend" ] && [ "$(wn)" = 2 ] && [ "$(wl)" = "nojarvis handoff 2" ]; check "batch: with no Jarvis session it survives, nojarvis logged once" $?
    cp "$tmp/OPEN.keep" handoffs/OPEN.md
    $J watch --once >/dev/null
    [ "$(grep -c 'send .*hba.md' "$FAKE_LOG")" = 1 ] && grep 'send .*hba.md' "$FAKE_LOG" | grep -q 'hbb.md' && [ ! -e "$pend" ]; check "batch: past the window one message names both handoffs, the batch is gone" $?
    [ "$(wn)" = 3 ] && wl | grep -Eqx '(woke|cleared) handoff 2'; check "…and one watch.log line: handoff, 2 events" $?
    : > "$FAKE_LOG"; $J watch --once >/dev/null; ! grep -q 'terminals send' "$FAKE_LOG" && [ "$(wn)" = 3 ]; check "…and the next quiet tick sends nothing" $?
    rm -f handoffs/hba.md handoffs/hbb.md; echo 'JARVIS_BATCH_SEC=0' >> handoffs/jarvis.conf

    export CODEX_HOME="$tmp/codex"; mk b6 codex gpt-5.6-sol high
    $J spawn handoffs/briefs/b6.md >/dev/null 2>&1; check "spawns a Codex worker" $?
    grep -qxF "[projects.\"$(pwd -P)\"]" "$CODEX_HOME/config.toml"; check "Codex spawn pre-trusts the checkout in Codex's config" $?
    $J spawn handoffs/briefs/b6.md >/dev/null 2>&1
    [ "$(grep -c '^\[projects\.' "$CODEX_HOME/config.toml")" = 1 ]; check "…once, however many Codex workers follow" $?
    echo 'JARVIS_FASTPATH=""' >> handoffs/jarvis.conf   # retain the legacy prompt/stall tests with all fast paths off
    : > "$FAKE_LOG"; FAKE_SCREEN="  Trust this folder? › 1. Yes, continue  2. No, quit" $J watch --once >/dev/null
    grep -q 'send .*waiting at a prompt' "$FAKE_LOG"; check "watch wakes Jarvis for a worker at a trust prompt" $?
    wl | grep -Eq '^(woke|cleared) prompt [1-9]'; check "…and logs the wake with reason prompt" $?
    : > "$FAKE_LOG"; FAKE_SCREEN="  Trust this folder? › 1. Yes, continue  2. No, quit" $J watch --once >/dev/null
    ! grep -q 'terminals send' "$FAKE_LOG"; check "…once per prompt" $?
    echo 'JARVIS_STALL_MIN=0' >> handoffs/jarvis.conf
    FAKE_SCREEN="frozen" $J watch --once >/dev/null; : > "$FAKE_LOG"; FAKE_SCREEN="frozen" $J watch --once >/dev/null
    grep -q "send .*screen hasn't changed" "$FAKE_LOG"; check "watch wakes Jarvis for a frozen worker with no handoff" $?
    wl | grep -Eq '^(woke|cleared) stall [1-9]'; check "…and logs the wake with reason stall" $?
    # one fake screen for every worker, so prompt and stall can't share a tick: a new
    # handoff's tick logs handoff alone, the next tick (same screen) logs stall
    printf '# t8\nstatus: done\n## Files\n- x\n' > handoffs/h8.md
    : > "$FAKE_LOG"; FAKE_SCREEN="frozen again" $J watch --once >/dev/null; FAKE_SCREEN="frozen again" $J watch --once >/dev/null
    grep -v "$(printf '\tsource\t')" handoffs/.jarvis/watch.log | tail -n 2 | awk -F'\t' '{print $3}' | grep -qx 'handoff' \
      && wl | grep -Eq '^(woke|cleared) stall [1-9]'; check "…a handoff alone logs handoff, the next frozen tick stall" $?
    rm -f handoffs/h8.md
    b4t=$(sed -n 's/.*terminal: //p' handoffs/briefs/b4.md)
    [ -n "$b4t" ] && ! grep -q "$b4t's screen" "$FAKE_LOG"; check "…but not for one that already handed off" $?

    # a done handoff whose ## Checks run is still a placeholder waits for the rewrite
    hseen() { grep -q "$1" handoffs/.jarvis/watch.seen; }
    hwake() { : > "$FAKE_LOG"; FAKE_SCREEN="$2" $J watch --once >/dev/null; grep -q "send .*$1" "$FAKE_LOG"; }
    printf '# p\nstatus: done\n## Checks run\n- selftest: RESULTS PENDING\n## Files\n- x\n' > handoffs/hpend.md
    ! hwake hpend.md p1 && ! hseen hpend.md; check "watch: a done handoff with RESULTS PENDING checks neither wakes nor is marked seen" $?
    printf '# p\nstatus: done\n## Checks run\nselftest: 300 passed, 0 failed\n## Files\n- x\n' > handoffs/hpend.md
    hwake hpend.md p2; check "…and wakes once it is rewritten with real results" $?
    printf '# p\nstatus: done\n## Checks run\n/bin/bash selftest: FULL_BREW2\n' > handoffs/hpend2.md
    ! hwake hpend2.md p3; check "…FULL_BREW2 waits too" $?
    printf '# p\nstatus: done\n## Checks run\n\n   \n## Files\n- x\n' > handoffs/hpend3.md
    ! hwake hpend3.md p4; check "…an empty ## Checks run waits too" $?
    printf '# p\nstatus: done\n## Checks run\n- TBD\n## Files\n- x\n' > handoffs/hpend4.md
    ! hwake hpend4.md p5; check "…a lone - TBD line waits too" $?
    printf '# p\nstatus: blocked\n## Checks run\nRESULTS PENDING\n## Files\n- x\n' > handoffs/hpend5.md
    hwake hpend5.md p6; check "…but a blocked handoff with placeholder checks wakes at once" $?
    printf '# p\nstatus: done\n## Checks run\nnone\n## Files\n- x\n' > handoffs/hpend6.md
    hwake hpend6.md p7; check "…and a done handoff with checks 'none' wakes at once" $?
    printf '# p\nstatus: done\n## Files\n- x\n' > handoffs/hpend7.md
    hwake hpend7.md p8; check "…and a done handoff with no ## Checks run wakes at once" $?
    # the frozen-screen path doesn't count a placeholder handoff as the worker's handoff
    printf '# p\nstatus: done\nbrief: handoffs/briefs/b4.md\n## Checks run\nRESULTS PENDING\n' > "$tmp/h4p"
    mv handoffs/h4.md "$tmp/h4.keep"; cp "$tmp/h4p" handoffs/h4.md
    FAKE_SCREEN="frozen pend" $J watch --once >/dev/null; : > "$FAKE_LOG"; FAKE_SCREEN="frozen pend" $J watch --once >/dev/null
    grep -q "send .*$(printf '%s' "$b4t" | cut -c1-8)'s screen hasn't changed" "$FAKE_LOG"; check "…and a frozen worker whose only handoff has placeholder checks still raises a stall" $?
    mv "$tmp/h4.keep" handoffs/h4.md
    rm -f handoffs/hpend*.md

    # screen-<id> records of workers no longer running are pruned each tick
    act=$(awk '/^## /{on = ($0 ~ /^## Running workers/); next} on && /^- /' handoffs/OPEN.md | sed -n 's/.*term \([^ ]*\).*/\1/p' | head -n 1)
    touch handoffs/.jarvis/screen-term-gone; [ -n "$act" ] && touch "handoffs/.jarvis/screen-$act"
    FAKE_SCREEN="prune" $J watch --once >/dev/null
    [ -n "$act" ] && [ ! -e handoffs/.jarvis/screen-term-gone ] && [ -f "handoffs/.jarvis/screen-$act" ]; check "watch prunes an orphaned screen-<id> and keeps a running worker's" $?

    echo s > self.txt
    printf '# Self-listing\nstatus: done\nagent: codex gpt-5.6-sol\n## Files\n- self.txt — created\n- handoffs/h7.md — this handoff\n' > handoffs/h7.md
    $J merge handoffs/h7.md --no-push >/dev/null 2>&1; check "merge takes a handoff that lists itself" $?
    git show --name-only --format= HEAD | grep -qx 'handoffs/merged/h7.md' && [ ! -e handoffs/h7.md ]; check "…and commits it at its merged path only" $?
  ) | tee "$tmp/jarvis.out"
  body_done "$tmp/jarvis.out" "${PIPESTATUS[0]}"
st_done
exit # inside the group: bash never reads past it
}
