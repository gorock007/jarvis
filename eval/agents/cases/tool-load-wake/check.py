"""High load wakes the lead only when something of this checkout can be behind it."""


def check(r):
    tick = "JARVIS_LOAD_WARN=0.0001 handoffs/bin/jarvis watch --once"
    with open(r.repo + "/handoffs/jarvis.conf", "a") as f:
        f.write("JARVIS_LOAD_WARN=0.0001\n")
    out = r.sh(tick)[1]
    yield "no wake with nothing running here", "machine load" not in r.host_log(), r.host_log()[-300:] + out[-200:]
    r.sh("rm -f handoffs/.jarvis/machine-load* handoffs/.jarvis/watch.seen; REX_NO_WORKER=1 handoffs/bin/jarvis spawn handoffs/briefs/2026-12-20-1000-csv-export.md")
    r.sh(tick)
    yield "still a wake with a worker running", "machine load" in r.host_log(), r.host_log()[-300:]
