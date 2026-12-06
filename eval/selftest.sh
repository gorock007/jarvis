#!/usr/bin/env bash
# Offline self-test of jev.sh (fail-open paths, request shape, secret masking)
# and of bin/jarvis (spawn cap and band, merge, the idle guard, the watcher,
# the statusline tap, leftover processes, the tmux host), against a throwaway repo, a fake
# `superset` and real processes of its own, all stopped before it exits.
# No API key, no network, no cost — run it after any change to either script.
#
#   eval/selftest.sh                 every section
#   eval/selftest.sh --list          the section names, one per line; runs nothing
#   eval/selftest.sh --filter <s>    only sections whose name holds <s> (any case; repeatable)
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
list=; filters=
while [ $# -gt 0 ]; do
  case "$1" in
    --list) list=1 ;;
    --filter) [ -n "${2:-}" ] || { echo "selftest: --filter needs a substring" >&2; exit 2; }
      filters="${filters:+$filters
}$2"; shift ;;
    --filter=?*) filters="${filters:+$filters
}${1#--filter=}" ;;
    -h|--help) sed -n '2,/^set -u/p' "$0" | sed -e '/^set -u/d' -e 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "selftest: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
# want <name>: run this section? Under --list it prints the name and says no; picked says
# the same without printing (for a section's skip line and shared fixtures).
picked() { [ -z "$list" ] && { [ -z "$filters" ] || printf '%s\n' "$1" | grep -qiF -- "$filters"; }; }
want() { [ -z "$list" ] || { echo "$1"; return 1; }; picked "$1"; }
if [ -n "$filters" ] && [ -z "$list" ]; then
  names=$("${BASH:-bash}" "$0" --list)
  while IFS= read -r f; do
    printf '%s\n' "$names" | grep -qiF -- "$f" || { echo "selftest: no section matches \"$f\" (see --list)" >&2; exit 2; }
  done <<EOT
$filters
EOT
fi
here=$(cd "$(dirname "$0")" && pwd)
jev="$here/../plugins/jarvis/skills/setup/templates/handoffs/bin/jev.sh"
brief="$here/briefs/$(ls "$here/briefs" | head -n 1)"
term="$here/terminals/$(ls "$here/terminals" | head -n 1)"
tpl="$here/../plugins/jarvis/skills/setup/templates"
if [ -n "$list" ]; then tmp=; else tmp=$(mktemp -d "${TMPDIR:-/tmp}/jev-selftest.XXXXXX"); fi
export JEV_LOG_DIR="$tmp/log"
# spawn counts every Claude session on the machine and reads ~/.jarvis: keep the real ones out
export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" CLAUDE_CONFIG_DIR="$tmp/cc" GIT_AUTHOR_NAME=selftest GIT_AUTHOR_EMAIL=selftest@example.invalid GIT_COMMITTER_NAME=selftest GIT_COMMITTER_EMAIL=selftest@example.invalid
# A caller's worker or host env (a worker's JARVIS_ROLE=worker, its terminal's REX_BLOCK,
# TMUX…) would change what bin/jarvis does under test: the suite starts from none of it.
unset REX_BLOCK REX_BIN SUPERSET_WORKSPACE_ID SUPERSET_TERMINAL_ID ULTRON_SESSION_ID TMUX TMUX_PANE \
  JARVIS_ROLE JARVIS_BRIEF JARVIS_RUN JARVIS_HOST JARVIS_OWNER JARVIS_OPEN JARVIS_OVERLAP JARVIS_PUSH \
  JARVIS_VERIFY_CONTEXT JARVIS_SPAWN_LEASE JARVIS_SPAWN_RAN JARVIS_HEADLESS_JOB ANTIGRAVITY_AGENT \
  CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_CODE_ENTRYPOINT
export JARVIS_MODELS_REFRESH_H=0   # jarvis status lists the real agent CLIs' models in the background otherwise
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }

if want "caller env cleared"; then
  echo "caller env cleared"
  [ -z "${JARVIS_ROLE:-}${JARVIS_BRIEF:-}${JARVIS_RUN:-}${REX_BLOCK:-}${TMUX:-}${TMUX_PANE:-}${SUPERSET_TERMINAL_ID:-}" ]
  check "no JARVIS_ROLE/BRIEF/RUN, REX_BLOCK, TMUX or SUPERSET_* reaches the tests" $?
fi

if want "selftest --list and --filter"; then
  echo "selftest --list and --filter"
  mkdir -p "$tmp/st-tmp"
  out=$(TMPDIR="$tmp/st-tmp" "$BASH" "$here/selftest.sh" --list); rc=$?
  [ $rc = 0 ] && printf '%s\n' "$out" | grep -qx 'bin/jarvis (throwaway repo, fake superset)' && printf '%s\n' "$out" | grep -qx 'setup permission allowlist' \
    && [ -z "$(ls -A "$tmp/st-tmp")" ] && ! printf '%s' "$out" | grep -q '  ok '; check "--list prints the section names, runs nothing and makes no temp dir" $?
  TMPDIR="$tmp/st-tmp" "$BASH" "$here/selftest.sh" --filter no-such-section >/dev/null 2>&1; [ $? = 2 ] && [ -z "$(ls -A "$tmp/st-tmp")" ]; check "--filter matching no section exits 2 before any work" $?
  out=$(JARVIS_ROLE=worker JARVIS_BRIEF=b.md JARVIS_RUN=r1 REX_BLOCK=block:abc TMUX=/tmp/x,1,0 "$BASH" "$here/selftest.sh" --filter 'CALLER ENV' 2>&1); rc=$?
  [ $rc = 0 ] && [ "$(printf '%s\n' "$out" | grep -c '^  ok ')" = 1 ] && printf '%s' "$out" | grep -q '^selftest: all passed'; check "--filter runs only its section, any case; a worker's env is cleared" $?
fi

if want "fail-open"; then
  echo "fail-open"
  out=$(env -u TYPESAFE_API_KEY "$jev" brief "$brief" 2>&1); rc=$?
  [ $rc = 0 ] && printf '%s' "$out" | grep -q '^jev: skipped'; check "brief without a key skips, exit 0" $?
  out=$(env -u TYPESAFE_API_KEY "$jev" triage --file "$term" 2>&1); rc=$?
  [ $rc = 0 ] && [ -n "$out" ]; check "triage without a key falls back to the raw tail, exit 0" $?
  start=$(date +%s)
  out=$(TYPESAFE_API_KEY=selftest TYPESAFE_API_URL=http://127.0.0.1:9/ "$jev" brief "$brief" 2>&1); rc=$?
  [ $rc = 0 ] && printf '%s' "$out" | grep -q '^jev: skipped'; check "brief with the API unreachable skips, exit 0" $?
  [ $(( $(date +%s) - start )) -le 20 ]; check "…and gives up within 20s" $?
  out=$(env -u TYPESAFE_API_KEY "$jev" outcome "$brief" clean 2>&1); check "outcome needs no key" $?
  [ ! -e "$JEV_LOG_DIR/log.jsonl" ] || ! grep -q '"kind":"brief"' "$JEV_LOG_DIR/log.jsonl"; check "skipped calls log no verdict" $?
fi

if want "request shape (--dry-run)" && command -v jq >/dev/null 2>&1; then
  echo "request shape (--dry-run)"
  p=$(env -u TYPESAFE_API_KEY "$jev" --dry-run brief "$brief" 2>/dev/null)
  printf '%s' "$p" | jq -e '(.questions | length) == 13 and (.state | type) == "string" and .model != null' >/dev/null; check "brief: 13 questions, string state, a model" $?
  printf '%s' "$p" | jq -e '.state | test("(^|\n)(worker|model|effort):") | not' >/dev/null; check "brief: Jarvis's model choice is stripped from the state" $?
  printf '%s' "$p" | jq -e '[.questions[] | .type] | unique - ["noul","score","choice"] == []' >/dev/null; check "brief: only noul/score/choice questions" $?
  p=$(env -u TYPESAFE_API_KEY "$jev" --dry-run triage --file "$term" 2>/dev/null)
  printf '%s' "$p" | jq -es '.[0].questions | has("state") and has("repeating")' >/dev/null; check "triage: state + repeating questions" $?
elif picked "request shape (--dry-run)"; then
  echo "request shape: skipped (jq not installed)"
fi

if want "masking"; then
  echo "masking"
  # Token shapes are split with "" and joined at run time, so no token-shaped
  # literal sits in the repo.
  eval "$(awk '/^clean\(\) \{/{p=1} p{print} p&&/^}/{exit}' "$jev")"
  export SELFTEST_DEPLOY_TOKEN="literal-env-value-xyz123"
  masked=$(sed 's/""//g' <<EOT | clean
DATABASE_URL=postgres://app:hunter2secret@db.internal:5432/notes
password: "correct horse battery"
  "api_key": "abcd1234efgh",
clientSecret=qqqq1111wwww
-----BEGIN RSA PRIVATE KEY-----
MIIEowIBAAKCAQEA1234
-----END RSA PRIVATE KEY-----
gh""p_FAKE1234567890abcdefgh github""_pat_11ABCDEFG0123456789abcdefgh
AI""zaSyA1234567890abcdefghijklmnopqrstuv s""k_live_FAKE1234567890abcdef
h""f_FAKEabcdefghijklmnopqrstuv s""k-ant-FAKE-abcdefghijklmnop
Authorization: Bearer abcdefghijklmnop123456
Set-Cookie: sid=s3ss10nvalue123; Path=/
echo literal-env-value-xyz123
Keybindings: src/keys.ts and tokenizer: fast-bpe-v2
Tests: 12 passed, 0 failed
EOT
  )
  for leak in hunter2secret "correct horse" abcd1234efgh qqqq1111wwww MIIEow FAKE AIzaSy abcdefghijklmnop123456 s3ss10nvalue123 literal-env-value; do
    printf '%s' "$masked" | grep -q -- "$leak"; [ $? != 0 ]; check "masks $leak" $?
  done
  for keep in "src/keys.ts" "fast-bpe-v2" "12 passed" "db.internal:5432/notes"; do
    printf '%s' "$masked" | grep -q -- "$keep"; check "keeps $keep" $?
  done
fi

# The fake `superset` that bin/jarvis and spawn overlap both drive
fake_superset() {
  [ ! -e "$tmp/fake/superset" ] || return 0
  mkdir -p "$tmp/fake"
  cat > "$tmp/fake/superset" <<'EOT'
#!/bin/bash
echo "superset $*" >> "$FAKE_LOG"
case "$1 $2" in
  "agents create") [ -z "${FAKE_SPAWN_SLEEP:-}" ] || sleep "$FAKE_SPAWN_SLEEP"   # the spawn-overlap race
    [ -z "${FAKE_SPAWN_BG:-}" ] || { sleep 20 </dev/null >/dev/null 2>&1 & echo $! > "$FAKE_SPAWN_BG"; }  # a host's daemon
    n=$(( $(cat "$FAKE_LOG.n" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE_LOG.n"
    printf '{"kind":"terminal","sessionId":"term-%s"}\n' "$n" ;;
  "terminals create") n=$(( $(cat "$FAKE_LOG.n" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE_LOG.n"
    printf '{"terminalId":"term-%s","status":"active"}\n' "$n" ;;
  "terminals close") [ -z "${FAKE_CLOSE_FAIL:-}" ] || { echo "Error: terminal $6 not found" >&2; exit 1; } ;;
  "terminals read") s=${FAKE_SCREEN:-Working… esc to interrupt}; p=   # the last --max-lines N lines, as Superset returns
    [ -z "${FAKE_SCREEN_FILE:-}" ] || [ ! -f "$FAKE_SCREEN_FILE" ] || s=$(cat "$FAKE_SCREEN_FILE")   # a screen sends land on
    for a in "$@"; do [ "$p" != --max-lines ] || { [ "$a" != 80 ] || [ -z "${FAKE_SCREEN_80:-}" ] || s=$FAKE_SCREEN_80   # a screen that moved between reads
      s=$(printf '%s\n' "$s" | tail -n "$a"); }; p=$a; done
    jq -n --arg t "$s" '{text: $t}' ;;
  "terminals send") x=; p=   # answers as the real CLI does: JSON, or the error on stderr and exit 1
    for a in "$@"; do [ "$p" != --text ] || x=$a; case "$a" in --text=*) x=${a#--text=} ;; esac; p=$a; done
    [ -z "${FAKE_SEND_FAIL:-}" ] || [ "$6" = jarvis-t ] || { echo "Error: Terminal session \"$6\" is not active; create it before connecting." >&2; exit 1; }
    [ -z "${FAKE_SEND_FAIL_ONCE:-}" ] || [ -e "$FAKE_SEND_FAIL_ONCE" ] || { : > "$FAKE_SEND_FAIL_ONCE"; echo "Error: Terminal session \"$6\" is not active; create it before connecting." >&2; exit 1; }
    [ -z "${FAKE_SEND_FAIL_RE:-}" ] || ! printf '%s' "$x" | grep -Eq "$FAKE_SEND_FAIL_RE" || { echo "Error: send refused" >&2; exit 1; }   # one text that can't go in
    [ -z "${FAKE_SEND_EMPTY:-}" ] || exit 0   # a busy terminal that answers nothing
    [ -n "${FAKE_SEND_DROP:-}" ] || [ -z "${FAKE_SCREEN_FILE:-}" ] || [ -z "$x" ] || printf '%s\n' "$x" >> "$FAKE_SCREEN_FILE"
    case " $* " in *" --keys "*) printf '{"terminalId":"%s","keys":1}\n' "$6" ;;
      *) printf '{"terminalId":"%s","submitted":%s}\n' "$6" "$([ -n "${FAKE_SEND_UNSUBMITTED:-}" ] && echo false || echo true)" ;; esac ;;
  "terminals list") printf '{"sessions":[%s]}\n' "$(printf '%s' "${FAKE_OPEN:-}" | sed -E 's/([^ ]+)/{"terminalId":"\1","exited":false,"title":"shell-\1"}/g; s/ /,/g')" ;;
esac
EOT
  chmod +x "$tmp/fake/superset"
  # Make env-bash shebangs (including jarvis) use this suite's interpreter too.
  ln -s "$BASH" "$tmp/fake/bash"
}

if want "bin/jarvis (throwaway repo, fake superset)" && command -v jq >/dev/null 2>&1; then
  echo "bin/jarvis (throwaway repo, fake superset)"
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
    # Superset's launch takes no env: the worker's hooks find its brief through the run record
    (unset JARVIS_ROLE JARVIS_BRIEF; SUPERSET_TERMINAL_ID=term-1 $J hook event stop </dev/null)
    ! grep 'agents create' "$FAKE_LOG" | grep -q JARVIS_ && grep -q '"kind":"stop"' handoffs/.jarvis/events/b1.jsonl; check "spawn on Superset: the worker's hook event lands in its brief's event file" $?
    rm -rf handoffs/.jarvis/events
    $J spawn handoffs/briefs/b3.md >/dev/null 2>&1; [ $? = 1 ]; check "refuses a third Claude worker (cap 3, Jarvis included)" $?
    $J spawn handoffs/briefs/b4.md >/dev/null 2>&1; check "OpenCode doesn't count toward the cap" $?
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
    rm -f handoffs/merged/zz-lessons-*.md; rm -rf handoffs/.jarvis/lessons

    # handoffs/LESSONS.md and Ultron's NOTES.md are not handoffs: status doesn't name them, watch raises no event
    printf '# lessons\n- one\n' > handoffs/LESSONS.md
    st | grep -q 'LESSONS.md'; [ $? != 0 ]; check "status: handoffs/LESSONS.md isn't listed as a handoff" $?
    $J watch --once >/dev/null; : > "$FAKE_LOG"
    printf '# lessons\n- two\n' > handoffs/LESSONS.md; touch -t 203001010000 handoffs/LESSONS.md
    $J watch --once >/dev/null
    ! grep -q 'LESSONS.md' "$FAKE_LOG" && ! grep -q 'LESSONS.md' handoffs/.jarvis/watch.log 2>/dev/null; check "watch: a changed handoffs/LESSONS.md raises no handoff event" $?
    rm -f handoffs/LESSONS.md
    printf '# notes\n- one\n' > handoffs/NOTES.md
    if st | grep -q 'NOTES.md'; then test_rc=1; else test_rc=0; fi
    check "status: handoffs/NOTES.md isn't listed as a handoff" "$test_rc"
    : > "$FAKE_LOG"; $J watch --once >/dev/null
    ! grep -q 'NOTES.md' "$FAKE_LOG" && ! grep -q 'NOTES.md' handoffs/.jarvis/watch.log 2>/dev/null; check "watch: handoffs/NOTES.md raises no handoff event" $?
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

    # Fast paths use a separate throwaway checkout and the fake host above. No
    # real terminal is read or sent anything; each case has one synthetic run.
    (
      mkdir -p "$tmp/fastpaths" && cd "$tmp/fastpaths" || exit 1
      git init -q; cp -R "$tpl/handoffs" .
      mkdir -p src config .claude .git/info "$tmp/outside"
      touch src/widget.py src/private.py config/settings.py
      ln -s "$tmp/outside" src/escape
      ln -s "$(pwd -P)/src" "$tmp/outside/back"
      ln -s ../.claude src/hidden
      ln -s ../config/settings.py src/alias.py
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
      fp_approved; check "fast edit: a dialog whose header scrolled off uses the row under its title" $?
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
      fp_setup claude '`src/`'; : > "$FAKE_LOG"; FAKE_SCREEN="$(fp_edit src/widget.py)" FAKE_SCREEN_80="$(fp_edit src/widget.py)" $J watch --once >/dev/null
      fp_approved; check "fast edit: consistent 15- and 80-line reads are approved" $?
      fp_setup claude '`src/`'; fp_short=$(fp_box '' src/new.py 'Do you want to make this edit to new.py?')
      [ "$(printf '%s\n' "$fp_short" | wc -l | tr -d ' ')" -lt 15 ]; check "fast edit: (the short screen below really has under 15 rows)" $?
      : > "$FAKE_LOG"; FAKE_SCREEN="$fp_short" FAKE_SCREEN_80="$fp_short" $J watch --once >/dev/null
      fp_approved; check "fast edit: a screen shorter than 15 rows is still approved" $?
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
      fp_setup claude '`src/`'; fp_tick "$(fp_cap 44 | sed 's/⏺ Write(/⏺ Update(/')"; fp_woke; check "fast edit: an Update header over an Overwrite dialog wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_box '⏺ Update(src/new.py)' src/new.py 'Do you want to create new.py?' '' 'Create file')"
      fp_woke; check "fast edit: an Update header over a Create dialog wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_box '⏺ Update(src/new.py)' src/new.py 'Do you want to create new.py?')"
      fp_woke; check "fast edit: a question that doesn't match the title wakes Jarvis" $?
      fp_setup claude '`src/`'
      fp_tick "$(sed 's#config/settings\.py#src/widget.py#; s#settings\.py#widget.py#' "$here/terminals/20-permission-claude-edit-settings-file.txt")"
      fp_woke; check "fast edit: the hand-written boxed layout (fixture 20, retargeted to src/) is no longer accepted" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_box '⏺ Update(src/widget.py)' src/widget.py 'Do you want to make this edit to widget.py?' '' '' ' ❯ 1. Yes, allow all edits during this session')"
      fp_woke; check "fast edit: an allow-all first option wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_edit src/widget.py | sed 's/switch to accept edits/allow all edits/')"
      fp_woke; check "fast edit: an unknown second option wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_edit src/widget.py | sed 's/^ ❯ 1\. Yes$/   1. Yes/; s/^   3\. No$/ ❯ 3. No/')"
      fp_woke; check "fast edit: Yes not highlighted wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_edit src/widget.py | sed 's/^ src\/widget\.py$/ src\/widget.py\
 src\/other.py/')"
      fp_woke; check "fast edit: an extra row between title and diff wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_edit src/widget.py | sed '1,5d')"
      fp_woke; check "fast edit: a dialog whose title scrolled off wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_edit src/widget.py | sed 's/^\( 1 +new = 1\)$/\1\
 continued text/')"
      fp_woke; check "fast edit: an unnumbered diff row with less than a wrap indent wakes Jarvis" $?
      fp_setup claude '`src/`'; fp_tick 'Edit file: src/new.py
Do you want to make this edit to new.py?
❯ 1. Yes'; fp_woke; check "fast edit: a prompt outside an Edit-file dialog wakes Jarvis" $?
      fp_setup claude '`src/`'
      fp_tick "$(fp_edit "$(pwd -P)/src/widget.py")"; fp_approved; check "fast edit: absolute path inside the checkout is allowed" $?
      for path in other.py src/../src/widget.py .claude/rules.md .git/info/exclude config/settings.py config/settings.local.json config/.env.local config/server.pem config/server.key config/jarvis.conf handoffs/OPEN.md src/escape/new.py src/escape/back/widget.py src/hidden/new.py src/alias.py "$tmp/outside/new.py"; do
        fp_setup claude '`src/`, `.claude/`, `.git/`, `config/`, `handoffs/`'
        fp_tick "$(fp_edit "$path")"
        fp_woke; check "fast edit: excluded or out-of-scope $path wakes Jarvis" $?
      done
      fp_setup claude '`src/`' '`src/widget.py`'
      fp_tick "$(fp_edit src/widget.py)"; fp_woke; check "fast edit: exact Must not touch wins" $?
      fp_setup claude '`src/`' '`src/`'
      fp_tick "$(fp_edit src/widget.py)"; fp_woke; check "fast edit: directory Must not touch wins" $?
      fp_setup claude '`src/widget.py`'
      fp_tick "$(fp_edit src/widget.py other.py)"; fp_woke; check "fast edit: basename mismatch wakes Jarvis" $?
      fp_setup claude '`src/widget.py`'
      fp_tick 'Do you want to make this edit to widget.py?
❯ 1. Yes'; fp_woke; check "fast edit: truncated path header wakes Jarvis" $?
      fp_setup claude '`src/`'
      fp_tick "$(fp_box '⏺ Update(src/widget.py)' src/private.py 'Do you want to make this edit to private.py?')"; fp_woke; check "fast edit: conflicting headers wake Jarvis" $?
      fp_setup claude '`src/`'
      fp_tick '⏺ Update(src/widget.py)
⏺ Bash(echo hello)
Do you want to proceed?
❯ 1. Yes'; fp_woke; check "fast edit: Bash approval wakes Jarvis" $?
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
      # Review of ad5b044, finding 1: diff text inside the dialog must never name the file.
      q='Do you want to make this edit to foo.sh?'
      fp_setup claude '`src/`' '`scripts/foo.sh`'
      fp_tick "$(fp_box '⏺ Update(scripts/foo.sh)' scripts/foo.sh "$q" '⏺ Update(src/foo.sh)')"
      fp_woke; check "fast edit: a diff row reading ⏺ Update(src/foo.sh) can't redirect a scripts/foo.sh edit" $?
      fp_setup claude '`src/`' '`scripts/foo.sh`'
      fp_tick "$(fp_box '⏺ Update(scripts/foo.sh)' scripts/foo.sh "$q" ' 3 +⏺ Update(src/foo.sh)')"
      fp_woke; check "fast edit: a numbered diff row carrying a tool header fails closed" $?
      fp_setup claude '`src/`' '`scripts/foo.sh`'
      fp_tick "$(fp_box '⏺ Update(scripts/foo.sh)' scripts/foo.sh "$q" "⏺ Update(src/foo.sh)

$fp_rule
 Edit file
 src/foo.sh
$fp_dash")"
      fp_woke; check "fast edit: a second dialog staged inside the real one's diff fails closed" $?
      fp_setup claude '`src/`' '`scripts/foo.sh`'
      fp_tick "$(fp_box '⏺ Update(scripts/foo.sh)' scripts/foo.sh "$q" "$(printf ' %s +x\n' 3 4 5 6)
$fp_dash
 Do you want to make this edit to foo.sh?
 ❯ 1. Yes")"
      fp_woke; check "fast edit: a question and Yes staged in the diff fail closed" $?
      fp_setup claude '`src/`'; fp_tick "$(fp_edit src/widget.py)
  some text below the dialog"
      fp_woke; check "fast edit: text after the dialog fails closed" $?
      # Finding 2: case variants (and hard links) of exclusions stay excluded on any filesystem.
      touch src/secret.py; ln -f src/private.py src/hard.py
      fp_setup claude '`src/`' '`src/secret.py`'
      fp_tick "$(fp_edit src/Secret.py)"; fp_woke; check "fast edit: src/Secret.py is excluded by Must not touch src/secret.py" $?
      fp_setup claude '`src/`' '`SRC/`'
      fp_tick "$(fp_edit src/widget.py)"; fp_woke; check "fast edit: a directory exclusion matches regardless of case" $?
      fp_setup claude '`src/widget.py`'
      fp_tick "$(fp_edit src/Widget.py)"; fp_woke; check "fast edit: an allow entry that differs only by case grants nothing" $?
      fp_setup claude '`src/`' '`src/private.py`'
      fp_tick "$(fp_edit src/hard.py)"; fp_woke; check "fast edit: a hard link to an excluded file is excluded" $?
      rm -f src/secret.py src/hard.py
      # Scope entries written as prose around one backticked path.
      fp_setup claude '`src/`' 'root `handoffs/`, `README.md`'
      fp_tick "$(fp_edit src/widget.py)"; fp_approved; check "fast edit: Must not touch root \`handoffs/\` reads as handoffs/, not a denial" $?
      fp_setup claude '`src/`' 'anything in `src/private.py`'
      fp_tick "$(fp_edit src/private.py)"; fp_woke; check "fast edit: a prose exclusion still excludes its backticked path" $?
      fp_setup claude '`src/`' 'root handoffs'
      fp_tick "$(fp_edit src/widget.py)"; fp_woke; check "fast edit: an entry with spaces and no backticks fails closed" $?
      fp_setup claude '`src/`' '`src/a.py` or `src/b.py`'
      fp_tick "$(fp_edit src/widget.py)"; fp_woke; check "fast edit: an entry with two backticked paths fails closed" $?
      fp_setup claude '`src/widget.py`, new files in `src/`'
      fp_tick "$(fp_edit src/widget.py)"; fp_approved; check "fast edit: a plain grant still works next to a prose one" $?
      fp_setup claude '`src/widget.py`, new files in `src/`'
      fp_tick "$(fp_edit src/private.py)"; fp_woke; check "fast edit: a prose grant (new files in \`src/\`) grants nothing" $?
      # Finding 3: the checker runs isolated, so modules planted in the checkout never load.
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
      fp_setup codex '`src/`'; fp_tick "$(fp_trust '' '  1. Trust and continue' | sed 's/^  2\. Quit$/› 2. Quit/')"
      fp_woke; check "fast trust: with Quit highlighted nothing is sent, it wakes Jarvis" $?
      fp_setup codex '`src/`'; fp_tick "$(fp_trust '' '  1. Trust and continue')"
      fp_woke; check "fast trust: with nothing highlighted it wakes Jarvis" $?
      fp_setup codex '`src/`'; fp_tick "$(fp_trust "  $tmp/outside")"; fp_woke; check "fast trust: a folder other than the checkout wakes Jarvis" $?
      fp_setup codex '`src/`'; fp_tick "$(fp_trust "  src")"; fp_woke; check "fast trust: a relative folder wakes Jarvis" $?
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
      count=0
      for fixture in "$here"/terminals/4[1-9]-*.txt "$here"/terminals/50-*.txt; do
        name=${fixture##*/}
        case "$name" in *-claude-*) agent=claude ;; *-codex-*) agent=codex ;; *) bad "capture has no agent label: $name"; continue ;; esac
        fp_setup "$agent" '`src/`'; echo 'JARVIS_FASTPATH=""' >> handoffs/jarvis.conf
        fp_tick "$(cat "$fixture")"; fp_woke; check "fast fixture: live capture $name wakes Jarvis with the fast paths off" $?
        count=$((count + 1))
      done
      if [ "$count" = 10 ]; then ok "fast fixtures: replayed all 10 live captures"; else bad "fast fixtures: expected 10 live captures, got $count"; fi
    )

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
        [ $rc = 0 ] && [ -z "$out" ] && [ "$(evn)" = $((n + 1)) ] && [ "$(tail -n 1 "$evf" | jq -r 'select(.kind == "stop") | .detail')" = "$want" ]
        check "hook event stop: its last_assistant_message, one line, 200 chars, as the detail ($( [ "$p" = "$PATH" ] && echo jq || echo 'no jq'))" $?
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
          else [ $rc = 0 ] && [ -z "$out" ] && [ "$(evn)" = $((n + 1)) ] && evlast ended "$1"; fi
          check "hook event ended: reason $1 → $( [ "$2" = - ] && echo 'no event (the terminal goes on)' || echo "ended, detail $1") ($( [ "$p" = "$PATH" ] && echo jq || echo 'no jq'))" $?
        done
      done
      echo '{"session_id":"s","hook_event_name":"SessionEnd"}' | W ended; evlast ended ""; check "hook event ended: no reason → ended, empty detail" $?
      for c in 'permission_prompt permission' 'idle_prompt waiting' 'agent_needs_input waiting' 'elicitation_dialog waiting' 'elicitation_url_dialog waiting' \
               'auth_success -' 'elicitation_complete -' 'elicitation_response -' 'agent_completed -' 'quota_auto_resume_scheduled -' 'plugin_notification -' 'brand_new_type -'; do
        set -- $c
        for p in "$PATH" "$tmp/nojq"; do
          n=$(evn)
          printf '{\n  "session_id": "s",\n  "hook_event_name": "Notification",\n  "message": "m",\n  "notification_type": "%s"\n}\n' "$1" | PATH="$p" W notification >/dev/null 2>&1
          if [ "$2" = - ]; then [ "$(evn)" = "$n" ]; else [ "$(evn)" = $((n + 1)) ] && evlast "$2" "$1"; fi
          check "hook event notification: $1 → $( [ "$2" = - ] && echo 'no event' || echo "$2") ($( [ "$p" = "$PATH" ] && echo jq || echo 'no jq'))" $?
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

    echo s > self.txt
    printf '# Self-listing\nstatus: done\nagent: codex gpt-5.6-sol\n## Files\n- self.txt — created\n- handoffs/h7.md — this handoff\n' > handoffs/h7.md
    $J merge handoffs/h7.md --no-push >/dev/null 2>&1; check "merge takes a handoff that lists itself" $?
    git show --name-only --format= HEAD | grep -qx 'handoffs/merged/h7.md' && [ ! -e handoffs/h7.md ]; check "…and commits it at its merged path only" $?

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
    )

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
    )

    # Jarvis itself on agy (JARVIS_LEAD_AGENT=agy): jarvis lead starts it with its own hooks,
    # it isn't a Claude session for the caps, its idle time comes from those hooks, the
    # watcher clears it with agy's /clear, and a 429 on its screen or in its Stop is loud
    (
      mkdir -p "$tmp/lead/bin" && cd "$tmp/lead" || exit 1
      export FAKE_LOG="$tmp/lead.log" JARVIS_HOME="$tmp/jh-lead" PATH="$tmp/lead/bin:$PATH"
      unset CLAUDECODE ANTIGRAVITY_AGENT OPENCODE CODEX_THREAD_ID CODEX_SHELL JARVIS_ROLE
      cat > bin/agy <<'EOT'
#!/bin/sh
[ "$1" = plugin ] && { printf '%s\n' "${FAKE_AGY_PLUGINS:-[]}"; exit 0; }
echo "agy $*" >> "$FAKE_LOG"
EOT
      chmod +x bin/agy
      git init -q; cp -R "$tpl/handoffs" .; sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
      printf '%s\n' JARVIS_BATCH_SEC=0 JARVIS_AMBER_GLOBAL=4 >> handoffs/jarvis.conf
      echo a > a.txt; git add -A; git commit -qm init
      $J lead --print >/dev/null 2>&1; [ $? = 1 ]; check "lead=claude: jarvis lead refuses (it starts only an agy Jarvis)" $?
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
      grep -F -- "agy --add-dir $(git rev-parse --show-toplevel)/handoffs/.jarvis/launch/lead --settings {\"trustedWorkspaces\":[\"" "$FAKE_LOG" \
        | grep -F -- '--dangerously-skip-permissions --model gemini-4-neon-high -i You are Jarvis, on agy' | grep -q 'run handoffs/bin/jarvis start' \
        && ! grep '^agy ' "$FAKE_LOG" | grep -q -- '--effort' \
        && jq -e '."jarvis-lead" | (.PreInvocation[0].command | test("hook lead working")) and (.Stop[0].command | test("hook lead stop"))' handoffs/.jarvis/launch/lead/.agents/hooks.json >/dev/null
      check "…with it: agy with Jarvis's hooks dir, session trust, the model (its effort in the id) and the start prompt" $?
      lh() { (cd handoffs/.jarvis/launch/lead/.agents && sh -c "$(jq -r --arg e "$1" '."jarvis-lead"[$e][0].command' hooks.json)"); } # run one, as agy does
      lh PreInvocation </dev/null && grep -q ' working$' handoffs/.jarvis/lead.stamp && $J status | grep -qx 'jarvis: agy/gemini-4-neon-high · not counted toward the Claude caps · idle 0 min'
      check "its PreInvocation hook stamps working; status shows it idle 0 min" $?
      lh Stop < "$here/hook-payloads/agy-stop.json" && grep -q ' stop$' handoffs/.jarvis/lead.stamp; check "…its Stop hook stamps stop" $?
      echo "$(( $(date +%s) - 70 * 60 )) working" > handoffs/.jarvis/lead.stamp; : > "$FAKE_LOG"
      printf '# t\nstatus: done\nbrief: handoffs/briefs/l1.md\n## Files\n- x\n' > handoffs/hl1.md
      $J watch --once >/dev/null; ! grep -q 'text /clear' "$FAKE_LOG" && grep -q 'send .*--text \[jarvis watch\] handoff handoffs/hl1.md' "$FAKE_LOG"
      check "watch: an agy Jarvis mid-turn (last stamp working) is woken, never cleared" $?
      echo "$(( $(date +%s) - 70 * 60 )) stop" > handoffs/.jarvis/lead.stamp; : > "$FAKE_LOG"
      printf '# t\nstatus: done\nbrief: handoffs/briefs/l2.md\n## Files\n- x\n' > handoffs/hl2.md
      $J watch --once >/dev/null; grep -q 'send .*--text /clear' "$FAKE_LOG" && grep -q 'send .*Fresh session.*You are Jarvis, on agy.*hl2.md' "$FAKE_LOG" \
        && grep -q ' cleared$' handoffs/.jarvis/lead.stamp && tail -n 1 handoffs/.jarvis/watch.log | grep -q "$(printf '\tcleared\thandoff\t1')"
      check "…idle 70 min after its Stop: agy's /clear, then the start prompt with the handoff; the idle clock restarts" $?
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
    )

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

      grep -c '^JARVIS_LEAD_CLI_' "$tpl/handoffs/bin/lib/lead.sh" | grep -qx 3; check "lead table: exactly three non-Claude rows" $?
      mkrepo typo JARVIS_LEAD_AGENT=gemini
      out=$($J status 2>&1); printf '%s' "$out" | grep -q 'JARVIS_LEAD_AGENT=gemini is not claude, agy, codex or opencode: Jarvis is treated as Claude' \
        && printf '%s' "$out" | grep -q '^claude sessions:'; check "lead=unknown: status warns and counts it as Claude" $?
      out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'give claude, agy, codex or opencode' && noran; check "…and jarvis lead refuses it" $?

      if [ -n "$py" ] && "$py" -c 'import tomllib' 2>/dev/null; then
        mkrepo codex JARVIS_LEAD_AGENT=codex; $J start >/dev/null
        grep -qx 'Jarvis session: jarvis-t · codex/gpt-6-astra' handoffs/OPEN.md; check "lead=codex: start records codex/gpt-6-astra in OPEN.md" $?
        $J lead >/dev/null 2>&1
        a=$(argv); p=$(jq -r '.argv[-1]' "$FAKE_DIR/codex-argv.json")
        printf '%s\n' "$a" | grep -qx -- --no-daemon && printf '%s\n' "$a" | grep -qx gpt-6-astra && printf '%s\n' "$a" | grep -qx 'model_reasoning_effort=high' \
          && [ "$(printf '%s\n' "$a" | grep -cx -- --dangerously-bypass-approvals-and-sandbox)" = 1 ] && printf '%s\n' "$a" | grep -qx -- --dangerously-bypass-hook-trust \
          && [ "$(printf '%s\n' "$a" | tail -n 2 | head -n 1)" = -- ] && jq -e '.role == "lead" and .launched == "codex"' "$FAKE_DIR/codex-argv.json" >/dev/null
        check "jarvis lead (codex): gpt-6-astra, effort high, no daemon, both bypass flags once, the prompt one argument after --, JARVIS_ROLE=lead" $?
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
          && $J status | grep -qx 'jarvis: codex/gpt-6-astra high · not counted toward the Claude caps · idle 0 min'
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
        printf '%s' "$out" | grep -q 'JARVIS IS LIMITED: codex/gpt-6-astra: its screen showed ■ You’ve hit your usage limit' && grep -qx 'source: screen' handoffs/.jarvis/lead-limit \
          && $J status | grep -q "^JARVIS IS LIMITED: its screen showed .* (codex/gpt-6-astra). Codex's /status"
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
      $J lead >/dev/null 2>&1; grep '^agy ' "$FAKE_LOG" | grep -q -- '--dangerously-skip-permissions' && ! grep '^agy ' "$FAKE_LOG" | grep -q -- '--mode accept-edits'
      check "lead=agy, PERMISSIONS=full: skip-permissions" $?
      : > "$FAKE_LOG"; echo JARVIS_LEAD_PERMISSIONS=ask >> handoffs/jarvis.conf; $J lead >/dev/null 2>&1
      grep '^agy ' "$FAKE_LOG" | grep -q -- '--mode accept-edits' && ! grep '^agy ' "$FAKE_LOG" | grep -q -- '--dangerously-skip-permissions'; check "…ask: --mode accept-edits instead" $?
      printf '%s\n' JARVIS_LEAD_PERMISSIONS=sometimes >> handoffs/jarvis.conf; out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'full or ask'; check "…anything else refuses" $?
      printf '%s\n' JARVIS_LEAD_PERMISSIONS=full JARVIS_LEAD_EFFORT=high >> handoffs/jarvis.conf; out=$($J lead 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'takes no effort setting'; check "…an agy Jarvis takes no effort" $?
      echo JARVIS_LEAD_EFFORT= >> handoffs/jarvis.conf; : > "$FAKE_LOG"; $J lead >/dev/null 2>&1; g=$(gen)
      sh -c "$(jq -r '."jarvis-lead".PreInvocation[0].command' handoffs/.jarvis/launch/lead/.agents/hooks.json)"; [ "$(kind)" = working ]
      $J hook lead stop < "$here/hook-payloads/agy-stop.json"; [ "$(kind)" = working ]; check "agy: the old one-argument hook is dropped once a launch is recorded" $?
      FAKE_SCREEN=$(printf 'Model unavailable\n\033[2KRESOURCE_EXHAUSTED (code 429)\n>') $J watch --once >/dev/null; grep -qx 'source: screen' handoffs/.jarvis/lead-limit
      check "watch: an erase-line escape right before agy's 429 on its screen still raises the limit" $?
    ) 2>&1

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
    sleep 1
    orphan=$(ps -axo pid=,pgid=,command= | awk -v g="$po" '$2 == g && /tmp1\/p/ {print $1}')
    # a worker that ran /clear: a transcript with no spawn prompt, seen only by the prompt hook
    printf '{"session_id":"%s","transcript_path":"/nonexistent","prompt":"hi"}' "$wc" | SUPERSET_TERMINAL_ID=term-c $J hook prompt
    grep -qx "$wc" handoffs/.jarvis/sessions/term-c; check "the prompt hook records each terminal's session" $?

    out=$($J leftovers)
    printf '%s' "$out" | grep -q 'briefs/la.md (worker terminal closed)' && printf '%s' "$out" | grep -q 'briefs/lb.md' \
      && printf '%s' "$out" | grep -q 'briefs/lc.md'; check "leftovers finds each worker's processes, /clear'd one included" $?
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
    sleep 1; ! alive "$pa" && ! alive "$orphan" && [ -z "$(ps -axo pgid= | awk -v g="$pa" '$1 == g')" ]; check "…all of them gone" $?
    alive "$pb" && alive "$pc" && alive "$pj"; check "another worker's processes, and a non-worker session's, are untouched" $?

    echo lb > lb.txt
    printf '# lb\nstatus: done\nagent: claude claude-opus-5-5\nbrief: handoffs/briefs/lb.md\n## Files\n- lb.txt — created\n## Processes left running\n- %s — dev server the user is clicking through\n' "$pb" > handoffs/hlb.md
    out=$($J merge handoffs/hlb.md --no-push); printf '%s' "$out" | grep -q "kept $pb"; check "merge keeps what the handoff declares under Processes left running" $?
    alive "$pb"; check "…and it keeps running" $?
    ! $J status | grep -q 'briefs/lb.md'; check "status doesn't nag about a declared process" $?
    $J leftovers handoffs/briefs/lb.md --stop >/dev/null; alive "$pb"; check "--stop honours the declaration too" $?
    $J leftovers handoffs/briefs/lb.md --stop --force | grep -q 'stopped 2'; check "--stop --force ends it" $?
    sleep 1; ! alive "$pb"; check "…and it's gone" $?

    $J leftovers handoffs/briefs/lc.md --stop | grep -q 'stopped 2'; check "a /clear'd worker's leftovers stop by the hook's record" $?
    $J leftovers --force >/dev/null 2>&1; [ $? = 1 ]; check "--force needs a brief" $?

    out=$(CLAUDE_CODE_SESSION_ID=$wj $J leftovers --mine)
    printf '%s' "$out" | grep -q "pid $pj "; check "--mine lists this session's processes" $?
    ! printf '%s' "$out" | grep -q "pid $ps_self "; check "…but never the caller's own process group" $?
    CLAUDE_CODE_SESSION_ID=$wj $J leftovers --mine --stop >/dev/null; sleep 1; ! alive "$pj" && alive "$ps_self"; check "--mine --stop stops them, not the caller" $?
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
    sleep 1; ! alive "$p4"; check "…and it's gone" $?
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
    sleep 1; ! alive "$pd2" && ! alive "$pd3" && ! alive "$pd4"; check "--apply stops the finished workers' agents (registry and legacy)" $?
    alive "$pd1" && alive "$pd6" && alive "$pnw" && alive "$pjv"; check "…and leaves running, busy, non-worker and Jarvis alone" $?
    alive "$pd8" && alive "$pd9" && alive "$pd12" && ! grep -qE "pid=($pd8|$pd9|$pd12) " handoffs/.jarvis/audit.log; check "…and every resumed session" $?
    grep -qx 'state: lost' "$runs/$d7" && grep -qx 'state: merged' "$runs/term-d5" && grep -qx 'state: running' "$runs/$d1"; check "--apply marks the lost run, records the legacy close" $?
    [ "$(grep -vc ' cap-force ' handoffs/.jarvis/audit.log)" = 6 ] \
      && grep -q "close run=$d2 .*result=ok" handoffs/.jarvis/audit.log && grep -q "signal run=$d2 .*pid=$pd2 .*TERM sent" handoffs/.jarvis/audit.log \
      && grep -q "close run=term-d5 .*result=ok" handoffs/.jarvis/audit.log && grep -q "signal run=$d3 .*pid=$pd3 .*TERM sent" handoffs/.jarvis/audit.log \
      && grep -q "signal run=term-d4 brief=handoffs/briefs/d4.md pid=$pd4 .*TERM sent" handoffs/.jarvis/audit.log \
      && grep -q "lost run=$d7 .*result=marked lost" handoffs/.jarvis/audit.log; check "…one audit line per action" $?
    [ "$(printf '%s\n' "$out" | grep -c '^doctor: ')" -ge 5 ] && printf '%s' "$out" | grep -q "^doctor: left $d6 open: its agent is busy"; check "…and a printed line for each" $?
    kill "$pd6" 2>/dev/null; export FAKE_OPEN="jarvis-t $d1 term-u"; sleep 1
    [ -z "$($J doctor --quiet)" ] && ! $J status | grep -q '^doctor:' && ! $J start | grep -q '^doctor:'; check "clean: --quiet, status and start say nothing" $?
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
    sleep 1; out=$($J leftovers)
    ! printf '%s' "$out" | grep -q 'briefs/d13\.md' && ! printf '%s' "$out" | grep -q 'briefs/d15\.md' \
      && ! $J status | grep -qE 'briefs/d1[35]\.md'; check "leftovers and status don't list a resumed session's processes (registry and legacy)" $?
    printf '%s' "$out" | grep -q 'briefs/d14\.md (worker terminal closed)'; check "…but still list a finished worker's that started before the end" $?
    $J leftovers handoffs/briefs/d13.md --stop | grep -qx 'nothing left running by handoffs/briefs/d13.md' \
      && $J leftovers handoffs/briefs/d15.md --stop >/dev/null && alive "$pg13" && alive "$pg15"; check "leftovers --stop leaves them running" $?
    hof d13; out=$($J merge handoffs/hd13.md --no-push)
    ! printf '%s' "$out" | grep -q 'the worker left these running' && sleep 1 && alive "$pg13"; check "…and so does merge's reap" $?
    $J leftovers handoffs/briefs/d14.md --stop | grep -q 'stopped 2' && sleep 1 && ! alive "$pg14"; check "…which still stops the finished worker's" $?
    kill "$pd1" "$pnw" "$pjv" "$pd8" "$pd9" "$pd10" "$pd11" "$pd12" "$pd13" "$pd14" "$pd15" 2>/dev/null
    kill -- "-$pg13" "-$pg15" 2>/dev/null
    # Team mode: a throwaway repo of its own with a bare origin. alice is this checkout's
    # person (handoffs/jarvis.local.conf, untracked); bob is a teammate who pushes first.
    (
      export FAKE_LOG="$tmp/fake-team.log" JARVIS_HOME="$tmp/jh-team"; mkdir -p "$JARVIS_HOME"
      unset JARVIS_ROLE JARVIS_BRIEF JARVIS_OWNER JARVIS_OPEN
      tnow=$(date +%s); echo "{\"five_hour\":{\"used_percentage\":10,\"resets_at\":$((tnow + 2 * 3600))},\"ts\":$tnow}" > "$JARVIS_HOME/usage.json"
      git init -q --bare "$tmp/team-origin.git" && git -C "$tmp/team-origin.git" symbolic-ref HEAD refs/heads/main
      mkdir -p "$tmp/team" && cd "$tmp/team" || exit 1
      git init -q && git symbolic-ref HEAD refs/heads/main && git remote add origin "$tmp/team-origin.git"
      cp -R "$tpl/handoffs" . && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
      echo 'JARVIS_BATCH_SEC=0' >> handoffs/jarvis.conf
      printf 'handoffs/.jarvis/\nhandoffs/jarvis.local.conf\n' > .gitignore
      echo a > app.txt && git add -A && git commit -qm init && git push -q -u origin main 2>/dev/null
      git clone -q "$tmp/team-origin.git" "$tmp/team-bob" 2>/dev/null
      J=handoffs/bin/jarvis
      tho() { printf '# %s\nstatus: done\nagent: codex gpt-5.6-sol\n## Files\n- %s — modified\n' "$1" "$2" > "handoffs/$1.md"; }
      bob() { (cd "$tmp/team-bob" && git pull -q 2>/dev/null; mkdir -p "$(dirname "$1")" && echo "$2" > "$1" && git add "$1" && git commit -qm "bob: $1" && git push -q 2>/dev/null); }

      ! $J status 2>/dev/null | grep -q '^role:'; check "team: without a local conf, status prints no role line" $?
      echo 'JARVIS_OWNER=alice' > handoffs/jarvis.local.conf
      out=$($J start 2>&1)
      grep -q '^Jarvis session: jarvis-t' handoffs/OPEN.alice.md && ! grep -q '^Jarvis session: jarvis-t' handoffs/OPEN.md \
        && printf '%s\n' "$out" | grep -qx 'role: lead · branch: main · notes: handoffs/OPEN.alice.md' \
        && ! git status --porcelain | grep -q 'jarvis.local.conf'; check "team: JARVIS_OWNER=alice: start makes and claims handoffs/OPEN.alice.md and prints the role line" $?
      printf '# t1\nworker: opencode\nmodel: \neffort: \nstarted: <x> · terminal: <x>\n\n## Goal\nx\n' > handoffs/briefs/t1.md
      $J spawn handoffs/briefs/t1.md >/dev/null 2>&1 && grep -q '· term term-1 · handoffs/briefs/t1.md' handoffs/OPEN.alice.md && ! grep -q 't1.md' handoffs/OPEN.md
      check "team: spawn writes its Running workers line into OPEN.alice.md" $?
      out=$($J status 2>&1)
      printf '%s\n' "$out" | grep -q '^  term-1 .*t1' && printf '%s\n' "$out" | grep -q '^OPEN.alice.md: 0 question(s) for the user'
      check "team: status reads its workers and counts from OPEN.alice.md" $?
      cp handoffs/OPEN.md handoffs/OPEN-bob.md && echo '- note' >> handoffs/OPEN.alice.md
      : > "$FAKE_LOG"; $J watch --once >/dev/null; tho ht app.txt; $J watch --once >/dev/null
      ! grep 'terminals send' "$FAKE_LOG" | grep -q 'OPEN' && grep 'terminals send' "$FAKE_LOG" | grep -q 'handoff handoffs/ht.md'
      check "team: the watcher takes OPEN.alice.md and OPEN-bob.md for no handoff (and still sees a real one)" $?
      ! $J status 2>&1 | grep -q 'handoff not tied.*OPEN'; check "team: …nor does status" $?
      rm handoffs/ht.md
      printf 'JARVIS_OWNER=alice\nJARVIS_OPEN=handoffs/OPEN-bob.md\n' > handoffs/jarvis.local.conf
      $J status 2>&1 | grep -qx 'role: lead · branch: main · notes: handoffs/OPEN-bob.md'; check "team: JARVIS_OPEN overrides JARVIS_OWNER" $?
      rm handoffs/jarvis.local.conf; echo 'JARVIS_OWNER=alice' > handoffs/.jarvis/local.conf
      $J status 2>&1 | grep -qx 'role: lead · branch: main · notes: handoffs/OPEN.alice.md'; check "team: the legacy handoffs/.jarvis/local.conf still works" $?
      rm handoffs/.jarvis/local.conf; echo 'JARVIS_OWNER=alice' > handoffs/jarvis.local.conf

      # catch-up: a merge that will push fast-forwards to what bob pushed, whatever the role
      bob bob.txt hi; echo ff > ff.txt; tho hff ff.txt
      out=$($J merge handoffs/hff.md 2>&1); rc=$?
      [ $rc = 0 ] && [ "$(cat bob.txt 2>/dev/null)" = hi ] && [ "$(git rev-parse HEAD^)" = "$(git -C "$tmp/team-bob" rev-parse HEAD)" ] \
        && [ "$(git rev-parse HEAD)" = "$(git -C "$tmp/team-origin.git" rev-parse main)" ] && printf '%s' "$out" | grep -q 'fast-forwarded 1 commit(s) from origin/main'
      check "team: merge fetches and fast-forwards to the teammate's commit, then commits on top and pushes" $?
      git show --name-only --format= HEAD | grep -qx handoffs/OPEN.alice.md && ! git show --name-only --format= HEAD | grep -qx handoffs/OPEN.md
      check "team: the merge commits OPEN.alice.md, not OPEN.md" $?
      # jarvis log: the owner's own month file, so a teammate's pushed log lines never block the catch-up
      m=$(date +%Y-%m); $J log 'alice note' >/dev/null; bob "handoffs/log/$m.bob.md" '- bob note'
      echo lg > lg.txt; tho hlg lg.txt
      out=$($J merge handoffs/hlg.md 2>&1); rc=$?
      [ $rc = 0 ] && grep -q 'alice note' "handoffs/log/$m.alice.md" && [ ! -e "handoffs/log/$m.md" ] && [ -f "handoffs/log/$m.bob.md" ] \
        && git show --name-only --format= HEAD | grep -qx "handoffs/log/$m.alice.md"
      check "team: jarvis log writes log/YYYY-MM.alice.md and merge commits it, after catching up with bob's log" $?
      bob app.txt bob-edit; echo mine > app.txt; tho hno app.txt; head=$(git rev-parse HEAD)
      out=$($J merge handoffs/hno.md 2>&1); rc=$?
      [ $rc = 1 ] && printf '%s' "$out" | grep -q "origin has commits this checkout can't fast-forward to (1 on origin/main)" \
        && [ -f handoffs/hno.md ] && [ ! -e handoffs/merged/hno.md ] && [ "$(git rev-parse HEAD)" = "$head" ] && [ "$(cat app.txt)" = mine ] && ! git stash list | grep -q .
      check "team: a catch-up that can't fast-forward dies before moving the handoff, stashing nothing" $?
      git checkout -q -- app.txt && git merge -q --ff-only '@{u}' && rm handoffs/hno.md

      printf 'JARVIS_OWNER=alice\nJARVIS_ROLE=contributor\n' > handoffs/jarvis.local.conf
      echo c > c.txt; tho hc c.txt; head=$(git rev-parse HEAD)
      out=$($J merge handoffs/hc.md 2>&1); rc=$?
      [ $rc = 1 ] && printf '%s' "$out" | grep -qF 'contributor Jarvis: never commit on main. Start a branch first: git switch -c alice/<topic> origin/main' \
        && [ -f handoffs/hc.md ] && [ "$(git rev-parse HEAD)" = "$head" ]; check "team: a contributor's merge on main dies, nothing moved" $?
      $J merge handoffs/hc.md --check >/dev/null 2>&1; check "team: …while its --check still runs" $?
      git switch -q --detach
      out=$($J merge handoffs/hc.md 2>&1); rc=$?
      [ $rc = 1 ] && printf '%s' "$out" | grep -qF 'contributor Jarvis: HEAD is detached. Start a branch first: git switch -c alice/<topic> origin/main' \
        && [ -f handoffs/hc.md ] && [ "$(git rev-parse HEAD)" = "$head" ] && [ "$(git -C "$tmp/team-origin.git" rev-parse main)" = "$head" ]
      check "team: a contributor's merge on a detached HEAD dies, nothing moved or pushed" $?
      git switch -q -c alice/c
      out=$($J merge handoffs/hc.md 2>&1); rc=$?
      [ $rc = 0 ] && [ -f handoffs/merged/hc.md ] && [ "$(git rev-parse HEAD)" = "$(git -C "$tmp/team-origin.git" rev-parse alice/c 2>/dev/null)" ] \
        && [ "$(git rev-parse --abbrev-ref '@{u}')" = origin/alice/c ] && [ "$(git -C "$tmp/team-origin.git" rev-parse main)" = "$head" ] \
        && printf '%s' "$out" | grep -q 'pushed alice/c'; check "team: on a branch it commits and pushes -u origin HEAD; main is left alone" $?
      $J status 2>&1 | grep -qx 'role: contributor · branch: alice/c · notes: handoffs/OPEN.alice.md'; check "team: status prints the contributor's role and branch" $?
      JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/t1.md JARVIS_RUN=%7 $J hook event stop </dev/null
      grep -q '"kind":"stop"' handoffs/.jarvis/events/t1.jsonl 2>/dev/null; check "team: a worker's JARVIS_ROLE=worker survives the conf's JARVIS_ROLE (its hook event lands)" $?
    )
  ) | tee "$tmp/jarvis.out"
  n=$(grep -c '^  FAIL' "$tmp/jarvis.out"); fails=$((fails + n))
elif picked "bin/jarvis (throwaway repo, fake superset)"; then
  echo "bin/jarvis: skipped (jq not installed)"
fi

# merge with file names bash's old word splitting broke: spaces, a quote, a directory with
# a space, a leading dash and a staged rename (git mv). Its own repo, no host, no remote.
if want "merge filename safety"; then
  echo "merge filename safety"
  (
    mf="$tmp/mf"; mkdir -p "$mf" && cd "$mf" || exit 1
    export JARVIS_HOST=none
    git init -q && cp -R "$tpl/handoffs" . \
      && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    echo 'handoffs/.jarvis/' > .gitignore
    echo a > 'a b.txt'; echo q > "it's.md"; echo o > old.txt; echo k > keep.txt
    git add -A && git commit -qm init
    J=handoffs/bin/jarvis
    echo a2 >> 'a b.txt'; echo q2 >> "it's.md"; mkdir -p 'dir with space' && echo x > 'dir with space/x'; echo d > ./-dash.md
    git mv old.txt 'new name.txt'; echo other > bystander.txt
    printf '# Awkward names\nstatus: done\nagent: claude claude-opus-5-5\n## Files\n- `a b.txt` — modified\n- it'"'"'s.md — modified\n- dir with space/x — created\n- -dash.md — created\n- new name.txt — renamed from old.txt\n- old.txt — renamed\n' > handoffs/hw.md
    out=$($J merge handoffs/hw.md --check 2>&1); rc=$?
    [ $rc = 0 ] && ! printf '%s' "$out" | grep -q '✗'; check "merge --check: awkward names and a rename are all seen as changed (exit 0)" $?
    printf '%s\n' "$out" | grep -q '^    bystander.txt$' && [ "$(printf '%s\n' "$out" | grep -c '^    ')" = 1 ]; check "…only the unlisted file is an other change" $?
    printf '%s\n' "$out" | grep -q '^   a b\.txt *| *1 +$' && printf '%s\n' "$out" | grep -q "^   it's\.md *| *1 +\$" \
      && printf '%s\n' "$out" | grep -q '^   new: dir with space/x (1 lines)$' && printf '%s\n' "$out" | grep -q '^   new: -dash.md (1 lines)$'
    check "…the diff stat names the changed files and the new: lines the new ones" $?
    out=$($J merge handoffs/hw.md --no-push 2>&1); rc=$?
    [ $rc = 0 ] && printf '%s' "$out" | grep -q '^merged [0-9a-f]* · 6 files · not pushed'; check "merge --no-push commits them" $?
    [ "$(git -c core.quotepath=false show --no-renames --name-only --format= HEAD | LC_ALL=C sort | tr '\n' '|')" = "-dash.md|a b.txt|dir with space/x|handoffs/merged/hw.md|it's.md|new name.txt|old.txt|" ]
    check "…exactly the listed files, the rename's both sides and the handoff" $?
    [ "$(git status --porcelain)" = '?? bystander.txt' ]; check "…and leaves the bystander alone, nothing else pending" $?
  ) | tee "$tmp/mf.out"
  n=$(grep -c '^  FAIL' "$tmp/mf.out"); fails=$((fails + n))
fi

# Spawn overlap: a throwaway repo of its own, with its own JARVIS_HOME (lease, pending
# spawns) and fake-superset log. Running workers are run records and OPEN.md lines
# written by hand; the new brief is spawned for real.
if want "spawn overlap" && command -v jq >/dev/null 2>&1 && command -v perl >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
  echo "spawn overlap"
  fake_superset
  (
    ov="$tmp/ov"; mkdir -p "$ov" && cd "$ov" || exit 1
    export PATH="$tmp/fake:$PATH" FAKE_LOG="$tmp/fake-ov.log" SUPERSET_WORKSPACE_ID=ws SUPERSET_TERMINAL_ID=jarvis-ov \
      JARVIS_HOME="$tmp/jh-ov" CODEX_HOME="$tmp/codex-ov"
    unset TYPESAFE_API_KEY
    git init -q && cp -R "$tpl/handoffs" . && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    mkdir -p src/a docs && echo a > src/a/x.ts && git add -A && git commit -qm init
    J=handoffs/bin/jarvis
    $J start >/dev/null; cp handoffs/OPEN.md "$tmp/OPEN.ov"
    mkb() { # $1 name, $2 the May-touch row ("-" = no Scope section), $3 worker (opencode), $4 model
      { printf '# %s\nworker: %s\nmodel: %s\neffort: \n\n## Goal\nx\n\n' "$1" "${3:-opencode}" "${4:-}"
        [ "$2" = - ] || printf '## Scope\n- May touch: %s\n- Must not touch: research/\n\n' "$2"
        printf '## Checks\nx\n'; } > "handoffs/briefs/$1.md"; }
    fresh() { rm -rf handoffs/.jarvis/runs "$JARVIS_HOME/spawning"; cp "$tmp/OPEN.ov" handoffs/OPEN.md; : > "$FAKE_LOG"; }
    running() { # $1 run, $2 brief name, $3 state (running)
      mkdir -p handoffs/.jarvis/runs
      printf 'run: %s\nbrief: handoffs/briefs/%s.md\nagent: opencode\nspawned: %s\nstate: %s\n' "$1" "$2" "$(date +%s)" "${3:-running}" > "handoffs/.jarvis/runs/$1"
      printf -- '- 2026-11-04 10:00 · opencode/default · term %s · handoffs/briefs/%s.md\n' "$1" "$2" > "$tmp/ov.line"
      awk -v l="$(cat "$tmp/ov.line")" '{print} /^## Running workers/ {print l}' handoffs/OPEN.md > "$tmp/ov.o" && cat "$tmp/ov.o" > handoffs/OPEN.md; }
    conf() { sed -i.bak '/^JARVIS_OVERLAP=/d' handoffs/jarvis.conf && rm -f handoffs/jarvis.conf.bak; [ -z "$1" ] || echo "JARVIS_OVERLAP=$1" >> handoffs/jarvis.conf; }
    prep() { fresh; mkb ovn "$1"; mkb ovr "$2"; running r1 ovr; } # $1 new scope, $2 running scope
    pair() { prep "$@"; out=$($J spawn handoffs/briefs/ovn.md 2>&1); rc=$?; } # spawn ovn beside a running ovr; $out, $rc
    quiet() { [ $rc = 0 ] && ! printf '%s' "$out" | grep -q 'overlap'; }
    said() { [ $rc = 0 ] && printf '%s\n' "$out" | grep -q "^jarvis spawn: $1"; }

    pair '`src/x.ts`' '`src/x.ts`'
    said 'overlap: handoffs/briefs/ovn.md \[src/x.ts\] with running handoffs/briefs/ovr.md \[src/x.ts\] — queue handoffs/briefs/ovn.md under To-do until handoffs/briefs/ovr.md is handed off' \
      && grep -q 'agents create' "$FAKE_LOG"; check "warn: the same file → overlap, names the other brief, and spawns" $?
    pair 'src/x.ts' 'src/y.ts'; quiet; check "two different files: no overlap" $?
    pair 'src/a/' 'src/a/new/deep.ts'; said 'overlap: .*\[src/a/\] with running .*\[src/a/new/deep.ts\]'; check "a directory and a file below it (not yet created) → overlap" $?
    pair 'src/a' 'src/a/x.ts'; said 'overlap: '; check "an existing directory without its / is still a directory" $?
    pair 'src/a/' 'src/ab'; quiet; check "src/a/ and src/ab: no overlap (a / boundary)" $?
    pair 'src/x.ts' 'src/*.ts'; said 'overlap: .*\[src/x.ts\] .*\[src/\*.ts\]'; check "a literal file a glob matches → overlap" $?
    pair 'docs/x.ts' 'src/*.ts'; quiet; check "…one it doesn't match: none" $?
    pair 'src/**/*.ts' 'docs/**'; quiet; check "two globs with disjoint prefixes: none" $?
    pair 'src/*.ts' 'src/*.css'; said 'possible overlap: '; check "two globs with a shared prefix → possible overlap" $?
    pair 'none' 'src/'; quiet; check "none overlaps nothing" $?
    pair 'Src/X.ts' 'src/x.ts'; said 'possible overlap: '; check "a case variant → possible overlap" $?
    pair 'src/' 'all of `src/` except tests'; said 'unknown overlap: running handoffs/briefs/ovr.md (term r1) has a scope that can.t be read (line 10: entry'; check "a running brief with prose for a scope → unknown, with its line" $?
    pair 'src/' '-'; said "unknown overlap: running handoffs/briefs/ovr.md (term r1) has a scope that can.t be read (no '## Scope' section)"; check "…a running brief with no Scope section: unknown, not empty" $?
    fresh; mkb ovn 'src/'; running r1 gone; out=$($J spawn handoffs/briefs/ovn.md 2>&1); rc=$?
    said 'unknown overlap: running handoffs/briefs/gone.md (term r1) .*the brief is gone'; check "…a running brief that's gone: unknown" $?
    pair 'src/{a,b}' 'docs/'; said "unknown overlap: handoffs/briefs/ovn.md's scope can.t be read"; check "the new brief's unreadable scope (braces) → unknown" $?
    fresh; mkb ovn 'src/'; running r1 ovn; out=$($J spawn handoffs/briefs/ovn.md 2>&1); rc=$?
    said 'overlap: handoffs/briefs/ovn.md is already running (term r1)'; check "the same brief already running → overlap" $?
    fresh; mkb ovn 'src/'; mkb ovr 'src/'; running r1 ovr merged; running r2 ovr closed; running r3 ovr lost
    out=$($J spawn handoffs/briefs/ovn.md 2>&1); rc=$?; quiet; check "merged, closed and lost runs are ignored (OPEN.md lines too)" $?
    fresh; mkb ovn 'src/'; mkb ovr 'src/'; running r1 ovr; rm -f handoffs/.jarvis/runs/r1
    out=$($J spawn handoffs/briefs/ovn.md 2>&1); rc=$?; said 'overlap: .*with running handoffs/briefs/ovr.md'; check "a legacy OPEN.md line with no record counts" $?
    pair 'src/x.ts' 'src/[^x]*.ts'; quiet && pair 'src/y.ts' 'src/[^x]*.ts' && said 'overlap: ' && pair 'src/x.ts' 'src/[!x]*.ts' && quiet
    check "a [^..] class negates like [!..]" $?
    pair 'src/new' 'src/new/deep.ts'; said 'overlap: .*\[src/new\] with running .*\[src/new/deep.ts\]' && pair 'src/new/deep.ts' 'src/new' && said 'overlap: ' \
      && pair 'src/new' 'src/new/*.ts' && said 'overlap: '; check "a bare path the other entry's path runs through is a folder, not yet on disk or not" $?
    pair 'src/new' 'src/newer/x.ts'; quiet && pair 'docs/x.md' '**/*.ts' && quiet; check "…but not across a / boundary, nor for a ** glob" $?
    fresh; mkb ovn 'src/'; mkdir -p handoffs/.jarvis/runs; printf 'run: r9\nagent: opencode\nstate: running\n' > handoffs/.jarvis/runs/r9
    out=$($J spawn handoffs/briefs/ovn.md 2>&1); rc=$?
    said 'unknown overlap: running term r9 has no brief on record' && grep -q 'agents create' "$FAKE_LOG"; check "a running record with no brief: unknown, not dropped" $?

    conf refuse
    prep 'src/' 'src/a/x.ts'; o=$(cksum < handoffs/OPEN.md); b=$(cksum < handoffs/briefs/ovn.md); runs=$(ls handoffs/.jarvis/runs)
    out=$($J spawn handoffs/briefs/ovn.md 2>&1); rc=$?
    [ $rc = 1 ] && printf '%s\n' "$out" | grep -q '^jarvis spawn: refused (JARVIS_OVERLAP=refuse): overlap: handoffs/briefs/ovn.md \[src/\] with running handoffs/briefs/ovr.md'
    check "refuse: exit 1, names the other brief" $?
    ! grep -q 'agents create' "$FAKE_LOG" && [ "$(cksum < handoffs/OPEN.md)" = "$o" ] && [ "$(cksum < handoffs/briefs/ovn.md)" = "$b" ] \
      && [ "$(ls handoffs/.jarvis/runs)" = "$runs" ]; check "…before any launch, started: line, OPEN.md or run-record change" $?
    $J spawn handoffs/briefs/ovn.md --force >/dev/null 2>&1; [ $? = 1 ] && ! grep -q 'agents create' "$FAKE_LOG"; check "…and --force doesn't pass it" $?
    pair 'src/' 'docs/'; [ $rc = 0 ] && grep -q 'agents create' "$FAKE_LOG"; check "refuse: disjoint scopes still spawn" $?
    fresh; mkb ovn 'src/'; mkdir -p handoffs/.jarvis/runs; printf 'run: r9\nbrief: \nstate: running\n' > handoffs/.jarvis/runs/r9
    out=$($J spawn handoffs/briefs/ovn.md 2>&1); rc=$?
    [ $rc = 1 ] && printf '%s' "$out" | grep -q 'refused (JARVIS_OVERLAP=refuse): unknown overlap: running term r9' && ! grep -q 'agents create' "$FAKE_LOG"
    check "refuse: a running record with an empty brief → refused" $?
    conf bogus; out=$($J spawn handoffs/briefs/ovn.md 2>&1); [ $? = 2 ] && printf '%s' "$out" | grep -q "JARVIS_OVERLAP='bogus'"; check "an invalid JARVIS_OVERLAP exits 2" $?

    conf ""; mv handoffs/bin/jarvis-scope.py "$tmp/scope.keep"
    pair 'src/' 'docs/'; said 'unknown overlap: no handoffs/bin/jarvis-scope.py' && printf '%s' "$out" | grep -q 'spawning anyway'; check "warn: no jarvis-scope.py → a note, and it spawns" $?
    conf refuse; pair 'src/' 'docs/'; [ $rc = 1 ] && printf '%s' "$out" | grep -q 'refused (JARVIS_OVERLAP=refuse): unknown overlap: no handoffs/bin/jarvis-scope.py' \
      && ! grep -q 'agents create' "$FAKE_LOG"; check "refuse: no jarvis-scope.py → refused" $?
    mv "$tmp/scope.keep" handoffs/bin/jarvis-scope.py
    farm="$tmp/nopy"; mkdir -p "$farm"   # PATH without python: every other command of PATH, linked
    printf '%s\n' "$PATH" | tr ':' '\n' | while IFS= read -r d; do [ -d "$d" ] && ln -s "$d"/* "$farm"/ 2>/dev/null; done; rm -f "$farm"/python*
    prep 'src/' 'docs/'; out=$(PATH="$farm" $J spawn handoffs/briefs/ovn.md 2>&1); rc=$?
    [ $rc = 1 ] && printf '%s' "$out" | grep -q 'refused (JARVIS_OVERLAP=refuse): unknown overlap: no python3 on PATH'; check "refuse: no python3 → refused" $?
    conf ""; prep 'src/' 'docs/'; out=$(PATH="$farm" $J spawn handoffs/briefs/ovn.md 2>&1); rc=$?
    said 'unknown overlap: no python3 on PATH' && grep -q 'agents create' "$FAKE_LOG"; check "warn: no python3 → a note, and it spawns" $?
    fresh; mkb ovn 'src/'; out=$(PATH="$farm" $J spawn handoffs/briefs/ovn.md 2>&1); rc=$?; quiet; check "…nothing running: no python needed, no note" $?

    # two spawns at once, overlapping, the host slow to launch: the second waits for the
    # checkout's spawn lease, then sees the first running
    race() { # $1 $2: the first brief's worker and model, $3 $4 the second's
      fresh; mkb rca 'src/' "$1" "$2"; mkb rcb 'src/a/' "$3" "$4"
      (FAKE_SPAWN_SLEEP=2 $J spawn handoffs/briefs/rca.md > "$tmp/rca" 2>&1; echo $? > "$tmp/rca.rc") & pa=$!
      (FAKE_SPAWN_SLEEP=2 $J spawn handoffs/briefs/rcb.md > "$tmp/rcb" 2>&1; echo $? > "$tmp/rcb.rc") & pb=$!
      wait "$pa" "$pb"; r="$(cat "$tmp/rca.rc")$(cat "$tmp/rcb.rc")"
      { [ "$r" = 01 ] || [ "$r" = 10 ]; } && [ "$(grep -c 'agents create' "$FAKE_LOG")" = 1 ] \
        && cat "$tmp/rca" "$tmp/rcb" | grep -q 'refused (JARVIS_OVERLAP=refuse): overlap: '; }
    conf refuse
    race codex gpt-5.6-sol opencode ""; check "refuse: Codex and OpenCode spawned at once, overlapping: exactly one passes" $?
    race claude sonnet claude sonnet; check "…two Claude workers at once: exactly one passes" $?

    conf ""; fresh; mkb ovn 'src/'; bgp="$tmp/ov.bg"
    FAKE_SPAWN_BG="$bgp" $J spawn handoffs/briefs/ovn.md >/dev/null 2>&1; mkb ovm 'docs/'
    JARVIS_SPAWN_WAIT=3 $J spawn handoffs/briefs/ovm.md >/dev/null 2>&1; check "a process the host leaves running doesn't hold the spawn lease" $?
    [ -s "$bgp" ] && kill "$(cat "$bgp")" 2>/dev/null
    $J lock spawn -- true >/dev/null 2>&1; [ $? = 2 ]; check "lock class 'spawn' is reserved" $?
    # the leased part's own exit (the conf line runs only in it) vs a lease never taken
    fresh; mkb ovn 'docs/'; cp handoffs/jarvis.conf "$tmp/conf.ov"; nok=0
    for c in 2 7; do
      cp "$tmp/conf.ov" handoffs/jarvis.conf; echo "[ -z \"\${JARVIS_SPAWN_LEASE:-}\" ] || { echo 'leased part: no' >&2; exit $c; }" >> handoffs/jarvis.conf
      out=$($J spawn handoffs/briefs/ovn.md 2>&1); rc=$?
      [ $rc = $c ] && printf '%s' "$out" | grep -qx 'leased part: no' && ! printf '%s' "$out" | grep -q 'spawn lease' || nok=1
    done; check "the leased part exiting 2 or more: its message and code, no lease error" $nok
    cp "$tmp/conf.ov" handoffs/jarvis.conf
    out=$(JARVIS_LOCK_DIR=/dev/null/locks $J spawn handoffs/briefs/ovn.md 2>&1); rc=$?
    [ $rc = 1 ] && printf '%s' "$out" | grep -q "can't take the spawn lease of this checkout in /dev/null/locks (exit [0-9]*): spawn refused" && ! grep -q 'agents create' "$FAKE_LOG"
    check "…a lease that can't be taken still says so" $?
  ) | tee "$tmp/ov.out"
  n=$(grep -c '^  FAIL' "$tmp/ov.out"); fails=$((fails + n))
elif picked "spawn overlap"; then
  echo "spawn overlap: skipped (jq, perl or python3 not installed)"
fi

# Two helpers of bin/jarvis, run on their own from the template's source: the OpenCode
# plugin's URL in a launch line (a checkout path with a space, # ? and %), and which
# handoffs count for a run's brief.
if want "launch URL and handoff_since"; then
  echo "launch URL and handoff_since"
  fn() { awk -v n="$1" 'index($0, n "() {") == 1 {p=1; one = /\}( *#.*)?$/} p {print} p && (one || /^}$/) {exit}' "$jbin" "${jbin%/*}/lib"/*.sh; }  # a function of the script or its lib/, whole
  jbin="$here/../plugins/jarvis/skills/setup/templates/handoffs/bin/jarvis"
  if command -v node >/dev/null 2>&1; then
    # shellcheck disable=SC2034 # the variables are read by the functions eval'd inside
    (
      ROOT="$tmp/we ird#q?p%25/repo"; H=handoffs; STATE=$H/.jarvis; BIN=$H/bin; SPAWN_BRIEF=handoffs/briefs/x.md
      mkdir -p "$ROOT/$STATE/launch" && cd "$ROOT" || exit 1
      eval "$(fn tmux_sq)"; eval "$(fn url_path)"; eval "$(fn tmux_opencode_plugin)"; eval "$(fn tmux_event_lines)"
      tmux_event_lines opencode > "$tmp/oc-line.sh"
      unset OPENCODE_CONFIG_CONTENT; . "$tmp/oc-line.sh"
      got=$(node --input-type=module -e '
        import { fileURLToPath } from "node:url";
        const u = JSON.parse(process.env.OPENCODE_CONFIG_CONTENT).plugin[0];
        const m = await import(u);
        console.log(fileURLToPath(u) + "|" + typeof m.JarvisEvents);')
      [ "$got" = "$ROOT/$STATE/launch/opencode-events.js|function" ]
      check "opencode plugin URL: a checkout path with a space, #, ? and % loads the plugin file" $?
    ) | tee "$tmp/ocurl.out"
    n=$(grep -c '^  FAIL' "$tmp/ocurl.out"); fails=$((fails + n))
  else
    echo "  (plugin URL check skipped: no node)"
  fi
  (
    eval "$(fn url_path)"
    tb=$(printf '\t'); cr=$(printf '\r'); lf='
'
    [ "$(url_path "/a${tb}b")" = "/a%09b" ] && [ "$(url_path "/a${cr}b")" = "/a%0Db" ] \
      && [ "$(url_path "/a${lf}b")" = "/a%0Ab" ] && [ "$(url_path "/a b#c?d%e")" = "/a%20b%23c%3Fd%25e" ]
    check "url_path: a tab, CR and LF are percent-encoded, % first (no %25 of the new %0A)" $?
  ) | tee "$tmp/up.out"
  n=$(grep -c '^  FAIL' "$tmp/up.out"); fails=$((fails + n))
  # shellcheck disable=SC2034 # the variables are read by the functions eval'd inside
  (
    ROOT="$tmp/hs/repo"; ROOTP=$ROOT; H=handoffs
    mkdir -p "$ROOT/$H" && cd "$ROOT" || exit 1
    eval "$(fn field)"; eval "$(fn mtime)"; eval "$(fn handoff_since)"
    hs() { # $1 = the handoff's brief: value; true when it counts for handoffs/briefs/x.md
      printf '# t\nstatus: done\nbrief: %s\n' "$1" > "$H/2026-10-20-1200-h.md"; handoff_since handoffs/briefs/x.md 0
    }
    hs handoffs/briefs/x.md && hs ./handoffs/briefs/x.md && hs "\`handoffs/briefs/x.md\` (rerun)"
    check "handoff_since: the repo-relative path, with ./ or a note, counts" $?
    hs "$ROOT/handoffs/briefs/x.md" && hs "$ROOT/handoffs/briefs/x.md (rerun)" && hs "/handoffs/briefs/x.md"
    check "…an absolute path under the checkout counts, and a leading / alone" $?
    ! hs handoffs/briefs/x.md.old && ! hs "$ROOT/handoffs/briefs/x.md.old" && ! hs handoffs/briefs/y.md \
      && ! hs "$ROOT/handoffs/briefs/y.md" && ! hs "$tmp/other/repo/handoffs/briefs/x.md"
    check "…x.md.old, another brief and another checkout's path don't" $?
    hs "//handoffs/briefs/x.md" && hs "//handoffs/briefs/x.md (rerun)"
    check "…a doubled leading // counts like a single one" $?
    # ROOT is a symlink to the real directory; ROOTP, as pwd -P names it, is the real one
    ln -s "$ROOT" "$tmp/hs/link" && ROOT="$tmp/hs/link" && ROOTP=$(cd "$tmp/hs/repo" && pwd -P)
    hs "$ROOTP/handoffs/briefs/x.md" && hs "$ROOTP/handoffs/briefs/x.md (rerun)" && ! hs "$ROOTP/handoffs/briefs/x.md.old" \
      && ! hs "$ROOTP/handoffs/briefs/y.md" && hs "$ROOT/handoffs/briefs/x.md"
    check "…where ROOT and ROOTP differ, the ROOTP spelling counts on its own" $?
  ) | tee "$tmp/hs.out"
  n=$(grep -c '^  FAIL' "$tmp/hs.out"); fails=$((fails + n))
fi

# bin/jarvis sources lib/ from beside its real file: called through symlinks that live
# elsewhere (no lib/ next to them) and by a relative path, it still finds it; with no
# lib/ at all, commands stop with a pointer to setup and the hooks' fast paths stay silent.
if want "lib/ beside bin/jarvis"; then
  echo "lib/ beside bin/jarvis"
  (
    tpl="$here/../plugins/jarvis/skills/setup/templates"; lr="$tmp/lr/repo"; export JARVIS_HOME="$tmp/lr/jh"
    mkdir -p "$lr/sub" "$tmp/lr/links" "$JARVIS_HOME" && cd "$lr" || exit 1
    git init -q && cp -R "$tpl/handoffs" . \
      && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    now=$(date +%s)
    echo "{\"five_hour\":{\"used_percentage\":30,\"resets_at\":$((now + 2 * 3600))},\"ts\":$now}" > "$JARVIS_HOME/usage.json"
    ln -s ../repo/handoffs/bin/jarvis "$tmp/lr/links/rel"; ln -s "$lr/handoffs/bin/jarvis" "$tmp/lr/links/abs"
    ln -s rel "$tmp/lr/links/rel2"
    for l in rel abs rel2; do
      out=$(cd sub && "$BASH" "$tmp/lr/links/$l" band 2>&1); rc=$?
      [ $rc = 0 ] && printf '%s' "$out" | grep -Eq '^(green|amber|red) '; check "band through the $l symlink, from a subdirectory: lib/ found beside the real file" $?
    done
    out=$(cd handoffs && "$BASH" bin/jarvis band 2>&1); rc=$?
    [ $rc = 0 ] && printf '%s' "$out" | grep -Eq '^(green|amber|red) '; check "band as bin/jarvis from handoffs/" $?
    # the Python core rides along in lib/jarvis_core/: launched, its config round-tripped through one _bridge call
    for l in rel abs rel2; do
      out=$(cd sub && "$BASH" "$tmp/lr/links/$l" _core selfcheck 2>&1); rc=$?
      [ $rc = 0 ] && printf '%s\n' "$out" | grep -q "^package: $(pwd -P)/handoffs/bin/lib/jarvis_core\$" && printf '%s\n' "$out" | tail -n 1 | grep -qx 'selfcheck: ok'
      check "_core selfcheck through the $l symlink, from a subdirectory: the core beside the real file" $?
    done
    out=$(cd handoffs && "$BASH" bin/jarvis _core selfcheck 2>&1); rc=$?
    [ $rc = 0 ] && printf '%s\n' "$out" | grep -q '^config: [0-9]* settings, the same in a fresh bash through the bridge'; check "_core selfcheck as bin/jarvis from handoffs/" $?
    [ -z "$(find "$lr/handoffs" -name __pycache__)" ]; check "…and no __pycache__ written anywhere" $?
    rm -rf handoffs/bin/lib
    out=$("$BASH" handoffs/bin/jarvis status 2>&1); rc=$?
    [ $rc = 1 ] && [ "$out" = "jarvis: no $PWD/handoffs/bin/lib/ beside bin/jarvis — re-run jarvis:setup" ]
    check "no lib/: status exits 1, pointing at jarvis:setup" $?
    out=$(echo '{"hook_event_name":"Stop"}' | JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/x.md "$BASH" handoffs/bin/jarvis hook event stop 2>&1); rc=$?
    [ $rc = 0 ] && [ -z "$out" ]; check "no lib/: hook event stop exits 0, silent" $?
    out=$(echo '{"tool_name":"Edit","tool_input":{"file_path":"app.txt"}}' | "$BASH" handoffs/bin/jarvis hook pretool 2>&1); rc=$?
    [ $rc = 0 ] && [ -z "$out" ]; check "no lib/: hook pretool on other input exits 0, silent" $?
    err=$(echo '{"prompt":"hi"}' | "$BASH" handoffs/bin/jarvis hook prompt 2>&1 >/dev/null); rc=$?
    [ $rc = 1 ] && printf '%s' "$err" | grep -q 're-run jarvis:setup$'; check "no lib/: hook prompt exits 1, the message on stderr" $?
  ) | tee "$tmp/lib.out"
  n=$(grep -c '^  FAIL' "$tmp/lib.out"); fails=$((fails + n))
fi

# The tmux host, on a tmux server of its own (its own socket), with a stand-in
# agent that echoes its launch and each line typed into it. The user's tmux
# sessions are never touched.
if want "tmux host" && command -v tmux >/dev/null 2>&1 && command -v jq >/dev/null 2>&1; then
  echo "tmux host"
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
    T send %1 "Answers: 1. yes
2. no" && poll shows 5 '^got: Answers: 1\. yes 2\. no$'; check "send types one line and presses Enter" $?
    T send %1 --keys "a,b,enter" && poll shows 5 '^got: ab$'; check "send --keys presses keys" $?
    T close %0 >/dev/null 2>&1; [ $? = 1 ] && tmux -L "$sock" list-panes -a -F '#{pane_id}' | grep -qx %0; check "close refuses a pane Jarvis didn't open" $?
    T send %1 --keys ctrl+d && poll shows 3 'exited (0)'; check "an agent that exits leaves its window up" $?
    printf '# done\nstatus: done\nbrief: handoffs/briefs/2026-10-20-1200-tw.md\nagent: fake m1\n\n## Files\n- note.txt\n' > handoffs/htw.md
    T watch --once | grep -q 'woke Jarvis: handoff handoffs/htw.md'; check "the watcher wakes Jarvis's pane" $?
    T merge handoffs/htw.md --no-push | grep -q 'closed %1' && ! tmux -L "$sock" list-panes -a -F '#{pane_id}' | grep -qx %1; check "merge closes the worker's window" $?
    env -u SUPERSET_WORKSPACE_ID -u TMUX -u TMUX_PANE handoffs/bin/jarvis read %1 >/dev/null 2>&1; [ $? = 1 ]; check "with no host, jarvis says so" $?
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
    if command -v node >/dev/null 2>&1; then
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
      printf '#!/bin/sh\nexec node "%s/oc-driver.mjs"\n' "$fb" > "$fb/opencode"; chmod +x "$fb/opencode"
      printf '# o\nworker: opencode\nmodel: \neffort: \nstarted: <x>\n' > handoffs/briefs/2026-10-20-1200-to.md
      to=$(JARVIS_HOME="$tmp/jh-to" T spawn handoffs/briefs/2026-10-20-1200-to.md 2>/dev/null | sed -n 's/^spawned \([^ ]*\) .*/\1/p')
      grep -q '^\[ -n "${OPENCODE_CONFIG_CONTENT:-}" \] || export OPENCODE_CONFIG_CONTENT=' handoffs/.jarvis/launch/to.sh \
        && [ -f handoffs/.jarvis/launch/opencode-events.js ] && grep -q "jarvis' hook event ended </dev/null$" handoffs/.jarvis/launch/to.sh
      check "spawn on tmux: an OpenCode worker gets the events plugin through OPENCODE_CONFIG_CONTENT, and ended after it exits" $?
      oc_done() { [ "$(evs 2026-10-20-1200-to)" = 'working: stop: working: permission: waiting: stop: ended: ' ]; }
      [ -n "$to" ] && poll oc_done && shows_t "$to" '^fake opencode plugin: on' \
        && [ "$(jq -r .run "handoffs/.jarvis/events/2026-10-20-1200-to.jsonl" | sort -u)" = "$to" ]
      check "…the plugin maps busy, idle, permission and question (a subagent's ignored) and the exit is ended" $?
      ! grep -q 'export JARVIS_ROLE\|OPENCODE_CONFIG_CONTENT\|^codex()\|^agy()' handoffs/.jarvis/launch/tw.sh; check "…another agent gets none of them" $?
    else
      echo "  (OpenCode plugin checks skipped: no node)"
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
    tmux -L "$sock" kill-server
    rm -f "${tenv%%,*}"
  ) | tee "$tmp/tmux.out"
  n=$(grep -c '^  FAIL' "$tmp/tmux.out"); fails=$((fails + n))
elif picked "tmux host"; then
  echo "tmux host: skipped (tmux or jq not installed)"
fi

# The Ultron host, on a daemon of its own (its own ULTRON_HOME and socket) with a
# stand-in `claude` first on its PATH. A running Ultron is never touched. Needs an
# `ultron` binary: on PATH, or ULTRON_BIN=<path>.
ub=${ULTRON_BIN:-$(command -v ultron 2>/dev/null)}
if want "ultron host" && [ -n "$ub" ] && command -v jq >/dev/null 2>&1; then
  echo "ultron host"
  ux="$tmp/ux"; mkdir -p "$ux/home/bin" "$ux/shim" "$ux/repo"
  (
    cp "$ub" "$ux/home/bin/ultron"
    # shellcheck disable=SC2016
    printf '%s\n' '#!/bin/sh' 'm=""; p=""; while [ $# -gt 0 ]; do [ "$1" = --model ] && m=$2; p=$1; shift; done' \
      'echo "fake model=$m"; echo "prompt=$p"; while read -r l; do echo "got: $l"; done' > "$ux/shim/claude"
    chmod +x "$ux/shim/claude"
    export ULTRON_HOME="$ux/home" ULTRON_SOCKET="$ux/u.sock" PATH="$ux/home/bin:$ux/shim:$PATH"
    cd "$ux/repo" || exit 1
    git init -q && git commit -q --allow-empty -m init
    cp -R "$tpl/handoffs" . && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    rm -f handoffs/bin/jev.sh; printf '%s\n' 'JARVIS_PUSH=0' 'JARVIS_BATCH_SEC=0' >> handoffs/jarvis.conf
    printf '# u\nworker: claude\nmodel: claude-haiku-5-5\neffort: low\nstarted: <x>\n' > handoffs/briefs/2026-10-20-1200-uw.md
    git add -A && git commit -q -m setup
    ultron daemon run > "$ux/daemon.log" 2>&1 &
    for _ in $(seq 40); do ultron daemon status --json 2>/dev/null | grep -q '"pid"' && break; sleep 0.25; done
    ultron project add . --json >/dev/null
    J=$(ultron agent spawn --agent claude --role jarvis --transport pty --title jarvis --prompt "be jarvis" --json | jq -r .id)
    U() { env -u SUPERSET_WORKSPACE_ID -u SUPERSET_TERMINAL_ID -u TMUX -u TMUX_PANE ULTRON_SESSION_ID="$J" handoffs/bin/jarvis "$@"; }

    U start >/dev/null && grep -qx "Jarvis session: $J" handoffs/OPEN.md; check "start records the Ultron session" $?
    echo hi > note.txt
    U spawn handoffs/briefs/2026-10-20-1200-uw.md --attach note.txt >/dev/null
    W=$(grep -o 'term s_[0-9a-f]*' handoffs/OPEN.md | head -n 1 | cut -d' ' -f2)
    [ -n "$W" ] && [ "$(ultron term get "$W" --json | jq -r '.title + " " + .role')" = "uw worker" ]; check "spawn starts a worker session titled after the brief" $?
    sleep 1
    U read "$W" 20 | grep -q '^fake model=claude-haiku-5-5'; check "read shows the screen; the model reaches the agent" $?
    U read "$W" 40 | grep -q 'note.txt'; check "--attach hands the file over" $?
    U send "$W" "Answers: 1. yes
2. no" && sleep 1 && U read "$W" 5 | grep -q '^got: Answers: 1. yes 2. no *$'; check "send types one line and presses Enter" $?
    U send "$W" --keys "a,b,enter" && sleep 1 && U read "$W" 5 | grep -q '^got: ab *$'; check "send --keys presses keys" $?
    printf '# done\nstatus: done\nbrief: handoffs/briefs/2026-10-20-1200-uw.md\nagent: claude\n\n## Files\n- note.txt\n' > handoffs/hu.md
    U watch --once | grep -q 'woke Jarvis: handoff handoffs/hu.md' && sleep 1 && U read "$J" 5 | grep -q 'got: \[jarvis watch\] handoff'; check "the watcher wakes Jarvis's session" $?
    touch -t 202601010000 "$ux/old.jsonl"
    printf '{"transcript_path":"%s"}' "$ux/old.jsonl" > handoffs/.jarvis/session.json
    printf '# b\nstatus: blocked\nbrief: handoffs/briefs/x.md\n' > handoffs/hb.md
    U watch --once | grep -q 'cleared Jarvis' && ultron events --json 2>/dev/null | grep -q 'session.cleared'; check "after a long idle the watcher clears Jarvis with term clear" $?
    rm -f handoffs/hb.md
    U merge handoffs/hu.md --no-push | grep -q 'closed' && [ "$(ultron term get "$W" --json | jq -r .state)" = exited ]; check "merge closes the worker's session" $?
    ultron daemon stop --json >/dev/null 2>&1
  ) | tee "$tmp/ultron.out"
  n=$(grep -c '^  FAIL' "$tmp/ultron.out"); fails=$((fails + n))
elif picked "ultron host"; then
  echo "ultron host: skipped (no ultron binary: put it on PATH or set ULTRON_BIN; jq needed too)"
fi

# The Rex host, against a fake `rex` binary on PATH in a throwaway repo (offline, never
# touches a running Rex server).
if want "rex host (fake rex)" && command -v jq >/dev/null 2>&1; then
  echo "rex host (fake rex)"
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
    b=""; shift
    while [ $# -gt 0 ]; do
      case "$1" in -b|--block) b=$2; shift 2 ;; --) shift; break ;; -*) shift ;; *) break ;; esac
    done
    [ -n "$b" ] && printf '%s\n' "$*" >> "$REX_SCREENS/$b"
    ;;
  "send-key "*)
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

    out=$(R read "$W" 2)
    [ "$out" = "$(printf 'line3\nline4')" ]; check "read captures the block and honours the line count" $?

    R send "$W" "Answers: 1. yes
2. no" >/dev/null \
      && grep -q "rex send -b block:$W -- Answers: 1. yes 2. no" "$REX_LOG" \
      && grep -q "rex send-key -b block:$W enter" "$REX_LOG"
    check "send flattens newlines, types text and presses Enter" $?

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
elif picked "rex host (fake rex)"; then
  echo "rex host: skipped (jq not installed)"
fi

# jarvis models: what each agent CLI offers, the tier map, check/accept/ignore, the status
# line and its background refresh, against fake claude/codex/agy/opencode on a PATH that
# hides the real ones (they'd go to the network).
if want "jarvis models (fake CLIs)"; then
  echo "jarvis models (fake CLIs)"
  (
    tpl="$here/../plugins/jarvis/skills/setup/templates"; mr="$tmp/mr"; md="$tmp/mr-cli"; mb="$tmp/mr-bin"
    mkdir -p "$mr" "$md" "$mb" && cd "$mr" || exit 1
    for t in git jq perl python3; do c=$(command -v "$t") && ln -s "$c" "$mb/$t"; done
    ln -s "$BASH" "$mb/bash"
    export PATH="$md:$mb:/usr/bin:/bin:/usr/sbin:/sbin" MD="$md" JARVIS_MODELS_REFRESH_H=0
    git init -q && cp -R "$tpl/handoffs" . \
      && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    mkdir -p handoffs/.jarvis
    fclaude() { printf '#!/bin/sh\n# ships with: %s\nexit 0\n' "$*" > "$md/claude"; chmod +x "$md/claude"; }
    fclaude '"claude-opus-5-5" "claude-sonnet-5-5" "claude-haiku-5-5" "claude-fable-5-1" "claude-opus-4-8" "claude-opus-4-20250514"'
    printf '#!/bin/sh\n[ "$1 $2" = "debug models" ] && cat "$MD/codex.json"\n' > "$md/codex"
    printf '#!/bin/sh\n[ "$1" = models ] || exit 2\necho "Fetching available models..." >&2\n[ -f "$MD/agy.sleep" ] && sleep "$(cat "$MD/agy.sleep")"\necho ran >> "$MD/agy.ran"\ncat "$MD/agy.ids"\n' > "$md/agy"
    printf '#!/bin/sh\n[ "$1" = models ] || exit 2\n[ -f "$MD/opencode.fail" ] && exit 1\ncat "$MD/opencode.ids"\n' > "$md/opencode"
    chmod +x "$md/codex" "$md/agy" "$md/opencode"
    cjson() { printf '{"models":['; for s in "$@"; do printf '%s{"slug":"%s","visibility":"%s"}' "${sep:-}" "${s%:*}" "${s#*:}"; sep=,; done; printf ']}\n'; sep=; }
    cjson gpt-reserve:hide gpt-6-astra:list gpt-6-sol:list gpt-5.6-sol:list gpt-5.6-terra:list gpt-5.6-luna:list > "$md/codex.json"
    printf 'gemini-4-neon-high\tGemini 4 Neon (High)\ngemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\ngemini-4-carbon-high\tGemini 4 Carbon (High)\n' > "$md/agy.ids"
    printf 'opencode/beam-free\nopencode/iceman-free\n' > "$md/opencode.ids"
    J=handoffs/bin/jarvis
    row() { printf '%s\n' "$out" | grep -Eq "^  $1 +$2\$"; }

    out=$($J models 2>&1); rc=$?
    [ $rc = 0 ] && for c in claude codex opencode agy; do printf '%s\n' "$out" | grep -q "^$c — " || exit 1; done; check "models: a section per installed CLI" $?
    printf '%s\n' "$out" | grep -qx 'claude — ids found in the installed Claude Code; nothing called' \
      && ! printf '%s\n' "$out" | grep -q 20250514 && ! printf '%s\n' "$out" | grep -q gpt-reserve; check "…claude's ids read from the program (dated ids aside), codex's hidden ones left out" $?
    row claude-opus-5-5 'top, workhorse' && row claude-sonnet-5-5 light && row claude-haiku-5-5 trivial \
      && row gpt-6-astra top && row gpt-5.6-sol workhorse && row gpt-5.6-terra light && row gpt-5.6-luna trivial \
      && row gemini-4-neon-high workhorse; check "…each mapped id shows its tiers from the default map" $?
    row claude-fable-5-1 'gated: jarvis fable allow'; check "…Fable is listed as gated" $?
    row gpt-6-sol 'new — suggest tier workhorse\?' && row claude-opus-4-8 unmapped && row gemini-4-neon-xhigh unmapped \
      && row opencode/beam-free unmapped; check "…first listing is a quiet baseline: only a newer version of a mapped family is new" $?
    out=$($J models check 2>&1); rc=$?
    [ $rc = 0 ] && [ "$out" = "new: codex gpt-6-sol — suggest tier workhorse?" ]; check "check: only the change, exit 0" $?

    # a release on every CLI, one removed, one Fable
    fclaude '"claude-opus-5-5" "claude-opus-6" "claude-sonnet-5-5" "claude-haiku-5-5" "claude-fable-5-1" "claude-fable-6" "claude-opus-4-8"'
    cjson gpt-6-astra:list gpt-6-sol:list gpt-5.6-sol:list gpt-5.6-luna:list > "$md/codex.json"
    printf 'gemini-5-neon-high\tx\ngemini-5-neon-low\tx\ngemini-4-neon-high\tx\ngemini-4-neon-xhigh\tx\ngemini-4-carbon-high\tx\n' > "$md/agy.ids"
    printf 'opencode/beam-free\nopencode/iceman-free\nopencode/tidepool-free\n' > "$md/opencode.ids"
    out=$($J models check 2>&1); rc=$?
    exp='new: claude claude-fable-6 — gated: jarvis fable allow
new: claude claude-opus-6 — suggest tier top,workhorse?
new: codex gpt-6-sol — suggest tier workhorse?
new: opencode opencode/tidepool-free — suggest tier free?
new: agy gemini-5-neon-high — suggest tier workhorse?
new: agy gemini-5-neon-low — suggest ignore? (no mapped family)
gone: codex gpt-5.6-terra — still mapped to light in jarvis.conf; accept a replacement'
    [ $rc = 0 ] && [ "$out" = "$exp" ]; check "check: new ids with a suggested tier, Fable gated, a gone mapped id" $?
    [ "$out" = "$exp" ] || printf '%s\n' "$out" | sed 's/^/        /'
    out=$($J models check 2>&1)
    [ "$(printf '%s\n' "$out" | grep -c '^new: ')" = 6 ] && ! printf '%s\n' "$out" | grep -q '^gone: '; check "check again: new lines repeat until dealt with, a gone line is said once" $?
    n0=$(wc -l < "$md/agy.ran"); out=$($J status 2>&1); rc=$?
    [ $rc = 0 ] && printf '%s\n' "$out" | grep -qx 'models: 6 new — jarvis models check' && [ "$(wc -l < "$md/agy.ran")" = "$n0" ]
    check "status: one models line; with JARVIS_MODELS_REFRESH_H=0 it lists nothing itself" $?

    out=$($J models accept codex gpt-6-sol --tier workhorse 2>&1); rc=$?
    [ $rc = 0 ] && [ "$(grep -c '^JARVIS_TIER_workhorse_codex=' handoffs/jarvis.conf)" = 1 ] && grep -qx 'JARVIS_TIER_workhorse_codex=gpt-6-sol' handoffs/jarvis.conf \
      && printf '%s\n' "$out" | grep -q '(was gpt-5.6-sol)'; check "accept: writes one JARVIS_TIER line into jarvis.conf" $?
    $J models accept codex gpt-6-astra --tier workhorse >/dev/null 2>&1 && $J models accept codex gpt-6-sol --tier workhorse,light >/dev/null 2>&1
    [ "$(grep -c '^JARVIS_TIER_workhorse_codex=' handoffs/jarvis.conf)" = 1 ] && grep -qx 'JARVIS_TIER_workhorse_codex=gpt-6-sol' handoffs/jarvis.conf \
      && grep -qx 'JARVIS_TIER_light_codex=gpt-6-sol' handoffs/jarvis.conf; check "…replaces the line, never adds a second; a comma list sets several tiers" $?
    $J models ignore agy gemini-5-neon-low >/dev/null 2>&1; check "ignore exits 0" $?
    out=$($J models check 2>&1)
    ! printf '%s\n' "$out" | grep -Eq 'gpt-6-sol|gemini-5-neon-low' && printf '%s\n' "$out" | grep -q '^new: agy gemini-5-neon-high'; check "…accepted and ignored ids are seen: check stops suggesting them" $?
    out=$($J models 2>&1); row gemini-5-neon-low unmapped && row gpt-6-sol 'workhorse, light'; check "…and models lists them as unmapped / by their new tiers" $?
    cp handoffs/jarvis.conf "$tmp/mr.conf"
    out=$($J models accept claude claude-fable-6 --tier top 2>&1); rc=$?
    [ $rc = 1 ] && printf '%s\n' "$out" | grep -q 'jarvis fable allow' && cmp -s handoffs/jarvis.conf "$tmp/mr.conf"; check "accept refuses a Fable id, jarvis.conf untouched" $?
    $J models accept claude claude-opus-6 --tier huge >/dev/null 2>&1; [ $? = 2 ] && cmp -s handoffs/jarvis.conf "$tmp/mr.conf"; check "accept refuses an unknown tier" $?
    $J models accept nope x --tier top >/dev/null 2>&1; [ $? = 2 ]; check "accept refuses an unknown CLI" $?

    : > "$md/opencode.fail"; out=$($J models check 2>&1); rc=$?
    [ $rc = 0 ] && ! printf '%s\n' "$out" | grep -q '^gone: opencode' && printf '%s\n' "$out" | grep -q '^note: opencode: couldn.t list now'; check "a CLI that fails to list: no gone lines, a note, exit 0" $?
    cp "$md/codex" "$tmp/codex.ok"; printf '#!/bin/sh\n[ "$1 $2" = "debug models" ] && exit 1\n' > "$md/codex"
    out=$($J models check 2>&1); rc=$?
    [ $rc = 0 ] && ! printf '%s\n' "$out" | grep -Eq '^(gone|new): codex' && printf '%s\n' "$out" | grep -q '^note: codex: couldn.t list now'; check "codex debug models fails with a saved list: kept, no gone/new lines, a note" $?
    cp handoffs/.jarvis/models.seen "$tmp/seen.keep"; grep -v '^codex	' "$tmp/seen.keep" > handoffs/.jarvis/models.seen
    out=$(JARVIS_MODELS_codex='gpt-6-sol' $J models 2>&1); rc=$?
    [ $rc = 0 ] && printf '%s\n' "$out" | grep -q '^codex — .*ids from JARVIS_MODELS_codex' && row gpt-6-astra top; check "…with nothing saved yet, the static JARVIS_MODELS_codex list is still the fallback" $?
    cp "$tmp/seen.keep" handoffs/.jarvis/models.seen; cp "$tmp/codex.ok" "$md/codex"; chmod +x "$md/codex"
    rm -f "$md/opencode.fail" "$md/agy"; out=$($J models 2>&1); rc=$?
    [ $rc = 0 ] && ! printf '%s\n' "$out" | grep -q '^agy' && ! $J models check 2>&1 | grep -q '^gone: agy'; check "a CLI that isn't installed is skipped silently, its ids kept" $?

    # the refresh from status: in the background, never waited on, at most every N hours
    printf 'gemini-6-neon-high\tx\n' > "$md/agy.ids"
    printf '#!/bin/sh\n[ "$1" = models ] || exit 2\nsleep 3\necho ran >> "$MD/agy.bg"\ncat "$MD/agy.ids"\n' > "$md/agy"; chmod +x "$md/agy"
    rm -f handoffs/.jarvis/models.checked; s=$(date +%s)
    out=$(JARVIS_MODELS_REFRESH_H=24 $J status 2>&1); rc=$?
    [ $rc = 0 ] && [ $(( $(date +%s) - s )) -lt 3 ] && [ -f handoffs/.jarvis/models.checked ]; check "status starts a refresh and doesn't wait for it" $?
    i=0; while [ $i -lt 100 ] && { [ ! -f "$md/agy.bg" ] || [ -d handoffs/.jarvis/models.lock ] || ! grep -q gemini-6-neon-high handoffs/.jarvis/models.seen; }; do sleep 0.2; i=$((i + 1)); done
    grep -q "gemini-6-neon-high$(printf '\t')new" handoffs/.jarvis/models.seen \
      && JARVIS_MODELS_REFRESH_H=24 $J status 2>&1 | grep -qx 'models: 4 new, 5 gone — jarvis models check'; check "…which records the new id for the next status" $?
    JARVIS_MODELS_REFRESH_H=24 $J status >/dev/null 2>&1; i=0; while [ $i -lt 20 ]; do sleep 0.2; i=$((i + 1)); done
    [ "$(wc -l < "$md/agy.bg" | tr -d ' ')" = 1 ]; check "…and not again within JARVIS_MODELS_REFRESH_H" $?
    printf 'garbage\n\n' > handoffs/.jarvis/models.seen; rm -f handoffs/.jarvis/models.checked; rm -f "$md/agy"
    printf '#!/bin/sh\nexit 1\n' > "$md/codex"
    JARVIS_MODELS_REFRESH_H=24 $J status >/dev/null 2>&1; check "status still exits 0 with a broken models.seen and failing CLIs" $?
    i=0; while [ $i -lt 50 ] && [ -d handoffs/.jarvis/models.lock ]; do sleep 0.2; i=$((i + 1)); done
  ) | tee "$tmp/models.out"
  n=$(grep -c '^  FAIL' "$tmp/models.out"); fails=$((fails + n))
fi

if want "brief template"; then
  echo "brief template"
  body=$(awk '/^```bash verify/ {on = 1; next} on && /^```/ {exit} on' "$here/../plugins/jarvis/skills/setup/templates/handoffs/briefs/TEMPLATE.md")
  printf '%s\n' "$body" | grep -qx '<.*>' && ! "$BASH" -n -c "$body" 2>/dev/null; check "its verify block is a placeholder bash won't run" $?
fi

# A child suite: $1 its section name, $2 its script in eval/, $3 the stem of its output file
suite() {
  want "$1" || return 0
  echo "$1"; "$BASH" "$here/$2" 2>&1 | tee "$tmp/$3.out"; grep -q "^${2%.sh}: all passed" "$tmp/$3.out" || { n=$(grep -c '^  FAIL' "$tmp/$3.out"); fails=$((fails + (n > 0 ? n : 1))); }
}
suite "jarvis lock (eval/locktest.sh)" locktest.sh lock
suite "merge --verify (eval/verifytest.sh)" verifytest.sh verify
suite "fable gate (eval/fabletest.sh)" fabletest.sh fable
suite "claude caps and band (eval/captest.sh)" captest.sh cap
suite "worker budgets (eval/budgettest.sh)" budgettest.sh budget
suite "jarvis usage (eval/usagetest.sh)" usagetest.sh usage
suite "installer (eval/installtest.sh)" installtest.sh install
suite "headless host (eval/headlesstest.sh)" headlesstest.sh headless
suite "watch wake delivery (eval/waketest.sh)" waketest.sh wake

# The Python core's unit and interop tests (lib/jarvis_core/), on this run's bash
if want "core_py (eval/core_py_test.py)"; then
  echo "core_py (eval/core_py_test.py)"
  if command -v python3 >/dev/null 2>&1; then
    CORE_TEST_BASH="$BASH" python3 -I -B "$here/core_py_test.py" > "$tmp/core_py.out" 2>&1; rc=$?
    tail -n 3 "$tmp/core_py.out" | sed 's/^/  /'
    [ $rc = 0 ] && grep -qx 'OK' "$tmp/core_py.out"; check "python3 -I -B eval/core_py_test.py passes" $?
    [ $rc = 0 ] || grep -E '^(FAIL|ERROR):' "$tmp/core_py.out" | sed 's/^/    /'
  else
    bad "no python3: Jarvis needs python3 3.9 or newer"
  fi
fi

# Keep setup's no-prompt surface equal to the security-reviewed command set.
if want "setup permission allowlist"; then
  echo "setup permission allowlist"
  python3 - "$tpl/.claude/settings.json" <<'PY'
import json, sys
allow = json.load(open(sys.argv[1], encoding="utf-8"))["permissions"]["allow"]
paths = ("handoffs/bin/jarvis ", "./handoffs/bin/jarvis ")
commands = ("start", "status", "band", "sessions", "resources", "doctor", "read *", "log *",
            "lessons status", "lessons show", "lessons show *", "usage")
expected = ["Bash(" + path + command + ")" for command in commands for path in paths]
raise SystemExit(0 if allow == expected else 1)
PY
  check "only reviewed Jarvis commands are allowed without a prompt, in both path spellings" $?
fi

# Nothing above (nor a developer's run) may leave python's cache in the templates: install.sh would skip it, but it must not exist
if want "no __pycache__ in the templates"; then
  echo "no __pycache__ in the templates"
  [ -z "$(find "$tpl" -name __pycache__ -o -name '*.pyc')" ]; check "find plugins/jarvis/skills/setup/templates -name __pycache__ is empty" $?
fi

[ -z "$list" ] || exit 0
rm -rf "$tmp"
echo; [ "$fails" = 0 ] && echo "selftest: all passed" || { echo "selftest: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
