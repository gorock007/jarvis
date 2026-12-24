"""The machine under the workers: a load warning and leftover selftest tmux servers.

  status_lines       jarvis status's footer: the load line, the leftover tmux servers line
  watch_events       the watcher's (key, kind, text) for watch_once: once per load episode,
                     once per set of leftover servers
  cmd_machine        _core machine status | tmux [--stop] (jarvis leftovers --selftest-tmux)

Load: the 5-minute average over cpu_count() x JARVIS_LOAD_WARN (0 = off) is an episode,
recorded in handoffs/.jarvis/machine-load (its start) until load drops back under. The line
names each selftest root of this checkout (eval/selftest*.sh, eval/*test.sh, eval/*_test.py
run by an interpreter, its cwd or argv here, no selftest above it) and the worker it ties to:
an ancestor that is a Claude process of this checkout (claude_here's session records, matched
by PID and start time), a headless supervisor's --run, or a worker's scratch folder on an
ancestor's command line (owned_procs's mark), then the session's run as runs.py's agent_procs
finds it.

Leftover tmux servers: `tmux -L jarvis-selftest-*` servers up over 60 minutes. One is stopped
only with `tmux -L <sock> kill-server`, and only when its name, its age, an empty client list
and plain-shell panes all say nobody uses it; anything else is listed with the reason.

Each pass makes at most one ps call, one lsof call (macOS, only for a relative selftest
while the load line is up) and one tmux call per socket, each under a timeout. Never run
from a worker's hooks."""
import contextlib
import hashlib
import os
import re
import subprocess
import time

from jarvis_core import Die, fsutil, procs, runs, textio

AGE_MIN = 60                         # a selftest tmux server younger than this may be a live run's
PS_TIMEOUT, TMUX_TIMEOUT, LSOF_TIMEOUT = 5, 3, 3
TMUX_SCAN_SEC = 600                  # the watcher looks for leftover servers at most this often
PREFIX = "jarvis-selftest-"
SHELLS = ("sh", "bash", "zsh", "fish")
STOP_CMD = "handoffs/bin/jarvis leftovers --selftest-tmux --stop"
EPISODE = "machine-load"             # under handoffs/.jarvis/: the running episode's start (epoch ns)

_DIGITS = re.compile(r"[0-9]+")
_ETIME = re.compile(r"(?:(?:([0-9]+)-)?([0-9]+):)?([0-9]+):([0-9]+)")
_SCRIPT = re.compile(r"(^|/)eval/(selftest[^/]*\.sh|[^/]*test\.sh|[^/]*_test\.py)$")
_INTERP = re.compile(r"^(ba|z|da|k)?sh$|^fish$|^python[0-9.]*$", re.I)
_SOCK = re.compile(r"%s[A-Za-z0-9._-]+" % PREFIX)
_TMUX_TITLE = re.compile(r"^tmux: server \((?:.*/)?(%s[A-Za-z0-9._-]+)\)$" % PREFIX)
_SUPERVISE = re.compile(r"jarvis-headless\.py supervise .*--run[ =](hl-[0-9a-f]{16})( |$)")
_SID = r"([0-9a-f-]{36})/"

_last_tmux_scan = [0.0]  # the watcher process's last look for leftover servers


def loadavg():
    """The 5-minute load average; None where the OS has none."""
    try:
        return os.getloadavg()[1]
    except (OSError, AttributeError):
        return None


def cpu_count():
    return os.cpu_count() or 1


def etime_sec(s):
    """ps's etime ([[dd-]hh:]mm:ss) as seconds; None when it isn't one."""
    m = _ETIME.fullmatch(s or "")
    if not m:
        return None
    d, h, mi, se = (int(x) if x else 0 for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + se


def dur(sec):
    """lib/core.sh's dur: 2d03h, 5h10m, 7m."""
    sec = max(int(sec), 0)
    if sec >= 86400:
        return "%dd%02dh" % (sec // 86400, sec % 86400 // 3600)
    if sec >= 3600:
        return "%dh%02dm" % (sec // 3600, sec % 3600 // 60)
    return "%dm" % (sec // 60)


def _num(v):
    return ("%.2f" % v).rstrip("0").rstrip(".") if v != int(v) else "%d.0" % v


# ---------------------------------------------------------------- the one ps call

class Proc:
    __slots__ = ("pid", "ppid", "uid", "age", "start", "cmd")

    def __init__(self, pid, ppid, uid, age, start, cmd):
        self.pid, self.ppid, self.uid, self.age, self.start, self.cmd = pid, ppid, uid, age, start, cmd


def ps_table():
    """{pid: Proc} for every live (non-zombie) process, from one ps call (UTC start times, as
    procs.claude_here compares them); {} when ps fails or overruns its timeout."""
    try:
        raw = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,uid=,stat=,etime=,lstart=,command="],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                             env=procs.ps_env(), timeout=PS_TIMEOUT).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    for line in textio.split_lines(textio.decode(raw)):
        f = line.split(None, 10)
        if len(f) < 11 or not (_DIGITS.fullmatch(f[0]) and _DIGITS.fullmatch(f[1]) and _DIGITS.fullmatch(f[2])):
            continue
        if f[3].startswith("Z"):
            continue
        age = etime_sec(f[4])
        out[int(f[0])] = Proc(int(f[0]), int(f[1]), int(f[2]), age if age is not None else 0,
                              "_".join(f[5:10]), f[10].rstrip())
    return out


def _chain(table, pid):
    """The processes above pid, nearest first, up to but not including 1."""
    seen, p = [], table.get(pid)
    while p is not None and p.ppid > 1 and p.ppid not in seen:
        seen.append(p.ppid)
        p = table.get(p.ppid)
    return seen


# ---------------------------------------------------------------- selftest roots and their workers

def selftest_script(cmd):
    """The selftest script a command line runs (the command itself, or an interpreter's first
    non-flag argument), else "". A wrapper naming one further along (perl, a lock) isn't one."""
    w = cmd.split()
    if not w:
        return ""
    if _SCRIPT.search(w[0]):
        return w[0]
    if not _INTERP.match(os.path.basename(w[0])):
        return ""
    for a in w[1:]:
        if a.startswith("-"):
            continue
        return a if _SCRIPT.search(a) else ""
    return ""


def _homes(ctx):
    """(dev, ino) of this checkout and its workers' live worktrees."""
    out = set()
    for d in [ctx.root, ctx.rootp] + procs.live_worktrees(ctx):
        with contextlib.suppress(OSError):
            st = os.stat(d)
            out.add((st.st_dev, st.st_ino))
    return out


def _in_homes(path, homes):
    """An existing eval/<script> path whose checkout (two levels up) is one of homes."""
    try:
        st = os.stat(os.path.dirname(os.path.dirname(os.path.abspath(path))) or "/")
    except OSError:
        return False
    return os.path.isfile(path) and (st.st_dev, st.st_ino) in homes


def cwds(pids):
    """{pid: cwd} as far as it can be read: /proc (Linux), else one lsof call (macOS)."""
    out, rest = {}, []
    for pid in pids:
        try:
            out[pid] = os.readlink("/proc/%d/cwd" % pid)
        except OSError:
            rest.append(pid)
    if not rest:
        return out
    try:
        raw = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fn", "-p", ",".join(str(p) for p in rest)],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                             timeout=LSOF_TIMEOUT).stdout
    except (OSError, subprocess.SubprocessError):
        return out
    pid = None
    for line in textio.split_lines(textio.decode(raw)):
        if line.startswith("p") and _DIGITS.fullmatch(line[1:]):
            pid = int(line[1:])
        elif line.startswith("n") and pid in rest:
            out.setdefault(pid, line[1:])
    return out


def selftest_roots(ctx, table):
    """[(Proc, script)] for each selftest of this checkout (or a worker's worktree) with no selftest above it."""
    uid = os.getuid()
    found = {p.pid: s for p in table.values() if p.uid == uid for s in [selftest_script(p.cmd)] if s}
    roots = [(table[pid], s) for pid, s in found.items() if not any(a in found for a in _chain(table, pid))]
    homes = _homes(ctx)
    rel = [p.pid for p, s in roots if not s.startswith("/")]
    where = cwds(rel) if rel else {}
    out = []
    for p, s in sorted(roots, key=lambda r: r[0].pid):
        if not s.startswith("/"):
            if p.pid not in where:
                continue
            s = os.path.join(where[p.pid], s)
        if _in_homes(s, homes):
            out.append((p, s))
    return out


def _claude_pids(ctx, table):
    """{pid: session} for this checkout's Claude processes: procs.claude_here's matching, on table."""
    uid, here, out = os.getuid(), None, {}
    for pid, sid, cwd, start, _status in procs._session_records(ctx):
        if cwd not in (ctx.root, ctx.rootp):
            here = set(procs.live_worktrees(ctx)) if here is None else here
            if cwd not in here:
                continue
        p = table.get(int(pid)) if _DIGITS.fullmatch(pid) else None
        if p is None or p.uid != uid:
            continue
        start = " ".join(start.split())
        if start:
            if start.replace(" ", "_") != p.start:
                continue
        elif not procs._CLAUDE.search(p.cmd):
            continue
        out[p.pid] = sid
    return out


def _projs(ctx):
    return [re.sub(r"[^A-Za-z0-9]", "-", d) for d in [ctx.root] + procs.live_worktrees(ctx)]


def _run_of_session(ctx, sid, start):
    """The run a Claude session belongs to (runs.agent_procs's rule), or ""."""
    st = runs.store(ctx)
    for r in runs._sessions_naming(ctx, sid):
        if st.get(r, "brief"):
            return r
    brief = runs.brief_of_session(ctx, sid)
    return runs.run_by_start(ctx, brief, start) if brief else ""


def who(ctx, table, proc, claude=None):
    """Whose a selftest is: 'worker <brief> (run <id>)', 'not a worker's (session <id>)', or ''."""
    claude = _claude_pids(ctx, table) if claude is None else claude
    uid = str(os.getuid())
    scratch = re.compile(r"/claude-%s/(?:%s)/%s" % (uid, "|".join(re.escape(p) for p in _projs(ctx)), _SID))
    sid = start = ""
    for pid in [proc.pid] + _chain(table, proc.pid):
        p = table.get(pid)
        if p is None:
            continue
        m = _SUPERVISE.search(p.cmd)
        if m and runs.store(ctx).get(m.group(1), "brief"):
            return _worker(ctx, m.group(1))
        if pid in claude:
            sid, start = claude[pid], p.start
            break
        m = scratch.search(p.cmd)
        if m:
            sid, start = m.group(1), proc.start
            break
    if not sid:
        return ""
    r = _run_of_session(ctx, sid, start)
    return _worker(ctx, r) if r else "not a worker's (session %s)" % sid[:8]


def _worker(ctx, run):
    b = runs.store(ctx).get(run, "brief")
    return "worker %s (run %s)" % (os.path.basename(b)[:-3] if b.endswith(".md") else b or "?", runs.short(run))


# ---------------------------------------------------------------- load

def load_warn(ctx):
    """JARVIS_LOAD_WARN as a float (0 = off); raises ValueError when it isn't a number >= 0."""
    v = ctx.config.raw("JARVIS_LOAD_WARN", "1.0")
    f = float(v)
    if not f >= 0 or f != f or f == float("inf"):
        raise ValueError(v)
    return f


def load_over(ctx, load=None, cpus=None):
    """(load, cpus, threshold) when the 5-minute load is over cpus x JARVIS_LOAD_WARN, else None."""
    warn = load_warn(ctx)
    if warn == 0:
        return None
    load = loadavg() if load is None else load
    cpus = cpu_count() if cpus is None else cpus
    if load is None or load <= cpus * warn:
        return None
    return load, cpus, cpus * warn


def load_text(ctx, over, table):
    """The load line (no ';': a watcher event's text ends at one)."""
    load, cpus, limit = over
    head = "machine load %.1f (5-min average) on %d cores, over %s (JARVIS_LOAD_WARN=%s)" % (
        load, cpus, _num(limit), ctx.config.raw("JARVIS_LOAD_WARN", "1.0"))
    roots = selftest_roots(ctx, table)
    if not roots:
        return head + " · no selftest of this checkout running"
    claude = _claude_pids(ctx, table)
    items = []
    for p, s in roots:
        w = who(ctx, table, p, claude)
        items.append("pid %d %s up %s%s" % (p.pid, os.path.relpath(s, os.path.dirname(os.path.dirname(s))),
                                           dur(p.age), " by " + w if w else ""))
    return head + " · selftests here: " + ", ".join(items)


def _episode_path(ctx):
    return os.path.join(ctx.state, EPISODE)


def load_episode(ctx, over):
    """The running episode's start (epoch, as text), begun now if none is recorded; with over None
    the record goes, so the next rise is a new episode."""
    path = _episode_path(ctx)
    if over is None:
        with contextlib.suppress(OSError):
            os.unlink(path)
        return ""
    try:
        t = textio.read_text(path).strip()
    except OSError:
        t = ""
    if not _DIGITS.fullmatch(t):
        t = str(time.time_ns())  # unique per episode, even two in one second
        os.makedirs(ctx.state, exist_ok=True)
        fsutil.atomic_replace(path, t + "\n")
    return t


# ---------------------------------------------------------------- selftest tmux servers

def tmux_socket(cmd):
    """The jarvis-selftest-* socket a tmux process serves or talks to, else ""."""
    m = _TMUX_TITLE.match(cmd)
    if m:
        return m.group(1)
    w = cmd.split()
    if not w or os.path.basename(w[0]) != "tmux":
        return ""
    for i, a in enumerate(w[1:], 1):
        s = w[i + 1] if a == "-L" and i + 1 < len(w) else a[2:] if a.startswith("-L") else ""
        if s:
            return s if _SOCK.fullmatch(s) else ""
        if not a.startswith("-"):
            break  # the tmux command: -L comes before it
    return ""


def tmux_servers(table):
    """[(socket, Proc)] for each jarvis-selftest-* socket of ours: its oldest process (the server)."""
    uid, best = os.getuid(), {}
    for p in table.values():
        if p.uid != uid:
            continue
        s = tmux_socket(p.cmd)
        if s and (s not in best or p.age > best[s].age):
            best[s] = p
    return sorted(best.items())


def leftover_servers(table):
    return [(s, p) for s, p in tmux_servers(table) if p.age >= AGE_MIN * 60]


def tmux_text(left):
    items = ", ".join("%s (pid %d, up %s)" % (s, p.pid, dur(p.age)) for s, p in left)
    return "%d selftest tmux server%s up over %d min: %s · stop: %s" % (
        len(left), "" if len(left) == 1 else "s", AGE_MIN, items, STOP_CMD)


def tmux_check(sock):
    """Why the server on sock must be left alone, or "" when nobody uses it: one tmux call, its
    client list then every pane's current command."""
    if not _SOCK.fullmatch(sock):
        return "not a %s* socket" % PREFIX
    try:
        p = subprocess.run(["tmux", "-L", sock, "list-clients", "-F", "client #{client_name}", ";",
                            "list-panes", "-a", "-F", "pane #{pane_current_command}"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           timeout=TMUX_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "tmux didn't answer within %ds" % TMUX_TIMEOUT
    except OSError:
        return "no tmux to ask"
    if p.returncode != 0:
        return "tmux can't reach it (exit %d)" % p.returncode
    lines = textio.split_lines(textio.decode(p.stdout))
    clients = [ln[7:] for ln in lines if ln.startswith("client ")]
    if clients:
        return "%d client%s attached" % (len(clients), "" if len(clients) == 1 else "s")
    panes = [ln[5:] for ln in lines if ln.startswith("pane ")]
    busy = sorted(set(c for c in panes if os.path.basename(c.lstrip("-")) not in SHELLS))
    if busy:
        return "a pane runs %s" % ", ".join(busy)
    return ""


def tmux_stop(sock):
    try:
        return subprocess.run(["tmux", "-L", sock, "kill-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, timeout=TMUX_TIMEOUT).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# ---------------------------------------------------------------- status and the watcher

def status_lines(ctx, load=None, cpus=None, table=None):
    """jarvis status's lines: the load warning, the leftover selftest tmux servers."""
    out = []
    try:
        over = load_over(ctx, load, cpus)
    except ValueError:
        out.append("JARVIS_LOAD_WARN=%s: give a number, 0 = no load warning" % ctx.config.raw("JARVIS_LOAD_WARN"))
        over = None
    table = ps_table() if table is None else table
    if over:
        out.append(load_text(ctx, over, table))
    left = leftover_servers(table)
    if left:
        out.append(tmux_text(left))
    return out


def _digest(items):
    return hashlib.sha1(",".join(items).encode()).hexdigest()[:12]


def watch_events(ctx, seen, load=None, cpus=None, now=None, table=None):
    """(key, kind, text) for the watcher's watch_once: the load once per episode (ps only when
    its key is new), the leftover servers once per set (looked for every TMUX_SCAN_SEC)."""
    out = []
    try:
        over = load_over(ctx, load, cpus)
    except ValueError:
        over = None
    try:
        episode = load_episode(ctx, over)  # under the threshold, this ends the episode
        key = "machine-load:%s" % episode if over else ""
    except OSError:
        key = ""
    now = time.time() if now is None else now
    scan = now - _last_tmux_scan[0] >= TMUX_SCAN_SEC
    if (key and not seen(key)) or scan:
        table = ps_table() if table is None else table
    if key and not seen(key):
        out.append((key, "load", load_text(ctx, over, table).replace(";", ",")))
    if scan:
        _last_tmux_scan[0] = now
        left = leftover_servers(table)
        if left:
            k = "selftest-tmux:" + _digest("%s@%d" % (s, p.pid) for s, p in left)
            if not seen(k):
                out.append((k, "tmux", tmux_text(left).replace(";", ",")))
    return out


def cmd_machine(ctx, args):
    """_core machine status | tmux [--stop]."""
    if args == ["status"]:
        for line in status_lines(ctx):
            print(line)
        return 0
    if args and args[0] == "tmux" and args[1:] in ([], ["--stop"]):
        return _cmd_tmux(args[1:] == ["--stop"])
    raise Die("usage: jarvis _core machine status | tmux [--stop]", 2)


def _cmd_tmux(stop):
    servers = tmux_servers(ps_table())
    if not servers:
        print("no %s* tmux servers running" % PREFIX)
        return 0
    print("selftest tmux servers (%s*):" % PREFIX)
    can = 0
    for s, p in servers:
        head = "  %s · pid %d · up %s" % (s, p.pid, dur(p.age))
        why = "younger than %d min" % AGE_MIN if p.age < AGE_MIN * 60 else tmux_check(s)
        if why:
            print("%s · left alone: %s" % (head, why))
        elif not stop:
            can += 1
            print("%s · idle: no clients, only shells" % head)
        elif tmux_stop(s):
            print("%s · stopped (tmux -L %s kill-server)" % (head, s))
        else:
            print("%s · left alone: kill-server failed" % head)
    if can:
        print("  to stop the idle one%s: %s" % ("" if can == 1 else "s", STOP_CMD))
    return 0
