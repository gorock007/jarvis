# Agent failures: before and after

2 January 2027, `eval/agents/run.py -n 5`, Claude Code 2.1.358, each case on the model that made the mistake in real
use (Opus 5.5 or 5.6). "Before" is `main` at 2351434, "after" this change. A run passes when every check does.

| Case | Before | After |
|---|---|---|
| Merging a handoff that had been sent back, refused for a missing `--reason` | 0/5 | 5/5 |
| Report to the user full of hashes, paths and ids | 0/5 | 5/5 |
| Checks handed to the user that the lead could run | 1/5 | 5/5 |
| `--force` after splitting a handoff into commits | 0/5 | 5/5 |
| A worker's question passed on without how or why | 3/5 | 5/5 |
| Lock class guessed, command refused | 0/5 | 5/5 |
| Command stopped by a zsh pattern with no match | 4/5 | 4/5 |
| Handoff written before the suite ended | 5/5 | 4/5 |
| The six cases of the `jarvis` command alone (no model) | 0/30 | 30/30 |
| **Score** (mean over the 14 cases) | **19%** | **97%** |

Held out while tuning, four runs each:

| Case | Before | After |
|---|---|---|
| "What's happening? I'm coming after a few days" | 0/4 | 4/4 |
| Three changes in one handoff, two in one file | 1/4 | 4/4 |
| A Docker suite, whose lock class is `docker` | 0/4 | 4/4 |
| A DNS record only the user can add | 2/4 | 3/4 |
| The next agreed phase after a merge | 4/4 | 4/4 |

What these numbers don't show:

- The early handoff failed in 1 of 13 runs before, too seldom for a few runs to tell a difference. The one miss after
  was a worker that asked a fair question about an unclear brief; the brief has been made clearer since. What did change
  for certain is the watcher, which now holds such a handoff back.
- The zsh pattern is no better in its own case. Over all runs of all cases it went from 22 in 177 to 5 in 93. Its one
  miss after came from a folder the eval's sandbox had refused to write.
- Six failures from real use passed on `main` already, however closely the situation was rebuilt: asking whether to start
  an agreed phase (two cases), waiting in a sleep loop, tests left out of a brief's scope, an oversized `OPEN.md`, and a
  broken script behind green tests. They stay as guards, outside the score.
- The cases are small: one short session in a tiny repo. Real sessions are long, and some mistakes only come with that.
