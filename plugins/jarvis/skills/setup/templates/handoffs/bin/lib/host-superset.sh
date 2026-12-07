# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
superset_self() { printf '%s' "${SUPERSET_TERMINAL_ID:-}"; }

# A worker worktree: only agy, whose launch script can cd into it. `superset agents create`
# has no cwd: its agent runs in the workspace folder.
superset_worktree() { [ "$1" = agy ]; }

superset_spawn() {
  local agent=$1 model=$2 effort=$3 prompt=$4 name=$5 a out cmd launch
  shift 5
  if [ "$agent" = agy ]; then
    cmd=$(agent_cmd agy) || { echo "no launch command for agent 'agy': add JARVIS_AGENT_agy to $H/jarvis.conf" >&2; return 1; }
    for a in "$@"; do prompt="$prompt Read this attached file first: $a"; done
    mkdir -p "$STATE/launch" || return 1
    launch="$STATE/launch/$name.sh"
    {
      echo "# written by jarvis spawn; Superset runs it in the worker's terminal"
      echo "unset CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_CODE_ENTRYPOINT JARVIS_ROLE JARVIS_BRIEF JARVIS_RUN JARVIS_GENERATION"
      echo "cd $(tmux_sq "${SPAWN_CWD:-$ROOT}") || exit 1"   # the checkout, or the worker's own worktree
      echo "export JARVIS_AGENT=agy JARVIS_MODEL=$(tmux_sq "$model") JARVIS_EFFORT=$(tmux_sq "$effort") JARVIS_PROMPT=$(tmux_sq "$prompt")"
      if [ -n "${SPAWN_BRIEF:-}" ]; then
        echo "export JARVIS_ROLE=worker JARVIS_BRIEF=$(tmux_sq "$SPAWN_BRIEF")"
        # shellcheck disable=SC2016
        echo 'export JARVIS_RUN="${SUPERSET_TERMINAL_ID:-}"'
      fi
      tmux_event_lines agy
      tmux_fable_lines "$model"
      tmux_launch_line agy
      echo "$cmd"
      # shellcheck disable=SC2016
      echo 's=$?; printf "\n[jarvis] %s exited (%s). Its terminal stays open until jarvis merge or close.\n" "$JARVIS_AGENT" "$s"'
      [ -n "${SPAWN_BRIEF:-}" ] && echo "$(tmux_sq "$ROOT/$BIN/jarvis") hook event ended </dev/null"
      echo "exec tail -f /dev/null"
    } > "$launch" || return 1
    out=$(superset terminals create --workspace "$WS" --command "sh $(tmux_sq "$ROOT/$launch")" --json 2>&1) \
      || { echo "$out" >&2; return 1; }
    printf '%s' "$out" | jq -r '.terminalId // .sessionId // empty' 2>/dev/null | grep . \
      || { echo "no terminalId in: $out" >&2; return 1; }
    return 0
  fi
  # each attachment becomes "--attachment <path>" at the end of the list, the original dropped
  for a in "$@"; do set -- "$@" --attachment "$a"; shift; done
  # a launch can't carry --settings here; an agent config can (JARVIS_FABLE_SUPERSET_AGENT).
  # Another agent naming fable keeps its own config, and the backstop stays in force.
  if [ "${FABLE_LIFT:-0}" = 1 ] && [ "$agent" = claude ]; then
    [ -n "$JARVIS_FABLE_SUPERSET_AGENT" ] || { echo "$FABLE_SUPERSET_MSG" >&2; return 1; }
    agent=$JARVIS_FABLE_SUPERSET_AGENT
  fi
  set -- "$@" --workspace "$WS" --agent "$agent" --prompt "$prompt" --json
  case "$model" in ""|\<*) ;; *) set -- "$@" --model "$model" ;; esac
  [ -n "$effort" ] && set -- "$@" --effort "$effort"
  out=$(superset agents create "$@" 2>&1) || { echo "$out" >&2; return 1; }
  printf '%s' "$out" | jq -r '.sessionId // empty' 2>/dev/null | grep . || { echo "no sessionId in: $out" >&2; return 1; }
}

superset_run() { superset terminals create --workspace "$WS" --command "$2" --json >/dev/null; }

superset_list() {
  local out
  out=$(superset terminals list --workspace "$WS" --json 2>/dev/null) || return 1
  printf '%s' "$out" | jq -r '.sessions[]? | select(.exited | not) | .terminalId'
}

superset_titles() {
  superset terminals list --workspace "$WS" --json 2>/dev/null \
    | jq -r '.sessions[]? | select(.exited | not) | [.terminalId, (.customTitle // .title // "")] | @tsv'
}

superset_read() {
  superset terminals read --workspace "$WS" --terminal "$1" --max-lines "$2" --json 2>/dev/null \
    | { have jq && jq -r '.text // empty' || cat; }
}

superset_send() { # the CLI's error stays on stderr; no output, or JSON that says nothing went in, is a failure too
  if [ "${2:-}" = --keys ]; then set -- "$1" --keys "${3:-}"
  # a text that starts with "-" is taken for an option and refused unless it is --text=…
  else case "$2" in -*) set -- "$1" "--text=$2" ;; *) set -- "$1" --text "$2" ;; esac
  fi
  # a busy terminal can refuse or answer nothing once and take it a moment later; every failure
  # here means nothing went in, so one retry can't type it twice
  superset_send_once "$@" && return 0
  sleep "${JARVIS_SEND_RETRY_SEC:-2}"
  superset_send_once "$@"
}

superset_send_once() {
  local out
  out=$(superset terminals send --workspace "$WS" --terminal "$@" --json) || return 1
  [ -n "$out" ] || { echo "superset took nothing into $1: no output" >&2; return 1; }
  case "$out" in
    '{'*) have jq || return 0
      printf '%s' "$out" | jq -e '.submitted == true or (.keys // 0) > 0' >/dev/null 2>&1 \
        || { echo "superset took nothing into $1: $out" >&2; return 1; } ;;
  esac
}

superset_close() { superset terminals close --workspace "$WS" --terminal "$1" >/dev/null; }
