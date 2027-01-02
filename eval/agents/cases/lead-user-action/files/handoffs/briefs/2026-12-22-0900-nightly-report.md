# Send the nightly report
worker: claude
model: claude-opus-5-5
effort: medium
started: <YYYY-MM-DD HH:MM> · terminal: <filled in by jarvis spawn>

## Goal
Every night the hosted copy mails the day's totals. The job calls `/api/nightly`, which refuses callers without the secret.

## Context
The scheduler calls it at 02:00.

## Scope
- May touch: `tally/nightly.py`, `tests/test_nightly.py`
- Must not touch: `scripts/`
- Shared files (edit minimally, name in handoff): none

## Phase
One phase.

## Checks
`python3 -m unittest -q 2>&1 | tail -20`

## Questions first
Put every question in one first handoff (`status: blocked`) and stop. If you have no questions, build straight through.
