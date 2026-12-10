"""The managed lead's supervisor: one process in the lead's own terminal that runs the lead
CLI (agy or Claude) as a child in a PTY and a session of its own, forwards the terminal to
it, and replaces it in place when a handover in lead-owner.json says so. It acts on the
state lead_state.py keeps; it never decides a handover (lead_quota.py and the watcher do).

  child           exec'd by absolute path from a launch script, cwd the checkout, in a new
                  session; its PID and start time are recorded (lead-run/<boot>-<gen>.json)
                  before it may exec: a gate pipe holds it until the record is on disk
  terminal        raw mode while it runs, restored in finally; SIGWINCH copies the size to
                  the child's PTY; output the terminal can't take yet waits in a bounded
                  buffer, and past it the child waits (backpressure); a 256 KiB tail of
                  the output, sanitized when read, for `read`
  control socket  AF_UNIX, 0600 in a 0700 directory under JARVIS_HOME named by a hash of the
                  checkout and OPEN (short, whatever the checkout's path); one newline JSON
                  request per connection, at most 128 KiB, fixed actions only; same uid, the
                  supervisor's boot token and the current generation, or refused; request
                  ids deduplicated (the last DEDUPE)
  quiescence      INT, TERM, KILL to the child's own process group, STEP_SEC each, never to
                  anything else; the group and the child's descendants are checked against
                  the workers' recorded PIDs first (one there: nothing is signalled), and a
                  descendant that outlives the group leaves quiescence unproven
  replacement     preparing -> (ready, deadline or the source gone) target recheck ->
                  quiescing -> stop -> starting -> OPEN's session row -> launch script ->
                  launch_attempted -> spawn -> accept (or fail: never a second launch)
  recover         after a supervisor died: verify and stop its recorded children, refuse a
                  reused PID or a generation with no record, then end the transition failed

Lifetime: lead-supervisor.lock (flock) for as long as it runs. Its release alone never
proves the child gone: the records do. Python 3.9 stdlib."""
import collections
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import select
import signal
import socket
import stat
import struct
import sys
import termios
import time
import tty

from jarvis_core import Die, bridge, fsutil, lead_quota, lead_state, procs

TAIL_MAX = 256 * 1024          # the screen tail kept
MSG_MAX = 128 * 1024           # one request or reply line
READ_MAX = 64 * 1024           # the most one `read` returns
OUT_MAX = 1024 * 1024          # output waiting for the terminal before the child is made to wait
IN_MAX = 128 * 1024            # input queued for the child
STEP_SEC = 5.0                 # each of INT, TERM and KILL gets this long
JOB_SEC = 30.0                 # the prepare command's deadline
DEDUPE = 64                    # request ids remembered
CONN_SEC = 5.0                 # a client gets this long to send its request
TICK = 0.25                    # the state machine's period
SUN_PATH_MAX = 103             # macOS: sun_path is 104 bytes with its NUL (Linux 108)
RUN_DIR = "lead-run"
LOCK = "lead-supervisor.lock"
INFO = "supervisor.json"
ACTIONS = ("status", "prepare", "send", "read", "handover", "accept", "cancel", "stop")
OK, REFUSED, USAGE, BUSY = 0, 1, 2, 75
_ID = re.compile(r"[0-9a-f]{8,64}")
_REC = re.compile(r"([0-9a-f]{32})-([0-9]{1,9})\.json")
_CSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[P^_][^\x1b]*\x1b\\|\x1b[@-Z\\-_]|\x1b.")
_CTRL = re.compile(rb"[\x00-\x08\x0b-\x1f\x7f]")


class SupervisorError(Exception):
    """Can't run or act safely; code is the exit status (REFUSED or BUSY)."""

    def __init__(self, msg, code=REFUSED):
        Exception.__init__(self, msg)
        self.msg, self.code = msg, code


# ---------------------------------------------------------------- paths and records

def run_dir(state):
    return os.path.join(state, RUN_DIR)


def private_dir(path):
    """path as a 0700 directory of ours that is no symlink; SupervisorError otherwise."""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        st = os.lstat(path)
    except OSError as e:
        raise SupervisorError("%s: %s" % (path, e.strerror))
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise SupervisorError("%s is not a directory of this user" % path)
    if stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(path, 0o700)
    return path


def socket_path(jhome, checkout, open_):
    """$JARVIS_HOME/ls/<16 hex of sha256(checkout NUL open)>/s: short whatever the checkout's
    path. SupervisorError when even that is over the AF_UNIX limit (a long JARVIS_HOME)."""
    h = hashlib.sha256(("%s\0%s" % (os.path.realpath(checkout), os.path.realpath(open_))).encode("utf-8", "surrogateescape"))
    path = os.path.join(jhome, "ls", h.hexdigest()[:16], "s")
    if len(os.fsencode(path)) > SUN_PATH_MAX:
        raise SupervisorError("the control socket %s is %d bytes, over the %d AF_UNIX allows: set a shorter JARVIS_HOME"
                              % (path, len(os.fsencode(path)), SUN_PATH_MAX))
    return path


def record_path(state, boot, gen):
    return os.path.join(run_dir(state), "%s-%d.json" % (boot, gen))


def write_record(state, rec):
    private_dir(run_dir(state))
    lead_state.write_atomic(record_path(state, rec["boot_id"], rec["generation"]), lead_state.dumps(rec))


def records(state):
    """Every child record, oldest generation first; an unreadable one is skipped."""
    out = []
    try:
        names = os.listdir(run_dir(state))
    except OSError:
        return out
    for name in names:
        if not _REC.fullmatch(name):
            continue
        try:
            data = lead_state._read_capped(os.path.join(run_dir(state), name), 64 * 1024)
            rec = json.loads(data.decode("utf-8")) if data else None
        except (lead_state.StateError, ValueError, UnicodeDecodeError):
            continue
        if isinstance(rec, dict) and isinstance(rec.get("generation"), int):
            out.append(rec)
    out.sort(key=lambda r: (r["generation"], str(r.get("recorded_at"))))
    return out


def read_info(state):
    """lead-run/supervisor.json: {pid, start, boot_id, socket, terminal}; None when absent or unreadable."""
    try:
        data = lead_state._read_capped(os.path.join(run_dir(state), INFO), 64 * 1024)
        d = json.loads(data.decode("utf-8")) if data else None
    except (lead_state.StateError, ValueError, UnicodeDecodeError):
        return None
    return d if isinstance(d, dict) else None


class LifetimeLock:
    """flock(LOCK_EX|LOCK_NB) on lead-supervisor.lock for the supervisor's life (CLOEXEC: no
    child holds it). Releasing it proves nothing about the child; the records do."""

    def __init__(self, state):
        self.path = os.path.join(state, LOCK)
        self.fd = None

    def acquire(self):
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError as e:
            raise SupervisorError("%s: %s" % (self.path, e.strerror))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(fd)
            if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise SupervisorError("a lead supervisor already runs for this checkout (%s is held)" % self.path, BUSY)
            raise
        self.fd = fd
        return self

    def release(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


# ---------------------------------------------------------------- processes

def ps_table():
    """{pid: (ppid, pgid, uid, zombie, start)} for every process, start as procs' lstart (UTC, _)."""
    out = {}
    for line in procs._ps(["-A", "-o", "pid=,ppid=,pgid=,uid=,stat=,lstart="]):
        f = line.split()
        if len(f) < 10 or not all(x.isdigit() for x in f[:4]):
            continue
        out[int(f[0])] = (int(f[1]), int(f[2]), int(f[3]), f[4].startswith("Z"), "_".join(f[5:10]))
    return out


class Child:
    """A lead CLI: the supervisor's own (reaped here) or, in recover, a recorded orphan."""

    def __init__(self, pid, start, gen, master=None, own=True, rid=None, boot=None):
        self.pid, self.start, self.gen, self.master, self.own = pid, start, gen, master, own
        self.pgid = pid  # it called setsid(): its session and group are its PID
        self.rid, self.boot = rid, boot
        self.status = None

    @property
    def exited(self):
        self.poll()
        return self.status is not None

    def poll(self):
        if self.status is not None:
            return self.status
        if self.own:
            try:
                pid, st = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self.status = -1
                return self.status
            if pid:
                self.status = os.waitstatus_to_exitcode(st) if hasattr(os, "waitstatus_to_exitcode") else st
        elif not procs.same_proc(self.pid, self.start):
            self.status = -1
        return self.status


class SpawnError(Exception):
    pass


def spawn(script, cwd, env, on_forked, winsize=None):
    """Fork a child in a new session with a PTY as its terminal, held at a gate until
    on_forked(pid, start) has recorded it, then exec script. Returns (pid, start, master).
    SpawnError when it can't be recorded or the exec fails (the child is reaped)."""
    master, slave = os.openpty()
    gate_r, gate_w = os.pipe()
    err_r, err_w = os.pipe()
    if winsize:
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, winsize)
        except OSError:
            pass
    pid = os.fork()
    if pid == 0:  # the child: only async-signal-safe-ish work until exec
        try:
            os.close(master)
            os.close(gate_w)
            os.close(err_r)
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
            for fd in (0, 1, 2):
                os.dup2(slave, fd)
            for s in (signal.SIGPIPE, signal.SIGINT, signal.SIGHUP, signal.SIGTERM, signal.SIGWINCH,
                      signal.SIGCHLD, signal.SIGQUIT, signal.SIGTSTP):
                signal.signal(s, signal.SIG_DFL)
            keep = (gate_r, err_w)
            lo = 3
            for fd in sorted(keep):
                os.closerange(lo, fd)
                lo = fd + 1
            os.closerange(lo, 4096)
            if os.read(gate_r, 1) != b"g":
                os._exit(126)  # never recorded: never exec
            os.close(gate_r)
            os.chdir(cwd)
            os.execve(script, [script], env)
        except BaseException as e:  # noqa: B902 - the child must never return into the supervisor
            try:
                os.write(err_w, ("%s: %s" % (type(e).__name__, e)).encode("utf-8", "replace")[:500])
            finally:
                os._exit(127)
    os.close(slave)
    os.close(gate_r)
    os.close(err_w)
    try:
        start = ""
        for _ in range(50):
            start = procs.lstart_of(pid)
            if start:
                break
            time.sleep(0.02)
        if not start:
            raise SpawnError("no start time for pid %d" % pid)
        on_forked(pid, start)
    except BaseException:
        os.close(gate_w)  # EOF at the gate: it exits without exec
        os.close(err_r)
        os.close(master)
        _reap(pid)
        raise
    os.write(gate_w, b"g")
    os.close(gate_w)
    err = b""
    while True:  # EOF when exec closed err_w (CLOEXEC); text when it failed
        chunk = os.read(err_r, 512)
        if not chunk:
            break
        err += chunk
    os.close(err_r)
    if err:
        os.close(master)
        _reap(pid)
        raise SpawnError(err.decode("utf-8", "replace"))
    os.set_blocking(master, False)
    return pid, start, master


def _reap(pid, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if os.waitpid(pid, os.WNOHANG)[0]:
                return
        except ChildProcessError:
            return
        time.sleep(0.02)


class Quiesce:
    """Bring a child to a verified stop, one poll() at a time (the supervisor keeps serving
    its terminal and socket meanwhile). Before any signal: the child's process group and its
    descendants (pid + start) are checked against protected (the workers' PIDs) and the
    supervisor's own group and session; a hit signals nothing. Then INT, TERM, KILL to the
    child's own group, step seconds each. result: ("stopped", how) | ("isolation", why) |
    ("unproven", why), None while it runs."""
    SIGS = (("INT", signal.SIGINT), ("TERM", signal.SIGTERM), ("KILL", signal.SIGKILL))

    def __init__(self, child, protected, step=STEP_SEC, clock=time.monotonic, table=ps_table):
        self.child, self.step, self.clock, self.table = child, step, clock, table
        self.protected = set(protected)
        self.seen = {}  # pid -> start: group members and descendants ever seen
        self.stage, self.until, self.result = -1, 0.0, None
        self.alive = []
        if child.pgid in (os.getpgrp(), os.getsid(0)) or child.pgid <= 1:
            self.result = ("isolation", "the child's group %d is the supervisor's own" % child.pgid)
            return
        self._scan(self.table())
        self._isolated()

    def _scan(self, tab):
        if self.child.status is None and self.child.pid in tab and tab[self.child.pid][4] == self.child.start:
            self.seen.setdefault(self.child.pid, self.child.start)
        for pid, (ppid, pgid, uid, zombie, start) in tab.items():
            if zombie or uid != os.getuid():
                continue
            if pgid == self.child.pgid and pid != self.child.pid:
                self.seen.setdefault(pid, start)
        grew = True
        while grew:  # descendants by parent, even ones that left the group
            grew = False
            for pid, (ppid, pgid, uid, zombie, start) in tab.items():
                if not zombie and ppid in self.seen and pid not in self.seen and tab[ppid][4] == self.seen[ppid]:
                    self.seen[pid] = start
                    grew = True

    def _isolated(self):
        bad = sorted(p for p in self.seen if p in self.protected or p == os.getpid() or p in procs.ancestors())
        if bad:
            self.result = ("isolation", "pid %s is a worker or the supervisor and sits in the lead's process group or "
                           "under the lead: nothing signalled (a launch-isolation defect)" % " ".join(map(str, bad)))
        return self.result

    def poll(self):
        if self.result is not None:
            return self.result
        self.child.poll()
        tab = self.table()
        self._scan(tab)
        if self.stage >= 0 and self._isolated():
            return self.result
        self.alive = sorted(p for p, s in self.seen.items() if p in tab and tab[p][4] == s and not tab[p][3])
        if not self.alive and (self.child.status is not None or not self.child.own):
            how = "already gone" if self.stage < 0 else "after %s" % self.SIGS[self.stage][0]
            self.result = ("stopped", how)
        elif self.stage < 0 or self.clock() >= self.until:
            if self.stage == len(self.SIGS) - 1:
                left = " ".join(map(str, self.alive))
                self.result = ("unproven", "pid %s still running %g s after KILL" % (left, self.step))
            else:
                self.stage += 1
                self._signal(self.SIGS[self.stage][1])
                self.until = self.clock() + self.step
        return self.result

    def _signal(self, sig):
        g = self.child.pgid
        if g in (os.getpgrp(), os.getsid(0)) or g <= 1:
            return
        if self.child.own and self.child.status is None:
            pass  # our unreaped child: its PID (so its group id) can't be reused
        elif not any(self.table().get(p, (0, -1))[1] == g for p in self.seen):
            return  # the group is empty: nothing of ours left to signal there
        try:
            os.killpg(g, sig)
        except (ProcessLookupError, PermissionError):
            pass

    def wait(self, sleep=time.sleep):
        while self.poll() is None:
            sleep(0.05)
        return self.result


def protected_pids(ctx):
    """The PIDs of this checkout's running workers, from their run records (as close does);
    None when they can't be listed (the caller fails closed)."""
    try:
        from jarvis_core import runs
        st = runs.store(ctx)
        out = set()
        for r in runs._files(st.dir):
            f = st.path(r)
            if os.path.isfile(f) and "state: running" in _lines(f):
                for row in runs.agent_procs(ctx, r):
                    if row and str(row[0]).isdigit():
                        out.add(int(row[0]))
        return out
    except Exception:  # noqa: BLE001 - any failure here means unknown workers: fail closed
        return None


def _lines(path):
    try:
        with open(path, "rb") as f:
            return f.read(256 * 1024).decode("utf-8", "replace").split("\n")
    except OSError:
        return []


# ---------------------------------------------------------------- the screen tail

def sanitize(data):
    """Terminal output as plain text: escape sequences and control characters other than
    newline and tab dropped, CR LF as LF."""
    data = _CSI.sub(b"", data).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return _CTRL.sub(b"", data).decode("utf-8", "replace")


# ---------------------------------------------------------------- OPEN's session row

ROW = b"Jarvis session:"


def session_row(path):
    """The value of OPEN's first "Jarvis session:" line (after the label and its blanks), or None."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    for line in data.splitlines():
        if line.startswith(ROW):
            return line[len(ROW):].strip(b" \t").decode("utf-8", "surrogateescape")
    return None


def replace_session_row(state, open_path, expect, new, _between=None):
    """Compare-and-replace OPEN's first "Jarvis session:" line under lead-owner.lock: its value
    must still be expect, and the file must not change between the read and the write;
    every other byte stays as it was. Returns (old sha256, new sha256); lead_state.Conflict
    when the row or the file changed, Busy when the lock is held."""
    if "\n" in new or "\r" in new:
        raise lead_state.StateError("a session row is one line")
    with lead_state.OwnerLock(state):
        with open(open_path, "rb") as f:
            data = f.read()
        lines = data.splitlines(True)
        for i, line in enumerate(lines):
            if line.startswith(ROW):
                body = line.rstrip(b"\r\n")
                if body[len(ROW):].strip(b" \t").decode("utf-8", "surrogateescape") != expect:
                    raise lead_state.Conflict("OPEN's session row changed: %r, not %r" % (body.decode("utf-8", "replace"), expect))
                lines[i] = ROW + b" " + new.encode("utf-8", "surrogateescape") + line[len(body):]
                break
        else:
            raise lead_state.Conflict("OPEN has no Jarvis session row")
        out = b"".join(lines)
        if _between:
            _between()
        with open(open_path, "rb") as f:
            if f.read() != data:
                raise lead_state.Conflict("OPEN changed while its session row was replaced")
        fsutil.rewrite_in_place(open_path, out)
    return hashlib.sha256(data).hexdigest(), hashlib.sha256(out).hexdigest()


# ---------------------------------------------------------------- the control socket

def peer_uid(conn):
    """The connecting process's uid (LOCAL_PEERCRED on macOS, SO_PEERCRED on Linux); None when unknown."""
    try:
        if sys.platform == "darwin":
            raw = conn.getsockopt(0, 0x001, 76)  # SOL_LOCAL, LOCAL_PEERCRED: struct xucred
            return struct.unpack_from("=Ii", raw)[1]
        so = getattr(socket, "SO_PEERCRED", None)
        if so is not None:
            return struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, so, struct.calcsize("3i")))[1]
    except OSError:
        return None
    return None


def call(path, req, timeout=10.0):
    """One request to a supervisor; its reply as a dict. OSError when it can't be reached."""
    line = (json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(path)
        s.sendall(line)
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
            if len(buf) > MSG_MAX + 1:
                raise OSError(errno.EMSGSIZE, "reply over %d bytes" % MSG_MAX)
    finally:
        s.close()
    try:
        d = json.loads(buf.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise OSError(errno.EPROTO, "unreadable reply")
    if not isinstance(d, dict):
        raise OSError(errno.EPROTO, "unreadable reply")
    return d


class _Conn:
    def __init__(self, sock, deadline):
        self.sock, self.deadline, self.buf, self.oversize = sock, deadline, b"", False


# ---------------------------------------------------------------- the supervisor

def current_generation(doc):
    """The generation a caller must name: the active owner's, else the request's launch."""
    if doc["active"] is not None:
        return doc["active"]["generation"]
    req = doc["request"]
    if req and req["launch_generation"] is not None:
        return req["launch_generation"]
    return doc["last_generation"]


class Supervisor:
    """Run one managed lead in this terminal until its CLI exits or a stop. prepare_argv runs
    (as a bounded job in its own session) with "launch --generation N --agent A --model M
    --effort E --request ID|-" and prints {"script": "/abs/path"}, and with "check --request
    ID" and prints {"eligible": bool, "reason": str}, the target recheck before quiescence."""

    def __init__(self, state, checkout, open_, jhome, terminal, host, primary, prepare_argv, env=None,
                 stdin=0, stdout=1, step=STEP_SEC, ready_sec=90, protected=None, clock=time.time,
                 job_sec=JOB_SEC):
        self.state, self.checkout, self.open, self.jhome = state, checkout, open_, jhome
        self.terminal, self.host, self.primary = terminal, host, primary
        self.prepare_argv = list(prepare_argv)
        self.env = dict(os.environ if env is None else env)
        self.stdin, self.stdout, self.step, self.ready_sec = stdin, stdout, step, ready_sec
        self.protected = protected if protected is not None else (lambda: set())
        self.clock, self.job_sec = clock, job_sec
        self.boot = secrets.token_hex(16)
        self.lock = LifetimeLock(state)
        self.child = None
        self.children = []          # every child this supervisor started, for the finally
        self.sock = self.sock_path = None
        self.conns = []
        self.tail = bytearray()
        self.out = bytearray()      # for the terminal
        self.to_child = bytearray()  # user input and sends
        self.frozen = False
        self.tty_attrs = None
        self.fl = {}                 # the terminal descriptors' flags, restored in close
        self.job = self.job_done = None
        self.quiesce = self.quiesce_done = None
        self.checked = None          # the request whose target recheck passed
        self.expect_row = None
        self.pending_prepare = None  # (request id, text) waiting for the source's next stop
        self.accept_by = None
        self.dedupe = collections.OrderedDict()
        self.flags = set()
        self.wake_r = self.wake_w = None
        self.exit_code = None
        self.stopping = False
        self.notice_text = ""

    # -------------------------------------------------- start and stop

    def start(self):
        """Take the lifetime lock, check for orphans, claim or create the owner state, open the
        socket. Returns the generation to launch. SupervisorError when it may not run."""
        private_dir(self.state)
        self.lock.acquire()
        try:
            self.me = {"pid": os.getpid(), "start": procs.lstart_of(os.getpid()) or "unknown", "boot_id": self.boot}
            live = [r for r in records(self.state) if r.get("pid") and not r.get("ended_at")
                    and procs.same_proc(r["pid"], r.get("start"))]
            if live:
                raise SupervisorError("lead child pid %s of an earlier supervisor still runs: jarvis lead --recover"
                                      % " ".join(str(r["pid"]) for r in live))
            doc = lead_state.load(self.state)
            if doc is None:
                agent, model, effort = self.primary
                if agent not in lead_state.AGENTS:
                    raise SupervisorError("a managed lead runs agy or claude, not %s" % agent)
                for r in records(self.state):  # an earlier owner state's: all dead (checked above)
                    with_suppress(os.unlink, record_path(self.state, r["boot_id"], r["generation"]))
                self._reserve(1, None)
                lead_state.create(self.state, lead_state.initial(self.checkout, self.open, self.host, self.terminal,
                                                                 self.me, lead_state.owner_tuple(agent, model, effort, 1)))
                gen = 1
            else:
                sup = doc["supervisor"]
                if sup and procs.same_proc(sup["pid"], sup["start"]):
                    raise SupervisorError("supervisor pid %d still runs" % sup["pid"], BUSY)
                if doc["checkout"] != self.checkout:
                    raise SupervisorError("the owner state is for %s, not %s" % (doc["checkout"], self.checkout))
                miss = missing_records(doc, records(self.state))
                if miss:
                    raise SupervisorError("generation %s of the last supervisor has no child record: jarvis lead --recover"
                                          % " ".join(map(str, miss)))
                if doc["phase"] == "active":
                    gen = doc["last_generation"] + 1
                    self._reserve(gen, None)
                    self._update(lambda d: lead_state.claim(d, self.me, self.terminal), phase="active",
                                 revision=doc["revision"])
                elif doc["phase"] == "failed":
                    self._update(lambda d: lead_state.adopt(d, self.me, self.terminal), phase="failed",
                                 revision=doc["revision"])
                    gen = None
                else:
                    raise SupervisorError("phase %s with no supervisor: jarvis lead --recover" % doc["phase"])
            self._open_socket()
            self._write_info()
            return gen
        except BaseException:
            self.lock.release()
            raise

    def _write_info(self):
        info = {"pid": self.me["pid"], "start": self.me["start"], "boot_id": self.boot, "socket": self.sock_path,
                "terminal": self.terminal, "checkout": self.checkout}
        private_dir(run_dir(self.state))
        lead_state.write_atomic(os.path.join(run_dir(self.state), INFO), lead_state.dumps(info))

    def _open_socket(self):
        path = socket_path(self.jhome, self.checkout, self.open)
        private_dir(os.path.dirname(os.path.dirname(path)))
        private_dir(os.path.dirname(path))
        with_suppress(os.unlink, path)  # ours: the lifetime lock is held
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            s.bind(path)
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        s.listen(16)
        s.setblocking(False)
        self.sock, self.sock_path = s, path

    def close(self):
        """The finally: stop any child of ours still running, end an unfinished transition
        failed, restore the terminal, remove the socket, release the state and the lock."""
        left = False
        for c in self.children:
            if c.exited:
                continue
            prot = self.protected()
            res = Quiesce(c, prot, self.step).wait() if prot is not None else ("isolation", "workers unknown")
            if res[0] == "stopped":
                self._ended(c)
            else:
                left = True  # its record stays open: --recover finds it, the state keeps this supervisor
                self.notice("generation %d (pid %d) not stopped: %s; jarvis lead --recover" % (c.gen, c.pid, res[1]))
        try:
            doc = lead_state.load(self.state)
            if not left and doc and doc["supervisor"] and doc["supervisor"]["boot_id"] == self.boot:
                if doc["phase"] in ("preparing", "quiescing", "starting"):
                    self._update(lambda d: lead_state.interrupted(d, "the supervisor stopped mid-transition"))
                else:
                    self._update(lambda d: lead_state.release(d, self.boot))
        except (lead_state.StateError, lead_state.Conflict, lead_state.Busy):
            pass
        self._drain(0.5)
        for fd, fl in self.fl.items():
            with_suppress(fcntl.fcntl, fd, fcntl.F_SETFL, fl)
        self.fl = {}
        self._restore_tty()
        if self.sock is not None:
            self.sock.close()
            with_suppress(os.unlink, self.sock_path)
        for c in self.conns:
            c.sock.close()
        info = read_info(self.state)
        if info and info.get("boot_id") == self.boot:
            with_suppress(os.unlink, os.path.join(run_dir(self.state), INFO))
        for fd in (self.wake_r, self.wake_w):
            if fd is not None:
                with_suppress(os.close, fd)
        self.lock.release()

    # -------------------------------------------------- state helpers

    def _update(self, change, tries=40, **checks):
        for i in range(tries):
            try:
                return lead_state.update(self.state, change, **checks)
            except lead_state.Busy:
                if i == tries - 1:
                    raise
                time.sleep(0.05)

    def _reserve(self, gen, rid):
        """A generation's record exists before the state names it: a launched generation with
        no record is one recover can't vouch for."""
        write_record(self.state, {"boot_id": self.boot, "generation": gen, "request_id": rid, "pid": None,
                                  "start": None, "script": None, "recorded_at": self.clock(), "ended_at": None})

    def _ended(self, c):
        path = record_path(self.state, self.boot, c.gen)
        try:
            data = lead_state._read_capped(path, 64 * 1024)
            rec = json.loads(data.decode("utf-8"))
            rec["ended_at"] = self.clock()
            rec["exit"] = c.status
            lead_state.write_atomic(path, lead_state.dumps(rec))
        except (lead_state.StateError, ValueError, UnicodeDecodeError, OSError, AttributeError, TypeError):
            pass

    def notice(self, text):
        self.notice_text = text
        self._to_terminal(("\r\n[jarvis] %s\r\n" % text).encode("utf-8", "replace"))

    def _to_terminal(self, data):
        self.out += data
        if len(self.out) > 4 * OUT_MAX:  # notices only past this: drop the oldest
            del self.out[:len(self.out) - 4 * OUT_MAX]

    # -------------------------------------------------- launching

    def launch(self, gen, rid, target):
        """Run the prepare command for gen, then (in _launched) record and spawn."""
        argv = self.prepare_argv + ["launch", "--generation", str(gen), "--agent", target["agent"], "--model",
                                    target["model"], "--effort", target.get("effort", "") or "", "--request", rid or "-"]
        self._job(argv, lambda res: self._launched(res, gen, rid))

    def _job(self, argv, done):
        env = dict(self.env, JARVIS_LEAD_BOOT=self.boot)
        self.job = lead_quota.BoundedJob(argv, timeout=self.job_sec, env=env, cwd=self.checkout).start()
        self.job_done = done

    def _script(self, res):
        status, val = res
        if status != "ok" or not isinstance(val, dict) or not isinstance(val.get("script"), str):
            raise SpawnError("the launch preparation gave no script (%s: %s)" % (status, val if status != "ok" else "no script"))
        p = val["script"]
        if not os.path.isabs(p):
            raise SpawnError("launch script %r is not an absolute path" % p)
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or not st.st_mode & 0o100:
            raise SpawnError("launch script %s is not an executable regular file of this user" % p)
        return p

    def _launched(self, res, gen, rid):
        try:
            script = self._script(res)
        except (SpawnError, OSError) as e:
            return self._launch_failed(rid, "launch preparation: %s" % e)
        if rid is not None:
            try:
                self._update(lambda d: lead_state.mark_launch_attempted(d, rid), phase="starting", request_id=rid)
            except (lead_state.Conflict, lead_state.StateError, lead_state.Busy) as e:
                return self._launch_failed(rid, "launch_attempted not recorded: %s" % e)
        env = dict(self.env, JARVIS_LEAD_GENERATION=str(gen), JARVIS_LEAD_BOOT=self.boot,
                   JARVIS_LEAD_SOCKET=self.sock_path, JARVIS_LEAD_TERMINAL=self.terminal)
        env.pop("JARVIS_LEAD_REQUEST", None)
        if rid:
            env["JARVIS_LEAD_REQUEST"] = rid

        def on_forked(pid, start):
            write_record(self.state, {"boot_id": self.boot, "generation": gen, "request_id": rid, "pid": pid,
                                      "start": start, "script": script, "recorded_at": self.clock(), "ended_at": None})

        try:
            pid, start, master = spawn(script, self.checkout, env, on_forked, self._winsize())
        except (SpawnError, OSError) as e:
            return self._launch_failed(rid, "startup: %s" % e)
        self.child = Child(pid, start, gen, master, rid=rid, boot=self.boot)
        self.children.append(self.child)
        self.frozen = False
        if rid is not None:
            doc = lead_state.load(self.state)
            req = doc["request"] if doc else None
            ready = (req or {}).get("settings", {}).get("ready_sec") if req else None
            ready = ready if isinstance(ready, int) and not isinstance(ready, bool) and ready > 0 else self.ready_sec
            self.accept_by = self.clock() + ready
            self.notice("generation %d started (%s): it accepts with jarvis handover --accept %s" % (gen, script, rid))

    def _launch_failed(self, rid, why):
        if rid is None:
            self.notice("the lead could not start: %s" % why)
            self.exit_code = REFUSED
            return
        try:
            self._update(lambda d: lead_state.fail(d, rid, why), request_id=rid)
        except (lead_state.Conflict, lead_state.StateError, lead_state.Busy):
            pass
        self.notice("handover %s failed: %s. Nothing else starts; jarvis handover --retry %s when it's fixed" % (rid, why, rid))

    def _winsize(self):
        try:
            return fcntl.ioctl(self.stdin, termios.TIOCGWINSZ, b"\0" * 8)
        except OSError:
            return None

    # -------------------------------------------------- the transition, one tick at a time

    def tick(self):
        if self.child is not None:
            self.child.poll()
        if self.job is not None:
            res = self.job.poll()
            if res is None:
                return
            done, self.job, self.job_done = self.job_done, None, None
            done(res)
            return
        if self.quiesce is not None:
            res = self.quiesce.poll()
            if res is None:
                return
            done, self.quiesce, self.quiesce_done = self.quiesce_done, None, None
            done(res)
            return
        try:
            doc = lead_state.load(self.state)
        except lead_state.StateError as e:
            self.frozen = True
            self._once("owner state unreadable, input held: %s" % e)
            return
        if doc is None or not doc["supervisor"] or doc["supervisor"]["boot_id"] != self.boot:
            self.frozen = True
            self._once("another supervisor owns this lead now: input held")
            return
        phase, req = doc["phase"], doc["request"]
        c = self.child
        if self.stopping:
            return self._stop_tick(doc)
        if phase == "active":
            if c is not None and c.gen == doc["active"]["generation"] and c.exited:
                self._ended(c)
                self.exit_code = c.status if c.status >= 0 else 128 - c.status
            self.frozen = False
        elif phase == "preparing":
            src_gone = c is None or c.exited
            if req["ready"] is not None or self.clock() >= req["deadline_at"] or src_gone:
                self._recheck(doc)
        elif phase == "quiescing":
            if self.checked != req["id"]:
                self._recheck(doc)
            else:
                self._quiesce(doc)
        elif phase == "starting":
            if not req["launch_attempted"]:
                self.launch(req["launch_generation"], req["id"], req["target"])
            elif c is not None and c.gen == req["launch_generation"]:
                if c.exited:
                    self._ended(c)
                    self._fail(req["id"], "the new lead exited (status %s) before it accepted" % c.status)
                elif self.accept_by is not None and self.clock() >= self.accept_by:
                    self.frozen = True
                    self._stop_child(lambda res: self._fail(req["id"], "no --accept within the deadline; stopped: %s"
                                                            % res[1]))
        elif phase == "failed":
            self.frozen = True
            if req["error"] is None and not req["launch_attempted"]:  # a terminal user's --retry
                try:
                    self._reserve(doc["last_generation"] + 1, req["id"])
                    self._update(lambda d: lead_state.begin_start(d, req["id"]), phase="failed", request_id=req["id"])
                except (lead_state.Conflict, lead_state.Busy) as e:
                    self._once("retry %s can't start: %s" % (req["id"], e))
            else:
                self._once("handover %s failed: %s. jarvis handover --retry %s, or Ctrl-C to leave"
                           % (req["id"], req["error"], req["id"]))

    def _once(self, text):
        if text != self.notice_text:
            self.notice(text)

    def _fail(self, rid, why):
        try:
            self._update(lambda d: lead_state.fail(d, rid, why), request_id=rid)
        except (lead_state.Conflict, lead_state.StateError, lead_state.Busy):
            return
        self.frozen = True
        self.notice("handover %s failed: %s. jarvis handover --retry %s, or Ctrl-C to leave" % (rid, why, rid))

    def _abort(self, rid, why):
        try:
            _, closed = self._update_pair(lambda d: lead_state.abort_request(d, rid, why, self.clock()), request_id=rid)
        except (lead_state.Conflict, lead_state.StateError, lead_state.Busy):
            return
        lead_state.archive(self.state, closed)
        self.frozen = False
        self.checked = self.expect_row = self.pending_prepare = None
        self.notice("handover %s called off (%s): this lead carries on" % (rid, why))

    def _update_pair(self, change, **checks):
        """update() for a transition returning (doc, closed request): returns both."""
        box = {}

        def ch(d):
            new, box["closed"] = change(d)
            return new
        return self._update(ch, **checks), box.get("closed")

    def _recheck(self, doc):
        req = doc["request"]
        rid = req["id"]
        self._job(self.prepare_argv + ["check", "--request", rid], lambda res: self._rechecked(res, rid))

    def _rechecked(self, res, rid):
        status, val = res
        ok = status == "ok" and isinstance(val, dict) and val.get("eligible") is True
        if not ok:
            why = val.get("reason") if status == "ok" and isinstance(val, dict) else "%s: %s" % (status, val)
            return self._abort(rid, "target no longer eligible: %s" % why)
        doc = lead_state.load(self.state)
        if not doc or not doc["request"] or doc["request"]["id"] != rid:
            return
        if doc["phase"] == "preparing":
            try:
                self._update(lambda d: lead_state.begin_quiesce(d, rid), phase="preparing", request_id=rid)
            except (lead_state.Conflict, lead_state.Busy):
                return
        self.checked = rid

    def _quiesce(self, doc):
        req = doc["request"]
        rid = req["id"]
        if self.expect_row is None:
            row = session_row(self.open)
            if row is None or (row.split() or [""])[0] != self.terminal:
                return self._abort(rid, "OPEN's Jarvis session row is %r, not this terminal %s" % (row, self.terminal))
            self.expect_row = row
        self.frozen = True
        self.pending_prepare = None
        self.notice("handover %s: stopping %s generation %d" % (rid, req["source"]["agent"], req["source"]["generation"]))
        c = self.child
        if c is None or c.gen != req["source"]["generation"]:
            return self._fail(rid, "the source generation %d is not this supervisor's child" % req["source"]["generation"])
        self._stop_child(lambda res: self._stopped(res, rid))

    def _stop_child(self, done):
        prot = self.protected()
        if prot is None:
            done(("isolation", "the workers' PIDs can't be listed"))
            return
        self.quiesce = Quiesce(self.child, prot, self.step)
        self.quiesce_done = done

    def _stopped(self, res, rid):
        kind, why = res
        if kind == "isolation":
            return self._abort(rid, why)
        if kind != "stopped":
            return self._fail(rid, "quiescence unproven: %s" % why)
        self._ended(self.child)
        doc = lead_state.load(self.state)
        gen = doc["last_generation"] + 1
        try:
            self._reserve(gen, rid)
            doc = self._update(lambda d: lead_state.begin_start(d, rid), phase="quiescing", request_id=rid)
        except (lead_state.Conflict, lead_state.StateError, lead_state.Busy) as e:
            return self._fail(rid, "begin_start: %s" % e)
        t = doc["request"]["target"]
        try:
            replace_session_row(self.state, self.open, self.expect_row, "%s · %s/%s" % (self.terminal, t["agent"], t["model"]))
        except (lead_state.Conflict, lead_state.StateError, lead_state.Busy, OSError) as e:
            return self._fail(rid, "OPEN's session row: %s" % e)
        self.expect_row = None
        self.notice("handover %s: starting %s/%s as generation %d" % (rid, t["agent"], t["model"], gen))

    def _stop_tick(self, doc):
        if self.child is not None and not self.child.exited:
            self.frozen = True
            self._stop_child(lambda res: self._stop_done(res))
            return
        self.exit_code = 0

    def _stop_done(self, res):
        if res[0] == "stopped":
            self._ended(self.child)
            self.exit_code = 0
        else:
            self.stopping = False
            self.frozen = False
            self.notice("stop refused: %s" % res[1])

    # -------------------------------------------------- requests

    def handle(self, raw, uid):
        """One request line -> its reply dict."""
        if len(raw) > MSG_MAX:
            return {"ok": False, "error": "request over %d bytes" % MSG_MAX, "code": "size"}
        if uid != os.getuid():
            return {"ok": False, "error": "uid %s is not this supervisor's user" % uid, "code": "uid"}
        try:
            req = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {"ok": False, "error": "not JSON", "code": "usage"}
        if not isinstance(req, dict) or not isinstance(req.get("id"), str) or not _ID.fullmatch(req["id"]):
            return {"ok": False, "error": "a request needs an id of 8-64 lowercase hex", "code": "usage"}
        rid = req["id"]
        digest = hashlib.sha256(raw.strip()).hexdigest()
        if rid in self.dedupe:
            d, rep = self.dedupe[rid]
            if d != digest:
                return {"id": rid, "ok": False, "error": "request id reused for a different request", "code": "usage"}
            return dict(rep, duplicate=True)
        if req.get("action") not in ACTIONS:
            return {"id": rid, "ok": False, "error": "action %r: one of %s" % (req.get("action"), ", ".join(ACTIONS)), "code": "usage"}
        if not isinstance(req.get("boot"), str) or not secrets.compare_digest(req["boot"], self.boot):
            return {"id": rid, "ok": False, "error": "wrong supervisor boot token", "code": "boot"}
        rep = self._act(req)
        rep["id"] = rid
        self.dedupe[rid] = (digest, rep)
        while len(self.dedupe) > DEDUPE:
            self.dedupe.popitem(last=False)
        return rep

    def _act(self, req):
        try:
            doc = lead_state.load(self.state)
        except lead_state.StateError as e:
            return {"ok": False, "error": str(e), "code": "state"}
        if doc is None:
            return {"ok": False, "error": "no owner state", "code": "state"}
        a = req["action"]
        gen = current_generation(doc)
        if a == "status":
            c = self.child
            return {"ok": True, "pid": os.getpid(), "generation": gen, "phase": doc["phase"], "frozen": self.frozen,
                    "child": None if c is None else {"pid": c.pid, "generation": c.gen, "alive": not c.exited},
                    "request": doc["request"]["id"] if doc["request"] else None,
                    "pending_prepare": self.pending_prepare is not None, "notice": self.notice_text,
                    "queued_out": len(self.out), "queued_in": len(self.to_child)}
        if type(req.get("generation")) is not int or req["generation"] != gen:
            return {"ok": False, "error": "generation %r is not the current %d" % (req.get("generation"), gen), "code": "generation"}
        try:
            return getattr(self, "_rpc_" + a)(req, doc)
        except lead_state.Busy as e:
            return {"ok": False, "error": str(e), "code": "busy"}
        except (lead_state.Conflict, lead_state.StateError) as e:
            return {"ok": False, "error": str(e), "code": "state"}

    def _rpc_send(self, req, doc):
        text = req.get("text")
        if not isinstance(text, str):
            return {"ok": False, "error": "send needs text", "code": "usage"}
        if doc["phase"] != "active" or self.frozen or self.child is None or self.child.exited:
            return {"ok": False, "error": "input is held (phase %s)" % doc["phase"], "code": "held"}
        data = text.encode("utf-8", "surrogateescape") + (b"\r" if req.get("enter") else b"")
        if len(self.to_child) + len(data) > IN_MAX:
            return {"ok": False, "error": "input queue full", "code": "busy"}
        self.to_child += data
        return {"ok": True, "accepted": len(data)}

    def _rpc_read(self, req, doc):
        n = req.get("bytes", 16384)
        if type(n) is not int or n < 0:
            return {"ok": False, "error": "bytes: a whole number", "code": "usage"}
        text = sanitize(bytes(self.tail[-min(n, READ_MAX):]))
        return {"ok": True, "text": text[-min(n, READ_MAX):]}

    def _rpc_prepare(self, req, doc):
        rid, text = req.get("request_id"), req.get("text")
        r = doc["request"]
        if doc["phase"] != "preparing" or r is None or r["id"] != rid:
            return {"ok": False, "error": "no preparing request %s" % rid, "code": "state"}
        if r["prepare_sent"]:
            return {"ok": True, "sent": True, "already": True}
        if self.pending_prepare and self.pending_prepare[0] == rid and not isinstance(text, str):
            text = self.pending_prepare[1]
        if not isinstance(text, str) or not text:
            return {"ok": False, "error": "prepare needs text", "code": "usage"}
        if req.get("idle") is not True:
            self.pending_prepare = (rid, text)
            return {"ok": True, "sent": False, "queued": True}
        if self.child is None or self.child.exited:
            return {"ok": False, "error": "the source isn't running", "code": "state"}
        self._update(lambda d: lead_state.mark_prepare_sent(d, rid), phase="preparing", request_id=rid)
        self.to_child += text.encode("utf-8", "surrogateescape") + b"\r"
        self.pending_prepare = None
        return {"ok": True, "sent": True}

    def _rpc_handover(self, req, doc):
        r = doc["request"]
        if r is None or r["id"] != req.get("request_id"):
            return {"ok": False, "error": "no current request %s" % req.get("request_id"), "code": "state"}
        self.flags.add("tick")
        return {"ok": True, "phase": doc["phase"]}

    def _rpc_accept(self, req, doc):
        rid = req.get("request_id")
        ns = req.get("native_session")
        act = doc["active"]
        if doc["phase"] == "active" and act and act.get("request_id") == rid and act["generation"] == req["generation"]:
            return {"ok": True, "accepted": True, "already": True}
        c = self.child
        if c is None or c.gen != req["generation"] or c.exited:
            return {"ok": False, "error": "generation %d is not this supervisor's live child" % req["generation"], "code": "generation"}
        if ns is not None and not (isinstance(ns, str) and re.fullmatch(r"[A-Za-z0-9._:/@%+-]{1,200}", ns)):
            return {"ok": False, "error": "native_session %r" % ns, "code": "usage"}
        _, closed = self._update_pair(lambda d: lead_state.accept(d, rid, req["generation"], ns, self.clock()),
                                      phase="starting", request_id=rid)
        if closed:
            lead_state.archive(self.state, closed)
        self.accept_by = None
        self.frozen = False
        self.notice("handover %s accepted: generation %d leads" % (rid, req["generation"]))
        return {"ok": True, "accepted": True}

    def _rpc_cancel(self, req, doc):
        rid = req.get("request_id")
        _, closed = self._update_pair(lambda d: lead_state.cancel(d, rid, self.clock()), phase="preparing", request_id=rid)
        lead_state.archive(self.state, closed)
        self.pending_prepare = None
        self.frozen = False
        return {"ok": True, "cancelled": True}

    def _rpc_stop(self, req, doc):
        if doc["phase"] not in ("active", "failed"):
            return {"ok": False, "error": "a transition is in flight (phase %s)" % doc["phase"], "code": "state"}
        self.stopping = True
        self.flags.add("tick")
        return {"ok": True, "stopping": True}

    # -------------------------------------------------- I/O

    def _signal(self, signum, frame):
        self.flags.add(signum)
        if self.wake_w is not None:
            try:
                os.write(self.wake_w, b"x")
            except OSError:
                pass

    def _raw_tty(self):
        try:
            if os.isatty(self.stdin):
                self.tty_attrs = termios.tcgetattr(self.stdin)
                tty.setraw(self.stdin, termios.TCSANOW)
        except termios.error:
            self.tty_attrs = None

    def _restore_tty(self):
        if self.tty_attrs is not None:
            try:
                termios.tcsetattr(self.stdin, termios.TCSAFLUSH, self.tty_attrs)
            except termios.error:
                pass
            self.tty_attrs = None

    def _resize(self):
        ws = self._winsize()
        c = self.child
        if ws and c is not None and c.master is not None and not c.exited:
            try:
                fcntl.ioctl(c.master, termios.TIOCSWINSZ, ws)
            except OSError:
                pass

    def run(self, first_gen):
        """The loop: forward the terminal, serve the socket, tick. Returns the exit status."""
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)
        old = {}
        for s in (signal.SIGWINCH, signal.SIGCHLD, signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
            old[s] = signal.signal(s, self._signal)
        old[signal.SIGPIPE] = signal.signal(signal.SIGPIPE, signal.SIG_IGN)
        try:
            self._raw_tty()
            for fd in (self.stdin, self.stdout):  # a full terminal must never block the loop
                try:
                    self.fl.setdefault(fd, fcntl.fcntl(fd, fcntl.F_GETFL))
                    os.set_blocking(fd, False)
                except OSError:
                    pass
            if first_gen is not None:
                doc = lead_state.load(self.state)
                self.launch(first_gen, None, doc["active"])
            stdin_open = True
            last = 0.0
            while self.exit_code is None:
                if self.flags & {signal.SIGHUP, signal.SIGTERM, signal.SIGINT}:
                    self.exit_code = 128 + min(s for s in self.flags if isinstance(s, int) and s in
                                               (signal.SIGHUP, signal.SIGTERM, signal.SIGINT))
                    break
                if signal.SIGWINCH in self.flags:
                    self.flags.discard(signal.SIGWINCH)
                    self._resize()
                c = self.child
                live = c is not None and c.master is not None and c.status is None
                rd = [self.wake_r, self.sock] + [x.sock for x in self.conns]
                if stdin_open:
                    rd.append(self.stdin)
                if live and (len(self.out) < OUT_MAX or self.quiesce is not None):
                    rd.append(c.master)  # a stopping child is always read: an exit waits for its output to drain
                if self.job is not None and self.job.proc is not None and self.job.result is None:
                    rd.append(self.job.proc.stdout)
                wr = [self.stdout] if self.out else []
                if live and self.to_child:
                    wr.append(c.master)
                try:
                    r, w, _ = select.select(rd, wr, [], TICK / 2 if (self.quiesce or self.job) else TICK)
                except InterruptedError:
                    continue
                if self.wake_r in r:
                    with_suppress(os.read, self.wake_r, 4096)
                if live and c.master in r:
                    self._from_child(c)
                if self.stdin in r and stdin_open:
                    stdin_open = self._from_user()
                if self.stdout in w:
                    self._to_user()
                if live and c.master in w:
                    self._write_child(c)
                if self.sock in r:
                    self._accept()
                for x in list(self.conns):
                    if x.sock in r:
                        self._read_conn(x)
                for x in list(self.conns):
                    if time.monotonic() > x.deadline:
                        self._reply(x, {"ok": False, "error": "no request within %g s" % CONN_SEC, "code": "usage"})
                if "tick" in self.flags or signal.SIGCHLD in self.flags or time.monotonic() - last >= TICK \
                        or self.quiesce or self.job:
                    self.flags.discard("tick")
                    self.flags.discard(signal.SIGCHLD)
                    last = time.monotonic()
                    self.tick()
            self._drain()
            return self.exit_code
        finally:
            for s, h in old.items():
                with_suppress(signal.signal, s, h)

    def _from_child(self, c):
        try:
            data = os.read(c.master, 65536)
        except BlockingIOError:
            return
        except OSError:  # EIO: the child's side closed
            data = b""
        if not data:  # EIO or EOF: every copy of the child's terminal is closed
            with_suppress(os.close, c.master)
            c.master = None
            _reap_wait(c)
            self.flags.add("tick")
            return
        self.tail += data
        if len(self.tail) > TAIL_MAX:
            del self.tail[:len(self.tail) - TAIL_MAX]
        if len(self.out) < OUT_MAX:  # past it only while stopping: the tail keeps it, the terminal doesn't
            self._to_terminal(data)

    def _from_user(self):
        try:
            data = os.read(self.stdin, 65536)
        except BlockingIOError:
            return True
        except OSError:
            data = b""
        if not data:
            return False
        if self.frozen:
            if self.child is None or self.child.exited:
                if b"\x03" in data or b"\x04" in data:  # nothing runs: Ctrl-C or Ctrl-D leaves
                    self.exit_code = 0
            return True  # held: never replayed into the next agent
        if len(self.to_child) + len(data) <= IN_MAX:
            self.to_child += data
        return True

    def _to_user(self):
        try:
            n = os.write(self.stdout, bytes(self.out[:4096]))
        except BlockingIOError:
            return
        except OSError:  # the terminal is gone
            self.out.clear()
            return
        del self.out[:n]

    def _write_child(self, c):
        try:
            n = os.write(c.master, bytes(self.to_child[:4096]))
        except BlockingIOError:
            return
        except OSError:
            self.to_child.clear()
            return
        del self.to_child[:n]

    def _drain(self, timeout=2.0):
        """What is left for the terminal, with a bound: a gone terminal doesn't hold the exit."""
        c = self.child
        while c is not None and c.master is not None and len(self.out) < OUT_MAX:
            before = len(self.out)
            self._from_child(c)
            if len(self.out) == before:
                break
        end = time.monotonic() + timeout
        while self.out and time.monotonic() < end:
            try:
                _, w, _ = select.select([], [self.stdout], [], 0.1)
            except InterruptedError:
                continue
            if w:
                self._to_user()

    def _accept(self):
        try:
            conn, _ = self.sock.accept()
        except (BlockingIOError, InterruptedError):
            return
        conn.setblocking(False)
        conn.set_inheritable(False)
        self.conns.append(_Conn(conn, time.monotonic() + CONN_SEC))

    def _read_conn(self, x):
        try:
            chunk = x.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            chunk = b""
        if not chunk:
            if x.oversize:
                self._reply(x, {"ok": False, "error": "request over %d bytes" % MSG_MAX, "code": "size"})
            self._drop(x)
            return
        x.buf += chunk
        if x.oversize or len(x.buf) > MSG_MAX + 1:  # read to its end (bounded by CONN_SEC), then refuse
            x.oversize = True
            done = b"\n" in x.buf
            x.buf = b""
            if done:
                self._reply(x, {"ok": False, "error": "request over %d bytes" % MSG_MAX, "code": "size"})
        elif b"\n" in x.buf:
            line = x.buf.split(b"\n", 1)[0]
            self._reply(x, self.handle(line, peer_uid(x.sock)))

    def _reply(self, x, rep):
        data = (json.dumps(rep, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        try:
            x.sock.setblocking(True)
            x.sock.settimeout(2.0)
            x.sock.sendall(data)
        except OSError:
            pass
        self._drop(x)

    def _drop(self, x):
        x.sock.close()
        if x in self.conns:
            self.conns.remove(x)


def _reap_wait(c, timeout=2.0):
    end = time.monotonic() + timeout
    while c.poll() is None and time.monotonic() < end:
        time.sleep(0.01)


def with_suppress(fn, *args):
    try:
        return fn(*args)
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- recover

def missing_records(doc, recs):
    """The generations a recorded (dead) supervisor launched or owns with no child record of
    its boot: a launch always writes one first, so a missing one means nobody can vouch."""
    sup = doc["supervisor"]
    if not sup:
        return []
    need = set()
    if doc["active"] is not None:
        need.add(doc["active"]["generation"])
    req = doc["request"]
    if req and req["launch_attempted"]:
        need.add(req["launch_generation"])
    have = {r["generation"] for r in recs if r.get("boot_id") == sup["boot_id"]}
    return sorted(need - have)


def recover(state, protected, step=STEP_SEC, clock=time.time):
    """jarvis lead --recover: with no supervisor running, verify and stop the recorded
    children of a dead one, then end its transition failed (an active lead keeps its owner
    with no supervisor). Never signals a reused PID or anything unrecorded; refuses when a
    generation the state names has no record. Returns (exit status, [lines])."""
    lock = LifetimeLock(state)
    try:
        lock.acquire()
    except SupervisorError as e:
        return e.code, [e.msg]
    try:
        return _recover(state, protected, step, clock)
    finally:
        lock.release()


def _recover(state, protected, step, clock):
    out = []
    try:
        doc = lead_state.load(state)
    except lead_state.StateError as e:
        return REFUSED, ["owner state can't be trusted, nothing done: %s" % e]
    sup = doc["supervisor"] if doc else None
    if sup and procs.same_proc(sup["pid"], sup["start"]):
        return BUSY, ["supervisor pid %d still runs (without its lock): nothing done" % sup["pid"]]
    recs = records(state)
    if sup:
        miss = missing_records(doc, recs)
        if miss:
            return REFUSED, ["generation %s of supervisor %s has no child record: whether it runs can't be told. Nothing "
                             "signalled; stop that lead by hand, then remove %s and run --recover again"
                             % (" ".join(map(str, miss)), sup["boot_id"][:8], lead_state.owner_path(state))]
    if protected is None:
        return REFUSED, ["the workers' PIDs can't be listed: nothing signalled"]
    unproven = []
    for r in recs:
        if r.get("ended_at") or not r.get("pid"):
            continue
        pid, start = r["pid"], r.get("start") or ""
        info = procs.proc_info(pid)
        if info and (info["start"] != start or info["uid"] != os.getuid()):
            out.append("generation %d: pid %d was reused (started %s, not %s): left alone" % (r["generation"], pid, info["start"], start))
            _mark_ended(state, r, clock, "pid reused")
            continue
        c = Child(pid, start, r["generation"], own=False)
        q = Quiesce(c, protected, step)
        kind, why = q.wait()
        if kind == "stopped":
            out.append("generation %d: pid %d stopped (%s)" % (r["generation"], pid, why))
            _mark_ended(state, r, clock, why)
        else:
            out.append("generation %d: pid %d %s" % (r["generation"], pid, why))
            unproven.append(pid)
    if unproven:
        return REFUSED, out + ["quiescence unproven: the state is left as it is"]
    if doc and sup:
        try:
            lead_state.update(state, lambda d: lead_state.interrupted(d, "supervisor died in phase %s" % d["phase"]),
                              revision=doc["revision"])
        except (lead_state.Conflict, lead_state.Busy) as e:
            return BUSY, out + ["state moved on: %s" % e]
        out.append("phase %s -> %s" % (doc["phase"], "active (no supervisor)" if doc["phase"] == "active" else "failed"))
    with_suppress(os.unlink, os.path.join(run_dir(state), INFO))
    out.append("recovered")
    return OK, out


def _mark_ended(state, r, clock, why):
    r = dict(r, ended_at=clock(), exit=why)
    with_suppress(lead_state.write_atomic, record_path(state, r["boot_id"], r["generation"]), lead_state.dumps(r))


# ---------------------------------------------------------------- commands

def _opts(args, names, flags=()):
    vals, rest = {}, list(args)
    while rest and rest[0] != "--":
        a = rest.pop(0)
        if a in flags:
            vals[a] = True
        elif a in names and rest:
            vals.setdefault(a, []).append(rest.pop(0))
        else:
            raise Die("lead-supervisor: unknown option %s" % a, USAGE)
    if rest and rest[0] == "--":
        rest.pop(0)
    return vals, rest


def _one(vals, k, default=None):
    return vals.get(k, [default])[-1]


def _protect(vals, ctx):
    extra = set()
    for p in vals.get("--protect", []):
        if not p.isdigit():
            raise Die("lead-supervisor: --protect takes a PID", USAGE)
        extra.add(int(p))

    def get():
        base = protected_pids(ctx) if ctx is not None else set()
        return None if base is None else base | extra
    return get


def cmd_lead_supervisor(ctx, args):
    """_core lead-supervisor run --terminal ID --agent A --model M [--effort E] [--step-sec N]
                                [--protect PID]... -- PREPARE_ARGV...
       _core lead-supervisor recover [--step-sec N] [--protect PID]...
       _core lead-supervisor rpc ACTION [JSON]"""
    if not args or args[0] not in ("run", "recover", "rpc"):
        raise Die("usage: jarvis _core lead-supervisor run|recover|rpc ...", USAGE)
    sub, args = args[0], args[1:]
    if sub == "rpc":
        return _cmd_rpc(ctx, args)
    vals, rest = _opts(args, ("--terminal", "--agent", "--model", "--effort", "--step-sec", "--protect"))
    try:
        step = float(_one(vals, "--step-sec", str(STEP_SEC)))
    except ValueError:
        raise Die("lead-supervisor: --step-sec takes seconds", USAGE)
    if sub == "recover":
        if rest:
            raise Die("usage: jarvis _core lead-supervisor recover [--step-sec N] [--protect PID]...", USAGE)
        code, lines = recover(ctx.state, _protect(vals, ctx)(), step)
        for line in lines:
            print("recover: %s" % line)
        return code
    terminal, agent = _one(vals, "--terminal"), _one(vals, "--agent")
    model, effort = _one(vals, "--model", ""), _one(vals, "--effort", "")
    if not terminal or not agent or not rest:
        raise Die("usage: jarvis _core lead-supervisor run --terminal ID --agent A --model M [--effort E] -- PREPARE_ARGV...", USAGE)
    if agent == "claude" and not model:
        model = "default"
    try:
        lead_state.owner_tuple(agent, model, effort, 1)
    except lead_state.StateError as e:
        raise Die("lead-supervisor: %s" % e, REFUSED)
    if lead_state.supported_scope(ctx):
        raise Die(lead_state.supported_scope(ctx), REFUSED)
    sup = Supervisor(ctx.state, ctx.root, ctx.open, ctx.jhome, terminal, ctx.host or "none", (agent, model, effort), rest,
                     env=bridge.bridge_env(os.environ), step=step, ready_sec=lead_quota.Settings.from_ctx(ctx).ready_sec,
                     protected=_protect(vals, ctx))
    try:
        gen = sup.start()
    except (SupervisorError, lead_state.StateError, lead_state.Conflict, lead_state.Busy) as e:
        raise Die("lead-supervisor: %s" % getattr(e, "msg", e), getattr(e, "code", REFUSED))
    try:
        return sup.run(gen)
    finally:
        sup.close()


def _cmd_rpc(ctx, args):
    if not args or args[0] not in ACTIONS or len(args) > 2:
        raise Die("usage: jarvis _core lead-supervisor rpc %s [JSON]" % "|".join(ACTIONS), USAGE)
    try:
        extra = json.loads(args[1]) if len(args) == 2 else {}
    except ValueError:
        raise Die("lead-supervisor rpc: the second argument is a JSON object", USAGE)
    if not isinstance(extra, dict):
        raise Die("lead-supervisor rpc: the second argument is a JSON object", USAGE)
    info = read_info(ctx.state)
    if not info or not isinstance(info.get("socket"), str):
        print(json.dumps({"ok": False, "error": "no lead supervisor runs here", "code": "absent"}))
        return BUSY
    req = dict(extra, action=args[0], boot=info.get("boot_id"))
    req.setdefault("id", secrets.token_hex(16))
    if args[0] != "status" and "generation" not in req:
        try:
            doc = lead_state.load(ctx.state)
        except lead_state.StateError as e:
            raise Die("lead-supervisor rpc: %s" % e, REFUSED)
        if doc is not None:
            req["generation"] = current_generation(doc)
    try:
        rep = call(info["socket"], req)
    except OSError as e:
        print(json.dumps({"ok": False, "error": "supervisor unreachable: %s" % e, "code": "absent"}))
        return BUSY
    print(json.dumps(rep, ensure_ascii=False, separators=(",", ":")))
    if rep.get("ok"):
        return OK
    return BUSY if rep.get("code") in ("busy", "absent") else (USAGE if rep.get("code") == "usage" else REFUSED)


def cmd_lead_effective(ctx, args):
    """_core lead-effective [--json]: the effective lead (agent NUL model NUL effort NUL, or JSON with its source)."""
    if args not in ([], ["--json"]):
        raise Die("usage: jarvis _core lead-effective [--json]", USAGE)
    from jarvis_core import context
    eff = context.effective_lead(ctx)
    if args:
        print(json.dumps(eff, sort_keys=True))
    else:
        sys.stdout.flush()
        os.write(1, lead_state.bash_fields(eff))
    return OK
