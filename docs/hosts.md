# Hosts and starting Jarvis

## Start Jarvis

**On Superset**, from a Superset terminal (find your project ID with
`superset projects list`):

```bash
superset ws create --project <projectId> --name main --checkout local --local \
  --agent claude --model claude-opus-5-5 --effort high \
  --prompt "You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what's open."
```

Or, in the Superset desktop app, open the project's shared-checkout
workspace, launch Claude Code with model **claude-opus-5-5** and effort **high**, and
send the same first message.

> `--checkout local` matters. Jarvis and its workers share one working copy,
> and only Jarvis uses git.

**On Rex**, open a Rex session in the repo root (or run `rex new <name> -c .`), then run Claude Code (or `handoffs/bin/jarvis lead` for agy/Codex/OpenCode):

```bash
claude --model claude-opus-5-5 --effort high 'You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what is open.'
```

Workers and the watcher open as background tabs in that Rex session, named after their briefs, and stay open until merge or close.

**Anywhere else, with tmux**, from the repo root. Run this from a plain
terminal:

```bash
tmux new-session -s jarvis \
  "claude --model claude-opus-5-5 --effort high 'You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what is open.'"
```

If you're already inside tmux, `tmux new-session` refuses to nest. Run only the
`claude --model … '…'` part in the current pane instead, and workers open as
windows of your current session.

Workers open as windows in Jarvis's tmux session. `prefix + w` lists them, and
`tmux attach -t jarvis` gets you back in after you detach or log out (when you
started the session with the command above).

**On Araniko (formerly Ultron)**, from the repo root:

```bash
ultron project add .
ultron agent spawn --role jarvis --agent claude --model claude-opus-5-5 --effort high \
  --permission-mode bypassPermissions --title jarvis \
  --prompt "You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what's open."
```

Then talk to it in the Araniko app. Workers show up there as sessions.

**Headless (any plain terminal or ADE, without Superset, Araniko or tmux)**, from the repo root:

```bash
claude --model claude-opus-5-5 --effort high 'You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what is open.'
```

Or open an ADE in the repo root and send the same first message. On headless, `jarvis start` writes `Jarvis session: external · <agent>/<model>` in `OPEN.md`, workers run as supervised background processes (needing `python3`, `perl` and `jq`), and `handoffs/bin/jarvis watch --start` runs the watcher as a background job (stop it with `handoffs/bin/jarvis watch --stop`). Because nothing can type into an arbitrary terminal or ADE, Jarvis is **not** woken or idle-cleared automatically: watcher alerts queue in an inbox shown by `handoffs/bin/jarvis status` with a token, and `handoffs/bin/jarvis watch --ack <token>` clears that batch once handled (if new alerts arrived meanwhile, the batch is kept).

On Superset, Araniko and tmux, Jarvis starts the watcher (`handoffs/bin/jarvis watch --start`) in a terminal of its own. It's a plain loop with no model, so it costs no tokens, and it wakes Jarvis automatically when a handoff lands, or when a worker hits a usage limit, sits at a prompt, or freezes. On headless, `watch --start` runs that same loop in the background and queues those alerts for `jarvis status` / `jarvis watch --ack <token>`.

## Jarvis on another agent

Jarvis itself runs on Claude Code by default. A repo can run it on agy,
Codex or OpenCode instead. We recommend Claude Opus 5.5, or Gemini Neon on
agy (opt-in: Claude Code stays the default). Set it in `handoffs/jarvis.conf`:

```bash
JARVIS_LEAD_AGENT=agy            # claude (default), agy, codex or opencode
JARVIS_LEAD_MODEL=               # empty: agy gemini-4-neon-high, codex gpt-6.3-astra; opencode needs provider/model
JARVIS_LEAD_EFFORT=              # codex only; empty = high
JARVIS_LEAD_PERMISSIONS=full     # full: Jarvis runs commands without asking; ask: its CLI asks
```

Then, from the repo root, in the tmux pane, Superset terminal, or (on headless)
plain terminal Jarvis is to run in:

```bash
handoffs/bin/jarvis lead --print   # shows the launch, starts nothing
handoffs/bin/jarvis lead           # starts Jarvis in this terminal
```

On headless, if you are already in an ADE running that agent in the repo, you
can instead tell it to follow `handoffs/JARVIS.md` and the `jarvis:run` skill
(it then has no lead hooks).

- **agy** needs the jarvis plugin installed into it once: `agy plugin import
  claude`, or `agy plugin install <the jarvis plugin's folder>`.
- **Codex and OpenCode** read the run skill from
  `handoffs/skills/jarvis-run/`, which setup (or `install.sh`) copies. Codex
  may ask once for folder trust at its first launch.
- **OpenCode:** the launch script under `handoffs/.jarvis/` holds the merged
  `OPENCODE_CONFIG_CONTENT`, so any keys in that variable stay local
  (`handoffs/.jarvis/` is git-ignored). An OpenCode config that sets the
  build agent's model may override the `-m` Jarvis passes; that is
  unverified, so check the model on its screen.
- **`ask`** means agy runs with `--mode accept-edits`, Codex without
  `--dangerously-bypass-approvals-and-sandbox` (its own approval settings
  apply), and OpenCode without `--auto`.

A non-Claude Jarvis doesn't count toward the Claude caps. It has no prompt
guard or statusline, `jarvis usage` doesn't price its turns, and the watcher
watches its screen for that CLI's quota error and says so loudly. Any Fable
model is refused. The full list:
[`hosts.md`, "Jarvis on another agent"](../plugins/jarvis/skills/run/references/hosts.md#jarvis-on-another-agent-agy-codex-or-opencode).

An agy Jarvis is not idle-cleared by default (`JARVIS_AGY_IDLE_CLEAR=0`). Its
1M-token window rarely needs it, so the watcher just wakes it.
`JARVIS_AGY_IDLE_CLEAR=1` turns the clear back on. Codex, OpenCode and
Claude leads are unchanged.

### Managed lead and lead handover

`handoffs/bin/jarvis lead` starts agy **and** Claude *managed*: a lead
supervisor runs the lead in that terminal and can replace it in place. With
`JARVIS_LEAD_AGENT` unset or `claude`, it starts Claude Opus 5.5 at effort
high. A Claude Jarvis started by hand, as above, still works but is never
handed over. Codex and OpenCode leads run unmanaged.

```bash
handoffs/bin/jarvis lead [--print] [--force] [--detach] [--no-ui] [--primary | --recover]
handoffs/bin/jarvis handover [--to agy|claude [--model ID] [--effort LEVEL]]
handoffs/bin/jarvis handover --status [--json]
```

- **Handing over.** `jarvis handover` hands the lead to the other agent. The
  outgoing lead writes a handover, and the incoming one reads it and carries
  on.
- **Automatically.** The watcher does the same when the lead has
  `JARVIS_LEAD_HANDOVER_PCT` (default 5) % or less left in its 5-hour or
  7-day window. The other agent must have more than PCT +
  `JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT` (default 10) left in both. Hitting
  the limit outright, or 0%, skips the writing turn.
- **No switch back.** It never switches back on its own: run `jarvis lead
  --primary` once the primary has quota again.
- **Recovering.** `--recover` cleans up after a supervisor that died, and
  `--detach` runs a headless lead with no terminal.

The settings, emergencies and exit codes are in
[`hosts.md`, "Lead handover"](../plugins/jarvis/skills/run/references/hosts.md#lead-handover),
and the phases are in [Lifecycle](lifecycle.md#lead-handover).

### GUI chat: `jarvis ui`

`handoffs/bin/jarvis ui` is a local web chat for this checkout, on
`127.0.0.1` with a secret token. It shows Jarvis's conversation, a Chat |
Terminal tab, colour-coded context and quota bars, and a Status drawer
(collapsed by default). Your replies go to Jarvis's terminal.

```bash
handoffs/bin/jarvis ui --start [--no-open]   # in the background (on Rex it opens in a zoomed browser pane)
handoffs/bin/jarvis ui --status | --open | --stop
```

- **Started by `jarvis lead`.** `JARVIS_UI=auto` (the default) starts it, and
  opens it, whenever `jarvis lead` starts a lead on Rex, any agent. `1` starts
  it on any host, `0` never starts it, and `jarvis lead --no-ui` skips it once.
- **agy quota.** While agy leads, it also refreshes agy's quota in the
  background (`jarvis ui --no-quota-refresh`, run in the foreground, turns
  that off).
- **The token.** It lives only in `handoffs/.jarvis/ui.url` (`0600`).
  `--status` never prints it.

More:
[`hosts.md`, "Jarvis GUI chat"](../plugins/jarvis/skills/run/references/hosts.md#jarvis-gui-chat-jarvis-ui).

## Hosts and agents

Jarvis keeps two things apart: the **host**, which runs workers,
and the **agent**, which is the CLI inside each one.

When `JARVIS_HOST` is unset in `handoffs/jarvis.conf`, `handoffs/bin/jarvis`
detects the host in order: **Superset → Araniko → Rex → tmux → headless** (as the last
default). A host set explicitly in `JARVIS_HOST` never falls back to another if
it fails. Commands targeting an `hl-…` run ID always route to `headless`.

| Host | Picked when | Workers run as |
| --- | --- | --- |
| Superset | `$SUPERSET_WORKSPACE_ID` is set (a Superset terminal) | Superset terminals: `superset terminals create` for agy, `superset agents create` for other agents |
| Araniko (host: ultron) | `$ULTRON_SESSION_ID` is set (an Araniko session) | Araniko sessions, via `ultron agent spawn`; a chat Jarvis is read and woken through `ultron chat` |
| Rex | `$REX_BLOCK` is set (a Rex tab) | background tabs in Jarvis's Rex session (`rex window new --focus=false --keep-open`), using `JARVIS_AGENT_<name>` |
| tmux | `$TMUX` is set (inside tmux) | windows in Jarvis's tmux session, tagged so Jarvis only closes its own |
| headless | last default when none of the above is set, or `JARVIS_HOST=headless` (needs `python3`, `perl` and `jq`) | supervised background processes (`hl-…` runs) managed by `handoffs/bin/jarvis-headless.py`; each run stays open and readable after exit until merge or close |
| your own | `JARVIS_HOST=<name>` in `handoffs/jarvis.conf` | whatever `handoffs/bin/hosts/<name>.sh` does: seven functions (`self`, `spawn`, `run`, `list`, `read`, `send`, `close`) |

Every command works the same on each host: `jarvis spawn | read | send |
close | watch --start` (plus `jarvis watch --ack <token>` and `jarvis watch
--stop` on headless). The skills only use those, never a host's own CLI.

**Worker worktrees.** A brief with `worktree: yes` (or `jarvis spawn
--worktree`) gives its worker a git worktree of its own, so the host must start
the agent with that tree as its cwd. tmux, Rex and headless do, for any agent.
Superset does only for agy, whose launch script can `cd` there. Araniko refuses
for now, and so does a host of your own unless it defines the optional
`<name>_worktree <agent>` function. OpenCode is refused on every host. A
refused spawn starts nothing. The table and the contract:
[`hosts.md`, "Worker worktrees on each host"](../plugins/jarvis/skills/run/references/hosts.md#worker-worktrees-on-each-host).

On **headless**, `jarvis send <run> "<text>"` starts the next invocation on the
worker's saved conversation once its turn has exited; sending text while a turn
is running is refused as `busy` (nothing is typed mid-turn). `--keys` accepts
only a single `esc`, `escape` or `ctrl+c` (sends SIGINT to interrupt the
running CLI). Headless uses fixed noninteractive commands for the four built-in
CLIs (`claude`, `codex`, `opencode`, `agy`): `JARVIS_AGENT_*` lines in
`handoffs/jarvis.conf` do **not** apply to headless, and any other `worker:` is
refused. See [`hosts.md`, "headless"](../plugins/jarvis/skills/run/references/hosts.md#headless)
for the exact invocations and limits.

Agents: Superset launches agy from `JARVIS_AGENT_agy` in a plain terminal,
using the same launch script, hooks and session folder trust as tmux. This
needs no Superset agent config and accepts any model from `agy models`,
including `gemini-4-neon-high`. Superset launches other agents from its
presets; Araniko launches its own agents. On tmux, `handoffs/jarvis.conf`
holds one launch line per agent. `claude`, `codex`, `opencode` and `agy`
are built in. Another tmux agent is one more line:

```sh
JARVIS_AGENT_gemini='gemini --approval-mode=auto_edit ${JARVIS_MODEL:+-m "$JARVIS_MODEL"} "$JARVIS_PROMPT"'
```

The details are in the plugin's `run` skill:
[`plugins/jarvis/skills/run/references/hosts.md`](../plugins/jarvis/skills/run/references/hosts.md).
