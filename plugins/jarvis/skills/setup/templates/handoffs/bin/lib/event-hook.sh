# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
# Claude Code's UserPromptSubmit, Stop, Notification and SessionEnd hooks, in every
# session of the checkout: a worker appends one line to its brief's event file,
# handoffs/.jarvis/events/<brief>.jsonl, {"t":<epoch>,"kind":"…","run":"…","detail":"…"};
# the watcher reads it before the screen. Anything else does nothing. Before config and
# host loading, and it never fails a hook: no output (UserPromptSubmit's stdout goes to
# the model), exit 0 whatever happens (2 on Stop would block the agent). A worker is
# JARVIS_ROLE=worker plus JARVIS_BRIEF (tmux's launch script sets both, and JARVIS_RUN,
# its pane), else the terminal Superset or Ultron gave it ($SUPERSET_TERMINAL_ID,
# $ULTRON_SESSION_ID) names a run record of a running Claude worker with a brief;
# Jarvis's terminal has none. That record is written once the host returns the terminal
# id, so a Superset or Ultron worker's first `working` event can come too early and is
# lost. run is the writer's run (JARVIS_RUN, or that terminal), empty when unknown: two
# runs of one brief share the file, and the watcher counts only its run's lines.
#   working       a prompt was submitted
#   stop          the turn finished; detail: its last_assistant_message, one line, 200 chars
#   notification  permission_prompt → permission; idle_prompt, agent_needs_input,
#                 elicitation_dialog, elicitation_url_dialog → waiting; any other → none
#   ended         the session ended (detail: its reason); clear and resume aren't an end:
#                 the terminal goes on in a new session, so they write nothing
#   permission, waiting   as written
# A headless worker (JARVIS_HEADLESS_EVENTS=1) writes none: its supervisor writes its
# working, stop and ended from the CLI's own output; other hooks still run.
#   launch        (telemetry only) the launch script started its CLI: the worker's first
#                 invocation, with its JARVIS_GENERATION
#   limit         (telemetry only) a structured quota/rate error its plugin classified
#                 (status_code, code, kind; never the error's text)
# Telemetry (lib/telemetry.sh), after the event line: a worker's typed turn events, its
# native session, turn and model ids, Claude activity, and a quota error from a structured
# field, as provider.limit with an allowlisted code. Claude Jarvis's own Stop, Notification
# and SessionEnd count only when the hook's session is the one hook_prompt bound
# (session.json) for the terminal OPEN.md names (or the external lead's session); any
# other session that isn't a worker's is ignored. No prompt, message or error text goes in.
if [ "${1:-} ${2:-}" = "hook event" ]; then
  [ "${JARVIS_HEADLESS_EVENTS:-}" = 1 ] && exit 0
  # the ids a hook's payload carries, one per line: session, turn, model, a quota error
  # (RESOURCE_EXHAUSTED | 429 | other), 1 for agy's error-free completion, then a plugin's
  # status_code, code, kind and verified. jq only; without it, none.
  ev_fields() {
    command -v jq >/dev/null 2>&1 && [ -n "$1" ] || return 0
    printf '%s' "$1" | jq -r '
      def s: if type == "string" then . elif type == "number" then tostring else "" end;
      ((.error // "") | if type == "object" then (.message // .code // "" | s) else s end) as $e
      | [(.session_id // .sessionID // .conversationId | s), (.turn_id // .prompt_id // .message_id | s),
         (.model // .modelName | s),
         (if ($e | test("RESOURCE_EXHAUSTED"; "i")) then "RESOURCE_EXHAUSTED" elif ($e | test("(^|[^0-9])429([^0-9]|$)")) then "429"
          elif $e != "" then "other" else "" end),
         (if has("error") and .error == "" and ((.terminationReason // "") | s) != "" then "1" else "" end),
         (.status_code | s), (.code | s), (.kind | s), (if .verified == true then "1" else "" end), (.provider // .providerID | s)]
      | map(gsub("[[:cntrl:]]"; " ")) | .[]' 2>/dev/null
  }
  # Select only structured retry/failed-request metadata; emit consumes it before spooling.
  ev_limit_input() {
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

  ev_tok() { case "$1" in ""|*[!A-Za-z0-9_.:@%+/-]*) return 1 ;; esac; [ ${#1} -le 256 ]; }
  # one payload (lib/runs.sh's tm_json: that module isn't loaded here): <type>:<key> <value>
  ev_json() {
    local out="" t k v
    while [ $# -ge 2 ]; do
      t=${1%%:*}; k=${1#*:}; v=$2; shift 2
      [ -n "$v" ] || continue
      case "$t" in s) ev_tok "$v" || continue; v="\"$v\"" ;; n) case "$v" in *[!0-9]*) continue ;; esac ;; esac
      out="$out${out:+,}\"$k\":$v"
    done
    printf '{%s}' "$out"
  }
  ev_emit() { type telemetry_emit >/dev/null 2>&1 && ev_json "$@" | telemetry_emit --root "$r"; }
  (
    # stdin closed: a pipe would take fd 0, and cat would wait on its own output
    true 3<&0 || exec </dev/null
    k=${3:-}; in=""; d=""; b=""; f=""; t=""; w=""; nt=""
    case "$k" in working|stop|notification|ended|permission|waiting|launch|limit) ;; *) exit 0 ;; esac
    r=${CLAUDE_PROJECT_DIR:-}
    [ -n "$r" ] && [ -d "$r/handoffs" ] || r=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
    if [ "${JARVIS_ROLE:-}" = worker ] && [ -n "${JARVIS_BRIEF:-}" ]; then b=$JARVIS_BRIEF; w=${JARVIS_RUN:-}
    else
      for t in "${SUPERSET_TERMINAL_ID:-}" "${ULTRON_SESSION_ID:-}" "${REX_BLOCK:+${REX_BLOCK#block:}}"; do
        case "$t" in ""|.|..|*[!A-Za-z0-9_%.-]*) continue ;; esac
        b=$(awk 'index($0, "brief: ") == 1 {b = substr($0, 8)} $0 == "agent: claude" {a = 1} $0 == "state: running" {s = 1}
          END {if (a && s) print b}' "$r/handoffs/.jarvis/runs/$t" 2>/dev/null)
        [ -n "$b" ] && { w=$t; break; }
      done
    fi
    case "$w" in .|..|*[!A-Za-z0-9_%.-]*) w="" ;; esac
    f=${b##*/}; f=${f%.md}
    # no brief: maybe Claude Jarvis itself (below); a brief that can't name a file: nothing
    [ -z "$b" ] || case "$f" in ""|.*|*[!A-Za-z0-9_.-]*) exit 0 ;; esac
    [ -t 0 ] || in=$(cat)
    # one string field of the hook's JSON: jq when it parses, else the last "key":"value"
    # (its escapes roughly undone), on one line
    case "$k" in notification) t=notification_type ;; ended) t=reason ;; stop) t=last_assistant_message ;; *) t="" ;; esac
    if [ -n "$t" ]; then
      d=$(printf '%s' "$in" | jq -r --arg t "$t" '.[$t] // empty | strings' 2>/dev/null) \
        || d=$(printf '%s' "$in" | sed -nE "s/.*\"$t\"[[:space:]]*:[[:space:]]*\"(([^\"\\\\]|\\\\.)*)\".*/\\1/p" | tail -n 1 \
          | sed -e 's/\\[nrt]/ /g' -e 's/\\"/"/g' -e 's/\\\\/\\/g')
      d=$(printf '%s' "$d" | tr '\n\r\t' '   ' | tr -d '\000-\037')
      d=${d:0:200}
    fi
    case "$k" in
      notification)
        nt=$d
        case "$d" in
          permission_prompt) k=permission ;;
          idle_prompt|agent_needs_input|elicitation_dialog|elicitation_url_dialog) k=waiting ;;
          *) exit 0 ;;
        esac ;;
      ended) case "$d" in clear|resume) exit 0 ;; esac ;;
    esac
    # the turn transition: a permission or question pauses a turn; idle_prompt comes after its stop
    case "$k" in working) tn=working ;; stop|ended) tn=stop ;; permission) tn=pause ;; waiting) [ "$nt" = idle_prompt ] && tn="" || tn=pause ;; *) tn="" ;; esac
    { IFS= read -r sid; IFS= read -r turn; IFS= read -r model; IFS= read -r lim; IFS= read -r clean
      IFS= read -r code_n; IFS= read -r code; IFS= read -r lkind; IFS= read -r verified; IFS= read -r provider; } <<EOF
$(ev_fields "$in")
EOF
    ev_tok "$sid" || sid=""
    if [ -z "$b" ]; then
      # Managed lead callbacks are fenced before session/OPEN reads or telemetry. A
      # registered worker took the branch above, even if it inherited lead markers.
      s="$r/handoffs/.jarvis"; managed=0
      if [ -e "$s/lead-owner.json" ] || [ -L "$s/lead-owner.json" ] \
         || [ -n "${JARVIS_LEAD_GENERATION:-}${JARVIS_LEAD_BOOT:-}${JARVIS_LEAD_TERMINAL:-}${JARVIS_LEAD_SOCKET:-}${JARVIS_LEAD_REQUEST:-}" ]; then
        # shellcheck disable=SC2034 # consumed by the sourced hook fence
        ROOT=$r STATE=$s
        # Only function definitions and the lead table; no config or host detection.
        # shellcheck disable=SC1091
        . "$JARVIS_LIB/core.sh"
        # shellcheck disable=SC1091
        . "$JARVIS_LIB/lead.sh"
        # shellcheck disable=SC1091
        . "$JARVIS_LIB/hooks.sh"
        [ -d "$STATE" ] || exit 0
        lead_lock || exit 0
        trap lead_unlock EXIT
        # Use the owner's host, not an inherited marker for an enclosing terminal.
        case "$(jq -r '.host // empty' "$s/lead-owner.json" 2>/dev/null)" in
          superset) actual=${SUPERSET_TERMINAL_ID:-} ;;
          ultron) actual=${ULTRON_SESSION_ID:-} ;;
          rex) actual=${REX_BLOCK:+${REX_BLOCK#block:}} ;;
          tmux) actual=${TMUX_PANE:-} ;;
          headless) actual=$(hook_lead_jl) ;;   # its logical jl-… id, from the supervisor's environment
          *) actual="" ;;
        esac
        hook_lead_fence "event-$k" claude "${JARVIS_LEAD_GENERATION:-}" "$actual"
        case $? in 0) managed=1 ;; 2) ;; *) exit 0 ;; esac
        # Prompt telemetry belongs to hook_prompt, but working separates identical
        # no-id Stop payloads from successive turns for this event stream's dedupe.
        if [ "$managed" = 1 ] && [ "$k" = working ]; then hook_lead_once event working "$in"; exit 0; fi
      fi
      # Claude Jarvis: its session as session.json binds it, for the terminal OPEN.md names
      [ "${JARVIS_ROLE:-}" != worker ] && [ -n "$sid" ] && [ -n "$tn" ] && [ "$k" != working ] && command -v jq >/dev/null 2>&1 || exit 0
      s="$r/handoffs/.jarvis"
      [ "$(jq -r '.session_id // empty' "$s/session.json" 2>/dev/null)" = "$sid" ] || exit 0
      t=$(jq -r '.terminal // empty' "$s/session.json" 2>/dev/null)
      # team mode names the notes file in a conf (docs/teams.md), which this early hook hasn't read
      o=$(set +u; cd "$r" || exit
        [ -n "${JARVIS_OPEN:-}${JARVIS_OWNER:-}" ] || for o in handoffs/jarvis.conf handoffs/jarvis.local.conf handoffs/.jarvis/local.conf; do
          # shellcheck disable=SC1090
          [ ! -f "$o" ] || . "./$o"
        done >/dev/null 2>&1
        printf '%s' "${JARVIS_OPEN:-handoffs/OPEN${JARVIS_OWNER:+.$JARVIS_OWNER}.md}"); case "$o" in /*) ;; *) o="$r/$o" ;; esac
      [ -n "$t" ] && [ "$(sed -n 's/^Jarvis session:[[:space:]]*//p' "$o" 2>/dev/null | head -n 1 | awk '{print $1}')" = "$t" ] || exit 0
      [ "$t" != external ] || [ "$(jq -r '.session_id // empty' "$s/lead.external.json" 2>/dev/null)" = "$sid" ] || exit 0
      binding="\"native_session\":\"$sid\""
      if [ "$managed" = 1 ]; then
        [ "$(jq -r '.generation // empty' "$s/session.json")" = "$JARVIS_LEAD_GENERATION" ] || exit 0
        hook_lead_once event "$k" "$in" || exit 0
        binding="$binding,\"lead_generation\":\"$JARVIS_LEAD_GENERATION\""
      fi
      ms=$(perl -MTime::HiRes=time -e 'printf "%d", time() * 1000' 2>/dev/null || printf '%s000' "$(date +%s)")
      lead=(s:source hook s:role lead s:agent claude n:observed_at_ms "$ms" j:binding "{$binding}")
      ev_emit "${lead[@]}" s:transition "$tn" s:turn_id "$turn"
      [ "$k" != stop ] || ev_emit "${lead[@]}" s:event claude.activity j:activity "{\"kind\":\"completion\",\"evidence_at_ms\":$ms}"
      exit 0
    fi
    if [ "$k" != launch ] && [ "$k" != limit ]; then
      d=$(printf '%s' "$d" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')   # a JSON string
      mkdir -p "$r/handoffs/.jarvis/events" || exit 0
      # one short line in one write to an O_APPEND file: concurrent hooks never interleave
      printf '{"t":%s,"kind":"%s","run":"%s","detail":"%s"}\n' "$(date +%s)" "$k" "$w" "$d" >> "$r/handoffs/.jarvis/events/$f.jsonl"
    fi
    # telemetry: the worker by its run, its launch's generation and (once recorded) its spawn
    [ -n "$w" ] || exit 0
    ag=${JARVIS_AGENT:-}; sp=""; gen=${JARVIS_GENERATION:-}
    { IFS= read -r ra; IFS= read -r sp; } <<EOF
$(awk 'index($0, "agent: ") == 1 && !a {a = substr($0, 8)} index($0, "spawned: ") == 1 && !s {s = substr($0, 10)} END {print a; print s}' "$r/handoffs/.jarvis/runs/$w" 2>/dev/null)
EOF
    [ -n "$ag" ] || ag=$ra
    case "$sp" in *[!0-9]*) sp="" ;; esac
    ev_tok "$gen" || gen=""
    # no native_session: a worker's /clear starts a new one, and its run is still this one
    bind=${sp:+\"spawned_epoch\":$sp}
    ms=$(perl -MTime::HiRes=time -e 'printf "%d", time() * 1000' 2>/dev/null || printf '%s000' "$(date +%s)")
    me=(s:source hook s:role worker s:native_run "$w" s:agent "$ag" s:generation "$gen" n:observed_at_ms "$ms" j:binding "{$bind}")
    meta=$(ev_limit_input "$in"); meta=${meta:-\{\}}
    case "$k" in
      launch) [ -z "$gen" ] || ev_emit "${me[@]}" s:event invocation.start n:invocation 1 ;;
      limit)
        case "$code" in RESOURCE_EXHAUSTED|rate_limit_exceeded|insufficient_quota|quota_exceeded|credits_exhausted|RATE_LIMITED|TOO_MANY_REQUESTS) ;; *) code=UNKNOWN ;; esac
        case "$lkind" in rate|quota|credits) ;; *) lkind=unknown ;; esac
        case "$code_n" in ""|*[!0-9]*) code_n=null ;; esac
        ev_emit "${me[@]}" s:event provider.limit s:turn_id "$turn" j:limit_input "$meta" s:model "$model" s:provider "$provider" j:limit "{\"kind\":\"$lkind\",\"code\":\"$code\",\"status_code\":$code_n,\"evidence\":\"structured\"}" ;;
      *)
        [ -z "$tn" ] || ev_emit "${me[@]}" s:transition "$tn" s:turn_id "$turn"
        if [ "$ag" = claude ]; then
          case "$k" in working) ev_emit "${me[@]}" s:event claude.activity j:activity "{\"kind\":\"request\",\"evidence_at_ms\":$ms}" ;;
            stop) ev_emit "${me[@]}" s:event claude.activity j:activity "{\"kind\":\"completion\",\"evidence_at_ms\":$ms}" ;; esac
        fi
        # Stop can be the first payload naming the successful response's actual route.
        if [ -n "$model" ] && { [ "$k" = working ] || [ "$k" = stop ]; }; then
          ev_emit "${me[@]}" s:event model.observed s:model "$model" s:provider "$provider" s:model_source observed
        fi
        if [ "$k" = stop ]; then
          case "$lim" in
            RESOURCE_EXHAUSTED) ev_emit "${me[@]}" s:event provider.limit s:turn_id "$turn" j:limit_input "$meta" s:model "$model" s:provider "$provider" j:limit '{"kind":"quota","code":"RESOURCE_EXHAUSTED","status_code":429,"evidence":"structured"}' ;;
            429) ev_emit "${me[@]}" s:event provider.limit s:turn_id "$turn" j:limit_input "$meta" s:model "$model" s:provider "$provider" j:limit '{"kind":"rate","code":"TOO_MANY_REQUESTS","status_code":429,"evidence":"structured"}' ;;
            "") [ -z "$clean$verified" ] || ev_emit "${me[@]}" s:event provider.recovered s:turn_id "$turn" s:model "$model" s:provider "$provider" s:model_source "${model:+observed}" ;;
          esac
        fi ;;
    esac
  ) >/dev/null 2>&1
  exit 0
fi
