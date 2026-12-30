# shellcheck shell=bash
# Shared by the eval/selftest-*.sh child suites, sourced inside each one's brace group
# after `set -u`: here/tpl, a throwaway tmp (removed on exit), the same caller-env
# isolation as eval/selftest.sh, ok/bad/check, the fake `superset`, a poll helper and
# the closing line eval/selftest.sh's suite pool reads ("<suite>: all passed").
here=$(cd "$(dirname "$0")" && pwd)
tpl="$here/../plugins/jarvis/skills/setup/templates"
st_name=$(basename "$0" .sh)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/jev-$st_name.XXXXXX") || exit 1
# Processes a suite starts go in $tmp/groups (pid = its process group); the trap ends them.
trap 'for g in $(cat "$tmp/groups" 2>/dev/null); do kill -9 -- "-$g" "$g" 2>/dev/null; done; chmod -R u+w "$tmp" 2>/dev/null; rm -rf "$tmp"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
exec </dev/null   # a hook run with no input given must not wait on the caller's terminal or pipe
export JEV_LOG_DIR="$tmp/log"
# spawn counts every Claude session on the machine and reads ~/.jarvis: keep the real ones out
export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" CLAUDE_CONFIG_DIR="$tmp/cc" GIT_AUTHOR_NAME=selftest GIT_AUTHOR_EMAIL=selftest@example.invalid GIT_COMMITTER_NAME=selftest GIT_COMMITTER_EMAIL=selftest@example.invalid
# A caller's worker or host env (a worker's JARVIS_ROLE=worker, its terminal's REX_BLOCK,
# TMUX, an outer `jarvis lock`'s lock dir…) would change what bin/jarvis does under test.
unset REX_BLOCK REX_BIN SUPERSET_WORKSPACE_ID SUPERSET_TERMINAL_ID ULTRON_SESSION_ID TMUX TMUX_PANE \
  JARVIS_ROLE JARVIS_BRIEF JARVIS_RUN JARVIS_HOST JARVIS_OWNER JARVIS_OPEN JARVIS_OVERLAP JARVIS_PUSH \
  JARVIS_VERIFY_CONTEXT JARVIS_SPAWN_LEASE JARVIS_SPAWN_RAN JARVIS_HEADLESS_JOB ANTIGRAVITY_AGENT \
  JARVIS_LOCK_DIR JARVIS_LOCKS_HELD JARVIS_LOCK_NOINHERIT \
  CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_CODE_ENTRYPOINT \
  JARVIS_PR_POLL_MIN JARVIS_GH_BIN JARVIS_PR_REPO JARVIS_PR_WARM_SEC JARVIS_PR_COLD_SEC JARVIS_PR_AMBER_MIN JARVIS_PR_IGNORE_AUTHORS
export JARVIS_MODELS_REFRESH_H=0 JARVIS_AGY_QUOTA_REFRESH_MIN=0   # jarvis status lists the real agent CLIs' models, and reads agy's quota, in the background otherwise
export JARVIS_LOAD_WARN=0   # the watcher and status would warn about this machine's real load
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }
# wait_until <seconds> <command…>: poll every 0.1 s until the command holds (0) or time runs out (1)
wait_until() {
  local n=$(($1 * 10))
  shift
  while [ "$n" -gt 0 ]; do "$@" && return 0; sleep 0.1; n=$((n - 1)); done
  "$@"
}
# need <tool…>: a suite whose tools aren't installed says so and passes, as eval/selftest.sh did inline
need() {
  local t
  for t in "$@"; do
    command -v "$t" >/dev/null 2>&1 || { echo "$st_name: skipped ($t not installed)"; echo "$st_name: all passed"; exit 0; }
  done
}
# body_done <its output> <its status>: after a suite's `( … ) | tee <out>`, count the checks that
# failed in it. One that stopped partway (a failed cd, an unbound variable) prints no FAIL for
# the checks it never reached: its status says so, so a body ends on a command that succeeds.
body_done() {
  [ "$2" = 0 ] || stopped "$2" | tee -a "$1"
  fails=$((fails + $(grep -c '^  FAIL' "$1")))
}
stopped() { echo "  FAIL  stopped before its end (exit $1): the checks after the last one above never ran"; }
st_done() { echo; [ "$fails" = 0 ] && echo "$st_name: all passed" || { echo "$st_name: $fails failed"; exit 1; }; }

# The fake `superset` the bin/jarvis suites and spawn overlap drive
fake_superset() {
  [ ! -e "$tmp/fake/superset" ] || return 0
  mkdir -p "$tmp/fake"
  cat > "$tmp/fake/superset" <<'EOT'
#!/bin/bash
echo "superset $*" >> "$FAKE_LOG"
case "$1 $2" in
  "agents create") [ -z "${FAKE_SPAWN_SLEEP:-}" ] || sleep "$FAKE_SPAWN_SLEEP"   # the spawn-overlap race
    [ -z "${FAKE_SPAWN_BG:-}" ] || { sleep 20 </dev/null >/dev/null 2>&1 & echo $! > "$FAKE_SPAWN_BG"; }  # a host's daemon
    n=$(( $(cat "$FAKE_LOG.n" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE_LOG.n"
    printf '{"kind":"terminal","sessionId":"term-%s"}\n' "$n" ;;
  "terminals create") n=$(( $(cat "$FAKE_LOG.n" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE_LOG.n"
    printf '{"terminalId":"term-%s","status":"active"}\n' "$n" ;;
  "terminals close") [ -z "${FAKE_CLOSE_FAIL:-}" ] || { echo "Error: terminal $6 not found" >&2; exit 1; } ;;
  "terminals read") s=${FAKE_SCREEN:-Working… esc to interrupt}; p=   # the last --max-lines N lines, as Superset returns
    [ -z "${FAKE_SCREEN_FILE:-}" ] || [ ! -f "$FAKE_SCREEN_FILE" ] || s=$(cat "$FAKE_SCREEN_FILE")   # a screen sends land on
    for a in "$@"; do [ "$p" != --max-lines ] || { [ "$a" != 80 ] || [ -z "${FAKE_SCREEN_80:-}" ] || s=$FAKE_SCREEN_80   # a screen that moved between reads
      s=$(printf '%s\n' "$s" | tail -n "$a"); }; p=$a; done
    jq -n --arg t "$s" '{text: $t}' ;;
  "terminals send") x=; p=   # answers as the real CLI does: JSON, or the error on stderr and exit 1
    for a in "$@"; do [ "$p" != --text ] || x=$a; case "$a" in --text=*) x=${a#--text=} ;; esac; p=$a; done
    [ -z "${FAKE_SEND_FAIL:-}" ] || [ "$6" = jarvis-t ] || { echo "Error: Terminal session \"$6\" is not active; create it before connecting." >&2; exit 1; }
    [ -z "${FAKE_SEND_FAIL_ONCE:-}" ] || [ -e "$FAKE_SEND_FAIL_ONCE" ] || { : > "$FAKE_SEND_FAIL_ONCE"; echo "Error: Terminal session \"$6\" is not active; create it before connecting." >&2; exit 1; }
    [ -z "${FAKE_SEND_FAIL_RE:-}" ] || ! printf '%s' "$x" | grep -Eq "$FAKE_SEND_FAIL_RE" || { echo "Error: send refused" >&2; exit 1; }   # one text that can't go in
    [ -z "${FAKE_SEND_EMPTY:-}" ] || exit 0   # a busy terminal that answers nothing
    [ -n "${FAKE_SEND_DROP:-}" ] || [ -z "${FAKE_SCREEN_FILE:-}" ] || [ -z "$x" ] || printf '%s\n' "$x" >> "$FAKE_SCREEN_FILE"
    case " $* " in *" --keys "*) printf '{"terminalId":"%s","keys":1}\n' "$6" ;;
      *) printf '{"terminalId":"%s","submitted":%s}\n' "$6" "$([ -n "${FAKE_SEND_UNSUBMITTED:-}" ] && echo false || echo true)" ;; esac ;;
  "terminals list") printf '{"sessions":[%s]}\n' "$(printf '%s' "${FAKE_OPEN:-}" | sed -E 's/([^ ]+)/{"terminalId":"\1","exited":false,"title":"shell-\1"}/g; s/ /,/g')" ;;
esac
EOT
  chmod +x "$tmp/fake/superset"
  # Make env-bash shebangs (including jarvis) use this suite's interpreter too.
  ln -s "$BASH" "$tmp/fake/bash"
}

# sb_env: the env eval/selftest.sh's bin/jarvis block gave the cases split out of it — the
# fake superset first on PATH, Jarvis on terminal jarvis-t, the band at 55% (amber), J, and
# the helpers they share. Each case cds into a throwaway checkout of its own.
# shellcheck disable=SC2034 # J is read by the suites that source this
sb_env() {
  local now
  fake_superset
  export PATH="$tmp/fake:$PATH" FAKE_LOG="$tmp/fake.log" SUPERSET_WORKSPACE_ID=ws SUPERSET_TERMINAL_ID=jarvis-t JARVIS_SEND_RETRY_SEC=0
  export JARVIS_WAKE_VERIFY_SEC=0 CODEX_HOME="$tmp/codex"
  unset TYPESAFE_API_KEY
  J=handoffs/bin/jarvis
  mkdir -p "$JARVIS_HOME"; now=$(date +%s)
  echo "{\"five_hour\":{\"used_percentage\":55,\"resets_at\":$((now + 3600))},\"ts\":$now}" > "$JARVIS_HOME/usage.json"
}
mk() { printf '# %s\nworker: %s\nmodel: %s\neffort: %s\nstarted: <x> · terminal: <x>\n\n## Goal\nx\n' "$1" "$2" "$3" "$4" > "handoffs/briefs/$1.md"; }
wl() { tail -n 1 handoffs/.jarvis/watch.log | awk -F'\t' '{print $2 " " $3 " " $4}'; } # the last wake: how, reasons, events
