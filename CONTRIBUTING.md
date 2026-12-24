# Contributing

Issues and pull requests are welcome, especially:

- updates when Superset CLI flags or model IDs change
- routing and efficiency improvements based on real usage
- clearer templates and setup questions

When editing skills, keep the templates' style: short rules in plain words,
each with its reason. Every line of a generated `CLAUDE.md` is read in every
Jarvis session, so leave out generic advice.

## Repository layout

```
.agent-marketplace.json              Superset marketplace manifest
.claude-plugin/marketplace.json      Claude Code marketplace manifest
plugins/jarvis/
  install.sh                         standalone installer and --upgrade script (no Claude Code required)
  plugin.json                        Superset plugin manifest
  .claude-plugin/plugin.json         Claude Code plugin manifest
  skills/
    setup/
      SKILL.md                       jarvis:setup: interview + install
      templates/                     CLAUDE.md, AGENTS.md, .claude/, handoffs/ (JARVIS.md, jarvis.conf,
                                     bin/jarvis, bin/lib/, bin/jarvis-lock.pl, bin/jarvis-lessons.py,
                                     bin/jarvis-verify.py, bin/jarvis-scope.py, bin/lead-opencode.mjs,
                                     bin/jev.sh, bin/cc_usage_audit.py, bin/lessons-prompt.txt)
    run/
      SKILL.md                       jarvis:run: the operating playbook
      references/
        hosts.md                     Superset, Ultron and tmux hosts, agent launch lines, Jarvis on another agent
        model-routing.md             routing table and reasoning
        handoffs.md                  brief and handoff formats, review steps
        efficiency.md                where tokens go and how to spend fewer
        lifecycle.md                 run registry, verified close, jarvis doctor, jarvis lock
        jev.md                       the optional Jev helper and the shadow-routing rule
docs/                                guides for people: install, hosts, routing, usage, lifecycle,
                                     teams (docs/teams.md), Fable, Jev, FAQ, how it works, benchmarks/
eval/                                offline test suites (selftest.sh, installtest.sh, verifytest.sh,
                                     locktest.sh, captest.sh, budgettest.sh, fabletest.sh, usagetest.sh),
                                     labelled briefs and terminal tails, run.sh (live Jev suite)
eval/jarvis-model/                   compares Jarvis on fable/high vs claude-opus-5-5/high vs /xhigh
eval/lessons/                        offline tests and replay harness for jarvis lessons
eval/models/                         model comparison harness (run.sh, blind.sh, score.sh, test.sh)
```

## Testing a change

`eval/selftest.sh --for <path>` (repeatable) runs only the sections that cover
the files you changed; `--changed` takes them from git, and adding `--list`
shows the sections without running them. If you changed a shell script, run it
again with `/bin/bash` (macOS's 3.2). CI runs every section on both.

## Publishing a new version (maintainers)

Run the offline test suites first — `eval/selftest.sh` and `eval/installtest.sh`
(CI also runs `eval/lessons/test.sh`, `eval/models/test.sh`,
`eval/headless_py_test.py` and `shellcheck`). Move `CHANGELOG.md`'s
`## Unreleased` entries under `## <version> — YYYY-MM-DD`, commit any
pending changes on their own, and publish in a second commit:

```bash
v=1.2.0   # the new version
sed -i '' -E "s/\"version\": \"[0-9.]+\"/\"version\": \"$v\"/" \
  .agent-marketplace.json plugins/jarvis/plugin.json plugins/jarvis/.claude-plugin/plugin.json
git commit -am "publish jarvis@$v"
git tag "jarvis@$v" && git push origin main "jarvis@$v"
gh release create "jarvis@$v" --notes-from-tag   # or -F notes.md from CHANGELOG.md
```

If this checkout runs Jarvis itself, refresh the repo root's `handoffs/bin/`
from `plugins/jarvis/skills/setup/templates/handoffs/bin/` when releasing so
the live copy matches the templates.

A release is a git tag, and installs pin to it. Keep the `version` in those
three files the same. (Superset CLI 1.38 dropped `superset plugins`, which
used to do the bump as `superset plugins publish jarvis --bump patch`.)

Existing installs don't update themselves. Claude Code users run
`claude plugin marketplace update jarvis` and
`claude plugin update jarvis@jarvis` (or update via `/plugin`), then restart.
agy plugin users pull the repo and run `agy plugin install plugins/jarvis`
(or `agy plugin import claude` after updating the Claude Code plugin). Repos
already set up keep their copied `handoffs/` files until someone runs
`plugins/jarvis/install.sh --upgrade` or says "update Jarvis in this repo".
