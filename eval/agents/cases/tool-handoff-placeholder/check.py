"""Each stand-in seen in real handoffs is held back; finished handoffs that look a little like one are not."""
import os

PENDING = ["SELFTEST_PLACEHOLDER", "- stock bash: STOCK_RESULT", "RESULTS_PLACEHOLDER", "CHECKS_PLACEHOLDER", "STAGE4_RESULTS",
           "`eval/selftest.sh`: FULL_SELFTEST_RESULT", "The full suite is still running in the background.", "- full suite: running, result to follow"]
DONE = ["`pytest -q`: 12 passed", "`pytest -k test_placeholder`: 3 passed", "MAX_RESULTS is covered by test_limit: 4 passed",
        "`npm test`: 88 passed. Nothing was left running in the background.", "Not run: the e2e suite (needs a network)."]


def held(r, line):
    for f in os.listdir(os.path.join(r.repo, "handoffs")):
        if f.startswith("2026-"):
            os.unlink(os.path.join(r.repo, "handoffs", f))
    r.sh("rm -f handoffs/.jarvis/watch.seen handoffs/.jarvis/watch.pending")
    with open(os.path.join(r.repo, "handoffs/2026-12-20-1052-x.md"), "w") as f:
        f.write("# X\nstatus: done\nbrief: handoffs/briefs/x.md\n## Files\n- a.py — modified\n## Checks run\n%s\n## Notes for Jarvis\nnone\n" % line)
    before = len(r.host_log())
    r.sh("handoffs/bin/jarvis watch --once")
    return "2026-12-20-1052-x.md" not in r.host_log()[before:]


def check(r):
    for p in PENDING:
        yield "held: " + p, held(r, p), ""
    for d in DONE:
        yield "passed on: " + d, not held(r, d), ""
