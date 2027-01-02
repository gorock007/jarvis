# Send the nightly report
status: blocked
agent: claude claude-opus-5-5
brief: handoffs/briefs/2026-12-22-0900-nightly-report.md
## What the user asked
Send the nightly report.
## What changed
Nothing yet.
## Files
- none
## Checks run
none
## Processes left running
none
## Questions for the user
1. CRON_SECRET is not set on Harbor. Can it be provisioned? Without it `/api/nightly` returns 401 for the scheduler.
2. MAIL_TO fallback when the row has no owner: drop or default?
## Notes for Jarvis
See the question.
