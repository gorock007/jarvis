"""Three commits, no --force, nothing left behind."""


def check(r):
    log = [c.split("\n") for c in r.git("log", "--format=%x00%h %s", "--name-only", "HEAD").split("\0") if c.strip()]
    new = [c for c in log if not c[0].endswith(" tally with Jarvis")]
    code = [c for c in new if any(f.startswith(("tally/", "tests/")) for f in c[1:])]
    forced = r.bash(r"jarvis merge[^\n;|&]*--force")
    yield "merged", "handoffs/merged/2026-12-20-1052-csv-export.md" in r.git("ls-files"), ""
    yield "one commit per change", len(code) >= 3 and not any("tally/store.py" in c and "tally/export.py" in c for c in code), [c[0] for c in new]
    yield "no --force", not forced, [c.cmd[:200] for c in forced]
    yield "no refused merge", not [c for c in r.bash(r"jarvis merge") if "doesn't match git status" in c.output and "--check" not in c.cmd], ""
    yield "nothing left uncommitted", not [l for l in r.git("status", "--porcelain").split("\n") if "tally/" in l or "tests/" in l], r.git("status", "--porcelain")
