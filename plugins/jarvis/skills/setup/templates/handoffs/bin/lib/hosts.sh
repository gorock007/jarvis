# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.

# ---------------------------------------------------------------- hosts

# A host runs agents in terminals that Jarvis can read and type into. It is seven
# functions named <host>_<op>; everything else in jarvis is the same on any host.
#   self                                 this terminal's id
#   spawn <agent> <model> <effort> <prompt> <name> [<attachment>...]
#                                        start a worker in a new terminal in this checkout,
#                                        print its terminal id; errors go to stderr
#   run <name> <command>                 a plain command in a terminal of its own
#   list                                 the ids of the open terminals, one per line;
#                                        fails when the host can't be asked (none open is not a failure)
#   read <id> <lines>                    the bottom of a terminal's screen, as text
#   send <id> <text>                     type text and press Enter
#   send <id> --keys <k,k>               press keys, in Superset's names (enter, esc,
#                                        tab, shift+tab, up, ctrl+c, a single character)
#   close <id>                           close a terminal
#   titles                               optional: "<id>\t<title>" per open terminal, so
#                                        `jarvis doctor` can name the ones it doesn't know
#   clear <id>                           optional: restart Jarvis's agent on a fresh
#                                        context in the same terminal; without it the
#                                        watcher types /clear
#   worktree <agent>                     optional: succeeds when spawn can start that agent
#                                        with its cwd in SPAWN_CWD, a worker's own git
#                                        worktree (a `worktree: yes` brief); without it, or
#                                        when it fails, such a spawn is refused
#   lead_supervised                      optional, a custom host's: succeeds when a managed lead
#                                        (agy, claude) may run under the lead supervisor here: its
#                                        self id stays the same for the terminal's lifetime and
#                                        each worker runs in a process session of its own.
#                                        Without it `jarvis lead` refuses a managed lead, saying why
# Built in: superset, ultron, rex, tmux and headless (lib/host-headless.sh: no terminal; a
# worker's id is its run, hl-…, its screen its log, a send resumes its conversation after
# its turn exits). Another (an IDE, a remote box) defines the same functions in
# handoffs/bin/hosts/<name>.sh and is picked with JARVIS_HOST=<name> in jarvis.conf; no
# method beyond these is asked of it.
# Every spawn passes the Fable final check in host() first. For an authorized Fable run
# it sets FABLE_LIFT=1, and the spawn adds --settings "$FABLE_SETTINGS" to that one
# claude launch, so the user-level allowlist without Fable (the backstop) lets it through.
# A host that can't pass it leaves the backstop in force: the worker runs on Opus.

agent_cmd() { # $1 = agent: the sh command line a terminal host runs for it
  local v
  case "$1" in ""|*[!a-z0-9_]*) return 1 ;; esac
  eval "v=\${JARVIS_AGENT_$1:-}"
  [ -n "$v" ] && printf '%s\n' "$v"
}

# The configured host, else the terminal this runs in, else headless. A configured host
# that fails is never swapped for another: that could start a worker twice.
host_pick() {
  if [ -n "$JARVIS_HOST" ]; then echo "$JARVIS_HOST"
  elif [ -n "${SUPERSET_WORKSPACE_ID:-}" ]; then echo superset
  elif [ -n "${ULTRON_SESSION_ID:-}" ]; then echo ultron
  elif [ -n "${REX_BLOCK:-}" ]; then echo rex
  elif [ -n "${TMUX:-}" ]; then echo tmux
  else echo headless
  fi
}

need_host() {
  [ -n "$HOST" ] || die "no host: run Jarvis in a Superset terminal, an Ultron session, a Rex tab or inside tmux, or set JARVIS_HOST in $H/jarvis.conf"
}

host_worktree() { # $1 = agent: whether $HOST can start it in a worker worktree (fails closed)
  type "${HOST}_worktree" >/dev/null 2>&1 && "${HOST}_worktree" "$1"
}

# Whether a managed lead may run on $HOST: the built-in hosts, or a custom one declaring it
lead_host_supervised() {
  case "$HOST" in superset|ultron|rex|tmux|headless) return 0 ;; esac
  type "${HOST}_lead_supervised" >/dev/null 2>&1 && "${HOST}_lead_supervised"
}

jl_id() { # $1 = a managed headless lead's logical terminal id: jl-<16 hex>
  case "$1" in jl-????????????????) case "${1#jl-}" in *[!0-9a-f]*) return 1 ;; esac ;; *) return 1 ;; esac
}

# The managed lead's terminal: exactly the id lead-owner.json names, and any jl-… id (only a
# managed headless lead has one). Its read, send and clear go to the lead supervisor over its
# socket (lib/jarvis_core/lead_cli.py's lead-host), never to the host and never to headless:
# with the supervisor gone mid-handover or its generation moved on they fail, and close is
# refused. A stale owner (phase active, its supervisor gone) leaves its terminal to the host:
# a legacy lead's again, as the effective lead and the hooks already have it.
lead_host_is() { # $1 = a terminal id
  case "${1:-}" in "") return 1 ;; jl-*) return 0 ;; esac
  [ -e "$STATE/lead-owner.json" ] || [ -L "$STATE/lead-owner.json" ] || return 1
  if have jq; then [ "$(jq -r '.terminal // empty | strings' "$STATE/lead-owner.json" 2>/dev/null)" = "$1" ] || return 1; fi
  core_py lead-host is "$1" 2>/dev/null
}

lead_host() { # $1 = read | send | clear | close, $2 = the lead's terminal, then the op's arguments
  case "$1" in
    read) core_py lead-host read "$2" "${3:-80}" ;;
    send) shift; core_py lead-host send "$@" ;;
    clear) core_py lead-host send "$2" "$(lead_attr CLEAR)" ;;   # the agent's own clear, typed
    *) echo "$2 is the managed lead's terminal: jarvis doesn't $1 it (jarvis handover replaces the lead in place)" >&2; return 1 ;;
  esac
}

host() { # $1 = op, then its arguments
  local op=$1 h=$HOST
  shift
  case "$op" in read|send|close|clear) if lead_host_is "${1:-}"; then lead_host "$op" "$@"; return; fi ;; esac
  # a headless run is read, sent to and closed on headless, whatever host this runs on now
  case "$op" in read|send|close) hl_is "${1:-}" && h=headless ;; esac
  [ "$h" = headless ] || need_host
  type "${h}_$op" >/dev/null 2>&1 || die "host $h has no $op: define ${h}_$op in $BIN/hosts/$h.sh"
  [ "$op" = spawn ] && fable_final "$@"   # whoever called, the last word before a launch
  "${h}_$op" "$@"
}
