# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.

# Local web chat UI (jarvis-ui.py): background lifecycle under $STATE/ui.{pid,url,log}
# with 0600 permissions (ui.url holds the secret auth token), PID+start-time verification
# via lib/runs.sh's lstart_of/same_proc, and fail-open Rex browser pane opening.

UI_PID=""
UI_START=""

ui_running() { # sets UI_PID and UI_START if $STATE/ui.pid names a live verified process
  local line p s
  UI_PID=""
  UI_START=""
  [ -f "$STATE/ui.pid" ] || return 1
  line=$(cat "$STATE/ui.pid" 2>/dev/null) || return 1
  s=${line#* }
  [ "$s" != "$line" ] || s=""
  p=${line%% *}
  case "$p" in ""|*[!0-9]*) return 1 ;; esac
  [ -n "$s" ] || return 1
  same_proc "$p" "$s" || return 1
  UI_PID=$p
  UI_START=$s
  return 0
}

ui_port_from_url() { # $1 = url -> prints port digits only (never echoes the secret token)
  local u=${1:-}
  case "$u" in
    http://127.0.0.1:*)
      u=${u#http://127.0.0.1:}
      u=${u%%/*}
      case "$u" in ""|*[!0-9]*) return 1 ;; esac
      printf '%s' "$u"
      return 0 ;;
    *) return 1 ;;
  esac
}

ui_open_in_rex() { # $1 = url; non-fatal warning on failure
  local url=$1 out="" rc=0
  if [ -n "${JARVIS_REX_BIN:-}" ]; then
    out=$("$JARVIS_REX_BIN" "do" leaf_browser "url=$url" 2>&1) || rc=$?
  elif type rex_cli >/dev/null 2>&1; then
    out=$(rex_cli "do" leaf_browser "url=$url" 2>&1) || rc=$?
  else
    out=$(rex "do" leaf_browser "url=$url" 2>&1) || rc=$?
  fi
  if [ "$rc" != 0 ]; then
    echo "jarvis ui: warning: failed to open in Rex (${out:-exit $rc})" >&2
    return 1
  fi
  return 0
}

ui_start_bg() { # $1 = no_open (0 or 1, default 0)
  local no_open=${1:-0} pid="" start="" url="" port="" n=0
  if ui_running; then
    echo "jarvis ui: already running (pid $UI_PID)"
    if [ "$HOST" = rex ] && [ "$no_open" = 0 ] && [ -r "$STATE/ui.url" ]; then
      url=$(cat "$STATE/ui.url" 2>/dev/null)
      [ -n "$url" ] && { ui_open_in_rex "$url" || true; }
    fi
    return 0
  fi

  have python3 || { echo "jarvis ui: python3 not found" >&2; return 1; }
  [ -f "$ROOT/$BIN/jarvis-ui.py" ] || { echo "jarvis ui: $BIN/jarvis-ui.py not found" >&2; return 1; }

  (
    umask 077
    mkdir -p "$STATE" && rm -f "$STATE/ui.pid" "$STATE/ui.url" "$STATE/ui.log"
  ) || {
    echo "jarvis ui: can't prepare $STATE" >&2
    return 1
  }

  set -- --repo "$ROOT" --jarvis-bin "$ROOT/$BIN/jarvis"
  [ -z "${JARVIS_REX_BIN:-}" ] || set -- "$@" --rex-bin "$JARVIS_REX_BIN"
  # Detach into a fresh OS session (setsid, closed FDs, 0600 no-symlink ui.log)
  # so jarvis-ui.py survives parent exit, SIGHUP, and Ctrl-C.
  pid=$(python3 -I -B -c '
import os, subprocess, sys
log_path = sys.argv[1]
cmd = [sys.executable, "-I", "-B"] + sys.argv[2:]
os.umask(0o077)
flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
fd = os.open(log_path, flags, 0o600)
try:
    os.fchmod(fd, 0o600)
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=fd,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        close_fds=True,
    )
finally:
    os.close(fd)
print(proc.pid)
' "$STATE/ui.log" "$ROOT/$BIN/jarvis-ui.py" "$@") || {
    echo "jarvis ui: failed to start (see $STATE/ui.log)" >&2
    return 1
  }
  case "$pid" in
    ""|*[!0-9]*)
      echo "jarvis ui: failed to start (see $STATE/ui.log)" >&2
      return 1 ;;
  esac

  start=$(lstart_of "$pid")
  if [ -z "$start" ]; then
    echo "jarvis ui: failed to start (see $STATE/ui.log)" >&2
    return 1
  fi

  if ! ( umask 077; printf '%s %s\n' "$pid" "$start" > "$STATE/ui.pid" && chmod 600 "$STATE/ui.pid" ); then
    if same_proc "$pid" "$start"; then kill -TERM "$pid" 2>/dev/null || true; fi
    echo "jarvis ui: can't write $STATE/ui.pid" >&2
    return 1
  fi

  while [ "$n" -lt 40 ]; do
    url=$(sed -n 's/^jarvis-ui:[[:space:]]*\(http:\/\/127\.0\.0\.1:[0-9][0-9]*[^[:space:]]*\).*$/\1/p' "$STATE/ui.log" 2>/dev/null | head -n 1)
    [ -n "$url" ] && break
    same_proc "$pid" "$start" || break
    sleep 0.1
    n=$((n + 1))
  done

  if [ -z "$url" ]; then
    if same_proc "$pid" "$start"; then
      kill -TERM "$pid" 2>/dev/null || true
      echo "jarvis ui: timed out waiting for server URL (see $STATE/ui.log)" >&2
    else
      echo "jarvis ui: exited before binding (see $STATE/ui.log)" >&2
    fi
    rm -f "$STATE/ui.pid" "$STATE/ui.url"
    return 1
  fi

  if ! ( umask 077; printf '%s\n' "$url" > "$STATE/ui.url" && chmod 600 "$STATE/ui.url" ); then
    if same_proc "$pid" "$start"; then kill -TERM "$pid" 2>/dev/null || true; fi
    rm -f "$STATE/ui.pid" "$STATE/ui.url"
    echo "jarvis ui: can't write $STATE/ui.url" >&2
    return 1
  fi

  port=$(ui_port_from_url "$url" 2>/dev/null || true)
  if [ "$HOST" = rex ] && [ "$no_open" = 0 ]; then
    if ui_open_in_rex "$url"; then
      echo "jarvis ui: started (pid $pid, http://127.0.0.1:${port:-?}) — opened in Rex"
    else
      echo "jarvis ui: started (pid $pid, http://127.0.0.1:${port:-?})"
    fi
  else
    echo "jarvis ui: started (pid $pid, http://127.0.0.1:${port:-?})"
  fi
  return 0
}

ui_stop() {
  local n=0
  if ui_running; then
    kill -TERM "$UI_PID" 2>/dev/null || true
    while [ "$n" -lt 30 ]; do
      same_proc "$UI_PID" "$UI_START" || break
      sleep 0.1
      n=$((n + 1))
    done
    if same_proc "$UI_PID" "$UI_START"; then
      echo "jarvis ui: pid $UI_PID did not exit within 3s" >&2
      return 1
    fi
    rm -f "$STATE/ui.pid" "$STATE/ui.url"
    echo "jarvis ui: stopped"
    return 0
  fi
  rm -f "$STATE/ui.pid" "$STATE/ui.url"
  echo "jarvis ui: not running"
  return 0
}

ui_status() {
  local url="" port=""
  if ui_running; then
    [ -r "$STATE/ui.url" ] && url=$(cat "$STATE/ui.url" 2>/dev/null)
    port=$(ui_port_from_url "$url" 2>/dev/null || true)
    if [ -n "$port" ]; then
      echo "jarvis ui: running (pid $UI_PID, port $port)"
    else
      echo "jarvis ui: running (pid $UI_PID)"
    fi
    return 0
  fi
  echo "jarvis ui: not running"
  return 0
}

ui_open() {
  local url="" port=""
  if ui_running && [ -r "$STATE/ui.url" ]; then
    url=$(cat "$STATE/ui.url" 2>/dev/null)
    if [ -n "$url" ]; then
      if [ "$HOST" = rex ]; then
        ui_open_in_rex "$url" || true
        return 0
      fi
      port=$(ui_port_from_url "$url" 2>/dev/null || true)
      echo "jarvis ui: running on http://127.0.0.1:${port:-?} (open the authenticated URL in $STATE/ui.url)"
      return 0
    fi
  fi
  ui_start_bg 0
}

ui_maybe_start_for_lead() {
  case "${JARVIS_UI:-auto}" in
    1) ;;
    auto) [ "$HOST" = rex ] || return 0 ;;
    *) return 0 ;;
  esac
  ui_start_bg 0 || true
}

cmd_ui() {
  local no_open=0 arg
  case "${1:-}" in
    --start)
      shift
      for arg in "$@"; do
        case "$arg" in
          --no-open) no_open=1 ;;
          *) die "usage: jarvis ui [--start [--no-open] | --stop | --status | --open | <jarvis-ui.py args...>]" ;;
        esac
      done
      ui_start_bg "$no_open"
      return $? ;;
    --stop)
      [ $# -eq 1 ] || die "usage: jarvis ui --stop"
      ui_stop
      return $? ;;
    --status)
      [ $# -eq 1 ] || die "usage: jarvis ui --status"
      ui_status
      return $? ;;
    --open)
      [ $# -eq 1 ] || die "usage: jarvis ui --open"
      ui_open
      return $? ;;
    *)
      have python3 || die "no python3 on PATH: jarvis ui needs python3 3.9 or newer"
      [ -f "$ROOT/$BIN/jarvis-ui.py" ] || die "$BIN/jarvis-ui.py not found — re-run jarvis:setup"
      if [ -n "${JARVIS_REX_BIN:-}" ]; then
        exec python3 -I -B "$ROOT/$BIN/jarvis-ui.py" --repo "$ROOT" --jarvis-bin "$ROOT/$BIN/jarvis" --rex-bin "$JARVIS_REX_BIN" "$@"
      fi
      exec python3 -I -B "$ROOT/$BIN/jarvis-ui.py" --repo "$ROOT" --jarvis-bin "$ROOT/$BIN/jarvis" "$@" ;;
  esac
}
