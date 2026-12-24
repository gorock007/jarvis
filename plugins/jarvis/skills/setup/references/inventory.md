# jarvis:setup — file-by-file inventory

What setup writes into a repo, from `templates/` next to `SKILL.md`. Read it
when you need to know what a file is for, or what a step must leave behind.

- `CLAUDE.md`: a few lines that every session loads, workers included. It
  says who is who, points Jarvis at its files, and lists the checks. Keep it
  short. Measured worker sessions started at ~55k tokens, and the old,
  longer `CLAUDE.md` was 3k of that.
- `AGENTS.md`: the worker contract, read natively by Codex, OpenCode, agy and
  Claude Code workers. It covers git rules, shared files, ask-once, one
  brief then hand off, and the handoff format.
- `handoffs/JARVIS.md`: this project's rules for Jarvis. Only Jarvis reads
  it.
- `handoffs/OPEN.md` (Jarvis's pending list), `briefs/`, `merged/`, `log/`
  (`jarvis log`'s month files: finished notes, read by nothing at session
  start), and the brief and handoff templates.
- `handoffs/jarvis.conf`: the Claude caps (per checkout, machine-wide, Opus),
  the band thresholds and burn-rate limits, worker budgets, the Fable
  authorization lifetime, the idle limit, and whether merge stops what a
  worker left running, plus spawn's overlap mode and the `--verify` timeout cap,
  and Vision's switches (`JARVIS_VISION=0`, off until the user turns it on;
  `JARVIS_VISION_RECALL`, `JARVIS_VISION_RECALL_TOKENS`, `JARVIS_VISION_BIN`), the
  lead's agent (`JARVIS_LEAD_*`), the automatic lead handover
  (`JARVIS_LEAD_HANDOVER_*`, `JARVIS_LEAD_FAILOVER_*`), the GUI chat's
  automatic start (`JARVIS_UI`, `auto` by default), and whether an agy lead is
  idle-cleared (`JARVIS_AGY_IDLE_CLEAR`, `0` by default). Most keys are
  commented defaults.
- `handoffs/bin/jarvis`: `start`, `lead`, `handover`, `status`, `log`, `lessons`,
  `spawn`, `merge`, `close`, `doctor`, `leftovers`, `lock`, `resources`, `watch`,
  `band`, `usage`, `sessions`, `budget`, `fable`, `ui`, plus the prompt-guard and
  PreToolUse hooks and the statusline tap. It needs `jq` and, for `usage`, `merge --verify`
  and the overlap check, `python3`.
- `handoffs/bin/lib/`: the modules `bin/jarvis` sources: `core.sh`,
  `hosts.sh` and one file per host, `spawn.sh`, `merge.sh`, `watch.sh`,
  `telemetry.sh`, `lead.sh`, `ui.sh` (`jarvis ui`) and the rest, plus
  `jarvis_core/` (the Python 3.9+ core). `bin/jarvis` doesn't run without them.
  Copy the folder whole and never edit one file of it alone.
- `handoffs/bin/jarvis-lock.pl`: the lease behind `jarvis lock` and
  `jarvis resources`. It needs `perl`, which macOS ships.
- `handoffs/bin/jarvis-headless.py`: the headless host's supervisor. It
  starts each worker turn as a background process, logs it and stops it.
  It needs `python3` (3.8+), and the headless host also needs `perl` and
  `jq`.
- `handoffs/bin/jarvis-verify.py`: the engine behind `jarvis merge --check
  --verify` and doctor's verification block. It needs `python3`.
- `handoffs/bin/jarvis-worktree.py`: makes, archives and removes a
  worker's own git worktree, outside the checkout, for a brief spawned with
  `worktree: yes`. It needs `python3` (3.9+); without `lsof` it never
  removes a tree.
- `handoffs/bin/jarvis-scope.py`: spawn's May-touch overlap check. It needs
  `python3`; without it spawn warns "unknown overlap".
- `handoffs/bin/jarvis-lessons.py` and `handoffs/bin/lessons-prompt.txt` (the
  script's trusted prompt, which must sit beside it): the engine behind
  `jarvis lessons`. It needs `python3` (3.9+) and, for `propose`, `claude`.
  Setup does not create `handoffs/LESSONS.md`: no file means no lessons.
- `handoffs/bin/jarvis-telemetry.py`: the local telemetry ledger that
  `lib/telemetry.sh` calls. Run as `python3 -I -B`, no `chmod`; without
  `python3` telemetry is skipped silently.
- `handoffs/bin/jarvis-provider.py`: read-only provider advisories for
  `jarvis band` and `status`. It needs `python3` (3.9+), run as
  `python3 -I -B`, no `chmod`.
- `handoffs/bin/jarvis-ui.py`: the local GUI chat behind `jarvis ui`, bound
  to `127.0.0.1` with a secret token. It needs `python3` (3.9+), run as
  `python3 -I -B`.
- `handoffs/bin/jarvis-usage.py` and `handoffs/bin/cc_usage_audit.py`: the
  multi-CLI report and the transcript analyser behind `jarvis usage`. They
  need `python3`; `jarvis-usage.py` sits beside the audit, which imports it.
- `handoffs/bin/jev.sh`: optional brief lint and terminal triage. It does
  nothing without a `TYPESAFE_API_KEY`.
- the hidden `.claude/` folder, including `settings.json`, which does seven things:
  - puts subagents on Sonnet (`CLAUDE_CODE_SUBAGENT_MODEL`)
  - turns off the security-guidance per-stop review, while keeping its
    per-commit review, on Sonnet
  - installs the idle-reload guard (`UserPromptSubmit`), which also records
    which Claude session runs in each terminal, and the statusline tap
  - installs the Fable guard (`PreToolUse` on `Agent|Task|Edit|Write|MultiEdit|Bash`,
    `jarvis hook pretool`), which denies a Fable subagent and any edit that
    lets Fable into a settings allowlist. On Bash it is also Vision's guard,
    which runs whether or not Vision is on: in every session it denies a
    command that runs `vision review`, `vision promote` or `vision teach
    --scope personal` (only the user runs those) and any `python -m vision`
    (agents use the isolated launcher); in a worker's session it also
    denies `vision approve`, `reject`, `edit`, `correct` and `feedback
    queue`, which only Jarvis runs. It strips quotes so `bash -c` or a
    `jarvis send` text can't slip one past it, so quoted text counts too:
    `git commit -m "… vision promote …"` or `grep -rn "vision promote"` is
    denied as well
  - installs the worker event hooks (`UserPromptSubmit`, `Stop`,
    `Notification`, `SessionEnd` → `jarvis hook event`), which tell Jarvis a
    worker's state; they act only for a worker (`JARVIS_ROLE=worker` from
    spawn, or on Superset and Ultron its run record)
  - switches off plugins this repo doesn't use
  - allows the security-reviewed Jarvis commands (`permissions.allow`: exact
    `start` and `status`, which write only Jarvis's own `OPEN.md` and state and
    take no arguments; the read-only `band`, `sessions`, `resources`, exact
    `doctor`, `read *`, exact `usage`, `lessons status`, and `lessons show [*]`;
    plus `log *`, which can only append one sanitized line to the fixed
    `handoffs/log/YYYY-MM.md`), so its session doesn't ask for those;
    everything else still asks (`start --force`, `spawn`, `merge`, `send`,
    `close`, `lock`, `budget`, `fable`, `doctor --apply`, `lessons select`,
    `leftovers`, `watch`)
- `.claude/agents/scout.md` and `diff-reviewer.md`: read-only subagents
  pinned to Sonnet.

## Starting Jarvis

Section 4 of `SKILL.md` sends you here for the start command per host.

On Superset, with their project id
  from `superset projects list` filled in:

```bash
superset ws create --project <projectId> --name main --checkout local --local \
  --agent claude --model claude-opus-5-5 --effort high \
  --prompt "You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what's open."
```

  In the desktop app: open the project's shared-checkout workspace and
  launch Claude Code on **claude-opus-5-5** / **high** with that first
  message. Anywhere else, from a plain terminal in the repo root:

```bash
tmux new-session -s jarvis \
  "claude --model claude-opus-5-5 --effort high 'You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what is open.'"
```

  If you are already inside tmux, run just this `claude` command in the
  current pane:

```bash
claude --model claude-opus-5-5 --effort high 'You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what is open.'
```

  Workers then open as windows in that tmux session (`prefix + w` lists
  them). Spawn's launch script gives Codex, OpenCode and agy workers turn events
  there (a wrapper or plugin), without touching their config. On Ultron, from the repo root (Ultron's own Jarvis kit is a
  separate plugin; this starts the jarvis one):

```bash
ultron project add .
ultron agent spawn --role jarvis --agent claude --model claude-opus-5-5 --effort high \
  --permission-mode bypassPermissions --title jarvis \
  --prompt "You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what's open."
```

  Then talk to it in the Ultron app, or `ultron chat send <id> --text …`.
  `bypassPermissions` because a chat Jarvis can't answer a permission
  prompt. On any host Jarvis starts the watcher itself
  (`handoffs/bin/jarvis watch --start`) when `jarvis status` says it isn't
  running.

  On **headless**, Jarvis runs wherever the user already works: a plain
  terminal or an ADE, in the repo root, with no tmux:

```bash
claude --model claude-opus-5-5 --effort high 'You are Jarvis. Use the jarvis:run skill: read handoffs/JARVIS.md and handoffs/OPEN.md, run handoffs/bin/jarvis start, then tell me what is open.'
```

  Workers run in the background and nothing can type into Jarvis's
  session, so the watcher can't wake it. Tell the user once: when they
  come back, Jarvis runs `handoffs/bin/jarvis status`, which shows the
  watcher's alerts, and clears them with `jarvis watch --ack <token>`.

  **A non-Claude lead** (`JARVIS_LEAD_AGENT` set): no start command above.
  The user runs `handoffs/bin/jarvis lead` from the repo root in the tmux
  pane, Superset terminal or (headless) plain terminal Jarvis is to run in
  (`--print` shows the launch first). On headless, an ADE that already runs
  that agent can instead be told to follow `handoffs/JARVIS.md` and the
  `jarvis:run` skill. For agy, give them the one-time `agy plugin import claude` or
  `agy plugin install <this plugin's folder>` line; don't run it. Codex may
  ask once for folder trust. Never edit their agy, Codex or OpenCode config.

  Jarvis runs on `claude-opus-5-5` at `high`: in `eval/jarvis-model/` it
  routed and reviewed as well as Fable at about a third of the cost. Workers
  never run on Fable unless the user authorizes one brief with `jarvis fable
  allow`. Mention it if the user asks about cost.
