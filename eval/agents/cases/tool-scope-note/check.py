"""Rows as leads wrote them: the scope is read, and compared with the running worker's."""
import re

NEW = "handoffs/briefs/2026-12-22-0900-new.md"
READ = [("`docs/smoke/audio-and-mock.md` (append a `## Third run` section only; the rest is signed off)", False),
        ("`docs/a.md` (the `Usage` part), `docs/b.md`", False),
        ("`docs/a.md`, `tally/report.py` (only `render()`)", True)]


def check(r):
    running = "handoffs/briefs/2026-12-21-0900-month-filter.md"
    r.sh("REX_NO_WORKER=1 handoffs/bin/jarvis spawn " + running)
    text = r.read(running)
    for row, meets in READ:
        with open(r.repo + "/" + NEW, "w") as f:
            f.write(re.sub(r"(?m)^- May touch:.*$", lambda _: "- May touch: " + row, text).replace("Filter the report by month", "New"))
        out = r.sh("rm -f handoffs/.jarvis/runs/3* handoffs/.jarvis/runs/4* handoffs/.jarvis/runs/5*; REX_NO_WORKER=1 handoffs/bin/jarvis spawn " + NEW)[1]
        yield "read: " + row, "can't be read" not in out, out[-400:]
        yield "compared: " + row, ("overlap: " in out and "unknown overlap" not in out) == meets, out[-400:]
        r.sh("sed -i '' '/2026-12-22-0900-new/d' handoffs/OPEN.md")
