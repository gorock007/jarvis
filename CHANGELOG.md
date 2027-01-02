# Changelog

## 2.1.1 — 2027-01-02

Upgrading a repo brings more by itself, and the docs use the current names of Paradev and Araniko. Three short texts are still copied by hand: `references/upgrading.md`, section 16.

- **`install.sh --upgrade` brings 2.1's two worker rules:** "Use it before you call it done" and the one on zsh file patterns sat just below the part of `AGENTS.md` that an upgrade keeps current, so only new installs got them. They are inside it now, and a repo that already has them gets no second copy.
- **Docs use the apps' current names:** Superset is now [Paradev](https://paradev.com), and Ultron is Araniko. The README, docs, website and plugin descriptions say so, and give the `paradev` and `araniko` commands. Nothing changes in your setup: `JARVIS_HOST` and `install.sh --host` still take `superset` and `ultron`. The README also has the right number of setup questions, how to upgrade, and the results of the agent-mistakes eval.

## 2.1.0 — 2027-01-02

Claude workers now run with limits, the mistakes agents kept making are fixed, and so are about 70 bugs. Nothing has to change by hand: `install.sh --upgrade` brings all of it but five short texts, which `references/upgrading.md`, section 16, names. If a worker is refused something its brief needs, `JARVIS_WORKER_PERMISSIONS=full` in `jarvis.conf` brings back 2.0's behaviour.

- **Claude workers no longer run with every permission check off:** on tmux, Rex and headless they start in Claude Code's auto mode, which reviews each action, and the git commands only Jarvis runs (`git commit`, `push`, `stash`, `reset`, `gh pr merge` and the like) are denied. "Workers never commit" used to be only a sentence in `AGENTS.md`. A worker that is refused something says so in its handoff. `JARVIS_WORKER_PERMISSIONS=full` in `jarvis.conf` brings the old behaviour back, and `JARVIS_WORKER_DENY` holds the list, which matches a command's text: it stops a slip, not a workaround. A `JARVIS_AGENT_claude` line of your own still runs as written on tmux and Rex. Superset and Ultron start Claude with their own settings, and Codex, OpenCode and agy workers still skip their checks.
- **Some commands refuse what they used to guess at:**
  - `jarvis send` refuses text without quotes, of which it sent only the first word.
  - `jarvis spawn` refuses a `JARVIS_BUDGET_*` value it can't read. `unlimited`, `off` or empty is no limit, and `600k` works. `unlimited`, empty and `600k` used to put every worker over budget at once.
  - `jarvis spawn --after` with nothing behind it looped for ever, and `jarvis watch` took any unknown argument as "start the loop".
  - `jarvis send --keys` on tmux refuses a key name tmux doesn't know; it was typed into the worker as text.
  - `install.sh` refuses when `CLAUDE.md` is a link to `AGENTS.md`, as the lead's and the workers' rules would land in one file. `--upgrade` refuses while the web chat of 1.5 is still running, and names the worker worktrees it no longer manages.
- **A Claude Code Jarvis's merges get their security review again:** the security-guidance plugin reviews a `git commit` or `git push` that Claude Code runs itself, and can't see the ones `jarvis merge` makes, so merged work reached the remote with no review. With that plugin on, `jarvis merge` in Claude Code now commits and closes the worker as before, and ends with the `git push` for Jarvis to run as a command of its own; that push is reviewed. One push after a batch of merges is enough. Without the plugin, with its review switched off, or with Jarvis on agy, Codex or OpenCode (which have no such review), merges push as before.
- **Mistakes Jarvis's agents kept making are fixed, and replayed by a new eval:** two months of sessions were searched for failures that came back again and again, and the ones these texts and commands could prevent were rebuilt as cases (`eval/agents/`, real Claude Code sessions in throwaway repos). The old version passed 19% of them, this one 97% (`docs/benchmarks/2027-01-agent-failures.md`, with what that does not show). What changed for you:
  - **`jarvis lock` tells an agent which classes there are:** in `jarvis lock --help`, and when it is asked for one that doesn't exist. Workers guessed `heavy`, `full` or `light`, were refused, and some then ran the full suite without a lock. `AGENTS.md` and the brief template now name `suite` and `docker`.
  - **One handoff can become several commits without `--force`:** `jarvis merge` accepts listed files that Jarvis has already committed since the worker started, and names the commit. It used to refuse them, and the way past that, `--force`, drops the file-list check too.
  - **`jarvis merge --help` answers**, and Jarvis's own instructions show the `--reason` that `--outcome corrected` needs.
  - **No wake-up for a busy machine when nothing of Jarvis's is running:** the load alert wakes Jarvis only when this checkout has a worker or a selftest running. Otherwise it woke a fresh session that found nothing to stop. `jarvis status` still shows the load.
  - **No "write your handoff now" to a worker that is waiting for its own test run:** the watcher sees the command a Claude worker left running in the background and lets it finish, up to `JARVIS_BUSY_STALL_MIN`.
  - **Handoffs with a result still to fill in wait:** the watcher knows more of the stand-ins workers write (`RESULTS_PLACEHOLDER`, `STAGE4_RESULTS`, "still running"), and `AGENTS.md` says to write the handoff after the last check has ended.
  - **A note after a path in a brief's `May touch` row may hold backticks:** the row used to count as unreadable, and the overlap check was skipped.
  - **A command blocked by an agent's own sandbox says so:** `jarvis lock`, `spawn` and `merge` name the folder they can't write and say to run the command outside the sandbox, and `merge` checks before it moves anything.
  - **Jarvis writes to you in plain words:** what works now, what is being built and what it needs from you, without commit hashes, file paths or terminal ids. A question comes with what it is for and the steps to take. It starts an agreed next phase instead of asking whether to, and runs the checks it can run before leaving any to you.
  - **Workers use the change before they call it done:** `AGENTS.md` asks for the command, script or page that the user or cron runs, not only the tests of the function behind it. It also warns of zsh's `no matches found`, the most common avoidable error in the sessions, which stops a command and looks like an empty result.
- **`OPEN.md` and `jarvis.conf` are never seen half-written:** both were emptied and then filled, so a command reading `OPEN.md` at that moment found no Jarvis session and no workers, and a lead handover could fail on it. The new text now replaces the old in one step. Two commands that change `OPEN.md` at the same moment can still overwrite each other's change.
- **About 70 bugs from an audit of the whole code are fixed,** nearly all with a test that fails on the old code. The ones you may have met:
  - **Merging:** removing a listed file with `git rm` ended a merge after the handoff had already moved. `merge` and `merge --check --verify` could read a handoff's file list differently, so one set was tested and another committed. `--verify --reuse` could report a pass from before Jarvis's own Python code changed. When git refuses the commit, the message says where the handoff is and how to go on.
  - **Stopping processes:** after `/clear`, a worker in tmux pane `%1` could be taken for the closed worker of `%12`, whose leftover processes a merge stops. When `ps` fails, headless commands refuse instead of recording a live worker as closed, and a process that can't be checked is reported as unknown, not stopped.
  - **Watcher:** alerts that arrived while another was being sent were lost, a finished handoff was held back for saying "no checks pending", and a lock that couldn't be removed kept a CPU busy.
  - **PR polling:** one pull request that couldn't be read kept back the alerts for all the others.
  - **Lead handover:** after a failed handover, the next one stopped the lead and couldn't start another. The watcher no longer trusts a managed lead whose supervisor has crashed. An emergency handover is always written, whatever is in `OPEN.md`.
  - **Budgets and usage:** a passing test run that printed "exit 1" counted as failed, and a model's short and full names were two rows in `jarvis usage`.
  - **Fable guard:** an edit that creates a settings file could list Fable in it unnoticed. `jarvis fable backstop --apply` keeps a symlinked `settings.json` a link.
  - **Vision:** `JARVIS_VISION_RECALL` and `JARVIS_VISION_RECALL_TOKENS` had no effect (#6).
  - **Models:** OpenCode ids with a `/` of their own (`openrouter/org/model`) are accepted.
- **`status`, `band` and `spawn` stay fast as telemetry grows:** each call parsed the whole ledger. They now read only what was added since last time, from a small `view.json` kept beside it. With 20 days of data (19 MB), `jarvis band` went from 1.2 to 0.2 s and `jarvis status` from 5.1 to 3.2 s.
- **About 2,400 fewer lines, and no feature removed:** dead and repeated code, tests and docs are gone. What an upgraded repo may notice:
  - `JARVIS.md` is shorter, with the details in the run skill. `handoffs/TEMPLATE.md` is no longer shipped; a copy you have stays, unused.
  - `jarvis lessons propose` no longer writes `changes.diff`; `jarvis lessons show` prints the same diff.
  - A host file of your own that calls Jarvis's internal shell functions may need its own copy of them, as about 15 are gone (`need_host`, `proj_root`, `dur`, `budget_line`, `cap_slot`, `listed_files` and others). `docs/hosts.md` never offered them.
  - Options of the helper scripts that no `jarvis` command passed are gone, such as `jarvis-usage.py report` and `jarvis-telemetry.py read --since-ms`.
- **For contributors, tests take less waiting:**
  - **CI** on a pull request went from 16 to about 3.5 minutes: the selftest runs in three parts, on Linux with the current bash and with 3.2, the version macOS ships. macOS itself runs after each merge to `main`, and a release is tagged only once that run has passed.
  - **Python suites** run their tests side by side, one process per CPU (`lead_handover_test.py`: 460 to 54 s). `installtest.sh`, `captest.sh` and `headlesstest.sh` can run one group (`--group <name>`) or several at once (`GROUP_JOBS=5`).
  - **A failed `eval/selftest.sh`** ends with the names of the failed checks and keeps each suite's whole output in a folder it names.
  - **Checks that could not fail** now can: some suites that stopped halfway still said "all passed", and some checks read the wrong exit status. None of them had hidden a bug in the plugin. The audit's bugs in the tests and hand-run evals are fixed too, among them ways past the spending limit of the lessons replay.

## 2.0.1 — 2026-12-28

Less CPU and memory for the same work. Nothing to change by hand.

- **Full test suites take turns across repos:** the built-in `suite` lock class is now `host 1`, one on the whole machine, where it was one per checkout. Two repos' workers could each run a full suite at once, and both ran slower on an overloaded machine. `JARVIS_LOCK_suite="checkout 1"` in `jarvis.conf` restores the old scope. A copy of `bin/jarvis` that isn't upgraded yet still takes its own per-checkout lease, so the two don't queue behind each other until both are.
- **Counting sessions no longer reads a transcript's tail into memory:** `status`, `sessions` and `spawn` look at the last 200 lines of each live session's transcript to find its model, and rebuilt a growing buffer to do it. They now hold one line at a time. The worst transcript measured went from 1.3–1.5 GB and 2.3 s of CPU to 60 MB and 0.04 s.
- **Telemetry: recording an event no longer re-reads the whole ledger:** each event parsed every row of the checkout's ledger, so turns got slower as it grew. The used ids are now kept with the ledger size they were taken at, and the ledger is parsed again only when that size differs. `jarvis status` also stops re-queuing run records it already imported. On a 6 MB ledger an event went from 265 to 59 ms of CPU.
- **`install.sh` copies a folder at a time:** one `cp` for each folder instead of one for each file. An upgrade from 1.5.0 went from 4.4 to about 2.7 s of CPU; the files, modes and messages are the same.
- **`eval/selftest.sh --for <path>`** skips the suites that never run the shared file you changed, and the lead handover tests run as four parts side by side. A usage-band check that failed when the clock ticked between two calls is fixed.
- **CI** runs one macOS selftest job, on macOS's own bash 3.2, instead of two on the same bash.

## 2.0.0 — 2026-12-27

- **Breaking: worker worktrees are gone** (`worktree: yes`, `worktree-purpose:`, `worktree-base:`, `jarvis spawn --worktree`, `jarvis close --drop-worktree`, `jarvis merge --run`, `JARVIS_WORKTREE_DIR`, `JARVIS_WORKTREE_KEEP_DAYS`, a host's `_worktree`, `handoffs/bin/jarvis-worktree.py`, `lib/worktree.sh`). Every worker edits the shared checkout, and spawn refuses `--worktree` (or any option it doesn't know) and a brief that still says `worktree: yes`. Merge or close worktree workers before you upgrade: the old version's `jarvis doctor` lists their trees and removes them, the new one doesn't know them. A PR fix now happens in a scratch clone (`references/pr-watching.md`). `jarvis merge --check --verify` keeps its own throwaway worktree.
- **Breaking: the web chat is gone** (`jarvis ui`, `jarvis lead --no-ui`, `JARVIS_UI`, `handoffs/bin/jarvis-ui.py`, `lib/ui.sh`). Talk to Jarvis in its terminal, as before. If one is running, stop it with `jarvis ui --stop` before you upgrade; `install.sh --upgrade` deletes its files, and a `JARVIS_UI` line left in `jarvis.conf` does nothing.
- **OpenCode workers' turn events arrive in order:** the events plugin started one `jarvis hook event` per event without waiting for the last, so on a busy machine a slow `stop` could land after the next `working` and the watcher would think a working worker had gone idle. Its calls now run one at a time, in order, still never awaited by OpenCode; one that hangs holds the rest for at most 5 s. Workers spawned before the upgrade keep the old plugin until they are spawned again.
- **A long `jarvis send` arrives whole on tmux and Ultron:** Claude Code keeps only the tail of a long message typed in one go, so the start of long answers was lost. Both now type it in pieces of at most 256 bytes, as Rex already did, then press Enter once; Rex's limit now counts bytes, not characters, so multibyte text no longer makes larger pieces. A piece that fails stops the send with no Enter. When part or all of the text already went in (a later piece or the Enter failed), `jarvis send` exits 74 and says the text sits unsubmitted in the input, instead of "nothing was sent". Superset is unchanged: it delivers a send as one paste.
- **Merges leave evidence for Vision:** with `JARVIS_VISION=1`, `jarvis merge --outcome …` runs `vision emit merge` once after the commit, so Vision can tell which of the rules a brief cited (`- Vision:` lines) held up. It sends the commit id, handoff and brief paths, title, outcome, reason, status, the cited ids, up to 20 listed file names, and `--verified` when a `--check --verify` pass covers exactly what was merged; never a diff or the handoff's text. It gets 5 seconds, and a missing, slow or failing `vision` prints one warning and changes nothing about the merge.
- **Security, `jev.sh`:** a confidence in the TypeSafe reply was pasted into an awk program, so a tampered reply could run a command. It is now passed as data, and anything that isn't a number counts as no confidence (the worker's screen is shown). The API key no longer appears in curl's arguments, where any process listing showed it. Only repos with a `TYPESAFE_API_KEY` were affected; `install.sh --upgrade` brings the fix.
- **`jarvis spawn` says it rewrote the brief and OPEN.md:** after a spawn, the brief's `started:` line and OPEN.md's Running workers line change on disk, which an editor that read them before (Claude Code) reports as an outside change. Spawn now prints a note naming both files so Jarvis re-reads them before editing.
- **"ship 12" lands a pull request:** Jarvis records the commit it reviewed (`jarvis pr reviewed 12 <SHA>`) and, on the user's word, `jarvis pr ship 12` lands that commit or refuses: changed since the review, a draft, conflicts, change requests, or checks that aren't green. `JARVIS_PR_LAND` picks merge (default), squash, rebase, or `project`, for a repo that lands PRs by its own steps: `ship` then only checks the PR and saves the reviewed diff.
- **PR polling watches checks:** one alert when an open PR's checks finish (`checks passed`, `checks FAILED`, or `checks need approval to run`), on GitHub Actions, other check apps and commit statuses. `JARVIS_PR_CHECKS=0` turns it off. A fine-grained gh token needs Checks and Commit statuses, read-only; without them the rest of PR polling works as before.
- **PR polling starts with the PRs already open:** turning it on for a repo now ends its first scan with one alert naming them (`PR polling is on for …, 3 PRs already open: #7, #12, #40`). They used to be learned silently, so an open PR waited until someone touched it. A repo already being polled gets no such alert when it upgrades.
- **`merge --check --verify` never leaves a check running:** a verifier killed in the moment between starting a check and recording its process group left that check running with nothing to stop it. The check now waits until the group is on record, and never starts if the verifier dies first.
- **`install.sh --upgrade` no longer drops your own rules:** it rewrites the text between its `jarvis:begin`/`jarvis:end` lines, and rules a project had written in there (easy to do: the line sits just above a heading) vanished, with "do by hand: nothing". A section of your own now moves, unchanged, to just outside the block, and any other line that isn't Jarvis's is quoted under "do by hand". It tells the two apart by `skills/setup/shipped-lines.txt`, every line the templates ever shipped. If you upgraded before this, look for dropped lines with `git log -p -- AGENTS.md CLAUDE.md handoffs/JARVIS.md`.
- **`install.sh` runs no agent CLI:** its closing `jarvis status` could start a background `agy -p /quota`, which wrote to the home folder. It no longer does.
- **The brief lint advises instead of refusing:** `jarvis spawn` prints what Jev's lint found missing and starts the worker. It used to refuse unless given `--force`, which also passes the caps, the red band and the respawn gate, so getting past a thin brief switched those off too.
- **Faster `status`, `doctor` and statusline:** reading a run record no longer starts a process (both commands read every run there ever was); `status` keeps the lessons hint until a merged handoff, `LESSONS.md` or the day changes, instead of re-reading every merged handoff, and says when that check fails (it used to hide the error); the statusline logs one saved reading a minute, not one per redraw (failed and empty readings are still all logged).
- **`eval/selftest.sh --for <path>` and `--changed`** run only the sections that cover the files given, and every section for shared code or a path they can't place. The slowest suite now starts first.
- **The lead reads less before its first spawn:** `model-routing.md` keeps what picking a worker takes (31 KB → 20 KB); how Fable is authorized, the tier map, caps, usage readings and lead handover moved to `references/routing-details.md`, read when one comes up. Two wrong lines are gone: that Codex is never Jarvis, and that the tier table is in `CLAUDE.md`.
- **CI** no longer runs twelve suites a second time in the `suites` job; `eval/selftest.sh` already runs them on Ubuntu, macOS and macOS's bash 3.2. A pull request is tested once per push, not twice, and a newer push replaces the run in progress.
- **`jarvis lessons` no longer stalls as evidence piles up:** every pass resent, in full, every handoff the current lessons cite, so a repo with enough history went over the 160 KB bundle cap and could never run again. Cited evidence now shares a fixed budget (the longest sources are shortened first, and the prompt says so), changed paths are listed up to 12 per lesson, and a new handoff too big to fit is shortened when it is next in the queue instead of blocking it. Saved snapshots keep the whole text.
- **Removed unused code:** the web UI's Python markdown renderer (the page renders its own), and three definitions nothing read.
- **Workers skip checks their change can't affect:** the `AGENTS.md` template's **Checks** rule told every worker to run the project's full checks before handing off, whatever changed, so a landing-page task ran whole test suites for nothing. A worker whose change can't affect anything those checks test (a static page, or docs no test reads) now runs the brief's own checks instead and says so in its handoff. Repos already set up add the sentence by hand (`references/upgrading.md`, section 15): `install.sh --upgrade` doesn't touch that rule.
- **Codex tier defaults move to the newly offered ids:** top `gpt-6-astra` → `gpt-6.3-astra`, workhorse `gpt-5.6-sol` → `gpt-6.2-sol`, light `gpt-5.6-terra` → `gpt-6.1-terra`, trivial `gpt-5.6-luna` → `gpt-6-luna`, in `lib/defaults.sh` (`JARVIS_TIER_*_codex`, the `JARVIS_MODELS_codex` fallback list), the commented map in `jarvis.conf`, and everywhere the docs and skills name a Codex tier. A Codex Jarvis's default model (`JARVIS_LEAD_MODEL` empty, `install.sh --lead codex`) moves to `gpt-6.3-astra`, and so do the Codex routes `spawn` and the Fable refusals suggest and Jev's shadow verdict. Jev still knows the old ids' tiers, so briefs that name them are compared as before. The new ids were seen as offered by `codex debug models` (`jarvis models check`); nobody has evaluated them against the old ones. Repos already set up keep their copied files until `install.sh --upgrade`, and a `JARVIS_TIER_*` line in their `jarvis.conf` still wins.

## 1.5.0 — 2026-12-15

- **Managed leads & automatic agy ↔ Claude lead handover (Phases 2A–2D):**
  - `jarvis lead` (`[--print] [--force] [--detach] [--no-ui] [--primary | --recover]`) now runs both `agy` and `claude` under a PTY supervisor (`lib/jarvis_core/lead_supervisor.py`) in the same terminal (with logical `jl-…` IDs and `--detach` on headless), enabling same-terminal handovers via `jarvis handover` (`[--to agy|claude [--model] [--effort]]`, `--exec`, `--accept`, `--cancel`, `--retry`, `--status [--json]`).
  - Automatic quota handover in `jarvis watch`: triggers when remaining 5h or 7d quota reaches `JARVIS_LEAD_HANDOVER_PCT` (default `5`, `0` disables) and the fallback has fresh readings above `PCT + JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT` (default `10`) in both windows, bounded by one attempt per depletion episode and `JARVIS_LEAD_HANDOVER_COOLDOWN_MIN=60`; emergencies (0% or generation-bound limit) skip the preparation turn; no automatic switch-back (`jarvis lead --primary`).
  - Generation-fenced delivery: the watcher holds alerts during transitions, pins every send/read/`/clear` to the tick's generation (`jarvis send` overlay codes `74`/`75`/`76`/`69`), archives stale clear markers, and surfaces hold reasons (`handover.hold`) in `jarvis status`.
  - `agy usage --json` (Antigravity 1.5.22+) with `agy -p /quota` fallback (10 s each, shared lock and `agy-quota.tried`), refreshed by `status`, `band`, `jarvis watch` while agy leads or is the target, and `jarvis-ui.py` while agy leads.
- **Local GUI chat (`jarvis ui`, `handoffs/bin/jarvis-ui.py`, `lib/ui.sh`):**
  - Stdlib Python 3.9+ local web chat bound to `127.0.0.1` with a `0600` auth token (`handoffs/.jarvis/ui.url`, never printed by `--status`), detached into its own OS session on `--start` (`--stop`, `--status`, `--open`, or foreground passthrough).
  - Auto-starts and zooms in a Rex browser pane whenever `jarvis lead` launches on Rex (`JARVIS_UI=auto`, `1` for any host, `0` off, `jarvis lead --no-ui` to skip once).
  - Includes a built-in Chat | Terminal tab, default-collapsed Status drawer with worker/handoff/diff actions, color-coded context and agy/Claude quota progress bars with background agy refresh (`--no-quota-refresh`), and Codex / T3 Code-style readable responses (tables, ordered/nested lists, blockquotes, diff-tinted code blocks with Copy buttons, clickable repo-confined file chips via `open_file`, hover message Copy, quiet hairline watcher dividers, and categorized step badges).
- **Opt-in model-free GitHub PR polling (`JARVIS_PR_POLL_MIN`, `lib/jarvis_core/pr_watch.py`):** cached `gh api` (ETag) polling of open PRs, reviews, and comments in `jarvis watch` (default `0`, off) with durable PR inbox, quota-aware batching (`JARVIS_PR_WARM_SEC`, `JARVIS_PR_COLD_SEC`, `JARVIS_PR_AMBER_MIN`, `JARVIS_PR_IGNORE_AUTHORS`, `JARVIS_PR_MAX_COMMENT_WAKES=10`), and PR-head worktree support (`eval/pr_watch_test.py`).
- **Lead idle-clear default, machine-load guards & reliability fixes:**
  - `JARVIS_AGY_IDLE_CLEAR=0` by default (agy's 1M context window keeps context across idle periods; `1` opts back in; Claude, Codex, and OpenCode unchanged).
  - `jarvis status` and `watch` warn on 5-minute load over `JARVIS_LOAD_WARN` × cores and leftover `tmux -L jarvis-selftest` servers (`jarvis leftovers --selftest-tmux`); `eval/selftest.sh` uses a machine-wide `selftest` lease and checks worker prompt / template byte budgets.
  - Rex chunks long sends into ≤256-byte pieces so Claude Code doesn't drop the head; budget test-run counting matches only segments starting with a test runner; watcher flattens control characters in event lines.

- **5h + 7d weekly quota visibility, red Gemini spawn gate, and lead-neutral worker routing:**
  - `jarvis band`, `jarvis status`, and `OPEN.md`'s `Usage band:` line now show both 5-hour and 7-day weekly usage plus reset countdowns (`in XdYh` / `in XhYm`) for Claude and agy (`JARVIS_AMBER_7D=80` / `JARVIS_RED_7D=95` are now configurable in `jarvis.conf`; `agy-quota.json` freshness tightened from 6 h to 60 min).
  - `jarvis spawn` now refuses `worker: agy` when a fresh Gemini 5h (`<= 20%`) or 7d (`<= 15%`) quota reading is red, naming Codex as fallback (overridable with `--force`, logged as `agy-quota-force` in `handoffs/.jarvis/audit.log`).
  - `jarvis:run` (`SKILL.md`, `references/model-routing.md`), `JARVIS.md`, and `lead_role()` (`lib/lead.sh`) explicitly prohibit a non-Claude lead from mirroring its own CLI when choosing workers and direct coding overflow to Codex whenever Gemini's 5h or 7d quota is amber/red.
- **Vision playbook:** `jarvis:run` now clears queued feedback at natural pauses, turns reusable user judgements and verified incident lessons into project-scoped candidates, relays project approval through grouped questions, recalls relevant rules into git-ignored brief sidecars, records only opaque rule ids in tracked files, handles overrides as explicit conflicts, and leaves personal promotion and destructive privacy commands to the user's own terminal. Every question is also appended to the git-ignored `handoffs/.jarvis/questions.log` as the with/without baseline; when Vision is off or unavailable, the existing prompts and workflow are unchanged.
- **Vision end-to-end eval (`eval/vision-e2e.sh`):** runs Vision's phase-1 definition of done and its "nothing personal in git" test against the real `vision` CLI (`VISION_BIN`) and the real hooks and playbook commands, in two throwaway projects; `--assume-promoted` covers everything an agent may run, and `setup` / `finish` hand the user-only promote, review and forget steps to the user's own terminal. Not part of `eval/selftest.sh`. The playbook now logs a Vision candidate question as its label and id only, since `vision forget` can't scrub the question log.
- **Vision runtime integration (opt-in, off by default):** `jarvis vision <command…>` passes through to the machine-wide `vision` CLI (`JARVIS_VISION_BIN`, else `vision` on `PATH`, else `~/.local/bin/vision`) with `--repo-root` set to the checkout; with no binary it prints one stderr line and exits 0, or 127 when `JARVIS_VISION=1`. With `JARVIS_VISION=1`, each message the user types to Jarvis is queued as Vision feedback (`vision feedback queue`, output discarded, a hard 1 s bound, fail-open). A Claude Jarvis's `UserPromptSubmit` hook does it on any host, and adds one context line once the idle guard lets the prompt through. An agy Jarvis's `PreInvocation` hook now reads its payload and does it on a turn's first model call. Slash commands, `[jarvis watch]` wakes, the agy launch prompt and worker terminals are never queued. New keys: `JARVIS_VISION`, `JARVIS_VISION_RECALL`, `JARVIS_VISION_RECALL_TOKENS`, `JARVIS_VISION_BIN`.
- **Bash guard for Vision's user-only commands:** the template `PreToolUse` matcher adds `Bash`. Every session in the checkout is then denied a command that would run `vision promote`, `vision review` or `vision teach --scope personal`: directly, by path, through `jarvis vision`, `env`, `bash -c` / `sh -c`, a chain, or a `jarvis send` text. This holds whether or not Vision is on. A worker's session (any session but Jarvis's own: its terminal, or an external lead's bound session) is also denied `vision feedback queue`, `approve`, `reject`, `edit` and `correct`; and every session is denied `python -m vision…` (with or without `-I`), so agents go through the isolated launcher. These denies raise the bar against a worker forging the user's feedback or approving its own rules, and against repo Python files loading under `-m`; they are not a full fix: the same OS user can still reach the store another way (variable indirection, a script file, a non-Claude agent with no PreToolUse hook). Bash commands that don't mention `vision` still leave before the config loads; that early check reads the input with backslashes and quotes dropped, as the guard does, so `vi""sion`, `vis\ion` and `vi''sion` reach it. `install.sh --upgrade` adds `|Bash` only to a group holding Jarvis's hooks alone; a group the pretool hook shares with the user's own hooks keeps its matcher, and the pretool hook gets a `Bash` group of its own. Offline tests: `eval/visiontest.sh`, in CI and `eval/selftest.sh`.

## 1.4.1 — 2026-12-08

- **Native `jarvis:setup` and `"upgrade Jarvis"` in agy:** split `plugins/jarvis/skills/setup/SKILL.md` (39.4 KB → 19.9 KB, well under agy's 24,000-byte skill limit) into `SKILL.md` plus `references/inventory.md` and `references/upgrading.md`, added `"upgrade Jarvis"` triggers and a direct `install.sh --upgrade --yes` flow so both agy and Claude Code sessions can install or upgrade Jarvis on demand, removed the obsolete agy 24 KB caveat from `run/references/hosts.md`, and added a `< 24000`-byte regression guard for both skills in `eval/selftest.sh`.

## 1.4.0 — 2026-12-08

- **Python 3.9+ core (`handoffs/bin/lib/jarvis_core/`):** migrated `models`, `merge` (filename-safe `## Files`, `git mv` renames), `runs` / `close` / process helpers, `caps` / `sessions`, `prompt_guard` / `watch` (with in-place re-exec on upgrade), and `budget` onto a stdlib-only Python 3.9+ core with lazy CLI startup, clean no-`python3` refusal, zero `__pycache__` writes, and bash-parity unit tests (`eval/core_py_test.py`, 201 tests). Removed superseded `lib/models.sh` and `lib/caps.sh`.
- **Multi-provider observability & telemetry (`jarvis-telemetry.py`, `lib/telemetry.sh`, `jarvis-provider.py`, `jarvis-usage.py`):**
  - **Common ledger:** per-checkout `handoffs/.jarvis/telemetry/events.jsonl` and sanitized machine-wide observation mirror (`~/.jarvis/telemetry/events.jsonl`), with atomic spool/replay, crash-truncation quarantine, launch/hook/headless/statusline/merge producers, and offline tests (`eval/telemetrytest.sh`).
  - **Explicit Claude tap diagnosis & provider advisories:** `jarvis status` now leads with `claude caps: <band> · <tap state>` (`fresh`, `idle/unrefreshed`, `tap-receiving/no-window`, `never-seen`, `awaiting-first-reading`, `reading-missing`, `reading-invalid`, `tap-suspect`, `tap-error`, `stale/unknown-activity`), labels `OPEN.md`'s Usage band `(Claude: ...)`, and lists active/limited provider routes. `jarvis band` adds `--claude`, `--json`, and `--refresh` (exits `2` on unknown options). `jarvis spawn` emits advisory warnings on red/amber/unknown routes without blocking non-Claude spawns or altering Claude/Fable enforcement. Watcher screen-limit episodes freeze unchanged screens and rearm only after clean reads or new turns/invocations.
  - **Advisory agy/Gemini quota tracking:** non-blocking background refresh of `agy -p /quota` (zero model calls, `JARVIS_AGY_QUOTA_REFRESH_MIN=15`, `0` disables; `jarvis band --refresh` on demand) cached in `~/.jarvis/agy-quota.json` with configurable remaining-% amber/red thresholds (`50%/20%` 5h, `40%/15%` 7d). Colours `agy:google:default` in `status`, `band --json`, and `spawn` warnings without ever refusing `worker: agy`.
  - **Unified multi-CLI `jarvis usage`:** works with absent Claude transcripts, adds `--json` directly from the reducer, reports `coord/build` active-time (`hook_turn` / `cli_lifetime`) separately from the Claude API-equivalent USD subset, deduplicates ledger/Git/mtime merges, and tracks 429 vs. other limit episodes.
- **Opt-in worker git worktrees (`jarvis-worktree.py`, `lib/worktree.sh`):** briefs with `worktree: yes` (or `jarvis spawn --worktree`) run in isolated git worktrees under `JARVIS_WORKTREE_DIR` (`~/.jarvis/worktrees`), partitioned out of shared-checkout overlap checks, verified with `merge --verify --source`, staged/applied cleanly on `jarvis merge`, kept for `--after` continuation or cleaned via `--drop-worktree` / `jarvis doctor`, with full offline coverage (`eval/worktreetest.sh`).
- **Rex host (`lib/host-rex.sh`):** native Rex terminal support (auto-detected via `REX_BLOCK`, installer/docs/tests).
- **Default changes & routing updates:**
  - **Claude session caps default to `unlimited`:** `JARVIS_MAX_CLAUDE*`, `JARVIS_AMBER*`, and `JARVIS_RED*` default to `unlimited` (setting whole numbers opts back in; `0` still refuses; existing repos keep any numeric caps in `handoffs/jarvis.conf` until changed to `unlimited`). The Fable gate and red-band routing to Codex are unchanged.
  - **`JARVIS_BUDGET_CTX` default raised `300000` → `600000`** (60% of 1M context window).
  - **Model routing:** routine technical docs (`README.md`, `docs/*.md`, `CHANGELOG.md`, release notes) route to Claude `claude-sonnet-5-5` (medium) to preserve Gemini weekly quota when Jarvis runs on agy; creative/original human writing stays on agy `gemini-4-neon-high`.
- **Reliability, upgrades & CI:**
  - **Lead idle / false `/clear` fix:** a `cleared` stamp in `lead.stamp` and a `lead.launch` whose `terminal:` mismatches `OPEN.md` now read as unknown idle (never re-clearing until a real `working` → `stop` turn arrives); `jarvis start` resets a stale stamp and `jarvis status` calls out the mismatch.
  - **Verified wake delivery (`JARVIS_WAKE_VERIFY_SEC`, `eval/waketest.sh`):** watcher verifies wakes changed Jarvis's screen before clearing the batch and retries only the fresh prompt after a `/clear`.
  - **Managed upgrade blocks (`jarvis:begin` / `jarvis:end`):** `install.sh --upgrade` keeps managed sections in `AGENTS.md`, `CLAUDE.md`, `JARVIS.md`, and `TEMPLATE.md` current while preserving repo edits outside them.
  - **Parallel `eval/selftest.sh` & CI:** child suites run in parallel (`SELFTEST_JOBS`, `--list`, `--filter`, caller env sanitization, ~1,909 checks in ~3.5–4 min), models keep the last saved list on CLI failure, `status` warns when `OPEN.md`'s Jarvis terminal is dead or differs from the current terminal, and CI adds Python 3.9 core tests plus `worktreetest` and `telemetrytest`.

## 1.3.0 — 2026-11-30

- **Built-in `headless` host** (workers without Superset, Ultron or tmux):
  - **Supervisor & host bridge (`handoffs/bin/jarvis-headless.py`, `lib/host-headless.sh`):** runs each worker turn as a supervised noninteractive CLI process in the background with logical `hl-<16 hex>` run IDs, two-stage `prepare`/`activate`/`abort` launch, fixed per-CLI argv (`claude -p`, `codex --no-daemon exec`, `opencode run`, `agy -p`; `JARVIS_AGENT_*` does not apply), rendered logs (`jarvis read <run>`), and resumable conversations across turns via `jarvis send <run> "<text>"` once a turn exits (sending while busy is refused; `--keys` accepts only `esc`/`escape`/`ctrl+c` to send SIGINT, waiting for the supervisor to record `interrupted` before returning). `headless` is the last default when no terminal host is active, and commands on `hl-…` IDs route to headless from any host. `brief_set_started` now reports failed rewrites so headless spawn unwinds cleanly.
  - **Claude caps & continuation:** live headless Claude invocations are tracked in a machine-wide cap index (`~/.jarvis/headless-active/`) so they count toward global, checkout and Opus caps across repos; resuming an exited headless Claude run replaces its own slot rather than double-counting.
  - **Active-time budgets & SIGINT pause:** `min` budgets count only active CLI run seconds from the supervisor (`active_sec_total` deltas, never exited wait time); Claude runs continue to track transcript USD/context/tests (with a telemetry warning when missing), while non-Claude CLIs explicitly report `USD/context/test budgets unavailable for this CLI`. Mid-turn budget hits report that the ask couldn't be delivered, and after `JARVIS_BUDGET_GRACE_MIN` the watcher sends one verified SIGINT (recording `paused` once the CLI and recorded processes exit within 5 s, or `pause_failed` naming survivors — no TERM/KILL escalation; the supervisor no longer passes an ignored SIGINT to the CLI).
  - **External lead & watcher inbox:** on headless, `jarvis start` records `Jarvis session: external · <agent>/<model>` in `OPEN.md` (with `lead.external.json` binding for Claude) and disables automatic wakes and idle clears; `jarvis watch --start` runs the watcher as a background job (`jarvis watch --stop` stops it), and alerts wait in `jarvis status` with a batch token cleared by `jarvis watch --ack <token>`.
  - **Verified ownership, merge `--keep`, leftovers & doctor:** the supervisor polls and records descendants (PID, start time, UID, parent) every 250 ms and re-checks identity before every signal; `jarvis merge` preserves descendants declared under **Processes left running** (`jarvis-headless.py close --keep <pid>:<start>`), while `jarvis close` cancels the full tree. Integrates with `jarvis leftovers` (and `--mine`) and `jarvis doctor` (exited runs awaiting review count as open, not lost; separates `active`, `exited`, `orphaned`, `unknown`, `closing`, `finished` and `missing`; unobserved double-forked descendants are reported as unverified, not killed).
  - **Installer, docs & offline tests:** `plugins/jarvis/install.sh` adds `--host headless`, falls back to `headless` when no terminal host (or tmux < 3.0) is present and `python3`, `perl` and `jq` are on `PATH`, and installs/upgrades `jarvis-headless.py` executable while keeping Claude Code as the default lead; adds `eval/headless_py_test.py` (33 tests) and `eval/headlesstest.sh` + `eval/headless_fakes.py` (~190 end-to-end checks), wired into `eval/selftest.sh` and CI, and refreshes setup/run skill references and public docs.

## 1.2.0 — 2026-11-30

- **agy (Antigravity CLI) workers** on tmux and Superset: launched from `JARVIS_AGENT_agy` in a tmux window or a plain Superset terminal (no Superset agent config needed), with per-run hooks via `--add-dir` (`.agents/hooks.json`) and session-only folder trust. `jarvis spawn` omits `--effort` when the model ID already carries an effort suffix (`-low`..`-max`), and the watcher, Fable checks, brief template, and `Co-Authored-By:` merge trailer all recognise `agy`.
- **Jarvis itself on agy, Codex, or OpenCode** (Claude Code stays the default): unified lead adapter (`lib/lead.sh`), `jarvis lead` (and `--print`), and `JARVIS_LEAD_AGENT` / `JARVIS_LEAD_MODEL` / `JARVIS_LEAD_EFFORT` (Codex only) / `JARVIS_LEAD_PERMISSIONS` (`full` or `ask`, with `ask` refusing launch lines that skip approvals); Fable is refused for any lead. Non-Claude leads get their own hooks (`jarvis hook lead` via `--add-dir` for agy, `-c hooks.*` for Codex, and `lead-opencode.mjs` for OpenCode), root-session binding and generations so stale or worker callbacks are dropped, idle clears (`/clear` or `/new`) with reset confirmation, and loud watcher quota alarms (`jarvis-limit` in `watch.log`, bell, `JARVIS IS LIMITED` in `status`). They stay out of Claude caps, record `<agent>/<model>` in `OPEN.md`, read the run skill from the agy plugin or `handoffs/skills/jarvis-run/`, and lose the prompt guard, statusline, `usage`'s coordinating cost, and `doctor`'s session checks (`docs/hosts.md`, "Jarvis on another agent"). Gemini 4 Neon on agy is no longer marked experimental (opt-in; Claude Code stays the default).
- **`jarvis models` / `check` / `accept` / `ignore`**: free model discovery across installed agent CLIs (`agy models`, `codex debug models`, `opencode models`, and Claude IDs read locally), reporting new versions of mapped families and retired IDs, and managing `JARVIS_TIER_<tier>_<cli>` entries in `jarvis.conf` (Fable refused). `jarvis status` prints `models: N new` and refreshes in the background at most every 24 h (`JARVIS_MODELS_REFRESH_H`).
- **Standalone installer and mechanical upgrade (`plugins/jarvis/install.sh`)**: sets up Jarvis in a repo without Claude Code (`--lead`, `--lead-model`, `--workers`, `--host`, `--checks`, `--yes`), detecting CLIs and hosts, writing templates and `.gitignore` paths, and copying `handoffs/skills/jarvis-run/`. `install.sh --upgrade` upgrades existing 0.3+ repos mechanically (replacing `bin/lib/`, helpers, and any existing run-skill copy; keeping `jarvis.conf` values while adding missing blocks/keys and `JARVIS_PLUGIN_VERSION`; merging `.claude/` when Claude is installed), previewing and confirming on a terminal and refusing — without writing — on dirty target files, running workers, a newer version marker, or invalid lead flags.
- **`jarvis usage` worker breakdown**: adds a `Workers by agent/model` table reporting runs, merged briefs, merge outcomes, handoff statuses, respawns per brief, median wall time, budget hits, and API-equivalent cost where a Claude transcript exists.
- **`eval/models` model comparison harness**: offline-tested suite (`run.sh`, `blind.sh`, `score.sh`, `test.sh`) for comparing Claude, agy, and Codex on local writing, code-review, and long-context tasks (tools off, dry-run cost estimate, per-call cap, resumable reruns, `prompt.md` file delivery for agy prompts over 150 KB, blind N-way judging, and deterministic scoring).
- **Watcher, CI & fixes**: watcher holds the wake on `status: done` handoffs whose `## Checks run` still contains placeholder markers (`RESULTS PENDING`, `FULL_BREW2`, empty body, lone `TBD`/`PENDING`) until rewritten with real results; stale `handoffs/.jarvis/screen-*` records are pruned on close/merge and each watcher tick; CI split into parallel `lint`, `selftest` (including stock macOS bash 3.2), and `suites` (adding `eval/lessons/test.sh`, `eval/models/test.sh`, and `jarvis-lessons.py` compile checks); `OPEN.md` rewrites preserve permissions; `handoffs/NOTES.md` is ignored as a non-handoff; `jarvis merge` files cleanly when all listed paths are git-ignored; `jarvis lessons` accepts 4–64-char hex proposal ID prefixes; `eval/fabletest.sh` unsets `ANTIGRAVITY_AGENT`; revised `AGENTS.md` lead-exception wording avoids spurious Gemini 429s; removed unused `JARVIS_AGY_SUPERSET_AGENT` default.

## 1.1.0 — 2026-11-14

- Team mode (`docs/teams.md`): several people, one Jarvis each, in separate clones of one repo. An untracked `handoffs/jarvis.local.conf` sets `JARVIS_OWNER` (notes in `handoffs/OPEN.<owner>.md`, log in `handoffs/log/YYYY-MM.<owner>.md`), `JARVIS_OPEN` (any notes path) and `JARVIS_ROLE` (`lead` or `contributor`). A contributor's merge refuses the default branch and a detached HEAD, and pushes with `-u origin HEAD`. The early hand-patched `handoffs/.jarvis/local.conf` is still read.
- Every merge that pushes fetches first and fast-forwards to its upstream, stopping before anything moves when it can't; it never stashes.
- Status, the watcher, the caps and the idle guard read and name the actual notes file; the caps find a repo's Jarvis in any `handoffs/OPEN*.md`.

## 1.0.1 — 2026-11-14

- `jarvis merge` leaves out paths that are git-ignored and untracked (a repo that keeps `handoffs/` local), names them, and stops before moving anything when nothing is left to commit; `--check` no longer flags them.
- `jarvis send` on Superset treats an empty answer as a failure and retries once after 2 s (`JARVIS_SEND_RETRY_SEC`).
- `send`, `read`, `close` and `budget` take the 8-character terminal id that `status` prints and expand it to the full id; Superset refused short ids as "not active".

## 1.0.0 — 2026-11-09

- Split `bin/jarvis` (3,075 lines) into a 211-line entry script and 21 modules under `bin/lib/`; CI runs every offline test and strict shellcheck on Ubuntu and macOS.
- Batch watcher wake-ups (`JARVIS_BATCH_SEC`), log each wake with its reason, and handle routine events without waking Jarvis: Codex folder trust, edit approvals inside a brief's May-touch paths, a first nudge for a stalled worker. Claude Code's own trust screen always wakes Jarvis.
- Workers report their state through hooks (`jarvis hook event`: working, stop, notification, ended): Claude Code everywhere, Codex and OpenCode on tmux. A busy worker isn't nudged for a frozen screen until `JARVIS_BUSY_STALL_MIN`.
- `jarvis merge --check --verify [--reuse]` re-runs a handoff's checks in a throwaway worktree holding only its listed files; spawn warns when May-touch scopes overlap (`JARVIS_OVERLAP=warn|refuse`); `doctor` cleans leftover verify worktrees.
- Setup asks 3 questions (checks, Claude cap, statusline tap) instead of 13; README cut to 163 lines with the rest in `docs/`.
- Jarvis's own read-only commands, exact `start`/`status` and `log` run without a permission prompt; everything that spawns, sends, merges or locks still asks (security-reviewed).
- `jarvis log` keeps history out of `OPEN.md`; `jarvis lessons` proposes, reviews and applies lessons from past handoffs for briefs and reviews.
- `merge --outcome corrected --reason checks|scope|logic`; `jarvis usage` reads the same subscription reading as `band`, counts merged handoffs kept out of git, and honours `--until`.
- `jarvis send` on Superset fails loudly when nothing reached the worker.
- Fixes: Codex hook values on tmux were brace-expanded into broken `-c` arguments by some bash builds; verify recorded two finish times a second apart on a fresh run.

## 0.7.1 — 2026-10-30

- Count workers, but not the repository's Jarvis session, toward machine-wide and Opus caps.

## 0.7.0 — 2026-10-30

- Make Fable opt-in and enforce fail-closed model and capacity gates.
- Add machine-wide Claude caps, worker budgets, checkpoints, and pause handling.
- Expand usage reporting with per-worker and per-brief costs, waste signals, and context growth.
- Guard `.claude` parents and symlinked leaves in the pretool hook.

## 0.6.1 — 2026-10-27

- Leave a resumed session's terminal and processes alone.
- Ensure a resumed session after its brief finishes is never treated as the worker.

## 0.6.0 — 2026-10-27

- Add heavy-check policy, merge gates, and lifecycle documentation.
- Add doctor census and cleanup for finished or lost agents, terminals, and runs.
- Add machine-wide leases for heavy commands.
- Record run starts and verify close on merge or close.

## 0.5.0 — 2026-10-20

- Add Ultron as a built-in host.

## 0.4.1 — 2026-10-20

- Rename the project and plugin identity to Jarvis.

## 0.4.0 — 2026-10-20

- Run Jarvis on Superset or tmux, with any agent CLI as a worker.

## 0.3.4 — 2026-10-20

- Stop leftover worker processes when a worker is merged.

## 0.3.3 — 2026-10-18

- Avoid staging a handoff at its old path during merge.

## 0.3.2 — 2026-10-18

- Wake Jarvis for workers stuck at a prompt or frozen, with Codex pre-trusted.

## 0.3.1 — 2026-10-01

- Run Jarvis on Claude Opus 5.5 at high instead of Fable.

## 0.3.0 — 2026-09-30

- Install new files, merge settings, and upgrade 0.2 repositories during setup.
- Use short sessions, event-driven waiting, and commands over turns.
- Move Jarvis rules to handoffs/JARVIS.md and use one brief per phase.
- Add Sonnet subagents, per-merge security review, and budget-enforced routine commands.
- Add Opus routing and optional Jev helpers.

## 0.1.1 — 2026-09-17

- Add the Jarvis plugin with setup and run skills.
