# jarvis:setup — upgrading by hand, version by version

Read this when `install.sh --upgrade` (`SKILL.md`, section 5) printed "do by
hand" items, or the repo predates jarvis 0.3 (which `--upgrade` refuses). The
numbered sections here keep their numbers: "section 1–4" means the sections of
`SKILL.md` ("section 2, heavy suites" is its Interview; "section 3" is Write
the files; "section 4" is Verify and hand over). Sections 5 onward are below; the
`SKILL.md` section 5 is only the entry point, and the first one here (5) is the
migration from 0.2 or earlier.
`install.sh --upgrade` does what sections 11 to 14 describe, and finds what to
change by content rather than by version.

## Every upgrade: copy the plugin's files

A repo is upgraded by doing this step, then following every section from its
own version up to the latest, in order. A repo that has
`handoffs/bin/jarvis-ui.py` or workers in worktrees does section 15's steps 2
and 3 first: the new `bin/jarvis` can no longer stop the one or remove the
others.

1. Replace `handoffs/bin/lib/` whole with the template's: `bin/jarvis` sources
   it and stops with 're-run jarvis:setup' without it. Copy it to
   `handoffs/bin/lib.new`, then
   `rm -rf handoffs/bin/lib && mv handoffs/bin/lib.new handoffs/bin/lib`
   (a repo older than 0.8 has no `lib/` yet: create it). Leave
   `handoffs/bin/hosts/` (the user's own hosts) alone.
2. Copy every other file in the template's `handoffs/bin/` over the repo's,
   skipping `jev.sh` if it was left out at setup, then
   `chmod +x handoffs/bin/jarvis handoffs/bin/jarvis-lock.pl handoffs/bin/jarvis-headless.py handoffs/bin/jev.sh`
   (without `jev.sh` when it isn't there).
3. Copy `skills/run/SKILL.md` and `skills/run/references/` to
   `handoffs/skills/jarvis-run/`, so the repo's copy matches the plugin.
4. Set `JARVIS_PLUGIN_VERSION` in `handoffs/jarvis.conf` to the plugin's
   current version (section 3), replacing any older value.

`install.sh --upgrade` does this step itself.

## 5. Upgrading a repo set up with jarvis 0.2 or earlier

The old layout kept every Jarvis rule in `CLAUDE.md`, which every worker
loaded too. Move it without losing anything project-specific:

1. From the old `CLAUDE.md`, recover the values the old placeholders held:
   the "Only Jarvis does these" sentence, **Verification**, the **Checks**
   line, and the fleet cap (`N+ Claude workers`). Also collect any rule the
   user added by hand.
2. Write the new `CLAUDE.md`, `handoffs/JARVIS.md` and
   `handoffs/jarvis.conf` from the templates using those values. Put
   hand-written rules in `JARVIS.md` if they are Jarvis-only, and in
   `CLAUDE.md` only if every session needs them. The old cap counted
   workers only, and the new one counts Jarvis too. Propose 3, and show the
   user the old number.
3. `OPEN.md`: keep every item. Replace the two header lines with the
   template's, and leave the item lists as they are. `jarvis status`
   rewrites the band line on its first run.
4. Copy the brief template and `AGENTS.md` (merge any project rules into
   it). Merge `.claude/settings.json` as in section 3.
5. Show the user the diff, then list what changed for them. They start the
   watcher once. The first message after a long idle may be stopped once.
   Spawns can now be refused at the cap or by the band.

## 6. Upgrading a repo set up with jarvis 0.3

0.4 runs on tmux (and since 0.5, Ultron) as well as Superset, with any agent CLI
as a worker.

2. Append the `JARVIS_HOST` and `JARVIS_AGENT_*` block from the template
   `jarvis.conf` (commented out, it changes nothing; the defaults are in
   the script).
3. Nothing else changes on Superset. Tell the user: the watcher now starts
   with `handoffs/bin/jarvis watch --start` on any host, and
   `jarvis read | send | close` replace raw `superset terminals` calls.

## 7. Upgrading a repo set up with jarvis 0.5

This release adds the run registry, verified close, `jarvis doctor` and
`jarvis lock`. See the `jarvis:run` skill's `references/lifecycle.md`.

2. Append the `JARVIS_STOP_GRACE` block and the `jarvis lock` comment block
   from the template `jarvis.conf`. Both change nothing until edited.
3. Add the "Run heavy suites only through their lock" rule to `AGENTS.md`,
   the merge gate and the new loop lines to `handoffs/JARVIS.md`, and the
   new **Checks** wording to `handoffs/briefs/TEMPLATE.md`. Keep the
   project's own rules.
4. Do the heavy-suite step (section 2, heavy suites): find the suites,
   propose the wrappers, and edit only on the user's yes.
5. Tell the user: merge now closes every worker of a brief and checks it
   exited; `jarvis close` cancels a worker the same way; `status` ends with
   a `doctor:` line when finished workers or terminals are still around.

## 8. Upgrading a repo set up with jarvis 0.6

This release makes Fable opt-in, counts Claude sessions machine-wide, makes
the band fail closed, adds worker budgets and extends `jarvis usage`.

2. Append the cap, band, budget and Fable blocks from the template
   `jarvis.conf` (commented, so nothing changes until edited). An existing
   `JARVIS_MAX_CLAUDE` stays as it is.
3. Merge the template `.claude/settings.json`: it adds the `PreToolUse`
   Fable guard. Check the statusline tap is there too: **without it the band
   reads amber** (section 2, statusline tap).
4. Update `AGENTS.md` (the budget rule), `handoffs/JARVIS.md` (the budget
   rules section) and `handoffs/briefs/TEMPLATE.md` (the model list and the
   `budget:` line). Keep the project's own rules.
5. Ask the user before `handoffs/bin/jarvis fable backstop --apply` (section
   4), saying it is user-level.
6. Tell the user: Jarvis no longer routes to Fable and sends top-tier work to
   Codex `gpt-6.3-astra`; to use Fable for one brief they type `jarvis fable
   allow <brief>` themselves; spawns are refused past any Claude session cap
   `jarvis.conf` sets (machine-wide, here, Opus; `unlimited` by default); workers are asked for a partial handoff past
   a budget; and `jarvis usage` now shows per-worker cost.

## 9. Upgrading a repo set up with jarvis 0.7

This release adds `jarvis merge --check --verify [--reuse]`, which runs a
brief's checks on HEAD plus only the listed changes in a throwaway worktree,
and spawn's May-touch overlap warning. See the `jarvis:run` skill's
`references/lifecycle.md`.

2. Append the `JARVIS_SPAWN_WAIT`/`JARVIS_OVERLAP` block and the
   `JARVIS_VERIFY_MAX_SEC` lines from the template `jarvis.conf`
   (commented, so nothing changes). If the repo's conf defines a lock class
   named `verify` or `spawn`, rename it: both are now reserved.
3. Update `handoffs/briefs/TEMPLATE.md` (the `- May touch:` row and the
   `bash verify` example under **Checks**) and `handoffs/JARVIS.md` (the
   merge gate, the `--verify` loop line and the **Overlap** rule). Keep the
   project's own rules. Existing briefs need no change.
4. Merge the template `.claude/settings.json` with `jq` as in section 3:
   append the `jarvis hook event working` object to the existing
   `UserPromptSubmit` entry's `hooks` (keep `hook prompt`), and add the
   `Stop`, `Notification` and `SessionEnd` entries, appending to any the
   user already has. Skip any object whose `command` is already there, so
   running the step twice adds nothing. Also append the reviewed
   `permissions.allow` rules from section 3 (skip any already there; remove
   the broad `jarvis *` rules and Jarvis's retired `lessons select *` and
   `usage *` rules; keep the user's other rules and `deny`/`ask`
   entries), so the reviewed commands stop prompting. The hook entries write a worker's state to its
   event file and do nothing in any other session: only a worker has
   `JARVIS_ROLE` from spawn, or a running run record on Superset or Ultron.
5. Lessons: copy the brief template's optional `## Relevant lessons`
   section and the `lessons status`/`show` allow rules; `lessons select`
   prompts because `--paths-from` reads a supplied file. Create no
   `handoffs/LESSONS.md` (`jarvis lessons propose` makes it, after review).
6. Tell the user: spawn now warns when a new brief's May-touch row meets a
   running worker's, and warns "unknown" for a row with prose around its
   paths (`JARVIS_OVERLAP=refuse` makes both a refusal); a brief can mark
   commands as ```` ```bash verify class=light timeout=300 ```` blocks for
   `merge --check --verify`, and a pass there is a pre-merge observation,
   not an approval.

## 10. Upgrading a repo set up with jarvis 1.0

This release brings team mode into the plugin: several people in one repo,
each with their own Jarvis in their own clone, set by an untracked
`handoffs/jarvis.local.conf` (`JARVIS_OWNER`, `JARVIS_OPEN`, `JARVIS_ROLE`).
With `JARVIS_OWNER` set, the notes file is `handoffs/OPEN.<owner>.md` and
`jarvis log` writes `handoffs/log/YYYY-MM.<owner>.md`. Every merge that pushes now fetches and fast-forwards to its upstream first,
and stops before moving anything when it can't. See the plugin's
`docs/teams.md`. Without a local conf nothing else changes.

2. Add `handoffs/jarvis.local.conf` to `.gitignore`.
3. Add the template's **Team mode** bullet to `handoffs/JARVIS.md` and its
   local-conf comment to `handoffs/jarvis.conf`. Keep the project's own
   rules.
4. A repo whose team mode was patched in by hand keeps its conf as it is:
   `handoffs/jarvis.local.conf` with `JARVIS_ROLE` and `JARVIS_OPEN`, and
   `handoffs/.jarvis/local.conf` with `JARVIS_OWNER`, are both read (the
   second after the first). Rename no notes file. The new `bin/jarvis` and
   `lib/` replace the hand patch. Then run `handoffs/bin/jarvis status`.
   Its first line must be `role: … · branch: … · notes: <that person's file>`.
5. Tell the user: a merge that will push now catches up with the branch's
   upstream first (fast-forward only, never a stash). If a teammate's
   commit overlaps uncommitted work, the merge stops with "origin has
   commits this checkout can't fast-forward to" and nothing moves.

## 11. Upgrading a repo set up with jarvis 1.1

This release lets Jarvis itself run on agy, Codex or OpenCode
(`JARVIS_LEAD_AGENT`, started with `handoffs/bin/jarvis lead`), and adds
`jarvis models`. A repo that keeps Claude as Jarvis changes nothing else.

3. Append to `handoffs/jarvis.conf` the template's commented blocks it
   lacks (the lead keys `JARVIS_LEAD_AGENT` … `JARVIS_LEAD_PERMISSIONS`,
   the agy lines, the `JARVIS_TIER_*` map). Add the template's role
   exception to `AGENTS.md`, its "Jarvis on another agent" paragraph to
   `handoffs/JARVIS.md`, and its non-Claude-lead sentence to `CLAUDE.md`.
   Keep the project's own rules.
4. Run `handoffs/bin/jarvis status`. With a non-Claude lead set, its
   `jarvis: <agent>/<model>` line must show no config error.

**Mechanical route:** from the repo root, `plugins/jarvis/install.sh --upgrade
[--lead claude|agy|codex|opencode] [--lead-model <id>] [--yes]` does the
copy step, steps 3 and 4 and the `.claude/` merge. It needs `handoffs/JARVIS.md` (0.3 or later),
finds what to change by content rather than by version, and commits nothing.
It refuses, writing nothing, on dirty files it would write, running workers,
a `JARVIS_PLUGIN_VERSION` newer than the plugin, or bad lead flags. It ends
with the changed files and a "do by hand" list.

## 12. Upgrading a repo set up with jarvis 1.2

This release adds the **headless** host: workers as background processes
with no terminal, resumed in the same conversation by `jarvis send`. It is
the last default, after Superset, Ultron and tmux, so a repo whose Jarvis
runs in one of those changes nothing.

2. Keep `JARVIS_HOST` as the repo has it. Change it to `headless` only if
   the user asks. The template's new `JARVIS_HOST` comment can replace the
   old one.

`install.sh --upgrade` leaves `JARVIS_HOST` alone. It moves no worker to
headless.

## 13. Upgrading a repo set up with jarvis 1.3

This release adds local telemetry, provider advisories and the multi-CLI
usage report, the Rex host and the Python 3.9+ core. It also changes two
defaults: the Claude session caps now default to unlimited (a repo keeps any numeric caps already in `handoffs/jarvis.conf`
until they are changed to `unlimited`), and `JARVIS_BUDGET_CTX` is now
600000 (was 300000).

Nothing to do beyond the copy step.

## 14. Upgrading a repo set up with jarvis 1.4

This release adds the hooks for Vision, the machine-local `vision` CLI
that recalls reviewed rules into briefs. Vision is **off** after setup
and after an upgrade, and nothing here installs or runs `vision`.

2. In `.claude/settings.json`, find the `PreToolUse` group whose hooks
   run `jarvis hook pretool` and add `Bash` to its `matcher`
   (`Agent|Task|Edit|Write|MultiEdit|Bash`), so Vision's guard sees Bash
   calls. Append `|Bash` to a matcher you changed yourself; leave one
   that already lists `Bash` or matches every tool (`*`, `.*` or empty)
   as it is. If that group also holds hooks of your own, leave it
   untouched and add a separate group instead, matcher `Bash`, holding
   only the `jarvis hook pretool` hook, so your hooks don't start
   running on Bash. Every other group and hook stays as it is.
3. Append the template's commented `JARVIS_VISION*` block to
   `handoffs/jarvis.conf` (`JARVIS_VISION=0`, `JARVIS_VISION_RECALL=1`,
   `JARVIS_VISION_RECALL_TOKENS=350`, `JARVIS_VISION_BIN=`), keeping every
   value already there.

`install.sh --upgrade` does these steps, and a second run changes nothing.
To turn Vision on later, put the `vision` CLI on `PATH` (or set
`JARVIS_VISION_BIN` to its path) and set `JARVIS_VISION=1` in
`handoffs/jarvis.conf` or `handoffs/jarvis.local.conf`. Setting it back to
`0` turns it off again.

## 15. Upgrading a repo set up with jarvis 1.5

Workers no longer run the project's full checks for a change those checks
can't reach, such as a landing page or docs that no test reads.

1. In `AGENTS.md`, find the **Checks** rule and add after "report the
   results.": "Skip that only when your change can't affect anything it tests
   (a static page, or docs no test reads): run the brief's own checks instead
   and say so in your handoff." Keep the project's own check commands and any
   wording the user added.

2. The web chat (`jarvis ui`) is gone. Stop a running one with
   `handoffs/bin/jarvis ui --stop` first, then delete
   `handoffs/bin/jarvis-ui.py` and any `JARVIS_UI` line in
   `handoffs/jarvis.conf`. `install.sh --upgrade` deletes the file itself.

3. Worker worktrees (`worktree: yes`, `spawn --worktree`) are gone. **Before
   upgrading**, merge or close every worker that has one: the old version's
   `handoffs/bin/jarvis doctor` lists the trees, and `doctor --apply` removes
   the finished ones. It keeps a closed run's tree for
   `JARVIS_WORKTREE_KEEP_DAYS`; `jarvis close <terminal> --drop-worktree`
   removes that one now and saves its changes as a patch. The new version
   doesn't know the trees. Then delete `handoffs/bin/jarvis-worktree.py`
   (`install.sh --upgrade` does), any `JARVIS_WORKTREE_*` line in
   `handoffs/jarvis.conf`, the `worktree` lines in
   `handoffs/briefs/TEMPLATE.md` and in briefs still to be spawned (spawn
   refuses `worktree: yes`), and the "If your prompt says you work in a
   worktree" rule in `AGENTS.md`.

Step 1 is always by hand: the **Checks** rule holds the project's own
commands, so it sits outside the `jarvis:begin`/`jarvis:end` blocks and
`install.sh --upgrade` leaves it alone.

## 16. Upgrading a repo set up with jarvis 2.0

Claude workers on tmux, Rex and headless no longer skip every permission
check. They start in Claude Code's auto mode, with the git commands only
Jarvis runs denied.

1. Tell the user, and that `JARVIS_WORKER_PERMISSIONS=full` in
   `handoffs/jarvis.conf` brings the old behaviour back.
2. A `JARVIS_AGENT_claude` line of the user's own in `handoffs/jarvis.conf`
   still runs as written on tmux and Rex. If it holds
   `--dangerously-skip-permissions`, ask whether they still want that.
3. `install.sh --upgrade` leaves five new texts alone, as they sit outside
   Jarvis's own blocks. Copy each from the template
   (`skills/setup/templates/`), keeping any wording the user added:
   - `AGENTS.md`, before the **Verification** rule: the rules "File patterns
     in zsh" and "Use it before you call it done".
   - `AGENTS.md`, **When you finish a task**: the sentences from "Write it
     after every check has finished" on. The watcher holds back a handoff with
     a result still to fill in either way.
   - `CLAUDE.md`: the sentence that starts "In zsh a pattern that matches no
     file".
   - `.claude/agents/scout.md`: the last sentence, on quoting file patterns.
     If the user never edited the file, copy the template's over it.
