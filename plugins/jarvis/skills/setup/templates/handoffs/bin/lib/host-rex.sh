# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.

# Rex (superlogical.com/rex): each worker gets a window tab in Jarvis's Rex
# session, named after its brief and started with --keep-open so its final
# screen stays readable after exit until merge or close. Rex block ids carry a
# "block:" prefix; Jarvis strips that prefix for run/file ids and adds it back
# when calling the rex CLI.

rex_cli() {
  if have rex; then rex "$@"
  elif [ -n "${REX_BIN:-}" ] && [ -x "$REX_BIN" ]; then "$REX_BIN" "$@"
  elif [ -x "/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex" ]; then
    "/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex" "$@"
  elif [ -x "$HOME/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex" ]; then
    "$HOME/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex" "$@"
  else
    echo "rex CLI not found on PATH" >&2
    return 127
  fi
}

rex_id() { printf '%s' "${1#block:}"; }

rex_block() {
  case "$1" in
    *:*) printf '%s' "$1" ;;
    *) printf 'block:%s' "$1" ;;
  esac
}

rex_self() { [ -n "${REX_BLOCK:-}" ] && rex_id "$REX_BLOCK"; }

rex_session() { # a block id in Jarvis's Rex session; rex -s resolves its session
  local b=${REX_BLOCK:-$(jarvis_terminal)}
  [ -n "$b" ] || return 1
  rex_block "$b"
}

rex_worktree() { return 0; } # $1 = agent: the tab opens in SPAWN_CWD and its launch script cd's there

rex_spawn() {
  local agent=$1 model=$2 effort=$3 prompt=$4 name=$5 cmd a sess launch out bid
  shift 5
  cmd=$(agent_cmd "$agent") || { echo "no launch command for agent '$agent': add JARVIS_AGENT_$agent to $H/jarvis.conf" >&2; return 1; }
  sess=$(rex_session) || { echo "can't find Jarvis's Rex session" >&2; return 1; }
  for a in "$@"; do prompt="$prompt Read this attached file first: $a"; done
  mkdir -p "$STATE/launch" || return 1
  launch="$STATE/launch/$name.sh"
  {
    echo "# written by jarvis spawn; Rex runs it in the worker's tab"
    echo "unset CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_CODE_ENTRYPOINT JARVIS_ROLE JARVIS_BRIEF JARVIS_RUN JARVIS_GENERATION"
    echo "cd $(tmux_sq "${SPAWN_CWD:-$ROOT}") || exit 1"   # the checkout, or the worker's own worktree
    echo "export JARVIS_AGENT=$(tmux_sq "$agent") JARVIS_MODEL=$(tmux_sq "$model") JARVIS_EFFORT=$(tmux_sq "$effort") JARVIS_PROMPT=$(tmux_sq "$prompt")"
    # a worker's hooks write its events (jarvis hook event) under its brief, signed with
    # its run: the stripped block id, which Rex gives the tab as $REX_BLOCK and spawn as the id
    # shellcheck disable=SC2016
    case "$agent" in claude|codex|opencode|agy) [ -n "${SPAWN_BRIEF:-}" ] \
      && echo "export JARVIS_ROLE=worker JARVIS_BRIEF=$(tmux_sq "$SPAWN_BRIEF")" \
      && echo 'export JARVIS_RUN="${REX_BLOCK#block:}"' ;; esac
    tmux_event_lines "$agent"
    tmux_fable_lines "$model"
    tmux_launch_line "$agent"
    echo "$cmd"
    # shellcheck disable=SC2016
    printf '%s\n' 's=$?; printf "\n[jarvis] %s exited (%s). Its tab stays open until jarvis merge or close.\n" "$JARVIS_AGENT" "$s"'
    # OpenCode and agy have no session-end event a hook can rely on: their exit is the end
    case "$agent" in opencode|agy) [ -n "${SPAWN_BRIEF:-}" ] && echo "$(tmux_sq "$ROOT/$BIN/jarvis") hook event ended </dev/null" ;; esac
  } > "$launch" || return 1
  # --shell=none --env PATH preserves Jarvis's exact PATH without a login shell reordering it,
  # while Rex still injects REX_BLOCK and prepends its own rex binary directory.
  out=$(rex_cli window new -s "$sess" "$name" -c "${SPAWN_CWD:-$ROOT}" --focus=false --keep-open --shell=none --env PATH --json -- sh "$ROOT/$launch" 2>&1) \
    || { echo "$out" >&2; return 1; }
  bid=$(printf '%s' "$out" | jq -r '.block_ids[0] // .block_id // empty' 2>/dev/null)
  [ -n "$bid" ] || { echo "no block_id in: $out" >&2; return 1; }
  rex_cli block rename "$bid" "$name" >/dev/null 2>&1 || true
  rex_id "$bid"
  printf '\n'
}

rex_run() {
  local sess out bid
  sess=$(rex_session) || { echo "can't find Jarvis's Rex session" >&2; return 1; }
  out=$(rex_cli window new -s "$sess" "$1" -c "$ROOT" --focus=false --shell=none --env PATH --json -- sh -c "$2" 2>&1) \
    || { echo "$out" >&2; return 1; }
  bid=$(printf '%s' "$out" | jq -r '.block_ids[0] // .block_id // empty' 2>/dev/null)
  [ -n "$bid" ] && rex_cli block rename "$bid" "$1" >/dev/null 2>&1 || true
  return 0
}

rex_list() {
  local sess out
  sess=$(rex_session) || return 1
  out=$(rex_cli block ls -s "$sess" --json 2>/dev/null) || return 1
  printf '%s' "$out" | jq -r '.blocks[]? | select((.creator_name // "com.superlogical.terminal") == "com.superlogical.terminal") | .block_id | sub("^block:"; "")'
}

rex_titles() {
  local sess
  sess=$(rex_session) || return 1
  rex_cli block ls -s "$sess" --json 2>/dev/null \
    | jq -r '.blocks[]? | select((.creator_name // "com.superlogical.terminal") == "com.superlogical.terminal") | [(.block_id | sub("^block:"; "")), (.label // "")] | @tsv'
}

rex_read() { # screen plus scrollback, trailing blank lines dropped, then the last $2
  rex_cli capture -b "$(rex_block "$1")" --trim --unwrap 2>/dev/null \
    | sed -e 's/[[:space:]]*$//' \
    | awk '{l[NR] = $0} NF {last = NR} END {for (i = 1; i <= last; i++) print l[i]}' \
    | tail -n "$2"
}

rex_send() {
  local bid k
  bid=$(rex_block "$1")
  if [ "${2:-}" = --keys ]; then
    for k in $(printf '%s' "${3:-}" | tr ',' ' '); do
      case "$k" in
        enter|esc|escape|tab|shift+tab|space|up|down|left|right|backspace|ctrl+?|alt+*|f[0-9]|f1[0-2])
          rex_cli send-key -b "$bid" "$k" >/dev/null || return 1 ;;
        ?) rex_cli send -b "$bid" -- "$k" >/dev/null || return 1 ;;
        *) echo "rex: no key '$k'" >&2; return 1 ;;
      esac
    done
    return 0
  fi
  # one line: a newline would press Enter mid-message. Typed in pieces of at most 256
  # bytes, cut after a space: Claude Code takes a read of over ~800 bytes as a paste, and
  # one rex send of a long text reaches it as ~1 KB reads, of which it keeps only the
  # last few hundred bytes. The pause lets a TUI take the text as typed before Enter.
  local t c
  t=$(printf '%s' "$2" | tr '\n' ' ')
  while [ "${#t}" -gt 256 ]; do
    c=${t:0:256}
    case "$c" in *' '?*) c="${c% *} " ;; esac
    rex_cli send -b "$bid" -- "$c" >/dev/null || return 1
    t=${t:${#c}}
    sleep 0.1
  done
  rex_cli send -b "$bid" -- "$t" >/dev/null || return 1
  sleep 0.5
  rex_cli send-key -b "$bid" enter >/dev/null
}

rex_close() {
  [ -n "${REX_BLOCK:-}" ] && [ "$(rex_id "$1")" = "$(rex_self)" ] \
    && { echo "$1 is Jarvis's own terminal" >&2; return 1; }
  rex_cli block close "$(rex_block "$1")" >/dev/null
}
