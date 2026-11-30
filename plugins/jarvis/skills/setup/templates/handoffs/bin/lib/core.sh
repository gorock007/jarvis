# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.

die() { echo "jarvis: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
now() { date +%s; }
short() { printf '%s' "$1" | cut -c1-8; }
mtime() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null || echo 0; } # GNU first: GNU stat -f is a filesystem stat and succeeds

# ---------------------------------------------------------------- OPEN.md

# "Jarvis session: external · <agent>/<model>": a lead in the user's own terminal or ADE
# (the headless host), which has no terminal id to read, type into or clear
jarvis_terminal() {
  sed -n 's/^Jarvis session:[[:space:]]*//p' "$OPEN" 2>/dev/null | head -n 1 | awk '{print $1}' | grep -v '^<' | grep -vx external || true
}

jarvis_external() { [ "$(sed -n 's/^Jarvis session:[[:space:]]*//p' "$OPEN" 2>/dev/null | head -n 1 | awk '{print $1}')" = external ]; }

# "- <when> · <agent>/<model> <effort> · term <id> · <brief> · <slug>"
running_lines() {
  awk '/^## /{on = ($0 ~ /^## Running workers/); next} on && /^- /' "$OPEN" 2>/dev/null
}

claude_sessions() { # Jarvis (on Claude) plus every running Claude worker
  echo $(( $(running_lines | grep -c '· claude/') + $(lead_n) ))
}

# lead_n, lead_who and the rest of the agent Jarvis runs on: lib/lead.sh

open_finish_rewrite() { # $1 = temp file beside OPEN; replace its contents without replacing its mode
  local tmp=$1 rc=0
  cat "$tmp" > "$OPEN" || rc=$?
  rm -f "$tmp"
  return "$rc"
}

open_add_running() { # $1 = line
  local tmp; tmp=$(mktemp "${OPEN}.tmp.XXXXXX") || return 1
  if awk -v line="$1" '{print} /^## Running workers/ && !done {print line; done=1}' "$OPEN" > "$tmp"; then
    open_finish_rewrite "$tmp"
  else
    rm -f "$tmp"; return 1
  fi
}

open_drop() { # drop list items that mention $1
  local tmp; tmp=$(mktemp "${OPEN}.tmp.XXXXXX") || return 1
  if awk -v k="$1" '!(/^- / && index($0, k))' "$OPEN" > "$tmp"; then
    open_finish_rewrite "$tmp"
  else
    rm -f "$tmp"; return 1
  fi
}

open_set() { # $1 = "Jarvis session" | "Usage band", $2 = value
  local tmp; tmp=$(mktemp "${OPEN}.tmp.XXXXXX") || return 1
  if awk -v k="$1" -v v="$2" 'index($0, k ":") == 1 {print k ": " v; next} {print}' "$OPEN" > "$tmp"; then
    open_finish_rewrite "$tmp"
  else
    rm -f "$tmp"; return 1
  fi
}

field() { # $1 = key, $2 = file: "key: value" from a brief header or handoff
  sed -n "s/^$1:[[:space:]]*//p" "$2" 2>/dev/null | head -n 1
}
