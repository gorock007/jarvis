# Lifecycle and locks — how workers end, how long they run, and how heavy checks share the machine

Three problems, one file. A worker that finished can stay alive: its agent CLI
sits at a prompt in a terminal nobody closes, and it no longer counts toward
the Claude cap. And workers can't see each other's heavy commands: three of
them once ran the same Docker test suite at once, and the machine stalled.
And a worker that has gone wrong keeps spending: 67% of worker spend once
happened past 150k of context, and one brief was respawned again and again
without anyone changing it.

The fixes:

- **Lifecycle.** Every spawn leaves a run record. Merge and close end the
  worker and check that it's gone. `jarvis doctor` explains everything still
  alive.
- **Budgets.** Each worker has limits on working time, estimated cost,
  context, failed tests and attempts. Past one, it is asked for a partial
  handoff, and a brief that blew its budget isn't respawned unchanged.
- **Locks.** A heavy command runs only while it holds a lease for its class.
  The lease is shared by every process on the machine.

```bash
handoffs/bin/jarvis close <terminal> [--drop-worktree]  # cancel a worker: close, verify, record
handoffs/bin/jarvis doctor [--apply | --quiet]     # what's alive in this checkout, and why
handoffs/bin/jarvis budget <terminal> [usd=N ...]  # a worker's budget use; with values, raise its limits
handoffs/bin/jarvis lock <class> [--wait <sec>] [--reuse] -- <command…>
handoffs/bin/jarvis resources [--json]             # who holds each lease, who's queued
handoffs/bin/jarvis merge <handoff> --check --verify [--reuse]  # run the brief's verify blocks, isolated
```

## Who owns what

On every host the terminal is the boundary. On Superset the chain is: the
host's terminal → a login shell → the agent CLI → each command the agent
runs. tmux and Ultron have the same shape.

Jarvis acts only on what it can show it started:

- a run it recorded,
- whose identity it checked again just before acting.

Everything else is reported and left alone: terminals it didn't open, Claude
sessions that aren't workers, other repos' processes.

## The run registry

`jarvis spawn` writes one small file per worker: `handoffs/.jarvis/runs/<run>`.
The run id is the host's terminal id. The file holds `key: value` lines:

```
run: t1
brief: handoffs/briefs/2026-10-27-0100-a.md
agent: claude
model: sonnet
effort: low
host: fake
spawned: 1793085162
state: merged
ended: 1793085170
reason: merged e8fe75f
outcome: closed t1
```

`state` is `running`, `merged`, `closed` or `lost`. That's the whole state
machine. Whether a process is alive, busy or idle is never stored. It's read
from `ps`, Claude Code's session records and the host's terminal list at the
moment of asking. A stored copy of that would only go stale.

Spawn also writes the terminal into the brief's `started:` line. It inserts
the line when the brief has none. A brief without that line used to leave
its worker with no record, and merge then had nothing to close.

If the brief already has a `running` run, spawn warns. Merge closes every
worker of a brief, so it names the `jarvis close <id>` for the old one.

Every close, signal and lost-marking is one line in
`handoffs/.jarvis/audit.log`:

```
2026-10-27T07:12:50Z close run=t1 brief=handoffs/briefs/2026-10-27-0100-a.md terminal=t1 result=ok
2026-10-27T07:12:59Z lost run=t4 brief=handoffs/briefs/2026-10-27-0100-c.md terminal=t4 result=marked lost
```

The actions are `close`, `signal`, `list` and `lost`. Three more record the
times Jarvis was told to go past a limit, each with `result=`:

```
cap-force run=- brief=handoffs/briefs/… cap=global n=4 limit=4 band=green result=passed
budget-force run=- brief=handoffs/briefs/… runs=3 attempts=2 budget=reached result=passed
budget-raise run=t3 brief=handoffs/briefs/… limits=usd=30 result=set
```

`cap-force` is `jarvis spawn --force` past a Claude cap, `budget-force` is
`--force` past the respawn gate, and `budget-raise` is `jarvis budget` with
values. Fable has its own log, `~/.jarvis/fable/audit.log`: every `allow`,
`deny`, `consume`, `revoke` and `backstop`, with the brief and the run. It
lives outside the repo, since the authorization is the user's.

## Ending a worker

**Merge** closes every `running` run of the brief. For a brief spawned before
the registry existed, it also closes the terminal in its `started:` line or
its OPEN.md entry. Then, for each run:

1. It notes the run's agent processes. A Claude session belongs to the run
   when the prompt hook recorded it in that terminal, or when its transcript
   names the brief.
2. It asks the host to close the terminal, and keeps the error if there is one.
3. It waits up to `JARVIS_STOP_GRACE` seconds (10) for the terminal to leave
   the host's list and the noted processes to exit.
4. A survivor is stopped with TERM, then KILL after 10 s, when
   `JARVIS_REAP=1`. Its pid and start time are checked again before each
   signal. With `JARVIS_REAP=0` it is only named, with the `kill` to run.
5. It writes `state`, `ended`, `reason` and `outcome` to the run record.

`merge --outcome clean|corrected|escalated|respawned` also writes
`merge_outcome` (and, for `corrected`, the required `--reason
checks|scope|logic|other` as `merge_reason`) to each of those runs, with one
`merge-outcome` line in `audit.log`. Each watcher wake-up is one line in
`handoffs/.jarvis/watch.log` (time, woke|cleared|nojarvis, reasons, event
count), which `jarvis usage` counts. The watcher holds events for
`JARVIS_BATCH_SEC` (60) after the first one and then sends them as one
message, so a burst is one line and one Jarvis turn; `0` sends at once.

`JARVIS_FASTPATH="trust edit nudge"` answers Codex folder trust and Claude's
single-edit Yes only for an unambiguous path inside May touch and outside
Must not touch, `.claude/`, `.git/`, root `handoffs/` (except an identified,
explicitly listed handoff from this run), settings, env and credential files.
Unknown or truncated paths and command approvals wake Jarvis. A frozen worker
with no handoff gets one nudge after `JARVIS_STALL_MIN`, then wakes Jarvis if
still frozen for another interval. A worker that is mid-turn (last hook event
`working`) gets no nudge, since typed text only queues there; it wakes Jarvis
once its screen has been frozen `JARVIS_BUSY_STALL_MIN` (45). Remove a word to disable it; `""` disables
all three. Actions log `auto` with trust/edit/nudge in `watch.log` plus their
run, brief and path/prompt and key in `audit.log`; they never enter the batch.
`jarvis usage` counts only woke/cleared as wake-ups and reports auto-handled
trust, edit and nudge totals separately.

Every failure is on the merge line, never swallowed:

```
merged e8fe75f · 1 files · not pushed · closed t1 · OPEN.md updated in the same commit
```

Other outcomes read `close FAILED for t1: <the host's error>`,
`worker pid N didn't exit on close: stopped (TERM)`, or
`terminal t1 still listed after 10 s`. Merge stops the worker's leftover
processes only when every close succeeded.

`merge --keep-open` closes nothing, and the run stays `running`:

```
--keep-open: nothing closed; still open: t3 . Later: handoffs/bin/jarvis close <terminal>
```

Doctor counts that worker as running, not finished, so it won't nag. End it
with `jarvis close` when the follow-up is done.

**`jarvis close <terminal>` is cancel.** It runs the same close, wait and
verify as merge, and records the run as `closed`. It drops the worker from
OPEN.md only when the close worked. It refuses Jarvis's own terminal.

```
$ handoffs/bin/jarvis close t2
closed t2 · dropped it from Running workers
$ handoffs/bin/jarvis close t2
close FAILED for t2: Error: terminal t2 not found          # exit 1
```

Merge doesn't ask the agent to exit first. An LLM is not a reliable
acknowledgement, and asking costs a turn. The handoff is the agent's "done".
Closing the terminal is the one way to end it that always works.

## Worker events

A worker's own hooks tell the watcher what state it is in, so it doesn't
have to guess from the screen. Each event is one line in
`handoffs/.jarvis/events/<brief>.jsonl` (the brief's file name without
`.md`):

```
{"t":1762345678,"kind":"stop","run":"%7","detail":"Done; handoff written."}
```

`t` is the epoch, `run` the writer's run (below) and `detail` one line of at
most 200 characters. Nothing is printed and the command always exits 0, so a
hook can't block a prompt or a stop.

**What writes them**

- **Claude Code**, on every host: the hooks in the settings template
  (`UserPromptSubmit`, `Stop`, `Notification`, `SessionEnd`) run
  `jarvis hook event <kind>`.
- **Codex, on tmux only**: the launch script defines a `codex()` function
  that adds per-run `-c hooks` for `UserPromptSubmit`, `Stop`,
  `PermissionRequest` and `SessionEnd`, next to the user's own hooks and
  `notify`.
- **OpenCode, on tmux only**: a plugin, `handoffs/.jarvis/launch/opencode-events.js`,
  added through `OPENCODE_CONFIG_CONTENT` (OpenCode adds its plugin list to
  the user's). The launch script writes the `ended` event itself after
  `opencode` exits.

**Kinds**

| Kind | Meaning | From |
| --- | --- | --- |
| `working` | a prompt was submitted | Claude `UserPromptSubmit`; Codex `UserPromptSubmit`; OpenCode busy |
| `stop` | the turn finished (`detail`: its last message) | Claude and Codex `Stop`; OpenCode idle |
| `permission` | waiting at an approval prompt | Claude `permission_prompt`; Codex `PermissionRequest`; OpenCode `permission.asked` |
| `waiting` | waiting for the user's input | Claude `idle_prompt`, `agent_needs_input`, `elicitation_dialog`, `elicitation_url_dialog`; OpenCode `question.asked` |
| `ended` | the session ended (`detail`: its reason) | `SessionEnd`; OpenCode and agy: the launch script |

Any other Claude notification type writes nothing. A `SessionEnd` with reason
`clear` or `resume` writes nothing either: the terminal goes on in a new
session. OpenCode events come from the root session only. Codex has no idle
or waiting event, and its `Interrupt` isn't mapped.

**Who counts as a worker.** `JARVIS_ROLE=worker` with `JARVIS_BRIEF` set.
On tmux and Rex the launch script sets both for Claude, Codex, OpenCode and
agy workers, and `JARVIS_RUN` too: the window's pane id on tmux, the
`$REX_BLOCK` id without its `block:` prefix on Rex. On Superset and Ultron
there is no launch script of ours: the hook finds the run record named after
`$SUPERSET_TERMINAL_ID` or `$ULTRON_SESSION_ID`, which must say `agent: claude`,
`state: running` and a brief, and writes that id as `run`. A Claude worker on
Rex without the launch script's variables falls back the same way, with
`$REX_BLOCK` without its `block:` prefix. Jarvis's own
terminal has no such record, so its hooks do nothing. `run` is empty when
`JARVIS_ROLE=worker` is set without `JARVIS_RUN`.

**What the watcher does.** For each running worker it reads the last line
whose `run` is that worker's own and whose `t` is not before its spawn, so a
respawn starts clean and the old worker's late `ended` doesn't count. A line
with an empty `run`, or none (an event file from an older `jarvis`), counts
for no run, and that worker keeps the screen path. The usage-limit check
still reads the screen, for an ended worker too.

- **`ended`**, with no handoff for the brief written since the turn began
  (its last `working` event, else its spawn): "worker X ended without a
  handoff — read its terminal", once. No prompt or stall check after it.
- **`permission`**: goes through the prompt path once, even when the screen
  doesn't match a prompt pattern: the trust/edit auto-answer if
  `JARVIS_FASTPATH` allows it, else the "waiting at a prompt" event. After
  that the screen decides, because answering fires no new event.
- **`stop` or `waiting`**: a stall once both the event and the screen's last
  change are `JARVIS_STALL_MIN` old, with no handoff since the turn began.
  So a worker that woke on its own (whether a background job fires a prompt
  hook is unverified) is not nudged while its screen changes. Then the usual one nudge, and after another interval "worker X
  finished its turn N min ago (hook event: stop|waiting) and has no handoff
  — read its terminal". A fresh stop raises nothing.
- **`working`**: the worker is mid-turn, and a frozen screen is normal there
  (a long tool call or think). Once both the event and the screen's last
  change are `JARVIS_BUSY_STALL_MIN` (45) old, with no handoff since the turn
  began: "worker X has been mid-turn N min (last hook event: working) with a
  frozen screen and no handoff — read its terminal", once per event, with no
  nudge (text typed into a busy agent only queues). Logged `source stall:busy`.
- **No events, or another agent**: the frozen-screen check, as before.

Each raised or auto-handled event also writes a line to `watch.log` naming
what raised it: `<UTC time>`, a tab, `source`, a tab, `<kind>:<event|screen>`,
a tab, `1`. The tags are `ended:event`, `prompt:event`, `prompt:screen`,
`stall:event`, `stall:screen`, `nudge:event`, `nudge:screen`, `edit:event`,
`edit:screen`, `trust:event` and `trust:screen`. `jarvis usage` doesn't
count these lines.

**Limits**

- On Superset and Ultron a worker's first `working` event can fire before
  spawn has written its run record, and is lost; the next event is not.
- Codex and OpenCode workers on Superset and Ultron write no events: those
  hosts launch them, so they keep the screen path.
- Codex runs per-run hooks only with `--dangerously-bypass-hook-trust`, which
  the built-in `JARVIS_AGENT_codex` passes. A line without it, or one that
  starts `codex` through `exec` or an absolute path, skips the wrapper and
  keeps the screen path. With `OPENCODE_CONFIG_CONTENT` already set, so
  does OpenCode. With the built-in line Codex never asks for approval, so
  `permission` is not expected from it.
- A tmux worker spawned before its `jarvis` was upgraded has no
  `JARVIS_RUN`, so its lines have an empty `run` and count for nothing until
  it is respawned.
- An OpenCode `stop` has no detail, and a crash of its whole window writes no
  `ended`.
- Claude's `Notification` payload was never captured from a live permission
  prompt; its field names (`notification_type`) come from Claude Code's hooks
  reference.
- The event stall needs the screen to hold still, like the screen path. A
  worker UI that redraws something time-based while idle (a clock, a live
  statusline) is never nudged or woken. Claude Code's own statusline
  re-renders only when messages update, so the template's is fine.
- A truncated multibyte character is possible in `detail` under a C locale.

## Worker budgets

A worker that has gone wrong costs the most when nobody notices. Every
running Claude worker has five limits, and `jarvis watch` checks them on its
ticks. Codex and OpenCode workers have no transcript here, so only the first
and last apply to them. A headless worker counts its minutes differently:
see "Headless workers".

| Limit | Default | Counts |
| --- | --- | --- |
| `min` | 90 | **Working minutes**: watcher ticks in which the worker's screen changed. A worker idle at its prompt, such as one waiting for answers, adds nothing. |
| `usd` | 15 | An API-equivalent estimate of its transcripts, subagents included (list prices, not a bill) |
| `ctx` | 600000 | The context of its last turn |
| `tests` | 6 | Failed test runs, counted as `jarvis usage` counts them: a failed Bash call with a segment that starts with a test runner (`pytest`, `npm test`, `go test`, `make check`, a `*test*.sh` or `*_test.py` script…), wrappers such as `cd x &&`, `timeout`, `jarvis lock … --` or `bash` stripped; `shellcheck`, `bash -n`, `grep` or `cat` on a test file doesn't count |
| `attempts` | 2 | Runs of one brief, in any state: a per-brief limit, checked at spawn |

A brief overrides the defaults with a line in its header, above the first
`##`:

```
budget: min=120 usd=25 ctx=350k tests=8 attempts=3
```

**Step 1, the ask.** The first limit a running worker reaches (in the order
min, usd, ctx, tests), with no done or partial handoff for its brief yet,
makes the watcher type one message into its terminal: `[jarvis] Budget
reached (usd: $16.2/$15). Stop the current approach now. Write your handoff
with status: partial …`. It happens once. Jarvis is woken with `worker <id>
hit its usd budget — asked for a partial handoff`.

**Step 2, the pause.** `JARVIS_BUDGET_GRACE_MIN` (10) minutes after the ask,
if no handoff has landed and the screen is still changing, the watcher sends
Escape. That interrupts the agent and nothing more. Jarvis is woken with
`worker <id> paused over budget, no handoff — read its terminal`. A host
that takes no keys (an Ultron chat session) records `pause_failed` and wakes
Jarvis to read the terminal instead.

**A worker is never closed or signalled over budget.** Its edits are
uncommitted in the shared checkout. Jarvis decides what happens next: wait for
the partial handoff, send a nudge, or raise a limit with `jarvis budget
<terminal> usd=30` when the work is on track. That merges the values into
the run's limits, re-arms the ask and the pause, and writes a `budget-raise`
line. `attempts=` isn't settable there, since it is per brief. With no values
it prints the budget line. Workers already running when budgets arrive start
counting minutes at zero, but their cost and context are read from the
whole transcript, so one can be asked on the first tick.

**The respawn gate.** `jarvis spawn` refuses a brief when any of its runs
reached a budget, or when it already has `attempts` runs. The refusal names
the run and the limit and points at the latest handoff: sharpen or split the
brief, then respawn with `--after` that handoff. `--after` passes the gate
only with a handoff whose `brief:` is this brief and that was written after
the brief's latest run was spawned. `--force` passes it too, and writes
`budget-force`. The gate runs before the cap claim and any Fable
authorization is used, so a refusal costs neither.

`jarvis status` shows each running worker's use on one line:

```
      budget: 42m/90m working (1h50m since spawn) · $6.1/$15 · ctx 180k/600k · tests 1/6
```

An item over its limit says `(over)`, followed by `asked for a partial
handoff HH:MM` or `paused HH:MM`. `jarvis usage` counts these runs under
"over budget".

## Headless workers

A headless worker has no terminal to close and no screen to read, so a few
rules above change. `references/hosts.md`, "headless", has the commands.

**Run and invocation.** The run id is `hl-<16 hex>`. The run record keeps
its usual `state` (`running` until merge or close) and adds four summary
keys: `headless_invocation`, `headless_phase`, `headless_exit` and
`headless_log`. Whether a process is alive is separate. A run whose CLI
exited is still `running`, readable and listed, waiting for review or a
reply, just as a tmux window stays open; it isn't lost. Each `jarvis send`
starts the next invocation in the same run. The detailed state lives under
`handoffs/.jarvis/headless/<run>/`: `current.json` (phase `starting`,
`running`, `exited`, `interrupted`, `closing` or `closed`), and one folder
per invocation with its request, output, result and owned processes.
Every file there is private (0700/0600) and git-ignored. `jarvis status`
shows the invocation, `running pid` or `exited (code)`, the handoff,
whether a reply can resume it, the log path and the log's last four lines.

**Budgets.** `min` counts the seconds the worker's CLI was actually
running, silent thinking included, summed over its invocations. Time spent
exited, waiting for answers, adds nothing. The watcher stores what it last
counted and adds only the difference, so a restart or a second status
never counts twice. Time while the supervisor was gone is unknown and isn't
charged. For a Claude worker `usd`, `ctx` and `tests` come from its
transcript as before, kept across replies; the cost the CLI prints itself
is only a diagnostic and is never added. For Codex, OpenCode and agy the
budget line says `USD/context/test budgets unavailable for this CLI`: their
tokens aren't dollars, and a free model isn't $0. A Claude transcript that
can't be found reads unknown, with a warning, never $0.

**The ask and the pause.** The ask is a `jarvis send`. While the CLI is
still running, that is refused as busy; Jarvis is woken and told it
couldn't be delivered. After the grace, the pause is one SIGINT to the CLI
(its pid and start time checked first). It counts as `paused` only once
the CLI and every process it started are seen to exit within five seconds;
otherwise it is `pause_failed`, naming what is still alive. There is no
TERM or KILL over budget. A run that is `paused`, `pause_failed` or over a
limit isn't resumed by `send` or by the watcher's nudge until `jarvis
budget` raises it. A headless pause can't promise a partial handoff.

**Caps.** A headless Claude worker counts against the Claude caps like any
other, from launch until its CLI exits, even past `JARVIS_PENDING_SEC`, and
across repos. A reply that resumes it takes its own slot back; it isn't a
cap exemption. Codex, OpenCode and agy workers stay outside the Claude caps.

**Ownership and close.** While the CLI runs, its supervisor records every
process it starts (pid, start time, user, parent) every 250 ms, and keeps
them when they are reparented. Before every signal it checks the pid's
start time and user again, skips a pid that changed, and never signals a
group or a negative pid. `jarvis close` (and merge) marks the run
`closing`, TERMs the recorded processes deepest first, then the CLI, then
the supervisor; after `JARVIS_STOP_GRACE` it KILLs the survivors when
`JARVIS_REAP=1`, or names them when it's 0. If any is still alive the run
stays `closing` and close can be run again. Logs, requests and the CLI's
own conversation are kept.

`jarvis leftovers` adds a finished headless worker's recorded processes to
what it finds, and `--mine` inside a headless worker covers only what that
worker started, not its CLI or supervisor. Doctor tells apart an exited
invocation waiting for review (not lost), an orphaned one (supervisor gone,
CLI alive: still counted, Jarvis is told) and one that vanished with no
result. `--apply` never stops a running invocation just because its handoff
exists.

**What can escape.** A process that detaches into a new session before the
supervisor's first 250 ms look is never recorded. Jarvis doesn't signal it:
doctor and leftovers may report an `unverified possible leftover` (the
worker's scratch folder in its command line can help find it), and a person
stops it.
Headless is not a container.

## jarvis doctor

`handoffs/bin/jarvis doctor` is read-only. It makes one pass over `ps`,
Claude's session records, the host's terminal list and the registry, and
prints five blocks:

```
agent processes (Claude, in this checkout):
  none
terminals on fake:
  jarvis-t · Jarvis
  t3 · FINISHED but open · 2026-10-27-0100-b · merged
  t99 · unknown (left alone) · "title"
registry:
  run t4 · lost: running, but its terminal is gone and no agent of it is alive · 2026-10-27-0100-c
leftovers:
  none
locks:
  none held or queued here or machine-wide
verification worktrees:
  handoffs/.jarvis/verify/t5/… · run t5 · ORPHANED: its verifier (pid 4242) and watchdog are gone · a registered worktree
act on the FINISHED, lost and ORPHANED ones (nothing else is touched): handoffs/bin/jarvis doctor --apply
```

- **Agent processes** are Jarvis, `worker, running`, `worker, FINISHED` (its
  run is merged or closed, or it has no record and its handoff is in
  `merged/`), or `not a worker (left alone)`. A busy finished worker is
  marked `busy: left alone`. A worker's session in a process that started
  more than 60 s after its run ended (or its handoff went into `merged/`) is
  `resumed after its brief finished (left alone)`: someone reopened the
  transcript later, so it is never counted or signalled, its brief's finished
  terminal is left open, and what it runs is never a leftover.
- **Terminals** are Jarvis, `worker, running`, `FINISHED but open` or
  `unknown (left alone)`. An unknown terminal shows its title when the host
  has the optional `titles` op (see `hosts.md`).
- **Registry** lists `lost` runs: still `running`, but the host doesn't list
  the terminal and no agent of the run is alive.
- **Leftovers** is `jarvis leftovers`' report. **Locks** is `jarvis
  resources`, cut down to held slots and waiting queues of this checkout's
  classes and the machine-wide ones.
- **Verification worktrees** are `merge --verify` attempts under
  `handoffs/.jarvis/verify/`: `running … (left alone)`, `ORPHANED` (its
  verifier and its watchdog are both gone, checked by PID and start time),
  or `left alone — look, then remove it yourself` when the ownership
  manifest can't be trusted or a process of it can't be accounted for. A run
  record stuck at `verify_status: running` with nothing alive is `stale`.
  The block is skipped, at no cost, when there is no verification state.
- **Worker worktrees** are the trees of `worktree: yes` briefs, each
  `active`, `kept`, `finished`, `orphan`, `missing` or `stray` (see Worker
  worktrees). Skipped when there are none.

`--apply` acts on these, in this order, and prints and audits each:

1. A finished run's open terminal: the same close, wait and verify as merge.
   It skips a terminal whose agent is busy.
2. A finished agent whose terminal is gone: TERM then KILL, identity checked
   before each signal. This ignores `JARVIS_REAP`, because `--apply` is an
   explicit request. It skips a busy agent, and does nothing when the host
   can't be asked.
3. A lost run: checked again, then marked `state: lost`.
4. An orphaned verification, under this checkout's `verify` lease (taken
   without waiting; while a verification runs, it reclaims nothing and says
   so): it stops that attempt's own check group, removes only its registered
   worktree, marks the result `interrupted` and the run `verify_status:
   stale`. Audited as `verify-orphan` or `verify-stale`.
5. Worker worktrees that are due: finished, orphaned and missing ones, and
   kept ones older than `JARVIS_WORKTREE_KEEP_DAYS`. Each is archived first,
   and never removed while anything has its cwd there. Audited as
   `worktree-remove` or `worktree-missing`.

```
doctor: closed t3 (2026-10-27-0100-b, finished)
doctor: marked run t4 lost (2026-10-27-0100-c): its terminal is gone and no agent of it is alive
```

Nothing else is ever touched. Unknown terminals and non-worker sessions are
reported, not acted on, and they don't count in the one-liner.

`--quiet` prints that one-liner, or nothing when there's nothing to act on
(it also counts orphaned verification worktrees and stale verify records):

```
doctor: 1 finished terminal open — handoffs/bin/jarvis doctor
```

`jarvis status` ends with it, and so does `jarvis start` (through status).
**When it appears, act on it.** Run `jarvis doctor` and read what it found.
Then run `--apply` if it lists only finished and lost things. A busy finished
worker is a question: is it really done?

Doctor finds Jarvis by the prompt hook's records. In a repo still on an older
`bin/jarvis`, Jarvis shows as `not a worker` until the repo is upgraded,
unless doctor runs from Jarvis's own terminal. It's never acted on either way.

## Heavy checks: who runs what

The policy every template follows:

- **Workers run targeted checks** for what they touched: unit tests, lint,
  the typecheck of their modules. They run them freely and in parallel.
- **Heavy suites** are the ones the repo marks heavy: Docker, e2e, the full
  suite. They run only through the repo's wrapped scripts or `jarvis lock
  <class> -- <command>`. Never bare, and never twice in a row: `--reuse`
  reports a pass on the identical tree instead of running it again.
- **Lock waits are normal.** Wait. Don't work around the lock, and never
  kill the holder.
- **The merge gate.** Jarvis runs the authoritative heavy verification once
  for the integration candidate, under the lock with `--reuse`. That's after
  merging a wave, or before merging a handoff that touches what the heavy
  suite covers. The result goes in the merge message or OPEN.md.

**Enforcement lives in the repo's scripts, not in instructions.** An
instruction can be forgotten. A wrapped script can't be called without the
lease. At setup, and on "update Jarvis in this repo", Jarvis looks for heavy
suites in the project's scripts (docker, compose, testcontainers, e2e,
playwright, "full") and proposes wrapping them:

```json
"test:docker": "handoffs/bin/jarvis lock docker -- vitest run --project docker"
```

It edits the project's scripts only when the user says yes. Every caller
then goes through the lease: any agent, the user, CI.

The checkout is shared. So a suite that writes shared artifacts (build
output, a dev database) gets a lock class of its own, even when it's light
on CPU: two runs at once would corrupt each other's output.

**Machine load.** `jarvis status` adds a line when the 5-minute load average
passes the core count times `JARVIS_LOAD_WARN` (default `1.0`, `0` = off). It
names each selftest of this checkout that is running (`eval/selftest*.sh`,
`eval/*test.sh`, `eval/*_test.py`), its PID and age, and the worker it belongs
to. The watcher wakes Jarvis once per episode, and again only after load has
dropped back under. Status also lists `tmux -L jarvis-selftest-*` servers up
over 60 minutes (killed selftests leave them behind), and the watcher wakes
once per set of them. `jarvis leftovers --selftest-tmux [--stop]` stops one
only if no client is attached and every pane is a plain shell, with `tmux -L
<sock> kill-server`; it lists anything else with the reason and leaves it.

## jarvis lock

```bash
handoffs/bin/jarvis lock <class> [--wait <sec>] [--reuse] -- <command…>
```

A class is `JARVIS_LOCK_<class>="<scope> <capacity>"` in `jarvis.conf`:

- scope `host`: one lease for the whole machine, across every repo
- scope `checkout`: one lease for this checkout only
- capacity: how many may run at once

Built in: `docker="host 1"` (one Docker suite on the machine) and
`suite="checkout 1"`. A conf line overrides them. Class names are `a-z`,
`0-9` and `_`.

Waiters queue in order. A waiter prints a line when it starts waiting, then
one every 60 s:

```
jarvis lock docker: waiting — held by pid 21831 (term 1a2b3c4d, 1s: sleep 3); 0 ahead
```

Exit codes:

- the command's own status (128+signal when it was signalled)
- `75` when `--wait` (default `JARVIS_LOCK_WAIT`, 3600 s) runs out:

  ```
  jarvis lock docker: gave up after 1s — held by pid 21831 (term 1a2b3c4d, 2s: sleep 3); 0 ahead. Wait longer with --wait <sec> or JARVIS_LOCK_WAIT
  ```

- `2` for a usage error, or an unknown or malformed class. The command
  isn't run:

  ```
  jarvis lock: no lock class 'e2e'. Add one to handoffs/jarvis.conf, e.g. JARVIS_LOCK_e2e="host 1" (host = machine-wide, checkout = this checkout only; then how many at once)
  ```

The lease is a kernel `flock` on a file in `JARVIS_LOCK_DIR`
(`~/.jarvis/locks`). The command and everything it starts inherit it, so the
lease lasts exactly as long as any process of the run. When the last one
exits, even by SIGKILL, the kernel releases it. So a lease can't go stale,
and there's nothing to reclaim. If the wrapper itself is killed, the
command's processes keep the lease until they exit, because they're still
using the resource. Kill the process group to free it.

A command that calls `jarvis lock` for a class it already holds runs
straight through, so a wrapped script inside a wrapped script doesn't
deadlock.

It needs perl, which macOS ships (macOS has no `flock(1)`).

- **No perl, on CI** (`CI` set and not `0`/`false`): it runs the command
  without the lease, and says so. A CI runner has no other agents to queue
  behind.
- **No perl, anywhere else:** exit 2. The command isn't run.
- **`bin/jarvis-lock.pl` missing:** exit 2, "re-run jarvis:setup". This
  happens when a repo was upgraded by copying only `bin/jarvis`. Copying only
  `bin/jarvis` without `lib/` is worse: every command, `lock` and `hook
  prompt` included, exits 1 with "re-run jarvis:setup". Only `hook event` and
  `hook pretool` (when it has nothing to deny) still exit 0, silently.

`lock` needs no OPEN.md, no host and no `jarvis.conf`. It works from any
directory, and runs the command in the directory it was called from.

## --reuse

With `--reuse`, a pass (exit 0) is stored. A later run with the same key
within `JARVIS_REUSE_MAX_AGE` seconds (7200) is reported instead of run:

```
jarvis lock suite: passed at 18:12 (0s ago, term 1a2b3c4d, session 5e6f7a8b) on this exact tree, command and directory — not re-running. To run it anyway, run it without --reuse.
```

The key is: the class, the working tree, the directory relative to the
checkout root, the command line, and the values of the variables named in
`JARVIS_REUSE_ENV`. The tree is the working tree as `git add -A` would see
it, untracked files included and ignored files left out. Failures are never
stored. Outside a git checkout it says so and runs the command.

**Keep logs out of the tree.** A command that writes a log or report into
the checkout, somewhere not gitignored, changes the tree it's keyed on. So
the next run never matches. Write logs outside the checkout, or into an
ignored folder. (Jarvis hit exactly this in its own test.)

## merge --check --verify

```bash
handoffs/bin/jarvis merge <handoff> --check --verify [--reuse]
```

Plain `--check` compares the file list with `git status`. `--verify` also
runs the brief's ```` ```bash verify ```` blocks (format:
`references/handoffs.md`) on **HEAD plus exactly the handoff's listed
changes**, in a detached worktree of its own. Other workers' dirty edits are
not in it, so they can't make a check pass or fail. It commits, moves and
closes nothing. It needs `python3` and `handoffs/bin/jarvis-verify.py`, and
perl when the brief has a run record (to write it safely).

- **Before anything runs** it reads `## Files` strictly: `- path — created |
  modified | deleted`, one path per line, no globs, folders, `..` or
  absolute paths. A listed path that doesn't match the checkout is exit 1. A
  brief with no verify blocks is exit 2 ("no executable Checks blocks").
- **Each block** runs in a fresh `bash --noprofile --norc -e -o pipefail`
  in its own process group. A class other than `light` runs under that
  class's lease of the original checkout, so a worktree check still queues
  behind the checkout's own `suite`. One verification runs per checkout at a
  time (the internal `verify` lease).
- **Output:** `verify: passed 2/2 checks at HEAD <short> · tree <short> ·
  isolated listed changes`, or the failing block, its exit and its last 40
  lines, with the full log under `handoffs/.jarvis/verify-results/`.
- **Exit codes:** `0` passed (or a pass reused) · `1` file-list mismatch, a
  required input missing, or a check failed · `2` bad brief, handoff or
  config, or a setup or cleanup failure · `75` a lease wait ran out, or HEAD,
  a listed file or an input changed while it ran (run it again) · `124` a
  check hit its `timeout=` · `129`/`130`/`143` HUP/INT/TERM, after cleanup.
- **Every exit** stops what is left of the check's group and removes the
  worktree. A watchdog in its own session does the same if the verifier dies.
  If both die, `jarvis doctor` finds the attempt.
- **The run record** of the brief's newest run gets `verify_status`
  (`running`, `passed`, `failed`, `error`, `timeout`, `interrupted`,
  `stale`), `verify_head`, `verify_tree`, `verify_key`, `verify_started`,
  `verify_finished`, `verify_exit`, `verify_check`, `verify_attempt`,
  `verify_log` and `verify_reused`. Lifecycle keys (`state`, `ended`) are
  left alone. Every record update now runs under a per-run lock in
  `handoffs/.jarvis/run-locks/`.

**A pass is an observation before merging, not an approval.** Nothing makes
an ordinary merge wait for one. Verify again after any relevant edit.

The checks are trusted code. The worktree keeps their normal writes away
from the shared checkout, but it isn't a sandbox: a check can still reach
outside it on purpose. Checks must not run git commands that change
branches or HEAD, write outside the worktree, or leave daemons running.

**`--reuse`** reports an earlier pass instead of running again when the
newest finished attempt with the same `verify_key`, for the same run, passed
and cleaned up less than `JARVIS_REUSE_MAX_AGE` seconds ago (0 = never), and
no block says `reuse=never`. The key covers HEAD, the candidate tree and
checked-out bytes, the listed changes, the brief (without `started:`), the
blocks and inputs, the runner and helper bytes, the lock settings, bash, the
OS and a digest of the environment (`PATH`, locale, `NODE_ENV` and friends,
plus the variables in `JARVIS_REUSE_ENV`; values are never stored). A later
failure blocks an older pass, and a reuse never extends a pass's life:

```
verify: reused pass from 18:12 (4m ago) · tree 3f2a9c1 · handoffs/.jarvis/verify-results/…
```

`--reuse` trusts this checkout's own `handoffs/.jarvis/` state. Anyone who
can write to the checkout, a worker included, could forge a stored pass. So
it is an opt-in convenience for Jarvis, not a gate.

## Spawn overlap

`jarvis spawn` compares the new brief's `- May touch:` row (grammar:
`references/handoffs.md`) with each running worker's. Running means a
registry record in `state: running`, or an `OPEN.md` running line with no
record. Merged, closed and lost runs don't count. It needs `python3` and
`handoffs/bin/jarvis-scope.py`. With nothing running it asks neither.

```
jarvis spawn: overlap: <new> [src/lib/] with running <other> [src/lib/x.py] — queue <new> under To-do until <other> is handed off, or narrow the scopes.
jarvis spawn: possible overlap: …        (globs or case that might meet)
jarvis spawn: overlap: <brief> is already running (term T) — close that worker first (handoffs/bin/jarvis close T), or wait for its handoff.
jarvis spawn: unknown overlap: <new>'s scope can't be read (<reason>), so it can't be compared with running … — give it a '- May touch:' row of paths, or queue it under To-do until they are handed off.
jarvis spawn: unknown overlap: running term T has no brief on record, so its scope can't be read — treat it as overlapping <new>: queue <new> under To-do until it is handed off, or close it (handoffs/bin/jarvis close T).
jarvis spawn: unknown overlap: no python3 on PATH | no handoffs/bin/jarvis-scope.py (re-run jarvis:setup) | jarvis-scope.py failed (exit N), …
```

- `JARVIS_OVERLAP=warn` (the default) prints these and spawns, adding
  `spawning anyway (JARVIS_OVERLAP=warn)` after an unknown one.
- `JARVIS_OVERLAP=refuse` prints `refused (JARVIS_OVERLAP=refuse): …` and
  spawns nothing. `--force` doesn't pass it. Any other value exits 2.
- **An unknown scope counts as overlapping.** Most older briefs have prose
  in their May-touch row, so they warn "unknown", and under `refuse` they
  are refused until the row is rewritten as paths.
  A running worker with no brief on record (a run record or `OPEN.md` line
  with a term but no brief) is unknown too.
- Must-not-touch rows aren't subtracted. This is a collision warning, not a
  permission check: it reserves nothing, and a worker can still edit any
  file.

The check, the launch and the run record happen under a per-checkout
`spawn` lease, so two spawns can't both pass the check and then both
launch. A spawn waits up to `JARVIS_SPAWN_WAIT` seconds (120) for it, then
says "another spawn in this checkout has held its spawn lease…". Any other
failure to take it is "can't take the spawn lease of this checkout…: spawn
refused". Once the leased part has started, spawn exits with that part's own
code (1 for a refusal inside it) and adds nothing to its message, except
`jarvis spawn: interrupted (exit N)` for a signal. The lease errors are only
for a lease that was never taken. The host's processes don't inherit the
lease. Without perl, warn
mode says `overlap check not atomic` and spawns, while refuse mode refuses.

## Worker worktrees

By default every worker edits the one shared checkout. A brief with
`worktree: yes` in its header (or one spawn with `--worktree`) gives its
worker a git worktree of its own instead. Two workers whose scopes meet can
then run side by side, and they meet at merge, not on disk. `worktree: no`
or no line is the shared checkout. Any other value is refused.

```bash
handoffs/bin/jarvis spawn <brief> --worktree               # this spawn only; or worktree: yes in the brief
handoffs/bin/jarvis spawn <brief> --after <handoff>        # continue in the tree its last run kept
handoffs/bin/jarvis merge <handoff> --check [--run <id>]   # the summary against the tree and its stage
handoffs/bin/jarvis close <terminal> [--drop-worktree]     # a clean tree is removed, a dirty one kept
```

**Spawn.** `jarvis-worktree.py` makes the tree from HEAD, detached and
locked, under `${JARVIS_WORKTREE_DIR:-~/.jarvis/worktrees}/<repo>-<key>/<id>/`,
outside the checkout. Its manifest and patches live in
`handoffs/.jarvis/worktrees/<id>/`. The brief's `verify-inputs` `copy` and
`dependencies` paths are copied in as seeds. The worker's prompt names the
tree as its cwd, and says that the brief and its handoff stay in the main
checkout. Spawn refuses, with `(nothing spawned)`, when:

- `python3` isn't on PATH;
- the agent is `opencode` (on every host, for now);
- the host can't start that agent in a tree (`hosts.md`);
- `handoffs/bin/` or `.claude/settings.json` isn't committed as it is here, or
  the committed `bin/jarvis` lacks the `jarvis-worktree-1` marker. The tree
  runs the committed install, so the install must be committed first.

A path in the brief's scope with uncommitted changes here is only a warning:
the tree starts from HEAD without it. Spawn prints `in its own worktree
<tree> (from <base>)`.

**Overlap.** The scope check (above) refuses only between two workers in the
shared checkout. When either one has a tree, the overlap is a note whatever
`JARVIS_OVERLAP` says:

```
jarvis spawn: worktree: <brief> will meet <term>'s scope at merge (<entries>)
```

**Inside the tree,** `jarvis` runs only the hooks, `lock`, `resources`, the
statusline tap and `leftovers --mine`. These act for the main checkout.
Anything else exits 1 with `jarvis <cmd> runs in the main checkout <root>;
this is worker worktree <id>`.

**Merge.** A brief whose run has a tree (`worktree_state` `active` or `kept`)
merges from it. With several, merge dies listing them (`… has 2 runs with a
worktree: …; say which: --run <id> (nothing merged)`), and `--run <id>`
(an id or its start) picks one. The summary reads the tree:
- each listed path against the tree's `git status`, seeded paths left out;
- `other changes in the worktree (archived at merge, not merged)`;
- a `✗` for a handoff written inside the tree;
- the stage line;
- a `✗` for each listed path with uncommitted changes in the main checkout;
- the diff stat.

The stage (`jarvis-worktree.py stage`; exit 0 staged, 1 refused, 2 bad
arguments, 3 conflict) builds what merge would write, in a private index:

- **untouched**: no listed path changed upstream since the tree's base. The
  tree's bytes are used as they are.
- **merged**: HEAD changed some listed paths. A clean `git merge-tree
  --write-tree` (git 2.38+) combines them: `HEAD moved N commits since base
  <b>; listed files changed upstream: a.txt → 3-way: clean`.
- **conflict**: nothing is staged, and the listed changes are kept as
  `changes.patch`. The summary says how to redo the work on a fresh tree:

  ```
    ✗ HEAD moved 2 commits since base 1a2b3c4; listed files changed upstream: a.txt → CONFLICT in a.txt
      nothing can merge from this tree; redo the work on a fresh one: handoffs/bin/jarvis spawn <brief> --after <handoff> --attach <…/changes.patch>
  ```

  A 3-way result that would also change unlisted paths (an upstream rename)
  counts as a conflict, so no listed change is dropped silently.
- **refused**: the tree has a commit of its own (its HEAD left its base), or
  HEAD doesn't descend from the base.

`--check --verify` runs the brief's checks on the staged bytes
(`jarvis-verify.py --source <stage> --worktree <tree>`). It exits 1 with
`verify: not run: …` on a conflict or a refusal. The merge stages again after
catching up, then writes the files into the checkout (`apply`). Each file goes
through a temp file renamed into place, and any failure restores every path
(`…: nothing merged; main checkout restored`). **`--force` never passes a
conflict, a refusal or a listed path that is dirty here**: `the worktree's
changes can't merge as they are (the ✗ above; --force doesn't pass these)
(nothing merged)`. After the usual commit and close, the tree's unlisted
changes are archived and the tree is removed: `· worktree removed (its
unlisted changes kept in <patch>)`. `--keep-open` leaves it: `--keep-open:
worktree <tree> stays (merge again from it, or jarvis close <run>)`.

**Close.** `jarvis close` removes a tree with no changes past what HEAD has.
A tree with changes is archived and kept for `spawn --after`:

```
… · kept <tree> (3 changed files; patch at <patch>): spawn --after to continue there, or jarvis close <run> --drop-worktree
```

`--drop-worktree` archives and removes it, on an already-closed run too. It
exits 1 (`worktree NOT dropped: …`) while any process has its cwd in the tree.
Nothing removes a tree something still runs in.

**Status** shows `worktree: <tree> · base <b> · <state>` under each tree
run, and `handoff written inside worktree <id>: move it to handoffs/ (<path>)`
for a handoff the worker wrote in the wrong place.

**Doctor** sorts every tree into one of these classes:

| Class | What it means | What `--apply` does |
| --- | --- | --- |
| `active` | Its run is running, or its spawn is still setting it up | Leaves it alone |
| `kept` | Its run ended without a merge (closed with changes, lost, or no record) | Removes it after `JARVIS_WORKTREE_KEEP_DAYS` (patch kept first) |
| `finished` | Its run merged, or its tree is marked removed, but the tree is still there | Removes it once nothing runs there |
| `orphan` | No run was bound, and the spawn that made it is gone | Removes it (needs `lsof`) |
| `missing` | Its tree is gone | Cleans up the admin entry |
| `stray` | An untrusted manifest, or a tree under the folder with none | Leaves it: look, then remove it yourself |

`--quiet` adds `N worker worktree(s) to look at` (due ones plus strays).

## jarvis resources

```
docker · machine
  slot 0  held  pid 21831 · term 1a2b3c4d · 1s · sleep 3
  queue empty · 0 stored passes
suite · /path/to/checkout
  slot 0  free
  queue empty · 6 stored passes
```

Every class that has been used on this machine, each slot held or free (with
holder pid, terminal, age and command), the queue and the stored passes.
`--json` gives the same thing as JSON. Whether a slot is held always comes
from the lock itself. A leftover holder record on a free slot is shown as
stale.

## Managed lead handover

A managed lead (agy or Claude under `jarvis lead`; `hosts.md`'s
[Lead handover](hosts.md#lead-handover) has the commands and settings) is one
lead supervisor running one *generation* of the lead after another in the
same terminal. `handoffs/.jarvis/lead-owner.json` is the only authority for
who leads now. `jarvis.conf`'s `JARVIS_LEAD_*` stays the user's primary
choice.

**Phases.**

- `active`: one agent leads, with no handover in flight.
- `preparing`: a request is open, and the outgoing lead writes its handover
  (`jarvis handover --exec`) before the grace deadline. An emergency (a
  window at 0%, or a limit bound to this generation) skips this phase.
  `--cancel` returns it to `active`. When the outgoing lead is ready, the
  deadline passes or the lead is gone, the target is checked again. If it no
  longer qualifies, the request goes back to `active`.
- `quiescing`: the old lead's own process group gets INT, TERM and KILL. The
  supervisor first checks that no recorded worker's PID is in that group, and
  if one is, nothing is signalled.
- `starting`: the supervisor writes `OPEN.md`'s session row and launches the
  new generation, once. The new lead's first command is `jarvis handover
  --accept`, which makes it `active`.
- `failed`: the transition ended with no live owner. Examples are no
  `--accept` within `JARVIS_LEAD_HANDOVER_READY_SEC`, or a stop that couldn't
  be proven. Nothing is relaunched on its own. `jarvis handover --retry <id>`
  or `jarvis lead --primary` moves it on. After a supervisor died, run
  `jarvis lead --recover` first.

**The watcher during a handover.**

- **Hold.** In `preparing`, `quiescing`, `starting` or `failed`, or while the
  owner state can't be trusted, the watcher types nothing into the lead.
  Pending events stay queued and go to whoever leads once the handover ends.
  It says and logs this once per request and phase (`lead-hold` in
  `watch.log`), and `jarvis status` shows `held: … (jarvis handover
  --status)`.
- **Pinning.** Every send, read and `/clear` in a tick is pinned to the
  generation that tick read (`JARVIS_LEAD_EXPECT_GENERATION`), so it can't
  reach a lead that replaced it. It goes through the supervisor's socket,
  never the host. A failed send keeps its events and says why: `74` (sent but
  unanswered, so the next send is marked as a possible repeat), `75` (input
  held), `76` (the generation moved on) or `69` (no supervisor runs it).
- **Stale clear markers.** A Claude lead's pending `/clear` marker, or a
  non-Claude lead's pending start prompt, left from another generation is
  archived under `handoffs/.jarvis/handovers/<id>/stale-clear.*.json` and
  removed. Its prompt never goes to the new lead (`clear-archived` in
  `watch.log`).
- **Limits.** A `lead-limit` record names the agent, generation and
  terminal. Only one bound to the current generation can make a handover an
  emergency. While the owner state is unavailable or invalid, the watcher
  doesn't read the lead's screen for limits.
- **Automatic requests.** Each tick, the watcher reads both agents' cached
  quota in a bounded background job (2 s). While agy leads or is the target,
  it also refreshes agy's quota in a second job (10 s), at most every
  `JARVIS_AGY_QUOTA_REFRESH_MIN`. When a request is due but must wait (the
  target is low, unknown, red or limited, the cooldown is running, or the
  episode's attempt is used), the reason goes in
  `handoffs/.jarvis/handover.hold`. `jarvis status` shows it as `automatic
  handover held since HH:MM: <why>`, and `watch.log` gets `handover-hold`
  each time the kind of reason changes.

**Idle clear.** The watcher never idle-clears an agy lead unless
`JARVIS_AGY_IDLE_CLEAR=1`. The default is `0`: agy's window is 1M tokens.
Claude, Codex and OpenCode leads are cleared past `JARVIS_IDLE_MIN` as
before.

## Settings

All in `handoffs/jarvis.conf`:

| Setting | Default | What it does |
| --- | --- | --- |
| `JARVIS_BUDGET_MIN` | `90` | Working minutes before the ask |
| `JARVIS_BUDGET_USD` | `15` | Estimated dollars (API-equivalent) |
| `JARVIS_BUDGET_CTX` | `600000` | Context tokens of the last turn |
| `JARVIS_BUDGET_TESTS` | `6` | Failed test runs |
| `JARVIS_BUDGET_ATTEMPTS` | `2` | Runs per brief. A brief's `budget:` line overrides all five. |
| `JARVIS_BUDGET_SEC` | `300` | How often the watcher reads a worker's transcript |
| `JARVIS_BUDGET_GRACE_MIN` | `10` | Minutes between the ask and Escape |
| `JARVIS_REAP` | `1` | Merge and close stop a closed worker's surviving agent and its leftovers. `0`: they only name them. |
| `JARVIS_LOAD_WARN` | `1.0` | Status and the watcher warn when the 5-minute load passes this times the core count. `0` = off. |
| `JARVIS_STOP_GRACE` | `10` | Seconds merge and close wait for a closed terminal and its agent to go |
| `JARVIS_LOCK_<class>` | `docker="host 1"`, `suite="checkout 1"` | A lock class: `"<host\|checkout> <capacity>"` |
| `JARVIS_LOCK_WAIT` | `3600` | Seconds a waiter queues before exit 75. `--wait` overrides it. |
| `JARVIS_LOCK_DIR` | `~/.jarvis/locks` | Where the leases live. Per user, so two users don't share leases. |
| `JARVIS_REUSE_MAX_AGE` | `7200` | How old a stored pass may be and still be reused |
| `JARVIS_REUSE_ENV` | empty | Variables whose values count toward "identical", e.g. `"NODE_ENV"` |
| `JARVIS_VERIFY_MAX_SEC` | `7200` | The largest `timeout=` a `bash verify` block may ask for |
| `JARVIS_OVERLAP` | `warn` | Spawn's scope check: `warn` and spawn, or `refuse` |
| `JARVIS_SPAWN_WAIT` | `120` | Seconds a spawn waits for another spawn's lease |
| `JARVIS_WORKTREE_DIR` | empty (`~/.jarvis/worktrees`) | Where `worktree: yes` trees go, under `<repo>-<key>/` |
| `JARVIS_WORKTREE_KEEP_DAYS` | `7` | Days doctor keeps a closed run's tree (its patch saved) before `--apply` removes it |

The two `JARVIS_REUSE_*` settings apply to `jarvis lock --reuse` and `merge
--verify --reuse` alike. `verify` and `spawn` are reserved lock class names:
they are Jarvis's own leases (one verification and one spawn at a time per
checkout), and `jarvis lock` refuses them.

State lives under `handoffs/.jarvis/`, which is ignored: `runs/` (the
registry), `run-locks/` (one write lock per run record), `verify/` (live
verification attempts, removed when each ends), `verify-results/` (each
attempt's result and logs, kept) and `worktrees/` (each worker worktree's
manifest, patches and stage, kept after the tree goes).

`JARVIS_REAP` and `JARVIS_STOP_GRACE` are set in the script and in
`jarvis.conf`, so an exported variable doesn't change them: edit the conf.
The lock settings can also come from the environment when the conf doesn't
set them.

## Limits

- Tested on macOS. Linux should behave the same (`flock` semantics, `ps`)
  but hasn't been run.
- Identity checks for Codex and OpenCode workers on a terminal host stop at
  the terminal: they leave no per-process record. Their close is verified
  with the host's list. On headless every agent's processes are recorded.
- Claude Code's session records (`~/.claude/sessions/`) are undocumented.
  Doctor uses them when present and never depends on them.
- A lease is per user (`$HOME`). Two users on one machine don't queue for
  each other.

## Not built, on purpose

- **No database or heartbeats.** Process state is read from the OS when it's
  needed. A heartbeat is a second, staler copy of what the OS already knows,
  and it needs a writer loop to keep it alive.
- **No large state machine.** Four run states cover every action doctor
  takes.
- **No global reaper.** Doctor acts only when asked (`--apply`), and only on
  what Jarvis owns.
- **No command parsing or PreToolUse hook for heavy commands.** A hook would
  work only for Claude and would have to guess from shell text. Wrapping the
  script where it's declared catches every caller.
- **No stale-lease reclaim, owner check or PID-reuse handling for locks.**
  The kernel releases a flock when its holder dies, so none of these can go
  wrong.
- **No CPU or thermal monitor, scheduler, or Docker container cleanup.**
  What a repo's suite leaves behind is the repo's to clean up.
