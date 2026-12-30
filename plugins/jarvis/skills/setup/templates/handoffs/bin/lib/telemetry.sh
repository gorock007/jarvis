# shellcheck shell=bash
# Safe before config, ROOT and HOST exist. No work happens while sourcing.
telemetry_run() { # $1 = the helper's verb, [--root <checkout>], then the verb's own arguments
  (
    local root=${ROOTP:-${ROOT:-}} helper home verb=$1
    shift
    if [ "${1:-}" = --root ]; then root=${2:-}; shift 2 || exit 0; fi
    [ -n "$root" ] || exit 0
    command -v python3 >/dev/null 2>&1 || exit 0
    helper=${JARVIS_LIB:-${BASH_SOURCE[0]%/*}}/../jarvis-telemetry.py
    home=${JHOME:-${JARVIS_HOME:-${HOME:-}/.jarvis}}
    python3 -I -B "$helper" "$verb" --root "$root" --home "$home" "$@"
  ) >/dev/null 2>&1 || :
  return 0
}
telemetry_emit() { telemetry_run emit "$@" --hook; }
telemetry_sync_runs() { telemetry_run sync-runs; }

# One telemetry payload, built without jq: pairs <type>:<key> <value>, s = string, n = whole
# number, j = JSON as given. An empty value is left out, and so is a string with a character
# outside the helper's identifier set (a quote, a space, a control byte) or over 256 long:
# nothing a hook was handed reaches the ledger unchecked.
tm_json() {
  local out="" t k v
  while [ $# -ge 2 ]; do
    t=${1%%:*}; k=${1#*:}; v=$2; shift 2
    [ -n "$v" ] || continue
    case "$t" in
      s) case "$v" in *[!A-Za-z0-9_.:@%+/-]*) continue ;; esac; [ ${#v} -le 256 ] || continue; v="\"$v\"" ;;
      n) case "$v" in *[!0-9]*) continue ;; esac ;;
    esac
    out="$out${out:+,}\"$k\":$v"
  done
  printf '{%s}' "$out"
}
tm_tok() { case "$1" in *[!A-Za-z0-9_.:@%+/-]*) ;; *) [ ${#1} -gt 256 ] || printf '%s' "$1" ;; esac; } # $1 if it's an identifier tm_json takes
tm_ms() { perl -MTime::HiRes=time -e 'printf "%d", time() * 1000' 2>/dev/null || printf '%s000' "$(date +%s)"; } # now, in epoch ms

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
