#!/usr/bin/env bash
# Offline test of what bin/jarvis stops and closes, on a throwaway checkout, the fake
# `superset`, a fake Claude config and real processes of its own (each in a process group
# the EXIT trap kills): merge --outcome, leftovers, the run registry's verified close and
# jarvis doctor's census, dry run and --apply.
#
#   eval/selftest-reap.sh   (eval/selftest.sh runs it as "bin/jarvis leftovers, lifecycle and doctor (eval/selftest-reap.sh)")
# `[ … ]; check "…" $?` reads the test's own status, and the single-quoted scripts
# expand in the shell they're written for, not this one.
# shellcheck disable=SC2016,SC2034,SC2030,SC2031
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
. "$(cd "$(dirname "$0")" && pwd)/selftest-lib.sh"
need jq python3
sb_env
sb="$tmp/sb"; mkdir -p "$sb"
# The checkout the bin/jarvis core flow leaves these cases in: the template's handoffs/,
# Jarvis started on jarvis-t, the conf the watcher cases ended with and no remote.
  (
    cd "$sb" || exit 1
    git init -q
    cp -R "$tpl/handoffs" . && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    printf '%s\n' 'JARVIS_BATCH_SEC=0' 'JARVIS_FASTPATH=""' 'JARVIS_STALL_MIN=0' >> handoffs/jarvis.conf
    echo a > app.txt && git add -A && git commit -qm init
    $J start >/dev/null
    mk b7 opencode "" ""; $J spawn handoffs/briefs/b7.md >/dev/null 2>&1
    b7t=$(sed -n 's/.*terminal: //p' handoffs/briefs/b7.md)
    echo c > corr.txt
    printf '# Corrected\nstatus: done\nagent: opencode x\nbrief: handoffs/briefs/b7.md\n## Files\n- corr.txt — created\n' > handoffs/h9.md
    head=$(git rev-parse HEAD)
    $J merge handoffs/h9.md --no-push --outcome corrected >/dev/null 2>&1; [ $? != 0 ] && [ -f handoffs/h9.md ] && [ "$(git rev-parse HEAD)" = "$head" ]
    check "merge --outcome corrected without --reason is refused, nothing merged" $?
    $J merge handoffs/h9.md --no-push --outcome bogus >/dev/null 2>&1; [ $? != 0 ] && [ -f handoffs/h9.md ]; check "merge --outcome bogus is refused" $?
    $J merge handoffs/h9.md --no-push --outcome clean --reason checks >/dev/null 2>&1; [ $? != 0 ] && [ -f handoffs/h9.md ]; check "merge --reason with an outcome other than corrected is refused" $?
    $J merge handoffs/h9.md --no-push --outcome corrected --reason checks >/dev/null 2>&1 \
      && grep -qx 'merge_outcome: corrected' "handoffs/.jarvis/runs/$b7t" && grep -qx 'merge_reason: checks' "handoffs/.jarvis/runs/$b7t"
    check "merge --outcome corrected --reason checks records both on the run" $?
    grep -q "merge-outcome run=$b7t brief=handoffs/briefs/b7.md outcome=corrected reason=checks result=" handoffs/.jarvis/audit.log; check "…and one audit line" $?

    echo "bin/jarvis leftovers (real processes, fake Claude config)"
    uid=$(id -u); proj=$(git rev-parse --show-toplevel | sed 's#[^A-Za-z0-9]#-#g')
    export CLAUDE_CONFIG_DIR="$tmp/cc"; mkdir -p "$CLAUDE_CONFIG_DIR/projects/$proj"
    scr="$tmp/claude-$uid/$proj"; groups="$tmp/fixture-groups"
    trap 'for g in $(cat "$groups" 2>/dev/null); do kill -9 -- "-$g" "$g" 2>/dev/null; done' EXIT
    uuid() { python3 -c 'import uuid; print(uuid.uuid4())'; }
    alive() { kill -0 "$1" 2>/dev/null && [ "$(ps -o stat= -p "$1" | cut -c1)" != Z ]; }
    gone() { local p; for p in "$@"; do ! alive "$p" || return 1; done; } # every pid given has exited
    grp() { ps -axo pgid= | awk -v g="$1" '$1 == g' | wc -l | tr -d ' '; } # how many processes group $1 holds
    # like a Bash-tool command: a process group with no terminal, a parent naming
    # the session's scratch folder and a child that doesn't
    fixture() { # $1 = session id → prints the parent's pid (= its process group)
      mkdir -p "$scr/$1/scratchpad"
      python3 -c 'import os, subprocess, time; os.setsid(); subprocess.Popen(["sleep", "300"]); time.sleep(300)' \
        "$scr/$1/scratchpad/lab" >/dev/null 2>&1 &
      echo $! | tee -a "$groups"
    }
    worker() { # $1 = brief name, $2 = session id, $3 = terminal: a brief and the worker's transcript
      printf '# %s\nworker: claude\nmodel: claude-opus-5-5\neffort: high\nstarted: 2026-10-19 10:00 · terminal: %s\n\n## Goal\nx\n' "$1" "$3" > "handoffs/briefs/$1.md"
      { for i in 1 2 3 4 5; do echo '{"type":"system"}'; done
        printf '{"type":"user","message":{"role":"user","content":"You are a Jarvis worker. Read AGENTS.md, then do the task in handoffs/briefs/%s.md. Put every question in one first handoff."}}\n' "$1"
      } > "$CLAUDE_CONFIG_DIR/projects/$proj/$2.jsonl"
    }
    wa=$(uuid); wb=$(uuid); wc=$(uuid); wj=$(uuid)
    worker la "$wa" term-a; worker lb "$wb" term-b
    printf '# lc\nworker: claude\nmodel: sonnet\neffort: medium\nstarted: 2026-10-19 10:00 · terminal: term-c\n\n## Goal\nx\n' > handoffs/briefs/lc.md
    pa=$(fixture "$wa"); pb=$(fixture "$wb"); pc=$(fixture "$wc"); pj=$(fixture "$wj")
    # a browser whose script died: the launcher exits, its child carries on under PID 1
    python3 -c 'import os, subprocess, sys; os.setsid(); subprocess.Popen(["python3", "-c", "import time; time.sleep(300)", sys.argv[1]])' \
      "$scr/$wa/scratchpad/lab/tmp1/p" >/dev/null 2>&1 & po=$!; echo "$po" >> "$groups"
    # one in this shell's own process group, as the caller's own Bash command would be
    python3 -c 'import time; time.sleep(300)' "$scr/$wj/scratchpad/self" >/dev/null 2>&1 & ps_self=$!; echo "$ps_self" >> "$groups"
    # each fixture up with its child, the browser's launcher gone and its child left behind
    wait_until 10 eval '[ "$(grp "$pa")$(grp "$pb")$(grp "$pc")$(grp "$pj")" = 2222 ] && gone "$po" && [ "$(grp "$po")" = 1 ]'
    orphan=$(ps -axo pid=,pgid=,command= | awk -v g="$po" '$2 == g && /tmp1\/p/ {print $1}')
    # a worker that ran /clear: a transcript with no spawn prompt, seen only by the prompt hook
    printf '{"session_id":"%s","transcript_path":"/nonexistent","prompt":"hi"}' "$wc" | SUPERSET_TERMINAL_ID=term-c $J hook prompt
    grep -qx "$wc" handoffs/.jarvis/sessions/term-c; check "the prompt hook records each terminal's session" $?
    # an older brief from term-c2, whose id starts with term-c's
    sed 's/^# lc/# l0/; s/term-c$/term-c2/' handoffs/briefs/lc.md > handoffs/briefs/l0.md

    out=$($J leftovers)
    printf '%s' "$out" | grep -q 'briefs/la.md (worker terminal closed)' && printf '%s' "$out" | grep -q 'briefs/lb.md' \
      && printf '%s' "$out" | grep -q 'briefs/lc.md'; check "leftovers finds each worker's processes, /clear'd one included" $?
    ! printf '%s' "$out" | grep -q 'briefs/l0.md'; check "…never under a brief whose terminal id only starts the same" $?
    printf '%s' "$out" | grep -q "pid $orphan .*orphaned"; check "…marks the one adopted by PID 1 as orphaned" $?
    printf '%s' "$out" | grep -q "pid $pa .*+1 child"; check "…counts a parent's child processes with it" $?
    printf '%s' "$out" | grep -q '<scratch>/scratchpad/lab'; check "…and shortens the scratch path" $?
    ! printf '%s' "$out" | grep -q "pid $pj "; check "a session that isn't a worker's is never listed" $?
    $J status | grep -q 'left running by closed workers'; check "status reports closed workers' leftovers" $?
    ! FAKE_OPEN='term-a term-b term-c' $J status | grep -q 'left running'; check "…but not open workers'" $?

    FAKE_OPEN='term-a' $J leftovers handoffs/briefs/la.md --stop | grep -q 'not stopped'; check "--stop refuses while the worker's terminal is open" $?
    alive "$pa" && alive "$orphan"; check "…and leaves its processes running" $?

    echo la > la.txt
    printf '# la\nstatus: done\nagent: claude claude-opus-5-5\nbrief: handoffs/briefs/la.md\n## Files\n- la.txt — created\n## Processes left running\nnone\n' > handoffs/hla.md
    out=$($J merge handoffs/hla.md --no-push); printf '%s' "$out" | grep -q 'closed term-a'; check "merge closes the worker" $?
    printf '%s' "$out" | grep -q 'stopped 3 process(es)'; check "…then stops what it left: the parent, its child and the orphan" $?
    wait_until 5 gone "$pa" "$orphan"; ! alive "$pa" && ! alive "$orphan" && [ -z "$(ps -axo pgid= | awk -v g="$pa" '$1 == g')" ]; check "…all of them gone" $?
    alive "$pb" && alive "$pc" && alive "$pj"; check "another worker's processes, and a non-worker session's, are untouched" $?

    echo lb > lb.txt
    printf '# lb\nstatus: done\nagent: claude claude-opus-5-5\nbrief: handoffs/briefs/lb.md\n## Files\n- lb.txt — created\n## Processes left running\n- %s — dev server the user is clicking through\n' "$pb" > handoffs/hlb.md
    out=$($J merge handoffs/hlb.md --no-push); printf '%s' "$out" | grep -q "kept $pb"; check "merge keeps what the handoff declares under Processes left running" $?
    alive "$pb"; check "…and it keeps running" $?
    ! $J status | grep -q 'briefs/lb.md'; check "status doesn't nag about a declared process" $?
    $J leftovers handoffs/briefs/lb.md --stop >/dev/null; alive "$pb"; check "--stop honours the declaration too" $?
    $J leftovers handoffs/briefs/lb.md --stop --force | grep -q 'stopped 2'; check "--stop --force ends it" $?
    wait_until 5 gone "$pb"; ! alive "$pb"; check "…and it's gone" $?

    $J leftovers handoffs/briefs/lc.md --stop | grep -q 'stopped 2'; check "a /clear'd worker's leftovers stop by the hook's record" $?
    $J leftovers --force >/dev/null 2>&1; [ $? = 1 ]; check "--force needs a brief" $?

    out=$(CLAUDE_CODE_SESSION_ID=$wj $J leftovers --mine)
    printf '%s' "$out" | grep -q "pid $pj "; check "--mine lists this session's processes" $?
    ! printf '%s' "$out" | grep -q "pid $ps_self "; check "…but never the caller's own process group" $?
    CLAUDE_CODE_SESSION_ID=$wj $J leftovers --mine --stop >/dev/null; wait_until 5 gone "$pj"; ! alive "$pj" && alive "$ps_self"; check "--mine --stop stops them, not the caller" $?
    env -u CLAUDE_CODE_SESSION_ID $J leftovers --mine >/dev/null 2>&1; [ $? = 1 ]; check "--mine without a Claude session refuses" $?
    [ "$($J leftovers)" = "nothing left running by any worker" ]; check "nothing left afterwards" $?

    echo "bin/jarvis lifecycle (run registry, verified close; real processes as agents)"
    echo 'JARVIS_STOP_GRACE=1' >> handoffs/jarvis.conf
    mkdir -p "$CLAUDE_CONFIG_DIR/sessions"; cwd=$(pwd -P); runs=handoffs/.jarvis/runs
    nb() { printf '# %s\nworker: claude\nmodel: claude-opus-5-5\neffort: high\n\n## Goal\nx\n' "$1" > "handoffs/briefs/$1.md"; }
    tid() { sed -n 's/^started:.*terminal: //p' "handoffs/briefs/$1.md"; }
    hof() { echo "$1" > "$1.txt"; printf '# %s\nstatus: done\nagent: claude claude-opus-5-5\nbrief: handoffs/briefs/%s.md\n## Files\n- %s.txt — created\n## Processes left running\nnone\n' "$1" "$1" "$1" > "handoffs/h$1.md"; }
    # a stand-in for a worker's claude: a real process, its session record (as Claude Code
    # writes them) and a transcript that opens with the spawn prompt for brief $1
    agent() { # $1 = brief name ("" = not a worker), $2 = session id, [$3 = procStart to record], [$4 = status] → its pid
      sleep 300 >/dev/null 2>&1 & p=$!; echo "$p" >> "$groups"
      st=${3:-$(TZ=UTC LC_ALL=C ps -o lstart= -p "$p" | tr -s ' ' | sed 's/ $//')}
      printf '{"pid":%s,"sessionId":"%s","cwd":"%s","procStart":"%s","status":"%s"}\n' "$p" "$2" "$cwd" "$st" "${4:-idle}" > "$CLAUDE_CONFIG_DIR/sessions/$p.json"
      if [ -n "$1" ]; then printf '{"type":"user","message":{"role":"user","content":"You are a Jarvis worker. Read AGENTS.md, then do the task in handoffs/briefs/%s.md. Put every question in one first handoff."}}\n' "$1"
      else echo '{"type":"user","message":{"role":"user","content":"hi"}}'; fi > "$CLAUDE_CONFIG_DIR/projects/$proj/$2.jsonl"
      echo "$p"
    }

    nb r1; $J spawn handoffs/briefs/r1.md --force >/dev/null 2>&1; r1=$(tid r1)
    [ -n "$r1" ] && sed -n 5p handoffs/briefs/r1.md | grep -q "^started: .* · terminal: $r1\$"; check "spawn adds a started: line after the header when the brief has none" $?
    grep -qx 'brief: handoffs/briefs/r1.md' "$runs/$r1" && grep -qx 'state: running' "$runs/$r1" && grep -qx 'agent: claude' "$runs/$r1"; check "…and writes the run registry" $?
    sed -i.bak '/^started:/d' handoffs/briefs/r1.md && sed -i.bak '/r1\.md/d' handoffs/OPEN.md && rm -f handoffs/briefs/r1.md.bak handoffs/OPEN.md.bak
    hof r1; out=$($J merge handoffs/hr1.md --no-push)
    printf '%s' "$out" | grep -q "closed $r1" && grep -q "terminals close --workspace ws --terminal $r1\$" "$FAKE_LOG"; check "merge closes the worker through the registry alone" $?
    grep -qx 'state: merged' "$runs/$r1" && grep -q '^outcome: closed' "$runs/$r1"; check "…and marks the run merged" $?

    nb r2; awk '{print} /^## Running workers/ {print "- 2026-10-19 10:00 · claude/claude-opus-5-5 high · term term-L2 · handoffs/briefs/r2.md"}' handoffs/OPEN.md > "$tmp/o" && cat "$tmp/o" > handoffs/OPEN.md
    hof r2; $J merge handoffs/hr2.md --no-push | grep -q 'closed term-L2'; check "a brief from before the registry closes through its OPEN.md line" $?
    grep -qx 'state: merged' "$runs/term-L2"; check "…and gets a run record" $?
    nb r0; hof r0; $J merge handoffs/hr0.md --no-push | grep -q 'no worker terminal recorded for handoffs/briefs/r0.md'; check "merge says so when no terminal is recorded" $?

    nb r3; $J spawn handoffs/briefs/r3.md --force >/dev/null 2>&1; r3=$(tid r3)
    hof r3; out=$(FAKE_CLOSE_FAIL=1 $J merge handoffs/hr3.md --no-push)
    printf '%s' "$out" | grep -q "close FAILED for $r3: Error: terminal $r3 not found"; check "a failed close is on the merge line, with the host's error" $?
    grep -q '^outcome: close FAILED' "$runs/$r3" && grep -q "close run=$r3 .*result=FAILED" handoffs/.jarvis/audit.log; check "…and kept in the run record and the audit log" $?

    nb r4; $J spawn handoffs/briefs/r4.md --force >/dev/null 2>&1; r4=$(tid r4)
    p4=$(agent r4 "$(uuid)" "" busy); pn=$(agent "" "$(uuid)" "" busy); pw=$(agent r4 "$(uuid)" "Thu Jan 1 00:00:00 2026" busy)
    [ "$($J sessions | grep -c '^  [0-9][0-9]* *busy ')" = 2 ]; check "jarvis sessions counts live Claude processes here, a stale session record left out" $?
    hof r4; out=$($J merge handoffs/hr4.md --no-push)
    printf '%s' "$out" | grep -q "worker pid $p4 didn't exit on close: stopped (TERM)"; check "merge stops a worker agent the close left running" $?
    wait_until 5 gone "$p4"; ! alive "$p4"; check "…and it's gone" $?
    grep -q "signal run=$r4 brief=handoffs/briefs/r4.md pid=$p4 procstart=.* result=TERM sent" handoffs/.jarvis/audit.log; check "…with an audit line" $?
    alive "$pw" && ! grep -q "pid=$pw " handoffs/.jarvis/audit.log; check "a PID whose start time doesn't match the session record is never signalled" $?
    alive "$pn" && ! grep -q "pid=$pn " handoffs/.jarvis/audit.log; check "a non-worker session in the same checkout is never signalled" $?

    echo 'JARVIS_REAP=0' >> handoffs/jarvis.conf
    nb r5; $J spawn handoffs/briefs/r5.md --force >/dev/null 2>&1; p5=$(agent r5 "$(uuid)")
    hof r5; out=$($J merge handoffs/hr5.md --no-push)
    printf '%s' "$out" | grep -q "worker pid $p5 didn't exit on close: still running (JARVIS_REAP=0; stop it: kill $p5)" && alive "$p5"; check "JARVIS_REAP=0 names a surviving agent and leaves it" $?
    sed -i.bak '/^JARVIS_REAP=0$/d' handoffs/jarvis.conf && rm -f handoffs/jarvis.conf.bak

    nb r6; $J spawn handoffs/briefs/r6.md --force >/dev/null 2>&1; r6a=$(tid r6)
    $J spawn handoffs/briefs/r6.md --force 2>&1 | grep -q "already had a running worker ($r6a); merge closes every worker of this brief"; check "respawning a brief warns" $?
    r6b=$(tid r6); hof r6; out=$($J merge handoffs/hr6.md --no-push)
    [ "$r6a" != "$r6b" ] && printf '%s' "$out" | grep -q "closed $r6a" && printf '%s' "$out" | grep -q "closed $r6b"; check "…and merge closes both runs" $?

    nb r7; $J spawn handoffs/briefs/r7.md --force >/dev/null 2>&1; r7=$(tid r7); touch "handoffs/.jarvis/screen-$r7"
    $J close "$r7" | grep -q "closed $r7 · dropped it" && grep -qx 'state: closed' "$runs/$r7" && ! grep -q 'r7\.md' handoffs/OPEN.md; check "jarvis close closes the run and marks it closed" $?
    [ ! -e "handoffs/.jarvis/screen-$r7" ]; check "…and removes its screen-<id> record" $?
    $J close term-zz >/dev/null && grep -q 'terminal term-zz$' "$FAKE_LOG" && grep -qx 'state: closed' "$runs/term-zz"; check "…a terminal with no record too" $?
    $J close jarvis-t >/dev/null 2>&1; [ $? = 1 ]; check "…but never Jarvis's own" $?
    kill "$pn" "$pw" "$p5" 2>/dev/null

    echo "bin/jarvis doctor (census, dry run, --apply; real processes as agents)"
    rm -rf "$runs" handoffs/.jarvis/audit.log; rm -f "$CLAUDE_CONFIG_DIR"/sessions/*.json
    export JARVIS_LOCK_DIR="$tmp/locks"
    lb() { printf '# %s\nworker: claude\nmodel: claude-opus-5-5\neffort: high\nstarted: 2026-10-19 10:00 · terminal: %s\n\n## Goal\nx\n' "$1" "$2" > "handoffs/briefs/$1.md"; }
    mh() { printf '# %s\nstatus: done\nbrief: handoffs/briefs/%s.md\n## Files\n- x\n' "$1" "$1" > "handoffs/merged/h$1.md"; }
    merged() { run_f="$runs/$1"; sed 's/^state: running$/state: merged/' "$run_f" > "$tmp/r" && { cat "$tmp/r"; echo "ended: ${2:-$(date +%s)}"; } > "$run_f"; } # $2 = ended
    ago=$(( $(date +%s) - 7200 ))
    commit_ago() { git add "$1" && GIT_COMMITTER_DATE="$ago +0000" git commit -q -m "$1" -- "$1"; } # $1 = a merged handoff, added 2 h ago
    js=$(uuid); pjv=$(agent "" "$js"); printf '{"session_id":"%s"}\n' "$js" > handoffs/.jarvis/session.json
    nb d1; $J spawn handoffs/briefs/d1.md --force >/dev/null 2>&1; d1=$(tid d1); pd1=$(agent d1 "$(uuid)")           # running
    nb d2; $J spawn handoffs/briefs/d2.md --force >/dev/null 2>&1; d2=$(tid d2); pd2=$(agent d2 "$(uuid)"); merged "$d2" # finished, terminal open
    nb d3; $J spawn handoffs/briefs/d3.md --force >/dev/null 2>&1; d3=$(tid d3); pd3=$(agent d3 "$(uuid)"); merged "$d3" # finished, terminal gone
    lb d4 term-d4; mh d4; pd4=$(agent d4 "$(uuid)")                                                                   # legacy finished, terminal gone
    lb d5 term-d5; mh d5                                                                                               # legacy finished terminal, open
    nb d6; $J spawn handoffs/briefs/d6.md --force >/dev/null 2>&1; d6=$(tid d6); pd6=$(agent d6 "$(uuid)" "" busy); merged "$d6" # finished but busy
    nb d7; $J spawn handoffs/briefs/d7.md --force >/dev/null 2>&1; d7=$(tid d7)                                       # lost
    pnw=$(agent "" "$(uuid)")                                                                                          # not a worker
    # sessions resumed (claude --resume) after their brief finished: legacy, merged 2 h ago (commit, then mtime), and a registry run ended 2 h ago
    lb d8 term-d8; mh d8; commit_ago handoffs/merged/hd8.md >/dev/null; pd8=$(agent d8 "$(uuid)")
    lb d12 term-d12; mh d12; touch -t "$(date -r "$ago" +%Y%m%d%H%M.%S 2>/dev/null || date -d "@$ago" +%Y%m%d%H%M.%S)" handoffs/merged/hd12.md; pd12=$(agent d12 "$(uuid)")
    nb d9; $J spawn handoffs/briefs/d9.md --force >/dev/null 2>&1; d9=$(tid d9); merged "$d9" "$ago"; pd9=$(agent d9 "$(uuid)")
    export FAKE_OPEN="jarvis-t $d1 $d2 term-d5 $d6 term-u"
    sum() { find handoffs -type f -exec cksum {} + | sort; }
    before=$(sum); : > "$FAKE_LOG"
    out=$($J doctor); echo "$out" > "$tmp/doctor.out"
    printf '%s' "$out" | grep -q "pid $pjv .* · Jarvis\$"; check "doctor: Jarvis's process" $?
    printf '%s' "$out" | grep -q "pid $pd1 .* worker, running · d1 · run $d1 (running)"; check "doctor: a running worker" $?
    printf '%s' "$out" | grep -q "pid $pd2 .* worker, FINISHED · d2 · run $d2 (merged)" \
      && printf '%s' "$out" | grep -q "pid $pd3 .* worker, FINISHED · d3"; check "doctor: finished workers, from the registry" $?
    printf '%s' "$out" | grep -q "pid $pd4 .* worker, FINISHED · d4 · no run record, handoff merged"; check "doctor: a finished worker from before the registry" $?
    printf '%s' "$out" | grep -q "pid $pd6 .* busy .* worker, FINISHED · d6 .* busy: left alone"; check "doctor: a busy finished worker is left alone" $?
    printf '%s' "$out" | grep -q "pid $pnw .* not a worker"; check "doctor: a session that isn't a worker's" $?
    printf '%s' "$out" | grep -q "^  $d2 · FINISHED but open · d2 · merged" \
      && printf '%s' "$out" | grep -q "^  term-d5 · FINISHED but open · d5 · no run record"; check "doctor: finished terminals still open, registry and legacy" $?
    printf '%s' "$out" | grep -q '^  term-u · unknown (left alone) · "shell-term-u"'; check "doctor: an unknown terminal, with its title" $?
    printf '%s' "$out" | grep -q "^  run $d7 · lost"; check "doctor: a lost run" $?
    printf '%s' "$out" | grep -q "pid $pd8 .* resumed after its brief finished (left alone) · d8\$" \
      && printf '%s' "$out" | grep -q "pid $pd12 .* resumed after its brief finished (left alone) · d12\$"; check "doctor: a session resumed after its legacy brief was merged (commit time, else mtime)" $?
    printf '%s' "$out" | grep -q "pid $pd9 .* resumed after its brief finished (left alone) · d9\$"; check "doctor: a session resumed after its run ended" $?
    [ "$before" = "$(sum)" ] && ! grep -q 'terminals close' "$FAKE_LOG" \
      && alive "$pd1" && alive "$pd2" && alive "$pd3" && alive "$pd4" && alive "$pd6" && alive "$pnw" && alive "$pjv" && alive "$pd8" && alive "$pd9" && alive "$pd12"; check "doctor without --apply changes nothing: handoffs/ identical, no close, every process alive" $?
    q="doctor: 4 finished workers still running · 3 finished terminals open · 1 lost run — handoffs/bin/jarvis doctor"
    [ "$($J doctor --quiet)" = "$q" ]; check "doctor --quiet is one line, resumed sessions not counted" $?
    $J status | grep -qxF "$q" && $J start | grep -qxF "$q"; check "status and start print it" $?
    $J lock docker -- sleep 30 & lk=$!; echo "$lk" >> "$groups"
    for _ in 1 2 3 4 5 6 7 8 9 10; do ls "$JARVIS_LOCK_DIR"/docker.slot* >/dev/null 2>&1 && break; sleep 0.3; done; sleep 0.3
    $J doctor | grep -A1 '^  docker · machine' | grep -q "held  pid [0-9]* .* sleep 30\$"; check "doctor shows a machine-wide lease that's held" $?
    kill "$lk" 2>/dev/null; wait "$lk" 2>/dev/null

    : > "$FAKE_LOG"; out=$($J doctor --apply); echo "$out" >> "$tmp/doctor.out"
    grep -q "terminals close --workspace ws --terminal $d2\$" "$FAKE_LOG" && grep -q 'terminal term-d5$' "$FAKE_LOG"; check "--apply closes the finished terminals, registry and legacy" $?
    [ "$(grep -c 'terminals close' "$FAKE_LOG")" = 2 ]; check "…and no other terminal: running, busy, unknown and Jarvis's stay open" $?
    wait_until 5 gone "$pd2" "$pd3" "$pd4"; ! alive "$pd2" && ! alive "$pd3" && ! alive "$pd4"; check "--apply stops the finished workers' agents (registry and legacy)" $?
    alive "$pd1" && alive "$pd6" && alive "$pnw" && alive "$pjv"; check "…and leaves running, busy, non-worker and Jarvis alone" $?
    alive "$pd8" && alive "$pd9" && alive "$pd12" && ! grep -qE "pid=($pd8|$pd9|$pd12) " handoffs/.jarvis/audit.log; check "…and every resumed session" $?
    grep -qx 'state: lost' "$runs/$d7" && grep -qx 'state: merged' "$runs/term-d5" && grep -qx 'state: running' "$runs/$d1"; check "--apply marks the lost run, records the legacy close" $?
    [ "$(grep -vc ' cap-force ' handoffs/.jarvis/audit.log)" = 6 ] \
      && grep -q "close run=$d2 .*result=ok" handoffs/.jarvis/audit.log && grep -q "signal run=$d2 .*pid=$pd2 .*TERM sent" handoffs/.jarvis/audit.log \
      && grep -q "close run=term-d5 .*result=ok" handoffs/.jarvis/audit.log && grep -q "signal run=$d3 .*pid=$pd3 .*TERM sent" handoffs/.jarvis/audit.log \
      && grep -q "signal run=term-d4 brief=handoffs/briefs/d4.md pid=$pd4 .*TERM sent" handoffs/.jarvis/audit.log \
      && grep -q "lost run=$d7 .*result=marked lost" handoffs/.jarvis/audit.log; check "…one audit line per action" $?
    [ "$(printf '%s\n' "$out" | grep -c '^doctor: ')" -ge 5 ] && printf '%s' "$out" | grep -q "^doctor: left $d6 open: its agent is busy"; check "…and a printed line for each" $?
    kill "$pd6" 2>/dev/null; export FAKE_OPEN="jarvis-t $d1 term-u"; wait_until 5 gone "$pd6"
    [ -z "$($J doctor --quiet)" ] && ! $J status | grep -q '^doctor:' && ! $J start | grep -q '^doctor:'; check "clean: --quiet, status and start say nothing" $?
    out=$( . handoffs/bin/lib/doctor.sh; HOST=fakeh BIN=handoffs/bin; for f in jarvis_terminal doc_procs doc_terms doc_lost doc_verify; do eval "$f() { :; }"; done
      host() { return 1; }; doc_headless() { echo "hl-1 orphaned - -"; }; cmd_doctor --quiet; cmd_doctor 2>/dev/null )
    printf '%s\n' "$out" | grep -qx 'doctor: 1 headless run to look at — handoffs/bin/jarvis doctor'; check "doctor --quiet with only a headless run to name" $?
    printf '%s\n' "$out" | grep -qF "the host can't be asked (fakeh): terminals"; check "doctor names the host it can't ask" $?
    # Jarvis with no prompt-hook record: the Claude process above `jarvis doctor` in Jarvis's terminal
    sh -c 'echo $PPID' > "$tmp/me"; me=$(cat "$tmp/me")
    printf '{"pid":%s,"sessionId":"%s","cwd":"%s","procStart":"%s","status":"busy"}\n' "$me" "$(uuid)" "$cwd" \
      "$(TZ=UTC LC_ALL=C ps -o lstart= -p "$me" | tr -s ' ' | sed 's/ $//')" > "$CLAUDE_CONFIG_DIR/sessions/$me.json"
    $J doctor | grep -q "pid $me .* · Jarvis\$" && SUPERSET_TERMINAL_ID=term-x $J doctor | grep -q "pid $me .* · not a worker"; check "doctor knows Jarvis as the Claude above it in Jarvis's terminal, and only there" $?
    rm -f "$CLAUDE_CONFIG_DIR/sessions/$me.json"
    # a finished terminal whose session was resumed after the brief finished may be where it runs now: left open
    nb d10; $J spawn handoffs/briefs/d10.md --force >/dev/null 2>&1; d10=$(tid d10); merged "$d10" "$ago"; pd10=$(agent d10 "$(uuid)")
    lb d11 term-d11; mh d11; commit_ago handoffs/merged/hd11.md >/dev/null; pd11=$(agent d11 "$(uuid)")
    export FAKE_OPEN="jarvis-t $d1 term-u $d10 term-d11"; out=$($J doctor)
    printf '%s' "$out" | grep -q "^  $d10 · FINISHED but open · d10 · merged · a session resumed there after the brief finished (left alone)\$" \
      && printf '%s' "$out" | grep -q "^  term-d11 · FINISHED but open · d11 · no run record, handoff merged · a session resumed there after the brief finished (left alone)\$"; check "doctor: a finished terminal with a resumed session, registry and legacy" $?
    [ -z "$($J doctor --quiet)" ]; check "…isn't counted by --quiet" $?
    : > "$FAKE_LOG"; na=$(wc -l < handoffs/.jarvis/audit.log); out=$($J doctor --apply)
    printf '%s' "$out" | grep -qx "doctor: skipped $d10: a session resumed there after the brief finished" \
      && printf '%s' "$out" | grep -qx "doctor: skipped term-d11: a session resumed there after the brief finished"; check "--apply skips a finished terminal with a resumed session, saying so" $?
    ! grep -q 'terminals close' "$FAKE_LOG" && [ "$(wc -l < handoffs/.jarvis/audit.log)" = "$na" ] && [ ! -f "$runs/term-d11" ] && alive "$pd10" && alive "$pd11"; check "…closing nothing, auditing nothing, both sessions alive" $?
    $J close "$d10" | grep -q "closed $d10" && sleep 1 && alive "$pd10" && ! grep -q "pid=$pd10 " handoffs/.jarvis/audit.log; check "stop_run (jarvis close) on an ended run leaves a session resumed after it alone" $?
    # leftovers: what a resumed session runs is its own, never a finished worker's leftover
    s13=$(uuid); nb d13; $J spawn handoffs/briefs/d13.md --force >/dev/null 2>&1; d13=$(tid d13); merged "$d13" "$ago"; pd13=$(agent d13 "$s13"); pg13=$(fixture "$s13")
    s15=$(uuid); lb d15 term-d15; mh d15; commit_ago handoffs/merged/hd15.md >/dev/null; pd15=$(agent d15 "$s15"); pg15=$(fixture "$s15")
    s14=$(uuid); nb d14; $J spawn handoffs/briefs/d14.md --force >/dev/null 2>&1; d14=$(tid d14); pd14=$(agent d14 "$s14"); merged "$d14"; pg14=$(fixture "$s14") # ended after it started
    wait_until 10 eval '[ "$(grp "$pg13")$(grp "$pg15")$(grp "$pg14")" = 222 ]'; out=$($J leftovers)
    ! printf '%s' "$out" | grep -q 'briefs/d13\.md' && ! printf '%s' "$out" | grep -q 'briefs/d15\.md' \
      && ! $J status | grep -qE 'briefs/d1[35]\.md'; check "leftovers and status don't list a resumed session's processes (registry and legacy)" $?
    printf '%s' "$out" | grep -q 'briefs/d14\.md (worker terminal closed)'; check "…but still list a finished worker's that started before the end" $?
    $J leftovers handoffs/briefs/d13.md --stop | grep -qx 'nothing left running by handoffs/briefs/d13.md' \
      && $J leftovers handoffs/briefs/d15.md --stop >/dev/null && alive "$pg13" && alive "$pg15"; check "leftovers --stop leaves them running" $?
    hof d13; out=$($J merge handoffs/hd13.md --no-push)
    ! printf '%s' "$out" | grep -q 'the worker left these running' && sleep 1 && alive "$pg13"; check "…and so does merge's reap" $?
    $J leftovers handoffs/briefs/d14.md --stop | grep -q 'stopped 2' && { wait_until 5 gone "$pg14"; ! alive "$pg14"; }; check "…which still stops the finished worker's" $?
    kill "$pd1" "$pnw" "$pjv" "$pd8" "$pd9" "$pd10" "$pd11" "$pd12" "$pd13" "$pd14" "$pd15" 2>/dev/null
    kill -- "-$pg13" "-$pg15" 2>/dev/null || :
  ) | tee "$tmp/reap.out"
  body_done "$tmp/reap.out" "${PIPESTATUS[0]}"
st_done
exit # inside the group: bash never reads past it
}
