# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
# ---------------------------------------------------------------- read / send
# (jarvis merge and jarvis close are the Python core's: lib/jarvis_core/merge.py, runs.py)

cmd_read() {
  [ -n "${1:-}" ] || die "usage: jarvis read <terminal> [<lines>]"
  local t
  t=$(run_resolve "$1") || exit 1
  host read "$t" "${2:-80}"
}

cmd_send() {
  [ $# -ge 2 ] || die "usage: jarvis send <terminal> <text> | jarvis send <terminal> --keys <k,k>"
  local t=$1 sec=${JARVIS_SEND_CHECK_SEC:-3} before after="" n=0 who st
  t=$(run_resolve "$t") || exit 1
  if [ "$2" = --keys ]; then host send "$t" --keys "${3:-}"; return; fi
  # headless: a resumed invocation, acknowledged once its CLI has started; no screen to redraw
  if hl_is "$t"; then host send "$t" "$2" || exit 1; return 0; fi
  before=$(host read "$t" 40 2>/dev/null)
  host send "$t" "$2" || die "nothing was sent to $t"
  # whom it reached, so a wrong id shows at once
  st=$(run_get "$t" state)
  if [ "$t" = "$(jarvis_terminal)" ]; then who="Jarvis's own terminal"
  elif [ -n "$st" ]; then who="$(run_get "$t" agent) worker, $st · $(run_get "$t" brief)"
  else who="not a worker jarvis spawned"; fi
  # an agent that took the text redraws; a screen that stays exactly as it was got nothing
  if [ -n "$before" ] && [ "$sec" -gt 0 ] 2>/dev/null; then
    while [ "$n" -lt $((sec * 2)) ]; do
      sleep 0.5; after=$(host read "$t" 40 2>/dev/null)
      [ "$after" != "$before" ] && break
      n=$((n + 1))
    done
    [ "$after" != "$before" ] || die "sent to $t ($who), but its screen hasn't changed in $sec s: the text didn't arrive. Look with: jarvis read $t"
  fi
  echo "sent to $t · $who"
}
