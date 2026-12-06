# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
LIMIT_RE="(usage|rate|session|weekly|daily|hourly|5-hour) limit (was |has been )?(reached|exceeded|hit)|(hit|reached|exceeded) (your|the) [a-z0-9 -]*limit|limit reached|quota (was |has been )?(exceeded|exhausted)|out of credits|too many requests"
# A worker sitting at a trust or approval prompt does nothing until someone answers it.
PROMPT_RE="trust (this|the files in this) folder|do you trust|is this a project you created or one you trust|allow codex to work in this folder|press enter to confirm|would you like to (run|make|apply)|do you want to (proceed|make this edit|create|overwrite|run|allow)|allow (this|once)|\\(y/n\\)|\\[y/n\\]"

# ---------------------------------------------------------------- watch

WATCH_READ_LINES=15   # the last rows watch_tick reads for every worker; detection works from these alone

jarvis_idle_min() { # minutes since the Jarvis transcript last changed; empty if unknown
  local tp t k
  # a non-Claude Jarvis: since its last stop (or the watcher's clear), from its hooks'
  # stamp; mid-turn is 0; unknown (no stamp, an interrupt, a clear not yet confirmed, a
  # stamp from the future) is empty, and nothing clears it
  if ! lead_is_claude; then
    [ -f "$STATE/lead.stamp" ] && read -r t k < "$STATE/lead.stamp" || return
    case "$t" in ""|*[!0-9]*) return ;; esac
    [ "$t" -le "$(now)" ] || return
    case "$k" in working) echo 0 ;; stop|cleared) echo $(( ($(now) - t) / 60 )) ;; esac
    return
  fi
  have jq || return
  tp=$(jq -r '.transcript_path // empty' "$STATE/session.json" 2>/dev/null)
  [ -n "$tp" ] && [ -f "$tp" ] || return
  echo $(( ($(now) - $(mtime "$tp")) / 60 ))
}

# A wake that reached Jarvis: the send went through and, as `jarvis send` checks, its screen
# then changed within JARVIS_WAKE_VERIFY_SEC (an agent that took the text redraws). A screen
# that can't be read (or a headless run) has only the send's status; 0 disables the check.
# Not delivered: 1, logged once as wake-failed, and never typed again in this call.
send_jarvis() { # $1 = text
  local t before="" after="" n=0 sec=$JARVIS_WAKE_VERIFY_SEC
  t=$(jarvis_terminal)
  case "$sec" in ""|*[!0-9]*) sec=0 ;; esac
  hl_is "$t" && sec=0
  [ "$sec" = 0 ] || before=$(host read "$t" 40 2>/dev/null)
  host send "$t" "$1" >/dev/null 2>&1 || { watch_log wake-failed send; return 1; }
  [ -n "$before" ] || return 0
  while [ "$n" -lt $((sec * 2)) ]; do
    sleep 0.5; after=$(host read "$t" 40 2>/dev/null)
    [ -n "$after" ] && [ "$after" != "$before" ] && return 0
    n=$((n + 1))
  done
  watch_log wake-failed unchanged
  echo "$(date +%H:%M) sent to Jarvis ($t), but its screen hasn't changed in ${sec}s: the wake didn't arrive"
  return 1
}

# A non-Claude Jarvis's quota error, which the band (Claude's) can't see: each tick reads
# its screen for its row's SCREEN_RE (colour codes stripped, case-blind; a line with a
# backtick is someone quoting it, not the error), and while it is limited the watcher
# says so loudly here, and in watch.log, once an hour. A screen-raised limit lifts when a
# read of the screen comes back without it (an empty or failed read proves nothing); a
# hook-raised one when its hooks report a clean turn. After a lift, the same error again
# is a new limit, and rings again.
watch_lead() { # $1 = Jarvis's terminal
  local scr line t esc
  esc=$(printf '\033')
  scr=$(host read "$1" "$WATCH_READ_LINES" 2>/dev/null | sed -e "s#$esc\\[[0-9;?]*[ -/]*[@-~]##g" -e 's/[[:space:]]*$//')
  line=$(printf '%s\n' "$scr" | grep -Ei "$(lead_attr SCREEN_RE)" | grep -v '`' | tail -n 1)
  if [ -n "$line" ]; then
    lead_limit_set screen "$line"
  elif [ -n "$scr" ] && [ "$(rec_get "$STATE/lead-limit" source)" = screen ]; then
    lead_limit_clear
    echo "$(date +%H:%M) Jarvis's screen no longer shows the quota error"
  fi
  [ -f "$STATE/lead-limit" ] || return 0
  t=$(mtime "$STATE/lead-limit.told")
  [ "$t" -ge "$(mtime "$STATE/lead-limit")" ] && [ $(( $(now) - t )) -lt 3600 ] && return 0
  touch "$STATE/lead-limit.told"
  printf '\a'
  echo "!!!!! $(date +%H:%M) JARVIS IS LIMITED: $(lead_agent)/$(lead_model): its $(rec_get "$STATE/lead-limit" source) showed $(rec_get "$STATE/lead-limit" text); $(lead_attr ADVICE) (in $H/jarvis.conf). !!!!!"
  watch_log jarvis-limit "$(rec_get "$STATE/lead-limit" source)"
}

# A non-Claude Jarvis's wake, when the batch is due: the fresh prompt still owed after a
# clear, else a clear first when it's been idle long enough (lead_reset), else the plain
# wake. 0 = the batch went out; 1 = it stays for a later tick (a send failed).
watch_lead_wake() { # $1 = idle minutes, $2 = events, $3 = kinds
  if [ "$(lead_get prompt)" = pending ]; then
    send_jarvis "$(lead_fresh_prompt "" "$2")" || { echo "$(date +%H:%M) still couldn't wake Jarvis after its clear; the events wait"; return 1; }
    lead_put prompt ""; watch_log woke "$3"
    echo "$(date +%H:%M) woke Jarvis after its clear:$2"
    return 0
  fi
  if lead_clearable "$1"; then
    lead_reset "$1" "$2" "$3"
    case $? in 0) return 0 ;; 1) return 1 ;; esac
  fi
  send_jarvis "[jarvis watch]$2" || { echo "$(date +%H:%M) couldn't reach Jarvis; the events wait for the next tick"; return 1; }
  watch_log woke "$3"
  echo "$(date +%H:%M) woke Jarvis:$2"
}

watch_running() { # a `jarvis watch` loop for this checkout is alive
  local p
  # one watch --start began on headless: its job, by PID and start time (watch.owner.json)
  have jq && [ -f "$STATE/watch.owner.json" ] && p=$(jq -r '.pid // empty' "$STATE/watch.owner.json" 2>/dev/null) \
    && [ -n "$p" ] && same_proc "$p" "$(jq -r '.start // empty' "$STATE/watch.owner.json" 2>/dev/null)" && return 0
  p=$(cat "$STATE/watch.pid" 2>/dev/null) && [ -n "$p" ] \
    && ps -p "$p" -o command= 2>/dev/null | grep -q "jarvis watch"
}

# One "<UTC time>\t<woke|cleared|nojarvis|auto>\t<reasons>\t<n events>" line per wake/action in
# watch.log; reasons are the sorted kinds from the tick's events (`jarvis usage` counts them).
watch_log() { # $1 = woke | cleared | nojarvis | auto, $2 = kinds, one per event/action
  local k
  k=$(printf '%s\n' $2 | sort -u | paste -sd, -)
  mkdir -p "$STATE" && printf '%s\t%s\t%s\t%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$k" "$(echo $2 | wc -w | tr -d ' ')" >> "$STATE/watch.log"
}

fastpath_on() { case " $JARVIS_FASTPATH " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

# Return kind<TAB>key<TAB>path only for a fully recognized, allowlisted prompt.
# Python supplies realpath (including missing files below symlinked parents). Missing
# Python, malformed scope, truncated headers and unknown UI shapes all fail closed.
watch_prompt_action() { # $1 run, $2 screen
  local agent brief screen=$2
  agent=$(run_get "$1" agent); brief=$(run_get "$1" brief)
  [ "$(run_get "$1" state)" = running ] && [ -f "$brief" ] && have python3 || return 1
  case "$agent" in codex) fastpath_on trust ;; claude) fastpath_on edit ;; *) return 1 ;; esac || return 1
  # detection saw watch_tick's WATCH_READ_LINES rows; the edit attempt alone re-reads 80, for
  # the header above a full diff. A failed read is an empty screen, which fails closed. The
  # re-read must end with the very rows detection saw (the dedupe key comes from them): if the
  # screen moved between the reads, fail closed and let the prompt path wake Jarvis once.
  if [ "$agent" = claude ]; then
    screen=$(host read "$1" 80 2>/dev/null | sed -e 's/[[:space:]]*$//')
    [ -n "$2" ] && [ "$(printf '%s\n' "$screen" | tail -n "$(printf '%s\n' "$2" | wc -l | tr -d ' ')")" = "$2" ] || return 1
  fi
  python3 -I - "$ROOTP" "$brief" "$agent" "$(run_get "$1" spawned)" "$screen" <<'PY'
import os, re, sys
from pathlib import Path

root, brief, agent, spawned, screen = sys.argv[1:]
def deny():
    sys.exit(1)

# Do not interpret terminal escape/control sequences as a path or an approval.
if any(ord(c) < 32 and c not in "\n\t" for c in screen):
    deny()
raw_lines = [s.rstrip() for s in screen.splitlines()]
# Both layouts below are copied from live screens (Claude Code 2.1.311, Codex
# 0.157.1; eval/terminals/41-48). Any other shape, wording or width fails closed.
if agent == "codex":
    # The trust prompt is a full screen of its own: blank rows, then exactly
    #   Folder access / <checkout path, maybe wrapped> / blank / the paragraph /
    #   blank / › 1. Trust and continue / 2. Quit / blank / enter continue · esc quit
    rows = raw_lines
    while rows and not rows[0]:
        rows = rows[1:]
    gaps = [i for i, s in enumerate(rows) if not s]
    if len(gaps) != 3 or rows[0] != "  Folder access" or gaps[0] < 2:
        deny()
    folder, para, menu, foot = rows[1:gaps[0]], rows[gaps[0] + 1:gaps[1]], rows[gaps[1] + 1:gaps[2]], rows[gaps[2] + 1:]
    text = "Trust this folder? Codex can read, edit, and run files here, subject to your permission settings. " \
        "Folder settings can run code automatically, even without a model request. " \
        "Continue only if you trust these files. Your trust decision will be saved."
    if any(not s.startswith("  ") or s[2:3] == " " for s in folder + para) or " ".join(s[2:] for s in para) != text \
            or menu != ["› 1. Trust and continue", "  2. Quit"] or foot != ["  enter continue · esc quit"]:
        deny()
    # A wrapped path is split mid-word, so its rows join with nothing between them.
    shown = "".join(s[2:] for s in folder)
    try:
        if not os.path.isabs(shown) or not os.path.samefile(shown, root):
            deny()
    except OSError:
        deny()
    # Trust highlighted: Enter confirms it. A digit only moves the highlight in
    # this menu, so with Quit highlighted nothing is sent (the menu check above).
    print("trust\tenter\ttrust")
    sys.exit(0)

# Claude's edit dialog ends the screen, nothing in a box or gutter:
#   ⏺ Update|Write(<path>)        the tool header, if it hasn't scrolled off
#   ──────────                    full-width rule
#    Edit file | Create file | Overwrite file
#    <path>                       one row; a long one is shortened to …<tail>
#   ╌╌╌╌╌╌╌╌╌╌                    then diff rows, then ╌╌╌╌╌╌╌╌╌╌ again
#    Do you want to make this edit to <name>? | create <name>? | overwrite <name>?
#    ❯ 1. Yes / 2. Yes, and switch to accept edits (…) / 3. No / blank / footer
# The path comes only from the row under the title. Diff rows are untrusted text,
# but each starts with its line number or, wrapped, with 3+ spaces, so none can
# pass for a rule or title row (column 0 or 1).
kinds = {"Edit file": ("Update", r"make this edit to"), "Create file": ("Write", r"create"),
         "Overwrite file": ("Write", r"overwrite")}
tail = raw_lines
while tail and not tail[-1]:
    tail = tail[:-1]
if len(tail) < 12 or tail[-1] != " Esc to cancel · Tab to amend" or tail[-2] != "":
    deny()
end = len(tail) - 2
opts = [i for i in range(end) if tail[i].startswith(" ❯ 1. ")]
if len(opts) != 1 or tail[end - 1] != "   3. No":
    deny()
idx = opts[0] - 1   # the question, and the only prompt-like row on the screen
if any(re.search(r"(?i)would you like|do you want|bash command|allow once", s) for i, s in enumerate(tail) if i != idx):
    deny()
option2 = " ".join(s.strip() for s in tail[opts[0] + 1:end - 1])
if tail[opts[0]] != " ❯ 1. Yes" or not tail[opts[0] + 1].startswith("   2. ") \
        or any(not s.startswith("      ") for s in tail[opts[0] + 2:end - 1]) \
        or option2 != "2. Yes, and switch to accept edits (auto-approve file edits and common file commands) for this session (shift+tab)":
    deny()
low = idx - 1
if low < 5 or not re.fullmatch(r"╌{20,}", tail[low]):
    deny()
high = low - 1
while high >= 0 and re.match(r" {0,6}\d+(?: |$)| {3,}\S", tail[high]):
    # A row that echoes a tool header or dialog title is not trusted as plain diff.
    if re.search(r"⏺|(?:Edit|Create|Overwrite) file", tail[high]):
        deny()
    high -= 1
if high < 3 or tail[high] != tail[low] or len(tail[high - 3]) != len(tail[low]) \
        or not re.fullmatch(r"─+", tail[high - 3]) or high == low - 1:
    deny()
title, path = tail[high - 2][1:], tail[high - 1][1:]
if tail[high - 2][:1] != " " or tail[high - 1][:1] != " " or title not in kinds:
    deny()
tool, ask = kinds[title]
prompt = re.fullmatch(r" Do you want to " + ask + r" ([^/?]+)\?", tail[idx])
if not prompt or not path or path != path.strip() or os.path.basename(path) != prompt[1]:
    deny()
# Above the dialog: no rule or title row (dialog chrome there means this
# "dialog" sits inside another one), and the nearest line, if any is visible, is
# the matching tool header, not itself under another pending edit header.
if any(re.fullmatch(r"─{20,}|╌{20,}| (?:Edit|Create|Overwrite) file", s) for s in tail[:high - 3]):
    deny()
above = [s.strip() for s in tail[:high - 3] if s.strip()]
if above:
    head = re.fullmatch(r"⏺ (Update|Write)\(([^()]+)\)", above[-1])
    if not head or head[1] != tool or head[2] != path or (len(above) > 1 and re.match(r"⏺ (?:Update|Write)\(", above[-2])):
        deny()

def resolve(p):
    if not re.fullmatch(r"[A-Za-z0-9_./@+ -]+", p) or ".." in p.split("/"):
        deny()
    lexical = os.path.abspath(os.path.join(root, p))
    try:
        real = str(Path(lexical).resolve())
        # Even an intermediate symlink outside followed by one back inside is
        # outside this allowlist. Check each prefix, including missing parents.
        prefix = lexical
        while prefix != root and os.path.commonpath([root, prefix]) == root:
            if os.path.commonpath([root, str(Path(prefix).resolve())]) != root:
                deny()
            prefix = os.path.dirname(prefix)
    except (OSError, RuntimeError):
        deny()
    if any(os.path.commonpath([root, x]) != root for x in (lexical, real)):
        deny()
    return lexical, real

lexical, real = resolve(path)
try:
    content = Path(brief).read_text()
    scopes = re.findall(r"(?ms)^## Scope\s*\n(.*?)(?=^## |\Z)", content)
    if len(scopes) != 1:
        deny()
    def entries(label):
        rows = re.findall(r"(?m)^- " + label + r":(.*)$", scopes[0])
        if len(rows) > 1 or (label == "May touch" and not rows):
            deny()
        if not rows or rows[0].strip().lower() in ("", "none"):
            return []
        result = []
        for entry in rows[0].split(","):
            entry = entry.strip()
            spans = re.findall(r"`([^`]*)`", entry)
            if re.fullmatch(r"`[^`]*`", entry):
                entry = spans[0]
            elif len(spans) == 1 and entry.count("`") == 2:
                # Prose around one backticked path ("root `handoffs/`", "new files in `x/`").
                # As an exclusion it names the whole path, which only widens it; as a
                # grant the prose may narrow it, so the entry grants nothing.
                if label == "May touch":
                    continue
                entry = spans[0]
            elif "`" in entry or re.search(r"\s", entry):
                deny()
            a, b = resolve(entry)
            result.append((a, b, entry.endswith("/") or os.path.isdir(a)))
        return result
    allow, block = entries("May touch"), entries("Must not touch")
    def matches(entry, folded=False):
        a, b, directory = entry
        xs, ys = (lexical, real), (a, b)
        if folded:
            xs, ys = [x.casefold() for x in xs], [y.casefold() for y in ys]
        return any(x == y or (directory and x.startswith(y.rstrip("/") + "/"))
                   for x in xs for y in ys)
    def same(entry):  # the file, or a folder above it, is an existing exclusion
        a, b, directory = entry
        p = real
        while os.path.commonpath([root, p]) == root:
            if os.path.exists(p) and os.path.exists(b) and os.path.samefile(p, b):
                return True
            if not directory or p == root:
                return False
            p = os.path.dirname(p)
        return False
    # Be conservative on every filesystem: case variants of an exclusion stay
    # excluded, and an allow entry with different casing never grants access.
    if (not any(map(matches, allow)) or any(matches(e, True) for e in block)
            or any(map(same, block)) or any(matches(e, True) and not matches(e) for e in allow)):
        deny()
    for candidate in (lexical, real):
        rel = os.path.relpath(candidate, root)
        parts = rel.lower().split("/")
        name = parts[-1]
        if any(p in (".claude", ".git") for p in parts) or name.startswith(("settings", ".env")) or name.endswith((".pem", ".key")) or name == "jarvis.conf":
            deny()
        if parts[0] == "handoffs":
            # Only an identifiable handoff from this run, explicitly listed as a
            # file, can bypass the root handoffs exclusion. New/unknown ones wake.
            if len(parts) != 2 or not name.endswith(".md") or not any(a == lexical and not d for a, b, d in allow):
                deny()
            handoff = Path(candidate)
            owners = re.findall(r"(?m)^brief:\s*(\S+)\s*$", handoff.read_text())
            if owners != [brief] or handoff.stat().st_mtime < int(spawned):
                deny()
    print("edit\tenter\t" + os.path.relpath(lexical, root))
except (OSError, ValueError):
    deny()
PY
}

watch_auto_prompt() { # $1 run, $2 screen, $3 event | screen (what raised it); send first, record only successful actions
  local action kind keys path
  action=$(watch_prompt_action "$1" "$2") || return 1
  IFS="$TAB" read -r kind keys path <<EOF
$action
EOF
  host send "$1" --keys "$keys" >/dev/null 2>&1 || return 1
  watch_log source "$kind:${3:-screen}"
  watch_log auto "$kind"
  audit "auto-$kind" "$1" "$(run_get "$1" brief)" "path=$path key=$keys" sent
}

# The batch the watcher holds before waking Jarvis: "opened: <epoch>" (when its first
# event arrived), "kinds: ...", "events: ..." and "nojarvis: 1" once that's logged.
# For an external Jarvis (headless) the batch stays until the lead acknowledges it:
# "told: <token>" once its delivery-needed line was logged. The merge of a tick's events
# and `watch --ack` share watch.pending.lock.
PENDING="$STATE/watch.pending"

pending_get() { # $1 = key
  [ -f "$PENDING" ] || return 0
  awk -v k="$1" 'index($0, k ": ") == 1 {print substr($0, length(k) + 3); exit}' "$PENDING"
}

pending_put() { # $1 = opened, $2 = kinds, $3 = events, $4 = nojarvis, $5 = told; written to a temp file, then moved
  local tmp
  mkdir -p "$STATE" && tmp=$(mktemp "$STATE/.pending.XXXXXX") || return 1
  printf 'opened: %s\nkinds: %s\nevents: %s\nnojarvis: %s\ntold: %s\n' "$1" "$2" "$(printf '%s' "$3" | tr '\n' ' ')" "$4" "${5:-}" > "$tmp" \
    && mv "$tmp" "$PENDING"
}

pending_token() { # the batch as it stands: its revision, which `watch --ack` must name
  printf '%s|%s' "$(pending_get opened)" "$(pending_get events)" | cksum | awk '{print $1}'
}

pending_lock() { # short: a tick's merge or an ack
  local i=0
  mkdir -p "$STATE" || return 1
  until mkdir "$STATE/watch.pending.lock" 2>/dev/null; do
    i=$((i + 1))
    if [ $i -ge 50 ]; then
      [ $(( $(now) - $(mtime "$STATE/watch.pending.lock") )) -ge 30 ] && rmdir "$STATE/watch.pending.lock" 2>/dev/null && continue
      return 1
    fi
    sleep 0.1
  done
}
pending_unlock() { rmdir "$STATE/watch.pending.lock" 2>/dev/null; return 0; }

watch_pending_ack() { # $1 = the token jarvis status showed: clears exactly that batch, never a newer one
  local tok=${1:-} cur
  [ -n "$tok" ] || die "usage: jarvis watch --ack <token> (jarvis status shows it beside the alerts)"
  pending_lock || die "can't lock $STATE/watch.pending.lock: try again"
  if [ ! -f "$PENDING" ]; then pending_unlock; echo "no alerts waiting"; return 0; fi
  cur=$(pending_token)
  if [ "$cur" != "$tok" ]; then
    pending_unlock
    die "stale ack: alerts arrived after the ones you saw (kept, all of them): run jarvis status again"
  fi
  cur=$(pending_get kinds)
  rm -f "$PENDING"
  pending_unlock
  watch_log acked "$cur"
  echo "acknowledged the alerts ($tok)"
}

# A worker's last hook event (jarvis hook event) of its own run since it was spawned, so
# a respawn of the brief starts clean and the old worker's late lines (its ended after
# jarvis close) don't count; a line with no run counts for none: "<t> <kind> <turn> <line>", where turn
# is when its current turn began (its last working event, else the spawn) and line the
# event's line number (with t, the dedup key). Empty: no events file, or an agent that
# writes none (Claude does; Codex, OpenCode and agy on tmux).
# A headless run's rows also carry "invocation" and "generation": only its current
# invocation's count ($2 = its generation), so an old invocation's ended never wins after
# a resume.
watch_event() { # $1 = run, $2 = a headless run's current generation
  local brief f
  case "$(run_get "$1" agent)" in claude|codex|opencode|agy) ;; *) return 0 ;; esac
  brief=$(run_get "$1" brief)
  f="$STATE/events/$(basename "${brief:-@}" .md).jsonl"
  [ -n "$brief" ] && [ -f "$f" ] || return 0
  awk -v sp="$(run_get "$1" spawned | grep -Ex '[0-9]+' || echo 0)" -v run="$1" -v gen="${2:-}" '
    match($0, /^[{]"t":[0-9]+,"kind":"[a-z]+","run":"[^"]*"/) {
      h = substr($0, 6, RLENGTH - 6); t = h; sub(/,.*/, "", t); k = h; sub(/.*"kind":"/, "", k); sub(/".*/, "", k)
      r = h; sub(/.*"run":"/, "", r)
      if (r != run || t + 0 < sp + 0 || k !~ /^(working|stop|permission|waiting|ended)$/) next
      if (gen != "" && index($0, ",\"generation\":\"" gen "\"") == 0) next
      if (k == "working") w = t
      lt = t; lk = k; ln = NR }
    END { if (ln) print lt, lk, (w ? w : sp + 0), ln }' "$f"
}

handoff_since() { # $1 = brief, $2 = epoch: a handoff for the brief in handoffs/, written (or rewritten) at or after it
  local ho b
  [ -n "$1" ] || return 1
  for ho in "$H"/*.md; do
    [ -f "$ho" ] || continue
    case "${ho##*/}" in OPEN.md|OPEN.*.md|OPEN-*.md|TEMPLATE.md|JARVIS.md|LESSONS.md|NOTES.md) continue ;; esac
    # the brief's path on its brief: line as merge finds it, with ./, quotes or a note
    # around it; it must end there (x.md.old isn't x.md)
    # an absolute path counts when it is this checkout's (as git or pwd -P names it) plus the brief
    b=$(field brief "$ho" | sed 's#^[^A-Za-z0-9_/]*##')
    case "$b" in
      "$ROOT/${1#./}"|"$ROOT/${1#./}"[!A-Za-z0-9_.-]*|"$ROOTP/${1#./}"|"$ROOTP/${1#./}"[!A-Za-z0-9_.-]*) ;;
      *) b=${b#"${b%%[!/]*}"}; case "$b" in "${1#./}"|"${1#./}"[!A-Za-z0-9_.-]*) ;; *) continue ;; esac ;;
    esac
    # one still waiting on its checks isn't the handoff yet (see handoff_checks_pending)
    case "$(field status "$ho")" in done|"done "*) handoff_checks_pending "$ho" && continue ;; esac
    [ "$(mtime "$ho")" -ge "$2" ] && return 0
  done
  return 1
}

# The stall path, whether the screen or a hook event raised it: the one nudge, then a
# wake once another JARVIS_STALL_MIN has passed. Adds to watch_tick's events and kinds.
watch_stall() { # $1 run, $2 event | screen, $3 dedup key, $4 the event's text
  local nudged t
  if fastpath_on nudge && [ "$(run_get "$1" state)" = running ]; then
    nudged=$(run_get "$1" nudged); t=$(now)
    if [ -z "$nudged" ]; then
      if host send "$1" "Finish the phase or write your handoff now." >/dev/null 2>&1; then
        run_set "$1" nudged "$t"
        watch_log source "nudge:$2"
        watch_log auto nudge
        audit auto-nudge "$1" "$(run_get "$1" brief)" "prompt=stall key=enter" sent
        return 0
      fi
    elif [ $(( t - nudged )) -lt $(( JARVIS_STALL_MIN * 60 )) ]; then
      return 0
    fi
  fi
  grep -qxF "$3" "$seen" && return 0
  echo "$3" >> "$seen"; events="$events $4;"; kinds="$kinds stall"
  watch_log source "stall:$2"
}

watch_once() { # $1 dedup key, $2 kind, $3 the event's text: added to watch_tick's events once
  grep -qxF "$1" "$seen" && return 0
  echo "$1" >> "$seen"; events="$events $3;"; kinds="$kinds $2"
  watch_log source "$2:headless"
}

# A headless worker, each tick, from its supervisor's record rather than a screen:
# - its exit with no handoff since this invocation began: one alert per invocation, then,
#   once that exit is JARVIS_STALL_MIN old, the one nudge of the logical run as a resume
#   (through every gate send has); an invocation after the nudge that exits the same way
#   is the escalation, never another nudge
# - a running CLI with no output for JARVIS_BUSY_STALL_MIN: one alert per output epoch;
#   silent thinking is a turn going on, never nudged
# - orphaned (its supervisor gone, its CLI alive: still in the caps) and unknown
#   (vanished with no result): one alert each, for jarvis doctor
# - a limit, a permission denial or question: from the errors the CLI reported, never
#   from its prose
watch_headless() { # $1 = run
  local id=$1 d ph eff inv st en ex q t brief nudged out nudged_inv
  d=$(headless_status "$id") || { watch_once "hlstate $id" unknown "worker $(short "$id")'s headless state can't be read — jarvis doctor"; return 0; }
  ph=$(hl_val "$d" .phase); eff=$(hl_val "$d" .effective_phase); inv=$(hl_val "$d" .invocation)
  st=$(hl_val "$d" .started); en=$(hl_val "$d" .ended); ex=$(hl_val "$d" .exit_code)
  [ -n "$ex" ] || { ex=$(hl_val "$d" .signal); [ -z "$ex" ] || ex="signal $ex"; }
  brief=$(run_get "$id" brief)
  [ "$(run_get "$id" headless_phase) $(run_get "$id" headless_invocation) $(run_get "$id" headless_exit)" = "$eff $inv $ex" ] \
    || run_set "$id" headless_phase "$eff" headless_invocation "$inv" headless_exit "$ex"
  case "$st" in ""|*[!0-9]*) st=$(run_get "$id" spawned) ;; esac
  case "$st" in ""|*[!0-9]*) st=0 ;; esac
  q=$(printf '%s' "$d" | jq -r '[.result.diagnostics[]? | select(.kind == "quota")] | length' 2>/dev/null)
  if [ "${q:-0}" -gt 0 ] 2>/dev/null || printf '%s' "$d" | jq -r '.result.stderr_tail[]?' 2>/dev/null | grep -Eiq "$LIMIT_RE"; then
    watch_once "limit $id $inv" limit "usage limit in worker $(short "$id") (its CLI reported it) — read its log"
  fi
  q=$(printf '%s' "$d" | jq -r '[.result.diagnostics[]? | select(.kind == "permission")] | length' 2>/dev/null)
  [ "${q:-0}" -gt 0 ] 2>/dev/null && watch_once "prompt $id $inv" prompt "worker $(short "$id") was refused a permission or asked a question it couldn't — read its log"
  case "$eff" in
    orphaned) watch_once "hlorphan $id $inv" orphaned "worker $(short "$id")'s supervisor is gone but its CLI still runs (orphaned, still counted in the caps) — jarvis doctor"; return 0 ;;
    unknown) watch_once "hlunknown $id $inv" unknown "worker $(short "$id")'s invocation $inv vanished without a result — jarvis doctor"; return 0 ;;
    running|starting)
      t=$(hl_val "$d" .last_output); case "$t" in ""|*[!0-9]*) t=$st ;; esac
      [ "$t" -ge "$st" ] || t=$st
      if [ $(( ($(now) - t) / 60 )) -ge "$JARVIS_BUSY_STALL_MIN" ] && ! handoff_since "$brief" "$st"; then
        watch_once "stall $id busy $inv $t" stall "worker $(short "$id") has run $(( ($(now) - t) / 60 )) min with no output and no handoff — read its log"
      fi
      return 0 ;;
  esac
  case "$ph" in exited|interrupted) ;; *) return 0 ;; esac
  handoff_since "$brief" "$st" && return 0
  nudged=$(run_get "$id" nudged)
  nudged_inv=$(run_get "$id" nudged_inv)   # the invocation the nudge was sent after; older records have only nudged (a second count)
  if [ -n "$nudged" ] && { { [ -n "$nudged_inv" ] && [ "$inv" -gt "$nudged_inv" ] 2>/dev/null; } || { [ -z "$nudged_inv" ] && [ "$st" -ge "$nudged" ]; }; }; then
    watch_once "ended $id $inv" ended "worker $(short "$id") exited again ($ex) without a handoff after its nudge — no more nudges; read its log"
    return 0
  fi
  watch_once "ended $id $inv" ended "worker $(short "$id")'s turn exited ($ex) without a handoff — read its log (jarvis read $(short "$id"))"
  [ -z "$nudged" ] && fastpath_on nudge || return 0
  [ -z "$(run_get "$id" budget)$(run_get "$id" paused)$(run_get "$id" pause_failed)" ] || return 0
  case "$en" in ""|*[!0-9]*) return 0 ;; esac
  [ $(( $(now) - en )) -ge $(( JARVIS_STALL_MIN * 60 )) ] || return 0
  if out=$(host send "$id" "Finish the phase or write your handoff now." 2>&1); then
    run_set "$id" nudged "$(now)" nudged_inv "$inv"
    watch_log source "nudge:headless"
    watch_log auto nudge
    audit auto-nudge "$id" "$brief" "prompt=exit resume" sent
  else
    watch_once "hlnudge $id $inv" stall "worker $(short "$id") couldn't be nudged ($(printf '%s' "$out" | head -n 1 | sed 's/^jarvis: //')) — read its log"
  fi
}

# A done handoff whose ## Checks run still holds a placeholder (RESULTS PENDING, a lone
# TBD, an empty body) is a worker that wrote it before its checks finished: the wake
# waits for the rewrite. No ## Checks run heading at all is not pending.
handoff_checks_pending() { # $1 = handoff
  awk '
    /^## / { if (on) exit; if ($0 ~ /^## Checks run[[:space:]]*$/) { on = 1; found = 1 }; next }
    on {
      l = tolower($0)
      if (l ~ /results pending|full_brew2|check_pending|checks pending/) p = 1
      t = l; sub(/^[[:space:]]*([-*+][[:space:]]*)?/, "", t); sub(/[[:space:]]*$/, "", t)
      if (t ~ /^(pending|tbd|todo|running\.\.\.|in progress(\.\.\.)?)$/) p = 1
      if (t != "") body = 1
    }
    END { exit !(found && (p || !body)) }' "$1" 2>/dev/null
}

watch_tick() {
  local seen="$STATE/watch.seen" events="" kinds="" ho key id tail_ idle term line brief sum scr stale b opened new t
  local ev et ek eturn en pe src f active=" " lk
  touch "$seen"
  for ho in "$H"/*.md; do
    [ -f "$ho" ] || continue
    case "$(basename "$ho")" in OPEN.md|OPEN.*.md|OPEN-*.md|TEMPLATE.md|JARVIS.md|LESSONS.md|NOTES.md) continue ;; esac
    key="$ho $(mtime "$ho") $(field status "$ho")"
    grep -qxF "$key" "$seen" && continue
    # not seen, so the rewrite with real results (a new mtime) wakes Jarvis; a worker that
    # never rewrites it is caught by the ended and stall paths
    case "$(field status "$ho")" in done|"done "*) handoff_checks_pending "$ho" && continue ;; esac
    echo "$key" >> "$seen"
    events="$events handoff $ho ($(field status "$ho"));"; kinds="$kinds handoff"
  done
  while IFS= read -r line; do
    id=$(printf '%s' "$line" | sed -n 's/.*term \([^ ]*\).*/\1/p')
    [ -n "$id" ] || continue
    active="$active$id "
    if hl_is "$id"; then # no screen: its supervisor's record (watch_headless)
      b=$(budget_tick "$id" "" </dev/null)
      [ -n "$b" ] && { events="$events$b"; kinds="$kinds budget"; }
      watch_headless "$id" </dev/null
      continue
    fi
    tail_=$(host read "$id" "$WATCH_READ_LINES" 2>/dev/null | sed -e 's/[[:space:]]*$//')
    b=$(budget_tick "$id" "$tail_" </dev/null)
    [ -n "$b" ] && { events="$events$b"; kinds="$kinds budget"; }
    # a worker's own hook events come first; the screen is the fallback
    ev=$(watch_event "$id"); ek=""; pe=""
    if [ -n "$ev" ]; then
      read -r et ek eturn en <<EOF
$ev
EOF
      brief=$(run_get "$id" brief)
      if [ "$ek" = ended ]; then
        key="ended $id $en $et"
        if ! handoff_since "$brief" "$eturn" && ! grep -qxF "$key" "$seen"; then
          echo "$key" >> "$seen"; events="$events worker $(short "$id") ended without a handoff — read its terminal;"; kinds="$kinds ended"
          watch_log source ended:event
        fi
      fi
      # a permission event is acted on once; after that the screen decides
      [ "$ek" = permission ] && ! grep -qxF "pev $id $en $et" "$seen" && pe=1
    fi
    sum=$(printf '%s' "$tail_" | cksum | cut -d' ' -f1)
    scr="$STATE/screen-$id"
    if [ -n "$tail_" ] && printf '%s' "$tail_" | grep -Eiq "$LIMIT_RE"; then
      key="limit $id $(date +%Y%m%d%H)"
      grep -qxF "$key" "$seen" || { echo "$key" >> "$seen"; events="$events usage limit in worker $(short "$id");"; kinds="$kinds limit"; }
    elif [ "$ek" = ended ]; then
      :   # the session is over: no prompt to answer, no turn to stall
    elif [ -n "$pe" ] || { [ -n "$tail_" ] && printf '%s' "$tail_" | grep -Eiq "$PROMPT_RE"; }; then
      src=screen; [ -n "$pe" ] && { src=event; echo "pev $id $en $et" >> "$seen"; }
      key="prompt $id $sum"
      # A successful send is not proof the UI accepted it. If this screen is
      # observed again, raise the normal deduplicated prompt event, never retry.
      if ! grep -qxF "auto $id $sum" "$seen" && ! grep -qxF "$key" "$seen" && watch_auto_prompt "$id" "$tail_" "$src"; then
        echo "auto $id $sum" >> "$seen"
        continue
      fi
      t=""; grep -qxF "auto $id $sum" "$seen" && t=" (the automatic answer did not take)"
      grep -qxF "$key" "$seen" || { echo "$key" >> "$seen"; events="$events worker $(short "$id") is waiting at a prompt$t — read its terminal;"; kinds="$kinds prompt"; watch_log source "prompt:$src"; }
    elif [ "$ek" = stop ] || [ "$ek" = waiting ]; then
      # its turn is over: stalled once that's JARVIS_STALL_MIN old with no handoff since the
      # turn began, and the screen has been frozen that long too. A screen that changed
      # since the event is a worker at work again (a background job woke it, and no
      # prompt hook fires for that), so the clock runs from the later of the two; the
      # screen's record is the frozen-screen check's own (the first look is a change)
      [ "$(cat "$scr" 2>/dev/null)" = "$sum" ] || echo "$sum" > "$scr"
      t=$(mtime "$scr"); [ "$t" -gt "$et" ] || t=$et
      stale=$(( ($(now) - et) / 60 ))
      [ $(( ($(now) - t) / 60 )) -ge "$JARVIS_STALL_MIN" ] && ! handoff_since "$brief" "$eturn" \
        && watch_stall "$id" event "stall $id event $en $et" "worker $(short "$id") finished its turn ${stale} min ago (hook event: $ek) and has no handoff — read its terminal"
    elif [ "$ek" = working ] && [ -n "$tail_" ]; then
      # mid-turn: a frozen screen is normal (a long tool call, a long think, a TUI with no
      # spinner), so the limit is JARVIS_BUSY_STALL_MIN, timed like the stop branch. A
      # nudge typed into a busy agent only queues, so this wakes Jarvis directly, once per event
      [ "$(cat "$scr" 2>/dev/null)" = "$sum" ] || echo "$sum" > "$scr"
      t=$(mtime "$scr"); [ "$t" -gt "$et" ] || t=$et
      stale=$(( ($(now) - et) / 60 ))
      key="stall $id busy $en $et"
      if [ $(( ($(now) - t) / 60 )) -ge "$JARVIS_BUSY_STALL_MIN" ] && ! handoff_since "$brief" "$eturn" && ! grep -qxF "$key" "$seen"; then
        echo "$key" >> "$seen"; kinds="$kinds stall"
        events="$events worker $(short "$id") has been mid-turn ${stale} min (last hook event: working) with a frozen screen and no handoff — read its terminal;"
        watch_log source stall:busy
      fi
    elif [ -n "$tail_" ]; then
      # no hook events (or a kind the branches above don't take): a working agent's screen keeps changing (spinner,
      # timer, output); a frozen one with no handoff is stuck at something the patterns
      # above don't know
      if [ "$(cat "$scr" 2>/dev/null)" != "$sum" ]; then
        echo "$sum" > "$scr"
      else
        stale=$(( ($(now) - $(mtime "$scr")) / 60 ))
        brief=$(printf '%s' "$line" | grep -o "$H/briefs/[^ ]*\.md" | head -n 1)
        if [ "$stale" -ge "$JARVIS_STALL_MIN" ] && ! handoff_since "$brief" 0; then
          watch_stall "$id" screen "stall $id $sum" "worker $(short "$id")'s screen hasn't changed in ${stale} min and it has no handoff — read its terminal"
        fi
      fi
    fi
  done <<EOF
$(running_lines)
EOF
  # a frozen-screen record whose worker is no longer running is stale (stop_run removes
  # its own; this catches the rest)
  for f in "$STATE"/screen-*; do
    [ -f "$f" ] || continue
    case "$active" in *" ${f##*/screen-} "*) ;; *) rm -f "$f" ;; esac
  done
  lead_is_claude || { term=$(jarvis_terminal); [ -z "$term" ] || watch_lead "$term"; }
  # this tick's events join the pending batch; the batch goes out as one message on the
  # first tick JARVIS_BATCH_SEC after it opened, so a burst costs Jarvis one turn
  new=$events
  lk=0; pending_lock && lk=1   # a lock held past its 30 s is broken; failing that, the merge goes ahead unlocked, as before
  opened=$(pending_get opened)
  [ -f "$PENDING" ] && case "$opened" in ""|*[!0-9]*) opened=0 ;; esac   # unreadable: send what's there now
  if [ -n "$new" ]; then
    [ -n "$opened" ] || opened=$(now)
    pending_put "$opened" "$(pending_get kinds)$kinds" "$(pending_get events)$new" "$(pending_get nojarvis)" "$(pending_get told)"
  fi
  [ $lk = 0 ] || pending_unlock
  [ -n "$opened" ] || return 0
  # an external Jarvis (headless): nothing is typed in or cleared; the batch stays for
  # jarvis status until the lead acknowledges it (watch --ack), and is logged once per revision
  if jarvis_external || { [ "$HOST" = headless ] && [ -z "$(jarvis_terminal)" ]; }; then
    [ -n "$(pending_get events)" ] || return 0
    t=$(pending_token)
    [ "$(pending_get told)" != "$t" ] || return 0
    pending_lock || return 0
    [ "$(pending_token)" = "$t" ] && pending_put "$(pending_get opened)" "$(pending_get kinds)" "$(pending_get events)" "$(pending_get nojarvis)" "$t"
    pending_unlock
    watch_log external "$(pending_get kinds)"
    echo "$(date +%H:%M) alerts for the external Jarvis (jarvis status shows them; ack: jarvis watch --ack $t):$(pending_get events)"
    return 0
  fi
  if [ $(( $(now) - opened )) -lt "$JARVIS_BATCH_SEC" ]; then
    [ -z "$new" ] || echo "$(date +%H:%M) holding for the batch (due in $(( opened + JARVIS_BATCH_SEC - $(now) ))s):$new"
    return 0
  fi
  events=$(pending_get events); kinds=$(pending_get kinds)
  [ -n "$events" ] || { rm -f "$PENDING"; return 0; }

  term=$(jarvis_terminal)
  if [ -z "$term" ]; then # the batch waits for a Jarvis session; nojarvis is logged once per batch
    if [ -z "$(pending_get nojarvis)" ]; then
      watch_log nojarvis "$kinds"; pending_put "$opened" "$kinds" "$events" 1
      echo "$(date +%H:%M) events but no Jarvis session in $OPEN:$events"
    elif [ -n "$new" ]; then
      echo "$(date +%H:%M) events but no Jarvis session in $OPEN:$new"
    fi
    return 0
  fi
  idle=$(jarvis_idle_min)
  if ! lead_is_claude; then
    # a non-Claude Jarvis: its own clear command (a host's clear restarts the host's
    # agent), and a failed send keeps the batch
    watch_lead_wake "$idle" "$events" "$kinds" || return 0
  elif [ -f "$STATE/claude-clear-pending" ] || { [ -n "$idle" ] && [ "$idle" -ge "$JARVIS_IDLE_MIN" ]; }; then
    # cleared already but its fresh prompt didn't arrive (the marker holds the idle
    # minutes): only the prompt goes again, never a second /clear
    if [ -f "$STATE/claude-clear-pending" ]; then idle=$(cat "$STATE/claude-clear-pending" 2>/dev/null)
    else
      if type "${HOST}_clear" >/dev/null 2>&1; then host clear "$term" && sleep 5
      else send_jarvis "/clear" && sleep 3
      fi || { echo "$(date +%H:%M) couldn't clear Jarvis; the events wait for the next tick"; return 0; }
      echo "$idle" > "$STATE/claude-clear-pending"
    fi
    send_jarvis "[jarvis watch] Fresh session: Jarvis was idle ${idle} min, so its cache had expired. You are Jarvis — use the jarvis:run skill, read handoffs/JARVIS.md and $OPEN, run handoffs/bin/jarvis status, then handle:$events" \
      || { echo "$(date +%H:%M) cleared Jarvis but couldn't wake it; the prompt goes again next tick"; return 0; }
    rm -f "$STATE/claude-clear-pending"
    watch_log cleared "$kinds"
    echo "$(date +%H:%M) cleared Jarvis (idle ${idle} min) and woke it:$events"
  else
    send_jarvis "[jarvis watch]$events" || { echo "$(date +%H:%M) couldn't verify/reach Jarvis; the events wait for the next tick"; return 0; }
    watch_log woke "$kinds"
    echo "$(date +%H:%M) woke Jarvis:$events"
  fi
  rm -f "$PENDING"
}

# watch --start on headless: a background job of the helper's (jarvis-watch), recorded
# by PID, start time, UID and generation in watch.owner.json; under watch.start.lock, and
# only once the loop has written its watch.pid (the ready handshake), so two starts make
# one loop. watch --stop ends only that job, and its files only if they are still its.
watch_start_headless() {
  local out i=0 p
  mkdir "$STATE/watch.start.lock" 2>/dev/null || { [ $(( $(now) - $(mtime "$STATE/watch.start.lock") )) -ge 60 ] \
    && rmdir "$STATE/watch.start.lock" 2>/dev/null && mkdir "$STATE/watch.start.lock" 2>/dev/null; } \
    || die "another jarvis watch --start is starting the watcher"
  if watch_running; then
    rmdir "$STATE/watch.start.lock"
    echo "jarvis watch is already running (pid $(cat "$STATE/watch.pid" 2>/dev/null))"; return 0
  fi
  rm -f "$STATE/watch.pid"
  if ! out=$(headless_run jarvis-watch "handoffs/bin/jarvis watch"); then
    rmdir "$STATE/watch.start.lock"
    die "couldn't start the watcher: $(hl_msg "$out")"
  fi
  printf '%s' "$out" | jq --arg r "$ROOTP" '{job, pid, start, uid, generation, log, root: $r}' > "$STATE/watch.owner.json.$$" \
    && mv "$STATE/watch.owner.json.$$" "$STATE/watch.owner.json"
  while [ $i -lt 50 ] && ! { p=$(cat "$STATE/watch.pid" 2>/dev/null) && [ -n "$p" ]; }; do sleep 0.1; i=$((i + 1)); done
  rmdir "$STATE/watch.start.lock"
  [ -n "${p:-}" ] || echo "jarvis watch: started job $(hl_val "$out" .job), but its loop hasn't said it's up yet: its log is $(hl_val "$out" .log)" >&2
  echo "started jarvis watch in the background on headless (job $(hl_val "$out" .job), pid $(hl_val "$out" .pid)); stop it: jarvis watch --stop"
}

watch_stop_headless() {
  local job gen out
  [ "$HOST" = headless ] || die "watch --stop stops a watcher that watch --start began on headless; on $HOST, close the watcher's terminal"
  have jq && [ -f "$STATE/watch.owner.json" ] || { echo "no background watcher recorded here"; return 0; }
  job=$(jq -r '.job // empty' "$STATE/watch.owner.json"); gen=$(jq -r '.generation // empty' "$STATE/watch.owner.json")
  out=$(headless_job_stop "$job") || die "watcher job $job: $(hl_msg "$out")"
  # its files go only if they still name the job just stopped
  [ "$(jq -r '.generation // empty' "$STATE/watch.owner.json" 2>/dev/null)" = "$gen" ] && rm -f "$STATE/watch.owner.json" "$STATE/watch.pid"
  audit watch-stop - - "job=$job" stopped
  echo "stopped jarvis watch (job $job)"
}

cmd_watch() {
  case "${1:-}" in
    --ack) watch_pending_ack "${2:-}"; return ;;
    --stop) watch_stop_headless; return ;;
  esac
  need_host
  mkdir -p "$STATE"
  if [ "${1:-}" = --once ]; then watch_tick; return; fi
  if [ "${1:-}" = --start ]; then
    [ "$HOST" = headless ] && { watch_start_headless; return; }
    watch_running && { echo "jarvis watch is already running (pid $(cat "$STATE/watch.pid"))"; return 0; }
    host run jarvis-watch "handoffs/bin/jarvis watch" && echo "started jarvis watch in its own terminal on $HOST"
    return
  fi
  if watch_running && ! { [ -n "${JARVIS_HEADLESS_JOB:-}" ] && [ ! -f "$STATE/watch.pid" ]; }; then
    die "jarvis watch is already running (pid $(cat "$STATE/watch.pid" 2>/dev/null))"
  fi
  echo $$ > "$STATE/watch.pid"
  # first pass only learns what's already there
  for ho in "$H"/*.md; do
    [ -f "$ho" ] || continue
    case "${ho##*/}" in OPEN.md|OPEN.*.md|OPEN-*.md|TEMPLATE.md|JARVIS.md|LESSONS.md|NOTES.md) continue ;; esac
    echo "$ho $(mtime "$ho") $(field status "$ho")" >> "$STATE/watch.seen"
  done
  echo "jarvis watch: every ${JARVIS_WATCH_SEC}s (handoffs, limits, prompts, workers frozen ${JARVIS_STALL_MIN}+ min); $( [ "$JARVIS_BATCH_SEC" -gt 0 ] 2>/dev/null && echo "batches events for ${JARVIS_BATCH_SEC}s, then wakes Jarvis once" || echo "wakes Jarvis at once"); clears Jarvis first after ${JARVIS_IDLE_MIN} min idle. Ctrl-C to stop."
  while :; do sleep "$JARVIS_WATCH_SEC"; watch_tick; done
}
