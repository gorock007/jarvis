# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.

# tmux: each worker gets a window in Jarvis's tmux session, named after its brief and
# tagged @jarvis, so close never touches a pane Jarvis didn't open. When the agent
# exits, the window stays up with its last screen until merge closes it.
tmux_self() { printf '%s' "${TMUX_PANE:-}"; }

tmux_session() { # the session Jarvis runs in, where workers go
  tmux display-message -p -t "${TMUX_PANE:-$(jarvis_terminal)}" '#{session_id}' 2>/dev/null
}

tmux_spawn() {
  local agent=$1 model=$2 effort=$3 prompt=$4 name=$5 cmd a sess launch id
  shift 5
  cmd=$(worker_cmd "$agent") || { echo "no launch command for agent '$agent': add JARVIS_AGENT_$agent to $H/jarvis.conf" >&2; return 1; }
  sess=$(tmux_session) || { echo "can't find Jarvis's tmux session" >&2; return 1; }
  for a in "$@"; do prompt="$prompt Read this attached file first: $a"; done
  # a script file, not a tmux command string: tmux runs those in the user's shell, and
  # the launch line is written for sh
  mkdir -p "$STATE/launch" || return 1
  launch="$STATE/launch/$name.sh"
  # shellcheck disable=SC2016
  { tmux_launch_script "$agent" "$model" "$cmd" tmux window '${TMUX_PANE:-}' ""
    echo "exec tail -f /dev/null"
  } > "$launch" || return 1
  id=$(tmux new-window -d -P -F '#{pane_id}' -t "$sess:" -n "$name" -c "$ROOT" \
    -e "JARVIS_AGENT=$agent" -e "JARVIS_MODEL=$model" -e "JARVIS_EFFORT=$effort" -e "JARVIS_PROMPT=$prompt" \
    "sh $(tmux_sq "$ROOT/$launch")") || return 1
  tmux set-option -p -t "$id" @jarvis "$name" 2>/dev/null
  echo "$id"
}

# The launch script a terminal host writes for a worker (tmux, Rex, Superset's agy), on stdout;
# tmux and Superset add the line that keeps it up after the agent exits.
# $1 = agent, $2 = model, $3 = the agent's command line, $4 = what runs the script, $5 = what
# the worker is in (window, tab, terminal), $6 = the run id as the script's shell spells it,
# $7 = a line exporting the JARVIS_AGENT variables, empty when the host sets them itself
tmux_launch_script() {
  local agent=$1
  echo "# written by jarvis spawn; $4 runs it in the worker's $5"
  echo "unset CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_CODE_ENTRYPOINT JARVIS_ROLE JARVIS_BRIEF JARVIS_RUN JARVIS_GENERATION"
  echo "cd $(tmux_sq "$ROOT") || exit 1"
  [ -z "$7" ] || printf '%s\n' "$7"
  # a worker's hooks write its events (jarvis hook event) under its brief, signed with its
  # run: the id spawn gets back, which the host also gives the script's environment
  case "$agent" in claude|codex|opencode|agy) [ -n "${SPAWN_BRIEF:-}" ] \
    && echo "export JARVIS_ROLE=worker JARVIS_BRIEF=$(tmux_sq "$SPAWN_BRIEF")" \
    && echo "export JARVIS_RUN=\"$6\"" ;; esac
  tmux_event_lines "$agent"
  tmux_fable_lines "$2"
  tmux_launch_line "$agent"
  printf '%s\n' "$3"
  printf '%s\n' 's=$?; printf "\n[jarvis] %s exited (%s). Its '"$5"' stays open until jarvis merge or close.\n" "$JARVIS_AGENT" "$s"'
  # OpenCode and agy have no session-end event a hook can rely on: their exit is the end
  case "$agent" in opencode|agy) [ -n "${SPAWN_BRIEF:-}" ] && echo "$(tmux_sq "$ROOT/$BIN/jarvis") hook event ended </dev/null" ;; esac
  return 0
}

tmux_sq() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }   # quoted for sh
url_path() { # a file path as a URL's path: % first; # and ? would end it, \ reads as /; tab, CR and LF would break the line the URL sits on
  local p=$1
  p=${p//\%/%25}; p=${p//$'\n'/%0A}   # sed reads lines, so the LF goes here
  printf '%s' "$p" | sed -e 's/ /%20/g' -e 's/#/%23/g' -e 's/?/%3F/g' -e 's/"/%22/g' -e 's/\\/%5C/g' \
    -e "s/$(printf '\t')/%09/g" -e "s/$(printf '\r')/%0D/g"
}

# Turn events for tmux, Rex and Superset agy workers, per run, never in the user's config:
# - codex: a codex() wrapper adds -c hooks (UserPromptSubmit, Stop, PermissionRequest,
#   SessionEnd; Claude's stdin shapes) to the user's own hooks and notify. Codex runs
#   session-flag hooks only under --dangerously-bypass-hook-trust, which
#   JARVIS_AGENT_codex passes; a line without it keeps the screen path.
# - opencode: a plugin, handoffs/.jarvis/launch/opencode-events.js, added through
#   OPENCODE_CONFIG_CONTENT (its plugin list adds to the user's); none if that's set.
# - agy: an agy() wrapper adds --add-dir handoffs/.jarvis/launch/agy, whose
#   .agents/hooks.json agy loads beside the user's own hooks (PreInvocation of a turn's
#   first model call → working, Stop → stop), and --settings trusting the checkout for
#   this session only, so its "Do you trust this folder?" screen never comes up.
# Superset's other agents and Ultron launch their agents themselves: the screen path stays.
# For all four, telemetry's home and this launch's own generation (a new one each time the
# script runs), which its hooks report and tmux_launch_line registers.
tmux_event_lines() { # $1 = agent
  local j e c v d
  [ -n "${SPAWN_BRIEF:-}" ] || return 0
  j=$(tmux_sq "$ROOT/$BIN/jarvis")
  # shellcheck disable=SC2016
  case "$1" in claude|codex|opencode|agy) echo "export JARVIS_HOME=$(tmux_sq "$JHOME") JARVIS_GENERATION=\"\$(date +%s)-\$\$-\${RANDOM:-0}\"" ;; esac
  case "$1" in
    codex)
      printf 'codex() { command codex'
      for e in UserPromptSubmit:working Stop:stop PermissionRequest:permission SessionEnd:ended; do
        c=$(printf '%s hook event %s' "$j" "${e#*:}" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')   # a TOML string
        # built by assignment from single quotes: a {a,b} in a quoted word was brace-expanded on CI's macOS bash
        v='[{hooks=[{type="command",command="'"$c"'",timeout=10}]}]'
        printf ' -c %s' "$(tmux_sq "hooks.${e%%:*}=$v")"
      done
      echo ' "$@"; }' ;;
    opencode)
      if ! { tmux_opencode_plugin > "$STATE/launch/.opencode-events.$$" \
        && mv "$STATE/launch/.opencode-events.$$" "$STATE/launch/opencode-events.js"; }; then
        rm -f "$STATE/launch/.opencode-events.$$"; return 0
      fi
      c=$(printf 'file://%s' "$(url_path "$ROOT/$STATE/launch/opencode-events.js")" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')   # a JSON string
      echo "[ -n \"\${OPENCODE_CONFIG_CONTENT:-}\" ] || export OPENCODE_CONFIG_CONTENT=$(tmux_sq "{\"plugin\":[\"$c\"]}")" ;;
    agy)
      d="$ROOT/$STATE/launch/agy"
      mkdir -p "$d/.agents" || return 0
      if ! { tmux_agy_hooks "$j" > "$d/.agents/.hooks.$$" && mv "$d/.agents/.hooks.$$" "$d/.agents/hooks.json"; }; then
        rm -f "$d/.agents/.hooks.$$"; return 0
      fi
      c=$(printf '%s' "$ROOT" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')   # a JSON string
      v=$(printf '%s' "$ROOTP" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')
      [ "$v" = "$c" ] || c="$c\",\"$v"
      # shellcheck disable=SC2016
      echo "agy() { command agy --add-dir $(tmux_sq "$d") --settings $(tmux_sq "{\"trustedWorkspaces\":[\"$c\"]}") \"\$@\"; }" ;;
  esac
}

# The launch's invocation.start (jarvis hook event launch), right before the CLI starts and
# after the fable check: its hooks' callbacks carry JARVIS_GENERATION, and bind once it's in.
tmux_launch_line() { # $1 = agent
  [ -n "${SPAWN_BRIEF:-}" ] || return 0
  case "$1" in claude|codex|opencode|agy) echo "$(tmux_sq "$ROOT/$BIN/jarvis") hook event launch </dev/null" ;; esac
}

# agy's hooks for a worker: PreInvocation runs before every model call, so only a turn's
# first (invocationNum 0, which protojson may leave out) is working; Stop ends the turn.
# The commands run in the .agents folder, inside the checkout. $1 = jarvis, quoted for sh.
tmux_agy_hooks() {
  local w s
  w=$(printf '%s' "grep -Eq '\"invocationNum\"[[:space:]]*:[[:space:]]*[1-9]' || $1 hook event working </dev/null" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')
  s=$(printf '%s hook event stop' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')
  printf '{"jarvis-events": {\n  "PreInvocation": [{"type": "command", "command": "%s", "timeout": 10}],\n  "Stop": [{"type": "command", "command": "%s", "timeout": 10}]\n}}\n' "$w" "$s"
}

# The OpenCode plugin: the root session's busy → working, busy to idle → stop,
# permission.asked → permission, question.asked → waiting; subagent sessions ignored.
# Each hook gets {session_id} on stdin; stop adds verified (an assistant message completed
# without an error this turn) and the model last seen. A quota or rate error (session.error,
# or a retry's message) goes as limit, classified here: its HTTP status and an allowlisted
# code and kind, never its text.
tmux_opencode_plugin() {
  cat <<'JS'
// written by jarvis spawn: an OpenCode worker's turn events, as jarvis hook event
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
const bin = fileURLToPath(new URL("../../bin/jarvis", import.meta.url));
// Forward selected structured metadata only; the telemetry writer normalizes its units.
const limitInput = (...sources) => {
  const out = {};
  for (const obj of sources) {
    if (!obj || typeof obj !== "object") continue;
    for (const key of ["retry_after", "retryAfter", "retry_after_ms", "resets_at", "reset_at",
      "episode_id", "request_id", "requestID", "requestId", "event_id", "id"]) {
      if (obj[key] != null && out[key] == null) out[key] = obj[key];
    }
    for (const [key, value] of Object.entries(obj.headers || {})) {
      if (key.toLowerCase() === "retry-after" && value != null && out.retry_after == null) out.retry_after = value;
    }
  }
  return out;
};
const CODES = ["RESOURCE_EXHAUSTED", "insufficient_quota", "quota_exceeded", "credits_exhausted", "rate_limit_exceeded", "RATE_LIMITED", "TOO_MANY_REQUESTS"];
const limit = (status, message) => {
  const m = String(message ?? "").toLowerCase();
  let code = CODES.find((c) => m.includes(c.toLowerCase()))
    || (m.includes("too many requests") ? "TOO_MANY_REQUESTS" : m.includes("rate limit") ? "RATE_LIMITED" : "")
    || (status === 429 ? "TOO_MANY_REQUESTS" : "");
  if (!code) return null;
  const kind = /quota|RESOURCE_EXHAUSTED/.test(code) ? "quota" : code === "credits_exhausted" ? "credits" : "rate";
  return status ? { status_code: status, code, kind } : { code, kind };
};
export const JarvisEvents = async () => {
  if (process.env.JARVIS_ROLE !== "worker" || !process.env.JARVIS_BRIEF) return {};
  const child = new Set();
  let busy = false, succeeded = false, model = "", provider = "";
  // One hook call at a time, in order: each starts once the last has exited, so a slow
  // stop can't land after the next working. Never awaited, so OpenCode never waits on
  // it; a call still running after 5 s is left to finish and the next one starts.
  const queue = [];
  let running = false;
  const next = () => {
    const job = queue.shift();
    running = !!job;
    if (!job) return;
    let done = false, timer;
    const finish = () => { if (done) return; done = true; clearTimeout(timer); next(); };
    timer = setTimeout(finish, 5000);
    timer.unref?.();
    try {
      const c = spawn(bin, ["hook", "event", job.kind], { stdio: ["pipe", "ignore", "ignore"] });
      c.on("error", finish);
      c.on("exit", finish);
      c.stdin.on("error", () => {});
      c.stdin.end(JSON.stringify(job.payload));
    } catch { finish(); }
  };
  const send = (kind, payload) => { queue.push({ kind, payload }); if (!running) next(); };
  return {
    event: async ({ event }) => {
      const p = event.properties || {};
      if (event.type === "message.updated") {
        const m = p.info || {};
        if (m.role !== "assistant" || !m.sessionID || child.has(m.sessionID)) return;
        if (m.time?.completed && !m.error) {
          model = m.modelID ? (m.providerID ? `${m.providerID}/${m.modelID}` : String(m.modelID)) : "";
          provider = m.providerID ? String(m.providerID) : "";
          succeeded = true;
        }
        return;
      }
      if (p.info?.parentID && p.info?.id) child.add(p.info.id);
      if (p.sessionID && child.has(p.sessionID)) return;
      const sid = p.sessionID ? { session_id: p.sessionID } : {};
      if (event.type === "session.status") {
        if (p.status?.type === "busy" && !busy) { busy = true; succeeded = false; send("working", sid); }
        else if (p.status?.type === "idle" && busy) {
          busy = false;
          send("stop", { ...sid, verified: succeeded, ...(model ? { model } : {}), ...(provider ? { provider } : {}) });
          succeeded = false;
        } else if (p.status?.type === "retry") {
          succeeded = false;
          const l = limit(Number(p.status?.statusCode) || 0, p.status?.message);
          if (l) send("limit", { ...sid, ...l, limit_input: limitInput(p.status, p, { event_id: event.id }) });
        }
      } else if (event.type === "session.error") {
        succeeded = false;
        const e = p.error || {};
        const l = limit(Number(e.data?.statusCode) || 0, e.data?.message ?? e.message ?? e.name);
        if (l) send("limit", { ...sid, ...l, limit_input: limitInput(e.data, e, p, { event_id: event.id }) });
      } else if (event.type === "permission.asked") send("permission", sid);
      else if (event.type === "question.asked") send("waiting", sid);
    },
  };
};
JS
}

# The final check once more, inside the launch script, for any agent (one may wrap
# claude): the window's environment comes from the tmux server too, and the script can
# be edited before it runs. So: no alias variable may point at Fable, JARVIS_MODEL must
# be the model spawn checked, and only an authorized run gets the allowlist that lifts
# the backstop. $1 = that model.
tmux_fable_lines() {
  local v q
  q=$(printf '%s' "$1" | sed "s/'/'\\\\''/g")   # quoted for sh: ' becomes '\''
  for v in ANTHROPIC_MODEL ANTHROPIC_DEFAULT_OPUS_MODEL ANTHROPIC_DEFAULT_SONNET_MODEL ANTHROPIC_DEFAULT_HAIKU_MODEL \
           ANTHROPIC_SMALL_FAST_MODEL CLAUDE_CODE_SUBAGENT_MODEL; do
    echo "case \"\$(printf '%s' \"\${$v:-}\" | tr '[:upper:]' '[:lower:]')\" in *fable*) unset $v ;; esac"
  done
  echo "if [ \"\$JARVIS_MODEL\" != '$q' ]; then printf '[jarvis] refused: JARVIS_MODEL is not the model spawn checked (%s)\\n' '$q'; exec tail -f /dev/null; fi"
  if [ "${FABLE_LIFT:-0}" = 1 ]; then
    echo "claude() { command claude --settings '$FABLE_SETTINGS' \"\$@\"; }"
  else
    echo "case \"\$(printf '%s' \"\${JARVIS_MODEL%%\\[*}\" | tr '[:upper:]' '[:lower:]')\" in *fable*) printf '[jarvis] refused: fable without authorization\\n'; exec tail -f /dev/null ;; esac"
  fi
}

tmux_run() { tmux new-window -d -t "$(tmux_session):" -n "$1" -c "$ROOT" "$2"; }

tmux_list() { tmux list-panes -a -F '#{pane_id}' 2>/dev/null; }

tmux_read() { # the screen plus scrollback, trailing blank lines dropped, then the last $2
  tmux capture-pane -p -J -t "$1" -S "-$2" 2>/dev/null | sed -e 's/[[:space:]]*$//' \
    | awk '{l[NR] = $0} NF {last = NR} END {for (i = 1; i <= last; i++) print l[i]}' | tail -n "$2"
}

tmux_send() {
  local id=$1 k
  if [ "${2:-}" = --keys ]; then
    keys_of "${3:-}"
    for k in ${KEYS[@]+"${KEYS[@]}"}; do
      case "$k" in
        enter) k=Enter ;; esc|escape) k=Escape ;; tab) k=Tab ;; shift+tab) k=BTab ;; space) k=Space ;;
        up) k=Up ;; down) k=Down ;; left) k=Left ;; right) k=Right ;; backspace) k=BSpace ;;
        ctrl+?) k="C-${k#ctrl+}" ;; alt+*) k="M-${k#alt+}" ;; f[0-9]|f1[0-2]) k=$(printf '%s' "$k" | tr f F) ;;
        ?) tmux send-keys -t "$id" -l -- "$k" || return 1; continue ;;
        # tmux's own names; it would type any other word into the pane as text
        [CMS]-?*|Enter|Escape|Tab|BTab|Space|BSpace|Up|Down|Left|Right|Home|End|PageUp|PageDown|PgUp|PgDn|PPage|NPage|DC|Delete|IC|Insert|F[0-9]|F1[0-2]) ;;
        *) echo "tmux: no key '$k'" >&2; return 1 ;;
      esac
      tmux send-keys -t "$id" "$k" || return 1
    done
    return 0
  fi
  # one line, typed in pieces of at most 256 bytes (send_typed, lib/hosts.sh)
  send_typed "$2" tmux send-keys -t "$id" -l -- || return   # 1 nothing went in, 74 part of it did
  send_entered tmux send-keys -t "$id" Enter
}

tmux_close() {
  [ -n "$(tmux display-message -p -t "$1" '#{@jarvis}' 2>/dev/null)" ] || { echo "$1 is not a window jarvis spawn opened" >&2; return 1; }
  tmux kill-pane -t "$1"
}
