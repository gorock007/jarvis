# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
# ---------------------------------------------------------------- hooks

# Shared with the early event hook, before config loading. Configuration names such as
# JARVIS_LEAD_AGENT are not launch markers; unmanaged launchers also set LAUNCHED_AGENT.
hook_managed() {
  [ -e "$STATE/lead-owner.json" ] || [ -L "$STATE/lead-owner.json" ] \
    || [ -n "${JARVIS_LEAD_GENERATION:-}${JARVIS_LEAD_BOOT:-}${JARVIS_LEAD_TERMINAL:-}${JARVIS_LEAD_SOCKET:-}${JARVIS_LEAD_REQUEST:-}" ]
}

# Exactly one Python check per callback, also usable before core.sh/config are loaded.
# Return 2 only for the no-state fast path or the core's explicit legacy response;
# Python errors (including exit 2 without that response) drop managed callbacks.
hook_lead_fence() { # kind, agent, generation, actual terminal
  local reply rc
  hook_managed || return 2
  reply=$( (
    command -v python3 >/dev/null 2>&1 || exit 1
    for v in ROOT ROOTP OPEN HOST TEAM_ROLE TEAM_CONF JHOME CLAUDE_DIR BASH RUNNER CALLER_PWD LIB ENVKEYS; do
      export "JARVIS_CORE_$v="
    done
    # shellcheck disable=SC2153 # ROOT is supplied by jarvis or the early event branch
    export JARVIS_CORE_ROOT="$ROOT"
    python3 -I -B -X utf8 "$JARVIS_LIB/jarvis_core/__main__.py" lead-hook \
      "$1" "$3" "${JARVIS_LEAD_BOOT:-}" "$2" "${4:-external}"
  ) 2>/dev/null ); rc=$?
  case "$rc:$reply" in 0:) return 0 ;; 2:legacy) return 2 ;; *) return 1 ;; esac
}

hook_lead_hash() {
  if command -v shasum >/dev/null 2>&1; then shasum -a 256
  elif command -v sha256sum >/dev/null 2>&1; then sha256sum
  else return 1; fi
}

# Under lead.lock, suppress repeated deliveries of the same callback. The last payload
# per hook stream (kind included) allows identical stops again after a new working event.
# A native prompt/turn/event id gets its own receipt, so delayed duplicates also drop.
# Receipts live in lead.state, which bind archives and clears at each generation change.
hook_lead_once() { # stream, kind, payload
  local key="callback-$1" hash old id
  [ "$2" != launch ] || key="$key-launch"
  id=$(printf '%s' "$3" | jq -r '(.prompt_id // .turn_id // .event_id // empty) | strings' 2>/dev/null)
  if [ -n "$id" ]; then
    hash=$(printf '%s\n%s' "$2" "$id" | hook_lead_hash) || return 1
    key="$key-${hash%% *}"
  fi
  hash=$(printf '%s\n%s' "$2" "$3" | hook_lead_hash) || return 1
  hash=${hash%% *}
  old=$(awk -v k="$key" 'index($0, k ": ") == 1 {print substr($0, length(k) + 3); exit}' "$STATE/lead.state" 2>/dev/null)
  [ "$hash" != "$old" ] || return 1
  lead_put "$key" "$hash"
}

hook_managed_stamp() { # kind; keep the legacy first line for existing idle readers
  printf '%s %s\ngeneration: %s\n' "$(now)" "$1" "$JARVIS_LEAD_GENERATION" > "$STATE/lead.stamp.$$" \
    && mv "$STATE/lead.stamp.$$" "$STATE/lead.stamp"
}

# UserPromptSubmit, Jarvis's terminal only: after a long idle the prompt cache has
# expired, and the next turn would write the whole context again. Stop the prompt
# once and suggest /clear; sending it again goes through.
# A headless worker is its run (JARVIS_RUN, hl-…, with its invocation's variables), on
# whatever host this runs: its sessions are recorded as a terminal's are, and it is never
# the lead. An external lead (Jarvis session: external) has no terminal: its Claude
# session is the one bound in lead.external.json (jarvis start binds the session it runs
# in), and only that one's prompts count as Jarvis's.
hook_prompt() {
  local in sid tp prompt me ms ts vq="" fence=2
  have jq || exit 0
  in=$(cat)
  me=$(hook_self)
  if [ "${JARVIS_ROLE:-}" = worker ] || { [ -n "$me" ] && [ "$(run_get "$me" state)" = running ]; }; then
    fence=1 # preserve worker accounting, never accept inherited lead markers
  else
    if hook_managed; then
      [ -d "$STATE" ] || exit 0
      lead_lock || exit 0
      trap lead_unlock EXIT
    fi
    hook_lead_fence prompt claude "${JARVIS_LEAD_GENERATION:-}" "$me"; fence=$?
    [ "$fence" != 1 ] || exit 0
    [ "$fence" != 0 ] || hook_lead_once prompt working "$in" || exit 0
  fi
  sid=$(printf '%s' "$in" | jq -r '.session_id // empty')
  # every terminal: which Claude sessions ran in it, so `jarvis leftovers` can
  # tell what a worker started even after it ran /clear (tmux pane ids are %N)
  case "$me$sid" in
    *[!A-Za-z0-9_%-]*) ;;
    *) if [ -n "$me" ] && [ -n "$sid" ] && ! grep -qxF "$sid" "$STATE/sessions/$me" 2>/dev/null; then
         mkdir -p "$STATE/sessions" && echo "$sid" >> "$STATE/sessions/$me"
       fi ;;
  esac
  hook_prompt_worker "$me" "$sid"
  hook_jarvis "$me" "$sid" "$fence" || exit 0
  [ -n "$me" ] || me=external
  tp=$(printf '%s' "$in" | jq -r '.transcript_path // empty')
  prompt=$(printf '%s' "$in" | jq -r '.prompt // empty')
  [ -n "$sid" ] && [ -f "$tp" ] || exit 0
  mkdir -p "$STATE"
  # the watcher reads this to tell how long Jarvis has been idle
  jq -n --arg t "$me" --arg s "$sid" --arg p "$tp" --argjson ts "$(now)" --arg g "${JARVIS_LEAD_GENERATION:-}" \
    '{terminal: $t, session_id: $s, transcript_path: $p, ts: $ts} + (if $g == "" then {} else {generation: ($g|tonumber)} end)' > "$STATE/session.json"
  case "$prompt" in /*) exit 0 ;; esac
  # Vision (JARVIS_VISION=1): the user's message, queued as feedback before the guard, so a
  # resend the guard lets through is the same message (Vision dedupes it)
  vision_capture "$sid" "$prompt" && vq=1

  # telemetry: Jarvis, verified just above, registered (or found) by its terminal and session,
  # its prompt, and the turn it starts unless the guard below stops the prompt
  ms=$(tm_ms); ts=$(tm_tok "$sid")
  local binding="\"native_session\":\"$ts\""
  [ "$fence" != 0 ] || binding="$binding,\"lead_generation\":\"$JARVIS_LEAD_GENERATION\""
  set -- s:source hook s:role lead s:agent claude n:observed_at_ms "$ms" j:binding "{$binding}"
  if [ -n "$ts" ]; then
    tm_json s:event run.start s:source hook s:role lead s:agent claude \
      j:binding "{\"verified\":true,$binding,\"association\":\"$(tm_tok "$me")\"}" | telemetry_emit
    tm_json "$@" s:event claude.activity j:activity "{\"kind\":\"prompt\",\"evidence_at_ms\":$ms}" | telemetry_emit
  fi
  hook_guard "$tp" "$sid" && return 0
  [ -z "$ts" ] || tm_json "$@" s:transition working s:turn_id "$(printf '%s' "$in" | jq -r '.prompt_id // empty | strings' 2>/dev/null)" | telemetry_emit
  # only once the guard has let the prompt through: beside its block JSON, this line would
  # turn that JSON into plain text
  [ -z "$vq" ] || echo "Vision: this message was queued as feedback — if it states a reusable judgement, propose a rule (jarvis vision pending)."
}

# Vision (the machine-wide `vision` CLI; JARVIS_VISION=1 in jarvis.conf): the binary,
# JARVIS_VISION_BIN, else vision on PATH, else ~/.local/bin/vision. 1 = none there.
vision_bin() {
  local b=${JARVIS_VISION_BIN:-}
  [ -n "$b" ] || b=$(command -v vision 2>/dev/null) || b=$HOME/.local/bin/vision
  case "$b" in */*) ;; *) b=$(command -v "$b" 2>/dev/null) || return 1 ;; esac
  [ -f "$b" ] && [ -x "$b" ] || return 1
  printf '%s' "$b"
}

# The user's message to Jarvis, piped to `vision feedback queue` with its output dropped and
# a hard 1 s bound: never a slash command, a [jarvis watch] wake or an empty one. Off, or no
# binary: nothing runs. 0 = it was handed over and vision exited 0 in time.
vision_capture() { # $1 = the session id, $2 = the message
  local b t
  [ "${JARVIS_VISION:-0}" = 1 ] && [ -n "$1" ] || return 1
  t=${2#"${2%%[![:space:]]*}"}
  case "$t" in ""|/*|"[jarvis watch]"*) return 1 ;; esac
  b=$(vision_bin) || return 1
  printf '%s' "$2" | (
    "$b" --repo-root "$ROOT" feedback queue --session-id "$1" <&0 >/dev/null 2>&1 &
    vp=$! vn=0
    while kill -0 "$vp" 2>/dev/null; do
      [ "$vn" -lt 10 ] || { kill -9 "$vp" 2>/dev/null; wait "$vp" 2>/dev/null; exit 124; }
      sleep 0.1; vn=$((vn + 1))
    done
    wait "$vp"
  )
}

# An agy Jarvis's PreInvocation payload: a turn's first model call (invocationNum 0) queues
# the user's message under its conversation, never the launch prompt (or the wake after a
# clear, which starts the same way). agy adds no context, so there's no line to print.
hook_lead_vision() { # $1 = the payload
  local cid text
  [ "${JARVIS_VISION:-0}" = 1 ] && [ -n "$1" ] && have jq || return 0
  printf '%s' "$1" | jq -e '(.invocationNum | tostring) == "0"' >/dev/null 2>&1 || return 0
  cid=$(printf '%s' "$1" | jq -r '.conversationId // empty | strings' 2>/dev/null)
  case "$cid" in ""|*[!A-Za-z0-9_.:-]*) return 0 ;; esac
  text=$(printf '%s' "$1" | jq -r '.lastUserInput // empty | strings' 2>/dev/null)
  case "${text#"${text%%[![:space:]]*}"}" in "$(lead_prefix)"*) return 0 ;; esac
  vision_capture "$cid" "$text"
  return 0
}

# What a Bash command would run that only the user may: `vision promote`, `vision review`,
# `vision teach --scope personal`, directly, by path, through jarvis vision, env, bash -c or
# a jarvis send text; in a worker's session also what only Jarvis may: `vision feedback
# queue`, `approve`, `reject`, `edit`, `correct`; and in any session `python -m vision…`,
# which loads the current directory's Python files first (agents use the isolated launcher).
# Lowercased, quotes and backslashes dropped, ; & | ( ) { } < > ` as breaks; each word named
# vision is read past its global options (and their abbreviations) to its command, and each
# python word past its options to -m; a teach is read to the end of the command line, so
# punctuation in its --statement can't hide a --scope personal after it. It errs toward
# denying: such words inside a quoted text count too, as does a --scope personal anywhere
# after a teach, in a later command on the same line included. Prints
# "user|worker|python <the command found>", the user's first, else nothing.
vision_denied() { # $1 = the command, $2 = 1 in a worker's session
  printf '%s\n' "$1" | tr '[:upper:]' '[:lower:]' | tr -d "\\\\\"'" | awk -v worker="${2:-0}" '
    function hit(r, m) { if (r > rank) { rank = r; found = m } }
    { s = s " " $0 }
    END {
      gsub(/[`;&|(){}<>]/, " ; ", s)
      n = split(s, t, /[ \t\r]+/)
      for (i = 1; i <= n; i++) {
        w = t[i]; sub(/.*\//, "", w)
        if (w ~ /^python[0-9.]*$/) {
          for (j = i + 1; j <= n && t[j] ~ /^-./ && t[j] != "--"; j++) {
            if (t[j] ~ /^--/) { if (t[j] !~ /=/ && t[j + 1] !~ /^-/) j++; continue }
            o = substr(t[j], 2); mod = ""; ch = ""
            for (c = 1; c <= length(o); c++) {
              ch = substr(o, c, 1)
              if (ch == "c") break
              if (ch == "m") { mod = substr(o, c + 1); if (mod == "") mod = t[j + 1]; break }
              if (ch == "w" || ch == "x") { if (c == length(o) && t[j + 1] !~ /^-/) j++; break }
            }
            if (ch == "c") break
            if (ch == "m") { if (mod ~ /^vision(\.|$)/) hit(1, "python " w " -m " mod); break }
          }
          continue
        }
        if (w != "vision" && w != "vision.cli") continue
        j = i + 1
        while (j <= n && t[j] ~ /^--/) {
          if (t[j] != "--" && t[j] !~ /=/ && length(t[j]) >= 3 && index("--repo-root", t[j]) == 1) j += 2
          else j++
        }
        if (t[j] == "promote" || t[j] == "review") hit(3, "user vision " t[j])
        if (worker == 1 && (t[j] == "approve" || t[j] == "reject" || t[j] == "edit" || t[j] == "correct")) hit(2, "worker vision " t[j])
        if (worker == 1 && t[j] == "feedback") {
          for (k = j + 1; k <= n && t[k] ~ /^-/; k++) ;
          if (t[k] == "queue") hit(2, "worker vision feedback queue")
        }
        if (t[j] != "teach") continue
        for (k = j + 1; k <= n; k++)
          if (t[k] ~ /^--sc(o(pe?)?)?=personal$/ || (t[k] ~ /^--sc(o(pe?)?)?$/ && t[k + 1] == "personal")) { hit(3, "user vision teach --scope personal"); break }
      }
      if (rank) print found
    }'
}

# This terminal (a headless worker: its run; a managed headless lead: its jl-… id), or nothing
hook_self() {
  if [ "${JARVIS_ROLE:-}" = worker ] && hl_id "${JARVIS_RUN:-}" && [ -n "${JARVIS_HEADLESS_INVOCATION:-}" ]; then printf '%s' "$JARVIS_RUN"
  elif hook_lead_jl; then :
  elif [ -n "$HOST" ] && type "${HOST}_self" >/dev/null 2>&1; then "${HOST}_self"
  fi
}

# A managed lead on the headless host has no terminal: the supervisor gives it a logical id,
# jl-<16 hex>, in JARVIS_LEAD_TERMINAL. Printed only from a lead's own environment (no worker
# markers, inherited or not) while supervisor.json names that terminal and that boot; the
# lead-hook fence still checks the generation, the agent and the phase.
hook_lead_jl() {
  local t=${JARVIS_LEAD_TERMINAL:-} b=${JARVIS_LEAD_BOOT:-}
  [ "${JARVIS_ROLE:-}" = lead ] && [ -z "${JARVIS_RUN:-}${JARVIS_BRIEF:-}${JARVIS_HEADLESS_INVOCATION:-}${JARVIS_HEADLESS_EVENTS:-}" ] || return 1
  case "$t" in jl-????????????????) case "${t#jl-}" in *[!0-9a-f]*) return 1 ;; esac ;; *) return 1 ;; esac
  case "$b" in *[!0-9a-f]*|"") return 1 ;; esac
  [ ${#b} = 32 ] && command -v jq >/dev/null 2>&1 || return 1
  [ "$(jq -r '[.terminal, .boot_id] | map(strings) | join(" ")' "$STATE/lead-run/supervisor.json" 2>/dev/null)" = "$t $b" ] || return 1
  printf '%s' "$t"
}

# Whether a Claude session is Jarvis's own: on Jarvis's terminal, or an external lead's
# session bound in lead.external.json. Any other session in the checkout is a worker's.
hook_jarvis() { # terminal, session, optional fence result already checked by hook_prompt
  local fence=${3:-}
  [ "${JARVIS_ROLE:-}" != worker ] || return 1
  if [ -z "$fence" ]; then
    hook_lead_fence jarvis claude "${JARVIS_LEAD_GENERATION:-}" "$1"; fence=$?
  fi
  case "$fence" in 0) return 0 ;; 1) return 1 ;; esac
  if [ "${JARVIS_ROLE:-}" != worker ] && [ -z "$1" ] && jarvis_external && [ -n "$2" ] \
     && [ "$(jq -r '.session_id // empty' "$STATE/lead.external.json" 2>/dev/null)" = "$2" ]; then
    return 0
  fi
  [ -n "$1" ] && [ "$1" = "$(jarvis_terminal)" ]
}

# A Claude worker's prompt, as claude.activity (prompt) under its run: never Jarvis's, which
# hook_prompt checks apart; a headless worker's supervisor reports its own.
hook_prompt_worker() { # $1 = this terminal, $2 = the session
  local w=${JARVIS_RUN:-$1} sp bind ms
  [ "${JARVIS_HEADLESS_EVENTS:-}" != 1 ] && run_ok "$w" && [ "$w" != "$(jarvis_terminal)" ] || return 0
  [ "${JARVIS_ROLE:-}" = worker ] || [ "$(run_get "$w" state)" = running ] || return 0
  sp=$(run_get "$w" spawned); ms=$(tm_ms)
  case "$sp" in *[!0-9]*) sp="" ;; esac
  # no native_session: a worker's /clear starts a new one, and its run is still this one
  bind=${sp:+\"spawned_epoch\":$sp}
  tm_json s:event claude.activity s:source hook s:role worker s:agent claude s:native_run "$w" s:generation "${JARVIS_GENERATION:-}" \
    n:observed_at_ms "$ms" j:binding "{$bind}" j:activity "{\"kind\":\"prompt\",\"evidence_at_ms\":$ms}" | telemetry_emit
}

# The prompt guard: 0 = it stopped the prompt (its decision printed), 1 = the prompt goes on
hook_guard() { # $1 = the transcript, $2 = the session
  local tp=$1 sid=$2 last gap ctx model price usd marker
  last=$(tail -n 400 "$tp" | jq -c 'select(.type == "assistant" and .message.usage) |
      {t: .timestamp, m: .message.model, u: .message.usage}' 2>/dev/null | tail -n 1)
  [ -n "$last" ] || return 1
  gap=$(printf '%s' "$last" | jq -r --argjson now "$(now)" \
    '(.t | sub("\\.[0-9]+"; "") | fromdateiso8601) as $t | (($now - $t) / 60 | floor)' 2>/dev/null) || return 1
  ctx=$(printf '%s' "$last" | jq -r '.u | (.input_tokens // 0) + (.cache_read_input_tokens // 0) + (.cache_creation_input_tokens // 0)')
  model=$(printf '%s' "$last" | jq -r '.m // ""')
  [ "$gap" -ge "$JARVIS_IDLE_MIN" ] && [ "$ctx" -ge "$JARVIS_GUARD_TOKENS" ] || return 1

  marker="$STATE/guard-$sid"
  if [ -f "$marker" ] && [ $(( $(now) - $(mtime "$marker") )) -lt 900 ]; then rm -f "$marker"; return 1; fi
  touch "$marker"
  case "$model" in
    *fable*) price=20 ;; *opus-5-5*) price=8 ;; *opus*) price=10 ;; *sonnet*) price=4 ;; *haiku*) price=2 ;; *) price=10 ;;
  esac
  usd=$(awk -v t="$ctx" -v p="$price" 'BEGIN{printf "%.2f", t * p / 1000000}')
  jq -n --arg r "Jarvis has been idle ${gap} min, so its prompt cache has expired: this message would write all $((ctx / 1000))k tokens of context again (about \$${usd} at API prices). Cheaper: /clear, then \"resume\" — Jarvis reloads from $OPEN. To go ahead anyway, send your message again." \
    '{decision: "block", reason: $r}'
  return 0
}

# A launched Jarvis's own hooks (jarvis lead writes them; lib/lead.sh):
#   jarvis hook lead <working|stop|unknown|limit|ok|launch> <agent> <generation>, the payload on stdin.
# A callback whose agent or generation isn't the running launch's (lead.launch) is
# dropped, as is a worker's. They stamp its last turn event, which the watcher reads for
# its idle time as it reads a Claude Jarvis's transcript, and record a quota error.
# - agy: PreInvocation → working, Stop → stop; a Stop whose error is Google's 429 marks it
#   limited, a clean one lifts a limit its hooks set. The old one-argument form (an agy
#   started before callbacks named their launch) counts only while no launch is recorded.
# - codex, opencode: only the root session's turns count. Until one is bound, a working
#   whose prompt begins "You are Jarvis, on <agent>" binds its session; after the watcher's
#   clear, that prompt from a different session confirms the clear (from the same one: the
#   reset is unconfirmed, and the watcher stops clearing). stop after stop keeps the first
#   one's time. limit carries an error (opencode: its plugin's session.error or retry);
#   ok is an error-free turn, which lifts a limit its hooks set. Silent, exit 0.
# - launch: the launch script, before its CLI starts; it only registers the run.
# Telemetry (lib/telemetry.sh) after each, bound by the launch's generation, so never for
# the old agy form: the verified lead's run.start (at launch, and again on agy's stop or a
# root bind for a Jarvis launched before this), its turns, models seen, a quota error as
# provider.limit with an allowlisted code, and provider.recovered after a verified turn.
hook_lead() {
  local kind=${1:-} agent=${2:-} gen=${3:-} cur in="" fence
  case "$kind" in working|stop|unknown|limit|ok|launch) ;; *) exit 0 ;; esac
  [ "${JARVIS_ROLE:-}" != worker ] || exit 0
  [ -t 0 ] || in=$(cat)
  cur=$(lead_agent)
  if hook_managed; then
    [ -d "$STATE" ] || exit 0
  elif [ "$cur" = claude ]; then exit 0
  fi
  lead_lock || exit 0
  trap lead_unlock EXIT
  hook_lead_fence "$kind" "$agent" "$gen" "$(hook_self)"; fence=$?
  [ "$fence" != 1 ] || exit 0
  if [ "$fence" = 0 ]; then cur=$agent
  else
    [ "$cur" != claude ] || exit 0
    if [ -z "$agent" ]; then
      [ "$cur" = agy ] && [ ! -f "$STATE/lead.launch" ] || exit 0
      case "$kind" in working|stop) ;; *) exit 0 ;; esac
    else
      [ "$agent" = "$cur" ] && [ -n "$gen" ] || exit 0
    fi
  fi
  # bind and hooks use the same lock: no projection from an old launch can cross bind.
  [ -z "$agent" ] || { [ "$(rec_get "$STATE/lead.launch" agent)" = "$agent" ] && [ "$(rec_get "$STATE/lead.launch" generation)" = "$gen" ]; } || exit 0
  [ "$fence" != 0 ] || hook_lead_once lead "$kind" "$in" || exit 0
  if [ "$kind" = launch ]; then hook_lead_reg "$gen" registry
  elif [ "$cur" = claude ]; then
    # Normal prompt/event hooks own telemetry, Vision and session binding. These
    # per-launch settings hooks own the idle stamp, regardless of callback ordering.
    case "$kind" in
      working|unknown) hook_managed_stamp "$kind" ;;
      stop) [ "$(lead_stamp_kind)" = stop ] || hook_managed_stamp stop ;;
    esac
  elif [ "$cur" = agy ]; then
    hook_lead_agy "$kind" "$in" "$gen"
    if [ "$fence" = 0 ]; then
      # Add generation without changing the legacy stamp's first line.
      if [ -f "$STATE/lead.stamp" ] && ! grep -q '^generation: ' "$STATE/lead.stamp"; then
        printf 'generation: %s\n' "$gen" >> "$STATE/lead.stamp"
      fi
      if [ -f "$STATE/lead-limit" ] && ! grep -q '^generation: ' "$STATE/lead-limit"; then
        printf 'generation: %s\n' "$gen" >> "$STATE/lead-limit"
      fi
    fi
    # Vision's capture after the stamp and limit, the lock released first: up to 1 s, never holding it
    [ "$kind" != working ] || { trap - EXIT; lead_unlock; hook_lead_vision "$in"; }
  else hook_lead_root "$kind" "$in" "$gen"; fi
  exit 0
} >/dev/null 2>&1

# The lead's run.start, verified by hook_lead's launch check. $1 = generation (none: no
# telemetry), $2 = registry | hook, $3 = its native session, $4 = 1: it is the current
# lead's new conversation (a clear: its run goes on, under that session)
hook_lead_reg() {
  local g m b
  g=$(tm_tok "$1"); [ -n "$g" ] || return 0
  m=${JARVIS_MODEL:-}; [ "$m" != default ] || m=""; m=$(tm_tok "$m")
  b="\"verified\":true,\"lead_generation\":\"$g\""
  [ -z "${3:-}" ] || b="$b,\"native_session\":\"$3\""
  [ -z "${4:-}" ] || b="$b,\"clear\":true"
  tm_json s:event run.start s:source "$2" s:role lead s:agent "$(lead_agent)" s:model "$m" s:model_source "${m:+launch}" \
    n:observed_at_ms "$(tm_ms)" j:binding "{$b}" | telemetry_emit
}

hook_lead_tm() { # $1 = generation (none: nothing), then tm_json pairs: one event of the lead's
  local g
  g=$(tm_tok "$1"); shift; [ -n "$g" ] || return 0
  tm_json s:source hook s:role lead s:agent "$(lead_agent)" n:observed_at_ms "$(tm_ms)" "$@" \
    j:binding "{\"lead_generation\":\"$g\"}" | telemetry_emit
}

# A quota or rate error as provider.limit's "<kind> <code>": the code an allowlisted one
# the error names, else its HTTP status's. Only these leave here, never the error's text.
tm_limit_class() { # $1 = the error, $2 = HTTP status
  local l c="" x
  l=$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')
  for x in RESOURCE_EXHAUSTED insufficient_quota quota_exceeded credits_exhausted rate_limit_exceeded RATE_LIMITED TOO_MANY_REQUESTS; do
    case "$l" in *"$(printf '%s' "$x" | tr '[:upper:]' '[:lower:]')"*) c=$x; break ;; esac
  done
  [ -n "$c" ] || case "$l" in *"too many requests"*) c=TOO_MANY_REQUESTS ;; *"rate limit"*) c=RATE_LIMITED ;; esac
  [ -n "$c" ] || [ "$2" != 429 ] || c=TOO_MANY_REQUESTS
  case "$c" in
    RESOURCE_EXHAUSTED|insufficient_quota|quota_exceeded) echo "quota $c" ;;
    credits_exhausted) echo "credits $c" ;;
    "") echo "unknown UNKNOWN" ;;
    *) echo "rate $c" ;;
  esac
}

# Select only structured retry/failed-request metadata; emit consumes it before spooling.
hook_limit_input() {
  printf '%s' "$1" | jq -c '
    reduce ([(.error | objects | .data), (.error | objects),
       (.result | objects | .error | objects | .data), (.result | objects | .error),
       (.result | objects), ., .limit_input][] | objects) as $o
      ({}; . + ($o | with_entries(select(.key as $k |
        ["retry_after", "retryAfter", "retry_after_ms", "resets_at", "reset_at",
         "episode_id", "request_id", "requestID", "requestId", "event_id", "id"] | index($k))) | with_entries(select(.value != null)))
        + (if ($o.headers | type) == "object" then
            ($o.headers | to_entries | map(select((.key | ascii_downcase) == "retry-after" and .value != null)) |
             if length > 0 then {retry_after: .[0].value} else {} end)
           else {} end))' 2>/dev/null
}

hook_lead_agy() { # $1 = kind, $2 = payload, $3 = generation (none: the old form, no telemetry)
  local err="" was lim="" m="" provider="" meta="{}"
  if [ "$1" = stop ] && have jq; then
    err=$(printf '%s' "$2" | jq -r '.error // empty | strings' 2>/dev/null)
    err=$(printf '%s' "$err" | tr '\n\r\t' '   ')
    if [ -z "$err" ]; then [ "$(rec_get "$STATE/lead-limit" source)" != hook ] || lead_limit_clear
    elif printf '%s' "$err" | grep -Eiq "$(lead_attr ERROR_RE)"; then lead_limit_set hook "$err"; lim=1
    fi
    m=$(printf '%s' "$2" | jq -r '.modelName // empty | strings' 2>/dev/null)
  fi
  provider=$(printf '%s' "$2" | jq -r '(.provider // .providerID // empty) | strings' 2>/dev/null)
  meta=$(hook_limit_input "$2"); meta=${meta:-\{\}}
  was=$(lead_stamp_kind)
  case "$1" in
    working) lead_stamp working ;;
    stop) case "$was" in stop|cleared) ;; *) lead_stamp stop ;; esac ;;
  esac
  [ -n "$3" ] || return 0
  case "$1" in
    # PreInvocation comes before every model call: only a turn's first starts it
    working) [ "$was" = working ] || hook_lead_tm "$3" s:transition working ;;
    stop)
      hook_lead_reg "$3" hook
      case "$was" in stop|cleared) ;; *) hook_lead_tm "$3" s:transition stop ;; esac
      [ -z "$m" ] || hook_lead_tm "$3" s:event model.observed s:model "$(tm_tok "$m")" s:provider "$(tm_tok "$provider")" s:model_source observed
      if [ -n "$lim" ]; then
        case "$err" in
          *[Rr][Ee][Ss][Oo][Uu][Rr][Cc][Ee]_[Ee][Xx][Hh][Aa][Uu][Ss][Tt][Ee][Dd]*) lim='"kind":"quota","code":"RESOURCE_EXHAUSTED"' ;;
          *) lim='"kind":"rate","code":"TOO_MANY_REQUESTS"' ;;
        esac
        hook_lead_tm "$3" s:event provider.limit j:limit_input "$meta" s:model "$(tm_tok "$m")" s:provider "$(tm_tok "$provider")" j:limit "{$lim,\"status_code\":429,\"evidence\":\"structured\"}"
      elif printf '%s' "$2" | jq -e 'has("error") and .error == "" and ((.terminationReason // "") | strings | length > 0)' >/dev/null 2>&1; then
        hook_lead_tm "$3" s:event provider.recovered s:model "$(tm_tok "$m")" s:provider "$(tm_tok "$provider")" s:model_source "${m:+observed}"
      fi ;;
  esac
}

hook_lead_root() { # $1 = kind, $2 = payload, $3 = generation
  local sid root e code was bound="" turn m lc provider meta
  have jq || return 0
  sid=$(printf '%s' "$2" | jq -r '(.session_id // .sessionID // empty) | strings' 2>/dev/null)
  case "$sid" in ""|*[!A-Za-z0-9_.:-]*) return 0 ;; esac
  root=$(lead_get root)
  if [ "$1" = working ] && printf '%s' "$2" | jq -e --arg p "$(lead_prefix)" '(.prompt // "") | strings | startswith($p)' >/dev/null 2>&1; then
    if [ -z "$root" ]; then
      if [ "$(lead_get reset)" != requested ]; then lead_put root "$sid"
      elif [ "$sid" != "$(lead_get oldroot)" ]; then lead_put root "$sid" reset "" oldroot ""; watch_log reset-confirmed "$(lead_agent)"
      else lead_put root "$sid" reset unconfirmed oldroot ""; watch_log reset-unconfirmed "$(lead_agent)"
      fi
      root=$sid; bound=1
    elif [ "$sid" != "$root" ] && [ "$(lead_stamp_kind)" != working ]; then
      lead_put root "$sid"; root=$sid; bound=1   # a new root while the old one is idle: the user's own new session
    fi
  fi
  [ "$sid" = "$root" ] || return 0
  was=$(lead_stamp_kind); lc=""
  case "$1" in
    working) lead_stamp working ;;
    stop) case "$(lead_stamp_kind)" in stop|cleared) ;; *) lead_stamp stop ;; esac ;;
    unknown) lead_stamp unknown ;;
    limit)
      e=$(printf '%s' "$2" | jq -r '.error // empty | strings' 2>/dev/null)
      e=$(printf '%s' "$e" | tr '\n\r\t' '   ')
      code=$(printf '%s' "$2" | jq -r '.status_code // empty | numbers' 2>/dev/null)
      if [ "$code" = 429 ] || { [ -n "$e" ] && [ -n "$(lead_attr ERROR_RE)" ] && printf '%s' "$e" | grep -Eiq "$(lead_attr ERROR_RE)"; }; then
        lead_limit_set hook "${e:-HTTP 429}"; lc=$(tm_limit_class "$e" "$code")
      fi
      # a retry is still its turn; an error ends it, unless an idle follows
      if [ "$(printf '%s' "$2" | jq -r '.state // empty' 2>/dev/null)" = retry ]; then lead_stamp working; else lead_stamp unknown; fi ;;
    ok) [ "$(rec_get "$STATE/lead-limit" source)" != hook ] || lead_limit_clear ;;
  esac
  [ -n "$3" ] || return 0
  # a bound root is the lead's conversation: registered (if its launch wasn't), then its
  # session made the run's own, a clear keeping the run
  if [ -n "$bound" ]; then
    hook_lead_reg "$3" hook "$(tm_tok "$sid")"
    hook_lead_reg "$3" hook "$(tm_tok "$sid")" 1
  fi
  turn=$(printf '%s' "$2" | jq -r '.turn_id // empty | strings' 2>/dev/null)
  m=$(printf '%s' "$2" | jq -r '(.model // .modelName // empty) | strings' 2>/dev/null)
  provider=$(printf '%s' "$2" | jq -r '(.provider // .providerID // empty) | strings' 2>/dev/null)
  meta=$(hook_limit_input "$2"); meta=${meta:-\{\}}
  case "$1" in
    working)
      [ "$was" != working ] || [ -n "$turn" ] || return 0
      hook_lead_tm "$3" s:transition working s:turn_id "$(tm_tok "$turn")"
      [ -z "$m" ] || hook_lead_tm "$3" s:event model.observed s:model "$(tm_tok "$m")" s:provider "$(tm_tok "$provider")" s:model_source observed ;;
    stop) case "$was" in stop|cleared) ;; *) hook_lead_tm "$3" s:transition stop s:turn_id "$(tm_tok "$turn")" ;; esac ;;
    unknown) case "$was" in stop|cleared|unknown) ;; *) hook_lead_tm "$3" s:transition stop s:quality incomplete ;; esac ;;
    limit)
      [ -n "$lc" ] || return 0
      case "$code" in ""|*[!0-9]*) code=null ;; esac
      hook_lead_tm "$3" s:event provider.limit s:turn_id "$(tm_tok "$turn")" j:limit_input "$meta" s:model "$(tm_tok "$m")" s:provider "$(tm_tok "$provider")" j:limit "{\"kind\":\"${lc%% *}\",\"code\":\"${lc#* }\",\"status_code\":$code,\"evidence\":\"structured\"}" ;;
    ok)
      # only a turn the plugin saw complete without an error; a plain idle lifts the limit only
      printf '%s' "$2" | jq -e '.verified == true' >/dev/null 2>&1 || return 0
      [ -z "$m" ] || hook_lead_tm "$3" s:event model.observed s:model "$(tm_tok "$m")" s:provider "$(tm_tok "$provider")" s:model_source observed
      hook_lead_tm "$3" s:event provider.recovered s:turn_id "$(tm_tok "$turn")" s:model "$(tm_tok "$m")" s:provider "$(tm_tok "$provider")" s:model_source "${m:+observed}" ;;
  esac
}

# PreToolUse, every session in the checkout: deny a Bash command running one of Vision's
# user-only commands, Jarvis-only ones in a worker's session (not hook_jarvis), or python -m
# vision (vision_denied), whether or not JARVIS_VISION is on; deny an Agent/Task call whose model is
# Fable, and an Edit/Write/MultiEdit after which a settings file lets Fable in: in
# availableModels (that re-opens it: allowlists merge), modelOverrides, or an alias
# variable in env. A settings file is rebuilt as the edit would leave it and parsed by
# jq, which decodes \u escapes, so neither escapes nor a word split across edits get
# past. The top of this script has already left unless the input names fable, vision or a
# settings*.json file. No jq, or input that doesn't parse: allow, and the backstop
# covers it. Not covered (documented limits; the backstop is what holds there): a Bash
# command writing the file, or an agent definition's model: fable.
hook_pretool() {
  local in tool m f lf d why="" cwd p parent base resolved guarded gd gdl target hops leaf_unresolved
  in=${JARVIS_HOOK_IN:-}
  have jq || exit 0
  tool=$(printf '%s' "$in" | jq -r '.tool_name // empty' 2>/dev/null) || exit 0
  case "$tool" in
    Bash)
      # only the user, in their own terminal, approves Vision's personal rules; only Jarvis
      # queues feedback and approves, rejects, edits or corrects rules; nobody runs it by -m
      d=1; hook_jarvis "$(hook_self)" "$(printf '%s' "$in" | jq -r '.session_id // empty | strings' 2>/dev/null)" && d=0
      m=$(vision_denied "$(printf '%s' "$in" | jq -r '.tool_input.command // empty | strings' 2>/dev/null)" "$d")
      case "$m" in
        "user "*) why="Only the user runs \`${m#user }\`, from their own terminal: it approves rules or makes them personal. Put it in your grouped questions for the user instead (jarvis vision pending lists what's waiting)." ;;
        "worker "*) why="Only Jarvis runs \`${m#worker }\`: a worker doesn't queue feedback or approve, reject, edit or correct Vision's rules. Propose the rule, or put it in your handoff's questions for Jarvis." ;;
        "python "*) why="Run Vision through \`jarvis vision …\` (or its \`vision\` launcher), not \`${m#python }\`: under -m the current directory's Python files load first." ;;
        *) exit 0 ;;
      esac
      jq -n --arg r "$why" \
        '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason: $r}}'
      exit 0 ;;
    Agent|Task)
      m=$(printf '%s' "$in" | jq -r '.tool_input.model // empty' 2>/dev/null)
      case "$(printf '%s' "$m" | tr '[:upper:]' '[:lower:]')" in
        *fable*) why="Fable is off for subagents here: use model: \"sonnet\" (or leave model out; subagents default to Sonnet)" ;;
      esac ;;
    Edit|Write|MultiEdit)
      f=$(printf '%s' "$in" | jq -r '.tool_input.file_path // empty' 2>/dev/null)
      cwd=$(printf '%s' "$in" | jq -r '.cwd // empty' 2>/dev/null)
      [ -n "$cwd" ] || cwd=$JARVIS_CALLER_PWD
      case "$f" in /*) p=$f ;; *) p=$cwd/$f ;; esac
      # First collapse repeated slashes and dot segments lexically. Then, when the
      # parent exists, resolve it physically so a symlinked directory cannot hide a
      # guarded settings file. Resolve an existing symlink leaf too; its own name may
      # be harmless while its target is settings.json. The leaf need not exist yet
      # (Write commonly creates it).
      p=$(printf '%s\n' "$p" | awk -F/ '{
        n = 0
        for (i = 1; i <= NF; i++) {
          if ($i == "" || $i == ".") continue
          if ($i == "..") { if (n > 0) n--; continue }
          a[++n] = $i
        }
        out = "/"
        for (i = 1; i <= n; i++) out = out (i > 1 ? "/" : "") a[i]
        print out
      }')
      parent=$(dirname "$p"); base=$(basename "$p"); resolved=0
      if [ -d "$parent" ]; then
        p=$(cd "$parent" 2>/dev/null && printf '%s/%s\n' "$(pwd -P)" "$base") && resolved=1
      fi
      leaf_unresolved=0
      if [ -L "$p" ]; then
        hops=0
        while [ -L "$p" ] && [ "$hops" -lt 10 ]; do
          target=$(readlink "$p" 2>/dev/null) || { leaf_unresolved=1; break; }
          case "$target" in /*) p=$target ;; *) p=$(dirname "$p")/$target ;; esac
          p=$(printf '%s\n' "$p" | awk -F/ '{
            n = 0
            for (i = 1; i <= NF; i++) {
              if ($i == "" || $i == ".") continue
              if ($i == "..") { if (n > 0) n--; continue }
              a[++n] = $i
            }
            out = "/"
            for (i = 1; i <= n; i++) out = out (i > 1 ? "/" : "") a[i]
            print out
          }')
          parent=$(dirname "$p"); base=$(basename "$p")
          if [ -d "$parent" ]; then
            p=$(cd "$parent" 2>/dev/null && printf '%s/%s\n' "$(pwd -P)" "$base") || { leaf_unresolved=1; break; }
          else
            leaf_unresolved=1; break
          fi
          hops=$((hops + 1))
        done
        [ $leaf_unresolved = 1 ] || { [ ! -L "$p" ] && [ -e "$p" ]; } || leaf_unresolved=1
        [ $leaf_unresolved = 0 ] || resolved=0
      fi
      lf=$(printf '%s' "$p" | tr '[:upper:]' '[:lower:]')
      base=$(printf '%s' "$base" | tr '[:upper:]' '[:lower:]')
      case "$base" in settings*.json) ;; *) [ $leaf_unresolved = 1 ] || exit 0 ;; esac

      # Compare canonical directories case-blind (macOS paths are case-insensitive).
      # These are any .claude directory, plus the checkout and user-level settings
      # dirs explicitly (the latter need not themselves be named .claude).
      guarded=0; d=$(dirname "$lf")
      [ "$(basename "$d")" = .claude ] && guarded=1
      while IFS= read -r gd; do
        [ -n "$gd" ] || continue
        if [ -d "$gd" ]; then gd=$(cd "$gd" 2>/dev/null && pwd -P) || continue
        else
          gd=$(printf '%s\n' "$gd" | awk -F/ '{
            n = 0
            for (i = 1; i <= NF; i++) {
              if ($i == "" || $i == ".") continue
              if ($i == "..") { if (n > 0) n--; continue }
              a[++n] = $i
            }
            out = "/"
            for (i = 1; i <= n; i++) out = out (i > 1 ? "/" : "") a[i]
            print out
          }')
        fi
        gdl=$(printf '%s' "$gd" | tr '[:upper:]' '[:lower:]')
        [ "$d" = "$gdl" ] && { guarded=1; break; }
      done <<EOF
$ROOTP/.claude
$(backstop_files | while IFS= read -r gd; do dirname "$gd"; done)
EOF
      # If the parent cannot be resolved, a settings*.json basename still gets the
      # full content check. Failing open here would recreate the path differential.
      [ $guarded = 1 ] || [ $resolved = 0 ] || exit 0
      # the file as it would be after the edit; text that isn't JSON counts if it names fable
      m=$(printf '%s' "$in" | jq -r --arg cur "$(cat "$p" 2>/dev/null)" --arg vars " $FABLE_REMAP_VARS " '
        def rep($s; $o; $n; $all): ($s | split($o)) as $p
          | if $o == "" then $n + $s   # an empty old_string creates the file
            elif ($p | length) < 2 then $s elif $all then $p | join($n) else $p[0] + $n + ($p[1:] | join($o)) end;
        .tool_input as $t
        | (if .tool_name == "Write" then ($t.content // "")
           elif .tool_name == "Edit" then rep($cur; $t.old_string // ""; $t.new_string // ""; $t.replace_all // false)
           else reduce ($t.edits // [])[] as $e ($cur; rep(.; $e.old_string // ""; $e.new_string // ""; $e.replace_all // false)) end) as $new
        | ($new | try fromjson catch null) as $j
        | def fab: tostring | ascii_downcase | test("fable");
          if ($j | type) == "object" then
            (($j.availableModels // []) | if type == "array" then map(fab) | any else fab end)
            or (($j.modelOverrides // {}) | fab)
            or (($j.env // {}) | if type == "object" then to_entries | map(select(.key as $k | $vars | index(" " + $k + " ")) | .value | fab) | any else false end)
          else ($new | ascii_downcase | test("fable")) end' 2>/dev/null)
      [ "$m" = true ] && why="After this edit $f lets Fable in (availableModels, modelOverrides or a model alias in env). Allowlists merge across settings files, so that re-opens Fable for every session that reads it. Leave it out: only the user authorizes Fable, one brief at a time (handoffs/bin/jarvis fable allow)."
      m=$f ;;
    *) exit 0 ;;
  esac
  [ -n "$why" ] || exit 0
  fable_log deny - - "$(printf '%s' "$in" | jq -r '.session_id // "-"' 2>/dev/null)" "hook: $tool ${m:--}"
  jq -n --arg r "$why" '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason: $r}}'
}

# Statusline tap: Claude Code hands the statusline its rate-limit numbers. Save
# them for `jarvis band`, then run the user's own statusline unchanged. Then, its output
# done, telemetry's tap.observed: when it came, whether it had a window, and whether it was
# saved (no-window; failed: parse, write, dependency). Never what it was handed.
cmd_statusline() {
  local in cmd line rx last rc=0 vw=false st=no-window ec=""
  in=$(cat); rx=$(tm_ms)
  if have jq; then
    line=$(printf '%s' "$in" | jq -c --argjson ts "$(now)" 'select(.rate_limits.five_hour) | .rate_limits + {ts: $ts}' 2>/dev/null) || rc=$?
    if [ "$rc" != 0 ]; then st=failed; ec=parse
    elif [ -n "$line" ]; then
      vw=true
      # the machine-wide reading `band` uses, its history, and this repo's own copy (`jarvis usage`)
      if (umask 077; mkdir -p "$JHOME") 2>/dev/null && usage_save "$JHOME" "$line"; then usage_hist "$line"; st=saved
      else st=failed; ec="write"
      fi
      mkdir -p "$STATE" 2>/dev/null && usage_save "$STATE" "$line"
    fi
    cmd="${JARVIS_STATUSLINE_CMD:-$(jq -r '.statusLine.command // empty' "$CLAUDE_DIR/settings.json" 2>/dev/null)}"
  else
    cmd="${JARVIS_STATUSLINE_CMD:-}"; st=failed; ec=dependency
  fi
  case "$cmd" in *"jarvis statusline"*) cmd="" ;; esac
  if [ -n "$cmd" ]; then printf '%s' "$in" | sh -c "$cmd"
  elif have jq; then printf '%s' "$in" | jq -r '"\(.model.display_name // "") · 5h \(.rate_limits.five_hour.used_percentage // "?" | tostring | .[0:4])%"'
  fi
  exec >/dev/null   # the statusline is done: Claude Code needn't wait on the ledger
  # a saved reading speaks for itself (usage.json's ts), and Claude Code redraws many times a
  # minute: one row a minute is enough. Every failed or empty one is still recorded.
  if [ "$st" = saved ]; then
    read -r last 2>/dev/null < "$STATE/tap.stamp" || last=""
    case "$last" in ""|*[!0-9]*) ;; *) [ $((rx - last)) -ge 60000 ] || [ "$rx" -lt "$last" ] || return 0 ;; esac
    printf '%s\n' "$rx" 2>/dev/null > "$STATE/tap.stamp"
  else rm -f "$STATE/tap.stamp"
  fi
  tm_json s:event tap.observed s:source statusline s:agent claude n:observed_at_ms "$rx" \
    j:tap "{\"received_at_ms\":$rx,\"valid_window\":$vw,\"save_status\":\"$st\"${ec:+,\"error_code\":\"$ec\"}}" | telemetry_emit
}

usage_save() { # $1 = dir, $2 = the reading: written to a temp file beside usage.json, then moved
  local tmp="$1/usage.json.$$"
  printf '%s\n' "$2" > "$tmp" 2>/dev/null && mv "$tmp" "$1/usage.json" || { rm -f "$tmp"; return 1; }
}

# One "<ts> <five_hour %> <seven_day %> <five_hour resets_at>" line per minute at most,
# the last 500 kept: the burn rate `band` reads.
usage_hist() { # $1 = the reading
  local h="$JHOME/usage.hist" l t
  l=$(printf '%s' "$1" | jq -r '"\(.ts) \(.five_hour.used_percentage // "-") \(.seven_day.used_percentage // "-") \(.five_hour.resets_at // "-")"' 2>/dev/null) || return 0
  t=$(tail -n 1 "$h" 2>/dev/null | awk '{print $1}')
  case "$t" in ""|*[!0-9]*) t=0 ;; esac
  [ $(( ${l%% *} - t )) -ge 60 ] || return 0
  printf '%s\n' "$l" >> "$h"
  [ "$(wc -l < "$h")" -gt 500 ] && tail -n 500 "$h" > "$h.$$" && mv "$h.$$" "$h"
  return 0
}
