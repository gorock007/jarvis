# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
# shellcheck disable=SC2034 # every setting here is read by bin/jarvis or another lib/*.sh
# The Claude session caps: unlimited (the default; off or empty too) or a whole number, which
# opts into that cap (0 included: none at all). The Fable gate and the red band's routing of
# new Opus and Fable work to Codex (lib/spawn.sh) hold whatever they are.
JARVIS_MAX_CLAUDE=unlimited         # Claude sessions at once in this checkout, Jarvis included (when it runs on Claude); Codex/OpenCode/agy don't count
JARVIS_MAX_CLAUDE_GLOBAL=unlimited  # active Claude sessions on the whole machine, any repo, the user's own included; Jarvis sessions don't count
JARVIS_MAX_OPUS=unlimited           # of those, Opus workers (or Fable, or a model that can't be told); Jarvis doesn't count
JARVIS_AMBER_GLOBAL=unlimited       # the machine-wide cap in the amber band (Jarvis sessions don't count); a band never raises a lower green cap
JARVIS_AMBER_OPUS=unlimited         # the Opus cap in amber (Jarvis doesn't count)
JARVIS_RED_GLOBAL=unlimited         # the machine-wide cap in red
JARVIS_RED_OPUS=unlimited           # the Opus cap in red (spawn sends new Opus work to Codex in red anyway, unless --force)
JARVIS_ACTIVE_MIN=10     # a session busy, or updated this many minutes ago, is active; idle ones don't count
JARVIS_PENDING_SEC=180   # a spawn counts this long, or until its session record appears
JARVIS_AMBER=50          # 5-hour % that turns the band amber
JARVIS_RED=75            # 5-hour % that turns it red
JARVIS_AMBER_7D=80       # 7-day weekly % used that turns the band amber
JARVIS_RED_7D=95         # 7-day weekly % used that turns it red
# Advisory-only minutes, validated by the provider reader after config is loaded.
JARVIS_PROVIDER_COOLDOWN_MIN=15
JARVIS_PROVIDER_QUOTA_COOLDOWN_MIN=60
JARVIS_PROVIDER_DECAY_MIN=30
# Gemini quota: `agy usage --json` (Antigravity 1.5.22+), falling back to `agy -p /quota`, cached in
# $JARVIS_HOME/agy-quota.json (no model call). Refreshed by status and band, by jarvis watch while
# agy leads or is the handover target.
# Amber warns; a fresh red reading refuses `worker: agy` unless --force (never affects Claude caps).
JARVIS_AGY_QUOTA_REFRESH_MIN=${JARVIS_AGY_QUOTA_REFRESH_MIN:-15}  # each refresher runs it at most this often (minutes, 0–1440); 0 = never
JARVIS_AGY_QUOTA_AMBER_5H=50  # 5-hour % remaining at or below this turns agy's route amber
JARVIS_AGY_QUOTA_RED_5H=20    # …red
JARVIS_AGY_QUOTA_AMBER_7D=40  # weekly % remaining at or below this turns it amber
JARVIS_AGY_QUOTA_RED_7D=15    # …red
JARVIS_STALE_MIN=30      # a reading older than this, its window not reset, is treated as amber
JARVIS_BURN_MIN=20       # the burn rate is the 5-hour % used over this many minutes
JARVIS_BURN_AMBER=15     # points per JARVIS_BURN_MIN that turn the band amber whatever the projection
# shellcheck disable=SC2034 # read by lib/status.sh
JARVIS_OPEN_MAX_KB=16    # OPEN.md over this many KB: jarvis status says to move finished notes to jarvis log
JARVIS_IDLE_MIN=55       # minutes idle after which a big context is cheaper to clear than reload
JARVIS_AGY_IDLE_CLEAR=${JARVIS_AGY_IDLE_CLEAR:-0}  # 0 = don't idle-clear agy (1M window); 1 = clear agy after JARVIS_IDLE_MIN
JARVIS_GUARD_TOKENS=100000
JARVIS_WATCH_SEC=60
JARVIS_LOAD_WARN=${JARVIS_LOAD_WARN:-1.0}  # status and the watcher warn when the 5-minute load passes this x the core count; 0 = off
JARVIS_BATCH_SEC=60      # the watcher holds events this long after the first, then wakes Jarvis once; 0 = at once
# Opt-in GitHub PR polling in jarvis watch (lib/jarvis_core/pr_watch.py): read-only, cached gh api
# requests, never a model. Kept from the environment when set there, then jarvis.conf decides.
JARVIS_PR_POLL_MIN=${JARVIS_PR_POLL_MIN:-0}        # minutes between polls, 0-1440; 0 = off (no gh call, no PR state)
JARVIS_GH_BIN=${JARVIS_GH_BIN:-gh}                 # the gh executable: one name or path, never a command line
JARVIS_PR_REPO=${JARVIS_PR_REPO-}                  # HOST/OWNER/REPO; empty = origin when it is an ordinary github.com repo
JARVIS_PR_WARM_SEC=${JARVIS_PR_WARM_SEC:-60}       # PR alerts' batch window while Jarvis is idle under JARVIS_IDLE_MIN
JARVIS_PR_COLD_SEC=${JARVIS_PR_COLD_SEC:-600}      # …while it is idle longer, or its idle time is unknown
JARVIS_PR_AMBER_MIN=${JARVIS_PR_AMBER_MIN:-30}     # in amber, PR-only alerts wait at least this long (no worker left to ride on)
JARVIS_PR_IGNORE_AUTHORS=${JARVIS_PR_IGNORE_AUTHORS-}  # GitHub logins whose comments and reviews never wake Jarvis
JARVIS_PR_MAX_COMMENT_WAKES=${JARVIS_PR_MAX_COMMENT_WAKES:-10}  # consecutive comment-only wakes per PR, 0-100; 0 = no cap
JARVIS_PR_CHECKS=${JARVIS_PR_CHECKS:-1}            # alert when an open PR's checks finish, passed or failed; 0 = don't look
JARVIS_PR_LAND=${JARVIS_PR_LAND:-merge}            # how jarvis pr ship lands a PR: merge | squash | rebase (gh), or project (only check it and save its diff)
JARVIS_WAKE_VERIFY_SEC="${JARVIS_WAKE_VERIFY_SEC:-3}"  # a wake counts once Jarvis's screen changes within this many seconds; 0 = the send's exit status alone
JARVIS_STALL_MIN=15      # unchanged this long: nudge once, then wake after another interval
JARVIS_BUSY_STALL_MIN=45 # mid-turn (last hook event: working) and unchanged this long: wake, no nudge
JARVIS_FASTPATH="trust edit nudge"  # remove a word to disable it; empty = wake Jarvis as before
JARVIS_BUDGET_MIN=90     # a worker's working minutes (watcher ticks its screen changed in)
JARVIS_BUDGET_USD=15     # its API-equivalent estimate, subagents included
JARVIS_BUDGET_CTX=600000 # its last turn's context
JARVIS_BUDGET_TESTS=6    # its failed test runs
JARVIS_BUDGET_ATTEMPTS=2 # runs per brief before a respawn needs --after
JARVIS_BUDGET_SEC=300    # the watcher reads a worker's transcript at most this often
JARVIS_BUDGET_GRACE_MIN=10  # after the ask, minutes without a handoff before Escape
JARVIS_OVERLAP=warn      # a running worker's May-touch scope meets the new brief's: warn and spawn, or refuse (--force doesn't pass it)
JARVIS_PUSH=1
JARVIS_REAP=1            # merge stops what the closed worker left running (0 = only list it)
JARVIS_STOP_GRACE=10     # seconds merge/close wait for a closed worker's terminal and agent to go
JARVIS_HOST=""           # superset | ultron | rex | tmux | headless | <name> with handoffs/bin/hosts/<name>.sh; empty = detect (Superset, Ultron, Rex, tmux, else headless)
# headless needs python3, perl and jq; its worker commands are jarvis-headless.py's own
# (claude -p, codex exec, opencode run, agy -p), not the JARVIS_AGENT_<cli> lines below
JARVIS_FABLE_TTL_MIN=120 # minutes a `jarvis fable allow` stays usable
JARVIS_FABLE_SUPERSET_AGENT=""  # a Superset agent config id that lifts the backstop; empty = no Fable on Superset
JARVIS_WORKER_PERMISSIONS=auto  # Claude workers on tmux, rex and headless. auto: Claude Code's auto mode reviews each action and JARVIS_WORKER_DENY is refused; full: no checks
JARVIS_WORKER_DENY="Bash(git commit *),Bash(git push *),Bash(git tag *),Bash(git stash *),Bash(git checkout *),Bash(git restore *),Bash(git reset *),Bash(git clean *),Bash(git switch *),Bash(git worktree *),Bash(git rebase *),Bash(git merge *),Bash(git cherry-pick *),Bash(git revert *),Bash(gh pr create *),Bash(gh pr merge *)"  # what AGENTS.md says only Jarvis does
JARVIS_LEAD_AGENT=claude # the agent Jarvis itself runs on: claude, or agy, codex or opencode (started with `handoffs/bin/jarvis lead`)
JARVIS_LEAD_MODEL=""     # a non-Claude Jarvis's model; empty = agy gemini-4-neon-high, codex gpt-6.3-astra; opencode needs provider/model
JARVIS_LEAD_EFFORT=""    # a codex Jarvis's effort; empty = high. agy and opencode take none
JARVIS_LEAD_PERMISSIONS=full  # full: the lead skips its CLI's permission prompts; ask: it asks
# Automatic lead handover between agy and Claude (lib/jarvis_core/lead_quota.py, lead_state.py):
# a managed lead low on quota hands over to the other agent. Worker quota thresholds are separate.
# Kept from the environment when set there, then jarvis.conf decides. Invalid values turn
# automatic requests off (said once) and never stop worker watching.
JARVIS_LEAD_HANDOVER_PCT=${JARVIS_LEAD_HANDOVER_PCT:-5}                      # % left in either 5h or 7d window that starts a handover, 0-50; 0 = off
JARVIS_LEAD_FAILOVER_AGENT=${JARVIS_LEAD_FAILOVER_AGENT:-auto}               # auto (the other of agy/claude), claude, agy or none
JARVIS_LEAD_FAILOVER_MODEL=${JARVIS_LEAD_FAILOVER_MODEL-}                    # explicit agent only; empty = claude-opus-5-5 or gemini-4-neon-high
JARVIS_LEAD_FAILOVER_EFFORT=${JARVIS_LEAD_FAILOVER_EFFORT-}                  # explicit claude only: low, medium, high; empty = high
JARVIS_LEAD_HANDOVER_COOLDOWN_MIN=${JARVIS_LEAD_HANDOVER_COOLDOWN_MIN:-60}   # minutes between automatic attempts, either direction, 1-10080
JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT=${JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT:-10}  # a target needs over PCT + this in both windows, 1-49
JARVIS_LEAD_HANDOVER_GRACE_SEC=${JARVIS_LEAD_HANDOVER_GRACE_SEC:-120}        # seconds the outgoing lead gets to write its handover, 10-600
JARVIS_LEAD_HANDOVER_READY_SEC=${JARVIS_LEAD_HANDOVER_READY_SEC:-90}         # seconds the incoming lead gets to accept, 10-600
JARVIS_LEAD_HANDOVER_STALE_MIN=${JARVIS_LEAD_HANDOVER_STALE_MIN:-20}         # a quota reading older than this never decides a handover, 1-60
# Models: the tier map (`jarvis models`), one id per tier per CLI. New ids are suggested by
# `jarvis models check` and mapped only by the user's `jarvis models accept` (jarvis.conf).
# Pinned ids, not aliases: an alias would switch to a new release unseen.
JARVIS_TIER_top_claude=claude-opus-5-5         # Claude's top is Fable only with `jarvis fable allow`; Fable is never mapped
JARVIS_TIER_workhorse_claude=claude-opus-5-5
JARVIS_TIER_light_claude=claude-sonnet-5-5
JARVIS_TIER_trivial_claude=claude-haiku-5-5
JARVIS_TIER_top_codex=gpt-6.3-astra
JARVIS_TIER_workhorse_codex=gpt-6.2-sol
JARVIS_TIER_light_codex=gpt-6.1-terra
JARVIS_TIER_trivial_codex=gpt-6-luna
JARVIS_TIER_workhorse_agy=gemini-4-neon-high
# opencode: no free id pinned, the free list rotates (model-routing.md 3b); `models accept` sets one
# The ids a CLI offers when it can't be listed: Claude Code has no list command (its ids
# are read out of the installed program, this list only when that fails); JARVIS_MODELS_codex
# is used only when `codex debug models` fails and no saved list exists.
JARVIS_MODELS_claude="claude-opus-5-5 claude-sonnet-5-5 claude-haiku-5-5 claude-fable-5-1"
JARVIS_MODELS_codex="gpt-6.3-astra gpt-6.2-sol gpt-6.1-terra gpt-6-luna"
JARVIS_MODELS_TIMEOUT=30 # seconds one CLI gets to list its models
JARVIS_MODELS_REFRESH_H=${JARVIS_MODELS_REFRESH_H:-24}  # jarvis status re-lists them in the background at most this often (hours); 0 = never
# How a terminal host that isn't an agent launcher itself (tmux, rex) starts each worker:
# a sh command line reading $JARVIS_MODEL, $JARVIS_EFFORT and $JARVIS_PROMPT from its
# environment. The flags are the ones Superset's agent presets launch with, so a
# worker behaves the same on either host. Any other agent CLI is one more line.
# shellcheck disable=SC2016,SC2034
JARVIS_AGENT_claude='claude --dangerously-skip-permissions ${JARVIS_MODEL:+--model "$JARVIS_MODEL"} ${JARVIS_EFFORT:+--effort "$JARVIS_EFFORT"} "$JARVIS_PROMPT"'
# shellcheck disable=SC2034
JARVIS_BUILTIN_claude=$JARVIS_AGENT_claude   # worker_cmd changes the permission flags of this line only, never of jarvis.conf's own
# shellcheck disable=SC2016,SC2034
JARVIS_AGENT_codex='codex --dangerously-bypass-approvals-and-sandbox --dangerously-bypass-hook-trust ${JARVIS_MODEL:+-m "$JARVIS_MODEL"} ${JARVIS_EFFORT:+-c model_reasoning_effort="$JARVIS_EFFORT"} -- "$JARVIS_PROMPT"'
# shellcheck disable=SC2016,SC2034
JARVIS_AGENT_opencode='opencode ${JARVIS_MODEL:+-m "$JARVIS_MODEL"} --prompt "$JARVIS_PROMPT"'
# Antigravity CLI: -i keeps the session open (its --prompt is print mode, one turn, then exit)
# shellcheck disable=SC2016,SC2034
JARVIS_AGENT_agy='agy --dangerously-skip-permissions ${JARVIS_MODEL:+--model "$JARVIS_MODEL"} ${JARVIS_EFFORT:+--effort "$JARVIS_EFFORT"} -i "$JARVIS_PROMPT"'
# Vision, the machine-wide project-memory CLI (`jarvis vision`): off by default
JARVIS_VISION=0               # 1: the user's messages to Jarvis (Claude or agy) are queued as Vision feedback
JARVIS_VISION_RECALL=1        # with Vision on, recall its rules for a brief (0 = never)
JARVIS_VISION_RECALL_TOKENS=350  # the most a brief's recalled rules may take
JARVIS_VISION_BIN=            # the vision binary; empty = vision on PATH, else ~/.local/bin/vision
