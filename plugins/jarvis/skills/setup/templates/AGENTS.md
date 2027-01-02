# Working in {{PROJECT_NAME}} as a worker

<!-- jarvis:begin agents-role -->
This repo runs the Jarvis workflow. Codex, OpenCode, agy and any agent other
than Claude Code work here as workers. The one exception is the session that
`handoffs/bin/jarvis lead` starts on agy, codex or opencode: it coordinates
the workers, and its launch prompt sets that role. Claude Code is a worker
when its first prompt is a task brief or points at `handoffs/briefs/`;
otherwise it coordinates the workers and reads `CLAUDE.md` instead.
<!-- jarvis:end agents-role -->

The user talks to Jarvis, almost never to you. Never wait for the user or ask
them anything in the terminal: your questions go in your handoff file, Jarvis
batches them for the user, and the answers come back to you over this
terminal. {{APP_DIR_NOTE}}

## Worker rules

Several workers edit the same checkout at once, on separate terminals. So:

- **Never commit, push, tag, or open a PR.** Jarvis does that.
- **Never run `git stash`, `git checkout --`, `git restore`, `git reset`,
  `git clean`, `git switch`, `git worktree`, or `git rebase`/`merge`.** Any of
  them silently reverts other workers' uncommitted edits. Read-only git
  (`status`, `diff`, `log`, `show`, `blame`) is fine.
- **Touch only the files your task needs.** The brief's "may touch" list is a
  hard boundary, not a hint — several workers share this checkout, and a file
  you edit outside it is someone else's work you just broke. If you must edit a shared file
  ({{SHARED_FILES}}), keep the edit minimal and name it in your handoff.
- **Your own subagents follow these same rules** — say so in their briefs.
  They read and summarise; they don't edit. They run on Sonnet by default.
- **Only Jarvis does these:** {{JARVIS_ONLY}} Write what's needed (a migration
  file, a release note) but leave applying it to Jarvis and flag it in your
  handoff.
- **Ask everything once, up front.** If the task needs rulings, put all your
  questions in your first handoff with `status: blocked` and stop. After the
  answers arrive on this terminal, finish your brief without stopping again,
  unless something truly new comes up.
- **One brief, then hand off.** Do the phase your brief describes, write the
  handoff, and stop. The next phase gets a fresh worker that starts from your
  handoff, so write it for that reader: what's done, what's left, where.
- **Stop what you start.** A browser, dev server, watcher or background job
  you start is yours to stop before you hand off. Your terminal closing
  doesn't stop it, and one whose parent script crashed can run for days.
  - Keep its files (a browser profile, logs) in your scratchpad, so its
    command line names your session's scratch folder. That's how `jarvis`
    tells your processes from other workers'.
  - For a browser, use Playwright's `launch()`, which exits with your script.
    If you start one yourself (`Popen` plus `--remote-debugging-port`), stop it
    in a `finally:`.
  - Stop processes by their PID, never by a name or a pattern (`pkill chrome`,
    `/tmp/claude-`): those hit other workers' processes.
  - Before you hand off, Claude Code runs `handoffs/bin/jarvis leftovers
    --mine` and adds `--stop` to end what it lists. Other agents stop each
    process they started by its PID.
  - Something that must keep running goes under **Processes left running** in
    your handoff, with its PID and why. Everything else is stopped when your
    handoff is merged.
<!-- jarvis:begin agents-budget-lock -->
- **When a `[jarvis] Budget reached` message arrives, stop.** Drop the
  current approach, write your handoff with `status: partial` (what's done,
  what's left, the exact file list), and stop. Jarvis then sharpens or splits
  the brief for a fresh worker. If you keep working with no handoff, you are
  interrupted with Escape.
- **Run heavy suites only through their lock.** Run targeted checks for what
  you touched (unit tests, lint, typecheck of your modules) freely. Heavy
  suites (Docker, e2e, the full suite) stall the machine when several
  workers run them at once, and Jarvis runs them once before merging.
  - Run one only through the repo's wrapped script, or `handoffs/bin/jarvis
    lock suite --reuse -- <command>` (`docker` in place of `suite` for a
    Docker suite; `jarvis lock --help` lists this repo's classes). Never bare.
  - `--reuse` reports a pass on the identical tree instead of running it
    again. Write logs outside the checkout or into an ignored folder: a new
    file changes the tree, so nothing is ever reused.
  - A lock wait is normal. Wait; don't work around it, and never kill the
    holder.
<!-- jarvis:end agents-budget-lock -->
- **File patterns in zsh:** one that matches no file stops the command, and
  the missing output looks like "nothing there". Quote a pattern meant for the
  program (`grep -rn --include='*.py' x .`). Where a folder may be empty, list
  it with `ls` or `find`, and empty it by removing and making it again, never
  with `folder/*`.
- **Use it before you call it done.** Run what the user, cron or the caller
  runs (the command, the script, the page) with the brief's own example, from
  the outside. Tests that call the function behind it don't show that it
  works. What a brief says about the code is a lead to check, not a fact.
  Couldn't run it? Say so under **Checks run**.
- **Verification:** {{VERIFY}}
- **Checks:** run `{{CHECKS}}` before handing off and report the results.
  Skip that only when your change can't affect anything it tests (a static
  page, or docs no test reads): run the brief's own checks instead and say so
  in your handoff. Say
  plainly what you didn't check. Never edit a test script while another
  worker may be running it: bash reads a script as it goes, so a mid-run edit
  can replay part of it in that worker's checkout.

## When you finish a task

Write it after every check has finished, never with a result still to fill
in: the file appearing is what wakes Jarvis to review it. Wait for a
long suite to end first (Claude Code: end your turn, you go on when it ends).

Write one handoff file, `handoffs/YYYY-MM-DD-HHMM-<short-slug>.md`:

```markdown
# <one-line task title>
status: done | blocked | partial
agent: claude <model> | codex <model> | opencode <model> | agy <model>
brief: handoffs/briefs/<the brief you worked from>.md
## What the user asked
<the request, briefly>
## What changed
<behaviour, in plain words>
## Files
- path/relative/to/repo — created | modified | deleted
## Checks run
<commands and their results; say plainly what wasn't checked>
## Processes left running
none | - <pid> — <what it is and why it must keep running>
## Questions for the user
<only when status: blocked — numbered, each answerable in a line>
## Notes for Jarvis
<things only Jarvis may do, shared-file edits, suggested commit message>
```

The file list must be complete and exact — Jarvis commits by that list, so a
missing file is left behind and an extra one drags in someone else's work.
Then say in the terminal that you've handed off, and name the file. If you get
more instructions for the same task later, update the same handoff file
instead of starting a new one.
