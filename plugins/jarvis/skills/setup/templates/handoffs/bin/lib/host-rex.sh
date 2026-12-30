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

rex_spawn() {
  local agent=$1 model=$2 effort=$3 prompt=$4 name=$5 cmd a sess launch out bid
  shift 5
  cmd=$(worker_cmd "$agent") || { echo "no launch command for agent '$agent': add JARVIS_AGENT_$agent to $H/jarvis.conf" >&2; return 1; }
  sess=$(rex_session) || { echo "can't find Jarvis's Rex session" >&2; return 1; }
  for a in "$@"; do prompt="$prompt Read this attached file first: $a"; done
  mkdir -p "$STATE/launch" || return 1
  launch="$STATE/launch/$name.sh"
  # shellcheck disable=SC2016
  tmux_launch_script "$agent" "$model" "$cmd" Rex tab '${REX_BLOCK#block:}' \
    "export JARVIS_AGENT=$(tmux_sq "$agent") JARVIS_MODEL=$(tmux_sq "$model") JARVIS_EFFORT=$(tmux_sq "$effort") JARVIS_PROMPT=$(tmux_sq "$prompt")" \
    > "$launch" || return 1
  # --shell=none --env PATH preserves Jarvis's exact PATH without a login shell reordering it,
  # while Rex still injects REX_BLOCK and prepends its own rex binary directory.
  out=$(rex_cli window new -s "$sess" "$name" -c "$ROOT" --focus=false --keep-open --shell=none --env PATH --json -- sh "$ROOT/$launch" 2>&1) \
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
    keys_of "${3:-}"
    for k in ${KEYS[@]+"${KEYS[@]}"}; do
      case "$k" in
        enter|esc|escape|tab|shift+tab|space|up|down|left|right|backspace|ctrl+?|alt+*|f[0-9]|f1[0-2])
          rex_cli send-key -b "$bid" "$k" >/dev/null || return 1 ;;
        ?) rex_cli send -b "$bid" -- "$k" >/dev/null || return 1 ;;
        *) echo "rex: no key '$k'" >&2; return 1 ;;
      esac
    done
    return 0
  fi
  # one line, typed in pieces of at most 256 bytes (send_typed, lib/hosts.sh)
  send_typed "$2" rex_piece "$bid" || return   # 1 nothing went in, 74 part of it did
  send_entered rex_enter "$bid"
}

rex_enter() { rex_cli send-key -b "$1" enter >/dev/null; }

rex_piece() { rex_cli send -b "$1" -- "$2" >/dev/null; }

rex_close() {
  [ -n "${REX_BLOCK:-}" ] && [ "$(rex_id "$1")" = "$(rex_self)" ] \
    && { echo "$1 is Jarvis's own terminal" >&2; return 1; }
  rex_cli block close "$(rex_block "$1")" >/dev/null
}
