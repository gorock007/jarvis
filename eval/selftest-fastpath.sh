#!/usr/bin/env bash
# Offline test of the watcher's fast paths (automatic trust, edit and nudge answers) on a
# throwaway checkout and the fake `superset`: each case is one synthetic run and a fake
# screen; no real terminal is read or sent anything.
#
#   eval/selftest-fastpath.sh   (eval/selftest.sh runs it as "bin/jarvis watch fast paths (eval/selftest-fastpath.sh)")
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
    # Fast paths use a separate throwaway checkout and the fake host above. No
    # real terminal is read or sent anything; each case has one synthetic run.
    (
      mkdir -p "$tmp/fastpaths" && cd "$tmp/fastpaths" || exit 1
      git init -q; cp -R "$tpl/handoffs" .
      mkdir -p src config .claude .git/info
      touch src/widget.py src/private.py config/settings.py
      fp_setup() { # agent, May touch, Must not touch
        rm -rf handoffs/.jarvis; rm -f handoffs/fp-handoff.md
        mkdir -p handoffs/.jarvis/runs
        printf 'JARVIS_BATCH_SEC=0\nJARVIS_STALL_MIN=1\nJARVIS_FASTPATH="trust edit nudge"\n' > handoffs/jarvis.conf
        printf '# fast path\nworker: %s\n\n## Scope\n- May touch: %s\n- Must not touch: %s\n' "$1" "$2" "${3:-none}" > handoffs/briefs/fp.md
        printf 'brief: handoffs/briefs/fp.md\nagent: %s\nspawned: %s\nstate: running\n' "$1" "$(date +%s)" > handoffs/.jarvis/runs/fp
        printf '# Open\nJarvis session: jarvis-t\n## Running workers\n- now · %s/model · term fp · handoffs/briefs/fp.md\n' "$1" > handoffs/OPEN.md
        : > "$FAKE_LOG"
      }
      fp_tick() { : > "$FAKE_LOG"; FAKE_SCREEN="$1" $J watch --once >/dev/null; }
      # The live Claude Code 2.1.311 layout (eval/terminals/41-46), at 80 columns.
      fp_rule='────────────────────────────────────────────────────────────────────────────────'
      fp_dash='╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌'
      fp_box() { # header line or '', path row, question, raw rows before the diff, title, option 1 row
        [ -z "$1" ] || printf '%s\n\n' "$1"
        printf '%s\n %s\n %s\n%s\n' "$fp_rule" "${5:-Edit file}" "$2" "$fp_dash"
        [ -z "${4:-}" ] || printf '%s\n' "$4"
        printf ' 1 -old = 1\n 1 +new = 1\n%s\n %s\n%s\n' "$fp_dash" "$3" "${6:- ❯ 1. Yes}"
        printf '   2. Yes, and switch to accept edits (auto-approve file edits and common file\n      commands) for this session (shift+tab)\n   3. No\n\n Esc to cancel · Tab to amend\n'
      }
      fp_edit() { fp_box "⏺ Update($1)" "$1" "Do you want to make this edit to ${2:-${1##*/}}?"; }
      fp_cap() { cat "$here/terminals/$1"-*.txt; }
      # The live Codex 0.157.1 trust screen (eval/terminals/47-48); $1 replaces the folder rows.
      fp_trust() {
        printf '\n  Folder access\n%s\n\n' "${1:-  $(pwd -P)}"
        printf '  Trust this folder? Codex can read, edit, and run files here, subject to your permission\n'
        printf '  settings. Folder settings can run code automatically, even without a model request. Continue\n'
        printf '  only if you trust these files. Your trust decision will be saved.\n\n%s\n  2. Quit\n\n  enter continue · esc quit\n' "${2:-› 1. Trust and continue}"
      }
      fp_woke() { grep -q 'terminal jarvis-t --text .*waiting at a prompt' "$FAKE_LOG" && ! grep -q -- '--keys' "$FAKE_LOG"; }
      fp_approved() { grep -q 'terminal fp --keys enter --json$' "$FAKE_LOG" && ! grep -q 'terminal jarvis-t --text' "$FAKE_LOG" && [ ! -f handoffs/.jarvis/watch.pending ]; }
      fp_age() { touch -t "$(date -r "$1" +%Y%m%d%H%M.%S 2>/dev/null || date -d "@$1" +%Y%m%d%H%M.%S)" handoffs/.jarvis/screen-fp; }
      fp_nudged() { sed -i.bak '/^nudged:/d' handoffs/.jarvis/runs/fp; rm -f handoffs/.jarvis/runs/fp.bak; printf 'nudged: %s\n' "$1" >> handoffs/.jarvis/runs/fp; }

      fp_setup claude '`src/widget.py`, `config/settings.py`'
      fp_tick "$(fp_edit src/widget.py)"
      fp_approved && [ "$(wl)" = 'auto edit 1' ] && grep -q 'auto-edit run=fp brief=handoffs/briefs/fp.md path=src/widget.py key=enter result=sent' handoffs/.jarvis/audit.log
      check "fast edit: in-scope file gets single-edit Yes, both logs, no wake or pending batch" $?
      grep -q 'terminal fp --max-lines 15' "$FAKE_LOG" && grep -q 'terminal fp --max-lines 80' "$FAKE_LOG"
      check "fast edit: detection reads 15 lines, the edit attempt re-reads enough for the header above a full diff" $?
      fp_tick "$(fp_edit src/widget.py)"
      grep -q 'terminal jarvis-t --text .*waiting at a prompt (the automatic answer did not take)' "$FAKE_LOG" && ! grep -q -- '--keys' "$FAKE_LOG" \
        && [ "$(wl)" = 'woke prompt 1' ]; check "fast edit: the same prompt one tick after the answer wakes Jarvis, never re-sent" $?
      fp_tick "$(fp_edit src/widget.py)"; ! grep -q 'terminals send' "$FAKE_LOG"; check "fast edit: …and only once" $?

      fp_setup claude '`src/`'
      echo 'JARVIS_BATCH_SEC=600' >> handoffs/jarvis.conf
      fp_tick "$(fp_edit src/new.py)"; fp_approved; check "fast edit: a new file inside a listed directory is approved immediately, outside batching" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_box '⏺ Write(src/new.py)' src/new.py 'Do you want to create new.py?' '' 'Create file')"
      fp_approved; check "fast edit: recognizes a Write header on a Create-file dialog" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_box '' src/new.py 'Do you want to make this edit to new.py?')"
      fp_approved; check "fast edit: a dialog whose header scrolled off (under 15 rows) uses the row under its title" $?
      fp_rows=$(i=2; while [ $i -le 21 ]; do printf ' %s  ctx = %s\n' $i $i; i=$((i + 1)); done)
      fp_setup claude '`src/`'; fp_tick "$(fp_box '⏺ Update(src/widget.py)' src/widget.py 'Do you want to make this edit to widget.py?' "$fp_rows")"
      fp_approved && grep -q 'path=src/widget.py key=enter' handoffs/.jarvis/audit.log
      check "fast edit: a diff longer than the 15-line tail is still approved (the 80-line re-read finds the header)" $?
      # The 80-line re-read must end with the rows detection saw: a screen that moved between
      # the two reads (a frame, then the dialog) fails closed, waking Jarvis once and never sending keys
      fp_frame=$(fp_edit src/widget.py | sed 's/+new = 1/+newer = 1/')
      fp_setup claude '`src/`'; : > "$FAKE_LOG"; FAKE_SCREEN="$fp_frame" FAKE_SCREEN_80="$(fp_edit src/widget.py)" $J watch --once >/dev/null
      fp_woke && grep -q -- '--max-lines 80' "$FAKE_LOG" && [ "$(wl)" = 'woke prompt 1' ]
      check "fast edit: an 80-line re-read that differs from the 15 lines detection saw wakes Jarvis, no keys" $?
      : > "$FAKE_LOG"; FAKE_SCREEN="$fp_frame" FAKE_SCREEN_80="$(fp_edit src/widget.py)" $J watch --once >/dev/null
      ! grep -q 'terminal jarvis-t --text' "$FAKE_LOG" && ! grep -q -- '--keys' "$FAKE_LOG" && [ "$(wl)" = 'woke prompt 1' ]
      check "fast edit: …and the next tick on the same screens neither wakes again nor sends keys" $?
      fp_setup claude '`src/`'; : > "$FAKE_LOG"; FAKE_SCREEN="$(fp_edit src/widget.py)"$'\n   \n   \n   ' $J watch --once >/dev/null
      fp_approved; check "fast edit: a dialog followed by blank rows (so under 15 rows are left after trimming) is still approved" $?
      # Detection scans the last 15 lines only: a prompt or limit phrase 40 lines up
      # (scrolled-off output, docs a worker read) neither wakes Jarvis nor sends keys
      fp_scroll() { printf '%s\n' "$1"; i=1; while [ $i -le 38 ]; do printf '  test_%s ... ok\n' $i; i=$((i + 1)); done; printf 'Working… esc to interrupt\n'; }
      for a in claude codex; do
        for ph in 'Do you want to proceed?' 'Claude usage limit reached'; do
          fp_setup "$a" '`src/`'; fp_tick "$(fp_scroll "$ph")"
          ! grep -q 'terminal jarvis-t --text' "$FAKE_LOG" && ! grep -q -- '--keys' "$FAKE_LOG" && [ ! -f handoffs/.jarvis/watch.pending ] \
            && ! grep -q -- '--max-lines 80' "$FAKE_LOG"
          check "fast paths on: '$ph' 40 lines up a working $a screen wakes nothing" $?
        done
      done
      # Live captures (eval/terminals/41-48): Claude Code 2.1.311 and Codex 0.157.1.
      for c in 41 43 44 46 49; do
        fp_setup claude '`src/`'; fp_tick "$(fp_cap $c)"
        case $c in 43) f=helpers ;; 49) f=long ;; *) f=widget ;; esac
        fp_approved && grep -q "path=src/$f.py key=enter" handoffs/.jarvis/audit.log
        check "fast edit: live capture $c is approved for the file it names" $?
      done
      fp_setup claude '`src/widget.py`'; fp_tick "$(fp_cap 43)"; fp_woke; check "fast edit: live Create capture for an unlisted file wakes Jarvis" $?
      fp_setup claude '`src/`' '`src/widget.py`'; fp_tick "$(fp_cap 41)"; fp_woke; check "fast edit: live Edit capture of an excluded file wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_cap 42)"; fp_woke; check "fast edit: live capture with a shortened …path wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_cap 45)"; fp_woke; check "fast edit: live Bash command capture wakes Jarvis" $?
      # Claude Code's own folder trust (eval/terminals/50): never answered, even for the checkout itself.
      for a in claude codex; do
        fp_setup "$a" '`src/`'; fp_tick "$(fp_cap 50)"; fp_woke; check "fast trust: live Claude folder-trust capture wakes Jarvis ($a)" $?
      done
      fp_setup claude '`src/`'; fp_tick "$(fp_cap 50 | awk -v p=" $(pwd -P)" 'NR == 5 {print p; next} NR == 6 {next} {print}')"
      fp_woke; check "fast trust: Claude folder trust naming the checkout still wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_cap 50 | grep -v 'trust this folder')"
      fp_woke; check "fast trust: Claude folder trust is seen by its question alone" $?
      fp_setup claude '`src/`'
      fp_tick "$(sed 's#config/settings\.py#src/widget.py#; s#settings\.py#widget.py#' "$here/terminals/20-permission-claude-edit-settings-file.txt")"
      fp_woke; check "fast edit: the hand-written boxed layout (fixture 20, retargeted to src/) is no longer accepted" $?
      for agent in codex opencode; do
        fp_setup "$agent" '`src/`'; fp_tick "$(fp_edit src/widget.py)"; fp_woke; check "fast edit: never answers a $agent edit prompt" $?
      done
      fp_setup claude '`handoffs/fp-handoff.md`'
      printf '# phase\nstatus: blocked\nbrief: handoffs/briefs/fp.md\n' > handoffs/fp-handoff.md
      # Learn the handoff before presenting its edit prompt.
      fp_tick working
      fp_tick "$(fp_edit handoffs/fp-handoff.md)"; fp_approved; check "fast edit: explicitly listed, identified handoff from this run is allowed" $?
      fp_setup claude '`src/`'
      FAKE_SEND_FAIL=1 fp_tick "$(fp_edit src/widget.py)"
      grep -q 'terminal jarvis-t --text .*waiting at a prompt' "$FAKE_LOG" && ! grep -q 'auto' handoffs/.jarvis/watch.log \
        && [ ! -f handoffs/.jarvis/audit.log ]; check "fast edit: failed key send falls back to Jarvis without an auto log" $?
      fp_setup claude '`src/`'
      echo '- May touch: `src/`' >> handoffs/briefs/fp.md
      fp_tick "$(fp_edit src/widget.py)"; fp_woke; check "fast edit: ambiguous scope lists fail closed" $?
      # Scope entries written as prose around one backticked path.
      fp_setup claude '`src/`' 'root `handoffs/`, `README.md`'
      fp_tick "$(fp_edit src/widget.py)"; fp_approved; check "fast edit: Must not touch root \`handoffs/\` reads as handoffs/, not a denial" $?
      fp_setup claude '`src/`' 'root handoffs'
      fp_tick "$(fp_edit src/widget.py)"; fp_woke; check "fast edit: an entry with spaces and no backticks fails closed" $?
      fp_setup claude '`src/`' '`src/a.py` or `src/b.py`'
      fp_tick "$(fp_edit src/widget.py)"; fp_woke; check "fast edit: an entry with two backticked paths fails closed" $?
      fp_setup claude '`src/widget.py`, new files in `src/`'
      fp_tick "$(fp_edit src/widget.py)"; fp_approved; check "fast edit: a plain grant still works next to a prose one" $?
      # The checker runs isolated, so modules planted in the checkout never load.
      printf 'open(%s, "w").close()\nraise SystemExit(0)\n' "'$tmp/planted'" > re.py
      fp_setup claude '`src/`'; fp_tick "$(fp_edit src/widget.py)"
      fp_approved && [ ! -e "$tmp/planted" ]; check "fast edit: a planted re.py in the checkout is not imported" $?
      rm -f re.py

      trust=$(fp_trust)
      fp_setup codex '`src/`'; fp_tick "$trust"
      fp_approved && [ "$(wl)" = 'auto trust 1' ] && grep -q 'auto-trust run=fp brief=handoffs/briefs/fp.md path=trust key=enter result=sent' handoffs/.jarvis/audit.log
      check "fast trust: Codex gets Trust and continue, both logs, no Jarvis wake" $?
      fp_tick "$trust"; fp_woke && grep -q 'did not take' "$FAKE_LOG"; check "fast trust: unchanged prompt is not answered twice, it wakes Jarvis" $?
      fp_setup codex '`src/`'; FAKE_SEND_FAIL=1 fp_tick "$trust"
      grep -q 'terminal jarvis-t --text .*waiting at a prompt' "$FAKE_LOG" && [ "$(wl)" = 'woke prompt 1' ] \
        && [ ! -f handoffs/.jarvis/audit.log ]; check "fast trust: failed send wakes Jarvis without logging auto" $?
      for c in 47 48; do
        root=$(pwd -P); cut=$(( ${#root} / 2 ))
        fp_setup codex '`src/`'; fp_tick "$(fp_cap $c | awk -v a="  ${root:0:$cut}" -v b="  ${root:$cut}" 'p == 1 && $0 == "" {p = 2} p == 1 {next} {print} /^  Folder access$/ {print a; print b; p = 1}')"
        fp_approved; check "fast trust: live capture $c, retargeted to this checkout (path wrapped), is approved" $?
        fp_setup codex '`src/`'; fp_tick "$(fp_cap $c)"; fp_woke; check "fast trust: live capture $c for another folder wakes Jarvis" $?
      done
      fp_setup codex '`src/`'; fp_tick "$(fp_trust '' '  1. Trust and continue')"
      fp_woke; check "fast trust: with nothing highlighted it wakes Jarvis" $?
      fp_setup codex '`src/`'; fp_tick "$(printf '%s' "$trust" | sed 's/ Your trust decision will be saved\./ Press 2 to trust./')"
      fp_woke; check "fast trust: changed wording in the paragraph wakes Jarvis" $?
      fp_setup codex '`src/`'; fp_tick 'Trust this folder? › 1. Yes, continue  2. No, quit'
      fp_woke; check "fast trust: the old hand-written Yes, continue / No, quit layout wakes Jarvis" $?
      fp_setup codex '`src/`'; fp_tick "$trust
  output after the menu"
      fp_woke; check "fast trust: text after the options fails closed" $?
      fp_setup codex '`src/`'; fp_tick "Do you want to proceed?
$trust"
      fp_woke; check "fast trust: a second prompt-like line above fails closed" $?
      fp_setup codex '`src/`'; fp_tick "• Ran cat notes.txt
  └ ok
$trust"
      fp_woke; check "fast trust: a trust menu printed after transcript rows fails closed" $?
      fp_setup codex '`src/`'; fp_tick "$trust
$trust"
      fp_woke; check "fast trust: two trust screens fail closed" $?
      for agent in claude opencode; do
        fp_setup "$agent" '`src/`'; fp_tick "$trust"; fp_woke; check "fast trust: never answers $agent folder trust" $?
      done
      fp_setup codex '`src/`'; echo 'JARVIS_FASTPATH="edit nudge"' >> handoffs/jarvis.conf
      fp_tick "$trust"; fp_woke; check "fast paths: removing trust disables just trust" $?
      fp_setup claude '`src/`'; echo 'JARVIS_FASTPATH="trust nudge"' >> handoffs/jarvis.conf
      fp_tick "$(fp_edit src/widget.py)"; fp_woke; check "fast paths: removing edit disables just edit" $?
      ! grep -q -- '--max-lines 80' "$FAKE_LOG"; check "fast paths: with edit off, no 80-line re-read" $?
      fp_setup codex '`src/`'; echo 'JARVIS_FASTPATH=""' >> handoffs/jarvis.conf
      fp_tick "$trust"; fp_woke && grep -q 'terminal fp --max-lines 15' "$FAKE_LOG"; check "fast paths: empty restores prompt wake and the original tail size" $?
      fp_tick frozen; fp_age $(( $(date +%s) - 120 )); fp_tick frozen
      grep -q "terminal jarvis-t --text .*screen hasn't changed" "$FAKE_LOG" && ! grep -q '^nudged:' handoffs/.jarvis/runs/fp; check "fast paths: empty restores immediate stall wake" $?
      fp_setup claude '`src/`'; echo 'JARVIS_FASTPATH="trust edit"' >> handoffs/jarvis.conf
      fp_tick frozen; fp_age $(( $(date +%s) - 120 )); fp_tick frozen
      grep -q "terminal jarvis-t --text .*screen hasn't changed" "$FAKE_LOG" && ! grep -q '^nudged:' handoffs/.jarvis/runs/fp; check "fast paths: removing nudge disables just nudge" $?

      fp_setup codex '`src/`'; fp_tick frozen
      fp_age $(( $(date +%s) - 120 )); fp_tick frozen
      grep -q 'terminal fp --text Finish the phase or write your handoff now.' "$FAKE_LOG" && ! grep -q 'terminal jarvis-t --text' "$FAKE_LOG" \
        && grep -Eq '^nudged: [0-9]+$' handoffs/.jarvis/runs/fp && [ "$(wl)" = 'auto nudge 1' ] \
        && grep -q 'auto-nudge run=fp brief=handoffs/briefs/fp.md prompt=stall key=enter result=sent' handoffs/.jarvis/audit.log \
        && [ ! -f handoffs/.jarvis/watch.pending ]; check "fast nudge: first stall nudges once, records the epoch and both logs, no batch" $?
      fp_tick frozen; ! grep -q 'terminals send' "$FAKE_LOG"; check "fast nudge: no wake during the second interval" $?
      fp_nudged $(( $(date +%s) - 120 )); fp_tick frozen
      grep -q "terminal jarvis-t --text .*screen hasn't changed" "$FAKE_LOG" && [ "$(wl)" = 'woke stall 1' ]; check "fast nudge: still frozen after the second interval wakes Jarvis" $?
      fp_tick frozen; ! grep -q 'terminals send' "$FAKE_LOG"; check "fast nudge: the same stall wake is deduplicated" $?
      fp_tick 'new frozen screen'; fp_age $(( $(date +%s) - 120 )); fp_tick 'new frozen screen'
      grep -q "terminal jarvis-t --text .*screen hasn't changed" "$FAKE_LOG" && [ "$(grep -c 'auto-nudge' handoffs/.jarvis/audit.log)" = 1 ]; check "fast nudge: a different frozen screen wakes without a second nudge" $?
      fp_setup claude '`src/`'; fp_tick frozen; fp_age $(( $(date +%s) - 120 ))
      FAKE_SEND_FAIL=1 fp_tick frozen
      grep -q "terminal jarvis-t --text .*screen hasn't changed" "$FAKE_LOG" && ! grep -q '^nudged:' handoffs/.jarvis/runs/fp \
        && [ "$(wl)" = 'woke stall 1' ]; check "fast nudge: failed send wakes Jarvis without recording a nudge" $?
      fp_setup claude '`src/`'; fp_tick frozen; fp_age $(( $(date +%s) - 120 )); fp_tick frozen
      printf '# phase\nstatus: done\nbrief: handoffs/briefs/fp.md\n' > handoffs/fp-handoff.md
      fp_nudged $(( $(date +%s) - 120 )); fp_tick frozen
      ! grep -q 'Finish the phase\|screen hasn' "$FAKE_LOG" && [ "$(wl)" = 'woke handoff 1' ]; check "fast nudge: handoff after the nudge suppresses the stall wake" $?

      count=0
      for fixture in "$here"/terminals/[0-3][0-9]-*.txt "$here"/terminals/40-*.txt; do
        name=${fixture##*/}
        case "$name" in *-claude-*) agent=claude ;; *-codex-*) agent=codex ;; *-opencode-*) agent=opencode ;; *) bad "fixture has no agent label: $name"; continue ;; esac
        fp_setup "$agent" '`src/`, `config/settings.py`, `app/`, `tests/`, `pages/`'
        fp_tick "$(cat "$fixture")"
        ! grep -q -- '--keys' "$FAKE_LOG" && ! grep -q 'auto' handoffs/.jarvis/watch.log 2>/dev/null
        check "fast fixture: $name does not qualify for automatic approval" $?
        case "$name" in 19-*|20-*|21-*|22-*|23-*|24-*) fp_woke; check "fast fixture: $name wakes Jarvis at its permission prompt" $? ;; esac
        count=$((count + 1))
      done
      if [ "$count" = 40 ]; then ok "fast fixtures: replayed all 40 labelled terminal tails"; else bad "fast fixtures: expected 40 tails, got $count"; fi
    ) | tee "$tmp/fastpath.out"
body_done "$tmp/fastpath.out" "${PIPESTATUS[0]}"
st_done
exit # inside the group: bash never reads past it
}
