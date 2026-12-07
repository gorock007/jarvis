#!/usr/bin/env python3
"""jarvis-headless.py: the headless host's supervisor and state helper. lib/host-headless.sh
calls it with `python3 -I`; each worker turn is one noninteractive CLI process it supervises.

Every subcommand takes --root <checkout> (resolved to its physical path) and keeps its state
under <root>/handoffs/.jarvis/, private (0700 folders, 0600 files):

  headless/<run>/lock                       lifecycle lock (fcntl.flock), short transitions only
  headless/<run>/current.json               the run: schema 1, run, root, agent, brief, slug,
                                            model, effort, invocation, generation, native_session,
                                            session_error, phase, created/started/ended, exit
  headless/<run>/log.txt                    rendered log of every invocation, with boundaries
  headless/<run>/invocations/<n>/request.json   what was asked: argv, executable, prompt, prior
  headless/<run>/invocations/<n>/owner.json     supervisor and CLI PID/start/UID, scratch, deadline
  headless/<run>/invocations/<n>/processes.json CLI descendants seen every 250 ms (pid/start/uid/ppid)
  headless/<run>/invocations/<n>/stdout.jsonl   raw CLI stdout, byte for byte
  headless/<run>/invocations/<n>/stderr.log     raw CLI stderr
  headless/<run>/invocations/<n>/clock.json     active_sec, heartbeat, last_output (while it runs)
  headless/<run>/invocations/<n>/result.json    exit, recognized result, session, diagnostics, usage
  headless/<run>/invocations/<n>/start.json     the activation token (generation-matched)
  headless/<run>/invocations/<n>/supervisor.log the supervisor's own stderr (tracebacks only)
  headless/<run>/invocations/<n>/scratch/       the worker's scratch folder for this turn
  jobs/<job>/owner.json, jobs/<job>/log.txt     plain-command jobs (`host run`, jarvis-watch)
  events/<brief-slug>.jsonl                     {"t","kind","run","detail","invocation","generation"}

Run IDs are hl-<16 hex>, job IDs jb-<16 hex>, generations 16 hex. Phases: starting, running,
exited, interrupted, closing, closed (describe also reports orphaned and unknown).

Subcommands. Each prints one JSON object on stdout ({"ok": true, ...} or {"ok": false,
"error": <word>, "message": ...}), except `read`, which prints log text, and `supervise`,
which prints nothing.

  prepare  --root R --agent A --brief B [--model M] [--effort E] [--settings F]
           (--prompt TEXT | --prompt-file F) [--attach PATH]... [--cwd TREE]
           A new run and its invocation 1, prepared but not started: a detached supervisor
           waits for activate. --cwd runs the worker in TREE, a worker's own git worktree of
           the checkout (a registered linked worktree whose manifest,
           <root>/handoffs/.jarvis/worktrees/<TREE's name>/owner, names it); it is kept in
           current.json as cwd, and every invocation of the run starts there. → run, invocation, generation, session (Claude's allocated UUID,
           else null), supervisor_pid, supervisor_start, scratch, log, command (argv with the
           prompt shown as <prompt>).
  prepare  --root R --run ID (--prompt TEXT | --prompt-file F) [--settings F]
           [--agent/--model/--effort, which must equal the run's]
           Resume: invocation N+1 of an exited or interrupted run, same conversation.
           Refused busy (3) while a supervisor/CLI lives or another invocation is starting;
           refused (4) when closing/closed, without a usable native session, or while owned
           descendants of an earlier invocation still run. Same output as above.
  activate --root R --run ID --generation G [--wait SEC=15]
           Writes start.json and waits for the supervisor to start the CLI. → cli_pid,
           cli_start. Fails (1) when expired, aborted, closing or the CLI could not start.
  abort    --root R --run ID --generation G
           Cancels a prepared, unactivated invocation: an initial one marks the run closed, a
           resume puts the run back as it was. Refused (3) once the CLI has started: use close.
  interrupt --root R --run ID [--wait SEC=5]
           One verified SIGINT to the running CLI, then waits for it and its verified
           descendants. → result: paused (0) | pause_failed (1, with remaining); not_running (5).
  close    --root R --run ID [--grace SEC=$JARVIS_STOP_GRACE or 10] [--reap 0|1=$JARVIS_REAP or 1]
           [--keep PID:START ...]
           Marks closing, TERMs verified descendants (deepest first), CLIs and supervisors,
           waits the grace, KILLs survivors when reap is 1. → closed (0) | remaining (1, the
           run stays closing; run close again). Idempotent; logs and artifacts are kept.
           --keep leaves that descendant alone (merge: declared under Processes left running);
           it never spares a CLI or supervisor. → kept[]
  list     --root R            → runs (not closed), jobs (alive) of this checkout
  read     --root R --run ID [--lines N=15]      the last N lines of log.txt, as text
  describe --root R --run ID   → the run, effective_phase, supervisor/cli liveness, exit,
           active_sec (this invocation), active_sec_total (monotonic sum over invocations),
           last_output, live descendants, resume {available, reason}, result summary, paths
  job-start --root R --name NAME --command CMD   `/bin/sh -c CMD` detached, logged.
           → job, pid, start, uid, log
  job-stop  --root R --job ID [--grace SEC] [--reap 0|1]  → stopped (0) | remaining (1)
  supervise --root R --run ID --invocation N --generation G     internal: the supervisor

Exit codes: 0 ok · 1 the action failed (activation, pause_failed, survivors) · 2 usage, or
invalid/corrupt/unsafe state (bad ID, symlinked control path, schema, wrong root) · 3 busy ·
4 refused (not resumable, closed) · 5 not running.

Signals only ever go to one positive PID whose start time (ps lstart, UTC) and UID were just
re-read and match the record, never to a group, the caller or its ancestors. A descendant
that double-forks into a new session before the first 250 ms snapshot is not seen.
Python 3.8+, standard library only.
"""
import argparse, contextlib, errno, fcntl, json, os, re, secrets, shutil, signal, stat, subprocess, sys, time, uuid

SCHEMA = 1
WT_SCHEMA = "jarvis-worktree-1"   # a worker worktree's manifest (jarvis-worktree.py)
LINE_LIMIT = 1 << 20          # a stdout line longer than this is not parsed, only noted
RENDER_MAX = 2000             # one rendered log line at most
SNAP_SEC = 0.25
CLOCK_SEC = 1.0
RUN_RE = re.compile(r"^hl-[0-9a-f]{16}$")
JOB_RE = re.compile(r"^jb-[0-9a-f]{16}$")
GEN_RE = re.compile(r"^[0-9a-f]{16}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
OC_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
SLUG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9_.:/@\[\]][A-Za-z0-9_.:/@\[\]-]{0,127}$")
EFFORT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,31}$")
AGY_EFFORT_RE = re.compile(r"-(low|medium|high|xhigh|max)$")
QUOTA_RE = re.compile(r"usage limit|rate.?limit|quota|\b429\b|too many requests|credit balance|insufficient.?credit",
                      re.I)
AGENTS = ("claude", "codex", "opencode", "agy")
EX_OK, EX_FAIL, EX_INVALID, EX_BUSY, EX_REFUSED, EX_NOTRUN = 0, 1, 2, 3, 4, 5
WORDS = {EX_FAIL: "failed", EX_INVALID: "invalid", EX_BUSY: "busy", EX_REFUSED: "refused", EX_NOTRUN: "not_running"}
# the lead's, a terminal host's and an outer Claude session's identity: a worker must not inherit them
SCRUB_ENV = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT",
             "CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE", "SUPERSET_TERMINAL_ID", "SUPERSET_PANE_ID",
             "SUPERSET_TAB_ID", "ULTRON_SESSION_ID", "REX_BLOCK", "TMUX", "TMUX_PANE", "ANTIGRAVITY_AGENT",
             "CODEX_THREAD_ID", "CODEX_SESSION_ID", "OPENCODE_SESSION_ID", "JARVIS_ROLE", "JARVIS_BRIEF",
             "JARVIS_RUN", "JARVIS_AGENT", "JARVIS_MODEL", "JARVIS_EFFORT", "JARVIS_PROMPT",
             "JARVIS_LEAD_LAUNCHED_AGENT", "JARVIS_SPAWN_LEASE", "JARVIS_SPAWN_RAN", "JARVIS_LOCKS_HELD",
             "JARVIS_VERIFY_CONTEXT", "JARVIS_VERIFY_ROOT", "JARVIS_CALLER_PWD", "JARVIS_HOOK_IN",
             "JARVIS_M", "JARVIS_M_F", "JARVIS_ENV_ROLE")
FABLE_VARS = ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
              "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL")
TRAILER = ("\n\n[jarvis headless] Your scratch folder for this turn: %s. Nobody can answer you while "
           "you run: write your handoff and exit; replies arrive in a resumed invocation.")


class Fail(Exception):
    def __init__(self, code, msg):
        Exception.__init__(self, msg)
        self.code, self.msg = code, msg


def now():
    return int(time.time())


def stamp(t=None):
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(t if t is not None else time.time()))


def one_line(text, n=200):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(text)).strip()[:n]


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------- files and state

def phys_root(root):
    r = os.path.realpath(root or ".")
    if not os.path.isdir(r):
        raise Fail(EX_INVALID, "no such checkout: %s" % root)
    return r


def safe_dir(path, create=False):
    """A real folder of ours (never a symlink), made 0700 when create and it is missing."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        if not create:
            raise Fail(EX_INVALID, "missing: %s" % path)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise Fail(EX_INVALID, "refusing a symlinked or non-folder control path: %s" % path)
    if st.st_uid != os.getuid():
        raise Fail(EX_INVALID, "control path owned by another user: %s" % path)
    return path


def read_json(path, missing=None):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        if missing is not None:
            return missing
        raise Fail(EX_INVALID, "missing state: %s" % path)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise Fail(EX_INVALID, "refusing a symlinked control file: %s" % path)
        raise Fail(EX_INVALID, "unreadable state %s: %s" % (path, e.strerror))
    try:
        with os.fdopen(fd, "rb") as f:
            d = json.loads(f.read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise Fail(EX_INVALID, "corrupt state: %s" % path)
    if not isinstance(d, dict):
        raise Fail(EX_INVALID, "corrupt state: %s" % path)
    return d


def atomic_json(path, obj):
    """Write obj as JSON to path, 0600, all at once (rename over it)."""
    tmp = "%s.tmp-%d-%s" % (path, os.getpid(), secrets.token_hex(4))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=1)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def append_file(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


@contextlib.contextmanager
def lifecycle_lock(run_dir, timeout=10.0):
    """The run's lifecycle lock, for short generation-checked transitions; never held across a wait."""
    path = os.path.join(run_dir, "lock")
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as e:
        raise Fail(EX_INVALID, "can't open the lifecycle lock %s: %s" % (path, e.strerror))
    try:
        end = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                    raise
                if time.monotonic() > end:
                    raise Fail(EX_BUSY, "the run's lifecycle lock is held: try again")
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)


def validate_run(run_id):
    if not isinstance(run_id, str) or not RUN_RE.match(run_id):
        raise Fail(EX_INVALID, "not a headless run id: %r" % (run_id,))
    return run_id


class Run(object):
    """One logical run's folder, checked at every step: real folders, schema 1, this run, this root."""

    def __init__(self, root, run_id, create=False):
        self.root = phys_root(root)
        self.id = validate_run(run_id)
        self.state = safe_dir(os.path.join(self.root, "handoffs", ".jarvis"), create)
        self.base = safe_dir(os.path.join(self.state, "headless"), create)
        self.dir = os.path.join(self.base, self.id)
        if not create:
            safe_dir(self.dir)

    def path(self, name):
        return os.path.join(self.dir, name)

    def inv_dir(self, n, create=False):
        safe_dir(os.path.join(self.dir, "invocations"), create)
        return safe_dir(os.path.join(self.dir, "invocations", str(int(n))), create)

    def inv_numbers(self):
        try:
            names = os.listdir(os.path.join(self.dir, "invocations"))
        except OSError:
            return []
        return sorted(int(n) for n in names if n.isdigit())

    def current(self):
        c = read_json(self.path("current.json"))
        if c.get("schema") != SCHEMA or c.get("run") != self.id or c.get("root") != self.root:
            raise Fail(EX_INVALID, "%s: current.json is not this checkout's run (schema/run/root)" % self.id)
        if not isinstance(c.get("invocation"), int) or not GEN_RE.match(str(c.get("generation", ""))):
            raise Fail(EX_INVALID, "%s: corrupt current.json" % self.id)
        return c

    def save(self, c):
        atomic_json(self.path("current.json"), c)

    def log(self, text):
        append_file(self.path("log.txt"), (text.rstrip("\n") + "\n").encode("utf-8", "replace"))


# ---------------------------------------------------------------- processes

def ps_table():
    """pid → {ppid, uid, start} for every live (non-zombie) process; start as bin/jarvis's lstart_of."""
    try:
        raw = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,uid=,stat=,lstart="], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=dict(os.environ, TZ="UTC", LC_ALL="C")).stdout
    except OSError:
        return {}
    t = {}
    for line in raw.decode("ascii", "replace").splitlines():
        f = line.split()
        if len(f) < 9 or f[3].startswith("Z"):
            continue
        try:
            t[int(f[0])] = {"ppid": int(f[1]), "uid": int(f[2]), "start": "_".join(f[4:9])}
        except ValueError:
            continue
    return t


def proc_info(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 1:
        return None
    try:
        raw = subprocess.run(["ps", "-o", "stat=,uid=,lstart=", "-p", str(pid)], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=dict(os.environ, TZ="UTC", LC_ALL="C")).stdout
    except OSError:
        return None
    f = raw.decode("ascii", "replace").split()
    if len(f) < 7 or f[0].startswith("Z"):
        return None
    try:
        return {"uid": int(f[1]), "start": "_".join(f[2:7])}
    except ValueError:
        return None


def lstart_of(pid):
    i = proc_info(pid)
    return i["start"] if i else ""


def same_process(pid, start, uid):
    """Is pid still the process recorded with this start time and UID? Never true for pid <= 1."""
    if not start or uid is None:
        return False
    i = proc_info(pid)
    return bool(i) and i["start"] == start and i["uid"] == int(uid)


def ancestors():
    """This process and every process above it: never a signal target."""
    t, p, seen = ps_table(), os.getpid(), set()
    while p and p > 1 and p not in seen:
        seen.add(p)
        p = t.get(p, {}).get("ppid", 0)
    return seen


def key(pid, start):
    return "%s:%s" % (pid, start)


def snapshot_owned(cli, known, table, t=None):
    """Enroll live descendants of the verified CLI (or of an enrolled descendant whose identity still
    matches) into known, keyed pid:start. Entries stay once seen; alive is refreshed. Returns known."""
    t = t if t is not None else now()
    uid = cli["uid"]
    live = {}
    c = table.get(cli["pid"])
    if c and c["start"] == cli["start"] and c["uid"] == uid:
        live[cli["pid"]] = 0
    for e in known.values():
        i = table.get(e["pid"])
        e["alive"] = bool(i and i["start"] == e["start"] and i["uid"] == e["uid"])
        if e["alive"]:
            e["last_seen"] = t
            live[e["pid"]] = e["depth"]
    grew = True
    while grew:
        grew = False
        for pid, i in table.items():
            if pid in live or i["uid"] != uid or i["ppid"] not in live or pid <= 1:
                continue
            k = key(pid, i["start"])
            if k in known:
                continue
            d = live[i["ppid"]] + 1
            known[k] = {"pid": pid, "start": i["start"], "uid": i["uid"], "ppid": i["ppid"], "depth": d,
                        "source": "ancestry", "first_seen": t, "last_seen": t, "alive": True}
            live[pid] = d
            grew = True
    return known


def signal_verified(pid, start, uid, sig, protect):
    """One signal to one verified PID. → sent | gone | mismatch | protected."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return "mismatch"
    if pid <= 1 or pid in protect:
        return "protected"
    if not same_process(pid, start, uid):
        return "mismatch" if proc_info(pid) else "gone"
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        return "gone"
    except PermissionError:
        return "mismatch"
    return "sent"


def wait_gone(procs, sec):
    end = time.monotonic() + sec
    while True:
        alive = [p for p in procs if same_process(p["pid"], p["start"], p["uid"])]
        if not alive or time.monotonic() >= end:
            return alive
        time.sleep(0.05)


def brief_proc(p):
    return {"pid": p["pid"], "start": p["start"], "role": p.get("role", "descendant")}


# ---------------------------------------------------------------- argv and environment

def norm_opts(agent, model, effort):
    model, effort = model or "", effort or ""
    if model in ("default", "-"):
        model = ""
    if effort in ("-",):
        effort = ""
    if model and not MODEL_RE.match(model):
        raise Fail(EX_INVALID, "bad model name: %r" % model)
    if effort and not EFFORT_RE.match(effort):
        raise Fail(EX_INVALID, "bad effort: %r" % effort)
    if agent == "opencode":
        effort = ""
    if agent == "agy" and AGY_EFFORT_RE.search(model):
        effort = ""
    return model, effort


def check_session(agent, sid):
    if not isinstance(sid, str):
        return False
    return bool(OC_ID_RE.match(sid) if agent == "opencode" else UUID_RE.match(sid))


def build_argv(agent, model, effort, prompt, session=None, resume=False, settings=None):
    """The fixed argv for one invocation; every placeholder one argument, no shell."""
    if agent not in AGENTS:
        raise Fail(EX_INVALID, "headless supports claude, codex, opencode and agy, not %r: "
                               "use a custom host for other agents" % (agent,))
    model, effort = norm_opts(agent, model, effort)
    if session is not None or agent == "claude" or resume:
        if not check_session(agent, session):
            raise Fail(EX_REFUSED, "no usable %s session id: resume unavailable" % agent)
    if settings and agent != "claude":
        raise Fail(EX_INVALID, "--settings is for a Claude worker only")
    if "fable" in re.sub(r"\[.*", "", model).lower() and not settings:
        raise Fail(EX_INVALID, "refused: fable without authorization")
    if agent == "claude":
        a = ["claude", "--dangerously-skip-permissions", "--permission-prompts", "none"]
        a += ["--model", model] if model else []
        a += ["--effort", effort] if effort else []
        a += ["--settings", settings] if settings else []
        a += ["-p", "--output-format", "stream-json", "--verbose"]
        a += ["--resume", session] if resume else ["--session-id", session]
        return a + ["--", prompt]
    if agent == "codex":
        a = ["codex", "--no-daemon", "exec"] + (["resume"] if resume else [])
        a += ["--json", "--dangerously-bypass-approvals-and-sandbox", "--dangerously-bypass-hook-trust"]
        a += ["-m", model] if model else []
        a += ["-c", "model_reasoning_effort=%s" % effort] if effort else []
        return a + ["--"] + ([session] if resume else []) + [prompt]
    if agent == "opencode":
        a = ["opencode", "run", "--format", "json", "--agent", "build", "--auto"]
        a += ["-m", model] if model else []
        a += ["--session", session] if resume else []
        return a + ["--", prompt]
    a = ["agy", "--dangerously-skip-permissions"]
    a += ["--model", model] if model else []
    a += ["--effort", effort] if effort else []
    a += ["--output-format", "stream-json"]
    a += ["--conversation", session] if resume else []
    return a + ["-p", prompt]


def show_argv(argv, prompt):
    return " ".join("<prompt>" if x == prompt else (x if re.match(r"^[A-Za-z0-9_./:=@\[\]-]+$", x) else repr(x))
                    for x in argv)


def child_env(base, run, cur, inv, gen, scratch):
    env = dict(base)
    for k in list(env):
        if k in SCRUB_ENV or k.startswith("JARVIS_HEADLESS_"):
            del env[k]
    for k in FABLE_VARS:
        if "fable" in env.get(k, "").lower():
            del env[k]
    env.update({"JARVIS_ROLE": "worker", "JARVIS_BRIEF": cur["brief"], "JARVIS_RUN": run,
                "JARVIS_HEADLESS_INVOCATION": str(inv), "JARVIS_HEADLESS_GENERATION": gen,
                "JARVIS_HEADLESS_EVENTS": "1", "JARVIS_HEADLESS_SCRATCH": scratch})
    if cur.get("cwd"):
        env["PWD"] = cur["cwd"]   # a worker worktree: the CLI starts there, and a shell it runs trusts PWD
    if "DISABLE_PROMPT_CACHING" in base:
        cache = "DISABLE_PROMPT_CACHING (user)"
    else:
        env["FORCE_PROMPT_CACHING_5M"] = "1"
        cache = "FORCE_PROMPT_CACHING_5M=1"
    return env, cache


# ---------------------------------------------------------------- events

def append_event(state, slug, kind, run, detail, inv, gen):
    """One row of events/<slug>.jsonl, one write to an O_APPEND file, key order t,kind,run,detail,
    invocation,generation."""
    if not SLUG_RE.match(slug or ""):
        return
    d = os.path.join(state, "events")
    with contextlib.suppress(FileExistsError):
        os.mkdir(d, 0o755)
    if os.path.islink(d):
        return
    row = json.dumps({"t": now(), "kind": kind, "run": run, "detail": one_line(detail), "invocation": inv,
                      "generation": gen}, separators=(",", ":"))
    with contextlib.suppress(OSError):
        append_file(os.path.join(d, slug + ".jsonl"), (row + "\n").encode("utf-8"))


# ---------------------------------------------------------------- stream normalization
# Each normalizer takes one parsed stdout record and the invocation's stream state and returns
# a list of ("log", text), ("stop", detail) and ("tm", payload) actions (a telemetry event, see
# below). st keys: agent, session (bound or
# allocated), session_bad, session_error, result (recognized), status, error, diagnostics,
# usage, cost, warnings, last_text, agy_buf.

def new_stream(agent, session=None):
    return {"agent": agent, "session": session, "session_bad": False, "session_error": None, "result": False,
            "status": None, "error": None, "diagnostics": [], "usage": [], "cost": None, "warnings": [],
            "last_text": "", "agy_buf": "", "unknown": 0}


def warn(st, text):
    if len(st["warnings"]) < 50:
        st["warnings"].append(one_line(text, 300))
    return ("log", "[warning] " + text)


def diag(st, kind, source, text):
    text = one_line(text, 500)
    if kind == "error" and QUOTA_RE.search(text):
        kind = "quota"
    if len(st["diagnostics"]) < 50:
        st["diagnostics"].append({"kind": kind, "source": source, "text": text, "t": now()})
    return ("log", "[%s] %s" % (kind, text))


def usage(st, u):
    if u is not None and len(st["usage"]) < 50:
        st["usage"].append(u)


# ---------------------------------------------------------------- telemetry
# A ("tm", payload) action is one event for jarvis-telemetry.py, which the Supervisor signs with
# this run, invocation and generation and emits in process (Supervisor.tm). Only ids, counts and
# allowlisted codes go in: never a prompt, a message or an error's text.

TM_TOKEN = re.compile(r"[A-Za-z0-9_.:@%+/-]{1,256}")
TM_CODES = ("RESOURCE_EXHAUSTED", "insufficient_quota", "quota_exceeded", "credits_exhausted", "rate_limit_exceeded",
            "RATE_LIMITED", "TOO_MANY_REQUESTS")
TM_QUOTA = ("RESOURCE_EXHAUSTED", "insufficient_quota", "quota_exceeded")
TM_TOKENS = (("input_tokens", ("input_tokens", "inputTokens", "input", "promptTokenCount")),
             ("output_tokens", ("output_tokens", "outputTokens", "output", "candidatesTokenCount")),
             ("cache_read_tokens", ("cache_read_input_tokens", "cached_input_tokens", "cacheReadTokens",
                                    "cachedContentTokenCount")),
             ("cache_write_tokens", ("cache_creation_input_tokens", "cacheWriteTokens")),
             ("reasoning_tokens", ("reasoning_output_tokens", "reasoning", "reasoningTokens", "thoughtsTokenCount")))
TM_ACTIVITY_SEC = 30    # claude.activity (request) at most this often


def tm_tok(v):
    return v if isinstance(v, str) and TM_TOKEN.fullmatch(v) else None


def tm_count(v):
    return v if type(v) is int and v >= 0 else None


def tm_turn(transition):
    return ("tm", {"transition": transition})


def tm_activity(kind):
    return ("tm", {"event": "claude.activity", "activity": {"kind": kind, "evidence_at_ms": int(time.time() * 1000)}})


def tm_limit(st, text="", status=None, code=None, native=None):
    """One observation per error event; native request identity lets readers dedup.
    The text is only searched for allowlisted codes, never sent to telemetry."""
    low = str(text or "").lower()
    native = native if isinstance(native, dict) else {}
    objects, pending = [], [native]
    for _ in range(5):
        objects.extend(pending)
        pending = [obj[key] for obj in pending for key in ("error", "data", "result")
                   if isinstance(obj.get(key), dict)]
    for obj in reversed(objects):
        status = status or tm_count(obj.get("status_code")) or tm_count(obj.get("statusCode"))
        if code is None and obj.get("code") in TM_CODES:
            code = obj["code"]
    code = code or next((c for c in TM_CODES if c.lower() in low), None) \
        or ("TOO_MANY_REQUESTS" if "too many requests" in low or status == 429 else
            "RATE_LIMITED" if re.search(r"rate.?limit", low) else None)
    if code not in TM_CODES:
        return []
    kind = "quota" if code in TM_QUOTA else "credits" if code == "credits_exhausted" else "rate"
    payload = {"event": "provider.limit", "observed_at_ms": int(time.time() * 1000), "limit": {
        "kind": kind, "code": code, "status_code": tm_count(status) or None, "evidence": "structured"}}
    if tm_tok(native.get("turn_id")):
        payload["turn_id"] = native["turn_id"]
    mod = tm_module()
    if mod is not None:
        mod.apply_limit_input(payload, mod.limit_input(*reversed(objects)), payload["observed_at_ms"])
    return [("tm", payload)]


def tm_recovered(st):
    payload = {"event": "provider.recovered"}
    for key in ("model", "provider"):
        if st.get("tm_" + key):
            payload[key] = st["tm_" + key]
    if payload.get("model"):
        payload["model_source"] = "observed"
    return ("tm", payload)


def tm_success(st, *sources):
    """Observe the successful response's route before emitting its recovery."""
    for obj in sources:
        if isinstance(obj, dict):
            model = obj.get("model") or obj.get("modelName") or obj.get("modelID")
            provider = obj.get("provider") or obj.get("providerID")
            if tm_tok(model) or tm_tok(provider):
                return tm_model(st, model, provider) + [tm_recovered(st)]
    return [tm_recovered(st)]


def tm_usage(u, scope, mode, unit=None, usd=None):
    """usage.observed from a CLI's token counts (snake or camel case; opencode's cache.read/write)."""
    if not isinstance(u, dict):
        return []
    out = {}
    for key, names in TM_TOKENS:
        v = next((tm_count(u[n]) for n in names if tm_count(u.get(n)) is not None), None)
        if v is not None:
            out[key] = v
    cache = u.get("cache") if isinstance(u.get("cache"), dict) else {}
    for key, n in (("cache_read_tokens", "read"), ("cache_write_tokens", "write")):
        if key not in out and tm_count(cache.get(n)) is not None:
            out[key] = cache[n]
    if type(usd) in (int, float) and usd >= 0 and usd == usd and usd != float("inf"):
        out.update(usd=float(usd), usd_basis="cli_reported")
    if not out:
        return []
    out.update(scope=scope, mode=mode, unit_id=tm_tok(unit))
    return [("tm", {"event": "usage.observed", "usage": out})]


_TM = {}


def tm_module():
    """jarvis-telemetry.py, from beside this file, loaded once (no bytecode written); None when it can't be."""
    if "mod" not in _TM:
        _TM["mod"] = None
        try:
            import importlib.util
            sys.dont_write_bytecode = True
            spec = importlib.util.spec_from_file_location(
                "jarvis_telemetry", os.path.join(os.path.dirname(os.path.abspath(__file__)), "jarvis-telemetry.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _TM["mod"] = mod
        except Exception:  # noqa: BLE001 (telemetry never fails the supervisor)
            pass
    return _TM["mod"]


def tm_spawned(run):
    """The run record's original spawned: epoch (handoffs/.jarvis/runs/<run>), else None."""
    try:
        with open(os.path.join(run.state, "runs", run.id), encoding="utf-8") as f:
            for line in f:
                if line.startswith("spawned: "):
                    v = line[len("spawned: "):].strip()
                    return int(v) if v.isdigit() else None
    except (OSError, UnicodeError, ValueError):
        pass
    return None


def tm_model(st, model, provider=None):
    """model.observed when the stream names a new model/provider route."""
    model, provider = tm_tok(model), tm_tok(provider)
    if st["agent"] == "opencode" and model and "/" in model and provider is None:
        provider = model.split("/", 1)[0]
    if not model and not provider:
        return []
    if model == st.get("tm_model") and provider == st.get("tm_provider"):
        return []
    st["tm_model"], st["tm_provider"] = model, provider
    payload = {"event": "model.observed", "model": model, "model_source": "observed"}
    if provider:
        payload["provider"] = provider
    return [("tm", payload)]


def bind_session(st, sid, source, keep_allocated=False):
    """Bind the root session/conversation id. Malformed or contradictory → resume unavailable (or,
    for Claude's allocated id, a telemetry warning only)."""
    acts = []
    if sid is None:
        return acts
    if not check_session(st["agent"], sid):
        if keep_allocated:
            return [warn(st, "malformed session id in %s ignored" % source)]
        st["session_bad"], st["session_error"] = True, "malformed session id in %s" % source
        return [warn(st, st["session_error"] + ": resume unavailable")]
    if st["session"] is None and not keep_allocated:
        st["session"] = sid
    elif st["session"] != sid:
        if keep_allocated:
            return [warn(st, "%s names another session than the allocated one; keeping the allocated id" % source)]
        st["session_bad"], st["session_error"] = True, "contradictory session ids (%s)" % source
        acts.append(warn(st, st["session_error"] + ": resume unavailable"))
    return acts


def text_lines(text):
    return [("log", line[:RENDER_MAX]) for line in str(text).splitlines() if line.strip()]


def tool_line(name, detail=""):
    return ("log", ("[tool] %s%s" % (name, (": " + one_line(detail, 300)) if detail else ""))[:RENDER_MAX])


def normalize_claude(rec, st):
    acts, typ = [], rec.get("type")
    if typ == "system":
        if rec.get("subtype") == "init" and rec.get("session_id") is not None:
            acts += bind_session(st, rec.get("session_id"), "system init", keep_allocated=True)
        if rec.get("subtype") == "init":
            acts += [tm_turn("working")] + tm_model(st, rec.get("model"))
        return acts
    if rec.get("parent_tool_use_id"):
        return acts                      # a subagent's message: raw only
    if typ == "assistant":
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        for c in msg.get("content") or []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "text":
                st["last_text"] = c.get("text") or st["last_text"]
                acts += text_lines(c.get("text", ""))
            elif c.get("type") == "tool_use":
                inp = c.get("input") if isinstance(c.get("input"), dict) else {}
                acts.append(tool_line(c.get("name", "?"), inp.get("command") or inp.get("file_path")
                                      or inp.get("description") or inp.get("pattern") or ""))
        if rec.get("error"):
            acts.append(diag(st, "error", "assistant", rec.get("error")))
            code = {"rate_limit": "RATE_LIMITED", "billing_error": "credits_exhausted"}.get(
                rec["error"] if isinstance(rec["error"], str) else None)
            acts += tm_limit(st, rec.get("error"), code=code, native=rec)
        acts += tm_model(st, msg.get("model"), msg.get("provider"))
        t = time.monotonic()
        if t - st.get("tm_activity", -TM_ACTIVITY_SEC) >= TM_ACTIVITY_SEC:
            st["tm_activity"] = t
            acts.append(tm_activity("request"))
        return acts
    if typ == "user":
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        for c in msg.get("content") or [] if isinstance(msg.get("content"), list) else []:
            if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("is_error"):
                body = c.get("content")
                if isinstance(body, list):
                    body = " ".join(x.get("text", "") for x in body if isinstance(x, dict))
                acts.append(("log", "[tool result] error: %s" % one_line(body or "", 300)))
        return acts
    if typ == "result":
        st["result"] = True
        st["status"] = rec.get("subtype")
        if rec.get("session_id") is not None:
            acts += bind_session(st, rec.get("session_id"), "result", keep_allocated=True)
        if rec.get("is_error") or str(rec.get("subtype", "")).startswith("error"):
            st["error"] = one_line(rec.get("result") or rec.get("subtype") or "error", 500)
            acts.append(diag(st, "error", "result", st["error"]))
        for d in rec.get("permission_denials") or []:
            name = d.get("tool_name", "?") if isinstance(d, dict) else d
            acts.append(diag(st, "permission", "result", "permission denied: %s" % name))
        u = {k: rec[k] for k in ("usage", "total_cost_usd", "num_turns", "duration_ms", "modelUsage") if k in rec}
        usage(st, u or None)
        if "total_cost_usd" in rec:
            st["cost"] = rec["total_cost_usd"]
        acts += [tm_turn("stop"), tm_activity("completion")]
        acts += tm_usage(rec.get("usage"), "invocation", "cumulative", usd=rec.get("total_cost_usd"))
        if not (rec.get("is_error") or str(rec.get("subtype", "")).startswith("error")):
            acts += tm_success(st, rec)
        else:
            acts += tm_limit(st, st["error"], native=rec)
        text = rec.get("result") if isinstance(rec.get("result"), str) else ""
        acts.append(("log", "[result] %s" % (st["status"] or "?")))
        acts.append(("stop", text or st["last_text"]))
        return acts
    st["unknown"] += 1
    return acts


def normalize_codex(rec, st):
    acts, typ = [], rec.get("type")
    if typ == "thread.started":
        return bind_session(st, rec.get("thread_id"), "thread.started")
    if typ in ("item.started", "item.updated", "item.completed"):
        it = rec.get("item") if isinstance(rec.get("item"), dict) else {}
        kind, done = it.get("type"), typ == "item.completed"
        if kind == "agent_message" and done:
            st["last_text"] = it.get("text") or st["last_text"]
            acts += text_lines(it.get("text", "")) + tm_model(st, it.get("model"), it.get("provider"))
        elif kind == "command_execution":
            if typ == "item.started":
                acts.append(tool_line("shell", it.get("command", "")))
            elif done:
                acts.append(("log", "[tool result] exit %s" % it.get("exit_code")))
        elif kind == "file_change" and done:
            paths = [c.get("path", "?") for c in it.get("changes") or [] if isinstance(c, dict)]
            acts.append(tool_line("edit", ", ".join(paths)))
        elif kind == "mcp_tool_call" and typ == "item.started":
            acts.append(tool_line("mcp", "%s/%s" % (it.get("server", "?"), it.get("tool", "?"))))
        elif kind == "web_search" and typ == "item.started":
            acts.append(tool_line("web_search", it.get("query", "")))
        elif kind == "error":
            acts.append(diag(st, "error", "item", it.get("message", "error")))
        return acts
    if typ == "turn.completed":
        st["result"], st["status"] = True, "completed"
        usage(st, rec.get("usage"))
        st["tm_turns"] = st.get("tm_turns", 0) + 1
        acts += [tm_turn("stop")] + tm_usage(rec.get("usage"), "turn", "delta", "turn-%d" % st["tm_turns"])
        acts += tm_success(st, rec)
        acts.append(("log", "[result] turn completed"))
        acts.append(("stop", st["last_text"]))
        return acts
    if typ == "turn.failed":
        err = rec.get("error") if isinstance(rec.get("error"), dict) else {"message": rec.get("error")}
        st["result"], st["status"] = True, "failed"
        st["error"] = one_line(err.get("message") or "turn failed", 500)
        acts.append(diag(st, "error", "turn.failed", st["error"]))
        st["tm_turns"] = st.get("tm_turns", 0) + 1
        return acts + [tm_turn("stop")] + tm_limit(st, st["error"], native=rec)
    if typ == "error":
        st["error"] = one_line(rec.get("message") or "error", 500)
        acts.append(diag(st, "error", "error", st["error"]))
        return acts + tm_limit(st, st["error"], native=rec)
    if typ == "turn.started":
        return [tm_turn("working")]
    st["unknown"] += 1
    return acts


def normalize_opencode(rec, st):
    acts = []
    if "sessionID" in rec:
        acts += bind_session(st, rec.get("sessionID"), "sessionID")
    typ = rec.get("type")
    part = rec.get("part") if isinstance(rec.get("part"), dict) else {}
    if typ == "text":
        st["last_text"] = part.get("text") or st["last_text"]
        acts += text_lines(part.get("text", ""))
    elif typ == "tool_use":
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        acts.append(tool_line(part.get("tool", "?"), state.get("title") or ""))
        if state.get("status") == "error":
            acts.append(("log", "[tool result] error: %s" % one_line(state.get("error", ""), 300)))
    elif typ == "step_start":
        pass
    elif typ == "step_finish":
        # a step, not the turn: another may follow; only the process's exit ends the invocation
        usage(st, {k: part[k] for k in ("tokens", "cost") if k in part} or None)
        st["tm_steps"] = st.get("tm_steps", 0) + 1
        acts += tm_usage(part.get("tokens"), "step", "delta", tm_tok(part.get("id")) or "step-%d" % st["tm_steps"],
                         usd=part.get("cost"))
        acts.append(("log", "[step finished]"))
    elif typ == "error":
        e = rec.get("error") if isinstance(rec.get("error"), dict) else {"name": rec.get("error")}
        data = e.get("data") if isinstance(e.get("data"), dict) else {}
        st["error"] = one_line("%s: %s" % (e.get("name", "error"), data.get("message", "")), 500)
        acts.append(diag(st, "error", "error", st["error"]))
        code = data.get("statusCode")
        if code == 429:
            acts += tm_limit(st, data.get("message"), 429, native=rec)
    else:
        st["unknown"] += 1
    return acts


def agy_flush(st):
    acts = text_lines(st["agy_buf"])
    st["agy_buf"] = ""
    return acts


def normalize_agy(rec, st):
    acts, typ = [], rec.get("event", rec.get("type"))
    sub = any(rec.get(k) for k in ("parent_conversation_id", "parent_id", "subagent", "subagent_id"))
    if typ == "init":
        if not sub:
            acts += bind_session(st, rec.get("conversation_id"), "init") + [tm_turn("working")]
        return acts
    if typ == "step_update":
        if sub:
            return acts
        delta = rec.get("text_delta")
        for k in ("step", "update", "delta"):
            if delta is None and isinstance(rec.get(k), dict):
                delta = rec[k].get("text_delta")
        if isinstance(delta, str):
            st["agy_buf"] += delta
            st["last_text"] += delta
            if "\n" in st["agy_buf"]:
                head, st["agy_buf"] = st["agy_buf"].rsplit("\n", 1)
                acts += text_lines(head)
        step = rec.get("step") if isinstance(rec.get("step"), dict) else {}
        tool = rec.get("tool") or step.get("tool")
        if isinstance(tool, str):
            acts += agy_flush(st) + [tool_line(tool)]
        return acts
    if typ == "result":
        if sub:
            return acts
        acts += agy_flush(st)
        r = rec.get("result") if isinstance(rec.get("result"), dict) else {}
        cid = rec.get("conversation_id", r.get("conversation_id"))
        if cid is not None:
            acts += bind_session(st, cid, "result")
        st["result"], st["status"] = True, r.get("status") or rec.get("status") or "?"
        err = r.get("error") or rec.get("error")
        if err or str(st["status"]).lower() in ("error", "failed", "failure"):
            if isinstance(err, dict):
                err = err.get("message") or json.dumps(err)
            st["error"] = one_line(err or st["status"], 500)
            acts.append(diag(st, "error", "result", st["error"]))
        u = r.get("usage", rec.get("usage"))
        if u is not None:
            st["usage"] = [u]           # cumulative: the last one stands, never a sum
        acts += [tm_turn("stop")] + tm_usage(u, "invocation", "cumulative")
        failed = bool(err) or str(st["status"]).lower() in ("error", "failed", "failure")
        acts += tm_limit(st, st["error"], native=rec) if failed else tm_success(st, r, rec)
        resp = r.get("response") if isinstance(r.get("response"), str) else ""
        acts.append(("log", "[result] %s" % st["status"]))
        acts.append(("stop", resp or st["last_text"]))
        return acts
    if typ == "error":
        st["error"] = one_line(rec.get("message") or rec.get("error") or "error", 500)
        acts.append(diag(st, "error", "error", st["error"]))
        return acts + tm_limit(st, st["error"], native=rec)
    st["unknown"] += 1
    return acts


NORMALIZERS = {"claude": normalize_claude, "codex": normalize_codex, "opencode": normalize_opencode,
               "agy": normalize_agy}


class Tail(object):
    """Reads new bytes of a growing file as whole lines; a line over LINE_LIMIT is cut, never buffered."""

    def __init__(self, path):
        self.path, self.off, self.buf, self.skip = path, 0, b"", False

    def read(self, budget=8 << 20):
        lines = []
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return lines
        try:
            os.lseek(fd, self.off, os.SEEK_SET)
            while budget > 0:
                chunk = os.read(fd, min(256 << 10, budget))
                if not chunk:
                    break
                self.off += len(chunk)
                budget -= len(chunk)
                self.buf += chunk
                while True:
                    i = self.buf.find(b"\n")
                    if i < 0:
                        break
                    line, self.buf = self.buf[:i], self.buf[i + 1:]
                    if self.skip:
                        self.skip = False
                    elif len(line) > LINE_LIMIT:
                        lines.append((line[:200], True))
                    else:
                        lines.append((line, False))
                if len(self.buf) > LINE_LIMIT:
                    if not self.skip:
                        lines.append((self.buf[:200], True))
                    self.skip, self.buf = True, b""
        finally:
            os.close(fd)
        return lines

    def rest(self):
        line, self.buf = self.buf, b""
        return [] if self.skip or not line else [(line, False)]


def render_stdout(line, cut, st):
    if cut:
        return [warn(st, "stdout line over 1 MiB not parsed (raw file kept): %s…"
                     % one_line(line.decode("utf-8", "replace"), 80))]
    if not line.strip():
        return []
    try:
        rec = json.loads(line.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return [("log", "[stdout] " + one_line(line.decode("utf-8", "replace"), RENDER_MAX))]
    if not isinstance(rec, dict):
        st["unknown"] += 1
        return []
    try:
        return NORMALIZERS[st["agent"]](rec, st)
    except Exception as e:          # a record of a shape no normalizer expected: data, never fatal
        return [warn(st, "unparsed %s record (%s)" % (st["agent"], type(e).__name__))]


# ---------------------------------------------------------------- prepare / activate / abort

def read_prompt(a):
    if a.prompt_file:
        try:
            with open(a.prompt_file, "rb") as f:
                p = f.read().decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise Fail(EX_INVALID, "can't read --prompt-file: %s" % e)
    elif a.prompt is not None:
        p = a.prompt
    else:
        raise Fail(EX_INVALID, "prepare needs --prompt or --prompt-file")
    if not p.strip() or "\x00" in p:
        raise Fail(EX_INVALID, "empty prompt or NUL in it")
    for att in a.attach or []:
        p += " Read this attached file first: %s" % att
    return p


def worktree_cwd(root, cwd):
    """--cwd: a worker's own git worktree of this checkout, as its physical path. Only a linked worktree git
    lists for root, whose manifest root/handoffs/.jarvis/worktrees/<its name>/owner is a regular file of ours
    (schema jarvis-worktree-1) naming root, it and root's common git dir, as lib/worktree.sh's wt_find."""
    t = os.path.realpath(cwd)

    def no(why):
        return Fail(EX_INVALID, "--cwd %s isn't a worker worktree of %s: %s" % (cwd, root, why))
    if not os.path.isabs(cwd) or not os.path.isdir(t):
        raise no("give the tree's absolute path, an existing folder")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        common = subprocess.run(["git", "-C", root, "rev-parse", "--git-common-dir"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        listed = subprocess.run(["git", "-C", root, "worktree", "list", "--porcelain"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
    except OSError:
        raise no("git can't be run")
    if common.returncode or listed.returncode:
        raise no("git can't list the checkout's worktrees")
    common = os.path.realpath(os.path.join(root, common.stdout.decode("utf-8", "surrogateescape").strip()))
    trees = [os.path.realpath(l[9:]) for l in listed.stdout.decode("utf-8", "surrogateescape").splitlines()
             if l.startswith("worktree ")]
    if t not in trees[1:]:   # the first is the main worktree
        raise no("git doesn't list it as a linked worktree of the checkout")
    f = os.path.join(root, "handoffs", ".jarvis", "worktrees", os.path.basename(t), "owner")
    try:
        fd = os.open(f, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise no("no manifest of it in the checkout (a regular file, not a symlink)")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise no("its manifest isn't a regular file of yours")
        with os.fdopen(fd, "rb") as h:
            fd = None
            text = h.read(65536).decode("utf-8", "surrogateescape")
    finally:
        if fd is not None:
            os.close(fd)
    m = {}
    for line in text.splitlines():
        k, sep, v = line.partition(": ")
        if sep and k not in m:
            m[k] = v
    for k, want in (("schema", WT_SCHEMA), ("root", root), ("tree", t), ("common", common)):
        if m.get(k) != want:
            raise no("its manifest doesn't name %s %s" % (k, want))
    if m.get("phase") in ("removing", "removed"):
        raise no("its manifest says it is %s" % m["phase"])
    return t


def prepare_wait_sec():
    try:
        return max(0.2, float(os.environ.get("JARVIS_HEADLESS_PREPARE_SEC", "10")))
    except ValueError:
        return 10.0


def prepare(a):
    root = phys_root(a.root)
    prompt = read_prompt(a)
    if a.settings and (not os.path.isabs(a.settings) or not os.path.isfile(a.settings)):
        raise Fail(EX_INVALID, "--settings must name an existing file by absolute path")
    if a.run:
        run = Run(root, a.run)
        with lifecycle_lock(run.dir):
            cur = run.current()
            if a.agent is not None and a.agent != cur["agent"]:
                raise Fail(EX_INVALID, "a resume keeps the run's agent; start a new attempt to change it")
            if a.cwd is not None and os.path.realpath(a.cwd) != cur.get("cwd"):
                raise Fail(EX_INVALID, "a resume keeps the run's folder; start a new attempt to change it")
            if (a.model, a.effort) != (None, None) and norm_opts(
                    cur["agent"], cur["model"] if a.model is None else a.model,
                    cur["effort"] if a.effort is None else a.effort) != (cur["model"], cur["effort"]):
                raise Fail(EX_INVALID, "a resume keeps the run's model and effort; start a new attempt to change them")
            why, code = resume_blocker(run, cur)
            if why:
                raise Fail(code, "%s: resume refused: %s" % (run.id, why))
            n = max(run.inv_numbers() + [cur["invocation"]]) + 1
            gen = secrets.token_hex(8)
            prior = {k: cur.get(k) for k in cur}
            d = run.inv_dir(n, create=True)
            scratch = safe_dir(os.path.join(d, "scratch"), True)
            argv = build_argv(cur["agent"], cur["model"], cur["effort"], prompt + TRAILER % scratch,
                              cur["native_session"], resume=True, settings=a.settings)
            exe = shutil.which(argv[0])
            if not exe:
                raise Fail(EX_INVALID, "no %s on PATH" % argv[0])
            write_request(run, n, gen, cur, argv, exe, prompt, a.settings, True, prior, scratch)
            cur.update(invocation=n, generation=gen, phase="starting", started=None, ended=None, exit_code=None,
                       signal=None, interrupt_requested=None)
            run.save(cur)
    else:
        if a.agent not in AGENTS:
            raise Fail(EX_INVALID, "headless supports claude, codex, opencode and agy, not %r: "
                                   "use a custom host for other agents" % (a.agent,))
        if not a.brief or "\n" in a.brief:
            raise Fail(EX_INVALID, "prepare needs --brief")
        slug = os.path.basename(a.brief)
        slug = slug[:-3] if slug.endswith(".md") else slug
        if not SLUG_RE.match(slug):
            raise Fail(EX_INVALID, "brief name can't make an event file: %r" % a.brief)
        model, effort = norm_opts(a.agent, a.model, a.effort)
        cwd = worktree_cwd(root, a.cwd) if a.cwd is not None else None
        session = str(uuid.uuid4()) if a.agent == "claude" else None
        build_argv(a.agent, model, effort, prompt, session, settings=a.settings)   # refuse before any write
        exe = shutil.which(a.agent)
        if not exe:
            raise Fail(EX_INVALID, "no %s on PATH" % a.agent)
        safe_dir(os.path.join(safe_dir(os.path.join(root, "handoffs", ".jarvis"), True), "headless"), True)
        for _ in range(20):
            rid = "hl-" + secrets.token_hex(8)
            try:
                os.mkdir(os.path.join(root, "handoffs", ".jarvis", "headless", rid), 0o700)
                break
            except FileExistsError:
                continue
        else:
            raise Fail(EX_FAIL, "can't reserve a run id")
        run = Run(root, rid)
        n, gen = 1, secrets.token_hex(8)
        with lifecycle_lock(run.dir):
            cur = {"schema": SCHEMA, "run": rid, "root": root, "agent": a.agent, "brief": a.brief, "slug": slug,
                   "model": model, "effort": effort, "invocation": n, "generation": gen, "native_session": session,
                   "session_error": None, "phase": "starting", "created": now(), "started": None, "ended": None,
                   "exit_code": None, "signal": None, "interrupt_requested": None, "closed": None}
            if cwd:
                cur["cwd"] = cwd
            d = run.inv_dir(n, create=True)
            scratch = safe_dir(os.path.join(d, "scratch"), True)
            argv = build_argv(a.agent, model, effort, prompt + TRAILER % scratch, session, settings=a.settings)
            write_request(run, n, gen, cur, argv, exe, prompt, a.settings, False, None, scratch)
            run.save(cur)
    sup = spawn_supervisor(run, n, gen, cur.get("cwd") or run.root)
    out({"ok": True, "run": run.id, "invocation": n, "generation": gen, "session": cur["native_session"],
         "supervisor_pid": sup["pid"], "supervisor_start": sup["start"], "scratch": scratch,
         "log": run.path("log.txt"), "command": show_argv(argv, argv[-1])})
    return EX_OK


def write_request(run, n, gen, cur, argv, exe, prompt, settings, resume, prior, scratch):
    d = run.inv_dir(n)
    atomic_json(os.path.join(d, "request.json"), {
        "schema": SCHEMA, "run": run.id, "invocation": n, "generation": gen, "agent": cur["agent"],
        "model": cur["model"], "effort": cur["effort"], "resume": resume, "settings": settings, "argv": argv,
        "executable": exe, "prompt": prompt, "prior": prior, "created": now()})
    atomic_json(os.path.join(d, "owner.json"), {
        "schema": SCHEMA, "run": run.id, "invocation": n, "generation": gen, "root": run.root,
        "uid": os.getuid(), "supervisor_pid": None, "supervisor_start": None, "cli_pid": None,
        "cli_start": None, "cli_pgid": None, "scratch": scratch,
        "activation_deadline": time.time() + prepare_wait_sec()})


def spawn_supervisor(run, n, gen, cwd):
    d = run.inv_dir(n)
    log = os.open(os.path.join(d, "supervisor.log"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        p = subprocess.Popen([sys.executable, "-I", "-B", os.path.realpath(__file__), "supervise", "--root", run.root,
                              "--run", run.id, "--invocation", str(n), "--generation", gen],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log, cwd=cwd,
                             close_fds=True, start_new_session=True)
    finally:
        os.close(log)
    end = time.monotonic() + 10
    while time.monotonic() < end:
        o = read_json(os.path.join(d, "owner.json"), {})
        if o.get("generation") == gen and o.get("supervisor_pid") == p.pid and o.get("supervisor_start"):
            return {"pid": p.pid, "start": o["supervisor_start"]}
        if p.poll() is not None:
            break
        time.sleep(0.02)
    if p.poll() is None:
        p.kill()            # our own child, by its handle
        p.wait()
    restore_after_abort(run, n, gen, "launch_failed", "the supervisor did not start")
    raise Fail(EX_FAIL, "%s: the supervisor did not start (see %s)" % (run.id, os.path.join(d, "supervisor.log")))


def restore_after_abort(run, n, gen, status, note):
    """Under the lock: an unstarted invocation is cancelled. Initial → run closed; resume → as before."""
    with lifecycle_lock(run.dir):
        cur = run.current()
        if cur.get("generation") != gen:
            return False
        req = read_json(os.path.join(run.inv_dir(n), "request.json"), {})
        if req.get("prior"):
            prior = req["prior"]
            prior["schema"], prior["run"], prior["root"] = SCHEMA, run.id, run.root
            if cur.get("phase") == "closing":
                prior["phase"] = "closing"
            run.save(prior)
        else:
            cur.update(phase="closing" if cur.get("phase") == "closing" else "closed", ended=now(), closed=now())
            run.save(cur)
        res = os.path.join(run.inv_dir(n), "result.json")
        if not os.path.lexists(res):
            atomic_json(res, {"schema": SCHEMA, "run": run.id, "invocation": n, "generation": gen, "status": status,
                              "note": note, "exit_code": None, "signal": None, "result_recognized": False,
                              "ended": now(), "active_sec": 0})
        return True


def activate(a):
    run = Run(a.root, a.run)
    gen = a.generation
    with lifecycle_lock(run.dir):
        cur = run.current()
        if cur["generation"] != gen:
            raise Fail(EX_FAIL, "%s: generation %s is not the current one" % (run.id, gen))
        if cur["phase"] != "starting":
            raise Fail(EX_FAIL, "%s: not waiting for activation (phase %s)" % (run.id, cur["phase"]))
        n = cur["invocation"]
        d = run.inv_dir(n)
        o = read_json(os.path.join(d, "owner.json"))
        if o.get("generation") != gen or time.time() > float(o.get("activation_deadline") or 0):
            raise Fail(EX_FAIL, "%s: the prepared invocation expired" % run.id)
        if not same_process(o.get("supervisor_pid"), o.get("supervisor_start"), o.get("uid")):
            raise Fail(EX_FAIL, "%s: the prepared supervisor is gone" % run.id)
        atomic_json(os.path.join(d, "start.json"), {"schema": SCHEMA, "run": run.id, "invocation": n,
                                                    "generation": gen, "t": now()})
    end = time.monotonic() + a.wait
    while True:
        o = read_json(os.path.join(d, "owner.json"), {})
        if o.get("generation") == gen and o.get("cli_pid"):
            out({"ok": True, "run": run.id, "invocation": n, "generation": gen, "cli_pid": o["cli_pid"],
                 "cli_start": o["cli_start"], "supervisor_pid": o["supervisor_pid"]})
            return EX_OK
        r = read_json(os.path.join(d, "result.json"), {})
        if r.get("generation") == gen:
            raise Fail(EX_FAIL, "%s: invocation %d did not start: %s" % (run.id, n, r.get("note") or r.get("status")))
        if not same_process(o.get("supervisor_pid"), o.get("supervisor_start"), o.get("uid")):
            raise Fail(EX_FAIL, "%s: the supervisor died before starting the CLI" % run.id)
        if time.monotonic() > end:
            raise Fail(EX_FAIL, "%s: no launch acknowledgment in %ss" % (run.id, a.wait))
        time.sleep(0.02)


def abort(a):
    run = Run(a.root, a.run)
    gen = a.generation
    with lifecycle_lock(run.dir):
        cur = run.current()
        if cur["generation"] != gen:
            raise Fail(EX_FAIL, "%s: generation %s is not the current one" % (run.id, gen))
        n = cur["invocation"]
        o = read_json(os.path.join(run.inv_dir(n), "owner.json"), {})
        if o.get("cli_pid"):
            raise Fail(EX_BUSY, "%s: invocation %d already started; use close" % (run.id, n))
        if cur["phase"] not in ("starting", "closing"):
            raise Fail(EX_FAIL, "%s: nothing prepared to abort (phase %s)" % (run.id, cur["phase"]))
    restore_after_abort(run, n, gen, "aborted", "aborted before activation")
    left = wait_gone([{"pid": o.get("supervisor_pid"), "start": o.get("supervisor_start"), "uid": o.get("uid")}],
                     3) if o.get("supervisor_pid") else []
    for p in left:
        signal_verified(p["pid"], p["start"], p["uid"], signal.SIGTERM, ancestors())
    out({"ok": True, "run": run.id, "invocation": n, "aborted": True})
    return EX_OK


# ---------------------------------------------------------------- the supervisor

class Supervisor(object):
    def __init__(self, a):
        self.run = Run(a.root, a.run)
        self.n, self.gen = a.invocation, a.generation
        self.d = self.run.inv_dir(self.n)
        self.term = None
        self.agent, self.spawned = None, None
        signal.signal(signal.SIGTERM, self.on_term)
        # caught, not ignored: an ignored SIGINT would pass to the CLI across exec, and a CLI that
        # doesn't set its own handler (a shell script, say) could then never be interrupted
        signal.signal(signal.SIGINT, lambda s, f: None)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)

    def on_term(self, signum, frame):
        if self.term is None:
            self.term = time.monotonic()

    def p(self, name):
        return os.path.join(self.d, name)

    def mine(self, cur):
        return cur.get("generation") == self.gen and cur.get("invocation") == self.n

    def main(self):
        with lifecycle_lock(self.run.dir):
            cur = self.run.current()
            if not self.mine(cur) or cur["phase"] != "starting":
                return 0
            o = read_json(self.p("owner.json"))
            o.update(supervisor_pid=os.getpid(), supervisor_start=lstart_of(os.getpid()), uid=os.getuid())
            atomic_json(self.p("owner.json"), o)
        if not self.wait_activation(float(o["activation_deadline"])):
            return 0
        return self.launch_and_watch()

    def wait_activation(self, deadline):
        while True:
            try:
                cur = self.run.current()
            except Fail:
                return False
            if not self.mine(cur) or cur["phase"] != "starting" or self.term is not None:
                return False
            if read_json(self.p("start.json"), {}).get("generation") == self.gen:
                return True
            if time.time() > deadline:
                with lifecycle_lock(self.run.dir):
                    if read_json(self.p("start.json"), {}).get("generation") == self.gen:
                        return True
                restore_after_abort(self.run, self.n, self.gen, "expired", "never activated")
                return False
            time.sleep(0.05)

    def launch_and_watch(self):
        run = self.run
        with lifecycle_lock(run.dir):
            cur = run.current()
            if not self.mine(cur) or cur["phase"] != "starting":
                return 0
            req = read_json(self.p("request.json"))
            o = read_json(self.p("owner.json"))
            env, self.cache = child_env(os.environ, run.id, cur, self.n, self.gen, o["scratch"])
            self.agent = cur["agent"]
            model = tm_tok(cur.get("model")) if cur.get("model") not in (None, "", "default") else None
            outfd = os.open(self.p("stdout.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            errfd = os.open(self.p("stderr.log"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            started = time.time()
            try:
                proc = subprocess.Popen(req["argv"], executable=req["executable"], cwd=cur.get("cwd") or run.root,
                                        env=env, stdin=subprocess.DEVNULL, stdout=outfd, stderr=errfd, close_fds=True,
                                        start_new_session=True)
            except OSError as e:
                proc = None
                err = "can't start %s: %s" % (req["executable"], e.strerror)
            finally:
                os.close(outfd)
                os.close(errfd)
            if proc is None:
                run.log("=== invocation %d · %s · could not start: %s ===" % (self.n, stamp(), err))
                append_event(run.state, cur["slug"], "ended", run.id, "exit 127", self.n, self.gen)
                t0 = int(started * 1000)
                self.tm({"event": "invocation.start", "started_at_ms": t0, "model": model,
                         "model_source": "launch" if model else None}, t0)
                self.tm({"event": "invocation.end", "timing_basis": "cli_lifetime", "active_sec": 0,
                         "started_at_ms": t0, "ended_at_ms": t0, "outcome": "failed"}, t0)
                cur.update(phase="exited", started=int(started), ended=now(), exit_code=127, signal=None)
                run.save(cur)
                atomic_json(self.p("result.json"), {
                    "schema": SCHEMA, "run": run.id, "invocation": self.n, "generation": self.gen,
                    "status": "launch_failed", "note": err, "exit_code": 127, "signal": None,
                    "result_recognized": False, "started": int(started), "ended": now(), "active_sec": 0})
                return 1
            self.cli = {"pid": proc.pid, "start": lstart_of(proc.pid), "uid": os.getuid()}
            o.update(cli_pid=proc.pid, cli_start=self.cli["start"], cli_pgid=proc.pid, cache=self.cache)
            atomic_json(self.p("owner.json"), o)
            cur.update(phase="running", started=int(started))
            run.save(cur)
        self.cur, self.proc = cur, proc
        run.log("=== invocation %d · %s/%s%s · started %s ===" % (
            self.n, cur["agent"], cur["model"] or "default", " " + cur["effort"] if cur["effort"] else "",
            stamp(started)))
        append_event(run.state, cur["slug"], "working", run.id, "invocation %d" % self.n, self.n, self.gen)
        self.tm({"event": "invocation.start", "started_at_ms": int(started * 1000), "model": model,
                 "model_source": "launch" if model else None}, int(started * 1000))
        return self.watch()

    def watch(self):
        cur, proc = self.cur, self.proc
        self.st = new_stream(cur["agent"], cur.get("native_session"))
        self.out, self.err = Tail(self.p("stdout.jsonl")), Tail(self.p("stderr.log"))
        self.stderr_tail, self.known, self.saved_procs = [], {}, None
        self.mono0 = time.monotonic()
        self.last_output = None
        last_snap = last_clock = 0.0
        while True:
            moved = self.pump()
            t = time.monotonic()
            if t - last_snap >= SNAP_SEC:
                self.snapshot()
                last_snap = t
            if t - last_clock >= CLOCK_SEC:
                self.clock(True)
                last_clock = t
            rc = proc.poll()
            if rc is not None:
                break
            if self.term is not None and t - self.term > 2:
                break
            if not moved:
                time.sleep(0.1)
        self.active = time.monotonic() - self.mono0
        self.snapshot()
        for _ in range(20):                 # what is there now; a child may hold the files forever
            if not self.pump():
                break
        self.emit([(l, c) for l, c in self.out.rest()], [(l, c) for l, c in self.err.rest()])
        self.emit_acts(agy_flush(self.st) if cur["agent"] == "agy" else [])
        return self.finish(proc.returncode)

    def pump(self):
        a, b = self.out.read(), self.err.read()
        if a or b:
            self.last_output = now()
            self.emit(a, b)
        return bool(a or b)

    def emit(self, outlines, errlines):
        for line, cut in outlines:
            self.emit_acts(render_stdout(line, cut, self.st))
        for line, cut in errlines:
            text = one_line(line.decode("utf-8", "replace"), RENDER_MAX)
            if not text:
                continue
            self.stderr_tail = (self.stderr_tail + [text[:500]])[-20:]
            self.run.log("[stderr] " + text + (" …(cut)" if cut else ""))

    def emit_acts(self, acts):
        for kind, text in acts:
            if kind == "log":
                self.run.log(text)
            elif kind == "stop":
                append_event(self.run.state, self.cur["slug"], "stop", self.run.id, text, self.n, self.gen)
            elif kind == "tm":
                self.tm(text)

    def tm(self, payload, at_ms=None):
        """One telemetry event as this run's invocation and generation (tm_module), its original
        spawn as the binding: best effort, never the supervisor's error."""
        try:
            mod = tm_module()
            if mod is None:
                return
            if self.spawned is None:
                self.spawned = tm_spawned(self.run)
            e = {"source": "headless", "role": "worker", "native_run": self.run.id, "agent": tm_tok(self.agent),
                 "generation": tm_tok(self.gen), "invocation": self.n,
                 "observed_at_ms": at_ms or int(time.time() * 1000),
                 "binding": {"spawned_epoch": self.spawned} if self.spawned is not None else {}}
            e.update(payload)
            mod.Ledger(self.run.root, os.environ.get("JARVIS_HOME") or None, hook=True).emit(
                {k: v for k, v in e.items() if v not in (None, "")})
        except Exception:  # noqa: BLE001
            pass

    def snapshot(self):
        snapshot_owned(self.cli, self.known, ps_table())
        sig = sorted((k, e["alive"]) for k, e in self.known.items())
        if sig != self.saved_procs:
            atomic_json(self.p("processes.json"), {
                "schema": SCHEMA, "run": self.run.id, "invocation": self.n, "generation": self.gen,
                "cli": self.cli, "procs": sorted(self.known.values(), key=lambda e: (e["depth"], e["pid"]))})
            self.saved_procs = sig

    def clock(self, running):
        atomic_json(self.p("clock.json"), {
            "schema": SCHEMA, "invocation": self.n, "generation": self.gen, "running": running,
            "active_sec": round(getattr(self, "active", None) if not running else time.monotonic() - self.mono0, 3),
            "heartbeat": now(), "last_output": self.last_output})

    def finish(self, rc):
        run, cur, st = self.run, self.cur, self.st
        if rc is None:
            code = sig = None
        elif rc < 0:
            code, sig = None, -rc
        else:
            code, sig = rc, None
        if cur["agent"] in ("claude", "codex", "agy") and not st["result"] and rc is not None:
            self.emit_acts([warn(st, "no completion record recognized in the %s stream" % cur["agent"])])
        if st["unknown"]:
            st["warnings"].append("%d unrecognized stream records kept raw" % st["unknown"])
        session = cur.get("native_session")
        if cur["agent"] != "claude":
            session = None if st["session_bad"] else (st["session"] or session)
        session_error = st["session_error"] if st["session_bad"] or session is None else None
        if session is None and not session_error:
            session_error = "no session id in the stream"
        if session is None:
            self.emit_acts([warn(st, "no native session id recorded: resume unavailable")])
        self.clock(False)
        phase = None
        status = "supervisor_stopped" if rc is None else "exited"
        try:
            lk = lifecycle_lock(run.dir, timeout=10)
            lk.__enter__()
        except Fail:
            lk = None
        try:
            c = run.current()
            if self.mine(c):
                if rc is not None and c["phase"] == "running":
                    c["phase"] = "interrupted" if c.get("interrupt_requested") == self.gen else "exited"
                c.update(ended=now(), exit_code=code, signal=sig, native_session=session, session_error=session_error)
                run.save(c)
                phase = c["phase"]
            if rc is not None:
                status = "interrupted" if phase == "interrupted" else "exited"
            atomic_json(self.p("result.json"), {
                "schema": SCHEMA, "run": run.id, "invocation": self.n, "generation": self.gen, "status": status,
                "exit_code": code, "signal": sig, "result_recognized": st["result"], "native_status": st["status"],
                "native_error": st["error"], "session": session, "session_error": session_error,
                "started": cur["started"], "ended": now(), "active_sec": round(self.active, 3),
                "last_output": self.last_output, "diagnostics": st["diagnostics"], "usage_reports": st["usage"],
                "reported_cost": st["cost"], "warnings": st["warnings"], "stderr_tail": self.stderr_tail,
                "cache": self.cache})
        finally:
            if lk is not None:
                lk.__exit__(None, None, None)
        how = ("exited %s" % code) if code is not None else ("killed by signal %s" % sig if sig else status)
        run.log("=== invocation %d · %s · %s · %ds active ===" % (self.n, how, stamp(), int(self.active)))
        # this invocation's own CLI lifetime and active time, never the run's
        t1 = int(time.time() * 1000)
        outcome = "interrupted" if rc is None or status == "interrupted" else "completed" if code == 0 else "failed"
        self.tm({"event": "invocation.end", "timing_basis": "cli_lifetime", "active_sec": round(self.active, 3),
                 "started_at_ms": int(cur["started"]) * 1000, "ended_at_ms": t1,
                 "wall_sec": max(0.0, t1 / 1000.0 - int(cur["started"])), "outcome": outcome}, t1)
        append_event(run.state, cur["slug"], "ended", run.id,
                     "exit %s" % code if code is not None else "signal %s" % sig if sig else status, self.n, self.gen)
        return 0


def supervise(a):
    try:
        return Supervisor(a).main()
    except Fail as e:
        sys.stderr.write("jarvis-headless supervise: %s\n" % e.msg)
        return e.code


# ---------------------------------------------------------------- ownership, interrupt, close

def owned_procs(run, table=None, only=None):
    """Every recorded process of the run's invocations (or only invocation `only`): supervisors, CLIs
    and enrolled descendants, plus descendants of a still-live verified CLI found now. Deduped."""
    table = table if table is not None else ps_table()
    found = {}
    for n in run.inv_numbers():
        if only is not None and n != only:
            continue
        d = run.inv_dir(n)
        o = read_json(os.path.join(d, "owner.json"), {})
        pr = read_json(os.path.join(d, "processes.json"), {})
        if o.get("run") not in (None, run.id) or pr.get("run") not in (None, run.id):
            continue
        uid = o.get("uid", os.getuid())
        known = {}
        for e in pr.get("procs") or []:
            if isinstance(e, dict) and str(e.get("pid", "")).isdigit() and e.get("start"):
                e = dict(e, uid=int(e.get("uid", uid)), depth=int(e.get("depth", 1)))
                known[key(e["pid"], e["start"])] = e
        if o.get("cli_pid") and o.get("cli_start"):
            cli = {"pid": int(o["cli_pid"]), "start": o["cli_start"], "uid": int(uid)}
            snapshot_owned(cli, known, table)
            found[key(cli["pid"], cli["start"])] = dict(cli, role="cli", depth=0, invocation=n)
        for k, e in known.items():
            found.setdefault(k, dict(e, role="descendant", invocation=n))
        if o.get("supervisor_pid") and o.get("supervisor_start"):
            found.setdefault(key(o["supervisor_pid"], o["supervisor_start"]),
                             {"pid": int(o["supervisor_pid"]), "start": o["supervisor_start"], "uid": int(uid),
                              "role": "supervisor", "depth": -1, "invocation": n})
    return list(found.values())


def live(procs, table):
    return [p for p in procs if table.get(p["pid"], {}).get("start") == p["start"]
            and table.get(p["pid"], {}).get("uid") == p["uid"]]


def resume_blocker(run, cur, table=None):
    """Why this run can't take a resumed invocation now, with the exit code; (None, 0) if it can."""
    ph = cur["phase"]
    if ph in ("closing", "closed"):
        return "the run is %s" % ph, EX_REFUSED
    if ph not in ("exited", "interrupted"):
        return "invocation %d is %s" % (cur["invocation"], ph), EX_BUSY
    table = table if table is not None else ps_table()
    alive = live(owned_procs(run, table), table)
    busy = [p for p in alive if p["role"] in ("cli", "supervisor")]
    if busy:
        return "%s %d still runs" % (busy[0]["role"], busy[0]["pid"]), EX_BUSY
    if alive:
        return "owned processes still run: %s" % ", ".join(str(p["pid"]) for p in alive), EX_REFUSED
    if not check_session(cur["agent"], cur.get("native_session")):
        return "no usable native session id (%s)" % (cur.get("session_error") or "none recorded"), EX_REFUSED
    return None, 0


def interrupt(a):
    run = Run(a.root, a.run)
    with lifecycle_lock(run.dir):
        cur = run.current()
        n = cur["invocation"]
        o = read_json(os.path.join(run.inv_dir(n), "owner.json"), {})
        if cur["phase"] not in ("running", "closing") or not o.get("cli_pid") \
                or not same_process(o["cli_pid"], o.get("cli_start"), o.get("uid")):
            raise Fail(EX_NOTRUN, "%s: no running CLI to interrupt" % run.id)
        cur["interrupt_requested"] = cur["generation"]
        run.save(cur)
    table = ps_table()
    procs = [p for p in live(owned_procs(run, table, only=n), table) if p["role"] != "supervisor"]
    cli = [p for p in procs if p["role"] == "cli"]
    if not cli:
        raise Fail(EX_NOTRUN, "%s: the CLI exited" % run.id)
    cli = cli[0]
    res = signal_verified(cli["pid"], cli["start"], cli["uid"], signal.SIGINT, ancestors())
    left = wait_gone(procs, a.wait)
    if res == "sent" and not left:
        # the CLI is gone; let the supervisor record the end and exit, so a send right after finds no running phase
        o = read_json(os.path.join(run.inv_dir(n), "owner.json"), {})
        end = time.monotonic() + min(max(a.wait, 2.0), 5.0)
        while time.monotonic() < end:
            try:
                recorded = run.current()["phase"] in ("interrupted", "exited")
            except Fail:
                break
            if recorded and not same_process(o.get("supervisor_pid"), o.get("supervisor_start"), o.get("uid")):
                break
            if not o.get("supervisor_pid"):
                break
            time.sleep(0.05)
        out({"ok": True, "run": run.id, "invocation": n, "result": "paused"})
        return EX_OK
    out({"ok": False, "error": "failed", "run": run.id, "invocation": n, "result": "pause_failed", "signal": res,
         "remaining": [brief_proc(p) for p in left]})
    return EX_FAIL


def env_num(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def close_run(a):
    run = Run(a.root, a.run)
    with lifecycle_lock(run.dir):
        cur = run.current()
        if cur["phase"] == "closed":
            out({"ok": True, "run": run.id, "closed": True, "already": True})
            return EX_OK
        if cur["phase"] != "closing":
            cur.update(phase="closing", closing_since=now(), phase_before_close=cur["phase"])
            run.save(cur)
    protect = ancestors()
    grace = a.grace if a.grace is not None else env_num("JARVIS_STOP_GRACE", 10)
    reap = a.reap if a.reap is not None else int(env_num("JARVIS_REAP", 1))
    table = ps_table()
    procs = live(owned_procs(run, table), table)
    keep = set(a.keep or [])       # descendants a handoff declared under "Processes left running"; never the CLI
    kept = [p for p in procs if p["role"] == "descendant" and key(p["pid"], p["start"]) in keep]
    procs = [p for p in procs if p not in kept]
    order = sorted([p for p in procs if p["role"] == "descendant"], key=lambda p: -p["depth"]) \
        + [p for p in procs if p["role"] == "cli"] + [p for p in procs if p["role"] == "supervisor"]
    audit = []
    for p in order:
        audit.append((p["pid"], "TERM", signal_verified(p["pid"], p["start"], p["uid"], signal.SIGTERM, protect)))
    left = wait_gone(order, grace)
    if left and reap:
        for p in left:
            audit.append((p["pid"], "KILL", signal_verified(p["pid"], p["start"], p["uid"], signal.SIGKILL, protect)))
        left = wait_gone(left, 3)
    if left:
        run.log("=== close: %d owned process(es) still running: %s ===" % (
            len(left), ", ".join(str(p["pid"]) for p in left)))
        out({"ok": False, "error": "failed", "run": run.id, "phase": "closing", "reap": bool(reap),
             "remaining": [brief_proc(p) for p in left], "kept": [brief_proc(p) for p in kept], "signals": audit})
        return EX_FAIL
    with lifecycle_lock(run.dir):
        cur = run.current()
        n = cur["invocation"]
        res = os.path.join(run.inv_dir(n), "result.json")
        if not os.path.lexists(res):
            atomic_json(res, {"schema": SCHEMA, "run": run.id, "invocation": n, "generation": cur["generation"],
                              "status": "closed", "note": "closed without a supervisor record", "exit_code": None,
                              "signal": None, "result_recognized": False, "ended": now(), "active_sec": None})
        cur.update(phase="closed", closed=now())
        cur["ended"] = cur.get("ended") or now()
        run.save(cur)
    if kept:
        run.log("=== close: kept %s, declared under Processes left running ===" % ", ".join(
            str(p["pid"]) for p in kept))
    run.log("=== run closed · %s ===" % stamp())
    out({"ok": True, "run": run.id, "closed": True, "kept": [brief_proc(p) for p in kept], "signals": audit})
    return EX_OK


# ---------------------------------------------------------------- list / read / describe

def list_runs(a):
    root = phys_root(a.root)
    runs, jobs = [], []
    state = os.path.join(root, "handoffs", ".jarvis")
    for rid in sorted(os.listdir(os.path.join(state, "headless")) if os.path.isdir(os.path.join(state, "headless"))
                      else []):
        if not RUN_RE.match(rid):
            continue
        try:
            run = Run(root, rid)
            cur = run.current()
        except Fail:
            continue
        if cur["phase"] != "closed":
            runs.append({"run": rid, "phase": cur["phase"], "agent": cur["agent"], "model": cur["model"],
                         "brief": cur["brief"], "invocation": cur["invocation"]})
    jd = os.path.join(state, "jobs")
    for jid in sorted(os.listdir(jd) if os.path.isdir(jd) and not os.path.islink(jd) else []):
        try:
            o = job_owner(root, jid)
        except Fail:
            continue
        if not o.get("stopped") and same_process(o.get("pid"), o.get("start"), o.get("uid")):
            jobs.append({"job": jid, "name": o.get("name"), "pid": o.get("pid"), "start": o.get("start")})
    out({"ok": True, "runs": runs, "jobs": jobs})
    return EX_OK


def read_log(a):
    run = Run(a.root, a.run)
    run.current()
    path = run.path("log.txt")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return EX_OK
    except OSError as e:
        raise Fail(EX_INVALID, "can't read %s: %s" % (path, e.strerror))
    with os.fdopen(fd, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        n, data, back = max(1, a.lines), b"", 0
        while back < size and data.count(b"\n") <= n:
            back = min(size, back + 65536)
            f.seek(size - back)
            data = f.read(back)
    lines = data.decode("utf-8", "replace").splitlines()[-n:]
    sys.stdout.write("".join(l + "\n" for l in lines))
    return EX_OK


def describe(a):
    run = Run(a.root, a.run)
    cur = run.current()
    n = cur["invocation"]
    d = run.inv_dir(n)
    o = read_json(os.path.join(d, "owner.json"), {})
    res = read_json(os.path.join(d, "result.json"), {})
    if res.get("generation") != cur["generation"]:
        res = {}
    clk = read_json(os.path.join(d, "clock.json"), {})
    table = ps_table()

    def alive(pid, start):
        i = table.get(int(pid)) if pid else None
        return bool(i and i["start"] == start and i["uid"] == o.get("uid"))
    sup = alive(o.get("supervisor_pid"), o.get("supervisor_start"))
    cli = alive(o.get("cli_pid"), o.get("cli_start"))
    ph = eff = cur["phase"]
    if ph == "running":
        eff = "orphaned" if cli and not sup else "running" if sup or cli else (res.get("status") or "unknown")
    elif ph == "starting" and not sup:
        eff = "unknown"
    total = 0.0
    for k in run.inv_numbers():
        c = read_json(os.path.join(run.inv_dir(k), "clock.json"), {})
        if isinstance(c.get("active_sec"), (int, float)):
            total += c["active_sec"]
    desc = [brief_proc(p) for p in live(owned_procs(run, table), table) if p["role"] == "descendant"]
    why, _ = resume_blocker(run, cur, table)
    out({"ok": True, "run": run.id, "root": run.root, "cwd": cur.get("cwd"), "agent": cur["agent"],
         "brief": cur["brief"], "slug": cur["slug"], "model": cur["model"], "effort": cur["effort"], "phase": ph, "effective_phase": eff,
         "invocation": n, "generation": cur["generation"], "session": cur.get("native_session"),
         "session_error": cur.get("session_error"), "started": cur.get("started"), "ended": cur.get("ended"),
         "exit_code": cur.get("exit_code"), "signal": cur.get("signal"),
         "supervisor": {"pid": o.get("supervisor_pid"), "start": o.get("supervisor_start"), "alive": sup},
         "cli": {"pid": o.get("cli_pid"), "start": o.get("cli_start"), "alive": cli},
         "active_sec": clk.get("active_sec"), "active_sec_total": round(total, 3),
         "heartbeat": clk.get("heartbeat"), "last_output": clk.get("last_output"), "descendants": desc,
         "resume": {"available": why is None, "reason": why},
         "result": {k: res.get(k) for k in ("status", "exit_code", "signal", "result_recognized", "native_status",
                                            "native_error", "diagnostics", "warnings", "stderr_tail")},
         "log": run.path("log.txt"), "invocation_dir": d, "scratch": o.get("scratch")})
    return EX_OK


# ---------------------------------------------------------------- plain-command jobs

def job_owner(root, jid):
    if not JOB_RE.match(jid or ""):
        raise Fail(EX_INVALID, "not a job id: %r" % (jid,))
    d = safe_dir(os.path.join(safe_dir(os.path.join(root, "handoffs", ".jarvis", "jobs")), jid))
    o = read_json(os.path.join(d, "owner.json"))
    if o.get("schema") != SCHEMA or o.get("job") != jid or o.get("root") != root:
        raise Fail(EX_INVALID, "%s: owner.json is not this checkout's job" % jid)
    return o


def job_start(a):
    root = phys_root(a.root)
    if not NAME_RE.match(a.name or ""):
        raise Fail(EX_INVALID, "bad job name: %r" % (a.name,))
    if not a.command:
        raise Fail(EX_INVALID, "job-start needs --command")
    safe_dir(os.path.join(root, "handoffs", ".jarvis"), True)
    jobs = safe_dir(os.path.join(root, "handoffs", ".jarvis", "jobs"), True)
    for _ in range(20):
        jid = "jb-" + secrets.token_hex(8)
        try:
            os.mkdir(os.path.join(jobs, jid), 0o700)
            break
        except FileExistsError:
            continue
    else:
        raise Fail(EX_FAIL, "can't reserve a job id")
    d = os.path.join(jobs, jid)
    gen = secrets.token_hex(8)
    log = os.open(os.path.join(d, "log.txt"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    env = dict(os.environ, JARVIS_HEADLESS_JOB=jid)
    try:
        p = subprocess.Popen(["/bin/sh", "-c", a.command], cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log,
                             stderr=log, close_fds=True, start_new_session=True)
    finally:
        os.close(log)
    o = {"schema": SCHEMA, "job": jid, "name": a.name, "root": root, "uid": os.getuid(), "pid": p.pid,
         "start": lstart_of(p.pid), "pgid": p.pid, "generation": gen, "command": a.command, "started": now(),
         "stopped": None}
    atomic_json(os.path.join(d, "owner.json"), o)
    out({"ok": True, "job": jid, "name": a.name, "pid": p.pid, "start": o["start"], "uid": o["uid"],
         "generation": gen, "log": os.path.join(d, "log.txt")})
    return EX_OK


def job_stop(a):
    root = phys_root(a.root)
    o = job_owner(root, a.job)
    d = os.path.join(root, "handoffs", ".jarvis", "jobs", a.job)
    protect = ancestors()
    grace = a.grace if a.grace is not None else env_num("JARVIS_STOP_GRACE", 10)
    reap = a.reap if a.reap is not None else int(env_num("JARVIS_REAP", 1))
    table = ps_table()
    head = {"pid": int(o["pid"]), "start": o["start"], "uid": int(o["uid"])}
    known = snapshot_owned(head, {}, table)
    procs = sorted([dict(e, role="descendant") for e in known.values() if e["alive"]], key=lambda e: -e["depth"])
    if same_process(head["pid"], head["start"], head["uid"]):
        procs.append(dict(head, role="job"))
    audit = [(p["pid"], "TERM", signal_verified(p["pid"], p["start"], p["uid"], signal.SIGTERM, protect))
             for p in procs]
    left = wait_gone(procs, grace)
    if left and reap:
        audit += [(p["pid"], "KILL", signal_verified(p["pid"], p["start"], p["uid"], signal.SIGKILL, protect))
                  for p in left]
        left = wait_gone(left, 3)
    if left:
        out({"ok": False, "error": "failed", "job": a.job, "remaining": [brief_proc(p) for p in left],
             "signals": audit})
        return EX_FAIL
    o["stopped"] = now()
    atomic_json(os.path.join(d, "owner.json"), o)
    out({"ok": True, "job": a.job, "stopped": True, "signals": audit})
    return EX_OK


# ---------------------------------------------------------------- command line

class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Fail(EX_INVALID, message)


def keep_arg(v):
    """close --keep <pid>:<start>: a descendant to leave running, exactly as ps_table records it."""
    pid, _, start = v.partition(":")
    if not pid.isdigit() or int(pid) <= 1 or not start or any(c.isspace() for c in start):
        raise argparse.ArgumentTypeError("not <pid>:<start>: %r" % v)
    return key(int(pid), start)


def parser():
    ap = Parser(prog="jarvis-headless.py", description="The headless host's supervisor and state helper.")
    sub = ap.add_subparsers(dest="cmd")

    def cmd(name, fn):
        p = sub.add_parser(name)
        p.add_argument("--root", required=True)
        p.set_defaults(fn=fn)
        return p
    p = cmd("prepare", prepare)
    p.add_argument("--run")
    p.add_argument("--agent")
    p.add_argument("--brief")
    p.add_argument("--model")
    p.add_argument("--effort")
    p.add_argument("--settings")
    p.add_argument("--prompt")
    p.add_argument("--prompt-file")
    p.add_argument("--attach", action="append")
    p.add_argument("--cwd")
    for name, fn in (("activate", activate), ("abort", abort)):
        p = cmd(name, fn)
        p.add_argument("--run", required=True)
        p.add_argument("--generation", required=True)
        p.add_argument("--wait", type=float, default=15.0)
    p = cmd("supervise", supervise)
    p.add_argument("--run", required=True)
    p.add_argument("--invocation", type=int, required=True)
    p.add_argument("--generation", required=True)
    p = cmd("interrupt", interrupt)
    p.add_argument("--run", required=True)
    p.add_argument("--wait", type=float, default=5.0)
    p = cmd("close", close_run)
    p.add_argument("--run", required=True)
    p.add_argument("--grace", type=float)
    p.add_argument("--reap", type=int, choices=(0, 1))
    p.add_argument("--keep", action="append", type=keep_arg)
    cmd("list", list_runs)
    p = cmd("read", read_log)
    p.add_argument("--run", required=True)
    p.add_argument("--lines", type=int, default=15)
    p = cmd("describe", describe)
    p.add_argument("--run", required=True)
    p = cmd("job-start", job_start)
    p.add_argument("--name", required=True)
    p.add_argument("--command", required=True)
    p = cmd("job-stop", job_stop)
    p.add_argument("--job", required=True)
    p.add_argument("--grace", type=float)
    p.add_argument("--reap", type=int, choices=(0, 1))
    return ap


def main(argv=None):
    try:
        a = parser().parse_args(argv)
        if not getattr(a, "fn", None):
            raise Fail(EX_INVALID, "usage: jarvis-headless.py <prepare|activate|abort|interrupt|close|list|read|"
                                   "describe|job-start|job-stop> --root <checkout> ...")
        if getattr(a, "generation", None) is not None and not GEN_RE.match(a.generation):
            raise Fail(EX_INVALID, "not a generation: %r" % a.generation)
        return a.fn(a)
    except Fail as e:
        if getattr(locals().get("a"), "cmd", None) != "supervise":
            out({"ok": False, "error": WORDS.get(e.code, "failed"), "message": e.msg})
        sys.stderr.write("jarvis-headless: %s\n" % e.msg)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
