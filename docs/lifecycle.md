# Worker lifecycle and heavy checks

**Workers end when they're done.** Every spawn leaves a run record in
`handoffs/.jarvis/runs/`. `jarvis merge` closes every worker of the brief,
then checks that the terminal is gone and the agent exited. A survivor is
stopped, with its identity checked again first. Every failure is printed on
the merge line. `jarvis close` cancels a worker the same way.

**`jarvis doctor` explains what's still alive**: every agent process and
terminal in this checkout, with the run and brief that own it. `--apply`
ends only the finished and lost ones Jarvis recorded, and logs each action
in `handoffs/.jarvis/audit.log`. Unknown terminals and other sessions are
never touched. `jarvis status` ends with a `doctor:` line when there's
something to act on.

**Workers have budgets.** Each running Claude worker gets 90 working
minutes (time its screen changed), about $15 of estimated cost, 600k of
context, 6 failed test runs and 2 attempts per brief. Codex, OpenCode and agy
workers get minutes and attempts. Past one, `jarvis watch` types a single
message into the worker's terminal asking for a partial handoff. If it keeps
working with none after 10 minutes, the watcher presses Escape and wakes
Jarvis. **Nothing is ever closed or signalled**: a worker's edits are
uncommitted in the shared checkout. A brief can set its own limits with a
`budget: min=120 usd=25 ctx=350k tests=8 attempts=3` header line, and
`jarvis budget <terminal> usd=30` raises one running worker's limit. A brief
that hit its budget, or has used its attempts, is refused on respawn until
Jarvis sharpens or splits it and spawns with `--after` its handoff
(`--force` passes this and is logged). `jarvis status` shows each worker's
use on one line.

## Worker worktrees

By default every worker edits the one shared checkout. A brief with
`worktree: yes` (or `jarvis spawn --worktree`) gives its worker **a git worktree
of its own**, made from HEAD outside the checkout, so two workers whose scopes
meet can run side by side. They meet at merge instead of on disk. A scope
overlap with a tree worker is only a note at spawn, never a refusal. Which hosts
and agents support it: [hosts](hosts.md#hosts-and-agents).

- **Merge** takes the listed files from the tree. When HEAD hasn't touched them
  since the tree's base, they go in as they are. When it has, a clean 3-way
  merge combines them. A **conflict** merges nothing, keeps the listed changes as
  `changes.patch`, and prints the `jarvis spawn <brief> --after <handoff>
  --attach <changes.patch>` line that redoes the work on a fresh tree.
  `--force` never passes a conflict, a commit in the tree, or a listed file
  with uncommitted changes in the main checkout. A brief with several tree
  runs needs `--run <id>`. After the commit, the tree's other changes are saved
  as a patch and the tree is removed.
- **`jarvis close`** removes a clean tree and keeps one with changes, with a
  patch, for `spawn --after` to continue in. `--drop-worktree` removes it anyway,
  but never while a process still runs there.
- **`jarvis doctor`** sorts the trees into `active`, `kept`, `finished`,
  `orphan`, `missing` and `stray`. `--apply` removes the finished and orphaned
  ones, and kept ones after `JARVIS_WORKTREE_KEEP_DAYS` (7), each archived
  first. It cleans up after missing ones. Strays are left for you to look at.
- **`jarvis status`** shows each tree under its worker, and flags a handoff
  written inside a tree instead of the main checkout's `handoffs/`.

Trees live under `JARVIS_WORKTREE_DIR` (empty: `~/.jarvis/worktrees`). Spawn
refuses until `handoffs/bin/` and `.claude/settings.json` are committed as they
are, because the tree runs the committed install.

## Headless workers

On the built-in `headless` host there is no terminal or live screen, so a few
lifecycle rules differ:

- **Logical run (`hl-…`) vs invocation.** A worker's ID is its run (`hl-<16
  hex>`), which outlives individual CLI processes. Each `jarvis send` after a
  turn exits starts the next **invocation** on the same saved conversation, run
  record and budget. An exited run stays open and readable until `jarvis merge`
  or `jarvis close`.
- **Active-time budgets.** `min` counts only the seconds the worker's CLI
  actually ran (summed across invocations by its supervisor), so time spent
  exited waiting for answers adds nothing. Claude transcripts still feed `usd`,
  `ctx` and `tests` (missing transcripts warn rather than reading `$0`); Codex,
  OpenCode and agy report `USD/context/test budgets unavailable for this CLI`.
- **SIGINT pause and `pause_failed`.** Because a running headless turn refuses
  messages as `busy`, a mid-turn budget hit alerts Jarvis that the ask couldn't
  be delivered (and an already-exited run starts no new turn for the ask).
  After the grace period (`JARVIS_BUDGET_GRACE_MIN`), if the CLI is still
  running with no handoff, the watcher sends one verified SIGINT (`jarvis
  send <run> --keys esc`). The run is marked `paused` only if the CLI and its
  recorded processes exit within 5 seconds; otherwise it records `pause_failed`
  naming what is still alive, with no TERM/KILL escalation.
- **Close vs merge and leftovers.** The supervisor polls and records descendant
  processes (PID, start time, UID, parent) every 250 ms and re-checks identity
  before any signal. `jarvis merge` passes `--keep <pid>:<start>` so processes
  declared under **Processes left running** survive the merge, while
  `jarvis close` cancels the entire recorded tree. Descendants that double-fork
  and detach before the first 250 ms poll are never recorded: `jarvis doctor`
  and `jarvis leftovers` report them as unverified rather than killing them.
- **`jarvis doctor`.** An exited headless run waiting for review or a reply is
  treated as open (`exited`), **not** lost. Doctor separates `active`,
  `exited`, `orphaned` (supervisor gone, CLI alive), `unknown` (vanished with
  no result), `closing` (left processes; close again), `finished` and `missing`
  runs, and `--apply` never stops a running invocation just because a handoff
  exists.

**Heavy suites take turns.** Workers run targeted checks (unit tests, lint,
typecheck) freely. Suites your repo marks heavy (Docker, e2e, the full
suite) run only under a lease shared by every process on the machine. Wrap
them where they're declared, and every caller queues: any agent, you, CI.

```json
"test:docker": "handoffs/bin/jarvis lock docker -- vitest run --project docker"
```

Setup proposes these wrappers and edits your scripts only on your yes.
`--reuse` reports a pass on the identical tree instead of running it again.
Jarvis runs the heavy suites once per integration, before or after merging,
and records the result.

| Command | What it does |
| --- | --- |
| `jarvis close <terminal> [--drop-worktree]` | Cancel a worker: close, verify it exited, record; `--drop-worktree` also removes its kept worktree |
| `jarvis doctor [--apply \| --quiet]` | What's alive in this checkout and why; `--apply` ends the finished and lost ones |
| `jarvis budget <terminal> [usd=N …]` | A worker's budget use; with values, raise its limits (logged) |
| `jarvis sessions` | The Claude sessions counting toward the caps, machine-wide |
| `jarvis lock <class> [--wait <sec>] [--reuse] -- <command…>` | Run a command only while holding its class's lease; waiters queue in order |
| `jarvis resources [--json]` | Who holds each lease, who's waiting, stored passes |

Details, settings and limits:
[`lifecycle.md`](../plugins/jarvis/skills/run/references/lifecycle.md).
