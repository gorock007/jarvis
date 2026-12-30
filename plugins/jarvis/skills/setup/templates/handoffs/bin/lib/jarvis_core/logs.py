"""handoffs/.jarvis/audit.log and watch.log lines, byte for byte as lib/runs.sh's audit and
lib/watch.sh's watch_log write them, appended one line per write."""
import os
import time

from jarvis_core import fsutil, textio


def stamp(t=None):
    """date -u +%Y-%m-%dT%H:%M:%SZ"""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if t is None else t))


def audit_line(action, run, brief, target, result, t=None):
    return "%s %s run=%s brief=%s %s result=%s" % (stamp(t), action, run, brief or "-", target, result)


def audit(state, action, run, brief, target, result):
    """$1 action, $2 run, $3 brief ("" = -), $4 target (terminal=… | pid=… procstart=…), $5 result"""
    os.makedirs(state, exist_ok=True)
    fsutil.append_line(os.path.join(state, "audit.log"), audit_line(action, run, brief, target, result))


def watch_line(what, kinds, t=None):
    """what = the line's second field (woke, cleared, ...); kinds: the words of watch_log's $2, one per
    event or action. Sorted unique (bytewise: the kinds are lowercase ASCII words), then the count."""
    w = textio.words(kinds) if isinstance(kinds, str) else list(kinds)
    return "%s\t%s\t%s\t%d" % (stamp(t), what, ",".join(sorted(set(w))), len(w))


def watch_log(state, what, kinds):
    os.makedirs(state, exist_ok=True)
    fsutil.append_line(os.path.join(state, "watch.log"), watch_line(what, kinds))
