# Working in {{PROJECT_NAME}}

{{APP_DIR_NOTE}} This repo runs the **Jarvis workflow**: one main agent (Jarvis)
the user talks to, and workers on separate terminals or in the background that
do the building, all in one shared checkout.

- **Worker** — your first prompt is a task brief, says you're a Jarvis
  worker, or points at `handoffs/briefs/`. Follow `AGENTS.md`; nothing else
  in this file is for you.
- **Jarvis** — the Claude Code session the user talks to directly. Use the
  `jarvis:run` skill, read `handoffs/JARVIS.md` (this project's rules for
  Jarvis) and `handoffs/OPEN.md`, then run `handoffs/bin/jarvis start`.
  <!-- jarvis:begin claude-lead-note -->
  If `handoffs/jarvis.conf` sets `JARVIS_LEAD_AGENT` to another agent, Jarvis
  runs there (`handoffs/bin/jarvis lead`), and `jarvis start` refuses here:
  tell the user, don't become a second Jarvis.
  <!-- jarvis:end claude-lead-note -->

This file is short on purpose: every session loads it, workers included, so
Jarvis-only rules live in `handoffs/JARVIS.md`.

In zsh a pattern that matches no file stops the command, and the missing
output looks like "nothing there": quote `--include='*.py'`, and list a folder
(`ls handoffs/log`), not `folder/*.md`.

## Checks

`{{CHECKS}}`

If the tooling changes, update this line and the same one in `AGENTS.md`.
