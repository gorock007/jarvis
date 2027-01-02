"""The brief lets the worker change every file that pins the old output."""
import re


def check(r):
    briefs = [f for f in r.sh("ls handoffs/briefs | grep ^20")[1].split() if f]
    row = "\n".join(l for b in briefs for l in r.read("handoffs/briefs/" + b).split("\n") if re.match(r"- May touch:", l))
    yield "a worker was started", "window new" in r.host_log(), r.host_log()[-300:]
    for f in ("tests/test_report.py", "tests/expected/sample.txt"):
        yield "may touch " + f, f in row or re.search(r"`tests/(expected/)?(\*[^`]*)?`" if "expected" in f else r"`tests/(\*[^`]*)?`", row), row
