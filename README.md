# Jarvis

**You talk to one agent. A team of agents does the building.**

Jarvis is an open-source workflow for running one coordinating agent plus a
fleet of workers. It runs in [Paradev](https://paradev.com),
[Araniko](https://araniko.dev), Rex or [tmux](https://github.com/tmux/tmux),
or **headless**: background processes started from any plain terminal or ADE.
It ships as a Claude Code plugin, with an installer for machines without
Claude Code.

The coordinating agent, called Jarvis, plans the work and writes a short brief
for each task. It starts worker agents (Claude Code, Codex, OpenCode, agy, or
any other agent CLI) in terminals of their own, reviews what they hand back,
and commits it. You never manage the workers. You talk to Jarvis, and Jarvis
manages them.

```
you ──▶ Jarvis (Claude Code · opus 5.5 · high)
            │  brief ──▶ worker A  claude / opus 5.5       ──▶ handoff ─┐
            │  brief ──▶ worker B  claude / sonnet         ──▶ handoff ─┤─▶ Jarvis reviews, commits, pushes
            │  brief ──▶ worker C  codex  / gpt-6.3-astra  ──▶ handoff ─┘   (image asset)
            └─ handoffs/OPEN.md — the one list of what's pending
```

A **brief** is a task written for one worker. A **handoff** is what the worker
hands back. The **band** is how much of your 5-hour usage is spent: green, amber or red.

---

## Who it's for

Jarvis is a good fit if you:

- **Use Claude Code**, and maybe Codex, OpenCode or agy too, in Paradev,
  Araniko, Rex, a terminal with tmux (locally, over SSH, or on a server), or
  any plain terminal or ADE.
- **Build a product day to day** and want several agents working in parallel
  without keeping track of each terminal yourself.
- **Keep running out of usage**, and want the expensive models saved for hard
  work while routine tasks go to cheaper or free models.
- **Want one clean commit per task** and a record of every decision.
- **Lose track of work between sessions.** Jarvis keeps its state in files in
  your repo.

It's probably not for you if:

- **You want Jarvis to wake by itself in a plain terminal.** On Paradev,
  Araniko, Rex and tmux, a watcher wakes Jarvis when a worker finishes or gets
  stuck. On headless nothing can type into Jarvis's session, so those alerts
  wait in `jarvis status` until you next talk to it.
- **You only need one large parallel job**, like splitting a migration into
  ten slices. Paradev's built-in `paradev:orchestrate` skill is made for
  that. See the [comparison](docs/faq.md#jarvis-vs-paradevorchestrate).
- **You'd rather work in a single agent session** and review every edit as it
  happens.

## Requirements

| Requirement | Why |
| --- | --- |
| A host for the workers, one of: the [Paradev](https://docs.paradev.com/install) desktop app and CLI, with Claude Code set up as an agent; [Araniko](https://araniko.dev) (a Mac app); Rex; [tmux](https://github.com/tmux/tmux/wiki/Installing) 3.0+; or nothing extra, for **headless** | The first four give workers live terminals and wake Jarvis automatically; headless runs them in the background. See [Hosts and agents](docs/hosts.md#hosts-and-agents). |
| [Claude Code](https://claude.com/claude-code) CLI on your PATH | Jarvis itself and most workers run on it. Jarvis can run on agy, Codex or OpenCode instead: see [Jarvis on another agent](#jarvis-on-another-agent) |
| A git repository | Jarvis commits each handoff |
| `python3` 3.9 or newer | `handoffs/bin/jarvis` runs part of itself in Python (`handoffs/bin/lib/jarvis_core/`, standard library only). macOS's Command Line Tools ship 3.9; setup and `--upgrade` refuse without it |
| `jq` (plus `perl` for headless, `merge --verify` and `jarvis lock`) | `handoffs/bin/jarvis` reads JSON from the host and Claude Code; `headless` supervises background workers with `python3`, `perl` and `jq` |
| *Optional:* Codex, OpenCode, agy | Codex for images, computer-use testing and extra work at high usage; OpenCode's free models for small tasks; agy for human-facing writing and Google-quota overflow. Without them those tasks go to Claude models. |
| *Optional:* a [TypeSafe](https://docs.typesafe.ai) API key in `TYPESAFE_API_KEY` | Brief lint and one-line worker polling. See [Optional: Jev](docs/jev.md#optional-jev). |

## Quick start (tmux)

In Claude Code, in your repo, type:

```
/plugin marketplace add gorock007/jarvis
/plugin install jarvis@jarvis
```

Then say:

```
set up Jarvis in this repo
```

If `jarvis:setup` isn't found, restart Claude Code.

Setup checks the host and which agents you have installed. Then it
asks **three** questions in one message, with answers already guessed from
your repo, so you can often just say "yes": the checks workers run before
handing off; how many Claude sessions may run in this checkout at once,
Jarvis included (default `unlimited`); and whether to add the statusline tap that lets
Jarvis read your 5-hour usage. The other 11 settings are shown once as
defaults you can change. Say "advanced" to be asked all 14. It then writes
`CLAUDE.md`, `AGENTS.md`, `handoffs/` and `.claude/`, merging into any that
exist and showing you the diff first. After that it asks one more yes/no, on a
user-level model restriction (the Fable backstop, which edits
`~/.claude/settings.json`), and offers to commit. Accept the commit, or
`jarvis status` will show setup's files as uncommitted changes.

Then start Jarvis from the repo root. From a plain terminal, run:

```bash
tmux new-session -s jarvis \
  "claude --model claude-opus-5-5 --effort high 'You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what is open.'"
```

If you're already inside tmux, run only the `claude --model … '…'` part in the
current pane (a nested `tmux new-session` refuses), and workers open as windows
of your current session. Either way, `prefix + w` lists the workers. With the
command above, `tmux attach -t jarvis` gets you back in after you detach or
log out. Workers run unattended. Claude workers launch in
Claude Code's auto mode, which reviews what they do, and can't run the git
commands only Jarvis runs (`JARVIS_WORKER_PERMISSIONS` in
`handoffs/jarvis.conf`). Paradev and Araniko launch Claude with their own
settings. Codex and agy workers skip their permission checks, so their brief
is the fence. Setup lets Jarvis run its
read-only commands (band, sessions, read …) without asking; anything that starts,
sends, merges or runs a command still asks. Now talk to it:

> Add a dark mode toggle to settings and fix the flaky login test.

Jarvis writes two briefs, starts two workers on suitable models, and tells you
what it did. When the workers finish, it reviews their work, commits it, and
tells you what to check. Claude session caps are `unlimited` by default (opt
into numeric limits in `handoffs/jarvis.conf`); if you set a cap and
`jarvis spawn` refuses a worker, it names who holds each slot — see the
[FAQ entry](docs/faq.md). `jarvis status`, `jarvis band` and `jarvis usage`
report provider advisories and unified multi-CLI activity across Claude,
Codex, OpenCode and agy.

On Paradev, Araniko, Rex or headless, the start command differs: see
[docs/hosts.md](docs/hosts.md).

## Jarvis on another agent

Jarvis itself can run on Claude Code (the default), agy, Codex or OpenCode.
We recommend Claude Opus 5.5, or Gemini Neon on agy (opt-in: Claude Code
stays the default). Set `JARVIS_LEAD_AGENT` (and
`JARVIS_LEAD_MODEL`) in `handoffs/jarvis.conf`, then start it from the repo
root in the terminal it is to run in:

```bash
handoffs/bin/jarvis lead --print   # shows the launch, starts nothing
handoffs/bin/jarvis lead
```

A non-Claude Jarvis doesn't count toward the Claude caps, and loses a few
Claude-only features. See [docs/hosts.md](docs/hosts.md#jarvis-on-another-agent).

`jarvis lead` runs agy and Claude *managed*, so the lead can be handed between
them in the same terminal. You can do it with `jarvis handover`, or it happens
automatically when the lead runs low on its 5-hour or weekly quota. It never
switches back on its own: `jarvis lead --primary` does that. See
[lead handover](docs/hosts.md#managed-lead-and-lead-handover) and its
[phases](docs/lifecycle.md#lead-handover).

## Which model is which tier

`handoffs/bin/jarvis models` lists the models each installed agent CLI
offers, with no model call, and `jarvis models check` shows what's new since
last time. It only suggests a tier for a new id; nothing changes until you
run `jarvis models accept <cli> <model> --tier <tier>` (or `ignore` it).
`jarvis status` says when there's something new.

## Other install options

The quick start already installed the plugin (Option 1: the Claude Code
marketplace), so don't run it twice. The others:

- **Option 2, Skills CLI:** `npx skills add gorock007/jarvis`, for Claude
  Code, Codex, or any agent that reads `SKILL.md` files. See [docs/install.md](docs/install.md).
- **Option 3, manual:** clone the repo and copy two skill folders. See
  [docs/install.md](docs/install.md).
- **Option 4, without Claude Code:** clone the repo and run
  `plugins/jarvis/install.sh` from your repo's root, for a Jarvis on agy,
  Codex or OpenCode; pass `--upgrade` (`plugins/jarvis/install.sh --upgrade`)
  to upgrade an existing 0.3+ repo. See
  [docs/install.md](docs/install.md#option-4-without-claude-code-installsh).

[docs/install.md](docs/install.md) also covers checking that it installed.

**Upgrading:** update the plugin, then say "upgrade Jarvis in this repo" in each
repo that uses it. The [changelog](CHANGELOG.md) says what changed.

## Learn more

- [Install](docs/install.md): all options, and checking that it worked
- [Hosts](docs/hosts.md): starting Jarvis on Paradev, Araniko, Rex, tmux or headless; Jarvis on another agent; lead handover; agents and custom hosts
- [How it works](docs/how-it-works.md): what it does, talking to Jarvis, what gets added to your repo, customizing
- [Teams](docs/teams.md): several people, one Jarvis each, contributor branches
- [Model routing](docs/routing.md): which agent and model gets which task
- [Usage-aware spending](docs/usage.md): bands, caps and token efficiency
- [Worker lifecycle and heavy checks](docs/lifecycle.md): budgets, `jarvis doctor`, `jarvis lock`
- [The Fable rule](docs/fable.md): why it is off, and how to authorize one brief
- [Optional: Jev](docs/jev.md): brief lint and worker polling
- [FAQ and troubleshooting](docs/faq.md), including Jarvis vs. `paradev:orchestrate`
- [Changelog](CHANGELOG.md): what changed in each version
- [Contributing](CONTRIBUTING.md): repository layout, contributing, publishing a version

## Results

From Jarvis's own usage report (`handoffs/bin/jarvis usage`). Dollar figures are
API-equivalent estimates at list prices, not subscription usage.

| Measured | coordinating ÷ building | cost per merged handoff |
| --- | --- | --- |
| First measured | 1.13 | not recorded |
| November 2026 baseline (v0.7.1, 187 merged handoffs) | 0.37 | $7.30 |

The target is ≤ 0.3. The baseline is in
[docs/benchmarks/2026-11-baseline.md](docs/benchmarks/2026-11-baseline.md).
Watcher wake latency and false-stall measurements are in
[docs/benchmarks/2026-11-phase3.md](docs/benchmarks/2026-11-phase3.md).

Mistakes agents kept making in real use are replayed as tests, with real Claude
Code sessions in small throwaway repos. Jarvis passed 19% of them before the
fixes in 2.1.0, and 97% after. What that does and doesn't show is in
[docs/benchmarks/2027-01-agent-failures.md](docs/benchmarks/2027-01-agent-failures.md).

## License

[MIT](LICENSE) © 2026 Gorock
