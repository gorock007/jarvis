"""lib/watch.sh's primitives, read and written as bash does, for the watcher (watch_tick and
cmd_watch build on them):

  handoff_since / handoff_checks_pending   has the brief's worker handed off since a time?
  watch_event                              a worker's last hook event of its own run
  pending_* / watch_pending_ack            the batch held before waking Jarvis (watch.pending)
  watch_running / watch_pid_line           is a watcher alive for this checkout?
  pkg_stamps                               the core's files, so a watcher sees an upgrade

The formats are frozen: an old bash watcher can run beside these during an upgrade."""
import contextlib
import fnmatch
import json
import os
import re
import secrets
import string
import sys

from jarvis_core import Die, cksum, fsutil, handoff, logs, procs, records, textio
from jarvis_core.locks import MkdirLock

NON_HANDOFFS = ("OPEN.md", "OPEN.*.md", "OPEN-*.md", "TEMPLATE.md", "JARVIS.md", "LESSONS.md", "NOTES.md")
EVENT_AGENTS = ("claude", "codex", "opencode", "agy")
EVENT_KINDS = ("working", "stop", "permission", "waiting", "ended")

_SP = "[ \t\n\v\f\r]"  # [[:space:]]
_INT = re.compile(r"[ \t\n\v\f\r]*[-+]?[0-9]+[ \t\n\v\f\r]*")  # what test's -ge takes
_CHECKS = re.compile("^## Checks run%s*$" % _SP)
_PLACEHOLDER = re.compile(r"results pending|full_brew2|check_pending|checks pending")
_LONE = re.compile(r"^(pending|tbd|todo|running\.\.\.|in progress(\.\.\.)?)$")
_BULLET = re.compile("^%s*([-*+]%s*)?" % (_SP, _SP))
_TRAIL = re.compile("%s*$" % _SP)
_BRIEF_LEAD = re.compile(r"^[^A-Za-z0-9_/]*")
_NAME_CHAR = re.compile(r"[A-Za-z0-9_.-]")
_EVENT = re.compile(r'^[{]"t":([0-9]+),"kind":"([a-z]+)","run":"([^"]*)"')
_DIGITS = re.compile(r"[0-9]+")


def is_handoff_name(name):
    """Not one of handoffs/'s own notes (OPEN*.md, TEMPLATE, JARVIS, LESSONS, NOTES)."""
    return not any(fnmatch.fnmatchcase(name, p) for p in NON_HANDOFFS)


def fastpath_on(ctx, word):
    """case " $JARVIS_FASTPATH " in *" $1 "*)"""
    return (" %s " % word) in (" %s " % ctx.config.raw("JARVIS_FASTPATH", ""))


def _int(v):
    v = str(v)
    return int(v) if _INT.fullmatch(v) else None


def _mtime(path):
    try:
        return int(os.stat(path).st_mtime)
    except OSError:
        return 0


def handoff_checks_pending(path):
    """A handoff whose ## Checks run still holds a placeholder (RESULTS PENDING, a lone TBD,
    an empty body): its worker wrote it before its checks finished. No such heading: False."""
    try:
        lines = textio.read_lines(path)
    except OSError:
        return False
    on = found = p = body = False
    for line in lines:
        if line.startswith("## "):
            if on:
                break
            if _CHECKS.match(line):
                on = found = True
            continue
        if not on:
            continue
        low = line.lower()
        if _PLACEHOLDER.search(low):
            p = True
        t = _TRAIL.sub("", _BULLET.sub("", low, count=1), count=1)
        if _LONE.match(t):
            p = True
        if t:
            body = True
    return found and (p or not body)


def _names_brief(b, want):
    return b == want or (b.startswith(want) and len(b) > len(want) and not _NAME_CHAR.match(b[len(want)]))


def handoff_since(ctx, brief, epoch):
    """A handoff for the brief in handoffs/, written (or rewritten) at or after epoch. Its
    brief: line names the brief as merge finds it (./, quotes or a note around it, never
    x.md.old for x.md; an absolute path when it is this checkout's); a done one still
    waiting on its checks isn't the handoff yet."""
    if not brief:
        return False
    rel = brief[2:] if brief.startswith("./") else brief
    absolute = (ctx.root + "/" + rel, ctx.rootp + "/" + rel)
    t = _int(epoch)
    try:
        names = sorted(os.listdir(ctx.handoffs))
    except OSError:
        return False
    for name in names:
        ho = os.path.join(ctx.handoffs, name)
        if not name.endswith(".md") or name.startswith(".") or not os.path.isfile(ho) or not is_handoff_name(name):
            continue
        b = _BRIEF_LEAD.sub("", handoff.field("brief", ho), count=1)
        if not any(_names_brief(b, a) for a in absolute) and not _names_brief(b.lstrip("/"), rel):
            continue
        st = handoff.field("status", ho)
        if (st == "done" or st.startswith("done ")) and handoff_checks_pending(ho):
            continue
        if t is not None and _mtime(ho) >= t:
            return True
    return False


def _brief_slug(brief):
    """basename "${brief:-@}" .md"""
    name = (brief or "@").rstrip("/")
    name = os.path.basename(name) if name else "/"
    return name[:-3] if name.endswith(".md") and name != ".md" else name


def watch_event(ctx, run, generation=""):
    """The run's last hook event since it was spawned: (t, kind, turn, line), each as bash
    printed it (turn: its last working event, else the spawn; line: the event's line number),
    or None. Only its own run's lines count, and with generation only that headless
    invocation's, so a respawn or a resume starts clean."""
    rs = records.RecordStore(ctx.state)
    if rs.get(run, "agent") not in EVENT_AGENTS:
        return None
    brief = rs.get(run, "brief")
    f = os.path.join(ctx.state, "events", _brief_slug(brief) + ".jsonl")
    if not brief or not os.path.isfile(f):
        return None
    sp = rs.get(run, "spawned")
    sp = int(sp) if _DIGITS.fullmatch(sp) else 0
    try:
        lines = textio.read_lines(f)
    except OSError:
        return None
    gen = ',"generation":"%s"' % generation
    last = turn = None
    for n, line in enumerate(lines, 1):
        m = _EVENT.match(line)
        if not m:
            continue
        t, k, r = m.groups()
        if r != run or int(t) < sp or k not in EVENT_KINDS:
            continue
        if generation and gen not in line:
            continue
        if k == "working":
            turn = t
        last = (t, k, n)
    if last is None:
        return None
    return (last[0], last[1], turn if turn else str(sp), str(last[2]))


# The batch the watcher holds before waking Jarvis: "opened: <epoch>" (when its first
# event arrived), "kinds: ...", "events: ...", "nojarvis: 1" once that's logged and, for an
# external Jarvis, "told: <token>". A tick's merge and `watch --ack` share watch.pending.lock.
def pending_path(state):
    return os.path.join(state, "watch.pending")


def pending_get(state, key):
    """The first "key: " line's value; "" when there is no batch or no such line."""
    f = pending_path(state)
    if not os.path.isfile(f):
        return ""
    try:
        v = records.value_of(textio.read_lines(f), key)
    except OSError:
        return ""
    return "" if v is None else v


def pending_put(state, opened, kinds, events, nojarvis="", told=""):
    """The whole batch, written to a 0600 temp file beside it and renamed over it; newlines in
    events become spaces. False when it couldn't be written."""
    text = "opened: %s\nkinds: %s\nevents: %s\nnojarvis: %s\ntold: %s\n" % (
        opened, kinds, events.replace("\n", " "), nojarvis, told or "")
    alnum = string.ascii_letters + string.digits
    tmp = os.path.join(state, ".pending." + "".join(secrets.choice(alnum) for _ in range(6)))
    try:
        os.makedirs(state, exist_ok=True)
        fsutil.atomic_replace(pending_path(state), text, 0o600, tmp=tmp)
    except OSError:
        return False
    return True


def pending_token(state):
    """The batch as it stands: its revision, which `watch --ack` must name (cksum of "opened|events")."""
    return str(cksum.crc("%s|%s" % (pending_get(state, "opened"), pending_get(state, "events"))))


def pending_lock(state):
    """watch.pending.lock, as pending_lock: 50 tries 0.1 s apart, then taken over once 30 s old."""
    return MkdirLock.pending(state)


def watch_pending_ack(ctx, tok):
    """watch --ack <token>: clears exactly the batch jarvis status showed, never a newer one."""
    if not tok:
        raise Die("usage: jarvis watch --ack <token> (jarvis status shows it beside the alerts)")
    lock = pending_lock(ctx.state)
    try:
        held = lock.acquire()
    except OSError:
        held = False
    if not held:
        raise Die("can't lock handoffs/.jarvis/watch.pending.lock: try again")
    try:
        if not os.path.isfile(pending_path(ctx.state)):
            print("no alerts waiting")
            return 0
        if pending_token(ctx.state) != tok:
            raise Die("stale ack: alerts arrived after the ones you saw (kept, all of them): run jarvis status again")
        kinds = pending_get(ctx.state, "kinds")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(pending_path(ctx.state))
    finally:
        lock.release()
    logs.watch_log(ctx.state, "acked", kinds)
    print("acknowledged the alerts (%s)" % tok)
    sys.stdout.flush()
    return 0


def _json_text(v):
    """jq -r '.x // empty'"""
    if v is None or v is False:
        return ""
    return v if isinstance(v, str) else json.dumps(v)


def read_watch_pid(state):
    """watch.pid as (pid, lstart): "<pid> <lstart>" since the Python watcher, a bare "<pid>"
    (lstart "") from a bash one; None when it's missing or empty."""
    try:
        text = textio.read_text(os.path.join(state, "watch.pid")).rstrip("\n")
    except OSError:
        return None
    f = text.split(" ", 1)
    if not f[0]:
        return None
    return (f[0], f[1] if len(f) > 1 else "")


def watch_pid_line(pid=None):
    """What a watcher writes to watch.pid: its PID and start time (after exec, the same process's)."""
    pid = os.getpid() if pid is None else pid
    return "%d %s" % (pid, procs.lstart_of(pid))


def watch_running(ctx):
    """The PID of a live `jarvis watch` loop for this checkout, else None: a headless
    watch --start's job by PID and start time (watch.owner.json), else watch.pid's process
    by its start time, or for a bare PID (a bash watcher from before an upgrade) by its command."""
    try:
        owner = json.loads(textio.read_text(os.path.join(ctx.state, "watch.owner.json")))
    except (OSError, ValueError):
        owner = None
    if isinstance(owner, dict):
        p = _json_text(owner.get("pid"))
        if p and procs._pid(p) is not None and procs.same_proc(p, _json_text(owner.get("start"))):
            return int(p)
    w = read_watch_pid(ctx.state)
    if w is None or procs._pid(w[0]) is None:
        return None
    pid, start = w
    if start:
        return int(pid) if procs.same_proc(pid, start) else None
    if any("jarvis watch" in line for line in procs._ps(["-p", pid, "-o", "command="])):
        return int(pid)
    return None


def pkg_stamps(pkg_dir=None):
    """{relpath: (mtime_ns, size, inode)} of the core's .py files: a watcher that sees them
    change between ticks re-execs itself rather than run mixed versions (the inode catches an
    upgrade that copied with the old mtimes)."""
    pkg_dir = pkg_dir or os.path.dirname(os.path.abspath(__file__))
    out = {}
    for d, dirs, files in os.walk(pkg_dir):
        dirs[:] = sorted(x for x in dirs if x != "__pycache__")
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            p = os.path.join(d, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            out[os.path.relpath(p, pkg_dir)] = (st.st_mtime_ns, st.st_size, st.st_ino)
    return out
