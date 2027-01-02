# Agent failures, replayed

Each case here is a mistake that Jarvis's agents made again and again in real use, rebuilt small enough to run in a
minute or two. Every run starts a real Claude Code session in a throwaway repo and scores what it did.

```bash
eval/agents/run.py --list                    # the cases, and what each one replays
eval/agents/run.py 'tool-*'                  # the command alone: no model, seconds
eval/agents/run.py -n 3 -j 6                 # everything else three times, six at a time
eval/agents/run.py 'lead-plain*' -n 4        # one case, after changing a text
eval/agents/run.py --ref main -n 3           # the same on main's plugin, to compare
eval/agents/run.py --compare <dir> <dir>     # two results side by side
eval/agents/run.py --show <results>/lead-plain-report.1   # what one run did, readable
```

It needs macOS and a signed-in `claude`. Runs use that login, so a Claude plan pays with its usage, not with API
money; the dollar figures printed are what the same tokens would cost on the API. One pass over every case is about
$5 that way. Keep `-j` at 6 or less on a laptop.

Results so far: `docs/benchmarks/2027-01-agent-failures.md`.

## What is under test

Everything an agent reads or runs comes from `plugins/jarvis`, set up by its own `install.sh`: the `jarvis:run` skill,
`CLAUDE.md`, `AGENTS.md`, `handoffs/JARVIS.md`, the settings and hooks, and `handoffs/bin/jarvis`. A worker's prompt,
denied commands and permission mode are the ones `jarvis spawn` writes. So to try an idea, edit the plugin and run
again; or copy `plugins/jarvis`, edit the copy, and pass `--plugin <copy>`.

What is faked: the terminal host (`bin/rex`, which keeps tabs and screens as files), the other agents' CLIs, and
`gh`. The repo's remote is a folder. Your own settings, `CLAUDE.md`, plugins and MCP servers are left out.

Agents run in a macOS sandbox. They can write to their throwaway repo, the temp folders and the few places Claude
Code keeps a session's state; they can't read your projects, `.ssh` or transcripts, signal a process the run didn't
start, or reach your tmux and apps through their sockets. What a check runs in the finished repo is sandboxed the
same way. Tools that reach your phone, cloud or other sessions are off. The network is open: Claude Code needs it.

## Adding a case

Take it from a transcript, not from imagination: what was the state of the repo, what was the prompt, what was the
decisive wrong step? Then make a folder in `cases/`:

| File | What it holds |
|---|---|
| `case.json` | `role` (`lead`, `worker`, `tool`), `model`, `effort`, `summary` (the failure), `seen` (how often, and when). A lead has `turns`, the messages sent one after another, and `running`, briefs whose workers are at work. A worker has `brief`. |
| `files/` | laid over the sample project in `project/` and committed |
| `append/` | text added to the end of files the plugin wrote (`CLAUDE.md`, `handoffs/OPEN.md`) |
| `late/` | what a worker left uncommitted, its handoff included |
| `setup.sh` | anything else, run in the repo just before the agent starts |
| `check.py` | `check(r)` yields `(name, passed, detail)`; a run passes when every check does. `r` is `Run` in `run.py`: the repo, the tool calls, the last message |

Then confirm that it fails the way it did, for the same reason: read the run with `--show`. A test world that is
slightly off (a fixture whose own test fails, notes that contradict the git log) fails too, and teaches nothing.

- Check the repo and the commands, not the wording, wherever you can.
- No names of people or other projects, no session ids: this repo is public.
- Cases with `"guard": true` are failures from real use that main no longer showed when the case was written. They
  run with the rest, to notice if one comes back, and are left out of the score.
- Cases with `"held": true` are left out unless you pass `--held`. They put the same failures in other situations.
  Run them after you're done tuning; if they don't improve too, the texts were fitted to the cases.
