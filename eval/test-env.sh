# shellcheck shell=bash disable=SC2154 # $tmp is the sourcing script's
# What the tests may see of their caller: sourced by eval/selftest.sh and eval/selftest-lib.sh
# once $tmp, the script's throwaway folder, is set.
exec </dev/null   # a hook run with no input given must not wait on the caller's terminal or pipe
export JEV_LOG_DIR="$tmp/log"
# spawn counts every Claude session on the machine and reads ~/.jarvis: keep the real ones out
export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" CLAUDE_CONFIG_DIR="$tmp/cc" GIT_AUTHOR_NAME=selftest GIT_AUTHOR_EMAIL=selftest@example.invalid GIT_COMMITTER_NAME=selftest GIT_COMMITTER_EMAIL=selftest@example.invalid
# A caller's worker or host env (a worker's JARVIS_ROLE=worker, its terminal's REX_BLOCK,
# TMUX, an outer `jarvis lock`'s lock dir…) would change what bin/jarvis does under test:
# the tests start from none of it.
unset REX_BLOCK REX_BIN SUPERSET_WORKSPACE_ID SUPERSET_TERMINAL_ID ULTRON_SESSION_ID TMUX TMUX_PANE \
  JARVIS_ROLE JARVIS_BRIEF JARVIS_RUN JARVIS_HOST JARVIS_OWNER JARVIS_OPEN JARVIS_OVERLAP JARVIS_PUSH \
  JARVIS_VERIFY_CONTEXT JARVIS_SPAWN_LEASE JARVIS_SPAWN_RAN JARVIS_HEADLESS_JOB ANTIGRAVITY_AGENT \
  JARVIS_LOCK_DIR JARVIS_LOCKS_HELD JARVIS_LOCK_NOINHERIT \
  CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_CODE_ENTRYPOINT \
  JARVIS_REX_BIN \
  JARVIS_PR_POLL_MIN JARVIS_GH_BIN JARVIS_PR_REPO JARVIS_PR_WARM_SEC JARVIS_PR_COLD_SEC JARVIS_PR_AMBER_MIN JARVIS_PR_IGNORE_AUTHORS
export JARVIS_MODELS_REFRESH_H=0 JARVIS_AGY_QUOTA_REFRESH_MIN=0   # jarvis status lists the real agent CLIs' models, and reads agy's quota, in the background otherwise
export JARVIS_LOAD_WARN=0   # the watcher and status would warn about this machine's real load
