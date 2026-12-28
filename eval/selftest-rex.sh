#!/usr/bin/env bash
# The Rex host, against a fake `rex` binary on PATH in a throwaway repo (offline, never
# touches a running Rex server).
#
#   eval/selftest-rex.sh   (eval/selftest.sh runs it as "rex host (fake rex) (eval/selftest-rex.sh)")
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
  rx="$tmp/rx"; mkdir -p "$rx/bin" "$rx/repo"
  (
    export JARVIS_HOME="$tmp/jh-rex" REX_LOG="$rx/rex.log" REX_BLOCKS="$rx/blocks.txt" REX_SCREENS="$rx/screens"
    mkdir -p "$REX_SCREENS"
    printf 'block:11111111-1111-1111-1111-111111111111\tjarvis\n' > "$REX_BLOCKS"
    printf 'line1\nline2\nline3\nline4\n\n' > "$REX_SCREENS/block:22222222-2222-2222-2222-222222222222"
    printf 'jarvis ready\n' > "$REX_SCREENS/block:11111111-1111-1111-1111-111111111111"
    cat > "$rx/bin/rex" <<'EOF'
#!/bin/sh
printf 'rex %s\n' "$*" >> "$REX_LOG"
case "$1 $2" in
  "window new")
    shift 2
    lbl=""
    while [ $# -gt 0 ]; do
      case "$1" in
        -s|-c|--shell|--env) shift 2 ;;
        --focus=*|--keep-open|--json|--interactive) shift ;;
        --) shift; break ;;
        -*) shift ;;
        *) [ -z "$lbl" ] && lbl=$1; shift ;;
      esac
    done
    n=$(( $(cat "$REX_LOG.n" 2>/dev/null || echo 1) + 1 ))
    echo "$n" > "$REX_LOG.n"
    bid="block:${n}${n}${n}${n}${n}${n}${n}${n}-${n}${n}${n}${n}-${n}${n}${n}${n}-${n}${n}${n}${n}-${n}${n}${n}${n}${n}${n}${n}${n}${n}${n}${n}${n}"
    printf '%s\t%s\n' "$bid" "${lbl:-tab}" >> "$REX_BLOCKS"
    printf '{"window_id":"window:w%s","block_ids":["%s"],"revision":%s}\n' "$n" "$bid" "$n"
    ;;
  "block rename")
    b=$3; l=$4
    awk -F'\t' -v b="$b" -v l="$l" 'BEGIN{OFS="\t"} $1==b{$2=l} {print}' "$REX_BLOCKS" > "$REX_BLOCKS.tmp" && mv "$REX_BLOCKS.tmp" "$REX_BLOCKS"
    ;;
  "block ls")
    printf '{"blocks":['
    first=1
    while IFS="$(printf '\t')" read -r b l; do
      [ -n "$b" ] || continue
      [ $first = 1 ] || printf ','
      first=0
      printf '{"block_id":"%s","label":"%s","creator_name":"com.superlogical.terminal"}' "$b" "$l"
    done < "$REX_BLOCKS"
    [ $first = 1 ] || printf ','
    printf '{"block_id":"block:99999999-9999-9999-9999-999999999999","label":"fs","creator_name":"com.superlogical.fs"}'
    printf ']}\n'
    ;;
  "block close")
    b=$3
    awk -F'\t' -v b="$b" '$1!=b' "$REX_BLOCKS" > "$REX_BLOCKS.tmp" && mv "$REX_BLOCKS.tmp" "$REX_BLOCKS"
    ;;
  "capture "*)
    b=""
    shift
    while [ $# -gt 0 ]; do
      case "$1" in -b|--block) b=$2; shift 2 ;; *) shift ;; esac
    done
    [ -f "$REX_SCREENS/$b" ] && cat "$REX_SCREENS/$b" || echo ""
    ;;
  "send "*)
    # REX_SEND_FAIL_AT=<n>: the n-th text send from here on fails, as a busy block's would
    if [ -n "${REX_SEND_FAIL_AT:-}" ]; then
      c=$(( $(cat "$REX_LOG.sends" 2>/dev/null || echo 0) + 1 )); echo "$c" > "$REX_LOG.sends"
      [ "$c" = "$REX_SEND_FAIL_AT" ] && { echo "rex: block busy" >&2; exit 1; }
    fi
    b=""; shift
    while [ $# -gt 0 ]; do
      case "$1" in -b|--block) b=$2; shift 2 ;; --) shift; break ;; -*) shift ;; *) break ;; esac
    done
    [ -n "$b" ] && printf '%s\n' "$*" >> "$REX_SCREENS/$b"
    ;;
  "send-key "*)
    [ -z "${REX_KEY_FAIL:-}" ] || { echo "rex: block busy" >&2; exit 1; }   # a key press that fails
    b=""; shift
    while [ $# -gt 0 ]; do
      case "$1" in -b|--block) b=$2; shift 2 ;; -*) shift ;; *) break ;; esac
    done
    [ -n "$b" ] && printf '<key:%s>\n' "$*" >> "$REX_SCREENS/$b"
    ;;
esac
EOF
    chmod +x "$rx/bin/rex"
    cd "$rx/repo" || exit 1
    git init -q && git commit -q --allow-empty -m init
    cp -R "$tpl/handoffs" . && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    rm -f handoffs/bin/jev.sh
    printf '%s\n' 'JARVIS_PUSH=0' 'JARVIS_BATCH_SEC=0' 'JARVIS_SEND_CHECK_SEC=0' >> handoffs/jarvis.conf
    printf '# r\nworker: claude\nmodel: claude-haiku-5-5\neffort: low\nstarted: <x>\n' > handoffs/briefs/2026-10-20-1200-rw.md
    git add -A && git commit -q -m setup
    R() { env -u SUPERSET_WORKSPACE_ID -u SUPERSET_TERMINAL_ID -u ULTRON_SESSION_ID -u TMUX -u TMUX_PANE \
      PATH="$rx/bin:$PATH" REX_BLOCK="block:11111111-1111-1111-1111-111111111111" handoffs/bin/jarvis "$@"; }

    R start >/dev/null && grep -qx 'Jarvis session: 11111111-1111-1111-1111-111111111111' handoffs/OPEN.md
    check "start detects Rex from REX_BLOCK and records the stripped block id" $?

    echo hi > note.txt
    R spawn handoffs/briefs/2026-10-20-1200-rw.md --attach note.txt >/dev/null
    W="22222222-2222-2222-2222-222222222222"
    grep -q "term $W · handoffs/briefs/2026-10-20-1200-rw.md" handoffs/OPEN.md \
      && [ -f "handoffs/.jarvis/runs/$W" ] \
      && grep -q 'rex window new -s block:11111111-1111-1111-1111-111111111111 rw .*--focus=false --keep-open --shell=none --env PATH --json -- sh .*/handoffs/.jarvis/launch/rw.sh' "$REX_LOG" \
      && grep -q "rex block rename block:$W rw" "$REX_LOG"
    check "spawn opens a --focus=false --keep-open Rex tab titled after the brief and records the stripped id" $?

    grep -q 'export JARVIS_RUN="${REX_BLOCK#block:}"' handoffs/.jarvis/launch/rw.sh \
      && grep -q 'note.txt' handoffs/.jarvis/launch/rw.sh \
      && grep -q 'fable without authorization' handoffs/.jarvis/launch/rw.sh
    check "launch script sets JARVIS_RUN from REX_BLOCK, passes --attach and keeps the Fable backstop" $?

    # what a Claude worker may do unasked (JARVIS_WORKER_PERMISSIONS)
    line=$(grep '^claude ' handoffs/.jarvis/launch/rw.sh)
    case "$line" in "claude --disallowedTools 'Bash(git commit *),"*"' --permission-mode auto "*) ! grep -q dangerously handoffs/.jarvis/launch/rw.sh ;; *) false ;; esac \
      && grep -q "work around it: do the rest and name it in your handoff" handoffs/.jarvis/launch/rw.sh
    check "a Claude worker starts in auto mode with Jarvis's git commands denied, and is told to report a refusal" $?
    printf '#!/bin/sh\nfor a; do echo "<$a>"; done\n' > "$rx/bin/claude"; chmod +x "$rx/bin/claude"
    got=$(PATH="$rx/bin:$PATH" JARVIS_MODEL="" JARVIS_EFFORT="" JARVIS_PROMPT="do it" sh -c "$line")
    [ "$(printf '%s\n' "$got" | sed -n '1p;3,$p' | tr '\n' ' ')" = "<--disallowedTools> <--permission-mode> <auto> <do it> " ] \
      && [ "$(printf '%s\n' "$got" | sed -n 2p | tr ',' '\n' | grep -c 'Bash(g[a-z]* [a-z -]* \*)')" = 16 ]
    check "…the rules are one argument, and a flag stands between them and the prompt" $?
    wc_() ( # $1 = agent, then settings: the worker's launch line under them
      a=$1; shift
      . handoffs/bin/lib/defaults.sh; . handoffs/bin/lib/hosts.sh; . handoffs/bin/lib/host-tmux.sh
      for kv; do eval "$kv"; done
      worker_cmd "$a"
    )
    [ "$(wc_ claude JARVIS_WORKER_PERMISSIONS=full)" = "$( . handoffs/bin/lib/defaults.sh; printf '%s' "$JARVIS_AGENT_claude")" ] \
      && wc_ claude JARVIS_WORKER_PERMISSIONS=full | grep -q '^claude --dangerously-skip-permissions '
    check "…full: the built-in line as it was" $?
    [ "$(wc_ claude "JARVIS_AGENT_claude='claude --dangerously-skip-permissions --mine'")" = 'claude --dangerously-skip-permissions --mine' ]
    check "…a launch line of the user's own is run as written" $?
    wc_ claude JARVIS_WORKER_DENY= | grep -q '^claude --permission-mode auto '; check "…no deny list: auto mode alone" $?
    wc_ codex | grep -q '^codex --dangerously-bypass-approvals-and-sandbox ' && wc_ agy | grep -q '^agy --dangerously-skip-permissions '
    check "…codex and agy lines don't change" $?
    cp handoffs/jarvis.conf "$rx/conf.keep"; echo JARVIS_WORKER_PERMISSIONS=ful >> handoffs/jarvis.conf
    n0=$(grep -c '^rex window new' "$REX_LOG")
    out=$(R spawn handoffs/briefs/2026-10-20-1200-rw.md --force 2>&1); rc=$?
    cp "$rx/conf.keep" handoffs/jarvis.conf
    [ $rc != 0 ] && printf '%s' "$out" | grep -q 'JARVIS_WORKER_PERMISSIONS=ful: auto or full' && [ "$(grep -c '^rex window new' "$REX_LOG")" = "$n0" ]
    check "…a value that is neither is refused before anything starts" $?

    out=$(R read "$W" 2)
    [ "$out" = "$(printf 'line3\nline4')" ]; check "read captures the block and honours the line count" $?

    R send "$W" "Answers: 1. yes
2. no" >/dev/null \
      && grep -q "rex send -b block:$W -- Answers: 1. yes 2. no" "$REX_LOG" \
      && grep -q "rex send-key -b block:$W enter" "$REX_LOG"
    check "send flattens newlines, types text and presses Enter" $?

    long=$(i=1; while [ $i -le 30 ]; do printf '%s. item %s answer text long enough to pass a paste threshold\n' $i $i; i=$((i + 1)); done)
    n0=$(wc -l < "$REX_LOG")
    R send "$W" "$long" >/dev/null
    tail -n +$((n0 + 1)) "$REX_LOG" > "$rx/long.log"
    got=$(sed -n "s/^rex send -b block:$W -- //p" "$rx/long.log" | tr -d '\n')
    [ "$got" = "$(printf '%s' "$long" | tr '\n' ' ')" ] \
      && [ "$(grep -c "^rex send -b block:$W -- " "$rx/long.log")" -gt 1 ] \
      && sed -n "s/^rex send -b block:$W -- //p" "$rx/long.log" | awk 'length($0) > 256 {bad = 1} END {exit bad}' \
      && [ "$(tail -n 1 "$rx/long.log")" = "rex send-key -b block:$W enter" ]
    check "send types a long message in ordered pieces of at most 256 bytes that rejoin to the flattened text, Enter last" $?

    # multibyte and no space: cut by bytes, never inside a character, whatever the locale
    wide=$(i=0; while [ $i -lt 300 ]; do printf 'é✓'; i=$((i + 1)); done)
    for loc in en_US.UTF-8 C; do
      n0=$(wc -l < "$REX_LOG")
      LC_ALL=$loc R send "$W" "$wide" >/dev/null || echo "send failed under $loc"
      tail -n +$((n0 + 1)) "$REX_LOG" > "$rx/wide.$loc.log"
    done
    sed -n "s/^rex send -b block:$W -- //p" "$rx/wide.C.log" > "$rx/wide.pieces"
    [ "$(tr -d '\n' < "$rx/wide.pieces")" = "$wide" ] \
      && [ "$(wc -l < "$rx/wide.pieces")" -gt 1 ] \
      && LC_ALL=C awk 'length($0) > 256 {bad = 1} END {exit bad}' "$rx/wide.pieces" \
      && while IFS= read -r p; do printf '%s' "$p" | iconv -f UTF-8 -t UTF-8 >/dev/null 2>&1 || exit 1; done < "$rx/wide.pieces" \
      && cmp -s "$rx/wide.C.log" "$rx/wide.en_US.UTF-8.log" \
      && [ "$(grep -c "^rex send-key -b block:$W enter" "$rx/wide.C.log")" = 1 ] \
      && [ "$(tail -n 1 "$rx/wide.C.log")" = "rex send-key -b block:$W enter" ]
    check "send cuts multibyte text with no spaces into whole characters of at most 256 bytes, the same under LC_ALL=C" $?

    # a piece that fails mid-message: no Enter, nothing sent again, 74 and the text said to sit in the input
    n0=$(wc -l < "$REX_LOG"); rm -f "$REX_LOG.sends"
    err=$(REX_SEND_FAIL_AT=2 R send "$W" "$long" 2>&1 >/dev/null); rc=$?
    tail -n +$((n0 + 1)) "$REX_LOG" > "$rx/fail.log"
    [ "$rc" = 74 ] && [ "$(grep -c "^rex send -b block:$W -- " "$rx/fail.log")" = 2 ] \
      && ! grep -q "^rex send-key " "$rx/fail.log" \
      && printf '%s' "$err" | grep -q 'only 1 of [0-9]* pieces were typed' \
      && printf '%s' "$err" | grep -q "sits unsubmitted in $W's input: look with jarvis read $W before sending again" \
      && ! printf '%s' "$err" | grep -q 'nothing was sent'
    check "a piece that fails mid-message stops the send: exit 74, no Enter, nothing resent, the text said to sit in the input" $?

    # the first piece fails: nothing went in, so it says so with 1
    n0=$(wc -l < "$REX_LOG"); rm -f "$REX_LOG.sends"
    err=$(REX_SEND_FAIL_AT=1 R send "$W" "$long" 2>&1 >/dev/null); rc=$?
    tail -n +$((n0 + 1)) "$REX_LOG" > "$rx/fail1.log"
    [ "$rc" = 1 ] && [ "$(grep -c "^rex send -b block:$W -- " "$rx/fail1.log")" = 1 ] \
      && ! grep -q "^rex send-key " "$rx/fail1.log" && printf '%s' "$err" | grep -q "nothing was sent to $W"
    check "a first piece that fails: exit 1, nothing was sent" $?

    # every piece typed, then the Enter fails: 74 too
    err=$(REX_KEY_FAIL=1 R send "$W" "$long" 2>&1 >/dev/null); rc=$?
    [ "$rc" = 74 ] && printf '%s' "$err" | grep -q "typed but Enter wasn't pressed" \
      && printf '%s' "$err" | grep -q "sits unsubmitted in $W's input"
    check "an Enter that fails after the text: exit 74, the text said to sit in the input" $?

    R send "$W" --keys "a,shift+tab,ctrl+c,enter" >/dev/null \
      && grep -q "rex send -b block:$W -- a" "$REX_LOG" \
      && grep -q "rex send-key -b block:$W shift+tab" "$REX_LOG" \
      && grep -q "rex send-key -b block:$W ctrl+c" "$REX_LOG"
    check "send --keys routes single chars to rex send and named keys to rex send-key" $?

    R watch --start >/dev/null 2>&1 \
      && grep -q 'rex window new -s block:11111111-1111-1111-1111-111111111111 jarvis-watch .*-- sh -c handoffs/bin/jarvis watch' "$REX_LOG"
    check "watch --start launches the watcher in a Rex tab" $?

    doc=$(R doctor 2>/dev/null)
    printf '%s' "$doc" | grep -q '^terminals on rex:' && ! printf '%s' "$doc" | grep -q '99999999'
    check "doctor lists only terminal blocks on rex (filters non-terminal blocks)" $?

    env -u JARVIS_ROLE -u JARVIS_BRIEF -u SUPERSET_TERMINAL_ID -u ULTRON_SESSION_ID \
      REX_BLOCK="block:$W" "$BASH" handoffs/bin/jarvis hook event working
    grep -q "\"kind\":\"working\",\"run\":\"$W\"" handoffs/.jarvis/events/2026-10-20-1200-rw.jsonl
    check "hook event fallback resolves stripped REX_BLOCK via runs/<id>" $?

    ! R close "11111111-1111-1111-1111-111111111111" >/dev/null 2>&1
    check "close refuses to close Jarvis's own Rex block" $?

    printf '# done\nstatus: done\nbrief: handoffs/briefs/2026-10-20-1200-rw.md\nagent: claude\n\n## Files\n- note.txt\n' > handoffs/hr.md
    R merge handoffs/hr.md --no-push >/dev/null 2>&1 \
      && grep -q "rex block close block:$W" "$REX_LOG"
    check "merge closes the worker's Rex block" $?
  ) | tee "$tmp/rex.out"
  n=$(grep -c '^  FAIL' "$tmp/rex.out"); fails=$((fails + n))
st_done
exit # inside the group: bash never reads past it
}
