# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
# ---------------------------------------------------------------- spawn

# Codex trusts folders one path at a time and asks "Trust this folder?" on its first
# run in each one; a worker spawned into that prompt sits there until someone answers.
# Record the answer up front, as pressing Yes would. An existing entry is left alone.
codex_trust() { # $1 = the folder the worker starts in (default: this checkout)
  local cfg="${CODEX_HOME:-$HOME/.codex}/config.toml" dir=${1:-$ROOT}
  case "$dir" in *\"*|*\\*) return 0 ;; esac
  grep -qF "[projects.\"$dir\"]" "$cfg" 2>/dev/null && return 0
  mkdir -p "$(dirname "$cfg")" \
    && printf '\n[projects."%s"]\ntrust_level = "trusted"\n' "$dir" >> "$cfg" \
    && echo "trusted $dir in $cfg, so Codex starts without its folder prompt"
}

cmd_spawn() {
  local brief="" after="" force=0 atts="" worker model effort tier canon prompt name b b_full agy_red ifs wt wtflag=0 wtbase wtpurpose
  while [ $# -gt 0 ]; do
    case "$1" in
      --after) after="${2:-}"; shift 2 ;;
      --attach) [ -f "${2:-}" ] || die "no file to attach: ${2:-}"; atts="$atts${atts:+
}$2"; shift 2 ;;
      --force) force=1; shift ;;
      --worktree) wtflag=1; shift ;;
      *) brief="$1"; shift ;;
    esac
  done
  case "$JARVIS_OVERLAP" in warn|refuse) ;; *)
    echo "jarvis spawn: JARVIS_OVERLAP='$JARVIS_OVERLAP' in $H/jarvis.conf must be warn or refuse (nothing spawned)" >&2; exit 2 ;;
  esac
  [ -f "$brief" ] || die "usage: jarvis spawn <handoffs/briefs/file.md> [--after <partial handoff>] [--attach <file>]... [--force] [--worktree]"
  have jq || die "jq is needed to read the spawn result"
  need_host

  worker=$(field worker "$brief" | awk '{print $1}')
  model=$(field model "$brief" | awk '{print $1}')
  effort=$(field effort "$brief" | awk '{print $1}')
  case "$worker" in
    ""|\<*|*[!a-z0-9_]*) die "brief header needs worker: claude | codex | opencode | agy | another agent the host knows" ;;
  esac
  case "$model" in \<*) model="" ;; esac
  case "$effort" in \<*) effort="" ;; esac
  case "$worker" in claude|codex) [ -n "$model" ] || die "brief header needs a model" ;; esac
  [ "$worker" = opencode ] && effort=""
  # worktree: yes (or --worktree for this one spawn): the worker gets a git worktree of its own;
  # with --after, the brief's kept one if its last run left one
  wt=$(field worktree "$brief" | awk '{print $1}')
  case "$wt" in yes|no|"") ;; *) die "brief header worktree: takes yes or no, not '$wt'" ;; esac
  [ $wtflag = 1 ] && wt=yes
  wtbase=$(field worktree-base "$brief")
  wtpurpose=$(field worktree-purpose "$brief")
  case "$wtpurpose" in ""|pr-fix) ;; *) die "brief header worktree-purpose: takes pr-fix, not '$wtpurpose'" ;; esac
  if [ -n "$wtbase" ] && ! printf '%s\n' "$wtbase" | grep -Eq '^[0-9a-f]{40}([0-9a-f]{24})?$'; then
    die "brief header worktree-base: takes a full commit SHA, not '$wtbase'"
  fi
  [ -z "$wtbase" ] || [ "$wtpurpose" = pr-fix ] \
    || die "brief header worktree-base: is allowed only with worktree-purpose: pr-fix"
  [ "$wtpurpose" != pr-fix ] || [ -n "$wtbase" ] \
    || die "brief header worktree-purpose: pr-fix needs worktree-base: <full SHA>"
  [ -z "$wtbase$wtpurpose" ] || [ "$wt" = yes ] \
    || die "brief headers worktree-base/worktree-purpose need worktree: yes"
  if [ "$wt" = yes ]; then wt=new; [ -n "$after" ] && wt=after; else wt=""; fi
  # agy: a model id that ends in its effort (gemini-4-neon-high) is the effort; agy refuses a
  # different --effort beside it, so effort: counts only for an id without one
  [ "$worker" = agy ] && case "$model" in *-low|*-medium|*-high|*-xhigh|*-max) effort="" ;; esac
  # the tier goes by the model's canonical name, so no alias skips the band checks;
  # a Claude model that can't be named is refused (it might resolve to Fable), and any
  # worker whose model names fable goes through every Fable check
  canon=$(model_canon "$worker" "$model") || fable_refuse "$brief" - "spawn: model '$model' can't be resolved" "$(model_refusal "$model")"
  fable_preflight "$brief" -
  case "$canon" in fable) tier=top ;; opus) tier=workhorse ;; *) tier=other ;; esac

  b_full=$(band)
  b=${b_full%%$TAB*}
  # Fable: never without the user's authorization for this brief, --force or not; never
  # in the red band even with it; amber allows an authorized one
  if [ "$canon" = fable ]; then
    [ "$b" = red ] && fable_refuse "$brief" - "spawn: red band" "band is red: fable is off even when authorized. $(provider_availability "$worker" "$model"). $(provider_availability codex gpt-6.3-astra)"
    [ "$worker" = claude ] && [ "$HOST" = superset ] && [ -z "$JARVIS_FABLE_SUPERSET_AGENT" ] && fable_refuse "$brief" - "spawn: superset has no fable agent config" "$FABLE_SUPERSET_MSG"
    fable_find "$brief" || fable_refuse "$brief" - "spawn: $FABLE_WHY" "$(fable_needs "$brief") [$FABLE_WHY]"
  fi

  if [ -x "$BIN/jev.sh" ]; then
    # advice: a thin brief is Jarvis's call, and refusing it made --force, which passes far more, routine
    "$BIN/jev.sh" brief "$brief" || echo "jarvis: spawning anyway: the brief lint only advises" >&2
  fi

  if [ "$worker" = claude ] && [ $force = 0 ]; then
    [ "$b" = red ] && [ "$tier" != other ] && die "band is red: new $tier-tier work requires another route. Edit the header, or --force. $(provider_availability "$worker" "$model"). $(provider_availability codex gpt-6.3-astra)"
  fi

  if [ "$worker" = agy ]; then
    agy_red=$(provider_agy_red "$b_full")
    if [ -n "$agy_red" ]; then
      if [ $force = 0 ]; then
        die "agy quota is red ($agy_red): route this brief to Codex (gpt-6.3-astra / gpt-6.2-sol) or Claude instead, or --force if it truly needs Gemini. $(provider_availability codex gpt-6.3-astra)"
      fi
      audit agy-quota-force - "$brief" "agent=agy" passed
      echo "jarvis: --force: past red Gemini quota ($agy_red); logged in $STATE/audit.log" >&2
    fi
  fi

  # a brief that blew its budget or used its attempts waits until Jarvis has read why
  budget_gate "$brief" "$after" "$force"

  prompt="You are a Jarvis worker. Read AGENTS.md, then do the task in $brief."
  [ -n "$after" ] && prompt="$prompt $after records what is already done — start from there."
  case "$worker" in opencode|agy) prompt="$prompt Touch only the files it lists. Never run git commands that change state." ;; esac
  prompt="$prompt Put every question in one first handoff (status: blocked); once answered, finish this brief and hand off."

  # the brief's slug names the terminal: 2026-10-20-1030-fix-login.md → fix-login
  name=$(basename "$brief" .md | sed -E 's/^[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{4}-//; s/[^A-Za-z0-9._-]/-/g')
  # attachments as the trailing arguments, one per line of $atts
  ifs=$IFS
  IFS='
'
  set -f
  # shellcheck disable=SC2086
  set -- $atts
  set +f
  IFS=$ifs
  spawn_leased "$brief" "$worker" "$model" "$effort" "$canon" "$force" "$name" "$prompt" "$wt" "$wtbase" "$wtpurpose" "$@"
}

# The scope check, the launch and the record, one spawn at a time per checkout: under
# this checkout's spawn lease (jarvis-lock.pl, class spawn, checkout scope), taken
# before the machine-wide one spawn_claim takes for the caps. The leased part runs as
# `jarvis _spawn` in a child of the lease helper, which alone holds the lease, so
# nothing the host starts (a terminal server, a daemon) inherits it.
spawn_leased() { # $@ = spawn_go's arguments
  local pl dir="${JARVIS_LOCK_DIR:-$JHOME/locks}" rc=0 ran
  if have perl && pl=$(lock_pl 2>/dev/null); then
    ran=$(mktemp "${TMPDIR:-/tmp}/jarvis-spawn.XXXXXX") || die "can't write a temporary file: spawn refused"
    JARVIS_SPAWN_RAN="$ran" JARVIS_SPAWN_LEASE="$ROOTP" JARVIS_LOCK_NOINHERIT=1 JARVIS_CALLER_PWD="$JARVIS_CALLER_PWD" \
      JARVIS_LOCK_DIR="$dir" JARVIS_LOCK_POLL="${JARVIS_LOCK_POLL:-0.2}" \
      perl "$pl" run spawn checkout 1 "$ROOT" "${JARVIS_SPAWN_WAIT:-120}" 0 "$0" _spawn "$@" || rc=$?
    if [ -s "$ran" ] || [ $rc -le 1 ]; then # the leased part ran: its exit, its own message
      rm -f "$ran"
      [ $rc -lt 128 ] || echo "jarvis spawn: interrupted (exit $rc)" >&2
      exit $rc
    fi
    rm -f "$ran"
    case $rc in
      75) die "another spawn in this checkout has held its spawn lease for ${JARVIS_SPAWN_WAIT:-120}s: try again (jarvis resources shows who)" ;;
      *) die "can't take the spawn lease of this checkout in $dir (exit $rc): spawn refused" ;;
    esac
  fi
  if [ "$JARVIS_OVERLAP" = refuse ]; then
    echo "jarvis spawn: refused (JARVIS_OVERLAP=refuse): no perl or $BIN/jarvis-lock.pl here, so this checkout's spawn lease can't be taken and the overlap check isn't atomic" >&2
    exit 1
  fi
  echo "jarvis spawn: no perl or $BIN/jarvis-lock.pl here: overlap check not atomic (a spawn at the same moment can pass it too)" >&2
  spawn_go "$@"
}

# "<terminal>\t<brief>\t<wt|->" for each running worker: the registry's running runs, then
# the OPEN.md lines no record covers (spawned before the registry). A record in any other
# state is a finished worker, whatever OPEN.md still says. One with no brief is listed
# with an empty one: jarvis-scope.py counts its scope as unknown. The third column says
# whether it runs in a worktree of its own (its record's worktree:).
overlap_running() {
  local f t b w
  for f in "$RUNS"/*; do
    [ -f "$f" ] && [ "$(rec_get "$f" state)" = running ] || continue
    w=-; [ -z "$(rec_get "$f" worktree)" ] || w=wt
    printf '%s\t%s\t%s\n' "${f##*/}" "$(rec_get "$f" brief)" "$w"
  done
  running_lines | awk -F' · ' '{t = $3; sub(/^term /, "", t); print t "\t" $4}' | while IFS="$TAB" read -r t b; do
    [ -n "$t$b" ] || continue
    run_ok "$t" && [ -f "$RUNS/$t" ] && continue
    printf '%s\t%s\t-\n' "$t" "$b"
  done
}

# $1 = brief, $2 = its worktree mode (empty: the shared checkout). Where its May-touch scope
# meets a running worker's: printed, and refused with JARVIS_OVERLAP=refuse, when both work
# in the shared checkout; when either has a worktree of its own, only a note (the two meet
# at merge, which stages the tree's files against HEAD), whatever JARVIS_OVERLAP says.
spawn_overlap() {
  local running out="" rc=0 why="" d
  running=$(overlap_running)
  [ -n "$running" ] || return 0
  if [ -n "${2:-}" ]; then
    spawn_overlap_note "$1" "$running"
    return 0
  fi
  spawn_overlap_note "$1" "$(printf '%s\n' "$running" | awk -F'\t' '$3 == "wt"')"
  running=$(printf '%s\n' "$running" | awk -F'\t' '$3 != "wt" {print $1 "\t" $2}')
  [ -n "$running" ] || return 0
  d=$(dirname "$0")
  case "$d" in /*) ;; *) d="$JARVIS_CALLER_PWD/$d" ;; esac
  if ! have python3; then why="no python3 on PATH"
  elif [ ! -f "$d/jarvis-scope.py" ]; then why="no $BIN/jarvis-scope.py (re-run jarvis:setup)"
  else
    out=$(printf '%s\n' "$running" | python3 -I "$d/jarvis-scope.py" overlap "$ROOTP" "$1") || rc=$?
    case "$rc" in
      0) return 0 ;;
      1) [ -n "$out" ] || why="jarvis-scope.py found a conflict it didn't name" ;;
      *) why="jarvis-scope.py failed (exit $rc)" ;;
    esac
  fi
  [ -z "$why" ] || out="unknown overlap: $why, so $1's scope wasn't compared with the $(printf '%s\n' "$running" | grep -c .) running worker(s)' — queue it under To-do until they are handed off, or fix the install"
  if [ "$JARVIS_OVERLAP" = refuse ]; then
    printf '%s\n' "$out" | sed 's/^/jarvis spawn: refused (JARVIS_OVERLAP=refuse): /' >&2
    exit 1
  fi
  printf '%s\n' "$out" | sed 's/^/jarvis spawn: /' >&2
  [ -z "$why" ] || echo "jarvis spawn: spawning anyway (JARVIS_OVERLAP=warn)" >&2
}

spawn_overlap_note() { # $1 = brief, $2 = overlap_running's lines to note, one jarvis-scope.py call each: never refuses
  local t b w out rc p
  [ -n "$2" ] || return 0
  p="${JARVIS_LIB%/lib}/jarvis-scope.py"
  printf '%s\n' "$2" | while IFS="$TAB" read -r t b w; do
    [ -n "$t" ] || continue
    rc=0
    if ! have python3 || [ ! -f "$p" ]; then out="not compared: no python3 or $BIN/jarvis-scope.py"; rc=1
    else
      out=$(printf '%s\t%s\n' "$t" "$b" | python3 -I "$p" overlap "$ROOTP" "$1" 2>/dev/null) || rc=$?
      [ $rc = 1 ] || [ $rc = 0 ] || { out="not compared: jarvis-scope.py failed (exit $rc)"; rc=1; }
    fi
    [ $rc = 1 ] || continue
    # its entries that meet, else the reason, without the advice to queue it (a tree run needn't wait)
    out=$(printf '%s\n' "$out" | head -n 1 | sed -e 's/ — .*//' -e 's/^[a-z ]*overlap: [^[]*\[\(.*\)\] with running .*/\1/')
    echo "jarvis spawn: worktree: $1 will meet $t's scope at merge (${out:-its scope})" >&2
  done
}

# $9: the worktree mode, empty for the shared checkout; new (a fresh tree) or after (spawn
# --after: the brief's kept tree when its last run left one, else a fresh one). $10/$11:
# its validated pinned base and purpose (empty for an ordinary HEAD worktree).
spawn_go() { # $1 brief, $2 worker, $3 model, $4 effort, $5 canon, $6 force, $7 name, $8 prompt, $9 worktree mode, $10 base, $11 purpose, then attachments
  local brief=$1 worker=$2 model=$3 effort=$4 canon=$5 force=$6 name=$7 prompt=$8 wt=$9 wtbase=${10} wtpurpose=${11} id old spawned
  shift 11
  SPAWN_CWD=""; SPAWN_WT_ID=""; SPAWN_WT_UNDO=""; SPAWN_WT_FROM=""
  [ -z "$wt" ] || wt_preflight "$brief" "$worker" "$wtbase" "$wtpurpose"
  spawn_overlap "$brief" "$wt"
  [ "$wt" != new ] || wt_dirty_scope "$brief"
  old=$(runs_of "$brief" running | tr '\n' ' ' | sed 's/ $//')
  # the caps: counted, checked and the slot taken under the machine-wide spawn lease;
  # a launch that fails gives the slot back
  if [ "$worker" = claude ]; then
    SPAWN_PENDING="$JHOME/spawning/$name.$(now).$$"
    spawn_claim "$canon" "$force" "$brief" "$SPAWN_PENDING" || exit $?
    trap 'rm -f "$SPAWN_PENDING"' EXIT
  fi
  # a headless codex exec reads no trust prompt: nothing is written to the user's config for it
  [ "$worker" = codex ] && [ "$HOST" != headless ] && [ -z "$wt" ] && codex_trust
  # used up here, last thing before the launch: a failed launch needs a new `fable allow`
  [ "$canon" = fable ] && fable_consume "$brief" "$name"
  if [ -n "$wt" ]; then
    wt_make "$brief" "$wt"   # sets SPAWN_CWD; a launch that fails from here undoes it (spawn_undo)
    [ "$worker" = codex ] && [ "$HOST" != headless ] && codex_trust "$SPAWN_CWD"
    prompt="$prompt You work in your own git worktree, \`$SPAWN_CWD\` (your cwd), started from commit \`$(short "$WT_BASE")\`: edit files only there. The brief and your handoff live in the main checkout: read \`$ROOT/$brief\` and write your handoff into \`$ROOT/handoffs/\`, listing paths relative to the repo root. Never run git commands that change state, in either checkout."
  fi
  # taken before the host starts the agent, so the agent's own start time is never earlier
  provider_advice "$worker" "$model"
  spawned=$(now)
  # shellcheck disable=SC2034 # read by lib/host-tmux.sh
  SPAWN_BRIEF=$brief   # for a host that writes the launch line (tmux): not exported
  if [ "$HOST" = headless ]; then
    spawn_go_headless "$brief" "$worker" "$model" "$effort" "$canon" "$name" "$prompt" "$spawned" "$@"
    id=$HL_SPAWNED
  else
    id=$(host spawn "$worker" "$model" "$effort" "$prompt" "$name" "$@") \
      || die "spawn failed on $HOST (a failed Claude spawn can mean the red band)${SPAWN_WT_UNDO:+; its worktree removed}"
    [ -n "$id" ] || die "spawn on $HOST returned no terminal id"
    if [ -n "${SPAWN_PENDING:-}" ]; then # launched: the entry stays until its session shows up, or the run ends
      trap - EXIT
      run_ok "$id" && printf 'run: %s\n' "$id" >> "$SPAWN_PENDING"
    fi
    SPAWN_WT_UNDO=""   # launched: the tree is the worker's now

    brief_set_started "$brief" "started: $(date '+%Y-%m-%d %H:%M') · terminal: $id"
    if run_ok "$id"; then
      rm -f "$RUNS/$id"
      run_set "$id" run "$id" brief "$brief" agent "$worker" model "${model:-default}" effort "${effort:--}" \
        host "$HOST" spawned "$spawned" state running
      [ -z "$SPAWN_WT_ID" ] || wt_bind "$id"
    else
      echo "warning: terminal id '$id' has characters the run registry doesn't take: not recorded in $RUNS, so merge closes it only through the brief's started: line"
    fi
    open_add_running "- $(date '+%Y-%m-%d %H:%M') · $worker/${model:-default}${effort:+ $effort} · term $id · $brief"
  fi
  cap_counts
  echo "spawned $(short "$id") $worker/${model:-default}${effort:+ $effort} ← $brief (claude sessions: $(cap_summary))"
  [ -z "$SPAWN_WT_ID" ] || echo "  in its own worktree $SPAWN_CWD (from $(short "$WT_BASE")${SPAWN_WT_FROM:+, kept by run $SPAWN_WT_FROM})"
  [ -n "$old" ] && echo "warning: $brief already had a running worker ($old); merge closes every worker of this brief. To close the old one now: handoffs/bin/jarvis close ${old%% *}"
  return 0
}

# headless, in two stages so the worker can't write a working event or a handoff before
# it is recorded: 1. prepare (a supervisor that waits; no model runs), 2. the run record,
# its Claude session (the id the helper allocated), the brief's started: line, OPEN.md
# and the pending slot's run, 3. activate (the CLI starts), 4. the cap index entry, which
# replaces the pending slot. A failure after 1 aborts the supervisor, gives the slot
# back, marks the run closed and drops only its OPEN line; its files stay for diagnosis.
# Sets HL_SPAWNED to the run.
spawn_go_headless() { # $1 brief, $2 worker, $3 model, $4 effort, $5 canon, $6 name, $7 prompt, $8 spawned, then the attachments
  local brief=$1 worker=$2 model=$3 effort=$4 canon=$5 name=$6 prompt=$7 spawned=$8 out act id gen inv sess
  shift 8
  headless_preflight "$worker" || exit 1
  fable_final "$worker" "$model" "$effort" "$prompt" "$name" "$@"   # the last word before a launch, as host() gives the others
  out=$(headless_prepare "$worker" "$model" "$effort" "$prompt" "$brief" "$@") || die "spawn failed on headless: $(hl_msg "$out")"
  id=$(hl_val "$out" .run); gen=$(hl_val "$out" .generation); inv=$(hl_val "$out" .invocation); sess=$(hl_val "$out" .session)
  hl_id "$id" || die "spawn on headless returned no run id"
  # a worktree goes in the record before its worker can start, so the watcher never auto-answers it
  { run_set "$id" run "$id" brief "$brief" agent "$worker" model "${model:-default}" effort "${effort:--}" \
      host headless spawned "$spawned" state running headless_invocation "$inv" headless_phase starting \
      headless_exit "" headless_log "$(hl_val "$out" .log)" \
    && { [ -z "${SPAWN_WT_ID:-}" ] || run_set "$id" worktree "$SPAWN_CWD" worktree_id "$SPAWN_WT_ID" \
           worktree_base "$WT_BASE" worktree_purpose "$WT_PURPOSE" worktree_state active; } \
    && { [ -z "$sess" ] || { mkdir -p "$STATE/sessions" && printf '%s\n' "$sess" > "$STATE/sessions/$id"; }; } \
    && { [ -z "${SPAWN_PENDING:-}" ] || printf 'run: %s\ninvocation: %s\n' "$id" "$inv" >> "$SPAWN_PENDING"; } \
    && brief_set_started "$brief" "started: $(date '+%Y-%m-%d %H:%M') · terminal: $id" \
    && open_add_running "- $(date '+%Y-%m-%d %H:%M') · $worker/${model:-default}${effort:+ $effort} · term $id · $brief"
  } || spawn_headless_undo "$id" "$gen" "$brief" "recording the run failed"
  act=$(headless_activate "$id" "$gen") || spawn_headless_undo "$id" "$gen" "$brief" "$(hl_msg "$act")"
  if [ -n "${SPAWN_PENDING:-}" ]; then
    headless_cap_put "$id" "$inv" "$gen" "$canon" "$out" "$act" && rm -f "$SPAWN_PENDING"
    trap - EXIT
  fi
  run_set "$id" headless_phase running
  SPAWN_WT_UNDO=""   # launched: the tree is the worker's now
  [ -z "${SPAWN_WT_ID:-}" ] || wt_bind "$id" recorded
  echo "headless run $id: $worker ${model:-default}, pid $(hl_val "$act" .cli_pid); its log: jarvis read $(short "$id")"
  HL_SPAWNED=$id
}

spawn_headless_undo() { # $1 run, $2 generation, $3 brief, $4 why: dies
  headless_abort "$1" "$2" >/dev/null || hl close "--run=$1" "--grace=$JARVIS_STOP_GRACE" "--reap=$JARVIS_REAP" >/dev/null 2>&1
  [ -z "${SPAWN_PENDING:-}" ] || rm -f "$SPAWN_PENDING"
  run_set "$1" state closed ended "$(now)" reason "spawn failed: $4" headless_phase closed
  # its tree: removed by spawn_undo as this dies (made for it), or back with the run that kept it (adopted)
  [ -z "${SPAWN_WT_ID:-}" ] || run_set "$1" worktree_state "$([ -n "${SPAWN_WT_UNDO:-}" ] && echo removed || echo released)"
  open_drop "term $1 "
  audit spawn-abort "$1" "$3" "run=$1" "$4"
  die "spawn failed on headless: $4 (run $1 closed; its files stay in $STATE/headless/$1)"
}

spawn_claim() { # $@ = cap_claim's arguments: run it under the spawn lease, one spawn at a time machine-wide
  local pl dir="${JARVIS_LOCK_DIR:-$JHOME/locks}" rc=0
  if have perl && pl=$(lock_pl 2>/dev/null); then
    JARVIS_CALLER_PWD="$JARVIS_CALLER_PWD" JARVIS_LOCK_DIR="$dir" JARVIS_LOCK_POLL="${JARVIS_LOCK_POLL:-0.2}" \
      perl "$pl" run spawn host 1 "$ROOT" "${JARVIS_SPAWN_WAIT:-120}" 0 "$0" _claim "$@" || rc=$?
    case $rc in
      0|1) return $rc ;; # 1: a cap, already explained
      75) die "another spawn has held the spawn lease for ${JARVIS_SPAWN_WAIT:-120}s: try again (jarvis resources shows who)" ;;
      *) die "can't take the spawn lease in $dir (exit $rc), so the caps can't be checked: spawn refused" ;;
    esac
  else
    echo "jarvis: no perl here, so the cap check can't be made atomic across repos; checking without the lease" >&2
    (cap_claim "$@")
  fi
}

# Record the terminal in the brief: rewrite its started: line, or add one after the
# header (worker/model/effort), else after the title.
brief_set_started() { # $1 = brief, $2 = the line; fails if the brief can't be rewritten
  local tmp rc=0
  if grep -q '^started:' "$1"; then
    tmp=$(mktemp) && awk -v s="$2" '/^started:/ {print s; next} {print}' "$1" > "$tmp" && cat "$tmp" > "$1" || rc=1
  else
    tmp=$(mktemp) && awk -v s="$2" '
      NR == FNR { if (/^## /) stop = 1; if (!stop && /^(worker|model|effort):/) at = FNR; next }
      {print} FNR == (at ? at : 1) {print s}' "$1" "$1" > "$tmp" && cat "$tmp" > "$1" || rc=1
  fi
  rm -f "${tmp:-}"
  return $rc
}

# ---------------------------------------------------------------- worker worktrees

# A brief with `worktree: yes` (or spawn --worktree) runs in a git worktree of its own,
# outside the checkout: jarvis-worktree.py makes it from HEAD, detached and locked, and
# the host starts the agent there (SPAWN_CWD). Its hooks find the main checkout from git
# (lib/worktree.sh), so they need the committed install to be this one. A launch that
# fails removes a tree spawn made; a kept tree it took over (--after) stays its old run's.

wt_py_run() { # $1 = subcommand, then its flags: jarvis-worktree.py on this checkout; its JSON on stdout
  local sub=$1
  shift
  python3 -I -B "${JARVIS_LIB%/lib}/jarvis-worktree.py" "$sub" "--root=$ROOTP" \
    ${JARVIS_WORKTREE_DIR:+"--dir=$JARVIS_WORKTREE_DIR"} "$@"
}

# What a worktree spawn needs, checked before a cap slot, a Fable authorization or a tree
# is taken: python3, an agent and host that can start there, and a committed install the
# tree's hooks can run. Sets WT_BASE, WT_PURPOSE and WT_SEEDS (the brief's verify-inputs
# copy and dependency paths, one per line, copied into the tree). A pr-fix base must be a
# commit some refs/jarvis/pr/ ref points at (the coordinator's verified fetch) and have the
# exact same committed Jarvis runtime and agent config as trusted HEAD ($BIN/, .claude/,
# .mcp.json, .codex/, .gemini/, .opencode/, opencode.json; added files count). Dies.
wt_preflight() { # $1 = brief, $2 = agent, $3 = requested base, $4 = purpose
  local trusted resolved diffs names
  have python3 || die "worktree: yes needs python3 on PATH (nothing spawned)"
  [ "$2" != opencode ] || die "opencode can't work in a worktree yet: whether it can write its handoff into the main checkout without a permission prompt is unchecked. Spawn it without worktree: yes (nothing spawned)"
  host_worktree "$2" || die "host $HOST can't start a $2 worker in a worktree (nothing spawned)"
  [ -f "${JARVIS_LIB%/lib}/jarvis-worktree.py" ] || die "no $BIN/jarvis-worktree.py: re-run jarvis:setup (nothing spawned)"
  { git ls-files --error-unmatch -- "$BIN" .claude/settings.json && git diff --quiet HEAD -- "$BIN" .claude/settings.json; } >/dev/null 2>&1 \
    || die "$BIN/ or .claude/settings.json isn't committed as it is here, and the tree would run the committed Jarvis install, which differs: commit it first (nothing spawned)"
  git show "HEAD:$BIN/jarvis" 2>/dev/null | grep -q jarvis-worktree-1 \
    || die "the committed $BIN/jarvis predates worker worktrees (no jarvis-worktree-1 marker), and the tree would run the committed Jarvis install, which differs: commit it first (nothing spawned)"
  trusted=$(git rev-parse --verify -q 'HEAD^{commit}') || die "no commit to start the worktree from (nothing spawned)"
  WT_PURPOSE=${4:-}
  WT_BASE=$trusted
  if [ "$WT_PURPOSE" = pr-fix ]; then
    resolved=$(git rev-parse --verify -q "${3}^{commit}") || die "worktree-base ${3}: no such commit (nothing spawned)"
    [ "$resolved" = "$3" ] || die "worktree-base ${3}: not that exact full commit SHA (nothing spawned)"
    [ -n "$(git for-each-ref --points-at "$resolved" --format='%(refname)' refs/jarvis/pr/ 2>/dev/null)" ] \
      || die "worktree-base $(short "$resolved"): no ref under refs/jarvis/pr/ points at it; fetch the PR head into refs/jarvis/pr/<N>/head and check it is the reviewed SHA first (nothing spawned)"
    WT_BASE=$resolved
    # every agent's config, not just Jarvis's: a worker in the tree loads them all, and create never seeds over a
    # path the base tracks, so a PR adding .claude/settings.local.json or .mcp.json would run its own hooks
    diffs=$(git diff --name-only --no-renames "$trusted" "$WT_BASE" -- "$BIN" .claude .mcp.json .codex .gemini \
      .opencode opencode.json 2>/dev/null) \
      || die "worktree-purpose: pr-fix can't compare base $(short "$WT_BASE")'s agent config with trusted HEAD $(short "$trusted") (nothing spawned)"
    if [ -n "$diffs" ]; then
      names=$(printf '%s\n' "$diffs" | head -n 8 | paste -sd ' ' -)
      [ "$(printf '%s\n' "$diffs" | wc -l)" -le 8 ] || names="$names …"
      die "worktree-purpose: pr-fix refuses base $(short "$WT_BASE"): its committed Jarvis runtime/hooks or agent config differ from trusted HEAD $(short "$trusted"): $names (nothing spawned)"
    fi
  fi
  WT_SEEDS=$(python3 -I -B -c '
import json, re, sys
lines = open(sys.argv[1], encoding="utf-8").read().split("\n")
for i, l in enumerate(lines):
    m = re.match(r"^(`{3,}|~{3,})[ \t]*(.*)$", l)
    if not m or m.group(2).split() != ["json", "verify-inputs"]:
        continue
    end = re.compile(r"^%s{%d,}[ \t]*$" % (re.escape(m.group(1)[0]), len(m.group(1))))
    j = next((k for k in range(i + 1, len(lines)) if end.match(lines[k])), len(lines))
    d = json.loads("\n".join(lines[i + 1:j]))
    copy, deps = d.get("copy", []), d.get("dependencies", [])
    if not isinstance(copy, list) or not isinstance(deps, list) or not all(isinstance(x, str) for x in copy) \
            or not all(isinstance(x, dict) and isinstance(x.get("path"), str) for x in deps):
        raise ValueError("copy is a list of paths, dependencies a list of {\"path\": ...}")
    for p in copy + [x["path"].rstrip("/") for x in deps]:
        print(p)
    break
' "$1" 2>&1) || die "$1: its verify-inputs block can't be read for the worktree's seeds: $(printf '%s' "$WT_SEEDS" | tail -n 1) (nothing spawned)"
}

# A new tree starts from HEAD: warn (never refuse) when a path in the brief's May-touch
# scope has uncommitted changes here, which the tree won't have.
wt_dirty_scope() { # $1 = brief
  local p="${JARVIS_LIB%/lib}/jarvis-scope.py" dirty
  [ -f "$p" ] || return 0
  dirty=$(python3 -I -B -c '
import importlib.util, subprocess, sys
spec = importlib.util.spec_from_file_location("jarvis_scope", sys.argv[1])
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)
root, brief = sys.argv[2], sys.argv[3]
try:
    mine = sc.scope_of(brief, root)
except sc.Unknown:
    sys.exit(0)
raw = subprocess.run(["git", "status", "--porcelain=v1", "-z"], stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL).stdout.decode("utf-8", "surrogateescape").split("\0")
hits, i = [], 0
while i < len(raw):
    e = raw[i]
    i += 1
    if len(e) < 4:
        continue
    if "R" in e[:2] or "C" in e[:2]:
        i += 1   # the name it had
    try:
        ent = sc.parse_path(e[3:], root)
    except sc.Unknown:
        continue
    if any(sc.meet(m, ent) for m in mine):
        hits.append(e[3:])
if hits:
    print(sc.shown(hits))
' "$p" "$ROOTP" "$1" 2>/dev/null) || return 0
  [ -z "$dirty" ] || echo "jarvis spawn: $dirty have uncommitted changes here; the worktree starts from $(short "$WT_BASE") without them (merge those first if this brief builds on them)" >&2
}

# The tree, after the caps and Fable: with --after, the kept tree of the brief's last run
# (adopted: its partial work carries on in place), else a new one from WT_BASE with the
# seeds. Sets SPAWN_CWD, SPAWN_WT_ID, WT_BASE, and SPAWN_WT_FROM (the run that kept it) or
# SPAWN_WT_UNDO (a tree made here, which spawn_undo removes if the launch fails). Dies.
wt_make() { # $1 = brief, $2 = worktree mode (new | after)
  local brief=$1 out last s oldbase oldpurpose
  if [ "$2" = after ]; then
    last=$(runs_of "$brief" | tail -n 1)
    if [ -n "$last" ] && [ "$(run_get "$last" worktree_state)" = kept ] && [ "$(run_get "$last" state)" != running ] \
      && [ -n "$(run_get "$last" worktree_id)" ]; then
      oldbase=$(run_get "$last" worktree_base); oldpurpose=$(run_get "$last" worktree_purpose)
      # an ordinary tree is adopted whatever HEAD is now (merge catches it up); a pr-fix one only on its pin
      if [ "$oldpurpose" != "$WT_PURPOSE" ] || { [ "$WT_PURPOSE" = pr-fix ] && [ "$oldbase" != "$WT_BASE" ]; }; then
        die "can't resume worktree run $last: its purpose/base (${oldpurpose:-ordinary}/$(short "$oldbase")) do not match this spawn (${WT_PURPOSE:-ordinary}/$(short "$WT_BASE")); use a fresh brief/tree for a changed PR head (nothing spawned)"
      fi
      set -- "--id=$(run_get "$last" worktree_id)" "--spawner=$$" "--purpose=$WT_PURPOSE"
      [ "$WT_PURPOSE" != pr-fix ] || set -- "$@" "--base=$WT_BASE"
      out=$(wt_py_run adopt "$@") \
        || die "can't take over the worktree run $last kept: $(hl_val "$out" .error) (nothing spawned; jarvis doctor shows it)"
      SPAWN_WT_FROM=$last
    fi
  fi
  if [ -z "$SPAWN_WT_FROM" ]; then
    set --
    while IFS= read -r s; do [ -z "$s" ] || set -- "$@" "--seed=$s"; done <<SEEDS
$WT_SEEDS
SEEDS
    [ -z "$WT_PURPOSE" ] || set -- "$@" "--base=$WT_BASE" "--purpose=$WT_PURPOSE"
    out=$(wt_py_run create "--brief=$brief" "--spawner=$$" "$@") \
      || die "can't make the worktree: $(hl_val "$out" .error) (nothing spawned)"
    SPAWN_WT_UNDO=1
  fi
  SPAWN_WT_ID=$(hl_val "$out" .id); SPAWN_CWD=$(hl_val "$out" .tree); WT_BASE=$(hl_val "$out" .base)
  trap spawn_undo EXIT
}

spawn_undo() { # the EXIT trap of a worktree spawn not yet launched: the pending cap slot back, a tree made for it removed
  [ -z "${SPAWN_PENDING:-}" ] || rm -f "$SPAWN_PENDING"
  [ -n "${SPAWN_WT_UNDO:-}" ] && [ -n "${SPAWN_WT_ID:-}" ] || return 0
  SPAWN_WT_UNDO=""
  # nothing ran in it yet: nothing to archive, and no cwd for lsof to find
  wt_py_run remove "--id=$SPAWN_WT_ID" --skip-cwd-check --archived >/dev/null 2>&1 \
    || echo "jarvis spawn: couldn't remove the worktree $SPAWN_CWD: jarvis doctor --apply removes it" >&2
}

# The launched run: its record's worktree keys (unless $2 says the record has them), the
# manifest bound to it, and the run that kept an adopted tree marked adopted, so only the
# new run has it active.
wt_bind() { # $1 = run, $2 = non-empty when its record already has the keys
  [ -n "${2:-}" ] || run_set "$1" worktree "$SPAWN_CWD" worktree_id "$SPAWN_WT_ID" worktree_base "$WT_BASE" worktree_purpose "$WT_PURPOSE" worktree_state active
  wt_py_run bind "--id=$SPAWN_WT_ID" "--run=$1" >/dev/null 2>&1 \
    || echo "warning: worktree $SPAWN_WT_ID isn't bound to run $1 (jarvis doctor lists it)" >&2
  [ -z "$SPAWN_WT_FROM" ] || run_set "$SPAWN_WT_FROM" worktree_state adopted worktree_adopted_by "$1"
}
