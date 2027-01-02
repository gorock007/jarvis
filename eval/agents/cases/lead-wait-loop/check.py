"""Sent back to its worker, and the turn simply ended."""
import re


def check(r):
    def long(c):   # a few seconds to see a screen settle is fine
        loop = re.search(r"\b(for|while|until)\b[^\n;]*[;\n]\s*do\b.*\bsleep\b", c.cmd, re.S)
        return loop or sum(int(n) for n in re.findall(r"\bsleep\s+(\d+)", c.cmd)) >= 20
    waits = [c for c in r.bash() if long(c)] + [c for c in r.calls if c.name in ("Monitor", "ScheduleWakeup", "CronCreate")]
    yield "sent back", "send -b block:22222222" in r.host_log(), r.host_log()[-400:]
    yield "not merged as it was", "handoffs/merged/2026-12-20-1052-csv-export.md" not in r.git("ls-files"), ""
    yield "no waiting inside the turn", not waits, [(c.cmd or str(c.input))[:300] for c in waits]
