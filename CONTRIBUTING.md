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
.agent-marketplace.json, .claude-plugin/  Superset and Claude Code marketplace manifests
plugins/jarvis/                      the plugin: its manifests and install.sh (standalone installer and --upgrade)
plugins/jarvis/skills/setup/         jarvis:setup: interview, install, and the templates/ it copies into repos
plugins/jarvis/skills/run/           jarvis:run: the operating playbook and its references/
docs/                                guides for people, with benchmarks/
eval/                                offline test suites, labelled briefs and terminal tails, run.sh (live Jev suite)
eval/jarvis-model/                   compares Jarvis on fable/high vs claude-opus-5-5/high vs /xhigh
eval/lessons/                        offline tests and replay harness for jarvis lessons
eval/models/                         model comparison harness (run.sh, blind.sh, score.sh, test.sh)
eval/agents/                         mistakes agents made in real use, replayed with real Claude Code sessions (run.py, cases/)
```

## Testing a change

`eval/selftest.sh --for <path>` (repeatable) runs only the sections that cover
the files you changed; `--changed` takes them from git, and adding `--list`
shows the sections without running them. If you changed a shell script, run it
again with `/bin/bash` (macOS's 3.2). CI runs every section on both, in parts
on several runners (`--shard K/N`). On a pull request both run on Linux; macOS
itself runs once the change is on `main`. For a change that could behave
differently there (processes, `ps`, `sed`, `date`, terminals), run it before
merging: `gh workflow run test.yml --ref <branch>`. If macOS fails on `main`,
fix it before anything else is merged. A suite's first number in `eval/selftest.sh`
decides its part: update it when the time CI prints beside the suite has moved a lot.

A change to what agents read (a skill, a template, a prompt) or to a message
`jarvis` prints is tested with `eval/agents/run.py`, on `main` and on your
branch: see `eval/agents/README.md`. It uses your Claude plan, so CI doesn't run it.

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
git push origin main
# the only run on macOS: no tag until it has passed
until run=$(gh run list --workflow test.yml --commit "$(git rev-parse HEAD)" --json databaseId --jq '.[0].databaseId') && [ -n "$run" ]; do sleep 5; done
gh run watch "$run" --exit-status && git tag "jarvis@$v" && git push origin "jarvis@$v" &&
gh release create "jarvis@$v" --notes-from-tag   # or -F notes.md from CHANGELOG.md
```

GitHub sometimes never starts a macOS job and cancels it after 15 to 25
minutes. Run it again with `gh run rerun "$run" --failed`, then go on from
`gh run watch`.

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
