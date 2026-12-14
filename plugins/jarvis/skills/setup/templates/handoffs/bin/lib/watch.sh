# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
LIMIT_RE="(usage|rate|session|weekly|daily|hourly|5-hour) limit (was |has been )?(reached|exceeded|hit)|(hit|reached|exceeded) (your|the) [a-z0-9 -]*limit|limit reached|quota (was |has been )?(exceeded|exhausted)|out of credits|too many requests"
# A worker sitting at a trust or approval prompt does nothing until someone answers it.
PROMPT_RE="trust (this|the files in this) folder|do you trust|is this a project you created or one you trust|allow codex to work in this folder|press enter to confirm|would you like to (run|make|apply)|do you want to (proceed|make this edit|create|overwrite|run|allow)|allow (this|once)|\\(y/n\\)|\\[y/n\\]"

# ---------------------------------------------------------------- watch

# The watcher itself runs on the Python core (lib/jarvis_core/watch.py). What stays here is what
# bash still calls: the patterns (their one source; the core reads them through _bridge
# watch-patterns), Jarvis's idle time and verified wake and a non-Claude Jarvis's limit check
# and wake (lib/lead.sh; the core bridges to them), watch_running and the batch's reads for
# status, and watch_log for lead.sh and hooks.sh.

WATCH_READ_LINES=15   # the last rows watch_tick reads for every worker; detection works from these alone

jarvis_idle_min() { # minutes since the Jarvis transcript last changed; empty if unknown
  local tp t k
  # a non-Claude Jarvis: since its last stop, from its hooks' stamp; mid-turn is 0;
  # unknown (no stamp, an interrupt, the watcher's clear until a real turn follows it, a
  # stamp from the future, a lead.launch from another terminal) is empty, and nothing clears it
  if ! lead_is_claude; then
    ! lead_launch_stale || return
    [ -f "$STATE/lead.stamp" ] && read -r t k < "$STATE/lead.stamp" || return
    case "$t" in ""|*[!0-9]*) return ;; esac
    [ "$t" -le "$(now)" ] || return
    case "$k" in working) echo 0 ;; stop) echo $(( ($(now) - t) / 60 )) ;; esac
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
# Not delivered: 1, logged once as wake-failed, and never typed again in this call; the
# send's own exit code in JARVIS_SEND_RC (a managed lead's overlay: 69, 74, 75 or 76). A
# managed lead's (pinned) send that went through but whose screen didn't change is 74:
# its supervisor took the text, so whether it arrived is unknown, never "not sent".
send_jarvis() { # $1 = text
  local t before="" after="" n=0 sec=$JARVIS_WAKE_VERIFY_SEC
  t=$(jarvis_terminal)
  case "$sec" in ""|*[!0-9]*) sec=0 ;; esac
  hl_is "$t" && sec=0
  JARVIS_SEND_RC=1
  [ "$sec" = 0 ] || before=$(host read "$t" 40 2>/dev/null)
  host send "$t" "$1" >/dev/null 2>&1 || { JARVIS_SEND_RC=$?; watch_log wake-failed send; return 1; }
  JARVIS_SEND_RC=0
  [ -n "$before" ] || return 0
  while [ "$n" -lt $((sec * 2)) ]; do
    sleep 0.5; after=$(host read "$t" 40 2>/dev/null)
    [ -n "$after" ] && [ "$after" != "$before" ] && return 0
    n=$((n + 1))
  done
  watch_log wake-failed unchanged
  if [ -n "${JARVIS_LEAD_EXPECT_GENERATION:-}" ]; then
    JARVIS_SEND_RC=74
    echo "$(date +%H:%M) sent to Jarvis ($t), but its screen hasn't changed in ${sec}s: whether the wake arrived is unknown"
    return 1
  fi
  JARVIS_SEND_RC=1
  echo "$(date +%H:%M) sent to Jarvis ($t), but its screen hasn't changed in ${sec}s: the wake didn't arrive"
  return 1
}

# A non-Claude Jarvis's quota error, which the band (Claude's) can't see: each tick reads
# its screen for its row's SCREEN_RE (colour codes stripped, case-blind; a line with a
# backtick is someone quoting it, not the error), and while it is limited the watcher
# says so loudly here, and in watch.log, once an hour. A screen-raised limit lifts when a
# read of the screen comes back without it (an empty or failed read proves nothing); a
# hook-raised one when its hooks report a clean turn. After a lift, the same error again
# is a new limit, and rings again. A managed lead's screen is read pinned to the generation
# the watcher read (JARVIS_LEAD_EXPECT_GENERATION: a read of another is refused), so the
# limit it records names that agent, generation and terminal (lead_quota.bound_limit).
watch_lead() { # $1 = Jarvis's terminal
  local scr line t esc read_rc=0 gen=${JARVIS_LEAD_EXPECT_GENERATION:-}
  esc=$(printf '\033')
  scr=$(host read "$1" "$WATCH_READ_LINES" 2>/dev/null) || read_rc=$?
  scr=$(printf '%s\n' "$scr" | sed -e "s#$esc\\[[0-9;?]*[ -/]*[@-~]##g" -e 's/[[:space:]]*$//')
  if have python3; then
    printf '%s' "$scr" | python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv[4]); from jarvis_core.watch import provider_lead_cli; provider_lead_cli()' \
      "$ROOTP" "$STATE" "$JHOME" "$JARVIS_LIB" "$(lead_agent)" "$(lead_model)" \
      "$(rec_get "$STATE/lead.launch" generation)" "$read_rc" >/dev/null 2>&1 || :
  fi
  line=$(printf '%s\n' "$scr" | grep -Ei "$(lead_attr SCREEN_RE)" | grep -v '`' | tail -n 1)
  if [ -n "$line" ]; then
    lead_limit_set screen "$line" "$gen" "$(lead_agent)" "$1"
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
# wake. 0 = the batch went out; else it stays for a later tick (a send failed): 1, or a
# managed lead's overlay code (69, 74, 75, 76). A managed lead's sends carry the generation
# the watcher pinned (JARVIS_LEAD_EXPECT_GENERATION), and a prompt owed after a clear of
# another generation (prompt_generation) is dropped, never typed into this one: the core
# archived it (watch.py's Lead.stale_prompt, by the same rule).
watch_lead_wake() { # $1 = idle minutes, $2 = events, $3 = kinds
  local pin=${JARVIS_LEAD_EXPECT_GENERATION:-}
  JARVIS_SEND_RC=1
  [ "$(lead_get prompt)" != pending ] || [ "$(lead_get prompt_generation)" = "$pin" ] || lead_put prompt "" prompt_generation ""
  if [ "$(lead_get prompt)" = pending ]; then
    send_jarvis "$(lead_fresh_prompt "" "$2")" || { echo "$(date +%H:%M) still couldn't wake Jarvis after its clear; the events wait"; return "$(wake_rc)"; }
    lead_put prompt "" prompt_generation ""; watch_log woke "$3"
    echo "$(date +%H:%M) woke Jarvis after its clear:$2"
    return 0
  fi
  if lead_clearable "$1"; then
    lead_reset "$1" "$2" "$3"
    case $? in
      0) return 0 ;;
      1) [ "$(lead_get prompt)" != pending ] || lead_put prompt_generation "$pin"; return "$(wake_rc)" ;;
    esac
  fi
  send_jarvis "[jarvis watch]$2" || { echo "$(date +%H:%M) couldn't reach Jarvis; the events wait for the next tick"; return "$(wake_rc)"; }
  watch_log woke "$3"
  echo "$(date +%H:%M) woke Jarvis:$2"
}

wake_rc() { # the last send_jarvis's failure as watch_lead_wake returns it: a managed lead's overlay code, else 1
  case "${JARVIS_SEND_RC:-1}" in 69|74|75|76) echo "$JARVIS_SEND_RC" ;; *) echo 1 ;; esac
}

watch_running() { # a `jarvis watch` loop for this checkout is alive
  local p s
  # one watch --start began on headless: its job, by PID and start time (watch.owner.json)
  have jq && [ -f "$STATE/watch.owner.json" ] && p=$(jq -r '.pid // empty' "$STATE/watch.owner.json" 2>/dev/null) \
    && [ -n "$p" ] && same_proc "$p" "$(jq -r '.start // empty' "$STATE/watch.owner.json" 2>/dev/null)" && return 0
  # watch.pid: "<pid> <start time>" from the Python watcher, by both; a bare "<pid>" from a
  # bash watcher that was running before an upgrade, by its command
  p=$(cat "$STATE/watch.pid" 2>/dev/null) || return 1
  s=${p#* }; [ "$s" != "$p" ] || s=""
  p=${p%% *}
  case "$p" in ""|*[!0-9]*) return 1 ;; esac
  if [ -n "$s" ]; then same_proc "$p" "$s"; return; fi
  ps -p "$p" -o command= 2>/dev/null | grep -q "jarvis watch"
}

# One "<UTC time>\t<woke|cleared|nojarvis|auto>\t<reasons>\t<n events>" line per wake/action in
# watch.log; reasons are the sorted kinds from the tick's events (`jarvis usage` counts them).
watch_log() { # $1 = woke | cleared | nojarvis | auto, $2 = kinds, one per event/action
  local k
  k=$(printf '%s\n' $2 | sort -u | paste -sd, -)
  mkdir -p "$STATE" && printf '%s\t%s\t%s\t%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$k" "$(echo $2 | wc -w | tr -d ' ')" >> "$STATE/watch.log"
}

# The batch the watcher holds before waking Jarvis: "opened: <epoch>" (when its first
# event arrived), "kinds: ...", "events: ..." and "nojarvis: 1" once that's logged.
# For an external Jarvis (headless) the batch stays until the lead acknowledges it:
# "told: <token>" once its delivery-needed line was logged. The core writes it (watch.py's
# pending_put, under watch.pending.lock); status reads it here.
PENDING="$STATE/watch.pending"

pending_get() { # $1 = key
  [ -f "$PENDING" ] || return 0
  awk -v k="$1" 'index($0, k ": ") == 1 {print substr($0, length(k) + 3); exit}' "$PENDING"
}

pending_token() { # the batch as it stands: its revision, which `watch --ack` must name
  printf '%s|%s' "$(pending_get opened)" "$(pending_get events)" | cksum | awk '{print $1}'
}

cmd_watch() { core_exec watch "$@"; } # lib/jarvis_core/watch.py
