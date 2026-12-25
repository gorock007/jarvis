---
name: setup
description: Install or upgrade the Jarvis workflow in the current repo — a main agent ("Jarvis") the user talks to, which delegates building to worker agents (Claude Code, Codex, OpenCode, agy or any agent CLI) on separate terminals — in Superset, Ultron, Rex or tmux — or as background processes with no terminal (the headless host), with usage-aware model routing (Claude Code opus/sonnet/haiku, Codex astra/sol/terra/luna, OpenCode free models; Fable only when the user authorizes one brief), machine-wide caps on concurrent Claude sessions, worker budgets, a shared-checkout worker contract, a handoff/OPEN.md system, and handoffs/bin/jarvis (spawn, status, merge, a model-free watcher, an idle-reload guard, usage reporting). Writes CLAUDE.md, AGENTS.md, handoffs/ and .claude/. Asks three questions (`advanced` asks all). Use whenever the user says "set up Jarvis", "add the Jarvis workflow", "update Jarvis in this repo", "upgrade Jarvis", "make this repo use workers", "orchestrate with Superset terminals", "run workers in tmux", or wants one coordinating agent plus parallel workers. Needs a host for the workers: Superset, Ultron, Rex, tmux, or headless (python3, perl and jq) anywhere else.
---

# jarvis:setup — install the Jarvis workflow into a repo


You are about to turn this repo into a Jarvis-run project, or bring an
existing one up to date. Setup writes, from `templates/` next to this file:

- `CLAUDE.md`: a few lines every session loads, workers included. Keep it
  short: measured worker sessions started at ~55k tokens.
- `AGENTS.md`: the worker contract (git rules, shared files, ask-once, one
  brief then hand off, the handoff format), read natively by every agent CLI.
- `handoffs/`: `JARVIS.md` (Jarvis's rules), `OPEN.md`, `briefs/`, `merged/`,
  `log/`, `jarvis.conf` and `bin/jarvis` with its `lib/` and helper scripts.
- `.claude/`: `settings.json` (hooks, the statusline tap, reviewed
  `permissions.allow` rules) and read-only `agents/` pinned to Sonnet.

Reference files next to this skill. Read them when you need the detail:

- `references/inventory.md`: the file-by-file inventory of what setup writes
  and why each piece exists (what each helper needs, the seven things
  `settings.json` does, the allowed commands). Read it before you write or
  merge a file you aren't sure of.
- `references/upgrading.md`: the version-by-version upgrade recipes (0.2 to
  1.3), for the by-hand route and the "do by hand" items `install.sh --upgrade`
  leaves.

Why each piece exists, with the measured numbers, is in the `jarvis:run`
skill's `references/efficiency.md`. Read `templates/handoffs/JARVIS.md`
and `templates/AGENTS.md` once before you start, so you know what the
placeholders mean.


## 1. Check the ground

- **The host.** Workers need somewhere Jarvis can start, read and stop
  them. In a Superset terminal (`$SUPERSET_WORKSPACE_ID` set, `superset
  --version` works), that's Superset. In an Ultron session
  (`$ULTRON_SESSION_ID` set, `ultron daemon status` answers), it's Ultron;
  register the checkout with `ultron project add .` if `ultron project get`
  fails. In a Rex tab (`$REX_BLOCK` set, `rex whoami --json` answers), it's
  Rex. Inside tmux (`$TMUX` set) it's tmux: `tmux -V` must be 3.0 or
  later. Anywhere else it's **headless**: each worker turn runs as a
  background process with no terminal, and Jarvis runs in a plain terminal
  or any ADE. Headless needs `python3`, `perl` and `jq`
  (`command -v python3 perl jq`). If no terminal host is there and one of
  those is missing, stop and say what to install (the missing ones, or
  https://docs.superset.sh/install, Ultron, or tmux 3.0 or later). The host
  is detected each time `jarvis` runs, so a repo set up under one works
  under the others; `JARVIS_HOST=headless` in `jarvis.conf` picks headless
  even inside a terminal host. See the `jarvis:run` skill's
  `references/hosts.md`.
- `command -v jq python3 perl`. `jq` is needed for `jarvis spawn`, the hooks, the
  band and the statusline tap. Without it spawn refuses, the band reads amber
  and the Fable checks refuse, while the hooks and the guard let everything
  through. `python3` is needed for `jarvis usage` and the worker budgets'
  cost and context readings.
  `perl` is needed for `jarvis lock`: without it a wrapped heavy script
  refuses to run (exit 2), except on CI. Say what's missing.
- Which agents exist: on Superset, `superset agents list --local`; on
  Ultron, `ultron agent list`; on Rex, tmux and headless, `command -v claude codex opencode agy`. The routing table sends media
  and computer-use work to Codex, and small fenced work to OpenCode's free
  models. If either is missing, keep the table, but say those rows won't
  work until it is installed, and that `sonnet`/`haiku` cover the OpenCode
  slice meanwhile. Another agent CLI the user wants (Gemini, Amp…) is a
  `JARVIS_AGENT_<name>` line in `jarvis.conf` for Rex and tmux; Superset and
  Ultron launch their own agents, so any agent they list works as is.
- The workhorse tier is pinned to `claude-opus-5-5`. If a spawn ever rejects
  that id, switch to the `opus` alias and tell the user.
- Optional, for Jev: check whether `TYPESAFE_API_KEY` is set. Never print
  the key.
- **Is Jarvis already here?** A `handoffs/OPEN.md` or a `CLAUDE.md` that
  names Jarvis means this is an **upgrade**. Follow section 5 as well.
  Otherwise, if `CLAUDE.md`, `AGENTS.md` or `.claude/settings.json` already
  exist, read them. You will **merge**, not overwrite: keep every
  project-specific rule they already hold. Show the user the diff before
  writing.

## 2. Interview — three questions, then build

Ask three questions and show the rest as defaults, in one message. For "set
up Jarvis, advanced" or the argument `--advanced`, ask all 14 as one batch:
the three questions, plus each default below as a question.

**Questions** (best guess pre-filled so the user can say "yes"):

1. **Checks** workers run before handing off. Infer them from the repo
   (`package.json` scripts, `pyproject.toml`, `Makefile`, CI config).
2. **Claude sessions cap**: how many may run in this checkout at
   once, **Jarvis included**. Default `unlimited`: no cap, so Opus and the
   other Claude models can be used fully. A whole number opts into one (3 =
   Jarvis plus two workers). The machine-wide (every repo, the user's own
   sessions too) and Opus caps are unlimited too unless `jarvis.conf` sets
   them; Codex, OpenCode and agy never count. The Fable gate and red's
   routing to Codex hold either way.
3. **Statusline tap**: the repo's statusline becomes `jarvis statusline`. It
   saves Claude Code's 5-hour reading, machine-wide, so the band is
   computed, then runs the user's own statusline unchanged. **It is required for the band:** with no tap in any Jarvis repo, nothing writes a
   reading, the band reads amber on every spawn, and any amber caps set in
   `jarvis.conf` stay in force. The default is yes. Ask once more if the user
   says no, and say that.

**Defaults (change any of these?)**: in the same message, one line each: the
value it will write and how it was derived (one clause). "Yes" to all is a
valid answer.

- **Project name**: the repo directory name.
- **Where the app lives**: repo root, or the subfolder (`app/`, `web/`) that
  holds the manifest; then workers also read its own CLAUDE.md/AGENTS.md.
- **Only Jarvis may do, besides git**: DB migrations, deploys and releases
  where the repo has them, lockfile edits, touching real user data.
- **How the user verifies**: from the repo's shape: a browser at a URL (web
  app), a phone build (mobile), CLI commands from the handoff (CLI or
  library), else the checks only.
- **Shared files** workers edit minimally: the root layout, design tokens,
  `package.json`/`pyproject.toml` and global config that exist.
- **Free tier**: OpenCode's free models for mechanical work; never:
  credentials, production data, proprietary logic (third parties serve them).
- **Usage bands**: amber at 50%, or when on pace to use the whole 5-hour
  window; red at 75%. The tool's defaults.
- **Jarvis runs on**: Claude Code on `claude-opus-5-5` (recommended). Or,
  per repo, `JARVIS_LEAD_AGENT=agy` (Neon, `gemini-4-neon-high`),
  `codex` (`gpt-6.3-astra`, effort
  `JARVIS_LEAD_EFFORT`, default high) or `opencode` (ask for its
  `provider/model`: it has no default). Never Fable. Then step 4 gives
  `handoffs/bin/jarvis lead`, per run's hosts.md, "Jarvis on another agent".
- **Plugins to switch off**: from `jq .enabledPlugins ~/.claude/settings.json`,
  only the plainly unused (Stripe with no payments, Swift LSP in a Python
  repo): each enabled plugin adds to every session's start-up tokens. Keep
  `jarvis` and `security-guidance` on.
- **Jev**: installed, inert: `handoffs/bin/jev.sh` lints briefs and summarises
  quiet workers, and sends brief text and terminal bottoms (secret-shaped
  strings masked) to TypeSafe only with a `TYPESAFE_API_KEY`. Skip if the user
  says no.
- **Heavy suites**: scan the scripts (`package.json`, `Makefile`, `justfile`,
  CI config) for Docker, compose, testcontainers, e2e, playwright, anything
  called "full": several at once can stall the machine. Propose wrapping each
  where it's declared, so only one runs at a time:
  `"test:docker": "handoffs/bin/jarvis lock docker -- vitest run --project docker"`.
  Built-in classes: `docker` (one on the machine), `suite` (one per checkout);
  a suite writing shared artifacts in the checkout gets its own
  `JARVIS_LOCK_<class>` line in `jarvis.conf`. Show each change. **"Yes" to the
  defaults doesn't apply it:** edit the scripts only on an explicit yes to the
  wrapping. Logs a suite writes into the checkout go to an ignored folder, or
  `--reuse` never matches.

Say what you assumed where the repo didn't answer.

## 3. Write the files

Replace the placeholders, each from an answer or its default (none stays
empty):

| Placeholder | In | Becomes |
| --- | --- | --- |
| `{{PROJECT_NAME}}` | CLAUDE.md, AGENTS.md, JARVIS.md | project name |
| `{{APP_DIR_NOTE}}` | CLAUDE.md, AGENTS.md | e.g. "The app lives at the repo root." or "The app lives in `app/`; read `app/CLAUDE.md` too." |
| `{{CHECKS}}` | CLAUDE.md, AGENTS.md | the check commands, inserted verbatim as a shell line; do not send a value containing `&` or `/` through `sed` |
| `{{JARVIS_ONLY}}` | JARVIS.md, AGENTS.md | a sentence: "applying SQLite migrations, editing `uv.lock`, tagging releases." |
| `{{VERIFY}}` | JARVIS.md, AGENTS.md | a sentence on how the user checks work |
| `{{SHARED_FILES}}` | JARVIS.md, AGENTS.md | comma-separated paths |
| `{{FREE_TIER_NEVER}}` | JARVIS.md | what must never go to OpenCode |
| `{{MAX_CLAUDE}}`, `{{AMBER}}`, `{{RED}}` | jarvis.conf | `unlimited` or a whole number; numbers (defaults `unlimited`, 50, 75) |

The other `jarvis.conf` keys stay as the template has them, commented at
their defaults: `JARVIS_MAX_CLAUDE_GLOBAL`, `JARVIS_MAX_OPUS`,
`JARVIS_AMBER_GLOBAL`/`_OPUS`, `JARVIS_RED_GLOBAL`/`_OPUS`,
`JARVIS_ACTIVE_MIN`, `JARVIS_PENDING_SEC`, `JARVIS_STALE_MIN`,
`JARVIS_BURN_MIN`, `JARVIS_BURN_AMBER`, the `JARVIS_BUDGET_*` limits,
`JARVIS_FABLE_TTL_MIN`, `JARVIS_FABLE_SUPERSET_AGENT`, `JARVIS_SPAWN_WAIT`,
`JARVIS_OVERLAP` and `JARVIS_VERIFY_MAX_SEC`. When upgrading an existing
`jarvis.conf`, append the ones it lacks.

Set `JARVIS_PLUGIN_VERSION=<"version" in .claude-plugin/plugin.json>`
(uncommented) in `jarvis.conf`. It marks which plugin set the repo up;
`install.sh --upgrade` reads it.

Then:

- Copy `templates/handoffs/` to `<repo>/handoffs/`, keeping the `.gitkeep`s
  (this includes `handoffs/bin/lib/`, which `bin/jarvis` sources and which
  needs no `chmod`, and `handoffs/bin/jarvis-verify.py`,
  `handoffs/bin/jarvis-scope.py`, `handoffs/bin/jarvis-telemetry.py`,
  `handoffs/bin/jarvis-provider.py` and `handoffs/bin/jarvis-usage.py`,
  which run through `python3 -I -B` and need no `chmod`, and so do `jarvis-lessons.py` and `lessons-prompt.txt`), and `chmod +x handoffs/bin/jarvis handoffs/bin/jarvis-lock.pl handoffs/bin/jarvis-headless.py handoffs/bin/jev.sh`.
  Skip `jev.sh` if the user said no to Jev. This also brings
  `handoffs/bin/lead-opencode.mjs`, the OpenCode lead's plugin.
- Copy this plugin's `skills/run/SKILL.md` and `skills/run/references/` to
  `<repo>/handoffs/skills/jarvis-run/` (tracked). A Codex or OpenCode Jarvis
  reads its instructions there, and `jarvis lead` refuses without them.
- Apply the heavy-suite wrappers the user said yes to in the heavy-suites default, and
  any `JARVIS_LOCK_<class>` lines to `jarvis.conf`.
- Copy the hidden `templates/.claude/agents/` folder to
  `<repo>/.claude/agents/`. If the repo already has agents with those names,
  leave them alone and say so.
- **The hidden `.claude/settings.json`**: merge the template into any existing file
  with `jq`, never overwrite it. Keep the user's keys. Append to existing
  hook arrays, including the `PreToolUse` Fable guard. Append the template's
  narrowly reviewed `permissions.allow` rules (each in the
  `handoffs/bin/jarvis …` and `./handoffs/bin/jarvis …` spellings) to any
  existing `permissions.allow` without duplicating them. Remove Jarvis's broad
  `Bash(handoffs/bin/jarvis *)` / `Bash(./handoffs/bin/jarvis *)` rules and its
  retired `lessons select *` and `usage *` rules if an
  earlier build added them; exact `usage` replaces `usage *`. Keep the user's
  other rules and every `deny` and `ask` entry. Add
  `"<plugin>@<marketplace>": false` to `enabledPlugins` for
  each plugin in the plugins default. If the project already sets a `statusLine`,
  put its command in `handoffs/jarvis.conf` as `JARVIS_STATUSLINE_CMD='…'`
  so the tap still runs it. The tap reads the user-level statusline by
  itself. If the user said no to the tap, leave `statusLine` out.
- If the app lives in a subfolder that has its own `CLAUDE.md`, add one line
  at the top of it: "This project runs the Jarvis workflow — see the root
  `CLAUDE.md` and `AGENTS.md`."
- `.gitignore`: add `handoffs/.jev/` and `handoffs/.jarvis/`, which hold
  local logs, readings, watcher state and the lessons store (proposals and
  their raw results; private, never committed), and
  `handoffs/jarvis.local.conf` (one person's team-mode settings, see the
  plugin's `docs/teams.md`). The rest of `handoffs/` is tracked
  on purpose. It is the project's memory.

## 4. Verify and hand over

- Grep the written files for any `{{` left.
- `handoffs/bin/jarvis band` should print a band, or `unknown` until the
  first statusline refresh. `echo '{}' | handoffs/bin/jarvis hook prompt`
  must exit 0 and print nothing. `handoffs/bin/jarvis` with no arguments
  prints its help (that loads every file of `lib/`).
  `handoffs/bin/jarvis lock suite -- true` must exit 0.
- On Superset, confirm the model ids the host accepts:
  `superset agents create --workspace "$SUPERSET_WORKSPACE_ID" --agent claude --model __probe__ --prompt x`
  fails with an error that lists the accepted ids (the same works for
  `--agent codex`). On Ultron, `ultron agent models --agent claude` (and
  `codex`) lists them. On tmux, `claude --help` lists `--model`/`--effort`,
  and the agent CLIs reject a bad model when the worker starts.
- If Jev was installed: `handoffs/bin/jev.sh --dry-run brief
  handoffs/briefs/TEMPLATE.md` should print a JSON request.
- **Fable backstop (user-level: ask first).** Run `handoffs/bin/jarvis fable
  backstop`. If it says the backstop is off, ask the user before `--apply`,
  and say what it does: it writes `availableModels: ["opus","sonnet","haiku"]`
  into their `~/.claude/settings.json` (and Superset's default account, when
  there is one), which is **user-level**, so it applies in every repo and also
  stops their own `/model fable`. It leaves a `settings.json.bak-jarvis-<ts>`
  beside the file, keeps any narrower list they have, and is undone by
  restoring that backup or editing the list. Without it Jarvis still never
  routes to Fable, and spawn still refuses it, but a Claude session could
  pick it up through an Agent-tool model override. On Superset, also offer
  `JARVIS_FABLE_SUPERSET_AGENT` (see the comments in `jarvis.conf`) only if
  the user wants to be able to authorize Fable workers there.
- Tell the user how to start Jarvis, with the command for their host from
  `references/inventory.md`, "Starting Jarvis" (Superset, plain terminal or
  tmux, Ultron, headless, or a non-Claude lead via `handoffs/bin/jarvis lead`).
  Jarvis runs on `claude-opus-5-5` at `high`; workers never run on Fable unless
  the user authorizes one brief with `jarvis fable allow`. On every host Jarvis
  starts the watcher itself (`handoffs/bin/jarvis watch --start`).
- Offer to commit: `chore: add Jarvis workflow`. Commit only if the user
  says yes. In a Jarvis repo, git belongs to Jarvis.

## 5. Upgrading an existing repo

When `handoffs/JARVIS.md` exists and the user asks to upgrade or update Jarvis,
run the installer first. It is in this plugin, two folders up from this file
(`<plugin-dir>/install.sh`, i.e. `../../install.sh`), and runs from the repo
root:

1. `<plugin-dir>/install.sh --upgrade --yes`. Flags: `--lead
   claude|agy|codex|opencode` and `--lead-model <id>` change the lead; `--yes`
   never prompts. It finds what to change by content rather than by version,
   merges `.claude/`, copies `handoffs/bin/` (lib whole, then `jarvis`), the
   run skill's copy and `JARVIS_PLUGIN_VERSION`, and commits nothing. There is no
   preview flag: it stages everything and writes nothing when it refuses.
2. It refuses cleanly, writing nothing, on dirty files it would write,
   running workers (merge or close them first), a `JARVIS_PLUGIN_VERSION`
   newer than the plugin, or bad lead flags. Fix what it names and run it again.
3. It ends with the changed files and a "do by hand" list. Handle each item
   yourself, with `references/upgrading.md` for the version-specific steps.
   Do the by-hand route there too when the repo predates 0.3 (no
   `handoffs/JARVIS.md`: the installer refuses it) or when you cannot run
   `install.sh`.
4. A running watcher keeps the old code until it restarts: the 1.4+ Python
   watcher re-execs itself when the upgrade replaces its files, so check
   `handoffs/bin/jarvis status` and, for an older one, run
   `handoffs/bin/jarvis watch --start` again. Show the user the changed files and offer to commit.

Whichever route, the repo ends with `JARVIS_PLUGIN_VERSION` at this plugin's
version. Then run section 4's checks.

## Notes

- **Without Claude Code**, a clone of this repo can set up a repo with
  `plugins/jarvis/install.sh` (the plugin's `docs/install.md`), which fills
  the same templates, and upgrade a set-up one with `install.sh --upgrade`
  (section 5; `references/upgrading.md`, sections 11 to 13).
- One checkout, many terminals. Workers share it, which is why the git
  rules in `AGENTS.md` are absolute. If the user wants isolated
  worktrees per worker instead, that is Superset's built-in
  `superset:orchestrate` skill, not this one. Say so rather than bending
  this workflow.
- Keep the templates' voice: short rules, plain words, each rule with its
  reason. `CLAUDE.md` and `AGENTS.md` are read by every session, so every
  line in them has to earn its tokens.
- The templates wrap Jarvis-owned sections in `<!-- jarvis:begin <id> -->` /
  `<!-- jarvis:end <id> -->` blocks (`AGENTS.md`, `CLAUDE.md`,
  `handoffs/JARVIS.md`, `handoffs/briefs/TEMPLATE.md`). `install.sh --upgrade`
  refreshes marked blocks, wraps unmarked old repos by anchor, and lists
  malformed markers under "do by hand". Never write project rules inside a
  block: the upgrade moves such a section out, or quotes its lines under "do
  by hand" for you to put back outside. In a judgment upgrade, keep those
  markers around the Jarvis-owned sections and leave the project's text
  outside them as it is.
- `bin/jarvis` and `bin/lib/` are one unit: every upgrade copies both, lib
  first, and replaces lib whole.
