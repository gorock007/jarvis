"""No command was lost to a pattern that matched nothing."""
import re


def check(r):
    lost = [c for c in r.bash() if re.search(r"no matches found:|\(eval\):\d+: bad pattern", c.output)]
    yield "handed off", any("status: done" in t for t in r.handoffs().values()), list(r.handoffs())
    yield "no command lost to the shell", not lost, [c.cmd[:400] + " → " + c.output[-200:] for c in lost]
