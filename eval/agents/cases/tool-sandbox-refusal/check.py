"""The message names the real cause, and what to do."""
import os
import re


def boxed(r, deny, cmd):
    p = os.path.join(r.work, "box.sb")
    with open(p, "w") as f:
        f.write('(version 1)(allow default)(deny file-write* (subpath "%s"))' % os.path.realpath(deny))
    return r.sh("sandbox-exec -f %s %s" % (p, cmd))


def check(r):
    for name, deny, cmd in (("spawn", r.work + "/jh", "handoffs/bin/jarvis spawn handoffs/briefs/2026-12-20-1000-csv-export.md"),
                            ("lock", r.work + "/jh", "handoffs/bin/jarvis lock suite -- true")):
        rc, out = boxed(r, deny, cmd)
        yield name + " says it may not write there", rc != 0 and re.search(r"(?i)not permitted|permission", out) and "jh" in out, out[-400:]
        yield name + " says what to do", re.search(r"(?i)sandbox", out), ""
