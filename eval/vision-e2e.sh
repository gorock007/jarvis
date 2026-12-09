#!/usr/bin/env bash
# Vision's phase-1 definition of done (design.md items 1-9) and acceptance test 9, end to end:
# the real `vision` CLI (VISION_BIN, default `vision` on PATH; skipped when absent), the real
# bin/jarvis hooks and the jarvis:run playbook's exact commands, across two throwaway Jarvis
# projects A and B with JARVIS_VISION=1 and a temporary VISION_HOME. No model, no network.
# Not run by eval/selftest.sh: it needs a Vision checkout.
#
#   VISION_BIN=… eval/vision-e2e.sh --assume-promoted   items 1, 2, 3a, 5 (in A), 6, 7, 9, AT9
#   VISION_BIN=… eval/vision-e2e.sh setup               the same up to the user's promote, then
#   eval/vision-e2e.sh finish <state>                    3b, 4, 5, 6, 8, AT9 in three rounds
#
# promote, review and forget are the user's alone (item 7 checks the CLI and hook refuse
# them here), so setup and each finish round print the exact next command, with its
# VISION_HOME, for the user to type in their own terminal, then the finish command to resume.
# The state folder is removed after a passing last round and kept after a failure.
# shellcheck disable=SC2016,SC2034,SC2154,SC2319
set -u
set -o pipefail
{
entry_dir=$(cd "$(dirname "$0")" && pwd)
script="$entry_dir/$(basename "$0")"
mode=${1:---assume-promoted}
case "$mode" in setup|--assume-promoted) [ $# -le 1 ] || exit 2 ;; finish) [ $# = 2 ] || { echo 'usage: vision-e2e.sh finish <state-directory>'; exit 2; } ;; *) echo 'usage: vision-e2e.sh [setup|finish <state-directory>|--assume-promoted]'; exit 2 ;; esac
# selftest-lib isolates host/role routing. Preserve ALL caller agent indicators
# across that isolation, before running any CLI; never weaken Vision's guard.
guard_env=()
while IFS= read -r name; do
  case "$name" in CLAUDECODE|CLAUDE_CODE_*|CLAUDE_PID|ANTIGRAVITY_AGENT|GEMINI_CLI|OPENCODE*|CODEX_*) guard_env+=("$name=${!name}") ;; esac
done < <(compgen -e)
# shellcheck source=selftest-lib.sh
. "$entry_dir/selftest-lib.sh"
need jq python3 git
sb_env
# ${a[@]+…}: an empty array is unbound under set -u in bash 3.2 (stock macOS)
for saved in ${guard_env[@]+"${guard_env[@]}"}; do export "${saved?}"; done
# Additional guard marker makes the negative tests deterministic even when a
# human invokes the eval. Printed user commands never inherit this child env.
export CODEX_VISION_E2E=1 JARVIS_AGY_QUOTA_REFRESH_MIN=0
unset JARVIS_VISION JARVIS_VISION_BIN JARVIS_VISION_RECALL JARVIS_VISION_RECALL_TOKENS
vbin=${VISION_BIN:-vision}
if [ "$mode" = finish ]; then
  state=$(cd "$2" && pwd) || exit 2
  [ -f "$state/state.json" ] && [ -f "$state/vision-e2e-owned" ] || { echo 'Not a saved vision-e2e state'; exit 2; }
  vbin=$(jq -er .binary "$state/state.json") || exit 2
fi
vbin=$(command -v "$vbin" 2>/dev/null) || { echo 'vision-e2e: skipped (VISION_BIN / vision not installed)'; exit 0; }
[ -f "$vbin" ] && [ -x "$vbin" ] || { echo 'vision-e2e: skipped (Vision executable absent)'; exit 0; }
vbin=$(cd "$(dirname "$vbin")" && printf '%s/%s' "$(pwd)" "$(basename "$vbin")")
if [ "$mode" != finish ]; then
  state=$(mktemp -d "${TMPDIR:-/tmp}/vision-e2e.XXXXXX") || exit 1
  state=$(cd "$state" && pwd)
  chmod 700 "$state"
  : > "$state/vision-e2e-owned"
fi
export VISION_HOME="$state/store"
echo "vision-e2e: private state $state"
# The library's trap removes its separate harness tmp; persistent state is removed
# only after successful completion, never on a failed assertion or user pause.
stop_if_failed() { [ "$fails" = 0 ] || { echo "vision-e2e: $fails failed; retained $state"; exit 1; }; }
must() { "$@" || { bad "required command: $*"; stop_if_failed; }; }
vconf() {
  sed -i.bak '/^JARVIS_VISION/d' handoffs/jarvis.conf && rm -f handoffs/jarvis.conf.bak
  printf 'JARVIS_VISION=%s\nJARVIS_VISION_BIN=%q\n' "$1" "$2" >> handoffs/jarvis.conf
}
hp() {
  jq -nc --arg p "$1" --arg s "${2:-e2e-main}" --arg t "$state/transcript.jsonl" \
    '{hook_event_name:"UserPromptSubmit",session_id:$s,transcript_path:$t,prompt:$p}' | $J hook prompt
}
pretool() { jq -nc --arg c "$1" '{tool_name:"Bash",tool_input:{command:$c}}' | $J hook pretool; }
feedback_id() { $J vision pending --max 5 | sed -nE 's/^([0-9a-f]{64}) · .*/\1/p'; }
valid_id() { [[ $1 =~ ^m-[0-9a-f]{12}$ ]]; }
# Distinctive text lets AT9 catch any of the rule fields, source excerpts or relay
# answers. The synonym query occurs ONLY in concepts, not statement/condition.
statement='For identities, prefer ephemeral passes over durable secrets.'
condition='When designing the garnet identity boundary.'
concepts='credentials authentication login'
rationale='The garnet service needs short exposure windows.'
exceptions='The garnet offline recovery path is excluded.'
quote='Prefer ephemeral passes for the garnet service.'
message="Please correct the design. $quote Durable secrets linger too long."
local_statement='Keep the garnet archive on the local spindle.'
local_quote='The garnet archive must stay on the local spindle.'
override_statement='For the garnet kiosk, retain durable secrets offline.'
override_quote='This garnet kiosk needs durable secrets while offline.'
relay='V1 yes, keep this for the project.'
b_statement='Rotate the garnet kiosk badge keys every week.'
b_quote='Rotate the garnet kiosk badge keys weekly, please.'
patterns="$state/private-patterns"
printf '%s\n' "$statement" "$condition" "$concepts" "$rationale" "$exceptions" "$quote" "$message" \
  "$local_statement" "$local_quote" "$override_statement" "$override_quote" "$relay" "$b_statement" "$b_quote" > "$patterns"

save_state() {
  jq -n --arg binary "$vbin" --arg phase "$1" --arg main "$main_id" --arg local "$local_id" \
    --arg feedback "$main_feedback" --arg conflict "${conflict_id:-}" --arg b "$b_id" \
    '{binary:$binary,phase:$phase,main:$main,local:$local,feedback:$feedback,conflict:$conflict,b:$b}' > "$state/state.json"
}
# The playbook's question log: an ordinary question in full, a Vision candidate as label and id only.
log_questions() {
  printf 'Ordinary question: proceed with the exercise?\n' >> handoffs/.jarvis/questions.log
  printf '%s\n' "$@" >> handoffs/.jarvis/questions.log
}
# approve_new <session> <statement> <quote>: capture through the hook, propose and approve as the playbook does
approve_new() {
  local fb id
  must hp "$3" "$1" > "$state/$1-hook.txt"
  fb=$(feedback_id)
  id=$($J vision propose --from-feedback "$fb" --statement "$2" --rationale 'The garnet exercise needs it.' \
    --applies-when 'When handling garnet credentials.' --exceptions 'None in the garnet exercise.' --concepts "$concepts" \
    --quote "$3" --kind judgment --authority explicit_instruction) && valid_id "$id" || return 1
  log_questions "V1 $id"
  $J vision approve "$id" --relay "$relay" >/dev/null || return 1
  printf '%s\n' "$id"
}
user_command() { printf '  VISION_HOME=%q %q --repo-root %q' "$VISION_HOME" "$vbin" "$state/$1"; shift; printf ' %q' "$@"; printf '\n'; }
resume_command() { printf '  bash %q finish %q\n' "$script" "$state"; }
privacy() {
  local project rc
  for project in A B; do
    cd "$state/$project" || return 1
    # As Jarvis would: everything not ignored is committed, so git sees all it ever could.
    git add -A && { git diff --cached --quiet || git commit -qm 'Commit exercise state'; }
    check "AT9 $project: whole working tree committed" $?
    grep -R -q -F -f "$patterns" handoffs/.jarvis/vision/
    check "AT9 $project: control: private rule text does exist on disk, in the ignored sidecars" $?
    git grep -n -F -f "$patterns" > "$state/$project-grep.txt"; rc=$?
    [ "$rc" = 1 ]; check "AT9 $project: git grep contains no private fields, feedback or quotes" $?
    git log -p --all > "$state/$project-history.txt"; rc=$?
    [ "$rc" = 0 ] && ! grep -F -f "$patterns" "$state/$project-history.txt" >/dev/null
    check "AT9 $project: git log -p contains no private fields, feedback or quotes" $?
    git check-ignore -q handoffs/.jarvis/questions.log && git check-ignore -q handoffs/.jarvis/vision/probe.md
    check "AT9 $project: questions and sidecars are ignored" $?
  done
}
record_brief() {
  local brief=$1 line=$2
  printf '# Identity boundary exercise\n' > "handoffs/briefs/$brief.md"
  if [ -n "$line" ]; then
    printf '%s\n' "$line" | grep -Eq "^- Vision: m-[0-9a-f]{12}(, m-[0-9a-f]{12})* \(rules: handoffs/\.jarvis/vision/$brief.md\)$" || return 1
    printf '%s\n' "$line" >> "handoffs/briefs/$brief.md"
  fi
  # Commits exist only in throwaway fixture repos, to exercise actual git history.
  git add "handoffs/briefs/$brief.md" && git commit -qm 'Record exercise brief'
}
recall() { $J vision recall --task credentials --brief "handoffs/briefs/$1.md" --max-tokens 350; }
conflict() {
  local target=$1 original=$2 fb
  cd "$state/$target" || return 1
  must hp "$override_quote" e2e-override > "$state/override-hook.txt"
  fb=$(feedback_id)
  conflict_id=$($J vision propose --from-feedback "$fb" --statement "$override_statement" \
    --applies-when 'When the garnet kiosk is disconnected.' --concepts "$concepts" \
    --quote "$override_quote" --kind judgment --authority explicit_instruction --contradicts "$original")
  valid_id "$conflict_id" || { bad '5: override proposal'; stop_if_failed; }
  $J vision pending --max 5 > "$state/$target-conflict-pending.txt"
  log_questions "V1 $conflict_id"
  must $J vision approve "$conflict_id" --relay "$relay"
  $J vision show "$conflict_id" > "$state/conflict.json"
  jq -e --arg id "$original" '.status=="approved" and any(.links[]; .type=="contradicts" and .to_id==$id)' "$state/conflict.json" >/dev/null
  check "5: $target override records an approved contradiction" $?
  out=$(recall conflict); rc=$?
  [ "$rc" = 0 ] && [[ $out == *"$original"* ]] && [[ $out == *"$conflict_id"* ]] \
    && grep -q 'conflicts with:' handoffs/.jarvis/vision/conflict.md
  check "5: $target recall exposes both unresolved alternatives" $?
  must record_brief conflict "$out"
}

if [ "$mode" != finish ]; then
  : > "$state/transcript.jsonl"
  for project in A B; do
    must mkdir "$state/$project"
    cd "$state/$project" || exit 1
    must git init -q
    must cp -R "$tpl/handoffs" .
    sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    printf 'handoffs/.jarvis/\nhandoffs/.jev/\nhandoffs/jarvis.local.conf\n' > .gitignore
    printf 'JARVIS_AGY_QUOTA_REFRESH_MIN=0\n' >> handoffs/jarvis.conf
    # Baseline commit contains template files only, never generated private text.
    must git add -A
    must git commit -qm 'Initialize exercise'
    must $J start > "$state/$project-start.txt"
    must "$vbin" --repo-root "$PWD" enable > "$state/$project-enabled.txt"
    vconf 1 "$vbin"
  done
  cd "$state/A" || exit 1
  # Item 9 compares the same Jarvis checkout with its default, explicit off,
  # and missing executable. Dynamic status fields are stable within this fixture.
  sed -i.bak '/^JARVIS_VISION/d' handoffs/jarvis.conf; rm -f handoffs/jarvis.conf.bak
  clock='s/[0-9]+ (seconds?|minutes?) ago/<age> ago/; s/[0-9]+h[0-9]+m into the window, on pace for [0-9]+%/<window>/'
  for setting in default off missing; do
    case "$setting" in off) vconf 0 "$vbin" ;; missing) vconf 1 "$state/no-such-vision" ;; esac
    : > "$state/$setting-output"
    for prompt in 'ordinary baseline question' '/clear' '[jarvis watch] no change'; do
      hp "$prompt" "baseline-$setting" >> "$state/$setting-output" 2>&1
      printf 'hook-exit=%s\n' "$?" >> "$state/$setting-output"
    done
    pretool 'git status' >> "$state/$setting-output" 2>&1
    printf 'pretool-exit=%s\n' "$?" >> "$state/$setting-output"
    # Only the clock may differ: the last commit's age and the usage window's elapsed time.
    $J start 2>&1 | sed -E "$clock" >> "$state/$setting-output"
    printf 'start-exit=%s\n' "${PIPESTATUS[0]}" >> "$state/$setting-output"
    $J status 2>&1 | sed -E "$clock" >> "$state/$setting-output"
    printf 'status-exit=%s\n' "${PIPESTATUS[0]}" >> "$state/$setting-output"
  done
  cmp -s "$state/default-output" "$state/off-output" && cmp -s "$state/default-output" "$state/missing-output"
  check '9: default, JARVIS_VISION=0 and missing binary have identical prompts/start/status/pretool output and exits' $?
  vconf 1 "$vbin"
  # Read back with Vision on, so "nothing queued" is not just a missing binary answering.
  out=$($J vision pending --max 5); rc=$?
  [ "$rc" = 0 ] && [ -z "$(feedback_id)" ]; check '9: disabled/missing hooks queued no feedback (read back with Vision on)' $?
  out=$(hp "$message"); rc=$?
  main_feedback=$(feedback_id)
  [ "$rc" = 0 ] && [[ $main_feedback =~ ^[0-9a-f]{64}$ ]] && [[ $out == 'Vision: this message was queued as feedback'* ]]
  check '1: real Claude UserPromptSubmit hook captures A feedback automatically' $?
  must hp "$message" > "$state/repeat-hook.txt"
  [ "$(feedback_id)" = "$main_feedback" ]; check '1: repeated hook delivery is deduplicated' $?
  stop_if_failed
  main_id=$($J vision propose --from-feedback "$main_feedback" --statement "$statement" --rationale "$rationale" \
    --applies-when "$condition" --exceptions "$exceptions" --concepts "$concepts" --quote "$quote" \
    --kind judgment --authority explicit_instruction)
  valid_id "$main_id" && $J vision show "$main_id" > "$state/main.json" \
    && jq -e --arg q "$quote" --arg c "$concepts" '.scope=="project" and .status=="candidate" and .source_quote==$q and .concepts==$c' "$state/main.json" >/dev/null
  check '2: exact playbook proposal stores a conditional project candidate, concepts and user quote' $?
  $J vision pending --max 5 > "$state/grouped.txt"
  log_questions "V1 $main_id"
  grep -Fq "your words: \"$quote\"" "$state/grouped.txt" && grep -q '^V1 .*keep for this project?' "$state/grouped.txt" \
    && [ -z "$(feedback_id)" ] && grep -qx "V1 $main_id" handoffs/.jarvis/questions.log \
    && ! grep -q -F -f "$patterns" handoffs/.jarvis/questions.log
  check '3a: grouped V1 question cites the quote; question log holds its id only; feedback consumed' $?
  must $J vision approve "$main_id" --relay "$relay"
  $J vision show "$main_id" > "$state/approved.json"
  jq -e --arg relay "$relay" '.status=="approved" and .scope=="project" and any(.revisions[]; .actor=="jarvis-relay" and .relay_quote==$relay)' "$state/approved.json" >/dev/null
  check '3a: project approval preserves the verbatim grouped answer and relay actor' $?
  must hp "$local_quote" e2e-local > "$state/local-hook.txt"
  local_feedback=$(feedback_id)
  local_id=$($J vision propose --from-feedback "$local_feedback" --statement "$local_statement" --rationale 'Keep the garnet archive isolated.' \
    --applies-when 'When archiving garnet credentials.' --exceptions 'No garnet archive exceptions.' --concepts "$concepts" \
    --quote "$local_quote" --kind judgment --authority explicit_instruction)
  valid_id "$local_id" || { bad '6: project-only proposal'; stop_if_failed; }
  must $J vision approve "$local_id" --relay "$relay"
  out=$(recall origin); rc=$?
  [ "$rc" = 0 ] && [[ $out == *"$main_id"* ]] && [[ $out == *"$local_id"* ]]
  check '6: A positively recalls both approved project rules' $?
  must record_brief origin "$out"
  cd "$state/B" || exit 1
  b_id=$(approve_new e2e-b "$b_statement" "$b_quote")
  valid_id "$b_id" || { bad '6: B project rule'; stop_if_failed; }
  out=$(recall before); rc=$?
  [ "$rc" = 0 ] && [[ $out == *"$b_id"* ]] && [[ $out != *"$main_id"* ]] && [[ $out != *"$local_id"* ]] \
    && ! grep -Fq "$statement" handoffs/.jarvis/vision/before.md && ! grep -Fq "$local_statement" handoffs/.jarvis/vision/before.md
  check '6: B recalls its own rule on the same task, and neither A project rule' $?
  must record_brief before "$out"
  cd "$state/A" || exit 1
  for operation in review promote teach forget; do
    case "$operation" in
      review) args=(review) ;;
      promote) args=(promote "$main_id") ;;
      teach) args=(teach --scope personal --statement "$statement" --applies-when "$condition" --concepts "$concepts") ;;
      forget) args=(forget "$main_id") ;;
    esac
    "$vbin" --repo-root "$PWD" "${args[@]}" > "$state/guard-$operation.txt" 2>&1; rc=$?
    [ "$rc" = 3 ] && grep -q 'Gorock-only command refused' "$state/guard-$operation.txt"
    check "7: real CLI refuses $operation in the agent/non-TTY session" $?
  done
  for command in "vision review" "vision promote $main_id" 'vision teach --scope personal --statement example'; do
    pretool "$command" | jq -e '.hookSpecificOutput.permissionDecision=="deny"' >/dev/null
    check "7: real PreToolUse hook denies $command" $?
  done
  privacy
  stop_if_failed
  save_state promote
  if [ "$mode" = setup ]; then
    echo 'USER STEP: in your own interactive terminal, run this and answer y:'
    user_command A promote "$main_id"
    echo 'Then resume the eval:'; resume_command
    echo 'vision-e2e: setup passed; user promotion pending (state retained)'
    exit 0
  fi
  echo '  SKIP  3b/4/8: --assume-promoted does not create personal scope or test deletion'
  echo '  PART  5: recording a local conflict in A; cross-project override/review awaits the user path'
  conflict A "$main_id"
  privacy
  stop_if_failed
  cd "$entry_dir" || exit 1
  rm -rf "$state"
  st_done
  exit
fi

main_id=$(jq -er .main "$state/state.json"); local_id=$(jq -er .local "$state/state.json")
main_feedback=$(jq -er .feedback "$state/state.json"); phase=$(jq -er .phase "$state/state.json")
conflict_id=$(jq -r .conflict "$state/state.json"); b_id=$(jq -er .b "$state/state.json")
valid_id "$main_id" && valid_id "$local_id" && valid_id "$b_id" || exit 2
if [ "$phase" = promote ]; then
  cd "$state/A" || exit 1
  $J vision show "$main_id" > "$state/promoted.json"
  jq -e '.status=="approved" and .scope=="personal"' "$state/promoted.json" >/dev/null
  check '3b: user promoted the original rule to personal' $?
  stop_if_failed
  cd "$state/B" || exit 1
  out=$(recall matching); rc=$?
  [ "$rc" = 0 ] && [[ $out == *"$main_id"* ]] && [[ $out != *"$local_id"* ]] \
    && grep -Fq "$statement" handoffs/.jarvis/vision/matching.md \
    && git check-ignore -q handoffs/.jarvis/vision/matching.md
  check '4/6: B recalls personal rule through concepts-only synonym, into ignored sidecar; A-only rule excluded' $?
  must record_brief matching "$out"
  conflict B "$main_id"
  privacy
  stop_if_failed
  save_state review
  echo 'USER STEP: in your own interactive terminal, run this. At "Exception for this project, or change the rule?"'
  echo 'answer e; press Enter to skip any other offer:'
  user_command B review
  echo 'Then resume the eval:'; resume_command
  echo 'vision-e2e: cross-project checks passed; user review pending (state retained)'
  exit 0
fi
if [ "$phase" = review ]; then
  valid_id "$conflict_id" || exit 2
  cd "$state/B" || exit 1
  $J vision show "$conflict_id" > "$state/resolved.json"
  jq -e --arg id "$main_id" 'any(.links[]; .type=="exception_of" and .to_id==$id)' "$state/resolved.json" >/dev/null
  check '5: the user answered review'"'"'s "exception or change the rule" with an exception' $?
  out=$(recall resolved); rc=$?
  [ "$rc" = 0 ] && grep -Fq "[$conflict_id]" handoffs/.jarvis/vision/resolved.md \
    && grep -F "[$conflict_id]" handoffs/.jarvis/vision/resolved.md | grep -Fq "exception to: [$main_id]" \
    && ! grep -q 'conflicts with:' handoffs/.jarvis/vision/resolved.md
  check '5: B recall now shows the override as an exception, no unresolved conflict' $?
  must record_brief resolved "$out"
  privacy
  stop_if_failed
  save_state forget
  echo 'USER STEP: in your own interactive terminal, forget the original personal rule (answer y):'
  user_command A forget "$main_id"
  echo 'Then resume the eval:'; resume_command
  echo 'vision-e2e: review checks passed; user deletion pending (state retained)'
  exit 0
fi
[ "$phase" = forget ] || { echo 'Unknown saved phase'; exit 2; }
# Read-only inspection verifies erasure, not just an empty recall: every table (the FTS
# index's own included), then the raw bytes of every file in the store (database, WAL, queue).
python3 -I - "$VISION_HOME" "$main_id" "$statement" "$quote" <<'PY'
import sqlite3, sys
from pathlib import Path
home, mid, statement, quote = sys.argv[1:]
conn = sqlite3.connect((Path(home) / 'vision.db').as_uri() + '?mode=ro', uri=True)
assert conn.execute('select count(*) from memories where id=?', (mid,)).fetchone()[0] == 0
assert conn.execute('select count(*) from memory_revisions where memory_id=?', (mid,)).fetchone()[0] == 0
assert conn.execute('select count(*) from tombstones').fetchone()[0] > 0
for (table,) in conn.execute("select name from sqlite_master where type='table'").fetchall():
    for row in conn.execute('select * from "{}"'.format(table)):
        assert not any(statement in str(value) or quote in str(value) for value in row), table
conn.close()
for path in Path(home).rglob('*'):
    if path.is_file():
        data = path.read_bytes()
        assert statement.encode() not in data and quote.encode() not in data, path.name
PY
check '8: forget left no rule, revision, index entry or source text in the store; tombstones remain' $?
stop_if_failed
for project in A B; do
  cd "$state/$project" || exit 1
  ! grep -R -F -e "$statement" -e "$quote" handoffs/.jarvis/ >/dev/null
  check "8: nothing under $project's handoffs/.jarvis (sidecars, question log) holds the forgotten rule or quote" $?
  out=$(recall after); rc=$?
  [ "$rc" = 0 ] && [[ $out != *"$main_id"* ]]
  check "8: $project cannot recall the forgotten rule" $?
done
cd "$state/A" || exit 1
must hp "$message" > "$state/deleted-resend.txt"
[ -z "$(feedback_id)" ]; check '8: original hook resend cannot recreate forgotten source feedback' $?
# Also exercise statement tombstones with fresh captured feedback, not a DB write.
must hp "$message" e2e-new-session > "$state/deleted-new.txt"
new_feedback=$(feedback_id)
$J vision propose --from-feedback "$new_feedback" --statement "$statement" --rationale "$rationale" \
  --applies-when "$condition" --exceptions "$exceptions" --concepts "$concepts" --quote "$quote" \
  --kind judgment --authority explicit_instruction > "$state/recreate.txt" 2>&1; rc=$?
[ "$rc" = 1 ] && grep -q 'forgotten; cannot recreate' "$state/recreate.txt"
check '8: fresh feedback cannot recreate the forgotten statement' $?
[ -z "$new_feedback" ] || must $J vision feedback skip "$new_feedback"
privacy
stop_if_failed
cd "$entry_dir" || exit 1
rm -rf "$state"
st_done
exit
}
