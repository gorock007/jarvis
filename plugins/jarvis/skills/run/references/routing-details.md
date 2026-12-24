# Routing details — read when you need one of these

`model-routing.md` holds what picking a worker takes. This file holds the
mechanics behind it; nothing here has to be read before spawning.

- Fable: authorizing, expiry, the backstop
- Jarvis on another agent, and handing the lead over
- `jarvis models`: the tier map and new ids
- Moving a running worker to a cheaper tier
- How usage is read
- The Claude caps: what counts, amber and red values
- Why Opus 5.5 and not Fable for Jarvis

## Fable: authorizing, expiry, the backstop

`fable` is the most expensive model on the account, and on a shared
5-hour window it is the one that ran it out. So the default is no. A Claude
worker runs on it only when the user allowed that brief, once:

```bash
handoffs/bin/jarvis fable allow handoffs/briefs/<file>.md   # the user, in their own terminal
```

`allow` prints the brief's title and checkout, and asks for its slug typed
back. It refuses from inside an agent session or without a real terminal, so
Jarvis can't run it. Jarvis can't authorize Fable for itself, and neither
can a worker.

- **One authorization, one spawn.** It names the brief's file and a hash of
  its text (the `started:` lines aside), so editing `model:` or the body
  voids it. It is used up by the spawn that launches the run, and expires
  after `JARVIS_FABLE_TTL_MIN` minutes (120). A respawn needs a new one.
- **Every alias counts.** Any model that names fable, in any case, with or
  without a `[1m]` suffix, on any worker agent, is Fable. `--force` doesn't
  pass the check. The red band refuses Fable even when authorized.
- **Amber allows it** when authorized. The caps still apply, and Fable
  counts against the Opus cap.
- **Superset** can't add a setting to one launch, so an authorized Fable
  worker there needs an agent config of its own: set
  `JARVIS_FABLE_SUPERSET_AGENT` in `jarvis.conf` (the steps are in the
  comments there). Unset, spawn refuses Fable on Superset. tmux and Ultron
  lift the block for that one launch.
- **The Claude Code side.** `jarvis fable backstop --apply` writes
  `availableModels: ["opus","sonnet","haiku"]` into the user-level
  `~/.claude/settings.json`, so Claude Code itself substitutes Opus for
  Fable, including for an Agent-tool `model:` override. It is user-level,
  so it also stops the user's own `/model fable`: the user decides. A
  PreToolUse hook (`jarvis hook pretool`) denies a Fable subagent and any
  edit that adds Fable to a settings allowlist. Spawn refuses when the
  environment or any settings file would route a worker to Fable.
- **The record.** Every allow, denial, use and revoke is a line in
  `~/.jarvis/fable/audit.log`. `jarvis fable list` shows pending and used
  authorizations and the log tail, `jarvis fable revoke <brief>` cancels one.
  `jarvis status` shows `fable: blocked (backstop on)`, or the command to turn
  the backstop on.

When Jarvis thinks a brief really needs Fable, it says so to the user in one
line, with the reason, and puts `gpt-6.3-astra` in the brief meanwhile. If
the user then runs `fable allow`, change `model:` to `fable` and spawn.

## Jarvis on another agent

A repo may run Jarvis itself on agy, Codex or OpenCode:
`JARVIS_LEAD_AGENT=agy|codex|opencode` in `jarvis.conf` (`JARVIS_LEAD_MODEL`:
agy `gemini-4-neon-high`, codex `gpt-6.3-astra`, opencode a required
`provider/model`), started with `handoffs/bin/jarvis lead`. It is a per-repo
choice; Claude stays the default. Recommended: Claude Opus 5.5, or Neon on
agy (opt-in). Never Fable. **Routing the workers does not change, and never
mirrors the lead's own CLI:** an agy Jarvis still routes coding to Claude,
Codex and OpenCode per `model-routing.md`, using `worker: agy` only for creative
writing or green-quota overflow — never as a default just because Jarvis
itself runs on agy. The band and caps are still the Claude fleet's, and a
non-Claude Jarvis doesn't count toward them. The sole-review ruling in `model-routing.md` 3c
names a Neon Jarvis; it gives no free model sole review.

**Lead handover.** A managed lead, agy or Claude started with `jarvis lead`,
can hand the lead to the other in the same terminal. You can do it with
`jarvis handover`, or the watcher does it when the lead has
`JARVIS_LEAD_HANDOVER_PCT` (default 5) % or less left in its 5h or 7d window.
The target needs fresh readings above PCT + `JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT`
(default 10) in both windows. It never switches back on its own: `jarvis lead
--primary` asks for `jarvis.conf`'s lead back. An incoming lead routes the
workers by `model-routing.md` too, checking both 5h and 7d quotas, and never mirrors
its own CLI. Codex and OpenCode leads are never handed over.

Setup, what it loses, its quota notice and the handover:
`references/hosts.md`, "Jarvis on another agent" and "Lead handover".

## `jarvis models`: the tier map and new ids

The tables in `model-routing.md` say which tier a task needs. The **tier map** in
`handoffs/jarvis.conf` says which id that tier is on each CLI today:
`JARVIS_TIER_<top|workhorse|light|trivial|free>_<cli>=<id>`, with the
defaults in `lib/defaults.sh`. When you write a brief's `model:`, read the
map with `handoffs/bin/jarvis models`. It also lists what each installed
CLI offers right now. Spawn still takes the id written in the brief.

- **New ids are only suggested, never switched to** (user ruling,
  2026-11-25). `jarvis models check` prints `new: <cli> <id> — suggest tier
  <t>?` (repeated until it's dealt with) and `gone: …` (printed once).
  `jarvis status` shows `models: N new — jarvis models check` from a
  background refresh at most once a day (`JARVIS_MODELS_REFRESH_H`).
  Put the lines in front of the user. Only they decide:
  `jarvis models accept <cli> <id> --tier <t>` writes the map line, and
  `jarvis models ignore <cli> <id>` drops the suggestion.
- **The suggestion is mechanical.** A newer version of an id the map
  already holds, with the same effort suffix, gets that id's tier
  (`gpt-6-sol` → the tier of `gpt-5.6-sol`). An opencode id gets `free`.
  Anything else gets "ignore". When a CLI is listed for the first time,
  everything it offers is recorded quietly, except newer versions of mapped
  families.
- **The claude rows are pinned ids**, not the `opus`/`sonnet`/`haiku`
  aliases: an alias moves to a new release without anyone accepting it.
  Claude Code has no list command, so `jarvis models` reads the ids out of
  the installed program. A new Claude release shows up after Claude Code
  updates. When the program can't be read, the ids come from
  `JARVIS_MODELS_claude`, and new ones have to be added there by hand.
- **Fable is never mapped.** It is listed as `gated: jarvis fable allow`,
  and `accept` refuses it.
- Listing calls no model and costs nothing: `agy models`,
  `codex debug models`, `opencode models`.

## Moving a running worker to a cheaper tier

Never kill a worker mid-edit: its work is uncommitted in the shared
checkout and would be lost. A band change doesn't touch running workers. If
caps set in jarvis.conf are now exceeded, new spawns wait. If the user wants a running
worker moved to a cheaper tier (and in the rare case of a running authorized
`fable` worker):

1. `jarvis send` it: *"Usage band changed. Finish the phase you're on, write a `status: partial` handoff with the exact file list and what's left, then stop."*
2. When the handoff appears, review and commit what's done as normal.
3. `jarvis close` the terminal (merge closes it for you unless you passed `--keep-open`).
4. Change the brief header to the cheaper `model:` and note why
   (`model: claude-opus-5-5 (usage band; was fable)`). Then respawn from the
   **same brief**, naming the partial handoff so the new worker picks up
   where the old one stopped:

```bash
handoffs/bin/jarvis spawn handoffs/briefs/<file>.md --after handoffs/merged/<partial>.md
```

The respawn must not name `fable` again: the old authorization was used up,
and the user didn't give a new one. A worker already near the end of its last
phase is worth letting finish instead. Switching costs a handoff cycle.

## How usage is read

No host reports Claude usage (there is no `superset usage`). Claude Code itself hands its
statusline the account's rate-limit numbers: 5-hour and 7-day percentages
and when each resets. The statusline is `jarvis statusline`, a tap that
saves those numbers machine-wide to `~/.jarvis/usage.json` (and a copy under
`handoffs/.jarvis/`), appends one line a minute to `~/.jarvis/usage.hist`
for the burn rate, and then runs the user's own statusline unchanged. Every
Claude session whose repo has the tap refreshes the reading, workers
included, since they all spend from one account. **A repo without the tap
contributes nothing**, so wire it into at least the repo Jarvis runs in.

- **`jarvis band` / `jarvis status`** compute the band from that reading:
  the percentage, how far into the window you are, the pace (the percentage
  projected to the end of the window) and the burn rate.
- **No reading** (`band: amber unknown band…`): the tap hasn't run yet.
  Check the statusline setup (`jarvis:setup`). The caps stay at amber
  meanwhile, and writing a band into `OPEN.md` doesn't change that: spawn
  reads the reading, not `OPEN.md`.
- **Worker terminals**: `jarvis read` shows a usage-limit or rate-limit
  message when one is hit. One of those means Red for that fleet regardless
  of what the percentage said.
- **A failed spawn** (`jarvis spawn` of a Claude brief fails at the host) is
  also Red.
- **The user** may just tell you ("I'm at 60%"). Take it for your own
  routing choices and record it. Spawn's caps still follow the reading.

`jarvis status` writes the band and the time into `OPEN.md`
(`Usage band: amber (5h 58% used, 14:20)`). A band computed from real
readings can loosen as the window rolls on. That's correct: it reflects the
actual pace.

## The Claude caps: what counts, amber and red values

There are three caps (`handoffs/jarvis.conf`), and every one is `unlimited`
by default, so Jarvis and its workers can use Opus and the other Claude
models fully, in one repo or many. A whole number opts into a cap (`0`
included: none at all; `off` or empty mean unlimited too). Once one is set,
`jarvis spawn` refuses a Claude worker that would put the machine past it.
`jarvis sessions` and `jarvis status` show the live counts and limits:
`n of limit` for a cap that is set, `n` alone for one that isn't, and
`— uncapped` when none is.

| Cap | Green | Amber | Red | Setting |
| --- | --- | --- | --- | --- |
| Active Claude sessions, **machine-wide**, every repo and the user's own included, Jarvis sessions not counted | unlimited | unlimited | unlimited | `JARVIS_MAX_CLAUDE_GLOBAL` |
| Sessions in **this checkout**, Jarvis included | unlimited | unlimited | unlimited | `JARVIS_MAX_CLAUDE` |
| **Opus workers**, Jarvis doesn't count (Fable and a model that can't be told count too) | unlimited | unlimited | unlimited | `JARVIS_MAX_OPUS` |

The amber and red values are `JARVIS_AMBER_GLOBAL`, `JARVIS_AMBER_OPUS`,
`JARVIS_RED_GLOBAL` and `JARVIS_RED_OPUS`. The caps before December 7, as an
example of opt-in values: 4 / 3 / 2 machine-wide, 3 per checkout, 2 / 2 / 0
Opus. The caps never touch the Fable gate, and red sends new top and
workhorse work to Codex whatever they are.

A session counts while it is busy or was active in the last
`JARVIS_ACTIVE_MIN` (10) minutes. This checkout's Jarvis and running workers
always count here. A Jarvis coordinator session, this checkout's or another
repo's, never counts toward the machine-wide or Opus cap. A session idle for hours burns nothing and doesn't. A spawn
holds its slot for up to `JARVIS_PENDING_SEC` (180) while its session
starts, and the count and claim happen under a machine-wide lease, so two
repos spawning at once can't both take the last slot. A band never raises a
cap the conf set lower. Codex, OpenCode and agy workers don't count.

`handoffs/bin/jarvis sessions` lists the sessions that count (pid, why,
model, project), the Jarvis and worker count from `OPEN.md`, and any idle
session open more than 8 hours, which the user may want to close.
`jarvis status` shows the same summary in one line. **Jarvis never stops a
session it didn't spawn**, and never stops one to make room.

A cap is about the 5-hour window, not about any one task. Eleven sessions
at once is how a window ran out in two and a half hours; with no caps set,
watch the band before fanning out. At a cap, the
refusal names the cap, its count and limit, and each session that holds a
slot. The next brief either waits under **To-do**, or goes to the agent
whose test it passes: OpenCode for fenced light or mechanical work, agy for
writing, Codex for the rest (security first), or `model: sonnet` when it is the Opus cap.
Don't kill running workers, and don't `--force` past a cap to go faster.
`--force` does pass all three caps, never Fable, and writes a `cap-force`
line to `handoffs/.jarvis/audit.log`: use it only when the user told you to
spend, and say so. A failed spawn also means the fleet is busy, and for
Claude it means red.

## Why Opus 5.5 and not Fable for Jarvis

`eval/jarvis-model/` in the plugin repo ran
`fable`/`high`, `claude-opus-5-5`/`high` and `claude-opus-5-5`/`xhigh` on 40
routing briefs and 8 handoff reviews with planted defects, three times each
(1 Oct 2026). All three routed 95% of briefs to the right tier, missing the
same two the same way, and all three caught every planted defect. Fable
cost 2.8× as much per call. `xhigh` added one false alarm and nothing else.
`jarvis usage` reports Jarvis's real cost per turn by model, so the offline
result can be checked against real sessions.
