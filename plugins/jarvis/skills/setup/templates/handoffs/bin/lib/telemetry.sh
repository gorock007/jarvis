# shellcheck shell=bash
# Safe before config, ROOT and HOST exist. No work happens while sourcing.
telemetry_emit() {
  (
    local root=${ROOTP:-${ROOT:-}} helper home
    if [ "${1:-}" = --root ]; then root=${2:-}; shift 2 || exit 0; fi
    [ -n "$root" ] || exit 0
    command -v python3 >/dev/null 2>&1 || exit 0
    helper=${JARVIS_LIB:-${BASH_SOURCE[0]%/*}}/../jarvis-telemetry.py
    home=${JHOME:-${JARVIS_HOME:-${HOME:-}/.jarvis}}
    python3 -I -B "$helper" emit --hook --root "$root" --home "$home" "$@"
  ) >/dev/null 2>&1 || :
  return 0
}

telemetry_sync_runs() {
  local caller_status=$?
  (
    local root=${ROOTP:-${ROOT:-}} helper home
    if [ "${1:-}" = --root ]; then root=${2:-}; shift 2 || exit 0; fi
    [ -n "$root" ] || exit 0
    command -v python3 >/dev/null 2>&1 || exit 0
    helper=${JARVIS_LIB:-${BASH_SOURCE[0]%/*}}/../jarvis-telemetry.py
    home=${JHOME:-${JARVIS_HOME:-${HOME:-}/.jarvis}}
    python3 -I -B "$helper" sync-runs --root "$root" --home "$home" "$@"
  ) >/dev/null 2>&1 || :
  return "$caller_status"
}
