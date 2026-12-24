# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
# ---------------------------------------------------------------- start / status

cmd_start() {
  local me old who=""
  [ -f "$OPEN" ] || [ -z "$TEAM_CONF" ] || open_new || die "can't write $OPEN"
  [ -f "$OPEN" ] || die "no $OPEN — run jarvis:setup first"
  need_host
  start_managed "$@" && return
  # a non-Claude Jarvis: OPEN.md names its agent and model after the terminal id; Claude
  # Code here would be a second Jarvis the config doesn't run
  if ! lead_is_claude; then
    [ -z "${CLAUDECODE:-}" ] || [ "${1:-}" = --force ] \
      || die "$H/jarvis.conf runs Jarvis on $(lead_agent) (JARVIS_LEAD_AGENT=$(lead_agent)) and this is Claude Code: the user starts Jarvis with handoffs/bin/jarvis lead. jarvis start --force claims this terminal anyway"
    who=" · $(lead_agent)/$(lead_model)"
    [ -z "${JARVIS_LEAD_LAUNCHED_AGENT:-}" ] || [ "$JARVIS_LEAD_LAUNCHED_AGENT" = "$(lead_agent)" ] \
      || echo "jarvis: this Jarvis was started as $JARVIS_LEAD_LAUNCHED_AGENT, and $H/jarvis.conf now says $(lead_agent): the user restarts it with handoffs/bin/jarvis lead" >&2
  fi
  if [ "$HOST" = headless ]; then start_external "$who" "$@"; return; fi
  me=$(host self)
  [ -n "$me" ] || die "host $HOST gives no id for this terminal — run Jarvis in a Superset terminal, an Ultron session, a Rex tab or a tmux pane"
  old=$(jarvis_terminal)
  if [ -n "$old" ] && [ "$old" != "$me" ] && [ "${1:-}" != --force ] \
     && host list | grep -qxF "$old"; then
    die "another Jarvis ($old) is still open — ask the user, then: jarvis start --force"
  fi
  open_set "Jarvis session" "$me$who"
  mkdir -p "$STATE"
  # a launch from another terminal: its hooks' stamp isn't this Jarvis's idle time
  if ! lead_is_claude && lead_launch_stale; then
    if lead_lock; then lead_stamp unknown; lead_unlock; else lead_stamp unknown; fi
  fi
  provider_start_binding
  cmd_status
}

# A managed lead (lib/jarvis_core/lead_cli.py's lead-start): while its supervisor runs, only its
# current generation, in its terminal, may start, and the row is "<terminal> · <agent>/<model>",
# as the supervisor writes it at a handover; anyone else is refused, --force or not. 1: no
# managed lead runs, jarvis start's own rules apply.
start_managed() {
  local me who
  [ -e "$STATE/lead-owner.json" ] || [ -L "$STATE/lead-owner.json" ] || return 1
  [ "${JARVIS_ROLE:-}" != worker ] || die "a worker can't start as Jarvis (JARVIS_ROLE=worker)"
  if [ "$HOST" = headless ]; then me=$(hook_lead_jl) || me=external; else me=$(host self); fi   # headless: its jl-… id
  [ -n "$me" ] || me=-
  who=$(core_py lead-start --terminal "$me") || exit 1
  [ -n "$who" ] || return 1
  open_set "Jarvis session" "$me · $who" || die "can't write $OPEN"
  mkdir -p "$STATE"
  provider_start_binding
  cmd_status
}

# headless: Jarvis stays where the user runs it, a plain terminal or an ADE, with no
# terminal id. OPEN.md says "external"; the watcher never types into it or clears it, and
# its alerts wait in jarvis status until jarvis watch --ack. A Claude Jarvis's own session
# (CLAUDE_CODE_SESSION_ID, when it runs this) is bound in lead.external.json, so its
# prompt hook and the caps know it; a worker can't claim it.
start_external() { # $1 = " · agent/model" of a non-Claude lead (or ""), then cmd_start's arguments
  local who=$1 sid=${CLAUDE_CODE_SESSION_ID:-}
  [ "${JARVIS_ROLE:-}" != worker ] || die "a worker can't start as Jarvis (JARVIS_ROLE=worker)"
  [ -n "$who" ] || who=" · claude/${ANTHROPIC_MODEL:-default}"
  open_set "Jarvis session" "external$who" || die "can't write $OPEN"
  mkdir -p "$STATE"
  case "$sid" in *[!A-Za-z0-9_.:-]*) sid="" ;; esac
  if lead_is_claude && [ -n "$sid" ] && have jq; then
    jq -n --arg s "$sid" --arg r "$ROOTP" --argjson t "$(now)" '{agent: "claude", session_id: $s, root: $r, ts: $t}' \
      > "$STATE/lead.external.json.$$" && mv "$STATE/lead.external.json.$$" "$STATE/lead.external.json"
  else
    rm -f "$STATE/lead.external.json"
  fi
  echo "Jarvis session: external (headless host): workers run without terminals. Nothing wakes or clears this Jarvis automatically and no terminal ownership is checked: the watcher's alerts wait in jarvis status until jarvis watch --ack <token>"
  provider_start_binding
  cmd_status
}

# The explicit start command establishes identity; it does not invent a turn.
provider_start_binding() {
  local a g sid assoc m
  [ "${JARVIS_ROLE:-}" != worker ] && have jq || return 0
  a=$(lead_agent); m=$(lead_model); assoc=$(jarvis_terminal)
  if [ "$a" = claude ]; then
    sid=${CLAUDE_CODE_SESSION_ID:-}
    [ -n "$sid" ] && [ -n "$assoc" ] || return 0
    tm_json s:event run.start s:source registry s:role lead s:agent claude \
      j:binding "$(jq -cn --arg s "$sid" --arg a "$assoc" '{verified:true,native_session:$s,association:$a}')" | telemetry_emit
  else
    g=$(rec_get "$STATE/lead.launch" generation)
    if [ -n "$g" ]; then
      [ "$(rec_get "$STATE/lead.launch" agent)" = "$a" ] || return 0
    else
      # Repeated explicit starts on the same external association are idempotent.
      g=$(rec_get "$STATE/provider-lead-start" generation)
      if [ -z "$g" ] || [ "$(rec_get "$STATE/provider-lead-start" agent)" != "$a" ] \
         || [ "$(rec_get "$STATE/provider-lead-start" association)" != "$assoc" ]; then
        g="start-$(now)-$$"
        printf 'agent: %s\nassociation: %s\ngeneration: %s\n' "$a" "$assoc" "$g" > "$STATE/provider-lead-start"
      fi
    fi
    tm_json s:event run.start s:source registry s:role lead s:agent "$a" s:model "$m" s:model_source launch \
      j:binding "$(jq -cn --arg g "$g" '{verified:true,lead_generation:$g}')" | telemetry_emit
  fi
}

cmd_status() {
  local b line id brief ho ids="" n=0 changed claimed unclaimed sz b_band b_reason b_5h b_7d b_agy
  [ -f "$OPEN" ] || [ -z "$TEAM_CONF" ] || die "no $OPEN — run jarvis start, which makes it"
  [ -f "$OPEN" ] || die "no $OPEN — run jarvis:setup first"
  [ -z "$TEAM_CONF" ] || team_line

  b=$(band)
  telemetry_sync_runs
  provider_agy_refresh_bg
  provider_status "$b"
  case "$(printf '%s' "$b" | cut -f1)" in
    green|amber|red)
      b_band=$(printf '%s' "$b" | cut -f1)
      b_reason=$(printf '%s' "$b" | cut -f2)
      b_5h=$(printf '%s' "$b_reason" | cut -d, -f1)
      b_7d=$(printf '%s' "$b_reason" | sed -nE 's/.*( · 7d [0-9]+%( \(resets in [^)]+\))?).*/\1/p')
      case "$b_5h" in *" · 7d "*) b_7d="" ;; esac
      b_agy=$(provider_agy_summary "$b")
      open_set "Usage band" "$b_band (Claude: ${b_5h}${b_7d}${b_agy:+; $b_agy}, $(date +%H:%M))" ;;
  esac

  # every active Claude session on the machine, from Claude Code's session records
  cap_counts
  printf 'claude sessions: %s\n' "$(cap_summary)"
  lead_status
  status_jarvis_terminal
  fable_status
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    n=$((n + 1))
    id=$(printf '%s' "$line" | sed -n 's/.*term \([^ ]*\).*/\1/p')
    brief=$(printf '%s' "$line" | grep -o "$H/briefs/[^ ]*\.md" | head -n 1)
    ho=""
    [ -n "$brief" ] && ho=$(grep -l "^brief:[[:space:]]*$brief" "$H"/*.md 2>/dev/null | head -n 1)
    printf '  %s %s %s' "$(short "$id")" "$(printf '%s' "$line" | awk -F' · ' '{print $2}')" "$(basename "${brief:-?}" .md)"
    if [ -n "$ho" ]; then printf '  → %s (%s)\n' "$ho" "$(field status "$ho")"; else echo; fi
    run_ok "$id" && [ -f "$RUNS/$id" ] && printf '      budget: %s\n' "$(budget_line "$id")"
    run_ok "$id" && [ -f "$RUNS/$id" ] && [ -n "$(run_get "$id" worktree)" ] && status_tree "$id"
    if hl_is "$id"; then status_headless "$id"; continue; fi   # its own summary: no screen to triage
    [ -n "$id" ] && [ -z "$ho" ] && ids="$ids $id"
  done <<EOF
$(running_lines)
EOF
  [ $n = 0 ] && echo "  no workers running"
  status_inbox

  if [ -n "$ids" ]; then
    echo "workers still at it:"
    if [ -x "$BIN/jev.sh" ]; then
      # shellcheck disable=SC2086
      "$BIN/jev.sh" triage $ids 2>/dev/null | sed 's/^/  /'
    else
      for id in $ids; do
        printf '  %s\n' "$(short "$id")"
        host read "$id" 40 | sed -e 's/[[:space:]]*$//' | grep -v '^$' | tail -n 4 | sed 's/^/      /'
      done
    fi
  fi

  # handoffs on disk that no running worker accounts for
  for ho in "$H"/*.md; do
    [ -f "$ho" ] || continue
    case "$(basename "$ho")" in OPEN.md|OPEN.*.md|OPEN-*.md|TEMPLATE.md|JARVIS.md|LESSONS.md|NOTES.md) continue ;; esac
    brief=$(field brief "$ho")
    running_lines | grep -q "${brief:-@@none@@}" && continue
    echo "handoff not tied to a running worker: $ho ($(field status "$ho"))"
  done
  status_tree_handoffs

  changed=$(git status --porcelain -uall 2>/dev/null | grep -v " $H/" | wc -l | tr -d ' ')
  claimed=0
  for ho in "$H"/*.md; do
    [ -f "$ho" ] || continue
    case "$(basename "$ho")" in OPEN.md|OPEN.*.md|OPEN-*.md|TEMPLATE.md|JARVIS.md|LESSONS.md|NOTES.md) continue ;; esac
    claimed=$((claimed + $(listed_files "$ho" | wc -l)))
  done
  unclaimed=$((changed - claimed)); [ $unclaimed -lt 0 ] && unclaimed=0
  printf 'git: %s changed outside handoffs/ · about %s not in any handoff yet · %s\n' \
    "$changed" "$unclaimed" "$(git log -1 --format='last commit %h %ar' 2>/dev/null)"
  n=$(awk '/^## /{on = ($0 ~ /^## To-do/); next} on && /^- /' "$OPEN" | wc -l | tr -d ' ')
  q=$(awk '/^## /{on = ($0 ~ /^## Questions for the user/); next} on && /^- /' "$OPEN" | wc -l | tr -d ' ')
  sz=$(wc -c < "$OPEN" | tr -d ' ')
  printf '%s: %s question(s) for the user · %s to-do · %s KB\n' "${OPEN##*/}" "$q" "$n" "$(( (sz + 512) / 1024 ))"
  open_checks "$sz"
  lessons_hint
  models_status_line
  watch_running || echo "watcher: not running — start it: handoffs/bin/jarvis watch --start"
  cmd_leftovers --quiet
  core_py machine status || :  # machine load over JARVIS_LOAD_WARN, leftover selftest tmux servers: lib/jarvis_core/machine.py
  cmd_doctor --quiet
}

status_tree() { # $1 = run with a worktree: where it works, from which base, and what merge does with it
  local r=$1 w
  w=$(run_get "$r" worktree)
  printf '      worktree: %s · base %s · %s%s\n' "$w" "$(run_get "$r" worktree_base | cut -c1-7)" \
    "$(run_get "$r" worktree_state)" "$([ -d "$w" ] || echo ' · its tree is GONE (jarvis doctor)')"
}

# A tree worker writes its handoff into the main checkout's handoffs/ (its prompt says so),
# where merge and the watcher look. One it wrote inside its tree instead is found here.
status_tree_handoffs() {
  local r t f b
  type wt_trees >/dev/null 2>&1 || return 0
  wt_trees | while read -r r t; do
    [ "$r" != - ] && [ -d "$t/$H" ] && [ "$(run_get "$r" state)" = running ] || continue
    b=$(run_get "$r" brief)
    for f in "$t/$H"/*.md; do
      [ -f "$f" ] || continue
      # shellcheck disable=SC2016 # the backticks are literal: a brief field may be `quoted`
      [ "$(field brief "$f" | tr -d '`' | awk '{print $1}')" = "$b" ] || continue
      git -C "$t" ls-files --error-unmatch -- "$H/${f##*/}" >/dev/null 2>&1 && continue
      echo "handoff written inside worktree ${t##*/}: move it to handoffs/ ($f)"
    done
  done
}

status_headless() { # $1 = run: its invocation, process, resume, log path and last four lines
  local r=$1 d ph ex
  d=$(headless_status "$r") || { echo "      headless: its state can't be read ($(hl_msg "$d")) — jarvis doctor"; return 0; }
  ph=$(hl_val "$d" .effective_phase)
  case "$ph" in
    running) ph="running pid $(hl_val "$d" .cli.pid)" ;;
    exited|interrupted) ex=$(hl_val "$d" .exit_code); [ -n "$ex" ] || ex="signal $(hl_val "$d" .signal)"; ph="$ph ($ex)" ;;
  esac
  printf '      worker run %s · invocation %s · %s · resume: %s\n' "$r" "$(hl_val "$d" .invocation)" "$ph" \
    "$(if [ "$(hl_val "$d" .resume.available)" = true ]; then echo available; else hl_val "$d" .resume.reason; fi)"
  printf '      log: %s\n' "$(hl_val "$d" .log)"
  headless_read "$r" 40 2>/dev/null | grep -v '^[[:space:]]*$' | tail -n 4 | cut -c1-200 | sed 's/^/        /'
}

status_inbox() { # the watcher's alerts waiting for Jarvis (any host), with the token that acknowledges them
  local ev
  # the PR poller and its alerts, from local files only (watch --pr-status runs no gh and no network)
  if [ "${JARVIS_PR_POLL_MIN:-0}" != 0 ] || grep -q '^pr_meta: ' "$PENDING" 2>/dev/null || [ -f "$STATE/pr-state.json" ]; then
    core_py watch --pr-status 2>/dev/null || true
  fi
  [ -f "$PENDING" ] || return 0
  ev=$(pending_get events)
  [ -n "$ev" ] || return 0
  echo "alerts waiting for Jarvis (handled? handoffs/bin/jarvis watch --ack $(pending_token)):"
  printf '%s\n' "$ev" | tr ';' '\n' | sed -e 's/^[[:space:]]*//' -e '/^$/d' -e 's/^/  /'
  # a managed lead's transition holds them (lib/jarvis_core/watch.py's Lead): why, from the effective lead
  { [ -e "$STATE/lead-owner.json" ] || [ -L "$STATE/lead-owner.json" ]; } && have jq || return 0
  ev=$(core_py lead-effective --json 2>/dev/null | jq -r 'select(.source != "primary" and .deliver != true) | .reason // "the owner state"' 2>/dev/null)
  [ -z "$ev" ] || echo "  held: $ev — they go to the lead once the handover ends (jarvis handover --status)"
}

# Quiet when healthy: the terminal OPEN.md records for Jarvis is open and is this one.
# A host restart gives Jarvis a new terminal id while OPEN.md keeps the dead one, and the
# watcher then wakes a terminal that no longer exists.
status_jarvis_terminal() {
  local rec me terms
  { [ -z "$HOST" ] || [ "$HOST" = headless ] || jarvis_external || [ "${JARVIS_ROLE:-}" = worker ]; } && return 0
  rec=$(jarvis_terminal)
  [ -n "$rec" ] || return 0
  me=$(host self 2>/dev/null || true)
  terms=$(host list 2>/dev/null || true)
  if [ -n "$terms" ] && ! printf '%s\n' "$terms" | grep -qxF "$rec"; then
    echo "jarvis: recorded terminal $(short "$rec") in ${OPEN##*/} is no longer open — watcher wakes won't reach you; run handoffs/bin/jarvis start"
  elif [ -n "$me" ] && [ "$me" != "$rec" ]; then
    echo "jarvis: ${OPEN##*/} points at terminal $(short "$rec"), not this terminal ($(short "$me")) — watcher wakes go there; run handoffs/bin/jarvis start if this is Jarvis"
  fi
}

# A non-Claude Jarvis: its model and idle time, whether the watcher can clear it, and
# loudly, a quota error its screen or its hooks showed (lead-limit, written by the
# watcher or jarvis hook lead). A Claude Jarvis: nothing.
lead_status() {
  local a m e t idle why launched
  jarvis_external && echo "jarvis: external (headless host): no automatic wake, clear or reset; the watcher's alerts wait here until jarvis watch --ack"
  ! jl_id "$(jarvis_terminal)" || echo "jarvis: a managed lead with no terminal ($(jarvis_terminal)): jarvis read, jarvis send and the watcher reach it through its supervisor"
  { [ -e "$STATE/lead-owner.json" ] || [ -L "$STATE/lead-owner.json" ]; } && core_py lead-handover --status --line 2>/dev/null
  # why the watcher's automatic handover waits (watch.py's Handover: handover.hold, "<epoch> <reason>")
  if [ -s "$STATE/handover.hold" ] && [ -e "$STATE/lead-owner.json" ]; then
    t=$(head -n 1 "$STATE/handover.hold" | cut -d' ' -f1 | tr -cd 0-9)
    printf 'jarvis: automatic handover held since %s: %s\n' "$(date -r "${t:-0}" +%H:%M 2>/dev/null || date -d "@${t:-0}" +%H:%M 2>/dev/null)" \
      "$(head -n 1 "$STATE/handover.hold" | cut -d' ' -f2- | tr -d '\000-\037')"
  fi
  case "${JARVIS_LEAD_AGENT:-claude}" in
    claude|agy|codex|opencode) ;;
    *) echo "JARVIS_LEAD_AGENT=$JARVIS_LEAD_AGENT is not claude, agy, codex or opencode: Jarvis is treated as Claude, and jarvis lead won't start it"; return 0 ;;
  esac
  case "$(lead_agent)" in claude|none) return 0 ;; esac   # the effective lead (lead-owner.json's when managed)
  a=$(lead_agent); m=$(lead_model); e=$(lead_effort)
  idle=$(jarvis_idle_min)
  printf 'jarvis: %s/%s%s · not counted toward the Claude caps%s\n' "$a" "${m:-(no model)}" "${e:+ $e}" "${idle:+ · idle $idle min}"
  why=$(lead_validate) || echo "jarvis: $why"
  launched=$(rec_get "$STATE/lead.launch" agent)
  [ -z "$launched" ] || [ "$launched" = "$a" ] \
    || echo "jarvis: the running Jarvis was started on $launched; $H/jarvis.conf now says $a — the user restarts it with handoffs/bin/jarvis lead"
  ! lead_launch_stale \
    || echo "jarvis: jarvis lead last started Jarvis in terminal $(short "$(rec_get "$STATE/lead.launch" terminal)"), not ${OPEN##*/}'s $(short "$(jarvis_terminal)"): its hooks don't reach this one, so its idle time is unknown — the user restarts it here with handoffs/bin/jarvis lead"
  case "$(lead_get reset)" in
    requested) echo "jarvis: the watcher sent it $(lead_attr CLEAR) and waits for a new session to confirm it: no clear until then" ;;
    unconfirmed) echo "jarvis: reset unconfirmed: after $(lead_attr CLEAR) its turns still came from the old session, so the watcher won't clear it again until jarvis lead restarts it" ;;
    *) [ -n "$idle" ] || echo "jarvis: idle unknown; automatic clear disabled until turn signals arrive" ;;
  esac
  [ "$(lead_get prompt)" != pending ] || echo "jarvis: the prompt after the watcher's clear hasn't reached it yet; the watcher sends it again"
  [ -f "$STATE/lead-limit" ] || return 0
  t=$(rec_get "$STATE/lead-limit" t)
  printf 'JARVIS IS LIMITED: its %s showed "%s" at %s (%s/%s). %s\n' \
    "$(rec_get "$STATE/lead-limit" source)" "$(rec_get "$STATE/lead-limit" text)" \
    "$(date -r "${t:-0}" +%H:%M 2>/dev/null || date -d "@${t:-0}" +%H:%M 2>/dev/null)" "$a" "${m:-?}" "$(lead_attr ADVICE)"
}

# jarvis lead [--print] [--force] [--detach] [--no-ui] [--primary | --recover]: Jarvis on its lead agent, in this
# terminal, launched as JARVIS_AGENT_<cli> launches a worker, through its row's PREPARE
# (lib/lead.sh): Jarvis's own hooks, which name this launch's generation, and the start prompt
# that tells it it is Jarvis. --print writes a preview of the launch (handoffs/.jarvis/launch/
# lead/preview, never the running one's files) and shows it; --force skips only the check that
# agy has the jarvis plugin.
# agy and claude run managed (lead_managed): this terminal becomes the lead supervisor's
# (lib/jarvis_core/lead_supervisor.py), which runs each generation's launch script in a PTY
# and can replace it in place at a handover (jarvis handover). A supervisor already running
# is reported, not doubled; --primary asks it for jarvis.conf's lead back (with none running,
# that lead starts); --recover verifies and stops what a dead supervisor left. codex and
# opencode run as before: the agent's own launch script, exec'd here. A managed state left
# behind doesn't change that: an active owner with no supervisor is stale, --primary archives
# it, and a handover left unfinished is refused with what to run.
# On headless a managed lead's terminal is a logical jl-… id (OPEN.md's row and host() name it,
# lib/hosts.sh routes it to the supervisor); --detach runs that supervisor with no terminal at
# all. A custom host that doesn't declare lead-supervised gets a diagnostic and nothing else.
cmd_lead() {
  local x print=0 force=0 primary=0 recover=0 detach=0 no_ui=0 a cli m e cmd why out d gen launch prompt me old
  for x; do
    case "$x" in --print) print=1 ;; --force) force=1 ;; --primary) primary=1 ;; --recover) recover=1 ;; --detach) detach=1 ;; --no-ui) no_ui=1 ;;
      *) die "usage: jarvis lead [--print] [--force] [--detach] [--no-ui] [--primary | --recover]" ;; esac
  done
  if [ $((primary + recover)) -gt 1 ] || { [ $print = 1 ] && [ $((primary + recover + detach)) -ge 1 ]; } \
     || { [ $detach = 1 ] && [ $recover = 1 ]; }; then
    die "usage: jarvis lead [--print] [--force] [--detach] [--no-ui] [--primary | --recover]"
  fi
  case "${JARVIS_LEAD_AGENT:-claude}" in
    claude|agy|codex|opencode) ;;
    *) die "JARVIS_LEAD_AGENT=$JARVIS_LEAD_AGENT in $H/jarvis.conf: give claude, agy, codex or opencode" ;;
  esac
  if [ $print = 0 ]; then
    [ -z "${CLAUDECODE:-}${ANTIGRAVITY_AGENT:-}${OPENCODE:-}${CODEX_THREAD_ID:-}${CODEX_SHELL:-}${JARVIS_LEAD_GENERATION:-}" ] && [ "${JARVIS_ROLE:-}" != worker ] \
      || die "this runs inside an agent: the user runs jarvis lead in a terminal of their own (--print shows the launch)"
    # a custom host runs a managed lead only once it declares it can (lib/hosts.sh): never a guess
    if ! lead_host_supervised && lead_managed "${JARVIS_LEAD_AGENT:-claude}"; then
      die "host $HOST doesn't declare lead-supervised (${HOST}_lead_supervised in $BIN/hosts/$HOST.sh): a managed lead (agy, claude) needs a terminal whose id stays the same and workers in process sessions of their own. Nothing started; run it on Superset, Ultron, Rex, tmux or headless, or set JARVIS_LEAD_AGENT=codex or opencode"
    fi
    [ $detach = 0 ] || [ "$HOST" = headless ] || die "jarvis lead --detach is for the headless host (no terminal); on $HOST, run jarvis lead in the terminal the lead keeps"
    [ $recover = 0 ] || core_exec lead-supervisor recover
    if [ -e "$STATE/lead-owner.json" ] && core_py lead-supervisor rpc status >/dev/null 2>&1; then
      [ $primary = 0 ] || core_exec lead-handover --primary
      echo "jarvis: a managed lead already runs here ($(core_py lead-handover --status --line 2>/dev/null | head -n 1)): nothing started. jarvis lead --primary asks it for $H/jarvis.conf's lead back"
      return 0
    fi
    if [ $primary = 1 ] && [ -e "$STATE/lead-owner.json" ]; then
      core_py lead-primary || exit $?
      lead_eff_init
    elif [ -e "$STATE/lead-owner.json" ] && lead_managed "${JARVIS_LEAD_AGENT:-claude}" \
         && have jq && jq -e --arg a "${JARVIS_LEAD_AGENT:-claude}" '.phase == "active" and .active.agent != $a' "$STATE/lead-owner.json" >/dev/null 2>&1 \
         && [ -z "${LEAD_EFF_AGENT:-}" ]; then
      # The effective projection is empty only when the configured primary stands.
      # lead-primary rechecks the supervisor and orphan children before changing ownership.
      core_py lead-primary || exit $?
      lead_eff_init
    elif [ -e "$STATE/lead-owner.json" ] && ! lead_managed "${JARVIS_LEAD_AGENT:-claude}"; then
      core_py lead-primary --check || exit $? # codex, opencode: never the managed agent, silently
    fi
  fi
  a=$(lead_agent)
  [ "$a" != none ] || die "the last handover failed and no lead owns this checkout: jarvis handover --status shows it; jarvis handover --retry <id> or jarvis lead --primary"
  [ $primary = 0 ] || lead_managed "$a" || [ ! -e "$STATE/lead-owner.json" ] || die "jarvis lead --primary: $a doesn't run managed (agy and claude do)"
  [ $detach = 0 ] || lead_managed "$a" || die "jarvis lead --detach: $a doesn't run managed (agy and claude do)"
  cli=$(lead_attr CLI "$a"); m=$(lead_model); e=$(lead_effort)
  if lead_managed "$a"; then
    [ -n "$m" ] || m=$(lead_attr DEFAULT_MODEL "$a")
    [ -n "$e" ] || e=$(lead_attr DEFAULT_EFFORT "$a")
  fi
  why=$(lead_validate) || die "$why"
  cmd=$(agent_cmd "$cli") || die "no launch line for $cli: JARVIS_AGENT_$cli is empty"
  why=$(lead_instructions) || die "$why: a $a Jarvis reads its instructions from there. Re-run jarvis:setup (or its upgrade) to copy them"
  if [ $print = 0 ]; then
    have "$cli" || die "no $cli on PATH: install it first"
    if [ "$a" = agy ] && [ $force = 0 ] && have jq && out=$(agy plugin list --json 2>/dev/null) \
       && ! printf '%s' "$out" | jq -e 'any(.[]?; .name == "jarvis" and .enabled != false)' >/dev/null 2>&1; then
      die "agy has no jarvis plugin, so it has no jarvis:run skill: run agy plugin import claude (it copies your Claude Code plugins) or agy plugin install <the jarvis plugin's folder> once. --force starts it anyway"
    fi
    need_host
    me=$(host self)
    # headless: this plain terminal, with no id. A managed lead gets a logical one, jl-<16 hex>,
    # for as long as its owner state lasts (the last supervisor's, else a new one); an
    # unmanaged one is external, as its start marks it
    if [ "$HOST" = headless ]; then
      me=external
      if lead_managed "$a"; then
        me=$(jq -r '.terminal // empty | strings' "$STATE/lead-owner.json" 2>/dev/null)
        jl_id "$me" || me="jl-$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"
        jl_id "$me" || die "can't make a terminal id for the headless lead"
      fi
    fi
    [ -n "$me" ] || die "host $HOST gives no id for this terminal — run jarvis lead in a Superset terminal, an Ultron session, a Rex tab or a tmux pane"
    old=$(jarvis_terminal)
    if [ -n "$old" ] && [ "$old" != "$me" ] && host list | grep -qxF "$old"; then
      die "another Jarvis ($old) is still open — close it first, or ask it to; jarvis lead doesn't take it over"
    fi
    if lead_managed "$a"; then
      # the supervisor runs this terminal from here: it claims or creates lead-owner.json and
      # runs _lead-prepare (lib/lead.sh's lead_prepare_job) for each generation's launch
      # --detach (headless): the supervisor in an OS session of its own, its log under
      # launch/lead/<boot>/; this returns once it has registered
      [ $detach = 1 ] || [ $no_ui = 1 ] || ! type ui_maybe_start_for_lead >/dev/null 2>&1 || ui_maybe_start_for_lead
      set -- --terminal "$me" --agent "$a" --model "$m" --effort "$e" -- "$BASH" "$(core_runner)" _lead-prepare
      [ $detach = 0 ] || set -- --detach "$@"
      core_exec lead-supervisor run "$@"
    fi
    gen="$(now)-$$-${RANDOM:-0}"
    launch="$STATE/launch/lead.sh"
    # agy keeps its hooks where they always were; the others' files go in a folder per launch
    if [ "$a" = agy ]; then d="$STATE/launch/lead"; else d="$STATE/launch/lead/g-$gen"; fi
  else
    gen=preview; d="$STATE/launch/lead/preview"; launch="$d/lead.sh"
  fi
  mkdir -p "$d" || die "can't make $d"
  prompt="$(lead_role) run handoffs/bin/jarvis start, then tell the user what is open."
  if lead_managed "$a"; then # --print: the managed launch script as the supervisor would run it
    # shellcheck disable=SC2034 # read by lead_agent, lead_model and lead_effort
    LEAD_EFF_AGENT=$a LEAD_EFF_MODEL=$m LEAD_EFF_EFFORT=$e
    lead_write_launch "$d" "$gen" "$a" "$m" "$e" "$prompt" || die "can't write the launch for $a ($launch)"
    printf 'JARVIS_MODEL=%s JARVIS_EFFORT=%s %s\n' "$m" "$e" "$launch"
    printf 'managed: the lead supervisor runs it (this is the preview generation; a real one gets a folder of its own)\n'
    sed 's/^/  /' "$launch"
    printf 'prompt: %s\n' "$prompt"
    return 0
  fi
  # a subshell: a PREPARE that fails (it says why) leaves no launch script behind
  (
    echo "# written by jarvis lead: Jarvis on $a, in the terminal that ran it"
    echo "unset CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_CODE_ENTRYPOINT JARVIS_ROLE JARVIS_BRIEF JARVIS_RUN"
    echo "export JARVIS_ROLE=lead JARVIS_LEAD_LAUNCHED_AGENT=$a"
    "$(lead_attr PREPARE)" "$ROOT/$d" "$gen" "$(tmux_sq "$ROOT/$BIN/jarvis")" || exit 1
    echo "$cmd"
  ) > "$launch.$$" && mv "$launch.$$" "$launch" || { rm -f "$launch.$$"; die "can't write the launch for $a ($launch)"; }
  if [ $print = 1 ]; then
    printf 'JARVIS_MODEL=%s JARVIS_EFFORT=%s sh %s\n' "$m" "$e" "$launch"
    sed 's/^/  /' "$launch"
    printf 'prompt: %s\n' "$prompt"
    return 0
  fi
  # this launch is now the one: older launches' hooks are stale, its state starts afresh
  lead_lock || die "can't lock $STATE/lead.lock (a hook holding it?): try again"
  printf 'agent: %s\nterminal: %s\ngeneration: %s\n' "$a" "$me" "$gen" > "$STATE/lead.launch.$$" && mv "$STATE/lead.launch.$$" "$STATE/lead.launch" \
    || { lead_unlock; die "can't write $STATE/lead.launch"; }
  rm -f "$STATE/lead.state"; lead_limit_clear; lead_stamp unknown
  lead_unlock
  for x in "$STATE"/launch/lead/g-*; do [ "$x" = "$d" ] || rm -rf "$x"; done
  [ $no_ui = 1 ] || ! type ui_maybe_start_for_lead >/dev/null 2>&1 || ui_maybe_start_for_lead
  exec env JARVIS_AGENT="$cli" JARVIS_MODEL="$m" JARVIS_EFFORT="$e" JARVIS_PROMPT="$prompt" sh "$launch"
}

open_checks() { # $1 = OPEN.md's size in bytes; one line per check that fires, nothing when clean
  local n=0 no text name merged on=${OPEN##*/}
  [ "$1" -gt $((JARVIS_OPEN_MAX_KB * 1024)) ] && printf '%s is %s KB (limit %s): move finished notes to jarvis log; one line per item\n' \
    "$on" "$(( ($1 + 512) / 1024 ))" "$JARVIS_OPEN_MAX_KB"
  awk -v on="$on" '/^## /{t = $0; sub(/[[:space:]]+$/, "", t)
    if (t != "## Questions for the user" && t != "## Running workers" && t != "## Waiting on Jarvis" && t != "## To-do")
      printf "%s has a section that belongs in the log: \"%s\"\n", on, t}' "$OPEN"
  n=$(awk '/^## /{on = ($0 ~ /^## To-do/); next} on && /^- / && length($0) > 300' "$OPEN" | wc -l | tr -d ' ')
  [ "$n" = 1 ] && echo "1 to-do line over 300 characters"
  [ "$n" -gt 1 ] && echo "$n to-do lines over 300 characters"
  # a To-do or Waiting-on-Jarvis line still naming a brief or handoff that's merged
  # shellcheck disable=SC2016 # the backticks are literal: a brief field may be `quoted`
  merged=$(sed -n 's/^brief:[[:space:]]*`\{0,1\}\([^[:space:]`]*\).*/\1/p' "$H"/merged/*.md 2>/dev/null)
  n=0
  while IFS="$TAB" read -r no text; do
    for name in $(printf '%s' "$text" | grep -oE "$H/(briefs/)?[A-Za-z0-9._-]+\.md"); do
      case "$name" in
        "$H"/briefs/*) printf '%s\n' "$merged" | grep -qxF "$name" || continue ;;
        *) [ ! -e "$name" ] && [ -f "$H/merged/${name#"$H"/}" ] || continue ;;
      esac
      n=$((n + 1)); [ $n -le 5 ] && echo "$on line $no names $name, already merged"
      break
    done
  done <<EOF
$(awk '/^## /{on = ($0 ~ /^## (To-do|Waiting on Jarvis)/); next} on && /^- / {print NR "\t" $0}' "$OPEN")
EOF
  [ $n -gt 5 ] && echo "… and $((n - 5)) more"
  return 0
}

# Team mode (a local conf): this person's role, branch and notes file, and the notes
# file jarvis start makes when it isn't there yet
team_line() {
  printf 'role: %s · branch: %s · notes: %s\n' "$TEAM_ROLE" "$(git symbolic-ref -q --short HEAD 2>/dev/null || echo "(detached)")" "$OPEN"
}

open_new() {
  mkdir -p "$(dirname "$OPEN")" || return 1
  cat > "$OPEN" <<'EOF' || return 1
# Open items

Jarvis reads this first, every session, and keeps it current. One line per
item. Finished notes go to `jarvis log`, not here. Team mode: this is one
person's notes file, and each teammate's Jarvis keeps its own.

Jarvis session: <terminal id — `handoffs/bin/jarvis start` writes it>
Usage band: <green | amber | red> — Claude; `handoffs/bin/jarvis status` writes it from the statusline reading

## Questions for the user

## Running workers

## Waiting on Jarvis

## To-do
EOF
  echo "made $OPEN"
}

lessons_hint() { # one line when 10+ merged handoffs are unread by the lessons pass, a lesson has expired or the check fails; silent otherwise
  local out n key line="" c="$STATE/lessons-hint"
  command -v python3 >/dev/null 2>&1 && [ -f "$BIN/jarvis-lessons.py" ] || return 0
  # it reads every merged handoff, so the answer is kept until one of these changes: the day
  # (an entry can expire), the merged handoffs, LESSONS.md or the lessons pass's own state
  key=$( { date +%F; ls -lR "$H/merged" "$H/LESSONS.md" "$STATE/lessons"; } 2>/dev/null | cksum)
  if [ -f "$c" ] && [ "$(sed -n 1p "$c")" = "$key" ]; then sed -n 2p "$c"; return 0; fi
  out=$(python3 -I "$BIN/jarvis-lessons.py" status 2>&1) \
    || { line="lessons: can't be checked (${out##*lessons: }) — jarvis lessons status"; line=$(printf '%s' "$line" | tr '\n' ' '); out=""; }
  n=$(printf '%s' "$out" | sed -n 's/.*"new_handoffs":\([0-9][0-9]*\).*/\1/p')
  if [ "${n:-0}" -ge 10 ]; then
    line="lessons: $n handoffs since the last pass — jarvis lessons propose"
  elif printf '%s' "$out" | grep -q '"expired_ids":\["'; then
    line="lessons: an entry has expired — jarvis lessons propose"
  fi
  [ -d "$STATE" ] && printf '%s\n' "$key" ${line:+"$line"} 2>/dev/null > "$c.$$" && mv -f "$c.$$" "$c"
  [ -z "$line" ] || printf '%s\n' "$line"
  return 0
}

log_file() { # $1 = YYYY-MM: jarvis log's month file; team mode's owner gets one of their own
  printf '%s' "$H/log/$1${JARVIS_OWNER:+.$JARVIS_OWNER}.md"
}

cmd_log() { # jarvis log "<text>": one line on this month's log; the text is data, written as given
  local now month f
  [ -n "$*" ] || die "usage: jarvis log '<text>'"
  now=$(date '+%Y-%m-%d %H:%M'); month=$(printf '%s' "$now" | cut -c1-7)
  f=$(log_file "$month")
  mkdir -p "$H/log" || die "can't make $H/log"
  [ -f "$f" ] || printf '# Jarvis log %s\n\n' "$month" > "$f"
  printf -- '- %s · %s\n' "$now" "$(printf '%s' "$*" | tr '\n\r' '  ')" >> "$f" || die "can't write $f"
  echo "logged: $f"
}
