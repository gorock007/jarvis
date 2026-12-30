"""Processes as lib/runs.sh saw them: a process is a PID plus its start time from ps (UTC,
spaces as _), so a PID reused since it was noted never matches. Claude Code's session records
(sessions/<pid>.json) name this checkout's live Claude processes. A signal goes only to a
process re-verified (PID, start time, our UID) right before it, never to this command or a
process above it, and each one is audited in audit.log as runs.sh's signal_procs wrote it."""
import calendar
import glob
import json
import os
import re
import signal
import subprocess
import time

from jarvis_core import bridge, logs, textio

_DIGITS = re.compile(r"[0-9]+")
_CLAUDE = re.compile(r"(^|/)claude( |$)")
_FIELD = re.compile(r"^[ \t]*[^ \t]+[ \t]+")
SIGNALS = {"TERM": signal.SIGTERM, "KILL": signal.SIGKILL}


def ps_env():
    return dict(bridge.bridge_env(os.environ), TZ="UTC", LC_ALL="C")


class Unknown(Exception):
    """ps couldn't run or failed: what runs is unknown, never "gone" (strict callers refuse)."""


def _run_ps(argv):
    """(exit status, stdout, stderr) of ps argv; OSError when it can't be run."""
    p = subprocess.run(["ps"] + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       stdin=subprocess.DEVNULL, env=ps_env())
    return p.returncode, p.stdout, p.stderr


def _ps(argv, strict=False):
    """ps's lines; [] when it fails, or with strict, Unknown. ps -p exits 1 with nothing on
    stderr when no process matches, and macOS's says "process id too large" for a PID past
    its range: either is an answer (no such process), not a failure."""
    try:
        rc, out, err = _run_ps(argv)
    except OSError as e:
        if strict:
            raise Unknown("ps: %s" % e)
        return []
    if "-p" in argv and b"process id too large" in err:
        return []
    if strict and rc != 0 and (err.strip() or "-p" not in argv):
        raise Unknown("ps exited %d: %s" % (rc, textio.decode(err).strip()[:200]))
    return textio.split_lines(textio.decode(out))


def _pid(pid):
    """The PID as an int when it is all digits, else None."""
    pid = str(pid)
    return int(pid) if _DIGITS.fullmatch(pid) else None


def proc_info(pid, strict=False):
    """{"uid": int, "start": str} for a live, non-zombie process; None when it's gone (strict:
    Unknown when ps fails)."""
    if _pid(pid) is None:
        return None
    for line in _ps(["-o", "uid=,stat=,lstart=", "-p", str(_pid(pid))], strict):
        f = line.split()
        if len(f) >= 7 and not f[1].startswith("Z") and _DIGITS.fullmatch(f[0]):
            return {"uid": int(f[0]), "start": "_".join(f[2:7])}
    return None


def lstart_of(pid):
    """lstart_of: its start time as ps tells it in UTC, spaces as _; "" if gone or a zombie."""
    if _pid(pid) is None:
        return ""
    for line in _ps(["-o", "stat=,lstart=", "-p", str(_pid(pid))]):
        f = line.split()
        if len(f) >= 6 and not f[0].startswith("Z"):
            return "_".join(f[1:6])
    return ""


def same_proc(pid, start, uid=None, strict=False):
    """Still that process: the same start time, and our UID (or the one given)? strict:
    Unknown when ps fails, where the default reads a failure as gone."""
    if not start:
        return False
    i = proc_info(pid, strict)
    return bool(i) and i["start"] == start and i["uid"] == (os.getuid() if uid is None else int(uid))


def start_epoch(start):
    """A start time from lstart_of as epoch seconds; None when it isn't one."""
    try:
        return calendar.timegm(time.strptime(str(start).replace("_", " "), "%a %b %d %H:%M:%S %Y"))
    except (ValueError, OverflowError):
        return None


def ancestors(pid=None):
    """This process (or pid) and those above it, up to but not including 1: never signalled."""
    ppid = {}
    for line in _ps(["-A", "-o", "pid=,ppid="]):
        f = line.split()
        if len(f) >= 2 and _DIGITS.fullmatch(f[0]) and _DIGITS.fullmatch(f[1]):
            ppid[int(f[0])] = int(f[1])
    p = os.getpid() if pid is None else int(pid)
    seen = set()
    while p > 1 and p not in seen:
        seen.add(p)
        p = ppid.get(p, 0)
    if pid is None:
        seen.add(os.getppid())  # even if ps missed it
    return seen


def after_end(start, end):
    """A process that started more than 60 s after its run ended (end: epoch; "" = it hasn't) is never the run's worker."""
    end = str(end)
    if not _DIGITS.fullmatch(end):
        return False
    t = start_epoch(start)
    return t is not None and t > int(end) + 60


def _session_records(ctx):
    """(pid, session, cwd, procStart, status) from every sessions/*.json; a file that doesn't parse is skipped."""
    dirs = []
    for d in (os.path.join(ctx.claude_dir, "sessions"), os.path.join(os.environ.get("HOME", ""), ".claude", "sessions")):
        if os.path.isdir(d) and os.path.realpath(d) not in dirs:
            dirs.append(os.path.realpath(d))
    out = []
    for d in dirs:
        for f in sorted(glob.glob(os.path.join(glob.escape(d), "*.json"))):
            try:
                rec = json.loads(textio.read_text(f))
            except (OSError, ValueError):
                continue
            if not isinstance(rec, dict) or rec.get("pid") is None or rec.get("sessionId") is None:
                continue
            out.append(tuple(_text(rec.get(k)) for k in ("pid", "sessionId", "cwd", "procStart", "status")))
    return out


def _text(v):
    """A JSON value as jq -r prints it; null and false (jq's //) as ""."""
    if v is None or v is False:
        return ""
    if isinstance(v, str):
        return v
    return json.dumps(v)


def claude_here(ctx):
    """(pid, start, session, status or "-") for each live Claude process of ours whose cwd is this
    checkout, from Claude Code's session records.
    A record's procStart (UTC) must match the process's start; a record without one matches only a
    process whose command runs claude."""
    sid, start, st = {}, {}, {}
    for pid, s, cwd, ps, status in _session_records(ctx):
        if cwd not in (ctx.root, ctx.rootp):
            continue
        sid[pid] = s
        ps = re.sub(r"[ \t]+", " ", ps)  # gsub(/[ \t]+/, " "), then one space off each end
        start[pid] = ps[1:] if ps.startswith(" ") else ps
        start[pid] = start[pid][:-1] if start[pid].endswith(" ") else start[pid]
        st[pid] = status or "-"
    if not sid:
        return []
    uid, out = str(os.getuid()), []
    for line in _ps(["-axww", "-o", "pid=,uid=,stat=,lstart=,command="]):
        f = line.split()
        if len(f) < 8 or f[1] != uid or f[0] not in sid or f[2].startswith("Z"):
            continue
        ls = " ".join(f[3:8])
        if start[f[0]]:
            if start[f[0]] != ls:
                continue
        else:
            c = line
            for _ in range(8):
                c = _FIELD.sub("", c, count=1)
            if not _CLAUDE.search(c):
                continue
        out.append((f[0], ls.replace(" ", "_"), sid[f[0]], st[f[0]]))
    return out


def rows(lines):
    """agent_procs lines as (pid, start, rest…) tuples; blank lines skipped."""
    if isinstance(lines, str):
        lines = textio.split_lines(lines)
    out = []
    for r in lines:
        r = tuple(r.split()) if isinstance(r, str) else tuple(r)
        if r and r[0]:
            out.append(r)
    return out


def alive_of(procs):
    """The rows whose PID is still the same process."""
    return [r for r in rows(procs) if len(r) >= 2 and same_proc(r[0], r[1])]


def signal_procs(state, sig_name, procs, run, brief, protect=None):
    """sig_name (TERM | KILL) to each row, each re-verified just before its signal; every one audited."""
    sig = SIGNALS[sig_name]
    protect = ancestors() if protect is None else protect
    for r in rows(procs):
        pid, start = r[0], (r[1] if len(r) > 1 else "")
        n = _pid(pid)
        if n is not None and n in protect:
            res = "skipped: this command or one above it"
        elif n is None or n <= 1 or not same_proc(pid, start):
            res = "skipped: no longer that process"
        else:
            try:
                os.kill(n, sig)
                res = "%s sent" % sig_name
            except OSError:
                res = "%s failed" % sig_name
        logs.audit(state, "signal", run, brief, "pid=%s procstart=%s" % (pid, start), res)


def reap_left(state, alive_procs, run, brief, protect=None, timeout=10, sleep_fn=time.sleep):
    """Stop agent processes that should have gone: TERM, up to timeout s, then KILL, each
    re-checked just before its signal. [(pid, what happened)] for each row, in order."""
    procs = rows(alive_procs)
    protect = ancestors() if protect is None else protect
    signal_procs(state, "TERM", procs, run, brief, protect)
    i = 0
    while i < timeout and alive_of(procs):
        sleep_fn(1)
        i += 1
    hard = alive_of(procs)
    if hard:
        signal_procs(state, "KILL", hard, run, brief, protect)
        sleep_fn(1)
    hard_pids = {r[0] for r in hard}
    out = []
    for r in procs:
        try:
            alive = len(r) >= 2 and same_proc(r[0], r[1], strict=True)
        except Unknown as e:
            out.append((r[0], "unknown, may still run (%s)" % e))
            continue
        if alive:
            out.append((r[0], "still running after KILL" if r[0] in hard_pids else "still running"))
        elif r[0] in hard_pids:
            out.append((r[0], "stopped (KILL)"))
        else:
            out.append((r[0], "stopped (TERM)"))
    return out
