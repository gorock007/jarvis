# Installation

Pick **one** of these.

## Option 1: Claude Code plugin marketplace (recommended)

Inside Claude Code:

```
/plugin marketplace add gorock007/jarvis
/plugin install jarvis@jarvis
```

Updates arrive through `/plugin`, and the skills are named `jarvis:setup`
and `jarvis:run`.

## Option 2: Skills CLI

For Claude Code, Codex, or any agent that reads `SKILL.md` files:

```bash
npx skills add gorock007/jarvis
```

It finds two skills, `setup` and `run`. Install both. They are called `setup`
and `run` (the `name:` in each `SKILL.md`), without the `jarvis:` prefix a
plugin install adds. To start, say "set up Jarvis in this repo" for `setup`,
and in the start prompt (see [Start Jarvis](hosts.md#start-jarvis)) write
"Use the run skill" where it says "Use the jarvis:run skill".

## Option 3: Manual

```bash
git clone https://github.com/gorock007/jarvis.git
mkdir -p ~/.claude/skills
cp -R jarvis/plugins/jarvis/skills/setup ~/.claude/skills/jarvis-setup
cp -R jarvis/plugins/jarvis/skills/run   ~/.claude/skills/jarvis-run
```

The folders are named `jarvis-setup` and `jarvis-run`, but the skills inside
are still called `setup` and `run` (the `name:` in each `SKILL.md`). Start them
the same way as under Option 2: "set up Jarvis in this repo", and "Use the run
skill" in the start prompt.

## Option 4: Without Claude Code (`install.sh`)

For a repo whose Jarvis runs on agy, Codex or OpenCode, with no Claude Code
on the machine. Clone this repo once, then run its installer from the root
of the repo you're setting up:

```bash
git clone https://github.com/gorock007/jarvis.git ~/src/jarvis
cd path/to/your-repo
~/src/jarvis/plugins/jarvis/install.sh
```

It finds the agent CLIs and hosts on your PATH, and asks its questions only
when it runs in a terminal. It fills in the same templates `jarvis:setup`
uses, copies the run skill a Codex or OpenCode Jarvis reads to
`handoffs/skills/jarvis-run/`, and ends by printing the next step.

| Flag | What it sets |
| --- | --- |
| `--lead claude\|agy\|codex\|opencode` | The agent Jarvis runs on. Default: `claude` if it's installed, else `codex`, `agy`, `opencode`, in that order. |
| `--lead-model <id>` | Jarvis's model. Defaults: claude `claude-opus-5-5`, agy `gemini-4-neon-high`, codex `gpt-6.3-astra`. OpenCode has none: give `provider/model`. |
| `--workers a,b` | The agents workers may run on, comma-separated. |
| `--host superset\|ultron\|tmux\|headless` | The host the workers run on. Default order: `superset`, `ultron`, `tmux` (3.0+), then `headless` as fallback when `python3`, `perl` and `jq` are on `PATH`. |
| `--checks "<cmd>"` | The checks workers run before handing off. |
| `--yes` | Take the defaults without asking. |

When no terminal host (or only `tmux` older than 3.0) is available,
`install.sh` falls back to `headless` as long as `python3`, `perl` and `jq`
are on `PATH`. If any of those three is missing (or `--host headless` is
passed without them), it refuses without writing anything. Claude Code still
stays the default lead when installed.

It refuses any Fable model, and a repo that already has `handoffs/JARVIS.md`
(upgrade that one with `install.sh --upgrade` or `jarvis:setup`). For an agy
lead it prints the `agy plugin install …` line for you to run; it doesn't run it.

### Upgrade an existing install

From the root of a repo set up with Jarvis 0.3 or later, run:

```bash
~/src/jarvis/plugins/jarvis/install.sh --upgrade [--lead claude|agy|codex|opencode] [--lead-model <id>] [--yes]
```

`--workers`, `--host`, and `--checks` are refused with `--upgrade` (exit 2):
the existing values stay in place. On a terminal it shows the proposed changes
and asks before writing; `--yes` skips that question. It commits nothing.

An upgrade requires `handoffs/JARVIS.md`; a 0.2 layout must still go through
`jarvis:setup`. It writes nothing if a file it would change has uncommitted
changes (and names it), `OPEN.md` lists running workers,
`JARVIS_PLUGIN_VERSION` is newer than this clone, or a lead option is invalid:
Fable models, an OpenCode lead without `provider/model`, and a lead CLI absent
from `PATH` are all refused.

It replaces `handoffs/bin/lib/` as a whole, the other bin helpers (including
`jarvis-headless.py`, marked executable), and an existing run-skill copy. It
adds missing `jarvis.conf` blocks and keys (including `JARVIS_PLUGIN_VERSION`),
the applicable `CLAUDE.md` and `JARVIS.md` paragraphs, missing template files,
`.gitignore` lines, and `.claude/` when `claude` is installed. It keeps every
existing `jarvis.conf` value, project rules, `handoffs/bin/hosts/`, and your
agents; it does not add `jev.sh` when it is absent.

The Jarvis-owned sections of `AGENTS.md`, `CLAUDE.md`, `handoffs/JARVIS.md` and
`handoffs/briefs/TEMPLATE.md` sit between `<!-- jarvis:begin <id> -->` and
`<!-- jarvis:end <id> -->` lines (eight blocks in all). `--upgrade` makes each
marked block match the template and leaves everything outside the markers
alone, so keep your own text outside them. Text of yours that ended up inside
a block isn't lost: a section with a heading of its own moves, unchanged, to
just outside the block, and any other line that isn't Jarvis's is quoted under
"do by hand". In a repo without markers it wraps the old sections by anchor;
`## The loop` and `## Budget rules` in `JARVIS.md` are replaced whole, with the
same care for your text, and named in the summary. A file with malformed markers (unclosed, duplicate, or end before
begin), or a customized `TEMPLATE.md` with no markers, is left untouched and
listed under "do by hand".

At the end it prints the changed-file list, any "do by hand" items, and the
`jarvis:` line from `jarvis status`. For an agy lead, it also prints (but does
not run) `agy plugin install <plugin>`.

Recommended leads: Claude Opus 5.5, or Gemini Neon on agy (opt-in: Claude
Code stays the default). How each lead starts, and what
it lacks next to a Claude Jarvis: [Jarvis on another agent](hosts.md#jarvis-on-another-agent).

## Check that it installed

Open a new Claude Code session and ask *"what skills do you have?"* You should
see `setup` and `run` from the `jarvis` plugin.

## Moving from superset-jarvis

The repo was renamed from `gorock007/superset-jarvis` in 0.4.1, and the
plugin is now `jarvis@jarvis`. An install under the old name keeps updating
through GitHub's redirect for now, but move it over once:

```
claude plugin marketplace remove superset-jarvis
claude plugin marketplace add gorock007/jarvis
claude plugin install jarvis@jarvis
```

Repos you set up with Jarvis need no changes.
