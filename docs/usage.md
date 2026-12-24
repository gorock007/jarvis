# Usage-aware spending

Jarvis and every Claude session draw from the same usage limit, so Jarvis
tracks a **band** and records it in `OPEN.md` (labeled `Claude:`). Claude
session caps are `unlimited` by default; if you opt into numeric caps in
`handoffs/jarvis.conf`, amber and red can lower them (a band never raises a
lower green cap):

| Band | Trigger | Caps (default · opt-in via `jarvis.conf`) | What changes |
| --- | --- | --- | --- |
| 🟢 Green | under 50%, and not on pace to run out | `unlimited` (`JARVIS_MAX_CLAUDE*`) | The routing table as written |
| 🟡 Amber | 50%+, burning fast (on pace to use the whole 5-hour window before it resets, or 15+ points in 20 minutes), a 7-day reading at 80%+, or no reading or a stale one | `unlimited` (or your `JARVIS_AMBER_GLOBAL` / `JARVIS_AMBER_OPUS`) | Any opt-in amber caps apply. Running workers are untouched. |
| 🔴 Red | 75%+, about to hit 100% within 30 minutes, a 7-day reading at 95%+, a usage-limit message, or a failed start | `unlimited` (or your `JARVIS_RED_GLOBAL` / `JARVIS_RED_OPUS`) | New top- and workhorse-tier Claude briefs go to Codex, and Fable is refused even when authorized. Any opt-in red caps apply. Claude is kept for Jarvis and workers already running. |

The numbers come from Claude Code itself. The repo's statusline is a small
tap that saves the 5-hour and 7-day readings machine-wide, in
`~/.jarvis/usage.json`, and then runs your own statusline unchanged. One
reading serves every repo, because the limit belongs to the account. **The
band fails closed**: with no reading, or one older than 30 minutes
(`JARVIS_STALE_MIN=30`) whose window hasn't reset, it reads amber, so a repo
with no statusline tap, or a machine nobody has used for a day, stays amber
(enforcing any opt-in amber caps you set) instead of reporting green.
`jarvis status` turns the reading into a band, and `jarvis spawn` enforces it.
Running agents in parallel doesn't make any single task more expensive, but it
squeezes a day's spend into one window. That's why the band watches the burn
rate as well as the total. Jarvis doesn't change its own model mid-session. It
sends work elsewhere, so the remaining budget goes to coordination.

## Multi-provider observability

Jarvis separates **Claude enforcement** (the band and any opt-in Claude caps)
from **read-only provider advisories** across Claude, Codex, agy and OpenCode:

- **`jarvis band`**: prints the Claude enforcement line followed by any
  observed provider route lines (`<role/provider> <bucket>: <band> · <reason> ·
  expires <UTC|unknown> · source <confidence>`). Pass `--claude` for only the
  legacy Claude line, or `--json` for structured output (`schema: 1`,
  `claude_enforcement`, `claude_tap`, `providers`, `coverage`). Unknown flags
  exit with status `2`.
- **Statusline tap diagnosis (`claude caps:`)**: `jarvis status` leads with
  `claude caps: <band> · <tap state> (<reason>) · <band reason>` and writes
  `Usage band: <band> (Claude: …)` into `OPEN.md`. Tap states distinguish
  `fresh` and `idle/unrefreshed` (the last reading aged out with no newer
  Claude activity while a non-Claude lead is active) from
  `tap-receiving/no-window`, `awaiting-first-reading`, `never-seen`,
  `reading-missing`, `reading-invalid`, `tap-suspect`, `tap-error`, and
  `stale/unknown-activity` — so running Jarvis on agy, Codex or OpenCode no
  longer looks like a broken statusline tap.
- **Advisory-only provider routes and cooldowns**: `jarvis spawn` prints a
  stderr warning when the target route's advisory band is `red`, `amber` or
  `unknown`, without refusing, delaying or rewriting the brief. Cooldowns are
  configured in `handoffs/jarvis.conf` (integer minutes `1–10080`,
  advisory-only, never changing Claude caps): `JARVIS_PROVIDER_COOLDOWN_MIN=15`
  (rate limit without a structured retry time),
  `JARVIS_PROVIDER_QUOTA_COOLDOWN_MIN=60` (quota or credits exhausted without a
  reset time), and `JARVIS_PROVIDER_DECAY_MIN=30` (amber monitoring window
  after cooldown or verified recovery). Routes are grouped per CLI/provider
  (multiple credentials on one route share the advisory), and `green` means no
  recent observed limit — not guaranteed remaining quota.
- **agy/Gemini quota tracking**: read with `agy usage --json` (Antigravity
  1.5.22+), falling back to `agy -p /quota`, with no model call. The reading
  goes into `~/.jarvis/agy-quota.json`, refreshed in the background at most
  every `JARVIS_AGY_QUOTA_REFRESH_MIN=15` minutes (`0` disables) by these,
  sharing one lock:
  - `jarvis status` and `band`;
  - `jarvis watch`, while agy leads or is the lead-handover target;
  - the GUI chat (`jarvis ui`), while agy leads.

  `jarvis band --refresh` refreshes on demand. The reading shows as % left on
  `agy:google:default` in `status`, `band` (`--json` includes `quota`) and
  `spawn`:
  - `amber` (`JARVIS_AGY_QUOTA_AMBER_5H=50`, `JARVIS_AGY_QUOTA_AMBER_7D=40`)
    warns;
  - a fresh `red` (`JARVIS_AGY_QUOTA_RED_5H=20`, `JARVIS_AGY_QUOTA_RED_7D=15`)
    refuses new `worker: agy` spawns unless `--force` (logged in `audit.log`),
    naming Codex as the fallback. That keeps Gemini quota for an agy Jarvis.

  It never changes Claude enforcement.

## Unified multi-CLI `jarvis usage`

**`jarvis usage` reports every agent together, with labels.** It combines this
checkout's telemetry ledger, run registry and merged handoffs with local Claude
Code transcripts:

- **Works with no Claude transcripts**: if `~/.claude/projects` is missing or
  empty, `jarvis usage` still succeeds and reports non-Claude runs, active
  time, merges and provider limit episodes (429 and other) from local
  telemetry and the run registry.
- **Separate ratios**: reports `coord/build` active time (`hook_turn` and
  `cli_lifetime`, agent-time summed across runs in this checkout, not elapsed
  wall time) and merged handoffs per worker active hour separately from
  `coord/build API-equivalent USD (Claude observed subset)` (target ≤ 0.3;
  marked `unmeasurable` when Jarvis runs on a non-Claude agent and `incomplete`
  when non-Claude workers sit outside the Claude USD subset).
- **`--json`**: prints the unified JSON report directly (including
  `telemetry_schema`, `by_agent_model_role`, `ratios`, `coverage`, `limits`,
  `sources`, `merges` and `budget`) without the human-readable summary.
- **Claude API-equivalent cost vs. subscription usage**: Claude transcript
  totals are priced at API list rates and labeled as an **API-equivalent
  estimate, not your subscription usage**. Real subscription numbers (5-hour
  and 7-day) print on their own line with the reading's age. Top workers and
  briefs show attempts, context growth and outcome, alongside waste signals:
  abandoned runs, briefs run more than once, workers with many failed test
  runs, sessions left open for hours, and the share of worker cost spent above
  150k of context. `--all-projects` widens only the Claude transcript scan to
  every repo on the machine; telemetry, registry and merges stay scoped to this
  checkout.

`jarvis usage` selects the same subscription reading as `jarvis band`: the
machine-wide file (`JARVIS_HOME/usage.json`, default `~/.jarvis/usage.json`),
falling back to `handoffs/.jarvis/usage.json` when that file is missing or empty.
For this repo's merged-handoff count, the telemetry ledger's `handoff.merged`
events come first, then Git history for tracked archives, then modification
times for ignored, untracked Markdown files in `handoffs/merged/` that fall
within the report window (the report labels this approximate portion, and
editing or copying those files can change it). Run records are not counted
because several attempts can lead to one handoff. Wake-ups come from
`handoffs/.jarvis/watch.log`; a missing log means no recorded events, not that
no watcher is running. Older watchers may need restarting after an upgrade
before they write events; quiet ticks do not create a log.

## Lessons pass

`jarvis lessons propose` makes one isolated call to Sonnet 5.5 (no tools, no
prompt caching, a bundle of up to 160 KB of merged handoffs and review
evidence) and costs roughly $0.2–0.4 API-equivalent per pass. `status`, `show` and `select` call no model, and `propose` is
refused in the red band. Run it when `jarvis status` says 10 or more handoffs
are waiting.

## Token efficiency

Version 0.3 came out of measuring where Jarvis's usage actually went, over
12 days of real transcripts. The coordinator cost more than the workers it
coordinated ($251 against $222 at API prices). Most of that went on waiting
and checking, not on deciding. Each measured cause now has a mechanism
behind it, not just advice:

| Measured cause | Mechanism |
| --- | --- |
| 18 turns (2%) that reloaded an idle coordinator's whole context cost 31% of its spend | `jarvis watch` clears Jarvis after a long idle before waking it, and a prompt guard stops your first message after one |
| Routine check-ins were 46% of coordinator spend, at ~$0.25 each | `jarvis status`, `spawn` and `merge` turn many turns into one call |
| A security-review hook ran after every stop of every worker: 116 runs, $71 | Per-stop review off, one review per merge commit, on Sonnet |
| Built-in subagents inherited Opus and Fable: $59 | `CLAUDE_CODE_SUBAGENT_MODEL=sonnet` in the repo's settings |
| Workers carried whole jobs to 350–420k context | One brief per phase, a shorter `CLAUDE.md`, unused plugins off |
| 11 sessions at once used up the 5-hour window in 2.5 hours | Opt-in caps on Claude sessions, and a band that watches the burn rate |

`handoffs/bin/jarvis usage` reports the numbers that show whether this
worked: coordinating ÷ building (1.13 when first measured, 0.37 in the
[November 2026 baseline](benchmarks/2026-11-baseline.md), target ≤ 0.3),
cost per merged handoff, and the worst 5-hour window. Details are in
[`efficiency.md`](../plugins/jarvis/skills/run/references/efficiency.md).
