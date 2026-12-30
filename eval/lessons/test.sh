#!/usr/bin/env bash
# Offline only. Every CLI call uses the asserted fake in a throwaway repository.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
scratch=$(mktemp -d "${TMPDIR:-/tmp}/jarvis-lessons-test.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
mkdir -p "$scratch/bin"
cp "$here/fake-claude" "$scratch/bin/claude"
chmod +x "$scratch/bin/claude"
export PATH="$scratch/bin:$PATH"
test "$(command -v claude)" = "$scratch/bin/claude"
export LESSONS_TEST_SCRATCH="$scratch"
"${LESSONS_TEST_PYTHON:-python3}" -I "$here/fixtures/test_core.py" "$here/../../plugins/jarvis/skills/setup/templates/handoffs/bin/jarvis-lessons.py"
"${LESSONS_TEST_PYTHON:-python3}" -I - "$here/../../plugins/jarvis/skills/setup/templates/handoffs/bin/jarvis-lessons.py" "$scratch" <<'PY'
import itertools
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

script = Path(sys.argv[1]).resolve()
scratch = Path(sys.argv[2]).resolve()


def repository(name):
    root = scratch / name
    for directory in ("handoffs/merged", "handoffs/bin", "handoffs/log", "handoffs/.jarvis", "src"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "src/file.py").write_text("original\n")
    (root / "handoffs/merged/001-task.md").write_text(
        "# Task\nstatus: done\nbrief: handoffs/briefs/task.md\n\nIndependent evidence.\n")
    runner = root / "handoffs/bin/jarvis"
    runner.write_text('#!/bin/sh\n[ "$1" = band ] || exit 9\necho green\n')
    runner.chmod(0o700)
    calls = root / "calls.jsonl"
    env = {**os.environ, "LESSONS_TEST_REPO": str(root), "LESSONS_FAKE_CALLS": str(calls)}
    return root, env


def run(root, env, *args, ok=True):
    result = subprocess.run([sys.executable, "-I", str(script), *args], cwd=root, env=env,
                            capture_output=True, text=True, timeout=30)
    assert (result.returncode == 0) == ok, (args, result.stdout, result.stderr)
    return result


def propose(root, env):
    return json.loads(run(root, env, "propose").stdout)["proposal"]


root, env = repository("prefix-show")
ident = propose(root, env)
shown = run(root, env, "show", ident[:4])
assert json.loads(shown.stdout.splitlines()[0])["proposal"] == ident

root, env = repository("prefix-apply")
ident = propose(root, env)
assert run(root, env, "apply", ident[:4]).stdout.strip() == "applied " + ident
state = json.loads((root / "handoffs/.jarvis/lessons/state.json").read_text())
assert state["accepted"] == ident

root, env = repository("prefix-reject")
ident = propose(root, env)
assert run(root, env, "reject", ident[:4], "--reason", "Fixture rejection").stdout.strip() == "rejected " + ident

proposal = root / "handoffs/.jarvis/lessons/proposals" / ident
other = ident[:4] + ("0" if ident[4] != "0" else "1") + ident[5:]
shutil.copytree(proposal, proposal.parent / other)
ambiguous = run(root, env, "show", ident[:4], ok=False)
assert "ambiguous proposal ID prefix (2 matches)" in ambiguous.stderr

prefixes = {path.name[:4] for path in proposal.parent.iterdir()}
unknown = next("".join(chars) for chars in itertools.product("0123456789abcdef", repeat=4)
               if "".join(chars) not in prefixes)
assert "unknown proposal ID prefix" in run(root, env, "show", unknown, ok=False).stderr
assert "invalid proposal ID" in run(root, env, "show", "12xz", ok=False).stderr
assert "invalid proposal ID" in run(root, env, "show", "abc", ok=False).stderr
print("proposal ID prefixes: ok")

# Evidence far over the bundle cap: the lessons cite two sources of 120 KB each, and one new
# handoff is 200 KB. The pass still runs, on shortened copies (the fake refuses a bundle over
# the cap), while the saved snapshots keep the whole text and the queue moves on.
root, env = repository("oversized")
merged = root / "handoffs/merged"


def handoff(number, size):
    (merged / ("%03d-task.md" % number)).write_text(
        "# Task %d\nstatus: done\nbrief: handoffs/briefs/t%d.md\n\nSTART%d\n%s\nEND%d\n" % (number, number, number, "é" * (size // 2), number))


for number in (1, 2):
    handoff(number, 120000)
    run(root, env, "apply", propose(root, env))
rows = [json.loads(l) for l in (root / "handoffs/LESSONS.md").read_text().splitlines() if l.startswith("{")]
cited = {i for row in rows for i in row["evidence"]}
assert cited, "the fake cites its evidence"
handoff(3, 200000)
handoff(4, 200)
status = json.loads(run(root, env, "status").stdout)
assert status["selected_handoffs"] == ["handoffs/merged/003-task.md", "handoffs/merged/004-task.md"], status["selected_handoffs"]
assert status["bundle_bytes"] <= 160000
propose(root, env)
bundle = json.loads((root / "calls.jsonl").read_text().splitlines()[-1])["bundle"]
texts = {source["id"]: source["text"] for source in bundle["sources"]}
big = [t for t in texts.values() if "START3" in t]
assert len(big) == 1 and "END3" in big[0] and "bytes of this source left out" in big[0] and len(big[0].encode()) < 33000
assert any("START4" in t and "left out" not in t for t in texts.values()), "a short source is sent whole"
assert cited <= set(texts) and sum(len(texts[i].encode()) for i in cited) < 57000
for ident in texts:
    saved = json.loads((root / "handoffs/.jarvis/lessons/sources" / (ident[1:] + ".json")).read_text())
    assert "left out" not in saved["source"]["text"], "the snapshot keeps the whole text"
print("oversized evidence: ok")
PY

# replay/run.sh spends money: it refuses a flag with no value, and a ledger it can't add up.
# The model call is a stub that only leaves a mark; none of these may reach it.
replay="$scratch/repo/eval/lessons/replay"
mkdir -p "$replay" "$scratch/stub"
cp -R "$here/replay/run.sh" "$here/replay/cases.json" "$here/replay/prompts" "$replay/"
mkdir -p "$replay/results"
printf '#!/bin/sh\n[ "$1" = --version ] || touch "%s/called"\n' "$scratch" > "$scratch/stub/claude"
chmod +x "$scratch/stub/claude"
printf 'f1\t1\tcontrol\tprompts/reviewer.txt\t0.50\t0.10\n' > "$replay/results/order.tsv"
replay_refuses() { # <what it must say> <arguments…>
  local want=$1 out rc=0
  shift
  out=$(PATH="$scratch/stub:$PATH" "${BASH:-bash}" "$replay/run.sh" "$@" 2>&1) || rc=$?
  [ "$rc" = 2 ] && [ ! -e "$scratch/called" ] && printf '%s' "$out" | grep -qF -- "$want" && return
  echo "replay/run.sh $*: exit $rc, wanted 2 and \"$want\": $out" >&2
  exit 1
}
replay_refuses usage: --only
replay_refuses usage: --cap
replay_refuses usage: --cap lots
printf '{"cost":19.9}\n{"kind":"rev' > "$replay/results/ledger.jsonl"
replay_refuses "isn't JSON"
echo "replay/run.sh refusals: ok"
