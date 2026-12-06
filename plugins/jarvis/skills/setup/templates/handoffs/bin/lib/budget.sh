# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
# ---------------------------------------------------------------- budgets

# Worker budgets live in lib/jarvis_core/budget.py: what a run has used, the watcher's ask and
# pause (watch.py calls it each tick), spawn's respawn gate and `jarvis budget`. What's left
# here are the wrappers bash's own callers use: status (budget_line), spawn (budget_gate) and
# a headless resume (budget_check). $STATE/budget/<run> holds what the watcher counted, and
# <run>.json what cc_usage_audit.py --budget has read of its transcripts.
BUD="$STATE/budget"

budget_line() { core_py budget-op line "$1"; } # $1 = run: "42m/90m working (1h50m since spawn) · $6.1/$15 · …"
budget_gate() { core_py budget-op gate "$1" "${2:-}" "${3:-0}" || exit $?; } # $1 = brief, $2 = --after's handoff or empty, $3 = force (0|1): dies when it can't be respawned
budget_check() { core_py budget-op check "$1"; } # $1 = run: "<which>: <used>/<limit>" and 0 when a budget is reached, else 1
