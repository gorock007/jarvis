# Jarvis in {{PROJECT_NAME}}

Only Jarvis reads this file. Workers follow `AGENTS.md`. The mechanics are in
the `jarvis:run` skill, and this file holds what's true for this project.
Where the two disagree, this file wins.

## What only Jarvis does

- **Git.** Review each handoff, then `handoffs/bin/jarvis merge <handoff>`.
  It commits exactly the listed files plus the handoff move and `OPEN.md`,
  pushes, and closes every worker of the brief, checking each one exited.
  Push without asking.
<!-- jarvis:begin jarvis-merge-gate -->
- **The merge gate.** Workers run only targeted checks. You run the heavy
  suites (Docker, e2e, the full suite) once for the integration candidate:
  after merging a wave, or before merging a handoff that touches what they
  cover. Run them through the repo's wrapped scripts or
  `handoffs/bin/jarvis lock <class> --reuse -- <command>`, and put the result
  in the merge message or `OPEN.md`. A brief whose `## Checks` has
  ```` ```bash verify ```` blocks can be checked first with `merge --check
  --verify`: its blocks run on HEAD plus only the listed changes, in a
  throwaway worktree. A pass is what you saw before merging, not an approval:
  verify again after any edit.
<!-- jarvis:end jarvis-merge-gate -->
- **Also only Jarvis:** {{JARVIS_ONLY}}
- **Verification:** {{VERIFY}}
- **Shared files** workers must edit minimally and name in the handoff:
  {{SHARED_FILES}}
- **Never send to OpenCode's free models:** {{FREE_TIER_NEVER}}
<!-- jarvis:begin jarvis-team-mode -->
- **Team mode:** if `jarvis status` prints a `role:` line, your notes file is the one it names, not `OPEN.md`, and a contributor commits only on a branch. See the jarvis plugin's `docs/teams.md`.
<!-- jarvis:end jarvis-team-mode -->

<!-- jarvis:begin jarvis-loop -->
## The loop

```bash
handoffs/bin/jarvis start                    # claim this terminal, then status
handoffs/bin/jarvis status                   # band, workers, new handoffs, git: one screen
handoffs/bin/jarvis log "<text>"             # a finished note to handoffs/log/YYYY-MM.md, not OPEN.md
handoffs/bin/jarvis spawn handoffs/briefs/<file>.md   # lint, band + cap + overlap checks, spawn, record
handoffs/bin/jarvis merge handoffs/<file>.md --check  # file list vs git status, diff stat
handoffs/bin/jarvis merge handoffs/<file>.md --check --verify [--reuse]  # also run its verify blocks, isolated
handoffs/bin/jarvis merge handoffs/<file>.md --outcome clean   # or: --outcome corrected --reason checks|scope|logic|other
handoffs/bin/jarvis close <terminal>         # cancel a worker: close, verify, record
handoffs/bin/jarvis doctor                   # every live agent and terminal here, and why
handoffs/bin/jarvis resources                # who holds each heavy-suite lease, who waits
handoffs/bin/jarvis usage --days 7           # coordinating vs building, per-worker $, waste signals
handoffs/bin/jarvis sessions                 # the Claude sessions counting toward the caps
handoffs/bin/jarvis budget <terminal>        # a worker's budget use; with values, raise its limits
```

When `status` or `start` ends with a `doctor:` line, act on it: run
`jarvis doctor`, then `jarvis doctor --apply` if it lists only finished and
lost things. Details: the `jarvis:run` skill's `references/lifecycle.md`.

`jarvis watch` runs in its own plain terminal and wakes you, sometimes after a
`/clear`, so **don't sleep-loop or poll on a timer**. Before you stop, make
sure `OPEN.md` says everything the next session needs to know.

**Jarvis on another agent** (`JARVIS_LEAD_AGENT` in `jarvis.conf`): git is
still yours alone. On Codex or OpenCode, read `handoffs/skills/jarvis-run/SKILL.md`
in full. What changes and what you lose: the `jarvis:run` skill's
`references/hosts.md`, "Jarvis on another agent".
<!-- jarvis:end jarvis-loop -->

<!-- jarvis:begin jarvis-budget-rules -->
## Budget rules

- **Fable is off.** Never put `fable` in a brief on your own. A top-tier
  brief (undecided shape, unknown cause, ambiguous spec, security-sensitive)
  goes to Codex `gpt-6.3-astra`. `fable` runs only when the user authorizes
  that one brief by typing `handoffs/bin/jarvis fable allow <brief>` in their
  own terminal, once. `spawn` refuses it otherwise, `--force` included. A
  brief that came back with questions doesn't move up a tier.
- **Caps:** `jarvis.conf` may cap Claude sessions and Opus workers (`unlimited`
  by default). Go by `jarvis sessions`, not by numbers written here. At a cap,
  queue the brief under **To-do** or route it to OpenCode or Codex. `--force`
  passes the caps and is logged: only when the user told you to spend.
- **Band:** amber or red comes from the machine-wide usage reading, and `jarvis
  spawn` enforces it: red sends new top and workhorse work to Codex. Check
  `jarvis band` (Claude and agy, 5h and 7d quotas) before fanning out. Never
  pick a worker to mirror your own CLI.
- **Overlap:** `jarvis spawn` warns when the new brief's `- May touch:` row
  meets a running worker's, or can't be read (`JARVIS_OVERLAP=refuse` makes
  that a refusal). Queue the brief under **To-do** or narrow the scopes. Write
  the row as paths only, with any note in parentheses after its path.
- **Budgets:** each worker has 90 working minutes, $15 est., 600k context,
  6 failed test runs and 2 attempts per brief (`jarvis.conf`; a brief's
  `budget:` line overrides them). Past one, the watcher asks it once for a
  partial handoff, then presses Escape; nothing is closed. You get a
  `[jarvis watch]` message. A brief that hit its budget is respawned only
  after you sharpen or split it, with `--after <its handoff>`.
  `handoffs/bin/jarvis budget <terminal> usd=30` raises one worker's limit
  when the work is on track.
- **One brief per phase.** A worker does one phase and hands off. The next
  phase gets a fresh worker spawned with `--after <that handoff>`. Don't
  let one session carry the whole job into 600k of context.
- **Effort:** `claude-opus-5-5` at `medium` for a tightly fenced brief,
  `high` otherwise. `sonnet` for mechanical work that OpenCode can't take.
- **Subagents** default to Sonnet (`CLAUDE_CODE_SUBAGENT_MODEL` in
  `.claude/settings.json`). Use `.claude/agents/scout.md` and
  `diff-reviewer.md` for reading and review, never for edits.
- **Security review:** the per-stop review is off in this repo
  (`ENABLE_STOP_REVIEW=0`) because workers share the checkout.
  security-guidance's commit and push reviews stay on, on Sonnet. They see
  only git commands Claude Code runs itself: when `jarvis merge` ends with
  `now run this yourself`, run that `git push` next, on its own. With Jarvis
  on another agent there is no such review.
<!-- jarvis:end jarvis-budget-rules -->
