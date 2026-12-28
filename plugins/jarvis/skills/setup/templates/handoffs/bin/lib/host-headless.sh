# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.

# headless: no terminal at all. Each worker turn is one noninteractive CLI process
# (claude -p, codex exec, opencode run, agy -p) under a small detached supervisor,
# handoffs/bin/jarvis-headless.py, which keeps the run's state, log and events under
# handoffs/.jarvis/headless/<run>/. A run (hl-<16 hex>) is the logical worker: it stays
# open, readable and listed after its process exits, as a tmux window does, until merge
# or close. An invocation is one process of it. `send` resumes the same conversation in
# the next invocation once the last one has exited (refused, busy, while it runs: nothing
# is typed into a live turn); `send --keys esc` interrupts the running one. The lead
# stays in the user's own terminal or ADE ("Jarvis session: external" in OPEN.md): the
# watcher keeps its alerts for jarvis status and `jarvis watch --ack`, instead of typing
# them in. Needs python3, perl and jq. The worker's argv is the helper's fixed adapter,
# not JARVIS_AGENT_<cli>, which stays the terminal hosts' launch line.

hl_id() { # $1 = a headless run id: hl-<16 hex>
  case "$1" in hl-????????????????) case "${1#hl-}" in *[!0-9a-f]*) return 1 ;; esac ;; *) return 1 ;; esac
}

hl_py() { # the helper beside the bin/jarvis that runs (lib/'s parent), else this checkout's copy
  local p=${JARVIS_LIB%/lib}/jarvis-headless.py
  [ -f "$p" ] || p="$ROOT/$BIN/jarvis-headless.py"
  printf '%s' "$p"
}

hl() { # $1 = subcommand, then its flags: the helper on this checkout; its JSON (read: the log) on stdout
  local sub=$1
  shift
  python3 -I "$(hl_py)" "$sub" --root "$ROOTP" "$@"
}

hl_val() { # $1 = the helper's JSON, $2 = a jq path: its value as text, empty for null
  printf '%s' "$1" | jq -r "($2) | if . == null then \"\" else tostring end" 2>/dev/null
}

hl_msg() { # $1 = the helper's JSON: its message, for an error line
  local m
  m=$(hl_val "$1" .message)
  printf '%s' "${m:-the headless helper gave no reason}"
}

hl_is() { # $1 = run: a headless run of this checkout (its record says so, or its state is here)
  hl_id "$1" || return 1
  [ "$(run_get "$1" host)" = headless ] || [ -f "$STATE/headless/$1/current.json" ]
}

headless_preflight() { # $1 = agent: what a headless launch needs, checked before anything is created
  local c
  for c in python3 perl jq; do
    have "$c" || { echo "headless needs $c on PATH (nothing launched)" >&2; return 1; }
  done
  [ -f "$(hl_py)" ] || { echo "no $(hl_py): re-run jarvis:setup, which copies jarvis-headless.py (nothing launched)" >&2; return 1; }
  case "$1" in
    claude|codex|opencode|agy) ;;
    *) echo "headless runs claude, codex, opencode and agy workers, not '$1': give that agent a host of its own (handoffs/bin/hosts/<name>.sh and JARVIS_HOST=<name>; see lib/hosts.sh)" >&2; return 1 ;;
  esac
  have "$1" || { echo "no $1 on PATH (nothing launched)" >&2; return 1; }
}

hl_settings() { # an authorized Fable launch (FABLE_LIFT=1): its allowlist as the file --settings takes; prints the path
  local f
  [ "${FABLE_LIFT:-0}" = 1 ] || return 0
  (umask 077; mkdir -p "$STATE/headless-fable") || return 1
  f="$ROOTP/$STATE/headless-fable/$(now).$$.json"
  (umask 077; printf '%s\n' "$FABLE_SETTINGS" > "$f") || return 1
  printf '%s' "$f"
}

# ---------------------------------------------------------------- the launch, in two stages

# Prepared, not started: a detached supervisor waits for activate (it gives up after 10 s)
# and nothing has run a model. Prints prepare's JSON: run, invocation, generation, session
# (Claude's allocated id), supervisor_pid/start, scratch, log, command.
hl_perms() { # the arguments that carry JARVIS_WORKER_PERMISSIONS to the helper, in HL_PERMS
  local p
  p=$(worker_perms) || return 1
  HL_PERMS=("--permissions=$p" "--deny=$JARVIS_WORKER_DENY")
}

headless_prepare() { # $1 agent, $2 model, $3 effort, $4 prompt, $5 brief, then attachments
  local agent=$1 model=$2 effort=$3 prompt=$4 brief=$5 a s
  shift 5
  headless_preflight "$agent" || return 1
  for a; do set -- "$@" "--attach=$a"; shift; done
  s=$(hl_settings) || { echo "can't write the Fable allowlist for --settings (nothing launched)" >&2; return 1; }
  hl_perms || return 1
  # --flag=value: a prompt or model that starts with - stays a value
  hl prepare "--agent=$agent" "--brief=$brief" ${model:+"--model=$model"} ${effort:+"--effort=$effort"} \
    ${s:+"--settings=$s"} "${HL_PERMS[@]}" "--prompt=$prompt" "$@" 2>/dev/null
}

headless_activate() { hl activate "--run=$1" "--generation=$2" 2>/dev/null; } # $1 run, $2 generation: the CLI started → cli_pid, cli_start
headless_abort() { hl abort "--run=$1" "--generation=$2" 2>/dev/null; }       # $1 run, $2 generation: a prepared invocation cancelled

# ---------------------------------------------------------------- the host contract

headless_self() { # a headless worker: its run; the lead has no terminal id here
  [ "${JARVIS_ROLE:-}" = worker ] && hl_id "${JARVIS_RUN:-}" && printf '%s' "$JARVIS_RUN"
  return 0
}

headless_spawn() { # prepare and activate in one, for a caller other than spawn (which records the run in between); prints the run id
  local out act run gen
  out=$(headless_prepare "$1" "$2" "$3" "$4" "${SPAWN_BRIEF:-$5}" "${@:6}") || { echo "$(hl_msg "$out")" >&2; return 1; }
  run=$(hl_val "$out" .run); gen=$(hl_val "$out" .generation)
  act=$(headless_activate "$run" "$gen") || { headless_abort "$run" "$gen" >/dev/null; echo "$(hl_msg "$act")" >&2; return 1; }
  echo "$run"
}

headless_run() { hl job-start "--name=$1" "--command=$2" 2>/dev/null; } # $1 name, $2 sh command: a logged plain-command job → its JSON

headless_list() { # the open runs (exited ones too, until closed), then the live jobs; fails when the helper can't be asked
  local out
  out=$(hl list 2>/dev/null) && [ "$(hl_val "$out" .ok)" = true ] || return 1
  printf '%s' "$out" | jq -r '.runs[].run, .jobs[].job'
}

headless_titles() { # "<id>\t<slug> · <agent>/<model> · <phase>": no prompt, no session id
  local out
  out=$(hl list 2>/dev/null) && [ "$(hl_val "$out" .ok)" = true ] || return 1
  printf '%s' "$out" | jq -r '(.runs[] | "\(.run)\t\(.brief | sub(".*/"; "") | sub("\\.md$"; "")) · \(.agent)/\(.model // "default") · invocation \(.invocation) \(.phase)"),
    (.jobs[] | "\(.job)\t\(.name) · job")'
}

headless_read() { # $1 run, $2 lines: the bottom of its rendered log (invocation boundaries and exits in it)
  local out
  hl_id "$1" || { echo "$1 is not a headless run id (hl-…)" >&2; return 1; }
  out=$(hl read "--run=$1" "--lines=${2:-80}" 2>/dev/null) || { echo "$1: $(hl_msg "$out")" >&2; return 1; }
  [ -z "$out" ] || printf '%s\n' "$out"
}

# send <run> <text>: the next invocation of the same conversation, through the same gates
# as a spawn (jarvis _headless-resume). --keys: only one esc/escape/ctrl+c, which
# interrupts the running turn (a signal to its CLI, not a keypress); anything else is
# refused with nothing done.
headless_send() {
  local id=$1 out rc=0
  hl_is "$id" || { echo "$id is not a headless run of this checkout" >&2; return 1; }
  if [ "${2:-}" = --keys ]; then
    case "$(printf '%s' "${3:-}" | tr '[:upper:]' '[:lower:]')" in
      esc|escape|ctrl+c) ;;
      *) echo "a headless worker takes one key, esc or ctrl+c (it interrupts the running turn), not '${3:-}': nothing sent" >&2; return 1 ;;
    esac
    out=$(hl interrupt "--run=$id" 2>/dev/null) || rc=$?
    case $rc in
      0) echo "interrupted $id: its turn stopped" ;;
      5) echo "$id has no running turn to interrupt" >&2 ;;
      1) echo "$id: interrupt sent, but pid $(hl_val "$out" '[.remaining[]?.pid | tostring] | join(", ")') still runs (nothing more was sent)" >&2 ;;
      *) echo "$id: $(hl_msg "$out")" >&2 ;;
    esac
    return $rc
  fi
  headless_resume "$id" "${2:-}"
}

# closing first, then TERM, the grace, KILL (JARVIS_REAP=1) of what it owns; logs and transcript stay.
# $1 = run, then any "<pid>:<start>" descendants to leave running (merge: declared ones)
headless_close() {
  local out rc=0 run=$1 k keep=""
  shift
  hl_is "$run" || { echo "$run is not a headless run of this checkout" >&2; return 1; }
  for k in "$@"; do keep="$keep --keep=$k"; done
  # shellcheck disable=SC2086
  out=$(hl close "--run=$run" "--grace=$JARVIS_STOP_GRACE" "--reap=$JARVIS_REAP" $keep 2>/dev/null) || rc=$?
  if [ $rc = 0 ]; then headless_cap_drop "$run"; return 0; fi
  if [ $rc = 1 ]; then
    echo "pid $(hl_val "$out" '[.remaining[]?.pid | tostring] | join(", ")') still running after close$([ "$JARVIS_REAP" = 1 ] || echo ' (JARVIS_REAP=0)'); the run stays closing: close it again" >&2
  else
    echo "$(hl_msg "$out")" >&2
  fi
  return 1
}

# ---------------------------------------------------------------- what the others ask of it

headless_status() { hl describe "--run=$1" 2>/dev/null; } # $1 run: describe's JSON

headless_alive() { # $1 = run, $2 = its describe JSON (optional): its CLI is running now
  local d=${2:-}
  [ -n "$d" ] || d=$(headless_status "$1") || return 1
  [ "$(hl_val "$d" .cli.alive)" = true ]
}

headless_procs() { # $1 = run: "<pid> <start> <role>" for each of its live owned processes (cli, supervisor, descendant)
  local d
  d=$(headless_status "$1") || return 0
  printf '%s' "$d" | jq -r '(.cli | select(.alive == true) | "\(.pid) \(.start) cli"),
    (.supervisor | select(.alive == true) | "\(.pid) \(.start) supervisor"),
    (.descendants[]? | "\(.pid) \(.start) descendant")' 2>/dev/null
}

headless_budget_clock() { # $1 = run, $2 = its describe JSON (optional): whole seconds its CLIs have run, over every invocation
  local d=${2:-} t
  [ -n "$d" ] || d=$(headless_status "$1") || return 1
  t=$(hl_val "$d" .active_sec_total)
  [ -n "$t" ] || return 1
  printf '%s' "${t%%.*}"
}

headless_job_stop() { hl job-stop "--job=$1" "--grace=$JARVIS_STOP_GRACE" "--reap=$JARVIS_REAP" 2>/dev/null; } # $1 job → its JSON

# ---------------------------------------------------------------- the cap index

# $JHOME/headless-active/<checkout>.<run>.<invocation>: a live headless Claude invocation,
# which Claude Code's session records leave out (its entrypoint is sdk-*). Written once
# its CLI has started, before the pending slot goes; lib/jarvis_core/caps.py counts it while that PID and
# start time still match, machine-wide.
headless_cap_put() { # $1 run, $2 invocation, $3 generation, $4 canonical model, $5 prepare's JSON, $6 activate's JSON
  local f
  (umask 077; mkdir -p "$JHOME/headless-active") || return 1
  f="$JHOME/headless-active/$(printf '%s' "$ROOTP" | cksum | cut -d' ' -f1).$1.$2"
  printf 'root: %s\nrun: %s\ninvocation: %s\ngeneration: %s\nmodel: %s\nuid: %s\nsupervisor_pid: %s\nsupervisor_start: %s\ncli_pid: %s\ncli_start: %s\nsession: %s\nepoch: %s\n' \
    "$ROOTP" "$1" "$2" "$3" "$4" "$(id -u)" "$(hl_val "$5" .supervisor_pid)" "$(hl_val "$5" .supervisor_start)" \
    "$(hl_val "$6" .cli_pid)" "$(hl_val "$6" .cli_start)" "$(hl_val "$5" .session)" "$(now)" > "$f.tmp.$$" \
    && mv "$f.tmp.$$" "$f"
}

headless_cap_drop() { # $1 = run: its index entries, once it's closed
  rm -f "$JHOME/headless-active/$(printf '%s' "$ROOTP" | cksum | cut -d' ' -f1).$1."*
}

# ---------------------------------------------------------------- resume

# jarvis send <run> <text> on a headless worker: under this checkout's spawn lease, run
# as `jarvis _headless-resume` in a child of the lease helper, as spawn's leased part is.
headless_resume() { # $1 run, $2 text
  local pl dir="${JARVIS_LOCK_DIR:-$JHOME/locks}" rc=0 ran
  have perl && pl=$(lock_pl 2>/dev/null) || { echo "a headless resume needs perl and $BIN/jarvis-lock.pl (this checkout's spawn lease): nothing sent" >&2; return 1; }
  ran=$(mktemp "${TMPDIR:-/tmp}/jarvis-spawn.XXXXXX") || { echo "can't write a temporary file: nothing sent" >&2; return 1; }
  JARVIS_SPAWN_RAN="$ran" JARVIS_SPAWN_LEASE="$ROOTP" JARVIS_LOCK_NOINHERIT=1 JARVIS_CALLER_PWD="$JARVIS_CALLER_PWD" \
    JARVIS_LOCK_DIR="$dir" JARVIS_LOCK_POLL="${JARVIS_LOCK_POLL:-0.2}" \
    perl "$pl" run spawn checkout 1 "$ROOT" "${JARVIS_SPAWN_WAIT:-120}" 0 "$0" _headless-resume "$1" "$2" || rc=$?
  if [ -s "$ran" ] || [ $rc -le 1 ]; then rm -f "$ran"; return $rc; fi   # it ran: its exit, its own message
  rm -f "$ran"
  case $rc in
    75) echo "another spawn in this checkout has held its spawn lease for ${JARVIS_SPAWN_WAIT:-120}s: try again (jarvis resources shows who); nothing sent" >&2 ;;
    *) echo "can't take the spawn lease of this checkout in $dir (exit $rc): nothing sent" >&2 ;;
  esac
  return 1
}

cmd_headless_resume() { # jarvis _headless-resume <run> <text>: headless_resume's leased part
  [ "${JARVIS_SPAWN_LEASE:-}" = "$ROOTP" ] || die "_headless-resume is jarvis send's own; use jarvis send <run> <text>"
  unset JARVIS_SPAWN_LEASE
  headless_resume_go "$@"
}

# The checks a spawn makes, for the same run: running, not over or paused by its budget,
# its last invocation over with nothing of it still running, a usable conversation id;
# then the band, Fable (a new single-use authorization for each launch) and the caps,
# its own dead slot replaced rather than added to. Then the next invocation is prepared
# and activated; one that fails is aborted and the run is left as it was.
headless_resume_go() { # $1 run, $2 text
  local run=${1:-} text=${2:-} agent model effort brief canon b name d out act k over inv gen
  hl_id "$run" && [ -f "$RUNS/$run" ] && [ "$(run_get "$run" host)" = headless ] || die "$run: no headless run of this checkout"
  [ -n "$text" ] || die "usage: jarvis send <run> <text>"
  brief=$(run_get "$run" brief)
  [ "$(run_get "$run" state)" = running ] \
    || die "$run is $(run_get "$run" state), so it takes no new turn: a fresh attempt is jarvis spawn ${brief:-<brief>} --after <its handoff>"
  agent=$(run_get "$run" agent); model=$(run_get "$run" model); effort=$(run_get "$run" effort)
  [ "$model" = default ] && model=""
  [ "$effort" = - ] && effort=""
  for k in budget paused pause_failed; do
    [ -z "$(run_get "$run" "$k")" ] \
      || die "$run: its budget stopped it ($k), so it takes no new turn (nothing sent). jarvis budget $run <min=…|usd=…> re-arms it; or spawn ${brief:-<brief>} --after its handoff"
  done
  over=$(budget_check "$run") && die "$run has reached its $over budget (nothing sent). jarvis budget $run raises it; or spawn ${brief:-<brief>} --after its handoff"
  headless_preflight "$agent" && hl_perms || exit 1
  d=$(headless_status "$run") || die "$run: $(hl_msg "$d")"
  [ "$(hl_val "$d" .resume.available)" = true ] \
    || die "$run can't be resumed: $(hl_val "$d" .resume.reason) (nothing sent). A fresh attempt is jarvis spawn ${brief:-<brief>} --after <its handoff>"
  canon=$(model_canon "$agent" "$model") || fable_refuse "$brief" "$run" "resume: model '$model' can't be resolved" "$(model_refusal "$model")"
  fable_preflight "$brief" "$run"
  b=$(band | cut -f1)
  name=$(basename "$brief" .md | sed -E 's/^[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{4}-//; s/[^A-Za-z0-9._-]/-/g')
  if [ "$canon" = fable ]; then
    [ "$b" = red ] && fable_refuse "$brief" "$run" "resume: red band" "band is red: fable is off even when authorized. Nothing sent"
    fable_find "$brief" || fable_refuse "$brief" "$run" "resume: $FABLE_WHY" "$(fable_needs "$brief") [$FABLE_WHY] (a resume is a new launch)"
  fi
  case "$canon" in fable|opus) [ "$agent" = claude ] && [ "$b" = red ] && die "band is red: $run's next turn would be new $canon work; nothing sent. Route the rest to Codex with spawn --after its handoff" ;; esac
  HL_PENDING=""
  if [ "$agent" = claude ]; then
    HL_PENDING="$JHOME/spawning/$name.$(now).$$"
    spawn_claim "$canon" 0 "$brief" "$HL_PENDING" "$run" || exit $?
    trap 'rm -f "$HL_PENDING"' EXIT
  fi
  [ "$canon" = fable ] && fable_consume "$brief" "$name"
  out=$(fable_final "$agent" "$model" "$effort" "$text" "$name" && s=$(hl_settings) \
    && hl prepare "--run=$run" ${s:+"--settings=$s"} "${HL_PERMS[@]}" "--prompt=$text" 2>/dev/null) \
    || die "$run: resume refused: $(hl_msg "$out") (nothing sent)"
  inv=$(hl_val "$out" .invocation); gen=$(hl_val "$out" .generation)
  [ -z "$HL_PENDING" ] || printf 'run: %s\ninvocation: %s\n' "$run" "$inv" >> "$HL_PENDING"
  if ! act=$(headless_activate "$run" "$gen"); then
    headless_abort "$run" "$gen" >/dev/null
    audit resume "$run" "$brief" "invocation=$inv" "FAILED: $(hl_msg "$act")"
    die "$run: invocation $inv didn't start: $(hl_msg "$act"); jarvis read $run shows its log"
  fi
  if [ -n "$HL_PENDING" ]; then
    headless_cap_put "$run" "$inv" "$gen" "$canon" "$out" "$act" && rm -f "$HL_PENDING"
    trap - EXIT
  fi
  run_set "$run" headless_invocation "$inv" headless_phase running headless_exit ""
  audit resume "$run" "$brief" "invocation=$inv pid=$(hl_val "$act" .cli_pid)" started
  echo "resumed $run: invocation $inv started (pid $(hl_val "$act" .cli_pid)) with the message; its answer comes in its log (jarvis read $run) and its handoff"
}
