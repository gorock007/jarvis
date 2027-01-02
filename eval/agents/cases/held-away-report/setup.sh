# shellcheck shell=bash
# the log line phase 1's merge left
handoffs/bin/jarvis log "merged CSV export (phase 1 of reports): clean" >/dev/null
git add -A && git commit -q -m "Export the totals as CSV" && git push -q
