#!/usr/bin/env bash
# Synthetic, offline coverage for cc_usage_audit.py and `jarvis usage`.
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
here=$(cd "$(dirname "$0")" && pwd)
tpl="$here/../plugins/jarvis/skills/setup/templates"
audit="$tpl/handoffs/bin/cc_usage_audit.py"
tmp=$(mktemp -d "${TMPDIR:-/tmp}/jarvis-usagetest.XXXXXX")
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
export JARVIS_HOME="$tmp/jh" # Never read the caller's machine-wide subscription state.
# Fixture commits need an identity; a CI runner has none configured.
export GIT_AUTHOR_NAME=usagetest GIT_AUTHOR_EMAIL=usagetest@example.invalid GIT_COMMITTER_NAME=usagetest GIT_COMMITTER_EMAIL=usagetest@example.invalid
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }

repo="$tmp/repo"
home="$tmp/home"
mkdir -p "$repo" "$home/.claude/projects"
repo=$(cd "$repo" && pwd -P)
(
  cd "$repo" || exit 1
  git init -q
  cp -R "$tpl/handoffs" .
  sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' \
    "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
  mkdir -p handoffs/.jarvis/runs
  printf '# alpha done\nstatus: done\nbrief: handoffs/briefs/alpha.md\n' > handoffs/merged/alpha-handoff.md
  printf '# delta awaiting merge\nstatus: done\nbrief: handoffs/briefs/delta.md\n' > handoffs/delta-handoff.md
  printf 'brief: handoffs/briefs/gamma.md\nagent: claude\nmodel: claude-sonnet-4-6\nspawned: 1\nstate: lost\n' > handoffs/.jarvis/runs/gamma-run
  now=$(date +%s)
  # Workers by agent/model: two claude runs of alpha (window, budget, outcome), a codex run with no
  # handoff, an agy run, and gamma above, spawned long before the window
  printf 'brief: handoffs/briefs/alpha.md\nagent: claude\nmodel: claude-sonnet-4-6\nspawned: %s\nended: %s\nstate: closed\nbudget: tests 7/6 1\n' \
    "$((now - 51 * 60))" "$((now - 41 * 60))" > handoffs/.jarvis/runs/alpha-run1
  printf 'brief: handoffs/briefs/alpha.md\nagent: claude\nmodel: claude-sonnet-4-6\nspawned: %s\nended: %s\nstate: merged\nmerge_outcome: corrected\nmerge_reason: checks\n' \
    "$((now - 36 * 60))" "$((now - 16 * 60))" > handoffs/.jarvis/runs/alpha-run2
  printf 'brief: handoffs/briefs/alpha.md\nagent: codex\nmodel: gpt-5.6-terra\nspawned: %s\nended: %s\nstate: closed\n' \
    "$((now - 60 * 60))" "$((now - 55 * 60))" > handoffs/.jarvis/runs/alpha-codex
  printf 'brief: handoffs/briefs/delta.md\nagent: agy\nmodel: gemini-4-neon-high\nspawned: %s\nstate: running\n' \
    "$((now - 26 * 60))" > handoffs/.jarvis/runs/delta-run
  printf '{"five_hour":{"used_percentage":42},"seven_day":{"used_percentage":61},"ts":%s}\n' "$((now - 300))" > handoffs/.jarvis/usage.json
  git add -A && git commit -qm fixture
)

proj=$(printf '%s' "$repo" | sed 's#[^A-Za-z0-9]#-#g')
pdir="$home/.claude/projects/$proj"
other="$home/.claude/projects/-another-project"
mkdir -p "$pdir" "$other"
mkdir -p "$home/.claude/sessions"
printf '{"sessionId":"beta","status":"idle"}\n' > "$home/.claude/sessions/beta.json"

python3 - "$pdir" "$other" "$repo" <<'PY'
import datetime as dt, json, os, sys
pdir, other, repo = sys.argv[1:]
now = dt.datetime.now(dt.timezone.utc)

def stamp(hours=0, minutes=0):
    return (now - dt.timedelta(hours=hours, minutes=minutes)).isoformat().replace("+00:00", "Z")

def user(prompt, when):
    return {"type": "user", "timestamp": when, "cwd": repo,
            "message": {"content": prompt}}

def assistant(rid, when, ctx, tool=None):
    content = []
    if tool:
        content.append({"type": "tool_use", "id": tool[0], "name": "Bash", "input": {"command": tool[1]}})
    return {"type": "assistant", "timestamp": when, "requestId": rid, "entrypoint": "cli", "cwd": "",
            "message": {"model": "claude-sonnet-4-6", "content": content,
                        "usage": {"input_tokens": 1000, "output_tokens": 100,
                                  "cache_read_input_tokens": ctx - 1000,
                                  "cache_creation_input_tokens": 0}}}

def result(tool_id, when, failed=True):
    return {"type": "user", "timestamp": when,
            "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id,
                                      "is_error": failed,
                                      "content": "Exit code 1\nfailed" if failed else "ok  no brief: command failed (exit 1), as it should"}]}}

def write(path, records):
    with open(path, "w") as f:
        for record in records:
            f.write(json.dumps(record) + "\n")

prompt_a = "You are a Jarvis worker. Read AGENTS.md, then do the task in handoffs/briefs/alpha.md."
records = [user(prompt_a, stamp(minutes=50))]
for i, (mins, ctx, cmd) in enumerate(((49, 12000, "bash eval/selftest.sh"),
                                      (45, 160000, "pytest -q"),
                                      (40, 175000, "npm test"),
                                      (39, 175000, "shellcheck eval/selftest.sh"),
                                      (38, 175000, "grep -n foo eval/x_test.py"),
                                      (37, 175000, "bash -n eval/budgettest.sh"),
                                      (36, 175000, "handoffs/bin/jarvis lock selftest --reuse -- /bin/bash eval/selftest.sh"),
                                      (36, 175000, "cd x && python3 -m pytest -q"),
                                      (36, 175000, "eval/selftest.sh 2>&1 | tail -40"))):
    tid = "tool-a-%s" % i
    records += [assistant("req-a-%s" % i, stamp(minutes=mins), ctx, (tid, cmd)),
                result(tid, stamp(minutes=mins - 1))]
records += [assistant("req-a-pass", stamp(minutes=36), 175000, ("tool-a-pass", "bash eval/x_test.sh")),
            result("tool-a-pass", stamp(minutes=35), failed=False)]  # passed, whatever it printed: not a failed run
write(os.path.join(pdir, "alpha-one.jsonl"), records)

write(os.path.join(pdir, "alpha-two.jsonl"), [
    user(prompt_a, stamp(minutes=35)),
    assistant("req-a2", stamp(minutes=34), 40000)])

prompt_b = "You are a Jarvis worker. Read AGENTS.md, then do the task in handoffs/briefs/beta.md."
write(os.path.join(pdir, "beta.jsonl"), [
    user(prompt_b, stamp(hours=9, minutes=1)),
    assistant("req-b1", stamp(hours=9), 20000),
    assistant("req-b2", stamp(hours=2), 155000)])

prompt_g = "You are a Jarvis worker. Read AGENTS.md, then do the task in handoffs/briefs/gamma.md."
write(os.path.join(pdir, "gamma.jsonl"), [user(prompt_g, stamp(minutes=30)),
                                          assistant("req-g", stamp(minutes=29), 30000)])
prompt_d = "You are a Jarvis worker. Read AGENTS.md, then do the task in handoffs/briefs/delta.md."
write(os.path.join(pdir, "delta.jsonl"), [user(prompt_d, stamp(minutes=25)),
                                          assistant("req-d", stamp(minutes=24), 25000)])

write(os.path.join(other, "interactive.jsonl"), [
    user("ordinary interactive work", stamp(minutes=45)),
    assistant("req-i", stamp(minutes=44), 30000)])
PY

json="$tmp/report.json"
python3 "$audit" --root "$home/.claude/projects" --project="$proj" --repo-root "$repo" \
  --usage-file "$repo/handoffs/.jarvis/usage.json" --days 2 --top 1 \
  --role worker='^You are a Jarvis worker' --json > "$json"

python3 - "$json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
assert len(r["workers"]) == 5
alpha = next(x for x in r["briefs"] if x["brief"] == "alpha")
assert alpha["sessions"] == 2 and alpha["outcome"] == "merged"
assert len(r["top_briefs"]) == 1
assert r["abandoned"]["sessions"] == 2 and r["abandoned"]["usd"] > 0
assert next(x for x in r["workers"] if x["brief"] == "gamma")["outcome"] == "lost"
assert not next(x for x in r["workers"] if x["brief"] == "delta")["abandoned"]
assert r["repeated_attempts"]["briefs"] == 1 and r["repeated_attempts"]["extra_sessions"] == 1
assert r["repeated_attempts"]["extra_usd"] > 0
assert r["failed_test_runs"] == [{"brief": "alpha", "session": "alpha-on", "count": 6}], r["failed_test_runs"]
assert r["context_growth"]["worker_usd_above_150k_share"] > 0
assert r["context_growth"]["peak_ctx_p90"] == 175000
assert any(x["name"] == "beta" for x in r["stale_open_sessions"])
assert r["subscription_usage"]["five_hour_pct"] == 42
PY
check "JSON has workers, brief outcomes, waste and context aggregates" $?

out=$(python3 "$audit" --root "$home/.claude/projects" --project="$proj" --repo-root "$repo" \
  --usage-file "$repo/handoffs/.jarvis/usage.json" --days 2 --role worker='^You are a Jarvis worker')
printf '%s' "$out" | grep -q 'API-equivalent estimate at list prices (not your subscription usage)' \
  && printf '%s' "$out" | grep -q 'Subscription usage: 5h 42% · 7d 61%' \
  && printf '%s' "$out" | grep -q 'WORKERS / BRIEFS' \
  && printf '%s' "$out" | grep -q 'abandoned worker sessions: 2'; check "text audit labels estimates and reports worker waste" $?

python3 "$audit" --root "$home/.claude/projects" --project="$proj" --all-projects --repo-root "$repo" \
  --days 2 --role worker='^You are a Jarvis worker' --json > "$tmp/all.json"
jq -e '.machine_peak_concurrent_sessions_10min >= 2 and (.by_role.interactive.sessions == 1)' "$tmp/all.json" >/dev/null
check "--all-projects includes non-Jarvis sessions and machine peak" $?

out=$(
  cd "$repo" || exit 1
  HOME="$home" handoffs/bin/jarvis usage --days 2 --top 2
)
printf '%s' "$out" | grep -q '^API-equivalent estimate at list prices (not your subscription usage):' \
  && printf '%s' "$out" | grep -q '^subscription usage: 5h 42% · 7d 61%' \
  && printf '%s' "$out" | grep -q 'Most expensive briefs:' \
  && printf '%s' "$out" | grep -q 'failed test runs (workers with 3+): alpha 6'; check "jarvis usage is the labelled one-screen report" $?
printf '%s' "$out" | grep -q '^    wake-ups (this repo): no watcher log yet$'; check "jarvis usage says when there is no watcher log" $?
printf '%s\n' "$out" | grep -q '^    claude · claude-sonnet-4-6 · worker: 2 runs started (3 observed, 0 open) · 1 merged · respawns 2 · median wall 15m · active n/a (incomplete) · hit budget 1 · \$[0-9.]*$' \
  && printf '%s\n' "$out" | grep -A1 '^    claude · claude-sonnet-4-6 · worker:' | grep -q '^      merges: clean 0 · corrected 1 (checks 1) · escalated 0 · respawned 0 · unrecorded 0 · handoffs: done 1, partial 0, blocked 0 · '
check "agent/model/role rows: window, respawns, median wall, budget, outcome reason, handoff status and priced cost" $?
printf '%s\n' "$out" | grep -q '^    codex · gpt-5.6-terra · worker: 1 run started (1 observed, 0 open) · 0 merged · respawns 0 · median wall 5m · active n/a (incomplete) · hit budget 0 · n/a$' \
  && printf '%s\n' "$out" | grep -q '^    agy · gemini-4-neon-high · worker: 1 run started (1 observed, 1 open) · 0 merged · respawns 0 · median wall n/a · active n/a (incomplete) · hit budget 0 · n/a$' \
  && printf '%s\n' "$out" | awk '/All agents by agent/ {f = 1} f && /^    [a-z]+ · / {n++} END {exit n != 3}'
check "agent/model/role rows key on the plain agent string and print n/a where they can't price" $?

# two wakes in the window (one with two reasons), one older than the window
in1=$(date -u +%Y-%m-%dT%H:%M:%SZ)
printf '2001-01-01T00:00:00Z\twoke\thandoff\t1\n%s\twoke\thandoff\t1\n%s\tcleared\tprompt,stall\t2\n' "$in1" "$in1" \
  > "$repo/handoffs/.jarvis/watch.log"
printf '2001-01-01T00:00:00Z\tauto\ttrust\t1\n' >> "$repo/handoffs/.jarvis/watch.log"
for kind in trust trust edit nudge; do printf '%s\tauto\t%s\t1\n' "$in1" "$kind"; done >> "$repo/handoffs/.jarvis/watch.log"
printf '%s\tnojarvis\tlimit\t1\n%s\tunknown\tbudget\t1\n' "$in1" "$in1" >> "$repo/handoffs/.jarvis/watch.log"
out=$(
  cd "$repo" || exit 1
  HOME="$home" handoffs/bin/jarvis usage --days 2 --top 2
)
printf '%s' "$out" | grep -q '^    wake-ups (this repo): 2 · per merged handoff [0-9.n/a]* · handoff 1, prompt 1, stall 1, limit 0, budget 0 · auto-handled: trust 2, edit 1, nudge 1$'
check "jarvis usage counts only woke/cleared, once per reason, and auto actions separately within the window" $?

# Usage-report regressions: tracked history, ignored archives, and band's reading.
printf '%s' "$out" | grep -q '^  merged handoffs: 1 · cost per merged handoff:'
check "tracked merge count is unchanged and has no mtime annotation" $?
python3 - "$repo/handoffs/merged/alpha-handoff.md" <<'PY'
import os, sys
os.utime(sys.argv[1], (1, 1))
PY
out=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage --days 2)
printf '%s' "$out" | grep -q '^  merged handoffs: 1 · cost per merged handoff:'
check "tracked merge count uses its commit even when file mtime is outside the window" $?

ignored_repo="$tmp/ignored"
mkdir -p "$ignored_repo"
(
  cd "$ignored_repo" || exit 1
  git init -q
  cp -R "$tpl/handoffs" .
  printf '/handoffs/\n' >> .git/info/exclude
  python3 - <<'PY'
import datetime as dt, os
for name, day in (("old", 1), ("recent with spaces", 3), ("future", 5)):
    path = "handoffs/merged/" + name + ".md"
    with open(path, "w") as f:
        f.write("status: done\n")
    stamp = dt.datetime(2026, 1, day, tzinfo=dt.timezone.utc).timestamp()
    os.utime(path, (stamp, stamp))
PY
)
mkdir -p "$tmp/ignored-transcripts/$proj"
python3 - "$pdir/alpha-two.jsonl" "$tmp/ignored-transcripts/$proj/sample.jsonl" <<'PY'
import json, sys
with open(sys.argv[1]) as src, open(sys.argv[2], "w") as dst:
    for line in src:
        record = json.loads(line)
        record["timestamp"] = "2026-01-03T12:00:00Z"
        dst.write(json.dumps(record) + "\n")
PY
out=$(cd "$ignored_repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage \
  --root "$tmp/ignored-transcripts" --project="$proj" \
  --since 2026-01-02T11:00:00+11:00 --until 2026-01-04T11:00:00+11:00)
printf '%s' "$out" | grep -q '^  merged handoffs: 1 (1 by file mtime) · cost per merged handoff:'
check "ignored archive without Git history counts only files within both window bounds" $?

# A tracked archive is bounded the same way: merges after --until don't count.
tracked_repo="$tmp/tracked"
mkdir -p "$tracked_repo"
(
  cd "$tracked_repo" || exit 1
  git init -q
  cp -R "$tpl/handoffs" .
  for day in 1 3 5; do
    printf 'status: done\n' > "handoffs/merged/day-$day.md"
    git add -A && GIT_AUTHOR_DATE="2026-01-0${day}T12:00:00Z" GIT_COMMITTER_DATE="2026-01-0${day}T12:00:00Z" git commit -qm "day $day"
  done
)
out=$(cd "$tracked_repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage \
  --root "$tmp/ignored-transcripts" --project="$proj" \
  --since 2026-01-02T11:00:00+11:00 --until 2026-01-04T11:00:00+11:00)
printf '%s' "$out" | grep -q '^  merged handoffs: 1 · cost per merged handoff:'
check "tracked archive counts only merge commits within both window bounds" $?

# Even under an ignore rule, a tracked handoff must never enter the fallback.
printf '/handoffs/merged/\n' >> "$repo/.git/info/exclude"
printf 'status: done\n' > "$repo/handoffs/merged/ignored.md"
out=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage --days 2)
printf '%s' "$out" | grep -q '^  merged handoffs: 2 (1 by file mtime) · cost per merged handoff:'
check "mixed archive adds ignored files without double-counting tracked handoffs" $?
printf '%s' "$out" | grep -q '^    wake-ups (this repo): 2 · per merged handoff 1.00 '
check "wake-ups per merged handoff uses the combined archive count" $?

mkdir -p "$JARVIS_HOME"
python3 - "$repo/handoffs/.jarvis/usage.json" "$JARVIS_HOME/usage.json" <<'PY'
import json, sys, time
now = int(time.time())
for path, hours, pct in ((sys.argv[1], 313, 42), (sys.argv[2], 31, 73)):
    with open(path, "w") as f:
        json.dump({"ts": now - hours * 3600 - 9 * 60,
                   "five_hour": {"used_percentage": pct, "resets_at": now - 3600},
                   "seven_day": {"used_percentage": 61}}, f)
PY
out=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage --days 2)
band_out=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis band)
printf '%s' "$out" | grep -q '^subscription usage: 5h 73% · 7d 61% · reading 31h9m old$' \
  && printf '%s' "$band_out" | grep -q 'the last reading is 31h09m old'
check "usage and band prefer the same machine reading and agree on age units" $?
for state in empty missing; do
  if [ "$state" = empty ]; then : > "$JARVIS_HOME/usage.json"; else rm "$JARVIS_HOME/usage.json"; fi
  out=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage --days 2)
  band_out=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis band)
  printf '%s' "$out" | grep -q '^subscription usage: 5h 42% · 7d 61% · reading 313h9m old$' \
    && printf '%s' "$band_out" | grep -q 'the last reading is 313h09m old'
  check "usage and band fall back to the repo reading when the machine file is $state" $?
done

# A merged handoff whose run has no merge_outcome is unrecorded, never guessed.
printf 'brief: handoffs/briefs/eta.md\nagent: codex\nmodel: gpt-5.6-terra\nspawned: %s\nended: %s\nstate: closed\n' \
  "$(($(date +%s) - 20 * 60))" "$(($(date +%s) - 10 * 60))" > "$repo/handoffs/.jarvis/runs/eta-run"
printf '# eta\nstatus: partial\nbrief: handoffs/briefs/eta.md\n' > "$repo/handoffs/merged/eta-handoff.md"
out=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage --days 2)
printf '%s\n' "$out" | grep -q '^    codex · gpt-5.6-terra · worker: 2 runs started (2 observed, 0 open) · 1 merged · respawns 0 · median wall 7m · ' \
  && printf '%s\n' "$out" | grep -A1 '^    codex · gpt-5.6-terra · worker:' | grep -q '^      merges: clean 0 · corrected 0 · escalated 0 · respawned 0 · unrecorded 1 · handoffs: done 0, partial 1, blocked 0 · '
check "agent/model/role rows count a merge without --outcome as unrecorded" $?

# ---------------------------------------------------------------- unified multi-CLI report
echo "unified report (jarvis-usage.py)"
# A Codex worker run and an agy Jarvis on this checkout's ledger, no Claude transcripts at all.
ledger="$repo/handoffs/.jarvis/telemetry"
mkdir -p "$ledger" && : > "$ledger/write.lock"
python3 -I -B - "$tpl/handoffs/bin/jarvis-telemetry.py" "$ledger/events.jsonl" <<'PY'
import importlib.util, json, sys, time, uuid
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("t", sys.argv[1]); t = importlib.util.module_from_spec(spec); spec.loader.exec_module(t)
now, ck, out = int(time.time() * 1000), str(uuid.uuid4()), []
def ev(event, ago_min, **kw):
    e = dict.fromkeys(t.FIELDS)
    at = now - ago_min * 60000
    e.update(v=1, event_id=str(uuid.uuid4()), event=event, observed_at_ms=at, recorded_at_ms=at, checkout_id=ck,
             source="hook", quality="observed", model_source="launch", **kw)
    out.append(e)
ev("run.start", 50, run_id="lead1", role="lead", agent="agy", model="gemini-4-neon-high", started_at_ms=None)
ev("turn.start", 50, run_id="lead1", turn_id="l1", invocation=1, timing_basis="hook_turn")
ev("turn.end", 47, run_id="lead1", turn_id="l1", invocation=1, timing_basis="hook_turn")
ev("run.start", 45, run_id="cx1", role="worker", agent="codex", model="gpt-5.6-terra", brief="handoffs/briefs/zeta.md", native_run="zeta-run")
ev("turn.start", 45, run_id="cx1", turn_id="c1", invocation=1, timing_basis="hook_turn")
ev("turn.end", 35, run_id="cx1", turn_id="c1", invocation=1, timing_basis="hook_turn")
u = dict.fromkeys(t.SUBFIELDS["usage"]); u.update(scope="turn", mode="delta", unit_id="turn-1", input_tokens=1200, output_tokens=300)
ev("usage.observed", 35, run_id="cx1", invocation=1, usage=u)
with open(sys.argv[2], "w") as f:
    for e in out:
        f.write(json.dumps(e, separators=(",", ":")) + "\n")
PY
out=$(cd "$repo" && HOME="$home" JARVIS_LEAD_AGENT=agy "$BASH" handoffs/bin/jarvis usage --days 2 --root "$tmp/no-such-dir"); rc=$?
[ $rc = 0 ] && printf '%s\n' "$out" | grep -q '^    agy · gemini-4-neon-high · lead: 1 run started (1 observed, 1 open) · .* · active hook-turn 3m · ' \
  && printf '%s\n' "$out" | grep -q '^    codex · gpt-5.6-terra · worker: 3 runs started (3 observed, 1 open) · .* · active hook-turn 10m (incomplete) · .* · n/a$' \
  && printf '%s\n' "$out" | grep -q '^    coord/build active time (agent-time): hook turns 0.30 (incomplete) · CLI lifetime n/a$' \
  && printf '%s\n' "$out" | grep -q '^    coord/build API-equivalent USD (Claude observed subset): unmeasurable' \
  && printf '%s\n' "$out" | grep -q '^  Coverage: telemetry present (7 events) · Claude transcripts absent · '
check "no transcript folder, an agy Jarvis and a Codex worker: exit 0, a useful report; legacy workers keep the ratio uncertified" $?
json=$(cd "$repo" && HOME="$home" JARVIS_LEAD_AGENT=agy "$BASH" handoffs/bin/jarvis usage --days 2 --root "$tmp/no-such-dir" --json)
printf '%s' "$json" | jq -e '(.coverage.claude_transcripts == "absent") and (.telemetry_schema == 1) and (.workers == [])
  and (.by_agent_model_role | length > 0) and (.coverage.scope.ledger == "this-checkout") and has("ratios") and has("limits") and has("sources")' >/dev/null \
  && [ "$(printf '%s' "$json" | head -c 1)" = "{" ]
check "jarvis usage --json is the unified object, not the text formatter's output" $?
json=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage --days 2 --json)
printf '%s' "$json" | jq -e '.coverage.claude_transcripts == "present" and (.workers | length) > 0 and .total_usd > 0
  and ([.by_agent_model_role[] | select(.agent == "claude" and .role == "worker")] | length) > 0' >/dev/null
check "--json keeps every legacy Claude field beside the unified ones" $?

json=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage --days 2 --json --redact)
printf '%s' "$json" | jq -c '{by_agent_model_role, ratios, coverage, limits, sources, merges, budget}' > "$tmp/redacted.json"
! grep -qE "handoffs/briefs|alpha|gamma|delta|zeta|$repo|$home" "$tmp/redacted.json" && [ -s "$tmp/redacted.json" ] \
  && ! printf '%s' "$json" | grep -qF "$repo"
check "--redact: no brief, path or session id in the unified fields, no checkout path anywhere" $?

json=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage --days 2 --all-projects --json)
out=$(cd "$repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage --days 2 --all-projects)
printf '%s' "$json" | jq -e '.coverage.scope == {ledger: "this-checkout", registry: "this-checkout", merges: "this-checkout",
  claude_transcripts: "all-projects", report: "mixed"} and .ratios.coord_build_api_usd.scope == "all-projects"' >/dev/null \
  && printf '%s\n' "$out" | grep -q 'telemetry, registry and merges: this checkout; Claude \$: all projects'
check "--all-projects: Claude transcripts widen, ledger metrics stay this checkout, labelled mixed" $?

empty_repo="$tmp/empty"
mkdir -p "$empty_repo" && (cd "$empty_repo" && git init -q && cp -R "$tpl/handoffs" .)
out=$(cd "$empty_repo" && HOME="$home" "$BASH" handoffs/bin/jarvis usage --root "$tmp/no-such-dir" 2>&1); rc=$?
[ $rc = 0 ] && printf '%s\n' "$out" | grep -q '^    no telemetry yet' && printf '%s\n' "$out" | grep -q '^    none$' \
  && printf '%s\n' "$out" | grep -q '^  merged handoffs: 0 · cost per merged handoff: n/a$'
check "an empty checkout with no transcripts: exit 0, zero runs and merges" $?

python3 -I -B "$audit" --root "$tmp/no-such-dir" --json > "$tmp/absent.json"; rc=$?
[ $rc = 0 ] && jq -e '.coverage.claude_transcripts == "absent" and .total_usd == 0' "$tmp/absent.json" >/dev/null
check "cc_usage_audit: a missing transcript folder is an empty Claude dataset" $?
mkdir -p "$tmp/locked" && chmod 000 "$tmp/locked"
if [ "$(id -u)" = 0 ]; then
  ok "cc_usage_audit: an unreadable folder is a diagnostic (skipped: running as root)"
else
  err=$(python3 -I -B "$audit" --root "$tmp/locked" --json 2>&1 >/dev/null); rc=$?
  [ $rc = 1 ] && printf '%s' "$err" | grep -q 'unreadable: permission denied' && ! printf '%s' "$err" | grep -qF "$tmp"
  check "cc_usage_audit: an unreadable folder is a diagnostic, not absent" $?
fi
chmod 700 "$tmp/locked"
mkdir -p "$tmp/half/-p/s1/subagents"
python3 -c 'import json, sys, time
t = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 60))
print(json.dumps({"type": "assistant", "isSidechain": True, "requestId": "r1", "timestamp": t,
                  "message": {"model": "claude-sonnet-4-6", "usage": {"input_tokens": 1000, "output_tokens": 10}}}))' > "$tmp/half/-p/s1/subagents/agent-a.jsonl"
cp "$tmp/half/-p/s1/subagents/agent-a.jsonl" "$tmp/half/-p/s1.jsonl"; chmod 000 "$tmp/half/-p/s1.jsonl"
python3 -I -B "$audit" --root "$tmp/half" --json > "$tmp/half.json"; rc=$?
[ $rc = 0 ] && jq -e '.total_usd > 0' "$tmp/half.json" >/dev/null
check "cc_usage_audit: a session whose own transcript can't be opened still counts its subagents" $?
chmod 600 "$tmp/half/-p/s1.jsonl"
err=$(python3 -I -B "$audit" --root "$audit" --json 2>&1 >/dev/null); rc=$?
[ $rc = 1 ] && printf '%s' "$err" | grep -q 'is not a directory'; check "cc_usage_audit: a file as --root is a diagnostic" $?

# No network and no agent CLI: each would leave a mark.
mkdir -p "$tmp/fakebin"
for c in claude codex agy opencode curl wget nc ssh gh; do
  printf '#!/bin/sh\necho %s >> "%s/cli.log"\n' "$c" "$tmp" > "$tmp/fakebin/$c" && chmod +x "$tmp/fakebin/$c"
done
(cd "$repo" && PATH="$tmp/fakebin:$PATH" HOME="$home" "$BASH" handoffs/bin/jarvis usage --days 2 >/dev/null 2>&1)
[ ! -e "$tmp/cli.log" ] && ! grep -nE '^\s*(import|from)\s.*\b(socket|urllib|http|ssl|requests)\b' \
  "$tpl/handoffs/bin/jarvis-usage.py" "$tpl/handoffs/bin/cc_usage_audit.py" >/dev/null
check "jarvis usage starts no agent CLI and imports no network module" $?
[ -z "$(find "$repo/handoffs/bin" "$empty_repo/handoffs/bin" \( -name __pycache__ -o -name '*.pyc' \) -print)" ]
check "no bytecode left beside the helpers" $?

python3 -I -B - "$audit" "$tmp/reload.jsonl" <<'PY'
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("a", sys.argv[1])
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)
with open(sys.argv[2], "w") as f:
    for n, (hour, written) in enumerate(((10, 10**7), (11, 10**7), (15, 10**7), (15, 0))):
        f.write(json.dumps({"type": "assistant", "requestId": str(n), "timestamp": "2026-01-01T%02d:00:%02dZ" % (hour, n),
                            "message": {"model": "m", "usage": {"cache_creation_input_tokens": written}}}) + "\n")
a.CACHE_TTL_MIN = 120
_, rs = a.load_file(sys.argv[2], a.ts("2026-01-01"), {})
assert [r["reload"] for r in rs] == [None, "other", "after idle", None]
PY
check "cc_usage_audit: reloads are told apart by the gap, and a date-only time is UTC" $?

# The reducer's acceptance cases, offline, on fixture ledgers (and one written by the helper).
cat > "$tmp/unified.py" <<'PY'
import importlib.util, json, os, subprocess, sys, traceback, uuid
sys.dont_write_bytecode = True
BIN, TMP = sys.argv[1], sys.argv[2]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(BIN, file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tm = load("jarvis_telemetry", "jarvis-telemetry.py")
us = load("jarvis_usage", "jarvis-usage.py")
CK = str(uuid.uuid4())
M = 60000
H = 60 * M
DAY = 24 * H
T0 = us.parse_time("2026-03-01T00:00:00Z")   # a UTC midnight
B = "handoffs/briefs/%s.md"
CASES = []


def case(name):
    def deco(f):
        CASES.append((name, f))
        return f
    return deco


def git(root, *args, at=None):
    env = dict(os.environ)
    if at is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = "@%d +0000" % (at // 1000)
    subprocess.run(["git"] + list(args), cwd=root, env=env, check=True, stdout=subprocess.DEVNULL)


class Repo:
    n = 0

    def __init__(self, use_git=False):
        Repo.n += 1
        self.root = os.path.join(TMP, "case-%d" % Repo.n)
        os.makedirs(os.path.join(self.root, "handoffs", "merged"))
        os.makedirs(os.path.join(self.root, "handoffs", ".jarvis", "runs"))
        self.events, self.tail = [], b""
        if use_git:
            git(self.root, "init", "-q")

    def ev(self, event, at, **kw):
        e = dict.fromkeys(tm.FIELDS)
        e.update(v=1, event_id=str(uuid.uuid4()), event=event, observed_at_ms=at, recorded_at_ms=at, checkout_id=CK,
                 source="hook", quality="observed", model_source="launch")
        e.update(kw)
        self.events.append(e)
        return e

    def run(self, rid, agent, start, role="worker", model=None, brief=None, end=None, outcome="closed", native=None, **kw):
        self.ev("run.start", start, run_id=rid, agent=agent, role=role, model=model, brief=brief, started_at_ms=start,
                invocation=1, source="registry", native_run=native, **kw)
        if end is not None:
            self.ev("run.end", end, run_id=rid, agent=agent, role=role, brief=brief, ended_at_ms=end, outcome=outcome,
                    source="registry", native_run=native)

    def turn(self, rid, tid, a, b, inv=1, **kw):
        self.ev("turn.start", a, run_id=rid, turn_id=tid, invocation=inv, started_at_ms=a, timing_basis="hook_turn", **kw)
        if b is not None:
            self.ev("turn.end", b, run_id=rid, turn_id=tid, invocation=inv, ended_at_ms=b, timing_basis="hook_turn", **kw)

    def usage(self, rid, at, inv=1, **kw):
        u = dict.fromkeys(tm.SUBFIELDS["usage"])
        u.update({k: kw.pop(k) for k in list(kw) if k in u})
        return self.ev("usage.observed", at, run_id=rid, invocation=inv, usage=u, **kw)

    def limit(self, rid, at, code, status=None, kind="rate", episode=None, **kw):
        lim = dict.fromkeys(tm.SUBFIELDS["limit"])
        lim.update(kind=kind, code=code, status_code=status, evidence="structured", episode_id=episode)
        return self.ev("provider.limit", at, run_id=rid, limit=lim, **kw)

    def merge(self, at, path, mid, ids, status="done", review=None, reason=None):
        h = dict(path=path, merge_id=mid, status=status, review_outcome=review, reason_code=reason, attributed_run_ids=ids)
        return self.ev("handoff.merged", at, source="merge", handoff=h)

    def registry(self, name, **fields):
        with open(os.path.join(self.root, "handoffs", ".jarvis", "runs", name), "w") as f:
            for k, v in fields.items():
                f.write("%s: %s\n" % (k, v))

    def write(self):
        d = os.path.join(self.root, "handoffs", ".jarvis", "telemetry")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "events.jsonl"), "wb") as f:
            for e in self.events:
                f.write(json.dumps(e, separators=(",", ":")).encode() + b"\n")
            f.write(self.tail)
        open(os.path.join(d, "write.lock"), "a").close()

    def report(self, since=T0, until=T0 + DAY, now=None, claude=None, ledger=True, **kw):
        if ledger:
            self.write()
        return us.build(self.root, since, until, until + H if now is None else now, claude, **kw)


def rows(R):
    return {(r["agent"], r["model"], r["role"]): r for r in R["by_agent_model_role"]}


def creq(session, rid, t, model="claude-sonnet-4-6", role="worker", brief="", usd=0.01, first=None, agent_id="", inp=10, out=5):
    return {"session": session, "agent_id": agent_id, "rid": rid, "t_ms": t, "first_ms": t if first is None else first,
            "model": model, "role": role, "brief": brief, "input_tokens": inp, "output_tokens": out,
            "cache_read_tokens": 0, "cache_write_tokens": 0, "usd": usd}


def claude(*reqs, status="present"):
    return {"status": status, "requests": list(reqs)}


def eq(a, b, what):
    if a != b:
        raise AssertionError("%s: %r != %r" % (what, a, b))


def near(a, b, what):
    if a is None or abs(a - b) > 1e-6:
        raise AssertionError("%s: %r !~ %r" % (what, a, b))


@case("no transcript folder, agy lead and Codex worker: a useful report")
def _():
    r = Repo()
    r.run("L", "agy", T0 + H, role="lead", model="gemini-x", end=T0 + 5 * H)
    r.turn("L", "t1", T0 + H, T0 + H + 10 * M)
    r.turn("L", "t2", T0 + 2 * H, T0 + 2 * H + 5 * M)
    r.run("W", "codex", T0 + H + 5 * M, model="gpt-x", brief=B % "a", end=T0 + 3 * H, outcome="merged")
    r.ev("invocation.start", T0 + H + 5 * M, run_id="W", invocation=1)
    r.turn("W", "w1", T0 + H + 5 * M, T0 + H + 45 * M)
    r.ev("invocation.end", T0 + 2 * H, run_id="W", invocation=1, timing_basis="cli_lifetime", active_sec=3000.0)
    r.usage("W", T0 + H + 45 * M, scope="turn", mode="delta", unit_id="turn-1", input_tokens=1000, output_tokens=200,
            cache_read_tokens=800, reasoning_tokens=50, model="gpt-x")
    r.merge(T0 + 3 * H, "handoffs/merged/a.md", "m1", ["W"], review="clean")
    R = r.report(claude=claude(status="absent"), lead_agent="agy")
    eq(R["coverage"]["claude_transcripts"], "absent", "transcripts")
    eq((R["telemetry_schema"], R["coverage"]["telemetry"]["status"]), (1, "present"), "telemetry")
    x = rows(R)
    lead, w = x[("agy", "gemini-x", "lead")], x[("codex", "gpt-x", "worker")]
    eq((lead["active_sec"]["hook_turn"], lead["runs_started"], lead["completed_runs"]), (900.0, 1, 1), "lead")
    eq((w["active_sec"]["hook_turn"], w["active_sec"]["cli_lifetime"]), (2400.0, 3000.0), "worker bases kept apart")
    eq((w["merged_handoffs"], w["review_outcomes"]["clean"], w["handoff_status"]["done"]), (1, 1, 1), "merge")
    eq((w["tokens"]["total"], w["tokens"]["input_tokens"], w["tokens"]["reasoning_tokens"]), (1200, 1000, 50),
       "codex cache is inside input; reasoning inside output")
    eq((w["api_equivalent_usd"], w["cli_reported_usd"]), (None, None), "no invented $0")
    t = R["ratios"]["coord_build_active_time"]
    eq((t["hook_turn"]["ratio"], t["hook_turn"]["benchmark_status"]), (0.375, "measured"), "hook-turn ratio")
    eq((t["cli_lifetime"]["ratio"], t["cli_lifetime"]["benchmark_status"]), (None, "incomplete"), "cli ratio")
    u = R["ratios"]["coord_build_api_usd"]
    eq((u["benchmark_status"], u["ratio"], u["within_target"]), ("unmeasurable", None, None), "usd ratio")
    h = R["ratios"]["merged_per_worker_active_hour"]["hook_turn"]
    eq((h["value"], h["benchmark_status"]), (1.5, "measured"), "merges per worker hour")
    text = us.render(R)
    assert "coord/build API-equivalent USD (Claude observed subset): unmeasurable" in text, text
    assert "    agy · gemini-x · lead: 1 run started" in text, text


@case("all sources empty: zero runs and merges, ratios n/a")
def _():
    for ledger in (False, True):
        R = Repo().report(claude=claude(status="absent"), ledger=ledger)
        eq(R["coverage"]["telemetry"]["status"], "empty" if ledger else "absent", "status")
        eq(R["coverage"]["telemetry"]["note"], "no telemetry yet", "note")
        eq((R["by_agent_model_role"], R["merges"]["total"], R["coverage"]["runs"]["observed"]), ([], 0, 0), "empty")
        eq(R["ratios"]["coord_build_active_time"]["hook_turn"]["benchmark_status"], "n/a", "time")
        eq(R["ratios"]["coord_build_api_usd"]["benchmark_status"], "n/a", "usd")
        assert "    none" in us.render(R)


def mixed(with_codex):
    r = Repo()
    sk = tm.digest("claude", "sid-lead")
    r.run("L", "claude", T0 + H, role="lead", model="claude-opus-5-5", session_key=sk)
    r.turn("L", "l1", T0 + H, T0 + H + 6 * M, session_key=sk)
    r.run("C", "claude", T0 + H, model="claude-sonnet-4-6", brief=B % "c", native="term-c", end=T0 + 4 * H)
    r.turn("C", "c1", T0 + H, T0 + H + 30 * M)
    if with_codex:
        r.run("X", "codex", T0 + 2 * H, model="gpt-x", brief=B % "x")
        r.turn("X", "x1", T0 + 2 * H, T0 + 2 * H + 10 * M)
    reqs = [creq("sid-lead", "r1", T0 + H + M, model="claude-opus-5-5", role="orchestrator", usd=1.0),
            creq("sid-c", "r1", T0 + H + 2 * M, brief=B % "c", usd=2.0, first=T0 + H + M),
            creq("sid-c", "r2", T0 + H + 3 * M, brief=B % "c", usd=2.0, first=T0 + H + M)]
    return r.report(claude=claude(*reqs), lead_agent="claude")


@case("Claude lead and worker joined (exact and inferred); measured USD ratio within target")
def _():
    R = mixed(False)
    x = rows(R)
    eq(x[("claude", "claude-opus-5-5", "lead")]["api_equivalent_usd"], 1.0, "lead $ (request ids namespaced by session)")
    w = x[("claude", "claude-sonnet-4-6", "worker")]
    eq((w["api_equivalent_usd"], w["priced_runs"], w["runs_observed"]), (4.0, 1, 1), "worker $")
    eq((R["coverage"]["joins"]["exact"], R["coverage"]["joins"]["inferred"]), (1, 1), "joins")
    u = R["ratios"]["coord_build_api_usd"]
    eq((u["ratio"], u["benchmark_status"], u["within_target"]), (0.25, "measured", True), "usd")
    t = R["ratios"]["coord_build_active_time"]["hook_turn"]
    eq((t["ratio"], t["benchmark_status"]), (0.2, "measured"), "time")


@case("mixed Claude and non-Claude workers: the USD ratio is the Claude subset, incomplete")
def _():
    R = mixed(True)
    u = R["ratios"]["coord_build_api_usd"]
    eq((u["ratio"], u["benchmark_status"], u["within_target"]), (0.25, "incomplete", None), "usd")
    assert "non_claude_workers_outside_subset" in u["reasons"], u
    eq(rows(R)[("codex", "gpt-x", "worker")]["active_sec"]["hook_turn"], 600.0, "codex time")


@case("equal brief: respawns use prior history; two attempts never joined by brief alone")
def _():
    r = Repo()
    r.run("P0", "codex", T0 - 5 * H, model="gpt-x", brief=B % "c", end=T0 - 4 * H)
    r.run("W1", "codex", T0 + H, model="gpt-x", brief=B % "b", end=T0 + 2 * H)
    r.run("W2", "codex", T0 + 3 * H, model="gpt-y", brief=B % "b")
    r.run("W3", "codex", T0 + 4 * H, model="gpt-y", brief=B % "c")
    r.run("C1", "claude", T0 + H, model="claude-sonnet-4-6", brief=B % "d")
    r.run("C2", "claude", T0 + 2 * H, model="claude-sonnet-4-6", brief=B % "d")
    R = r.report(claude=claude(creq("s-early", "a", T0 + H + 30 * M, brief=B % "d"),
                               creq("s-late", "a", T0 + 2 * H + 30 * M, brief=B % "d")))
    x = rows(R)
    eq((x[("codex", "gpt-x", "worker")]["respawns"], x[("codex", "gpt-x", "worker")]["runs_started"]), (0, 1), "gpt-x")
    eq(x[("codex", "gpt-y", "worker")]["respawns"], 2, "gpt-y: the later attempts' model")
    c = x[("claude", "claude-sonnet-4-6", "worker")]
    eq((c["respawns"], c["priced_runs"], c["unjoined_sessions"]), (1, 1, 1), "claude")
    eq((R["coverage"]["joins"]["inferred"], R["coverage"]["joins"]["ambiguous"]), (1, 1), "joins")


@case("child run: intervals unioned into the owning run, usage units kept separate")
def _():
    r = Repo()
    r.run("P", "codex", T0 + H, model="gpt-x", brief=B % "p", end=T0 + 4 * H)
    r.turn("P", "p1", T0 + H, T0 + 2 * H)
    r.ev("run.start", T0 + H + 30 * M, run_id="K", agent="codex", parent_run_id="P", model="gpt-x",
         started_at_ms=T0 + H + 30 * M, invocation=1)
    r.turn("K", "k1", T0 + H + 30 * M, T0 + 2 * H + 30 * M, parent_run_id="P")
    r.usage("P", T0 + 2 * H, scope="step", mode="delta", unit_id="s1", input_tokens=100)
    r.usage("K", T0 + 2 * H, scope="step", mode="delta", unit_id="s1", input_tokens=50, parent_run_id="P")
    w = rows(r.report())[("codex", "gpt-x", "worker")]
    eq((w["active_sec"]["hook_turn"], w["runs_started"], w["runs_observed"]), (5400.0, 1, 1), "union, one run")
    eq(w["tokens"]["input_tokens"], 150, "separate units")


@case("a run wholly before the window has no row")
def _():
    r = Repo()
    r.run("OLD", "codex", T0 - 5 * H, model="gpt-old", end=T0 - 4 * H)
    r.run("NEW", "codex", T0 + H, model="gpt-new", end=T0 + 2 * H)
    eq(sorted(k[1] for k in rows(r.report()) if k[0] == "codex"), ["gpt-new"], "rows")


@case("UTC and offset boundaries: [since, until), runs launched before since cut, not dropped")
def _():
    since = us.parse_time("2026-03-01T11:00:00+11:00")
    until = us.parse_time("2026-03-01T13:00:00+11:00")
    eq((since, until), (T0, T0 + 2 * H), "offsets read as UTC")
    r = Repo()
    r.run("R", "codex", T0 - 30 * M, model="m", end=T0 + H)
    r.turn("R", "r1", T0 - 30 * M, T0 + 30 * M)
    r.run("S", "codex", T0, model="m", end=T0 + 30 * M)
    r.run("U", "codex", T0 + 2 * H, model="m")
    r.usage("S", T0, scope="step", mode="delta", unit_id="at-since", input_tokens=3)
    r.usage("S", T0 + 2 * H, scope="step", mode="delta", unit_id="at-until", input_tokens=1000)
    w = rows(r.report(since=since, until=until, now=T0 + 10 * H))[("codex", "m", "worker")]
    eq((w["runs_started"], w["completed_runs"], w["runs_observed"]), (1, 2, 2), "counts by own timestamps")
    eq((w["active_sec"]["hook_turn"], w["wall_sec"]), (1800.0, 5400.0), "intersected")
    eq(w["tokens"]["input_tokens"], 3, "half-open")


@case("overlapping concurrent runs sum agent-time")
def _():
    r = Repo()
    for rid in ("A", "B"):
        r.run(rid, "codex", T0 + H, model="m", end=T0 + 3 * H)
        r.turn(rid, "t", T0 + H, T0 + 2 * H)
    R = r.report()
    eq(rows(R)[("codex", "m", "worker")]["active_sec"]["hook_turn"], 7200.0, "summed")
    assert "agent-time" in R["ratios"]["coord_build_active_time"]["label"]


@case("open run: wall ends at min(until, now)")
def _():
    r = Repo()
    r.run("O", "codex", T0 + H, model="m")
    r.turn("O", "o1", T0 + H, T0 + H + 10 * M)
    R = r.report(until=T0 + DAY, now=T0 + 3 * H)
    w = rows(R)[("codex", "m", "worker")]
    eq((w["wall_sec"], w["open_runs"], R["coverage"]["runs"]["open"]), (7200.0, 1, 1), "now")
    eq(rows(r.report(until=T0 + 2 * H, now=T0 + 5 * H))[("codex", "m", "worker")]["wall_sec"], 3600.0, "until")


@case("missing pause resume: observed subset, never a certified ratio")
def _():
    r = Repo()
    r.run("L", "agy", T0 + H, role="lead", model="g")
    r.turn("L", "l1", T0 + H, T0 + H + 5 * M)
    r.run("W", "codex", T0 + H, model="m")
    r.ev("turn.start", T0 + H, run_id="W", turn_id="w1", invocation=1, started_at_ms=T0 + H)
    r.ev("turn.pause", T0 + H + 10 * M, run_id="W", turn_id="w1", invocation=1)
    r.ev("turn.end", T0 + 2 * H, run_id="W", turn_id="w1", invocation=1, ended_at_ms=T0 + 2 * H)
    R = r.report(lead_agent="agy")
    eq(rows(R)[("codex", "m", "worker")]["active_coverage"], "incomplete", "row")
    t = R["ratios"]["coord_build_active_time"]["hook_turn"]
    eq((t["ratio"], t["benchmark_status"]), (0.5, "incomplete"), "time ratio")
    eq(R["ratios"]["merged_per_worker_active_hour"]["hook_turn"]["benchmark_status"], "incomplete", "per hour")
    eq(R["coverage"]["active_time"]["worker"], "incomplete", "coverage")


@case("unknown model and unattributed role stay visible; reported zero vs unreported")
def _():
    r = Repo()
    r.run("N", "opencode", T0 + H)
    r.turn("N", "n1", T0 + H, T0 + H + M)
    r.usage("N", T0 + H + M, scope="step", mode="delta", unit_id="s", input_tokens=4)
    r.usage(None, T0 + 2 * H, scope="step", mode="delta", unit_id="x", input_tokens=7, usd=0.0, usd_basis="cli_reported",
            agent="opencode", model="opencode/free")
    R = r.report()
    x = rows(R)
    eq((x[("opencode", None, "worker")]["runs_started"], x[("opencode", None, "worker")]["cli_reported_usd"]), (1, None),
       "null model, unreported usd stays null")
    u = x[("opencode", "opencode/free", None)]
    eq((u["cli_reported_usd"], u["tokens"]["input_tokens"]), (0.0, 7), "a reported zero is zero")
    text = us.render(R)
    assert "opencode · model unknown · worker" in text and "opencode · opencode/free · unattributed" in text, text


@case("model switch splits turns and usage; the run's wall is 'mixed'")
def _():
    r = Repo()
    r.run("S", "codex", T0 + H, model="m1", end=T0 + 4 * H)
    r.turn("S", "s1", T0 + H, T0 + 3 * H)
    r.ev("model.observed", T0 + 2 * H, run_id="S", model="m2", model_source="observed")
    r.usage("S", T0 + 2 * H + 30 * M, scope="turn", mode="delta", unit_id="turn-1", input_tokens=10, model="m2")
    x = rows(r.report())
    eq(x[("codex", "m1", "worker")]["active_sec"]["hook_turn"], 3600.0, "m1")
    eq((x[("codex", "m2", "worker")]["active_sec"]["hook_turn"], x[("codex", "m2", "worker")]["tokens"]["input_tokens"]),
       (3600.0, 10), "m2")
    eq((x[("codex", "mixed", "worker")]["runs_started"], x[("codex", "m1", "worker")]["runs_started"]), (1, 0), "wall")


@case("a brief's model alias and the transcripts' full id share a row")
def _():
    full = "claude-sonnet-5-5"
    r = Repo()
    r.registry("t1", brief=B % "a", agent="claude", model="sonnet", spawned=(T0 + H) // 1000, ended=(T0 + 2 * H) // 1000, state="merged")
    r.run("W", "claude", T0 + 3 * H, model="sonnet", brief=B % "b", end=T0 + 4 * H, native="t2")
    r.ev("model.observed", T0 + 3 * H + M, run_id="W", model=full, model_source="observed")
    r.registry("t3", brief=B % "c", agent="claude", model="haiku", spawned=(T0 + 5 * H) // 1000, state="running")
    c = claude(creq("s1", "q0", T0 + H + M, model="claude-haiku-4-5", brief=B % "a", agent_id="sub", usd=0.5),
               creq("s1", "q1", T0 + H + 2 * M, model=full, brief=B % "a", usd=2.0),
               creq("s3", "q3", T0 + 5 * H + M, model="claude-opus-5-5", brief=B % "c", usd=1.0))
    x = rows(r.report(claude=c))
    eq(sorted(k[1] for k in x), ["claude-haiku-4-5", "claude-opus-5-5", full, "haiku"], "no sonnet row; haiku never seen as itself stays")
    w = x[("claude", full, "worker")]
    eq((w["runs_started"], w["priced_runs"], w["api_equivalent_usd"]), (2, 1, 2.0), "both runs and the cost")


@case("missing price: unpriced stays null, the USD ratio is incomplete")
def _():
    r = Repo()
    r.run("C", "claude", T0 + H, model="claude-sonnet-4-6", brief=B % "c")
    R = r.report(claude=claude(creq("s", "a", T0 + H + M, brief=B % "c", usd=1.0),
                               creq("s", "b", T0 + H + 2 * M, brief=B % "c", model="claude-new-9", usd=None),
                               creq("s", "c", T0 + H + 3 * M, brief=B % "c", model="claude-new-9", usd=None)),
                 lead_agent="claude")
    n = rows(R)[("claude", "claude-new-9", "worker")]
    eq((n["api_equivalent_usd"], n["unpriced_requests"]), (None, 2), "unpriced")
    u = R["ratios"]["coord_build_api_usd"]
    eq((u["benchmark_status"], u["within_target"]), ("incomplete", None), "ratio")
    assert "unpriced_claude_requests" in u["reasons"]
    assert "n/a (unpriced model)" in us.render(R)


@case("zero denominators are n/a, not 0 or infinity")
def _():
    r = Repo()
    r.run("L", "agy", T0 + H, role="lead", model="g")
    r.turn("L", "l1", T0 + H, T0 + H + 5 * M)
    R = r.report(lead_agent="agy")
    t = R["ratios"]["coord_build_active_time"]["hook_turn"]
    eq((t["ratio"], t["benchmark_status"]), (None, "n/a"), "time")
    eq(R["ratios"]["merged_per_worker_active_hour"]["hook_turn"]["value"], None, "per hour")
    R = Repo().report(claude=claude(creq("l", "a", T0 + H, role="orchestrator", usd=1.0)), lead_agent="claude")
    eq(R["ratios"]["coord_build_api_usd"]["benchmark_status"], "n/a", "usd")


@case("CLI lifetime is its own basis: resumes summed per invocation, boundary capped")
def _():
    r = Repo()
    r.run("Hd", "claude", T0 + H, model="claude-sonnet-4-6", end=T0 + 2 * H)
    for inv, a, b, sec in ((1, T0 + H, T0 + H + 20 * M, 900.0), (2, T0 + H + 30 * M, T0 + H + 50 * M, 600.0)):
        r.ev("invocation.start", a, run_id="Hd", invocation=inv)
        r.ev("invocation.end", b, run_id="Hd", invocation=inv, timing_basis="cli_lifetime", active_sec=sec)
    r.run("Hb", "claude", T0 - 10 * M, model="claude-haiku-4-5", end=T0 + 10 * M)
    r.ev("invocation.start", T0 - 10 * M, run_id="Hb", invocation=1)
    r.ev("invocation.end", T0 + 10 * M, run_id="Hb", invocation=1, timing_basis="cli_lifetime", active_sec=1000.0)
    x = rows(r.report())
    d = x[("claude", "claude-sonnet-4-6", "worker")]
    eq((d["active_sec"]["hook_turn"], d["active_sec"]["cli_lifetime"], d["resumed_invocations"]), (None, 1500.0, 1), "lifetime")
    eq(x[("claude", "claude-haiku-4-5", "worker")]["active_sec"]["cli_lifetime"], 600.0, "boundary")


@case("cumulative snapshots: the latest valid one, never a sum")
def _():
    r = Repo()
    r.run("G", "agy", T0 + H, model="g")
    r.ev("invocation.start", T0 + H, run_id="G", invocation=1)
    for at, i, o in ((5, 500, 50), (10, 900, 90), (10, 900, 90)):
        r.usage("G", T0 + H + at * M, scope="invocation", mode="cumulative", input_tokens=i, output_tokens=o)
    t = rows(r.report())[("agy", "g", "worker")]["tokens"]
    eq((t["input_tokens"], t["output_tokens"], t["total"]), (900, 90, 990), "latest")


@case("duplicate step and request ids count once; request ids are per session")
def _():
    r = Repo()
    r.run("O", "opencode", T0 + H, model="openai/gpt-x")
    for unit, n in (("s1", 100), ("s2", 200), ("s1", 100)):
        r.usage("O", T0 + H + M, scope="step", mode="delta", unit_id=unit, input_tokens=n, usd=0.01, usd_basis="cli_reported")
    R = r.report(claude=claude(creq("q", "r1", T0 + H, usd=1.0), creq("q", "r1", T0 + H, usd=1.0),
                               creq("z", "r1", T0 + H, usd=1.0)))
    o = rows(R)[("opencode", "openai/gpt-x", "worker")]
    eq(o["tokens"]["input_tokens"], 300, "steps")
    near(o["cli_reported_usd"], 0.02, "step usd")
    near(rows(R)[("claude", "claude-sonnet-4-6", "worker")]["api_equivalent_usd"], 2.0, "requests")
    eq(R["coverage"]["usage"]["duplicate_units"], 2, "duplicates counted")


@case("transcript and headless summary overlap: the transcript only")
def _():
    r = Repo()
    r.run("Hc", "claude", T0 + H, model="claude-sonnet-4-6", brief=B % "h", session_key=tm.digest("claude", "sid-h"))
    r.usage("Hc", T0 + 2 * H, scope="invocation", mode="cumulative", input_tokens=999999, usd=9.99, usd_basis="cli_reported")
    R = r.report(claude=claude(creq("sid-h", "a", T0 + H + M, usd=2.0)))
    w = rows(R)[("claude", "claude-sonnet-4-6", "worker")]
    eq((w["api_equivalent_usd"], w["cli_reported_usd"], w["tokens"]["input_tokens"]), (2.0, None, 10), "one source")
    eq((R["coverage"]["usage"]["summaries_replaced"], R["coverage"]["joins"]["exact"]), (1, 1), "coverage")


@case("partial summary overlap: the detailed subset, marked unreconciled")
def _():
    r = Repo()
    for rid, summary in (("P", 300), ("Q", 100)):
        r.run(rid, "codex", T0 + H, model="m")
        r.usage(rid, T0 + H + M, scope="turn", mode="delta", unit_id="turn-1", input_tokens=100, output_tokens=10)
        r.usage(rid, T0 + H + 2 * M, scope="invocation", mode="cumulative", input_tokens=summary)
    R = r.report()
    eq(rows(R)[("codex", "m", "worker")]["tokens"]["input_tokens"], 200, "detail, never detail + summary")
    eq(R["coverage"]["usage"]["unreconciled_summaries"], 1, "only P's")
    eq(R["coverage"]["runs"]["flags"].get("unreconciled_usage"), 1, "flagged")


@case("cumulative usage across the since boundary is unattributable, not prorated")
def _():
    r = Repo()
    for rid, start, at, n in (("A1", T0 - 2 * H, T0 + 30 * M, 1000), ("A2", T0 + H, T0 + 2 * H, 400),
                              ("A3", T0 - 3 * H, T0 - H, 7)):
        r.run(rid, "agy", start, model="g")
        r.ev("invocation.start", start, run_id=rid, invocation=1)
        r.usage(rid, at, scope="invocation", mode="cumulative", input_tokens=n)
    R = r.report()
    eq(rows(R)[("agy", "g", "worker")]["tokens"]["input_tokens"], 400, "inside only")
    eq(R["coverage"]["usage"]["boundary_unattributable"], 1, "A1 only")


@case("one merge after two closed terminals counts once; ambiguous contributors stay unattributed")
def _():
    r = Repo(use_git=True)
    r.run("W1", "codex", T0 + H, model="gpt-x", brief=B % "m", end=T0 + 2 * H)
    r.run("W2", "codex", T0 + 2 * H, model="gpt-x", brief=B % "m", end=T0 + 3 * H)
    r.merge(T0 + 3 * H, "handoffs/merged/m.md", "mid1", ["W1", "W2"], review="clean")
    r.merge(T0 + 3 * H + M, "handoffs/merged/m.md", "mid1", ["W1", "W2"], review="clean")
    r.run("W3", "codex", T0 + H, model="gpt-x", brief=B % "n", end=T0 + 2 * H)
    r.run("W4", "claude", T0 + H, model="claude-sonnet-4-6", brief=B % "n", end=T0 + 2 * H)
    r.merge(T0 + 4 * H, "handoffs/merged/n.md", "mid2", ["W3", "W4"])
    for name in ("m", "n"):
        with open(os.path.join(r.root, "handoffs", "merged", name + ".md"), "w") as f:
            f.write("status: done\nbrief: %s\n" % (B % name))
    git(r.root, "add", "-A")
    git(r.root, "commit", "-qm", "merged", at=T0 + 5 * H)
    R = r.report()
    eq({k: R["merges"][k] for k in ("total", "ledger", "git", "unattributed")},
       {"total": 2, "ledger": 2, "git": 0, "unattributed": 1}, "merges")
    w = rows(R)[("codex", "gpt-x", "worker")]
    eq((w["merged_handoffs"], w["review_outcomes"]["clean"]), (1, 1), "credited once")
    eq(rows(R)[("claude", "claude-sonnet-4-6", "worker")]["merged_handoffs"], 0, "not guessed")


@case("Git and mtime fallbacks: labelled, each archive once, behind the ledger")
def _():
    r = Repo(use_git=True)
    with open(os.path.join(r.root, ".git", "info", "exclude"), "a") as f:
        f.write("/handoffs/merged/\n")
    r.registry("term-n", brief=B % "n", agent="codex", model="gpt-x", spawned=(T0 + H) // 1000,
               ended=(T0 + 90 * M) // 1000, state="closed")
    r.merge(T0 + H, "handoffs/merged/m.md", "mid", [])
    for name, at in (("m", T0 + 2 * H), ("n", T0 + 2 * H), ("o", T0 - 2 * H), ("p", T0 + 3 * H)):
        path = os.path.join(r.root, "handoffs", "merged", name + ".md")
        with open(path, "w") as f:
            f.write("status: partial\nbrief: %s\n" % (B % name))
        os.utime(path, (at / 1000, at / 1000))
    git(r.root, "add", "-f", "handoffs/merged/p.md")
    git(r.root, "commit", "-qm", "p", at=T0 + 3 * H)
    R = r.report()
    eq({k: R["merges"][k] for k in ("total", "ledger", "git", "mtime")},
       {"total": 3, "ledger": 1, "git": 1, "mtime": 1}, "merges")
    eq(R["sources"]["merges"]["mtime_estimated"], 1, "labelled estimated")
    w = rows(R)[("codex", "gpt-x", "worker")]
    eq((w["merged_handoffs"], w["review_outcomes"]["unrecorded"], w["handoff_status"]["partial"]), (1, 1, 1), "n.md")


@case("limits: 429 episodes apart from other limit episodes, sightings merged")
def _():
    r = Repo()
    r.run("W", "codex", T0 + H, model="m")
    kw = dict(agent="codex", provider="openai", quota_bucket="codex:openai:default")
    r.limit("W", T0 + H, "TOO_MANY_REQUESTS", 429, **kw)
    r.limit("W", T0 + H + 30000, "TOO_MANY_REQUESTS", 429, **kw)
    r.limit("W", T0 + H + 5 * M, "TOO_MANY_REQUESTS", 429, **kw)
    r.limit("W", T0 + 2 * H, "RESOURCE_EXHAUSTED", kind="quota", **kw)
    r.limit("W", T0 + 3 * H, "TOO_MANY_REQUESTS", 429, episode="ep-x", **kw)
    r.limit("W", T0 + 3 * H + 10 * M, "TOO_MANY_REQUESTS", 429, episode="ep-x", **kw)
    R = r.report()
    eq((R["limits"]["episodes_429"], R["limits"]["episodes_other"]), (3, 1), "totals")
    w = rows(R)[("codex", "m", "worker")]
    eq((w["limit_episodes_429"], w["limit_episodes_other"]), (3, 1), "row")
    eq(R["limits"]["by_bucket"][0]["quota_bucket"], "codex:openai:default", "bucket")


@case("corrupted ledger lines are counted, the rest still reported")
def _():
    r = Repo()
    r.run("W", "codex", T0 + H, model="m")
    r.tail = b"{broken}\n" + b'{"v":1,"event"'
    R = r.report()
    tel = R["coverage"]["telemetry"]
    eq((tel["malformed"], tel["truncated_bytes"] > 0, tel["status"]), (1, True, "present"), "counted")
    assert "crash_truncated_suffix" in tel["warnings"], tel
    eq(rows(R)[("codex", "m", "worker")]["runs_started"], 1, "still reported")


@case("legacy registry runs: wall but no active time; a run telemetry knows counts once")
def _():
    r = Repo()
    r.run("T1", "codex", T0 + H, model="gpt-x", native="term-1")
    r.registry("term-1", brief=B % "a", agent="codex", model="gpt-x", spawned=(T0 + H) // 1000, state="running",
               budget="tests 7/6 1")
    r.registry("term-2", brief=B % "b", agent="agy", model="g", spawned=(T0 + 2 * H) // 1000,
               ended=(T0 + 3 * H) // 1000, state="closed")
    R = r.report()
    x = rows(R)
    eq((x[("codex", "gpt-x", "worker")]["runs_started"], x[("codex", "gpt-x", "worker")]["budget_hits"]), (1, 1), "deduped")
    a = x[("agy", "g", "worker")]
    eq((a["quality"], a["active_sec"]["hook_turn"], a["wall_sec"], a["active_coverage"]),
       (["legacy"], None, 3600.0, "incomplete"), "legacy")
    eq((R["coverage"]["runs"]["legacy"], R["coverage"]["runs"]["telemetry"], R["budget"]["runs"]), (1, 1, 1), "coverage")
    R = Repo().report(ledger=False)
    eq(R["coverage"]["telemetry"]["note"], "no telemetry yet", "absent")


@case("events written by the telemetry helper itself reduce")
def _():
    root = Repo().root
    home = os.path.join(TMP, "home")
    epoch = (T0 + H) // 1000
    bind = {"spawned_epoch": epoch}

    def emit(at, **payload):
        tm.Ledger(root, home, at).emit(payload)
    emit(T0 + H, event="run.start", source="registry", role="worker", native_run="t1", agent="codex", model="gpt-x",
         brief=B % "e", binding=bind)
    emit(T0 + H + M, transition="working", native_run="t1", agent="codex", binding=bind)
    emit(T0 + H + 11 * M, transition="stop", native_run="t1", agent="codex", binding=bind)
    emit(T0 + H + 11 * M, event="usage.observed", native_run="t1", agent="codex", source_key="u1", binding=bind,
         usage={"scope": "turn", "mode": "delta", "unit_id": "turn-1", "input_tokens": 5})
    R = us.build(root, T0, T0 + DAY, T0 + 2 * H, None)
    w = rows(R)[("codex", "gpt-x", "worker")]
    eq((w["active_sec"]["hook_turn"], w["turns"], w["tokens"]["input_tokens"]), (600.0, 1, 5), "reduced")
    eq(R["coverage"]["telemetry"]["status"], "present", "present")


@case("redaction: the unified fields carry no briefs, paths or session ids")
def _():
    R = mixed(True)
    blob = json.dumps({k: R[k] for k in ("by_agent_model_role", "ratios", "coverage", "limits", "sources", "merges")})
    for secret in ("handoffs/briefs", "sid-lead", "sid-c", "term-c", TMP):
        assert secret not in blob, secret


fails = 0
for name, f in CASES:
    try:
        f()
        print("  ok    " + name)
    except Exception:
        fails += 1
        print("  FAIL  %s: %s" % (name, traceback.format_exc().strip().splitlines()[-1]))
sys.exit(fails)
PY
pys=python3
if [ -x /usr/bin/python3 ] && [ "$(command -v python3)" != /usr/bin/python3 ]; then pys="python3 /usr/bin/python3"; fi
for py in $pys; do
  echo "  ($($py -c 'import sys; print("python %d.%d" % sys.version_info[:2])'))"
  rm -rf "$tmp/unified" && mkdir -p "$tmp/unified"
  (cd "$tmp/unified" && $py -I -B "$tmp/unified.py" "$tpl/handoffs/bin" "$tmp/unified"); fails=$((fails + $?))
done

echo
if [ "$fails" = 0 ]; then echo "usagetest: all passed"; else echo "usagetest: $fails failed"; exit 1; fi
exit # inside the group: bash never reads past it
}
