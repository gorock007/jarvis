# <one-line task title>
<!-- jarvis:begin brief-template -->
worker: claude | codex | opencode | agy
model: <claude-opus-5-5 | sonnet | haiku | gpt-6-astra | gpt-5.6-sol | gpt-5.6-terra | gpt-5.6-luna | gemini-4-neon-high | fable (only after the user ran `jarvis fable allow` for this brief)>
  # `jarvis models` lists the current IDs; note the reason when a cap or the band changed the choice, e.g. `claude-opus-5-5 (Opus cap full; was sonnet)`
effort: <low | medium | high | xhigh>
budget: <optional, overrides jarvis.conf: min=120 usd=25 ctx=350k tests=8 attempts=3>
started: <YYYY-MM-DD HH:MM> · terminal: <filled in by jarvis spawn>
  # A fix to a GitHub PR runs in a tree pinned to its verified head (jarvis:run references/pr-watching.md);
  # jarvis merge refuses these handoffs. Give all three, each at the start of its line, without "  # ":
  # worktree: yes
  # worktree-purpose: pr-fix
  # worktree-base: <full SHA that refs/jarvis/pr/<N>/head points at>


## Goal
<what done looks like for THIS phase, in one paragraph>

## Context
<decisions already made, files to read first, the previous phase's handoff in handoffs/merged/>

## Scope
- May touch: <paths, comma-separated: `src/a.py`, `src/lib/` (a folder), `test/*.py`, or none; a note goes in parentheses after its path>
  # `jarvis spawn` compares this row with every running worker's; prose around a path makes the scope unknown
- Must not touch: <paths>
- Shared files (edit minimally, name in handoff): <paths>

## Relevant lessons
<optional; Jarvis pastes the output of `jarvis lessons select --audience brief --paths-from <may-touch file>` here, or drops the section when it prints nothing>

## Phase
<one phase. A job with several phases gets one brief per phase; the next one
is spawned with `jarvis spawn <brief> --after <this handoff>`>

## Checks
<targeted checks for what this phase touches, output filtered: `pytest -q tests/x 2>&1 | tail -30`.
A heavy suite (Docker, e2e, full) only through its wrapped script or
`handoffs/bin/jarvis lock <class> --reuse -- <command>`, and only if this phase needs it.
Each command `jarvis merge --check --verify` should run goes in a block of its own:>

```bash verify class=light timeout=300
<command that proves done>
```

## Questions first
Put every question in one first handoff (`status: blocked`) and stop. After
the answers arrive on your terminal, finish this phase without stopping
again. If you have no questions, build straight through.
<!-- jarvis:end brief-template -->
