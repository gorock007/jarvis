# Model routing — who gets which task

Two questions decide everything: **what kind of decision is in this task**,
and **how much Claude usage is left**. Capability first, budget second.

**Fable is never used on Jarvis's own judgment.** A Claude worker runs on
`fable` only when the user authorized that one brief, at their own terminal
(section 2b). Work that would have gone to Fable goes to Codex `gpt-6.3-astra`.
Opus 5.5 is the default for substantial work, and `sonnet` or `haiku` cover
the smaller kinds.

Jarvis itself runs on the agent `handoffs/jarvis.conf` names (3c); on Claude
Code, `claude-opus-5-5` at `high`, which matched Fable in the plugin repo's
routing eval at well under half the cost (`routing-details.md`). Jarvis
doesn't downgrade itself mid-session. When usage gets
tight, it routes *work* away, so the remaining budget goes to coordination.
Changing Jarvis's model means starting a fresh session. A `/model` switch
rewrites the whole cache.

---

## 1. The test that picks the tier

> **Can the brief state what "done" looks like and how to verify it?**

- **No** — the worker has to decide what done means: it's choosing the shape
  of a subsystem, a schema, a prompt strategy; the spec is ambiguous or
  self-contradictory; the cause of the bug is unknown; a wrong call is
  expensive and won't show up in tests. → **Top tier**: Codex `gpt-6.3-astra`,
  or `fable` if the user authorized it for this brief.
- **Yes, and the work is still substantial** — the hard thinking is in the
  brief, not the task: build this endpoint the way the others are built,
  integrate this documented API, write the tests for this module, fix this
  bug with a known repro, hit this measurable performance target. →
  **Workhorse tier.**
- **Yes, and it's small** — a scoped tweak, docs, an audit, a summary. →
  **Light tier.**
- **Yes, and it's mechanical** — rename, reformat, move, one-liner. →
  **Trivial tier.**

Being *large* doesn't make a task top-tier; being *undecided* does. A
two-day feature with a clear spec is workhorse work. A fifty-line change to
how saves get classified is top-tier work.

## 2. Claude Code tiers

| Tier | `--model` | `--effort` | Send it |
| --- | --- | --- | --- |
| Top | `fable`, **only with `jarvis fable allow`** (2b). Otherwise this row is Codex `gpt-6.3-astra` (3). | `high` (`xhigh` when the task is both undecided and large) | New subsystems designed from scratch · data model / schema design · the classification & LLM pipeline, prompt and eval design · cross-cutting refactors touching many files at once · debugging where the cause is unknown · security-sensitive logic · briefs whose spec is ambiguous or contested · anything Jarvis can't cheaply verify afterwards |
| Workhorse | `claude-opus-5-5` (alias `opus`) | `high`; `medium` when the brief is tightly fenced | Well-specified feature work, however big: a new command or endpoint following an existing pattern · integrating a documented API · test suites · a migration with a known shape · a bug with a known repro · performance work with a target number · a second pass on something a top-tier worker already designed |
| Light | `sonnet` | `medium` | Scoped tweaks, docs, reading and auditing, summarising diffs. Also Jarvis's own read-only subagents. |
| Trivial | `haiku` | `low` | Renames, formatting, moving files, one-line fixes — but these are OpenCode's default slice; use `haiku` when OpenCode isn't configured or the task touches anything sensitive. |

`opus` at `high` is the right default for the majority of briefs, and the
tier Jarvis reaches for unless the task genuinely fails the test above. A
task that fails it goes to Codex `gpt-6.3-astra`, not to `fable`. A brief that
came back with questions is not a reason to go up a tier: answer it and let
the same worker finish, or sharpen the brief and respawn at the same tier.

**The workhorse model is Claude Opus 5.5, pinned.** Spawn it as
`--model claude-opus-5-5`, not the `opus` alias. The alias resolves to the
same model on Claude Code 2.1.282 and later, but a pinned id is one thing
fewer to wonder about when a handoff looks off. Everywhere else in these docs
`opus` is shorthand for that id. What matters about Opus 5.5 for routing:

- It is cheaper than Opus 5 per token ($4 / $20 per MTok, cache reads $0.20)
  and cheaper again per finished task — at `medium` it matched or beat
  Opus 5 at `high` on agentic coding with roughly half the tokens, and it
  catches more in code review with fewer false alarms.
- Thinking is always on and can't be disabled, so `--effort` is the only
  cost lever. Pass it explicitly: the API default is `medium`, one level
  below Opus 5's. `high` stays the tier default; use `medium` for a workhorse
  brief that is small and tightly fenced.
- It reports its work in plainer language, which makes handoffs easier to
  review, and reads screenshots and charts accurately without extra tooling.

**Design/build split.** When a task is top-tier only because nobody has
decided the shape yet, consider splitting it: a short `gpt-6.3-astra` brief
that produces the decision (schema, interface, approach — written into the
handoff, no implementation), then an `opus` brief that builds it. Cheaper,
and the decision ends up on the record in `handoffs/merged/`.

## 2b. Fable: only when the user authorizes one brief

`fable` is the most expensive model on the account, and it is the one that
ran a shared 5-hour window out. So the default is no. The user allows one
brief, once, in their own terminal: `handoffs/bin/jarvis fable allow
handoffs/briefs/<file>.md`. Jarvis can't run that, and neither can a worker.

- One authorization is one spawn of that exact text; a respawn or an edited
  brief needs a new one.
- `--force` never passes it, whatever alias names the model, and red refuses
  Fable even when authorized. Amber allows it when authorized.
- When you think a brief really needs Fable, say so to the user in one line,
  with the reason, and put `gpt-6.3-astra` in the brief meanwhile.

Expiry, Superset's setup, the backstop and the log: `routing-details.md`.

## 3. Codex tiers

Two kinds of task go to Codex **always**, whatever the Claude fleet is
doing, because Codex has the capability built in:

| Task | `--model` | `--effort` |
| --- | --- | --- |
| **Any image or media asset** — logos, icons, app-store or social images, doc screenshots, editing or resizing images | `gpt-6.3-astra` | `high` |
| **App testing that needs computer use** — clicking through a real UI, driving a desktop app, verifying a flow a human would click | `gpt-6.3-astra` | `high` |

Everything else stays on Claude Code until the fleet is busy or usage is
tight, except the top tier, which comes here without waiting for either
(Fable is off unless authorized). The same test above picks the Codex tier:

| Tier | `--model` | `--effort` | Send it |
| --- | --- | --- | --- |
| Top | `gpt-6.3-astra` | `high` (`xhigh` when undecided and large) | Every top-tier case unless the user authorized Fable: undecided shape, unknown cause, ambiguous spec, security-sensitive design, end-to-end work across code and tools. Also all media and computer-use work. |
| Workhorse | `gpt-6.2-sol` | `high` | The `opus` cases — well-specified substantial work — **and all security work** (audits, hardening, dependency and vulnerability review, threat modelling), which goes to Sol by preference even when the Claude fleet is free. |
| Light | `gpt-6.1-terra` | `medium` | Everyday scoped work, tests, docs. |
| Trivial | `gpt-6-luna` | `low` | Mechanical edits, and high-volume structured work (extraction, classification, transformation) where a good result is obvious. |

Codex's `max`/`ultra` reasoning modes exist but cost a lot of time; use
`xhigh` as the ceiling unless the user asks otherwise.

## 3b. OpenCode — the free tier

OpenCode runs free models (the list rotates: Union Alpha, Muse Spark,
Nemotron, Ling, MiMo and friends come and go). They cost **nothing against
your Claude or Codex quota**, which makes OpenCode the right first choice for
work that doesn't need a paid model — every small task it absorbs is quota
kept for the work that does.

They are also weaker, smaller-context, and less reliable in long agentic
loops. So OpenCode gets a narrow, well-fenced slice:

| Send it | Don't send it |
| --- | --- |
| Mechanical edits: renames, formatting, moving files, one-line fixes | Anything top-tier or workhorse — undecided shape, ambiguous spec, unknown cause |
| A single well-specified change in one or two files, with a pattern to copy | Work spanning many files, or needing a lot of the codebase in context |
| Tests for existing code where the assertions are obvious | Security work, migrations, dependency changes |
| Docs, comments, config tweaks, README updates | The classification / LLM pipeline, prompts, or anything defining product behaviour |
| Repetitive structured work with an obvious right answer | Anything touching real credentials, real user data, or anything you wouldn't send to a free third-party provider |

That last row matters and isn't about quality: free models are served by
whoever is providing them. Treat an OpenCode worker as an untrusted
destination for data. Fixtures and synthetic samples only.

### When OpenCode is the default, not the fallback

In the **green** band, light and trivial tier work goes to OpenCode *first*
when it passes the table above — not to `sonnet`/`haiku`. Preserving the
Claude pool for top and workhorse briefs is the point. In amber and red it
becomes more valuable still: OpenCode work is free, so the bands never push
work *away* from it.

The brief matters even more here than elsewhere. A weak model with a fuzzy
brief will wander through the repo, touch files it shouldn't, and hand back
something you have to unpick — in a shared checkout that costs you real time.
An OpenCode brief should name the exact files, give the exact pattern, and
fence the scope hard. If you can't fence it that tightly, it isn't an
OpenCode task.

### Spawning

`handoffs/bin/jarvis spawn` handles OpenCode like any worker: header
`worker: opencode`, and the prompt gets the extra fence ("touch only the
files it lists, never run git commands that change state"). Two mechanics
differ from Claude and Codex:

- **No effort.** `spawn` drops it for OpenCode. Superset's agents reject an
  explicit effort override, and the tmux launch line has no flag for it.
- **The model is uncertain.** Which ids OpenCode accepts depends on the
  providers configured on that machine, and the free model list rotates.
  Leave `model:` as a `<placeholder>` to use whatever the user has selected
  in OpenCode's own picker, or check `opencode models` once. Don't hardcode
  a free model name into a brief — it may be gone next week.

### Escalation: fail cheap, once

An OpenCode worker that stalls, loops, ignores the scope fence, or hands back
a handoff that fails checks gets **one** correction over `jarvis send`.
If the second attempt is still wrong, stop: `jarvis close` it, revert
nothing yourself (the worker's edits are uncommitted — have the worker leave
a `status: partial` handoff, or if it's incoherent, note the files it touched
and check them in the diff), and respawn on `sonnet`. Two failed rounds of
babysitting costs more of your context than the Claude tokens you saved.

Track this: if a kind of task keeps bouncing back from OpenCode, it belongs a
tier up, and say so in `OPEN.md` so future sessions don't retry it.

## 3c. agy — Gemini 4 Neon

agy is Google's Antigravity CLI. A Neon worker runs on **Google quota**, so
it costs nothing against Claude or Codex. That holds for every model agy
runs, even a `claude-*` one: agy never counts toward the Claude caps.

| Send it | Why |
| --- | --- |
| **Creative and original writing for people**: website content, blog posts, marketing copy, outside-the-box prose. `gemini-4-neon-high`. Watch Gemini's weekly remaining quota, above all when Jarvis itself runs on agy. | User ruling, 2026-12-08 (narrowed from 2026-11-22). |
| **Overflow** in amber and red, only when Gemini's 5h **and** 7d weekly quotas are green. When Gemini 5h or 7d is amber/red, route coding overflow to **Codex**, not agy. | Preserves Gemini's weekly quota for an agy Jarvis and creative writing. |
| Long-context reading and synthesis: a **candidate**, not a rule. | Waiting on the model eval in `eval/models/`. |

| Don't send it | Why |
| --- | --- |
| **Routine technical docs**: `README.md`, `docs/*.md`, `CHANGELOG.md`, release notes | Stay on Claude `sonnet` (medium), or OpenCode free for tiny mechanical edits. Keeps Gemini's weekly quota for Jarvis coordination and genuine creative writing (user ruling, 2026-12-08). |
| Text meant for agents: `SKILL.md`, `AGENTS.md`, brief templates | Stays on Claude until Neon is tested on it. |
| Security work | Stays on Codex `gpt-6.2-sol`. |
| Sole merge review | Not for an agy worker. An agy **Jarvis** may be the only reviewer of its merges (user ruling, 2026-11-25). |

### Spawning

Header `worker: agy`, and the prompt gets the same fence as OpenCode ("touch
only the files it lists, never run git commands that change state").

- **The model id carries the effort.** `gemini-4-neon-high` names `high`, so
  spawn drops the brief's `effort:` (agy refuses both). With a bare
  `gemini-4-neon`, the brief's effort is passed. The suffixes are `-low`,
  `-medium`, `-high`, `-xhigh` and `-max`.
- **Superset needs setup first** (`references/hosts.md`); tmux doesn't.
- **Gemini quota.** It is read with `agy usage --json` (Antigravity 1.5.22+),
  or `agy -p /quota` when that fails, with no model call. `jarvis status`,
  `band`, the watcher (while agy leads or is the handover target) and the GUI
  chat (while agy leads) refresh it. `status`, `band`, `OPEN.md` and `spawn`
  show its cached 5-hour and weekly remaining % and reset countdown on
  `agy:google:default` (stale after 60 min).
  - Amber warns.
  - A fresh **red** reading (`JARVIS_AGY_QUOTA_RED_5H=20` or
    `JARVIS_AGY_QUOTA_RED_7D=15`) refuses new `worker: agy` spawns and names
    Codex as the fallback. That keeps Gemini quota for an agy Jarvis. Pass
    `--force` (logged in `audit.log`) only if a brief truly needs Gemini.
  - It never changes the Claude caps.
- **A 429 isn't a crash.** Google can answer `RESOURCE_EXHAUSTED` (429) with
  quota left; the worker idles at its prompt and `jarvis status` shows it as
  crashed. Retry later or route the brief elsewhere.

### Jarvis on another agent

A repo may run Jarvis itself on agy, Codex or OpenCode. **Routing the workers
does not change, and never mirrors the lead's own CLI:** an agy Jarvis still
routes coding to Claude, Codex and OpenCode, using `worker: agy` only for
creative writing or green-quota overflow. Never Fable. Setup, and handing the
lead over between agy and Claude: `routing-details.md`.

## 3d. Which id is which tier: `jarvis models`

`handoffs/bin/jarvis models` prints the repo's tier map (which id each tier is
on each CLI); read it when you write a brief's `model:`. New ids are only
suggested, never switched to: put the `new:` lines from `jarvis models check`
in front of the user, who decides. Details: `routing-details.md`.

## 4. The usage ladder

Claude Code usage is shared across Jarvis and every Claude session on the
account, so the budget is one pool. `jarvis status` computes the **band**
and writes it into `handoffs/OPEN.md`. `jarvis spawn` enforces it. The
thresholds are in `handoffs/jarvis.conf`.

| Band | Routing and caps |
| --- | --- |
| **Green: under `JARVIS_AMBER`% (50 by default), and not on pace to use the window** | The table above, unchanged. Light and trivial work still prefers OpenCode, because free work is free in every band. Claude session caps are `unlimited` by default; any set in jarvis.conf apply (section 5). |
| **Amber: `JARVIS_AMBER`% (5h) or `JARVIS_AMBER_7D`% (80, 7d) and over, burning fast, or a reading that is missing or stale** | Caps drop to the amber values where jarvis.conf sets them (`JARVIS_AMBER_GLOBAL`, `JARVIS_AMBER_OPUS`; `unlimited` by default, Jarvis sessions not counted in either). Fable stays unavailable unless authorized, as in every band. Light and trivial tiers are unchanged. Check both 5h and 7d reset countdowns for Claude and agy; route coding overflow to **Codex** first, and use agy `gemini-4-neon-high` for overflow only when Gemini's 5h and 7d quotas are green. Jarvis keeps its model. |
| **Red: `JARVIS_RED`% (5h) or `JARVIS_RED_7D`% (95, 7d) and over, about to run out, a usage-limit message in a worker, or a failed Claude spawn** | Caps drop to the red values where jarvis.conf sets them (`JARVIS_RED_GLOBAL`, `JARVIS_RED_OPUS`; `unlimited` by default). Whatever the caps, new top-tier and workhorse briefs go to **Codex** (`gpt-6.3-astra` / `gpt-6.2-sol`). Claude Code is kept for Jarvis and for workers already in flight. Fable is refused even when authorized. Anything OpenCode can safely take, it takes. Use agy `gemini-4-neon-high` for overflow only when Gemini's 5h and 7d quotas are green (`spawn` refuses `worker: agy` when Gemini 5h or 7d quota is red unless `--force`). Tell the user plainly that you've moved the fleet and why. |

The band fails closed. **No reading, an unreadable one, or one older than
`JARVIS_STALE_MIN` (30) minutes whose window hasn't reset reads as amber**,
and the explanation says "unknown" or "stale". A reading whose window has
since reset counts as green only when it is under 5 hours old. So a repo
whose statusline isn't wired up, or a machine nobody has used for a day, gets
amber (and any amber caps set) until a fresh reading arrives. Fix the cause (`routing-details.md`)
rather than writing the band in by hand.

**Burn rate.** The band also looks at how fast the 5-hour percentage is
rising. Over the last `JARVIS_BURN_MIN` (20) minutes, it is amber when that
pace would use the window up before it resets, or reaches `JARVIS_BURN_AMBER`
(15) points, and red when it would hit 100% within 30 minutes. `jarvis
band` shows it as `burning 18 pts/20 min (100% in 26 min)`.

A band change never touches running workers: **never kill a worker mid-edit**,
its work is uncommitted in the shared checkout. To move one to a cheaper tier
at the user's request, and for how the reading is taken: `routing-details.md`.

## 5. The Claude caps (separate from usage)

Three optional caps on Claude sessions (machine-wide, this checkout, Opus
workers), every one `unlimited` unless `handoffs/jarvis.conf` sets a number.
With none set, the band is what guards the 5-hour window, so watch it before
fanning out. When spawn refuses at a cap, it names who holds each slot: queue
the brief under **To-do** or route it to an agent whose test it passes. Don't
kill running workers or `--force` past a cap unless the user told you to
spend. **Jarvis never stops a session it didn't spawn.** What counts, and the
amber and red values: `routing-details.md`.

## 6. If a model id is rejected

The host validates `--model` before launching and its error names every id
that agent accepts. Pick the same tier from that list (newest flagship →
Top; the balanced one → Workhorse; the cheap one → Light/Trivial) and, if it
recurs, tell the user: `jarvis models accept <cli> <id> --tier <t>` corrects
the tier map for future sessions. If
the pinned `claude-opus-5-5` is what gets rejected, the `opus` alias tracks
the newest Opus release and is the fallback.

## 7. The shadow classifier

Where the repo has `handoffs/bin/jev.sh`, `jev.sh brief <file>` also logs a
tier of its own beside yours. It has **no authority**: it never prints its
verdict, and nothing in this file changes because of it. It exists to find
out, over thirty-odd briefs with recorded outcomes, whether a cheap classifier
agrees with you and whether it's right when it doesn't. The rule for what
happens then is in `references/jev.md`.

## 8. Writing it down

Every brief header carries `worker:`, `model:`, `effort:` — and, when the
band or a cap changed the choice, a note (`model: claude-opus-5-5 (Opus cap
full; was sonnet)`). That way a re-spawn is a copy of one line, and the
record shows why. A top-tier brief names `gpt-6.3-astra` unless the user
authorized Fable for it.
