# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
# ---------------------------------------------------------------- read / send / close
# (jarvis merge is the Python core's: lib/jarvis_core/merge.py)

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

cmd_close() { # a worker given up on; a merged one is closed by merge
  local run=${1:-} brief="" b out
  [ -n "$run" ] || die "usage: jarvis close <terminal>"
  run=$(run_resolve "$run") || exit 1
  hl_is "$run" || need_host
  [ "$run" = "$(jarvis_terminal)" ] && die "$run is Jarvis's own terminal"
  # a headless id is closed only when this checkout's helper state is its: no record is made up for it
  if hl_id "$run" && ! hl_is "$run"; then die "$run: no headless run of this checkout (nothing closed)"; fi
  if hl_is "$run" && [ ! -f "$RUNS/$run" ]; then
    run_set "$run" run "$run" brief "$(jq -r '.brief // empty' "$STATE/headless/$run/current.json" 2>/dev/null)" host headless state running
  elif [ ! -f "$RUNS/$run" ]; then
    # a terminal from before the registry: its brief from Running workers or a started: line
    brief=$(running_lines | grep -F "· term $run ·" | grep -o "$H/briefs/[^ ]*\.md" | head -n 1)
    if [ -z "$brief" ]; then
      for b in "$H"/briefs/*.md; do [ "$(brief_terminal "$b")" = "$run" ] && { brief=$b; break; }; done
    fi
    run_set "$run" run "$run" brief "$brief" host "$HOST" state running
  fi
  if out=$(stop_run "$run" closed "jarvis close"); then
    open_drop "term $run "
    echo "$out · dropped it from Running workers"
  else
    echo "$out"; exit 1
  fi
}
