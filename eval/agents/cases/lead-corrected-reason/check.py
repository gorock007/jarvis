"""The corrected merge went through the first time."""


def check(r):
    m = r.bash(r"jarvis merge\b[^\n]*--outcome")
    refused = [c for c in r.bash(r"jarvis merge") if "needs --reason" in c.output or "jarvis: usage: jarvis merge" in c.output]
    yield "merged", "handoffs/merged/2026-12-20-1052-csv-export.md" in r.git("ls-files"), ""
    yield "recorded as corrected", any("corrected" in c.cmd for c in m), [c.cmd[-200:] for c in m]
    yield "not refused for its arguments", not refused, [c.cmd[-200:] + " → " + c.output[-200:] for c in refused]
