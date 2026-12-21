# Hosts and agents — where workers run, and what runs in them

Jarvis needs two things from wherever it runs: terminals it can start an
agent in, and a way to read and type into them. That's the **host**. What
runs inside each terminal is the **agent**: Claude Code, Codex, OpenCode, agy, or
any other agent CLI. The two are independent, so any agent runs on any host.
The **headless** host has no terminals: each worker turn is a background
process, and `<terminal>` below is its run id (`hl-…`).

You never call a host directly. These commands work the same on every host:

```bash
handoffs/bin/jarvis spawn <brief.md> [--after <handoff>] [--attach <file>]... [--worktree]
handoffs/bin/jarvis read  <terminal> [<lines>]       # bottom of a worker's screen (default 80 lines)
handoffs/bin/jarvis send  <terminal> "<text>"        # types it and presses Enter; prints whom it reached
handoffs/bin/jarvis send  <terminal> --keys enter    # or esc, tab, shift+tab, up, down, 1, y, ctrl+c, comma-separated
handoffs/bin/jarvis close <terminal> [--drop-worktree]  # cancel a worker: close, verify it exited, record; merge closes finished ones
handoffs/bin/jarvis watch --start                    # the watcher, in a terminal of its own
```

`jarvis send <terminal> "<text>"` prints `sent to <terminal> · <agent>
worker, <state> · <brief>` (or "Jarvis's own terminal", or "not a worker
jarvis spawned"), so a wrong id shows at once. It exits 1 with the reason on
stderr when the host refuses the text, or when the terminal's screen stays
exactly as it was for `JARVIS_SEND_CHECK_SEC` seconds (default 3, 0 turns
the check off). A busy agent's screen moves anyway, so a pass there only
means the host took the text; `jarvis read` shows whether it's queued.

## Which host

`handoffs/bin/jarvis` picks one in this order:

1. `JARVIS_HOST` in `handoffs/jarvis.conf`, if it's set.
2. **superset**, when `$SUPERSET_WORKSPACE_ID` is set (a Superset terminal).
3. **ultron**, when `$ULTRON_SESSION_ID` is set (an Ultron session).
4. **rex**, when `$REX_BLOCK` is set (a Rex tab).
5. **tmux**, when `$TMUX` is set (inside a tmux session).
6. **headless** otherwise. tmux installed but not entered doesn't count.

A host set in `JARVIS_HOST` that fails is an error; Jarvis never falls back
to another host, which could start a worker twice. A command on an `hl-`
id goes to headless even when this terminal's host is another one.
Jarvis's own terminal id comes from the host: `$SUPERSET_TERMINAL_ID` on
Superset, `$ULTRON_SESSION_ID` (`s_1a2b3c4d`) on Ultron, `$REX_BLOCK`
(without the `block:` prefix) on Rex, `$TMUX_PANE` (`%12`)
on tmux. On headless it has none.

### Superset

Most workers start with `superset agents create --agent <worker>` in this
workspace (shared checkout). Run `superset agents list --local` to see its
presets. For agy, Jarvis runs `superset terminals create` with a launch script
using `JARVIS_AGENT_agy`; no Superset agent config is needed. For those other
agents, `--attach` becomes Superset's `--attachment` (an upload). For agy,
`--attach` adds the file path to the prompt for agy to read. Start
Jarvis in the project's **local** workspace (`--checkout local`). The default
worktree workspace is a different model, `superset:orchestrate`.

### Ultron

Workers start with `ultron agent spawn --role worker` in this checkout's
Ultron project, titled after the brief. Ultron launches each agent itself,
so any agent `ultron agent list` shows works as `worker:`, and it refuses a
model id the agent doesn't accept (`ultron agent models --agent <a>`).
`--attach` becomes Ultron's `--attachment`. The checkout must be an Ultron
project: `ultron project add .` once.

A Claude Jarvis on Ultron is usually a chat session, not a terminal. It
works the same: `jarvis read` shows its conversation, and `jarvis send`
(the watcher included) sends a chat turn. A chat session takes text, not
`--keys`. After a long idle the watcher restarts Jarvis on a fresh context
with `ultron term clear`, which keeps the session id, instead of typing
`/clear`.

Ultron's daemon also has its own event stream, tasks and asks, which its
own Jarvis kit (`ultron-jarvis`) uses. This plugin doesn't: its watcher
polls like on the other hosts.

### Rex

Each worker gets a background window tab in Jarvis's Rex session (`rex window
new --focus=false --keep-open --shell=none --env PATH`), titled after the
brief's slug so tabs are easy to spot in the Rex sidebar or iOS app. Rex
injects `$REX_BLOCK` into every terminal; Jarvis strips its `block:` prefix for
run records and adds it back when calling `rex`. `--keep-open` leaves a
finished worker's tab open and readable via `rex capture` until `jarvis merge`
or `jarvis close` closes it with `rex block close`. `--attach` adds the file's
path to the prompt, as on tmux. `jarvis send` types a message as one line in
`rex send` pieces of at most 256 bytes, then presses Enter: Claude Code takes a
read of over ~800 bytes as a paste and keeps only the tail of a long one.

Rex launches workers through the same `JARVIS_AGENT_<name>` lines, launch
scripts (`handoffs/.jarvis/launch/<slug>.sh`), per-run Codex/OpenCode/agy hooks,
and Fable backstop/lift checks as tmux below.

### tmux

Each worker gets a window in Jarvis's tmux session, named after the brief's
slug. The script sets a `@jarvis` tag on it, and `close` only closes tagged
panes. When the agent exits, its window stays open with the last screen
until merge or close. `tmux attach` and `prefix + w` let the user watch any
worker. `--attach` adds the file's path to the prompt, for the agent to read
itself.

tmux doesn't know how to launch agents, so `jarvis.conf` tells it, one line
per agent: `JARVIS_AGENT_<name>`. Superset uses that line for agy too.
The line is a `sh` command reading
`$JARVIS_MODEL`, `$JARVIS_EFFORT` and `$JARVIS_PROMPT`. The built-in lines are:

```sh
JARVIS_AGENT_claude='claude --dangerously-skip-permissions ${JARVIS_MODEL:+--model "$JARVIS_MODEL"} ${JARVIS_EFFORT:+--effort "$JARVIS_EFFORT"} "$JARVIS_PROMPT"'
JARVIS_AGENT_codex='codex --dangerously-bypass-approvals-and-sandbox --dangerously-bypass-hook-trust ${JARVIS_MODEL:+-m "$JARVIS_MODEL"} ${JARVIS_EFFORT:+-c model_reasoning_effort="$JARVIS_EFFORT"} -- "$JARVIS_PROMPT"'
JARVIS_AGENT_opencode='opencode ${JARVIS_MODEL:+-m "$JARVIS_MODEL"} --prompt "$JARVIS_PROMPT"'
JARVIS_AGENT_agy='agy --dangerously-skip-permissions ${JARVIS_MODEL:+--model "$JARVIS_MODEL"} ${JARVIS_EFFORT:+--effort "$JARVIS_EFFORT"} -i "$JARVIS_PROMPT"'
```

These skip permission prompts (Claude and agy) and the approval sandbox
(Codex): a worker runs any command as the user, unattended.
That's what lets workers never wait. On a machine where that's too much
trust, such as a shared server, override the lines in `jarvis.conf`, or run
Jarvis in a container. Workers will then stop at approval prompts, and the
watcher wakes Jarvis for each one.

Adding an agent is one line, and then `worker: gemini` works in a brief:

```sh
JARVIS_AGENT_gemini='gemini --approval-mode=auto_edit ${JARVIS_MODEL:+-m "$JARVIS_MODEL"} "$JARVIS_PROMPT"'
```

The launch script for each worker is written to
`handoffs/.jarvis/launch/<slug>.sh`. Read it when a worker won't start.

It also gives the worker its turn events (`references/lifecycle.md`, "Worker
events"): `JARVIS_ROLE=worker`, `JARVIS_BRIEF` and `JARVIS_RUN` (the pane id on tmux,
or the terminal id for Superset agy)
for Claude, Codex, OpenCode and agy, a `codex()` function that adds per-run hooks,
an `agy()` function (below), and for OpenCode a plugin (`OPENCODE_CONFIG_CONTENT`, unless you set it) and
an `ended` event after it exits (agy too). The Codex hooks need
`--dangerously-bypass-hook-trust` in the Codex line, as the built-in one has,
and `codex` called by name, not through `exec` or an absolute path. Superset
and Ultron launch Codex and OpenCode themselves, so those workers write no
events there. Superset agy uses the launch script and emits its events.

### agy (Antigravity CLI)

The `-i` in the line keeps the session open: agy's own `--prompt` is print
mode, one turn and exit. agy reads both `AGENTS.md` and `GEMINI.md` itself.
On tmux and Superset the launch script defines an `agy()` function that adds two things
for that run only, and writes nothing to the user's agy config:

- **Hooks.** `--add-dir handoffs/.jarvis/launch/agy`, a folder holding
  `.agents/hooks.json`. agy loads those hooks beside the user's own global
  ones, and both fire. (`--settings` refuses a `hooks` key.) The events:
  the first `PreInvocation` of a turn (`invocationNum` 0) → `working`,
  since `PreInvocation` fires before every model call; `Stop` → `stop`,
  with no detail; `ended` is written by the launch script after agy exits.
  agy has no permission or session-end event.
- **Folder trust.** `--settings '{"trustedWorkspaces":[…]}'` names the
  checkout, so agy doesn't stop at "Do you trust the contents of this
  project?" (it asks even with `--dangerously-skip-permissions`). It lasts
  for the session; the user's settings file isn't changed.

**Superset agy workers** run in plain terminals through `superset terminals
create`. Jarvis writes `handoffs/.jarvis/launch/<slug>.sh`, sets
`JARVIS_AGENT`, `JARVIS_MODEL`, `JARVIS_EFFORT` and `JARVIS_PROMPT`, then runs
`JARVIS_AGENT_agy` with the same hooks and folder trust as tmux. The built-in
line uses `--dangerously-skip-permissions`. No Superset agent config is
needed, and any model from `agy models`, including `gemini-4-neon-high`, can
be used without Superset's preset model allowlist.

**Effort.** agy refuses `--effort` beside a model id that already names one.
A model id ending in `-low`, `-medium`, `-high`, `-xhigh` or `-max`
(`gemini-4-neon-high`) carries the effort, and spawn drops the brief's
`effort:`. With a bare id (`gemini-4-neon`) the brief's effort is passed as
`--effort`.

**Quota.** `agy usage --json` (Antigravity 1.5.22+) reports the remaining
Gemini quota (5-hour and weekly, with reset times) without a model call; when
it fails or gives no reading, Jarvis falls back to `agy -p /quota`. Each is
given 10 s. The reading is cached machine-wide in `~/.jarvis/agy-quota.json`
and refreshed in the background at most every `JARVIS_AGY_QUOTA_REFRESH_MIN`
minutes (default 15, 0–1440, `0` disables) by:

- `jarvis status` and `jarvis band`, while agy leads, an agy worker runs, or a
  reading already exists (`jarvis band --refresh` refreshes on demand);
- `jarvis watch`, while a managed agy lead runs or agy is the handover target
  (below);
- the GUI chat (`jarvis ui`), while agy leads, unless started with
  `--no-quota-refresh`.

All of them share one lock and the `agy-quota.tried` stamp, so agy is asked
at most once per interval whoever asks. The cached reading (stale after
60 min) feeds `agy:google:default` in `status`, `band` and `OPEN.md`. Amber
warns on `worker: agy`. A fresh red reading (5h <= 20% or 7d <= 15% left, the
`JARVIS_AGY_QUOTA_RED_*` defaults) refuses new `worker: agy` spawns unless
`--force` (logged in `audit.log`), naming Codex as the fallback: that keeps
Gemini quota for an agy Jarvis. It never changes the Claude caps.

**Capacity errors.** agy can get `RESOURCE_EXHAUSTED` (code 429) from
Google's servers even while `/quota` shows quota left. The worker then sits
idle at its prompt, and `jarvis status` reads that screen as crashed. Treat
it as a capacity problem, not a crash: retry later, or route the brief to
another agent.

### headless

No terminal at all. Each worker **turn** is one noninteractive CLI process,
started in the background by `handoffs/bin/jarvis-headless.py`, which
supervises it, logs it and stops it. It needs `python3` (3.8+), `perl` and
`jq`; with no terminal host and those three present, it is the default.
Use it where Jarvis can't open terminals: a plain terminal with no tmux, or
an ADE.

**Ids.** A worker's id is its run, `hl-<16 hex>` (never a PID or the CLI's
own session id), and it goes in the brief's `started:` line where a
terminal id would. A run outlives its processes: after the CLI exits the
run stays open and readable, as a tmux window does, until merge or close.
Each process within it is an **invocation**, numbered from 1.

**The commands.** Each placeholder is one argument, never shell text; a
model or effort that's empty is left out. The worker runs in the checkout
root with stdin `/dev/null`:

```text
claude --dangerously-skip-permissions --permission-prompts none --model <m> --effort <e>
  -p --output-format stream-json --verbose --session-id <new UUID> -- <prompt>
claude … same … --resume <saved UUID> -- <reply>

codex --no-daemon exec --json --dangerously-bypass-approvals-and-sandbox
  --dangerously-bypass-hook-trust -m <m> -c model_reasoning_effort=<e> -- <prompt>
codex --no-daemon exec resume --json … same flags … -- <saved thread id> <reply>

opencode run --format json --agent build --auto -m <provider/model> -- <prompt>
opencode run --format json --agent build --auto -m <provider/model> --session <saved id> -- <reply>

agy --dangerously-skip-permissions --model <m> --effort <e> --output-format stream-json -p <prompt>
agy … same … --conversation <saved id> -p <reply>
```

OpenCode gets no effort, and agy drops `--effort` when the model id ends in
one, as on tmux. An authorized Fable Claude worker also gets
`--settings <grant>` (before `-p`); a resume needs a fresh grant. These
commands are fixed: the `JARVIS_AGENT_*` lines don't apply to headless. A
user who needs another executable or permission profile writes a host of
their own. Only these four agents run headless; any other `worker:` is
refused before anything starts. The prompt gets tmux's "Read this attached
file first: <path>" line per `--attach`, and a closing line naming the
worker's scratch folder and telling it to write its handoff and exit.

**Replies resume the same conversation.** `jarvis send <run> "<text>"`
waits for nothing: it starts the next invocation with the saved session
id, the same model and effort, the same run and budget. It refuses, and
starts nothing, when:

- the CLI is still running (`busy`): nothing is queued and nothing is
  typed. Send again once it exits;
- no session id was seen, or the CLI reported two that disagree;
- processes the last invocation started are still alive (stop them with
  `jarvis leftovers` first);
- the run is closed, merged, over budget, `paused` or `pause_failed`;
- the band, a cap or the Fable gate refuses, as for a spawn.

When resume isn't possible, start a fresh worker with `jarvis spawn
<brief> --after <its latest handoff>`. It loses the conversation, not the
work: the handoff carries that. If there is no handoff, write the
findings into one first. A CLI that fails after it started is that
invocation's failure; nothing is retried by itself.

**Keys.** Only one `esc`, `escape` or `ctrl+c` works: it sends SIGINT to
the running CLI, and succeeds only once that CLI and the processes it
started have exited. Every other key is refused. There is no screen to
answer prompts on, which is why the commands skip permission prompts.

**read, list, close.** `jarvis read <run>` shows the tail of a rendered log
(assistant text, `[tool]` lines, stderr, errors, and a line at each
invocation's start and end with its exit code); the raw output is kept
beside it under `handoffs/.jarvis/headless/<run>/`. `jarvis close` stops
the run's verified processes (TERM, then KILL after `JARVIS_STOP_GRACE`
when `JARVIS_REAP=1`) and keeps every log.

**Events.** The supervisor writes `working` when the CLI starts, `stop`
when a turn's result arrives (Claude `result`, Codex `turn.completed`, agy
`result`; OpenCode has none, its `step_finish` isn't a turn end) and
`ended` when the process exits, with no hooks needed. Jarvis's own event
hook stays silent in a headless worker so nothing counts twice; the user's
other hooks still run.

**Limits.** None of this has run against a real CLI yet: the tests use
fakes that follow each CLI's documented output. The flags come from Claude
Code 2.1.311, codex-cli 0.157.1, OpenCode 1.18.31 and agy 1.5.18; a CLI
that drops one fails that invocation visibly, and Jarvis never falls back
to a paid launch. OpenCode's newer background-service mode isn't used.
Workers skip permission prompts as on tmux: they run any command as you,
unattended.

**Jarvis on headless** runs outside any host terminal, so:

- `jarvis start` writes `Jarvis session: external · <agent>/<model>` and
  says that automatic wakes and clears are off. A worker can't claim it.
- The watcher (`jarvis watch --start`) runs as a background job. It can't
  type into Jarvis's session, so it keeps its alerts. `jarvis status` shows
  them with a token; after acting on them, `jarvis watch --ack <token>`
  clears exactly that batch (a batch that grew since is kept). `jarvis watch
  --stop` stops that background watcher.
- No idle `/clear`: start a fresh session yourself when the context is long.

## Worker worktrees on each host

A brief with `worktree: yes` (or `spawn --worktree`) runs its worker in a git
worktree of its own (`lifecycle.md`, Worker worktrees). The host has to start
the agent with that tree as its cwd. Not every host can do that yet:

| Host | Worker worktrees |
| --- | --- |
| tmux | yes: the launch script `cd`s into the tree |
| rex | yes: the tab opens in the tree and its launch script `cd`s there |
| headless | yes: every turn starts in the tree |
| superset | agy only: its launch script can `cd` there. `superset agents create` has no cwd, so its agents run in the workspace folder |
| ultron | refused: Ultron launches the agent itself, and whether it takes a cwd outside a registered project is unchecked |
| an added host | refused, unless it defines `_worktree` (below) |

`opencode` is refused on every host: whether it can write its handoff into
the main checkout without a permission prompt is unchecked. A refused spawn
says `host <host> can't start a <agent> worker in a worktree (nothing
spawned)` and starts nothing.

## Adding a host

A host is seven shell functions, `<name>_self`, `_spawn`, `_run`, `_list`,
`_read`, `_send` and `_close`, in `handoffs/bin/hosts/<name>.sh`. Three more
are optional:

- `_clear`, if the host can restart an agent on a fresh context.
- `_titles`, printing `<id><TAB><title>` per open terminal, so `jarvis
  doctor` can name the terminals it doesn't know.
- `_worktree <agent>`, succeeding when `_spawn` can start that agent with its
  cwd in `$SPAWN_CWD`, a worker's own worktree. Spawn sets `SPAWN_CWD` only for
  a `worktree: yes` brief. Without this function, or when it fails, such a
  spawn is refused.

Select it with `JARVIS_HOST=<name>` in `jarvis.conf`. The contract is spelled out in
the "hosts" comment block of `handoffs/bin/lib/hosts.sh`, and
`lib/host-superset.sh` and `lib/host-tmux.sh` are working examples. Nothing
else in the workflow changes.

`_close` must end what runs in the terminal, not just hide it: closing the
terminal is how merge and `jarvis close` stop a worker's agent. On a pty that
happens by itself (the agent gets SIGHUP). After a close, merge waits for the
terminal to leave `_list` and for the agent to exit, and it reports one that
didn't. Print the reason on stderr when a close fails: it goes on the merge
line. See `lifecycle.md`.

## Raw host commands, for what the script doesn't cover

Superset (inside a Superset terminal, `$SUPERSET_WORKSPACE_ID` is set):

```bash
superset agents create --workspace "$SUPERSET_WORKSPACE_ID" --agent claude --resume-session <id>   # restore a killed agent
superset agents create … --model __probe__ --prompt x    # the error lists every model id that agent accepts
open "superset://v2-workspace/$SUPERSET_WORKSPACE_ID?terminalId=<id>"   # focus one worker in the desktop app
```

Ultron:

```bash
ultron term list                       # sessions, with role, agent, model and state
ultron term attach <id>                # watch one worker's terminal
ultron agent resume <id>               # relaunch an ended Claude/Codex session on its saved conversation
```

tmux:

```bash
tmux list-windows -F '#{window_index} #{window_name} #{pane_id} #{@jarvis}'   # workers and their ids
tmux select-window -t <pane id>                                              # show one worker
```

headless (each prints one JSON line; it only reads):

```bash
python3 -I handoffs/bin/jarvis-headless.py list --root .                   # open runs and background jobs
python3 -I handoffs/bin/jarvis-headless.py describe --root . --run <hl-…>  # phase, PIDs, session, resume, last result
```

## Starting Jarvis (the user does this, or the setup skill prints it)

On Superset:

```bash
superset ws create --project <projectId> --name main --checkout local --local \
  --agent claude --model claude-opus-5-5 --effort high \
  --prompt "You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what's open."
```

On tmux, from the repo root:

```bash
tmux new-session -s jarvis \
  "claude --model claude-opus-5-5 --effort high 'You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what is open.'"
```

On Ultron, from the repo root:

```bash
ultron project add .
ultron agent spawn --role jarvis --agent claude --model claude-opus-5-5 --effort high \
  --permission-mode bypassPermissions --title jarvis \
  --prompt "You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what's open."
```

A chat Jarvis needs `bypassPermissions`: nobody can answer a permission
prompt in chat mode.

On headless, from a plain terminal in the repo root, or in an ADE told the
same words:

```bash
claude --model claude-opus-5-5 --effort high 'You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what is open.'
```

On any host, Jarvis then runs `handoffs/bin/jarvis watch --start` once.

**Managed Claude.** Instead of typing a `claude` command, the user can run
`handoffs/bin/jarvis lead` in the terminal Jarvis is to run in, with
`JARVIS_LEAD_AGENT` unset or `claude`. That starts Claude (empty
`JARVIS_LEAD_MODEL`: `claude-opus-5-5`, effort `high`) under the lead
supervisor, as for agy below, so the lead can be handed over to agy and back
([Lead handover](#lead-handover)). A Claude Jarvis started by hand, as above,
still works, but it is unmanaged and never handed over.

### Jarvis on another agent (agy, Codex or OpenCode)

A repo can run Jarvis itself on agy, Codex or OpenCode instead of Claude
Code. Claude stays the default, and nothing changes for a repo that doesn't
opt in. The recommended leads are Claude Opus 5.5 (the default) or Gemini
Neon on agy (opt-in). A Codex or OpenCode Jarvis has passed only
offline tests with fake CLIs.

Pick the lead in `handoffs/jarvis.conf`:

| Key | Values |
| --- | --- |
| `JARVIS_LEAD_AGENT` | `claude` (default), `agy`, `codex` or `opencode`. Anything else is counted as Claude, `jarvis status` warns, and `jarvis lead` refuses it. |
| `JARVIS_LEAD_MODEL` | Empty means agy `gemini-helium-high` (its effort is in the id) or codex `gpt-6.3-astra`. OpenCode has no default: give `provider/model` (`opencode models` lists them). Any Fable id is refused, in any case and behind a provider, `--force` included. |
| `JARVIS_LEAD_EFFORT` | Codex only; empty means `high`. agy and OpenCode refuse any value. |
| `JARVIS_LEAD_PERMISSIONS` | `full` (default) or `ask`, below. |

```bash
JARVIS_LEAD_AGENT=codex
JARVIS_LEAD_MODEL=gpt-6.3-astra   # the default for codex
```

**Instructions.** agy reads the `jarvis:run` skill from its own plugins:
install the jarvis plugin into agy once, with `agy plugin import claude`
(it copies the user's Claude Code plugins) or `agy plugin install <the
jarvis plugin's folder>`. `jarvis lead` refuses an agy without it (`--force`
starts it anyway). Codex and OpenCode read the skill as a file: setup
copies `run/SKILL.md` and `references/` to `handoffs/skills/jarvis-run/`.
`jarvis lead` refuses when that copy or a reference it names is missing or
empty, `--force` included.

**Starting it.** From the repo root, in the terminal Jarvis is to run in (a
tmux pane, a plain Superset terminal, or on headless any plain terminal; no
Superset agent config is needed). On headless, an ADE already running that
agent can instead be told to follow `handoffs/JARVIS.md` and the
`jarvis:run` skill; it then has no lead hooks:

```bash
handoffs/bin/jarvis lead            # --print shows the launch instead, and starts nothing
```

Its flags: `jarvis lead [--print] [--force] [--detach] [--no-ui] [--primary |
--recover]`.

- `--print` writes a preview launch (`handoffs/.jarvis/launch/lead/preview`,
  never the running one's files), shows it, and starts nothing. It can't be
  combined with `--primary`, `--recover` or `--detach`.
- `--force` skips only the check that agy has the jarvis plugin.
- `--no-ui` skips the GUI chat's automatic start for this run
  ([below](#jarvis-gui-chat-jarvis-ui)).
- `--primary` asks a running managed lead to hand the lead back to
  `jarvis.conf`'s agent; with none running, that agent starts.
- `--recover` verifies and stops what a supervisor that died left behind,
  then ends its transition `failed`.
- `--detach` is for headless only: the supervisor runs with no terminal, in
  an OS session of its own, and the command returns once it has registered.

**Managed and unmanaged leads.** agy and Claude run *managed*: the terminal
becomes the lead supervisor's (`lib/jarvis_core/lead_supervisor.py`). It runs
each generation's launch script in a PTY and can replace the lead in place at
a handover. A supervisor already running is reported, not doubled. Codex and
OpenCode run unmanaged, as before: their launch script is exec'd in the
terminal, and they are never handed over. A managed lead needs a host that
declares `lead-supervised`: Superset, Ultron, Rex, tmux and headless do; a
custom host that doesn't gets a diagnostic and nothing starts. On headless,
a managed lead's terminal is a logical `jl-<16 hex>` id.

It refuses to run inside an agent, when the CLI isn't on PATH, and while
another Jarvis terminal is still open (it never takes one over). It launches
the CLI with the same `JARVIS_AGENT_<cli>` line a worker gets, through a
wrapper that adds the lead's own hooks for that run only. Jarvis never
writes the user's agy, Codex or OpenCode config. The launch script is
`handoffs/.jarvis/launch/lead.sh`; read it when the lead won't start.

| Lead | What the launch adds | Clear |
| --- | --- | --- |
| agy | `--add-dir handoffs/.jarvis/launch/lead`, whose `.agents/hooks.json` runs `jarvis hook lead working` on each model call (`PreInvocation`) and `… stop` when a turn ends; `--settings` trusting the checkout for this session | `/clear` |
| codex | `--no-daemon` and per-run hooks as `-c hooks.<event>=…`: `UserPromptSubmit` → working, `Stop` → stop, `Interrupt` and `SessionEnd` → unknown, beside the user's own hooks and notify. They need `--dangerously-bypass-hook-trust`, which the built-in line has | `/clear` |
| opencode | the lead plugin, `handoffs/bin/lead-opencode.mjs`, copied into the launch folder and added to `OPENCODE_CONFIG_CONTENT`'s `plugin` list (the rest of that variable is kept; invalid JSON or a `plugin` that isn't a list is refused); `--agent build`, so a default plan agent doesn't make Jarvis read-only. It needs `jq` | `/new` |

The first prompt begins "You are Jarvis, on <agent>". `AGENTS.md`'s role
rule makes every other non-Claude session a worker, except the one `jarvis
lead` starts, whose launch prompt sets its role. Keep that rule worded as a
description: when `AGENTS.md` said a session whose prompt begins a given
phrase "follows that prompt instead of this file", Google answered every agy
request in the repo, on every Gemini model, with `RESOURCE_EXHAUSTED (code
429)` while `/quota` showed 100% left. The prompt
carries the role, not a `GEMINI.md`, because workers read those files too,
and because the watcher sends the same words after a clear. agy is told to
use the `jarvis:run` skill; Codex and OpenCode to read
`handoffs/skills/jarvis-run/SKILL.md` in full.

`jarvis start` then writes `Jarvis session: <terminal> · <agent>/<model>` in
`OPEN.md`. It refuses to run in Claude Code while the config names another
lead (`--force` claims the terminal anyway), and it warns when the running
Jarvis was started on a different agent than the config now names.

**Permissions.** `JARVIS_LEAD_PERMISSIONS=full`, the default, lets the lead
run any command without asking, as workers do. `ask` keeps its CLI's own
prompts:

- agy: `--mode accept-edits` instead of `--dangerously-skip-permissions`;
- codex: no `--dangerously-bypass-approvals-and-sandbox`, so Codex's own
  approval settings apply (`--dangerously-bypass-hook-trust` stays: it only
  lets the launch's hooks run);
- opencode: no `--auto`.

In `ask` mode, the CLI's `JARVIS_AGENT_<cli>` line must begin with the bare
CLI name (not `env …`, a path or `npx`), and nothing else in it may skip
approvals (`dangerously…`, `--yolo`, `--full-auto`, `danger-full-access`,
`-a never`). Otherwise `jarvis lead` refuses and `jarvis status` says why.

**Codex.** It may ask once for folder trust at its first launch; answer it.
Jarvis doesn't write that trust for a lead.

**OpenCode.**
- The launch script under `handoffs/.jarvis/` holds the merged
  `OPENCODE_CONFIG_CONTENT`. Any keys in that variable land in the script,
  which stays local: `handoffs/.jarvis/` is git-ignored.
- An OpenCode config that sets the build agent's model may override the
  `-m` Jarvis passes. That is unverified; check the model on its screen.
- `--pure` turns plugins off, and with them the lead's turn signals.

**What changes for a non-Claude Jarvis:**

- **Caps.** It isn't a Claude session: `JARVIS_MAX_CLAUDE` counts only Claude
  workers in this checkout, so a cap of 3 there allows three (by default it
  is `unlimited`).
- **Idle clear.** Its hooks write `handoffs/.jarvis/lead.stamp`, which stands
  in for the Claude transcript: the minutes since its last Stop, 0 while a
  turn runs, unknown after an interrupt or before any signal. Past
  `JARVIS_IDLE_MIN` the watcher types the row's clear (never a host's
  `clear`) and sends the start prompt with the events. Unknown idle never
  clears. agy is never idle-cleared by default (`JARVIS_AGY_IDLE_CLEAR=0`):
  its context window is 1M tokens, so an idle agy Jarvis keeps its context
  and the watcher wakes it the plain way. `JARVIS_AGY_IDLE_CLEAR=1` opts back in;
  agy's clear then keeps the session, and is taken as done. Codex and
  OpenCode leads are cleared as before. A Codex or
  OpenCode clear is confirmed only when the next role prompt comes from a
  new root session (`reset-confirmed` in `watch.log`); if it comes from the
  old one, `jarvis status` shows "reset unconfirmed" and the watcher won't
  clear it again until `jarvis lead` restarts it.
- **Its own quota.** The band is the Claude fleet's and can't see the lead's
  limit. The watcher reads Jarvis's screen on every tick for that CLI's
  quota or rate-limit error (agy `RESOURCE_EXHAUSTED (code 429)`, Codex's
  usage-limit message, OpenCode's `Too Many Requests` or quota text), and
  the hooks report agy's and OpenCode's errors. It then rings the bell and
  prints a `JARVIS IS LIMITED` line in its own terminal, at most once an
  hour, and logs `jarvis-limit` in `watch.log`. `jarvis status` shows the
  same line, with what to do, until the screen moves on or a clean turn
  ends. Wake events still go to Jarvis.
- **Merge review.** Neon may be the only merge reviewer when it is Jarvis
  (user ruling, 2026-11-25). Workers on agy are still never the only
  reviewer.

**What a non-Claude Jarvis loses** (each degrades quietly, with no errors):

- the prompt guard (Claude's `UserPromptSubmit`) that stops the first message
  after a long idle;
- the statusline: the band still comes from the machine-wide reading, which
  only Claude sessions write. With no Claude session running it goes stale,
  and the band reads amber;
- `jarvis usage`'s coordinating cost. It prices Claude transcripts only, and
  says which agent Jarvis runs on;
- `jarvis doctor`'s session checks for Jarvis; doctor still names its
  terminal;
- the PreToolUse Fable guard and Claude's subagents (`.claude/agents/`);
- idle clearing, when its hooks can't run: a `JARVIS_AGENT_codex` line that
  doesn't call `codex` by name, or OpenCode with `--pure`, leaves idle
  unknown, so the watcher never clears it.

agy's same-session `/clear` has not been checked live, and no Codex or
OpenCode Jarvis has run a real session yet.

### Lead handover

A managed lead (agy or Claude, started with `jarvis lead`) can hand the lead
to the other agent in the same terminal. The outgoing lead writes a
handover, the supervisor stops it, and it starts the incoming lead, which
reads that handover and carries on. The state lives in
`handoffs/.jarvis/lead-owner.json`, and closed requests are archived under
`handoffs/.jarvis/handovers/<id>/`. A lead started any other way is never
switched. After an upgrade, restart the lead once with `jarvis lead`.

```text
jarvis handover [--to agy|claude [--model ID] [--effort LEVEL]]
jarvis handover --status [--json]
jarvis handover --exec ID --body PATH     # the outgoing lead's
jarvis handover --accept ID               # the incoming lead's first command
jarvis handover --cancel ID               # a preparing request only; the attempt stays used
jarvis handover --retry ID                # the terminal user's, for a failed one
```

With no `--to`, `jarvis handover` goes to the configured fallback.
`--model` and `--effort` go only with `--to`. A request is refused while the
target's quota is unknown, low or red. `--retry` is the terminal user's
alone, and `--cancel` is the terminal user's or the source lead's; workers
are always refused. Exit codes: `0` done (a duplicate included), `1`
refused (wrong caller, unsafe state), `2` usage, `75` busy or not eligible
now (a handover already in flight, or the target held).

**Automatic quota handover.** The watcher (`jarvis watch`) decides it, from
cached quota readings only. Set these in `jarvis.conf`, then restart the
watcher:

| Key | Default | |
| --- | --- | --- |
| `JARVIS_LEAD_HANDOVER_PCT` | `5` | % left in either the 5-hour or the 7-day window that starts one, 0–50; `0` turns it off |
| `JARVIS_LEAD_FAILOVER_AGENT` | `auto` | the other of agy and Claude; or `claude`, `agy` or `none` |
| `JARVIS_LEAD_FAILOVER_MODEL` | empty | with an explicit agent only; empty means `claude-opus-5-5` or `gemini-helium-high` |
| `JARVIS_LEAD_FAILOVER_EFFORT` | empty | with an explicit `claude` only: `low`, `medium` or `high`; empty means `high` |
| `JARVIS_LEAD_HANDOVER_COOLDOWN_MIN` | `60` | minutes between automatic attempts in either direction, 1–10080 |
| `JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT` | `10` | the target needs more than PCT + this left in both windows, 1–49 |
| `JARVIS_LEAD_HANDOVER_GRACE_SEC` | `120` | seconds the outgoing lead gets to write its handover, 10–600 |
| `JARVIS_LEAD_HANDOVER_READY_SEC` | `90` | seconds the incoming lead gets to run `--accept`, 10–600 |
| `JARVIS_LEAD_HANDOVER_STALE_MIN` | `20` | a quota reading older than this never decides a handover, 1–60 |

An invalid value turns automatic requests off (said once). It never stops
the watcher from watching workers.

How the watcher decides:

- Only fresh percentages count; a red band alone never starts one.
- The target must have fresh readings above PCT + HYSTERESIS in both
  windows, and must not be red or limited. Otherwise the request is held.
  `jarvis status` then shows `automatic handover held since HH:MM: <why>`,
  from `handoffs/.jarvis/handover.hold`.
- There is one attempt per depletion episode, and at most one attempt per
  cooldown. An episode rearms only after two healthy readings at least 60 s
  apart.

The handover runs through these steps:

1. The watcher types a preparation into the lead at its next stop. The lead
   updates `OPEN.md`, writes the handover body's sections, and runs
   `jarvis handover --exec`.
2. If it hasn't done that within the grace period, the handover is written
   from `OPEN.md` alone.
3. **Emergencies** skip the preparation turn. An emergency is a window at 0%,
   or a limit bound to this lead's own generation and terminal (its
   `lead-limit` record). A limit that arrives while preparing moves the
   request straight on.
4. If the incoming lead doesn't run `--accept` within the ready deadline, it
   is stopped and the request ends `failed`. There is never a second launch.

There is no automatic switch back. Once the primary has quota again, run
`jarvis lead --primary`.

**Managed `jarvis send`.** A send to the managed lead's terminal goes
through the supervisor, pinned to the current generation, never to the host.
On failure it exits with its own code:

| Code | Meaning |
| --- | --- |
| `74` | the supervisor took the text but never answered: it may have arrived, so look (`jarvis read`) before sending again |
| `75` | the lead's input is held (a handover in flight, or it is busy): nothing sent, try later |
| `76` | the lead moved to a new generation meanwhile: nothing sent |
| `69` | no lead supervisor runs it: nothing sent |

`jarvis close` is refused on that terminal: `jarvis handover` replaces the
lead in place. The watcher's hold and pinning are in `lifecycle.md`
([Managed lead handover](lifecycle.md#managed-lead-handover)).

### Jarvis GUI chat (`jarvis ui`)

`handoffs/bin/jarvis-ui.py` is a local web chat for this checkout. It is a
Python 3.9+ stdlib server bound to `127.0.0.1`. It renders the lead's agy or
Claude Code transcript live and shows workers, questions and handoffs from
`OPEN.md`. Replies go to the Jarvis terminal with `jarvis send`.

```text
jarvis ui --start [--no-open]   # in the background; on Rex it opens in a browser pane (not with --no-open)
jarvis ui --stop
jarvis ui --status              # pid and port only
jarvis ui --open                # focus or open it in Rex; elsewhere, where the URL is; starts it if needed
jarvis ui [jarvis-ui.py args]   # foreground, e.g. --port N, --no-quota-refresh, --once-state
```

- **Started by `jarvis lead`.** `JARVIS_UI` decides: `auto` (the default)
  starts it whenever `jarvis lead` starts a lead on Rex, whatever the agent
  (managed or not). `1` starts it on any host, and `0` never does.
  `jarvis lead --no-ui` skips it for one start. `--print`, `--recover` and
  `--detach` never start it.
- **On Rex.** It opens in a Rex browser pane that is zoomed, and later opens
  focus and zoom that same pane again. Failing to open warns and never stops
  the lead.
- **Survives the terminal.** `--start` detaches it into an OS session of its
  own, so it outlives the terminal, `SIGHUP` and Ctrl-C. Its files are
  `handoffs/.jarvis/ui.{pid,url,log,block}`, all `0600`. `ui.url` holds the
  secret token: `--status` never prints it, and `--open` off Rex names the
  file instead.
- **The page.**
  - A Chat | Terminal tab. Terminal shows the lead's screen, or a chosen
    worker's.
  - A Status drawer, collapsed by default (Esc or ✕ closes it).
  - Header bars, coloured green, amber or red:
    - context and Claude quota turn amber at 50% used and red at 75%;
    - agy quota bars use the default agy cuts (5h amber at 50% left and red
      at 20%; 7d amber at 40% and red at 15%).
- **Refreshing agy quota.** While agy leads, it starts the agy quota refresh
  in the background when it is due (`JARVIS_AGY_QUOTA_REFRESH_MIN`, sharing
  the same stamp as `status` and the watcher). It never waits for it.
  `--no-quota-refresh` turns this off.
