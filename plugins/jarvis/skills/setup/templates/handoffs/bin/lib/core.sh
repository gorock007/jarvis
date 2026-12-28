# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.

die() { echo "jarvis: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
now() { date +%s; }
short() { printf '%s' "$1" | cut -c1-8; }
mtime() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null || echo 0; } # GNU first: GNU stat -f is a filesystem stat and succeeds

# ---------------------------------------------------------------- the Python core (lib/jarvis_core/)

core_runner() { # this script as the caller named it, made absolute: what the core's _bridge runs
  local d; d=$(dirname "$0")
  case "$d" in /*) ;; *) d="$JARVIS_CALLER_PWD/$d" ;; esac
  printf '%s/%s' "$d" "$(basename "$0")"
}
# This run's resolved settings ride in the core's environment; JARVIS_CORE_ENVKEYS names the
# caller's own JARVIS_* env, which is all of it the bridge hands back to bash.
core_env() { # exports, in the current (sub)shell, everything core_py's child needs
  local v
  JARVIS_CORE_ENVKEYS=$(compgen -e JARVIS_ | tr '\n' ' ')
  for v in $(compgen -v JARVIS_); do case $v in JARVIS_HOOK_IN|JARVIS_M|JARVIS_M_F|JARVIS_LINK) ;; *) export "${v?}" ;; esac; done
  # python sets LC_CTYPE in its own environment under a C locale (PEP 538, even with -I): the core puts this back
  JARVIS_CORE_LC_CTYPE=u; [ -z "${LC_CTYPE+x}" ] || JARVIS_CORE_LC_CTYPE="s$LC_CTYPE"
  JARVIS_CORE_RUNNER=$(core_runner)
  export JARVIS_CORE_ENVKEYS JARVIS_CORE_LC_CTYPE JARVIS_CORE_DEPTH=1 JARVIS_CORE_ROOT="$ROOT" JARVIS_CORE_ROOTP="$ROOTP" \
    JARVIS_CORE_OPEN="$OPEN" JARVIS_CORE_HOST="$HOST" JARVIS_CORE_TEAM_ROLE="$TEAM_ROLE" JARVIS_CORE_TEAM_CONF="$TEAM_CONF" \
    JARVIS_CORE_JHOME="$JHOME" JARVIS_CORE_CLAUDE_DIR="$CLAUDE_DIR" JARVIS_CORE_BASH="$BASH" \
    JARVIS_CORE_RUNNER JARVIS_CORE_CALLER_PWD="$JARVIS_CALLER_PWD" JARVIS_CORE_LIB="$JARVIS_LIB"
}
core_py() { # a core command whose output a bash caller uses: in a subshell
  [ -z "${JARVIS_CORE_DEPTH:-}" ] || die "internal: the Python core called back into itself (${1:-})"
  have python3 || die "no python3 on PATH: Jarvis needs python3 3.9 or newer"
  ( core_env; exec python3 -I -B -X utf8 "$JARVIS_LIB/jarvis_core/__main__.py" "$@" )
}
core_exec() { # a whole command handed to the core: same PID, its signals and its exit code
  [ -z "${JARVIS_CORE_DEPTH:-}" ] || die "internal: the Python core called back into itself (${1:-})"
  have python3 || die "no python3 on PATH: Jarvis needs python3 3.9 or newer"
  core_env; exec python3 -I -B -X utf8 "$JARVIS_LIB/jarvis_core/__main__.py" "$@"
}
# The effective lead (lib/lead.sh's lead_agent, lead_model, lead_effort answer with it): what
# lead-owner.json says runs now, read once per run, and only when that file is there, through
# lib/jarvis_core/lead_cli.py's lead-projection (never sourced). Empty: jarvis.conf's lead.
# shellcheck disable=SC2034 # read by lib/lead.sh
LEAD_EFF_AGENT=""; LEAD_EFF_MODEL=""; LEAD_EFF_EFFORT=""
# shellcheck disable=SC2034
lead_eff_init() {
  LEAD_EFF_AGENT=""; LEAD_EFF_MODEL=""; LEAD_EFF_EFFORT=""
  { [ -e "$STATE/lead-owner.json" ] || [ -L "$STATE/lead-owner.json" ]; } && [ -z "${JARVIS_CORE_DEPTH:-}" ] && have python3 || return 0
  { IFS= read -r LEAD_EFF_AGENT; IFS= read -r LEAD_EFF_MODEL; IFS= read -r LEAD_EFF_EFFORT; } <<EOF
$(core_py lead-projection 2>/dev/null | tr '\0' '\n')
EOF
  case "$LEAD_EFF_AGENT" in agy|claude|none) ;; *) LEAD_EFF_AGENT=""; LEAD_EFF_MODEL=""; LEAD_EFF_EFFORT="" ;; esac
}
models_status_line() { core_py models status-line; } # status: lib/jarvis_core/models.py
listed_files() { core_py handoff files "$1"; } # the paths under "## Files" in a handoff: lib/jarvis_core/handoff.py

# ---------------------------------------------------------------- the Claude caps (lib/jarvis_core/caps.py)

# Sets CAP_BAND, the effective caps CAP_G (machine) CAP_P (this checkout) CAP_O (Opus), each a
# whole number or unlimited, the counts N_ALL N_HERE N_OPUS N_OPEN, CAP_LINES (the sessions that
# count), CAP_IDLE and CAP_JARVIS.
# $1 = a continuation run (a headless resume): its own OPEN.md slot is left out of the count.
cap_counts() { local s; s=$(core_py caps counts --shell "$@") || return $?; eval "$s"; }
cap_slot() { if [ "$2" = unlimited ]; then printf '%s' "$1"; else printf '%s of %s' "$1" "$2"; fi; } # $1 count, $2 cap
cap_summary() { # after cap_counts; as caps.py's cap_summary
  printf '%s machine-wide (%s here · opus %s)' "$(cap_slot "$N_ALL" "$CAP_G")" "$(cap_slot "$N_HERE" "$CAP_P")" "$(cap_slot "$N_OPUS" "$CAP_O")"
  if [ "$CAP_G$CAP_P$CAP_O" = unlimitedunlimitedunlimited ]; then printf ' — uncapped'
  elif [ "$CAP_BAND" != green ] && [ "$CAP_G$CAP_O" != unlimitedunlimited ]; then printf ' — band %s caps' "$CAP_BAND"; fi
  echo
}
cap_claim() { core_py claim "$@"; } # spawn_claim's check without perl's lease

proj_root() { # $1 = a physical path: the nearest directory above it (or it) with a .git, else itself
  local d=$1
  while [ -n "$d" ] && [ "$d" != / ]; do
    [ -e "$d/.git" ] && { printf '%s\n' "$d"; return; }
    d=${d%/*}
  done
  printf '%s\n' "$1"
}

heavy() { case "$1" in opus|fable|unknown) return 0 ;; esac; return 1; } # counts toward the Opus cap

dur() { # $1 = seconds: 2d03h, 5h10m, 7m
  local s=$1
  [ "$s" -ge 0 ] 2>/dev/null || s=0
  if [ "$s" -ge 86400 ]; then printf '%dd%02dh' $((s / 86400)) $((s % 86400 / 3600))
  elif [ "$s" -ge 3600 ]; then printf '%dh%02dm' $((s / 3600)) $((s % 3600 / 60))
  else printf '%dm' $((s / 60)); fi
}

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

# Every rewrite of OPEN goes to a temp file beside it, renamed over it: written in place it is
# empty for a moment, and a command reading it then found no Jarvis and no workers.
open_tmp() { # prints a new temp file beside OPEN, with OPEN's mode (mktemp's own is 0600)
  local tmp; tmp=$(mktemp "${OPEN}.tmp.XXXXXX") || return 1
  { [ ! -f "$OPEN" ] || cp -p "$OPEN" "$tmp"; } && printf '%s' "$tmp" || { rm -f "$tmp"; return 1; }
}

open_finish_rewrite() { # $1 = open_tmp's file, now holding the new text
  local tmp=$1 rc=0
  if [ -L "$OPEN" ]; then cat "$tmp" > "$OPEN" || rc=$?   # a link stays one: its target is written in place
  elif [ -e "$OPEN" ] && [ ! -w "$OPEN" ]; then echo "$OPEN is read-only" >&2; rc=1   # a rename wouldn't ask
  else mv -f "$tmp" "$OPEN" || rc=$?; fi
  rm -f "$tmp"
  return "$rc"
}

open_add_running() { # $1 = line
  local tmp; tmp=$(open_tmp) || return 1
  if awk -v line="$1" '{print} /^## Running workers/ && !done {print line; done=1}' "$OPEN" > "$tmp"; then
    open_finish_rewrite "$tmp"
  else
    rm -f "$tmp"; return 1
  fi
}

open_drop() { # drop list items that mention $1
  local tmp; tmp=$(open_tmp) || return 1
  if awk -v k="$1" '!(/^- / && index($0, k))' "$OPEN" > "$tmp"; then
    open_finish_rewrite "$tmp"
  else
    rm -f "$tmp"; return 1
  fi
}

open_set() { # $1 = "Jarvis session" | "Usage band", $2 = value
  local tmp; tmp=$(open_tmp) || return 1
  if awk -v k="$1" -v v="$2" 'index($0, k ":") == 1 {print k ": " v; next} {print}' "$OPEN" > "$tmp"; then
    open_finish_rewrite "$tmp"
  else
    rm -f "$tmp"; return 1
  fi
}

field() { # $1 = key, $2 = file: "key: value" from a brief header or handoff
  sed -n "s/^$1:[[:space:]]*//p" "$2" 2>/dev/null | head -n 1
}
