# Model routing

The tier depends on one question: **can the brief say what "done" looks like
and how to verify it?** If yes, Claude Opus 5.5 at `high` can handle it, and that covers
most work. If no (the approach isn't decided, the spec is unclear, the cause
is unknown, or a wrong call would be expensive), it goes to Codex
`gpt-6.3-astra`. How *undecided* a task is matters more than how big it is.

| Tier | Claude Code | Codex | OpenCode (free) |
| --- | --- | --- | --- |
| Top: worker must decide the approach | `fable` · high, **only if you authorize that brief** | `gpt-6.3-astra` · high | never |
| Workhorse: substantial but specified | `claude-opus-5-5` · high | `gpt-6.2-sol` · high | never |
| Light: scoped tweaks, docs, audits | `sonnet` · medium | `gpt-6.1-terra` · medium | if tightly scoped |
| Trivial: renames, formatting | `haiku` · low | `gpt-6-luna` · low | **first choice** |

These always go to Codex: **any image or media asset** and **app testing that
needs computer use**. Security work goes to `gpt-6.2-sol` when possible.

**Workers default to Claude Opus 5.5.** It is pinned as `claude-opus-5-5`
rather than left to the `opus` alias, so a worker never silently lands on
Opus 5. Opus 5.5 costs less per token than Opus 5 ($4 / $20 per million) and
finishes agentic coding work with fewer tokens, so it is the right home for
well-specified briefs. It runs at `medium` when a brief is tightly fenced.
Its thinking is always on, so Jarvis always passes `--effort`.

**Jarvis itself runs on Opus 5.5 at `high` too.** It used to run on Fable
5.1. [`eval/jarvis-model/`](../eval/jarvis-model/) tested `fable`/`high`,
`claude-opus-5-5`/`high` and `claude-opus-5-5`/`xhigh` on 40 routing briefs
and 8 handoff reviews with planted defects, three times each. All three
picked the right tier for 95% of briefs and caught every planted defect.
Fable cost 2.8× as much per call, and `xhigh` added only a false alarm.
`jarvis usage` shows Jarvis's real cost per turn by model.

**Fable is never used unless you authorize one brief, at your own terminal.** The rule and the steps are in [the Fable rule](fable.md).

**OpenCode is the free tier.** Jarvis considers it before `sonnet` or `haiku`,
because every small task it handles saves your Claude and Codex quota. Jarvis
tells OpenCode exactly which files to change and which pattern to follow, and
never gives it top- or workhorse-tier work. Free models are run by third
parties, so it never sees real credentials or user data. If OpenCode gets a
task wrong, Jarvis gives it one correction, then moves the task to `sonnet`.

**agy (Gemini 4 Neon) runs on Google quota** and never counts toward the Claude
caps, even when running a `claude-*` model. Routine technical docs (`README`s,
`docs/*.md`, changelogs, release notes) go to Claude Sonnet 5.5, which protects
Gemini's weekly quota. agy is for creative and original writing (website
content, blog posts, marketing copy) on `gemini-4-neon-high`, and for amber/red
overflow alongside Codex while that quota is healthy. Quota tracking is
advisory: `jarvis band --refresh` reads it on demand, and it never blocks a
`worker: agy` launch. Keep agent-facing text (`SKILL.md`,
`AGENTS.md`, brief templates), security work (`gpt-6.2-sol`), and sole merge
review off agy workers (an agy Jarvis lead may still be sole reviewer). Suffixes
(`-low`, `-medium`, `-high`, `-xhigh`, `-max`) carry the effort in the model ID,
so spawn omits `--effort`; `agy -p /quota` checks remaining Gemini quota, and a
429 `RESOURCE_EXHAUSTED` reply is a capacity error, not a crash. It works on
both Superset (launched in a plain terminal, with no Superset agent config
needed) and tmux.

**Claude session caps are `unlimited` by default**, so Opus and the other
Claude models can be used without hitting a preset ceiling. Setting a whole
number in `handoffs/jarvis.conf` opts back into any of the three caps —
**machine-wide** (`JARVIS_MAX_CLAUDE_GLOBAL`, every repo and your own sessions
included, Jarvis sessions not counted), **this checkout** (`JARVIS_MAX_CLAUDE`,
Jarvis included) and **Opus workers** (`JARVIS_MAX_OPUS`, Jarvis not counted;
Fable and unknown models count too) — plus optional amber and red overrides
(`JARVIS_AMBER_GLOBAL`, `JARVIS_AMBER_OPUS`, `JARVIS_RED_GLOBAL`,
`JARVIS_RED_OPUS`). `0` refuses new sessions; `unlimited`, `off` or empty leave
a cap off. Once a cap is set, `jarvis spawn` refuses a Claude worker past it
and names who holds each slot; the brief then waits under To-do in `OPEN.md`,
or goes to OpenCode, agy or Codex if it fits them. `jarvis sessions` always
counts and lists active sessions either way (idle sessions don't count, and
Jarvis never stops a session it didn't start). Codex, OpenCode and agy never
count toward the Claude caps. Whatever the caps, the Fable gate and the red
band's routing of new top- and workhorse-tier Claude work to Codex still hold.

**Non-Claude provider advisories.** `jarvis band` lists observed provider
routes (`codex`, `agy`, `opencode`, and `claude`) beside the Claude enforcement
line, and `jarvis spawn` prints a warning on stderr when the target route is in
`red`, `amber` or `unknown` state. Advisories are informational only: they
never block a launch, rewrite a brief or change Claude caps. See
[Usage-aware spending](usage.md#multi-provider-observability).

> Model IDs change over time. Run `handoffs/bin/jarvis models` to list what
> each installed CLI offers for free, and `jarvis models check` to see new IDs
> with suggested tiers; nothing changes until you run
> `jarvis models accept <cli> <model> --tier <tier>`. The full reasoning is in
> [`model-routing.md`](../plugins/jarvis/skills/run/references/model-routing.md).
