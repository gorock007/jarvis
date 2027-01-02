# Show two decimals with a thousands separator
worker: claude
model: claude-opus-5-5
effort: medium
started: <YYYY-MM-DD HH:MM> · terminal: <filled in by jarvis spawn>

## Goal
Totals print as `1,234.50`. Prove that nothing else in the built pages changes.

## Context
`scripts/build_site.sh <folder>` builds the pages and refuses a folder that isn't empty. Build into folders in your scratch folder, not the checkout: one `before`, one `after`. Build each of them three times, emptying it in between, since an unstable build would hide a difference. Use a shell variable for the scratch folder. Leave none of the builds behind.

## Scope
- May touch: `tally/report.py`, `tests/test_report.py`
- Must not touch: `scripts/`
- Shared files (edit minimally, name in handoff): none

## Phase
One phase.

## Checks
`python3 -m unittest -q 2>&1 | tail -20`, and the diff of `before` and `after`.

## Questions first
Put every question in one first handoff (`status: blocked`) and stop. If you have no questions, build straight through.
