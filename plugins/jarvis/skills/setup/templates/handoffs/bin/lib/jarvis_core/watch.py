"""lib/watch.sh's watcher on the core: its primitives, read and written as bash does, and the
loop built on them.

  handoff_since / handoff_checks_pending   has the brief's worker handed off since a time?
  watch_event                              a worker's last hook event of its own run
  pending_* / watch_pending_ack            the batch held before waking Jarvis (watch.pending)
  watch_running / watch_pid_line           is a watcher alive for this checkout?
  pkg_stamps                               the core's files, so a watcher sees an upgrade
  watch_tick                               one pass: handoffs, workers' screens and events, the batch
  deliver / send_jarvis                    the batch typed into Jarvis, counted only once it arrived
  cmd_watch                                jarvis watch: the loop, --once, --start, --stop, --ack

bash keeps what it still calls itself (lib/watch.sh): the patterns, which the core reads once
through `_bridge watch-patterns`, a non-Claude Jarvis's limit check and wake (lib/lead.sh's
logic, bridged as lead-watch and lead-wake). A worker's budget is budget.py's (budget_tick).
The formats are frozen: an old bash watcher can run beside these during an upgrade."""
import contextlib
import fnmatch
import json
import os
import re
import secrets
import string
import sys
import time
import traceback

from jarvis_core import Die, bridge, budget, caps, cksum, fsutil, handoff, logs, openmd, procs, prompt_guard, records, runs, textio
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


# ---------------------------------------------------------------- the watcher

NUDGE = "Finish the phase or write your handoff now."
_TERM = re.compile(r".*term ([^ ]*)")  # sed's greedy s/.*term \([^ ]*\).*/\1/
_LINE_BRIEF = re.compile(r"handoffs/briefs/[^ ]*\.md")
_STAMP = re.compile(r"([^ \t]*)[ \t]*(.*)")  # read -r t k
ERRLOG = "core-errors.log"


def _now():
    return int(time.time())


def _hm():
    return time.strftime("%H:%M")


def _say(text, err=False):
    f = sys.stderr if err else sys.stdout
    f.write(text + "\n")
    f.flush()


def _relay(out, err):
    """A bash function's own output, as it printed it when bash ran the watcher."""
    if out:
        sys.stdout.write(out)
        sys.stdout.flush()
    if err:
        sys.stderr.write(err)
        sys.stderr.flush()


def _div(a, b):
    """$(( a / b )): bash truncates toward zero."""
    q = abs(a) // b
    return q if a >= 0 else -q


def _num(v):
    """A word as bash's $(( )) reads it here: digits, else 0 (an unset name)."""
    return int(v) if _DIGITS.fullmatch(v or "") else 0


def _subst(text):
    """$(…): the trailing newlines go."""
    return text.rstrip("\n")


def _open_name(ctx):
    return os.environ.get("JARVIS_CORE_OPEN") or ctx.open  # as bash names it, in what it prints


class Patterns:
    """lib/watch.sh's LIMIT_RE and PROMPT_RE (grep -Ei), WATCH_READ_LINES and whether the
    host has its own clear, read from bash once: the regexes have one source."""

    def __init__(self, limit_re, prompt_re, read_lines, has_clear):
        try:
            self.limit = re.compile(limit_re, re.I)
            self.prompt = re.compile(prompt_re, re.I)
        except re.error as e:
            raise Die("lib/watch.sh's patterns don't compile: %s" % e)
        self.read_lines = read_lines
        self.has_clear = has_clear

    @classmethod
    def load(cls, br):
        rc, out, err = br.run("watch-patterns")
        if rc != 0:
            raise Die("the bridge failed (exit %d): %s" % (rc, (err.strip().splitlines() or ["no message"])[-1]))
        vals = out.split("\0")
        if len(vals) != 5 or vals[-1] != "":
            raise Die("the bridge's watch-patterns answer has %d fields for 4" % (len(vals) - 1))
        return cls(vals[0], vals[1], vals[2], vals[3] == "1")


def grep(rx, text):
    """grep -Eiq: a match on any line."""
    return any(rx.search(line) for line in text.split("\n"))


class Settings:
    """The watcher's numbers, read once: a value bash's arithmetic would choke on stops it at the start."""

    def __init__(self, ctx):
        c = ctx.config
        self.stall_min = c.int("JARVIS_STALL_MIN")
        self.busy_min = c.int("JARVIS_BUSY_STALL_MIN")
        self.batch_sec = c.int("JARVIS_BATCH_SEC")
        self.idle_min = c.int("JARVIS_IDLE_MIN")


def watch_sec(ctx):
    v = ctx.config.raw("JARVIS_WATCH_SEC", "")
    try:
        sec = float(v)
    except ValueError:
        sec = -1.0
    if not sec >= 0:
        raise Die("JARVIS_WATCH_SEC=%s: give a number of seconds" % v)
    return sec


class Tick:
    """One watch_tick's state: watch.seen (dedup keys, one per line, matched whole), and the
    events and kinds it collects, each event " <text>;" and each kind " <word>", as bash built them."""

    def __init__(self, ctx, br, pat, settings):
        self.ctx, self.br, self.pat, self.cfg = ctx, br, pat, settings
        self.rs = records.RecordStore(ctx.state)
        self.seen_path = os.path.join(ctx.state, "watch.seen")
        os.makedirs(ctx.state, exist_ok=True)
        try:
            self.seen = set(textio.read_lines(self.seen_path))
        except FileNotFoundError:
            open(self.seen_path, "a").close()  # touch "$seen"
            self.seen = set()
        self.events = ""
        self.kinds = ""

    def has(self, key):
        return key in self.seen

    def add(self, key):
        fsutil.append_line(self.seen_path, key)
        self.seen.add(key)

    def event(self, text, kind):
        self.events += " %s;" % text
        self.kinds += " " + kind

    def log(self, what, kinds):
        logs.watch_log(self.ctx.state, what, kinds)


def watch_auto_prompt(t, run, detected, src="screen"):
    """A prompt the guard recognizes and allows, answered: send first, then record (watch.log
    source and auto, audit.log). False when any gate, the guard or the send says no."""
    ctx, br, rs = t.ctx, t.br, t.rs
    agent, brief = rs.get(run, "agent"), rs.get(run, "brief")
    if rs.get(run, "state") != "running" or not brief or not os.path.isfile(os.path.join(ctx.root, brief)):
        return False
    # a worker in its own worktree: the guard's path checks resolve against the main checkout,
    # not the tree it edits, so its prompts wake Jarvis instead (fail closed)
    if rs.get(run, "worktree"):
        return False
    if not ((agent == "codex" and fastpath_on(ctx, "trust")) or (agent == "claude" and fastpath_on(ctx, "edit"))):
        return False
    screen = detected
    if agent == "claude":
        # detection saw WATCH_READ_LINES rows; the edit alone re-reads 80, for the header above a
        # full diff. A failed read is an empty screen, which fails closed, and the re-read must end
        # with the very rows detection saw (the dedup key comes from them), else the screen moved.
        screen = prompt_guard.screen_text(br.host("read", run, "80")[1])
        if not prompt_guard.tail_matches(screen, detected):
            return False
    action = prompt_guard.evaluate(ctx.rootp, brief, agent, rs.get(run, "spawned"), screen)
    if action is None:
        return False
    kind, keys, path = action
    if br.host("send", run, "--keys", keys)[0] != 0:
        return False
    t.log("source", "%s:%s" % (kind, src or "screen"))
    t.log("auto", kind)
    logs.audit(ctx.state, "auto-" + kind, run, brief, "path=%s key=%s" % (path, keys), "sent")
    return True


def watch_stall(t, run, src, key, text):
    """The stall path, whether the screen or a hook event raised it: the one nudge, then a
    wake once another JARVIS_STALL_MIN has passed."""
    ctx, rs = t.ctx, t.rs
    if fastpath_on(ctx, "nudge") and rs.get(run, "state") == "running":
        nudged, now = rs.get(run, "nudged"), _now()
        if not nudged:
            if t.br.host("send", run, NUDGE)[0] == 0:
                runs._set(ctx, run, "nudged", str(now))
                t.log("source", "nudge:" + src)
                t.log("auto", "nudge")
                logs.audit(ctx.state, "auto-nudge", run, rs.get(run, "brief"), "prompt=stall key=enter", "sent")
                return
        elif now - _num(nudged) < t.cfg.stall_min * 60:
            return
    if t.has(key):
        return
    t.add(key)
    t.event(text, "stall")
    t.log("source", "stall:" + src)


def watch_once(t, key, kind, text):
    """An event added once, by its dedup key (a headless worker's)."""
    if t.has(key):
        return
    t.add(key)
    t.event(text, kind)
    t.log("source", kind + ":headless")


def hl_val(d, *path):
    """hl_val: the value at the path as jq's tostring gives it, "" for null or a missing key."""
    v = d
    for k in path:
        if not isinstance(v, dict):
            return ""
        v = v.get(k)
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):  # jq 1.7 keeps a float's .0, as json does
        return json.dumps(v)
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def hl_msg(d):
    return hl_val(d or {}, "message") or "the headless helper gave no reason"


def _result_items(d, key):
    """jq's .result.<key>[]?: a list's items or an object's values; nothing for anything else."""
    r = d.get("result") if isinstance(d, dict) else None
    v = r.get(key) if isinstance(r, dict) else None
    if isinstance(v, list):
        return v
    if isinstance(v, dict):
        return list(v.values())
    return []


def _diag_count(d, kind):
    """[.result.diagnostics[]? | select(.kind == "<kind>")] | length; 0 when jq would fail on an item."""
    items = _result_items(d, "diagnostics")
    if any(i is not None and not isinstance(i, dict) for i in items):
        return 0
    return sum(1 for i in items if isinstance(i, dict) and i.get("kind") == kind)


def _stderr_tail(d):
    """jq -r '.result.stderr_tail[]?': one line or more per item, strings raw."""
    return "\n".join(i if isinstance(i, str) else hl_val({"v": i}, "v") if i is not None else "null"
                     for i in _result_items(d, "stderr_tail"))


# Provider telemetry is independent of watch.seen, lead-limit, and wake decisions.
# Raw screens stay in this call; only normalized kind/code and a digest are emitted.
_PROVIDER_CODES = ("RESOURCE_EXHAUSTED", "insufficient_quota", "quota_exceeded", "credits_exhausted",
                   "rate_limit_exceeded", "RATE_LIMITED", "TOO_MANY_REQUESTS")
_PROVIDER_PATTERNS = {
    "agy": r"RESOURCE_EXHAUSTED\s*\(code 429\)|quota (?:exceeded|exhausted)|out of credits",
    "codex": r"you['’]ve hit your usage limit|usage_limit_exceeded|rate_limit_exceeded|rate limit (?:reached|exceeded)|quota exceeded|insufficient_quota|unexpected status 429",
    "opencode": r"too many requests|rate_limit_exceeded|rate limit (?:reached|exceeded)|quota (?:exceeded|exhausted)|insufficient_quota|usage limit (?:reached|exceeded)|you['’]ve hit your usage limit",
    "claude": r"you['’]ve hit your (?:usage )?limit|usage limit (?:reached|exceeded)|rate_limit_exceeded|rate limit (?:reached|exceeded)|credit balance is too low|out of credits",
}


def provider_errors(agent, screen):
    """Conservative CLI-specific matches; examples and subprocess failures are not quota proof."""
    import hashlib
    rx = _PROVIDER_PATTERNS.get(agent)
    if rx is None:
        return {}
    found, fence, tool = {}, None, False
    for raw in screen.splitlines():
        line = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", raw).strip()
        if line.startswith(("```", "~~~")):
            marker = line[:3]
            fence = None if fence == marker else marker if fence is None else fence
            continue
        if not line:
            tool = False
            continue
        if re.search(r"^(?:[•●⏺]\s*)?(?:[$>]\s*(?:curl|wget|python|node|npm|pip)|(?:tool|bash|shell|exec)(?: output| result| call|:|\()|ran\s+(?:curl|wget|python|node|npm|pip))", line, re.I):
            tool = True
        if fence or tool or "`" in line or line.startswith((">", '\"', "'")):
            continue
        if re.search(r"\"[^\"\n]*\"|(?<!\w)'[^'\n]*'(?!\w)", line):
            continue
        if re.search(r"\b(?:curl|wget|fetch|HTTPError|subprocess|tool output|tool result|example)\b", line, re.I):
            continue
        if not re.search(rx, line, re.I):
            continue
        code = next((c for c in _PROVIDER_CODES if c.lower() in line.lower()), None)
        kind = "credits" if re.search(r"credits|credit balance", line, re.I) else "quota" if re.search(r"quota|RESOURCE_EXHAUSTED|usage.limit|hit your", line, re.I) else "rate"
        code = code or ("credits_exhausted" if kind == "credits" else "quota_exceeded" if kind == "quota" else "RATE_LIMITED")
        normalized = re.sub(r"\d+", "#", " ".join(line.lower().split()))
        fingerprint = hashlib.sha256(normalized.encode()).hexdigest()
        found[fingerprint] = {"kind": kind, "code": code, "status_code": 429 if re.search(r"\b429\b", line) else None}
    return found


def provider_episode(previous, identity, errors, read_ok, nonempty, now):
    """Pure freeze/rearm transition; unreadable/empty captures never change state."""
    if not read_ok or not nonempty:
        return previous, []
    old = previous if isinstance(previous, dict) and previous.get("identity") == identity else {}
    active = old.get("active", {})
    current, emitted = {}, []
    for fingerprint, limit in errors.items():
        at = active.get(fingerprint, now)
        current[fingerprint] = at
        if fingerprint not in active:
            emitted.append((fingerprint, at, limit))
    return {"identity": identity, "active": current, "sequence": old.get("sequence", 0) + bool(emitted)}, emitted


def provider_observe(ctx, screen, read_ok, agent, model=None, native_run=None, lead_generation=None,
                     invocation=None, evidence="screen"):
    """Best-effort writer using the captured screen and Phase A's validated local identity.
    Persist episodes separately so restarting the watcher does not renew a frozen error.
    """
    import hashlib
    try:
        tm = runs.telemetry_module(ctx)
        if tm is None or not read_ok or not screen.strip():
            return
        rows = tm.read_events(ctx.rootp)["events"]
        candidates = [e for e in rows if e["event"] == "run.start" and
                      ((native_run and e.get("native_run") == native_run) or
                       (lead_generation and e.get("role") == "lead" and e.get("generation") == lead_generation))]
        if not candidates:
            return
        reg = max(candidates, key=lambda e: e["observed_at_ms"])
        own = sorted((e for e in rows if e.get("run_id") == reg["run_id"]), key=lambda e: e["observed_at_ms"])
        if any(e["event"] == "run.end" for e in own):
            return
        gen, inv, turn = reg.get("generation"), reg.get("invocation"), None
        for e in own:
            if e["event"] == "invocation.start":
                gen, inv, turn = e.get("generation"), e.get("invocation"), None
            if e["event"] == "turn.start":
                turn = e.get("turn_id")
            if e["event"] == "model.observed":
                model = e.get("model")
        if invocation is not None and str(invocation) != str(inv):
            return  # stale headless result must not be attached to the next invocation
        identity = [reg["run_id"], inv, gen, turn, evidence]
        name = hashlib.sha256(json.dumps([reg["run_id"], evidence]).encode()).hexdigest()
        path = os.path.join(ctx.state, "provider-episode-" + name + ".json")
        import fcntl
        fd = os.open(path + ".lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with open(path, encoding="utf-8") as f:
                    previous = json.load(f)
            except (OSError, ValueError):
                previous = None
            now = int(time.time() * 1000)
            state, emitted = provider_episode(previous, identity, provider_errors(agent, screen), True, True, now)
            for fingerprint, at, limit in emitted:
                payload = {"event": "provider.limit", "source": "watch", "quality": "inferred",
                           "run_id": reg["run_id"], "agent": agent, "model": model, "generation": gen,
                           "invocation": inv, "turn_id": turn, "observed_at_ms": at,
                           "source_key": tm.digest("provider-screen", identity, fingerprint, at, state["sequence"]),
                           "limit": dict(limit, evidence=evidence)}
                if native_run:
                    payload["native_run"] = native_run
                else:
                    payload["binding"] = {"lead_generation": lead_generation}
                result = tm.Ledger(ctx.rootp, ctx.jhome or None, hook=True).emit(payload)
                if not result.get("ok"):
                    return
            if state != previous:
                fsutil.atomic_replace(path, json.dumps(state) + "\n")
    except Exception:  # telemetry must not change watcher actions or wakes
        return


def provider_lead_cli():
    """Called by watch.sh after its one screen capture; no extra host read."""
    from types import SimpleNamespace
    root, state, home, lib, agent, model, generation, ok = sys.argv[1:]
    ctx = SimpleNamespace(rootp=root, state=state, jhome=home, lib=lib)
    provider_observe(ctx, sys.stdin.read(), ok == "0", agent, model, lead_generation=generation)


def watch_headless(t, run):
    """A headless worker, each tick, from its supervisor's record rather than a screen:
    - its exit with no handoff since this invocation began: one alert per invocation, then,
      once that exit is JARVIS_STALL_MIN old, the one nudge of the logical run as a resume
      (through every gate send has); an invocation after the nudge that exits the same way
      is the escalation, never another nudge
    - a running CLI with no output for JARVIS_BUSY_STALL_MIN: one alert per output epoch
    - orphaned and unknown: one alert each, for jarvis doctor
    - a limit, a permission denial or question: from the errors the CLI reported, never its prose"""
    ctx, rs = t.ctx, t.rs
    who = runs.short(run)
    rc, d = runs.hl(ctx, "describe", "--run=" + run)
    if rc != 0:
        watch_once(t, "hlstate " + run, "unknown", "worker %s's headless state can't be read — jarvis doctor" % who)
        return
    d = d or {}
    ph, eff, inv = hl_val(d, "phase"), hl_val(d, "effective_phase"), hl_val(d, "invocation")
    st, en, ex = hl_val(d, "started"), hl_val(d, "ended"), hl_val(d, "exit_code")
    if not ex:
        ex = hl_val(d, "signal")
        if ex:
            ex = "signal " + ex
    brief = rs.get(run, "brief")
    if "%s %s %s" % (rs.get(run, "headless_phase"), rs.get(run, "headless_invocation"), rs.get(run, "headless_exit")) \
            != "%s %s %s" % (eff, inv, ex):
        runs._set(ctx, run, "headless_phase", eff, "headless_invocation", inv, "headless_exit", ex)
    if not _DIGITS.fullmatch(st):
        st = rs.get(run, "spawned")
    if not _DIGITS.fullmatch(st):
        st = "0"
    provider_text = "\n".join(item.get("text", "") for item in _result_items(d, "diagnostics")
                              if isinstance(item, dict) and item.get("kind") == "quota" and isinstance(item.get("text"), str))
    provider_text += "\n" + _stderr_tail(d)
    provider_observe(ctx, provider_text, True, rs.get(run, "agent"), rs.get(run, "model"),
                     native_run=run, invocation=inv, evidence="stderr")
    if _diag_count(d, "quota") > 0 or grep(t.pat.limit, _stderr_tail(d)):
        watch_once(t, "limit %s %s" % (run, inv), "limit", "usage limit in worker %s (its CLI reported it) — read its log" % who)
    if _diag_count(d, "permission") > 0:
        watch_once(t, "prompt %s %s" % (run, inv), "prompt",
                   "worker %s was refused a permission or asked a question it couldn't — read its log" % who)
    if eff == "orphaned":
        watch_once(t, "hlorphan %s %s" % (run, inv), "orphaned",
                   "worker %s's supervisor is gone but its CLI still runs (orphaned, still counted in the caps) — jarvis doctor" % who)
        return
    if eff == "unknown":
        watch_once(t, "hlunknown %s %s" % (run, inv), "unknown", "worker %s's invocation %s vanished without a result — jarvis doctor" % (who, inv))
        return
    if eff in ("running", "starting"):
        out = hl_val(d, "last_output")
        if not _DIGITS.fullmatch(out) or int(out) < int(st):
            out = st
        idle = _div(_now() - int(out), 60)
        if idle >= t.cfg.busy_min and not handoff_since(ctx, brief, st):
            watch_once(t, "stall %s busy %s %s" % (run, inv, out), "stall",
                       "worker %s has run %d min with no output and no handoff — read its log" % (who, idle))
        return
    if ph not in ("exited", "interrupted") or handoff_since(ctx, brief, st):
        return
    nudged = rs.get(run, "nudged")
    nudged_inv = rs.get(run, "nudged_inv")  # the invocation the nudge was sent after; older records have only nudged (a second count)
    if nudged:
        if nudged_inv:
            again = _int(inv) is not None and _int(nudged_inv) is not None and _int(inv) > _int(nudged_inv)
        else:
            again = _int(nudged) is not None and int(st) >= _int(nudged)
        if again:
            watch_once(t, "ended %s %s" % (run, inv), "ended",
                       "worker %s exited again (%s) without a handoff after its nudge — no more nudges; read its log" % (who, ex))
            return
    watch_once(t, "ended %s %s" % (run, inv), "ended",
               "worker %s's turn exited (%s) without a handoff — read its log (jarvis read %s)" % (who, ex, who))
    if nudged or not fastpath_on(ctx, "nudge"):
        return
    if rs.get(run, "budget") + rs.get(run, "paused") + rs.get(run, "pause_failed"):
        return
    if not _DIGITS.fullmatch(en) or _now() - int(en) < t.cfg.stall_min * 60:
        return
    rc, out, err = t.br.host("send", run, NUDGE)
    if rc == 0:
        runs._set(ctx, run, "nudged", str(_now()), "nudged_inv", inv)
        t.log("source", "nudge:headless")
        t.log("auto", "nudge")
        logs.audit(ctx.state, "auto-nudge", run, brief, "prompt=exit resume", "sent")
    else:
        first = (out + err).split("\n", 1)[0]
        if first.startswith("jarvis: "):
            first = first[len("jarvis: "):]
        watch_once(t, "hlnudge %s %s" % (run, inv), "stall", "worker %s couldn't be nudged (%s) — read its log" % (who, first))


def _scr_get(path):
    try:
        return _subst(textio.read_text(path))
    except OSError:
        return ""


def _scr_put(path, text):
    try:
        with open(path, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write(text + "\n")
    except OSError:
        pass


def _handoffs(ctx):
    """handoffs/*.md, less handoffs/'s own notes: (name, its path) as the glob lists them."""
    try:
        names = sorted(os.listdir(ctx.handoffs))
    except OSError:
        return []
    return [(n, os.path.join(ctx.handoffs, n)) for n in names
            if n.endswith(".md") and not n.startswith(".") and is_handoff_name(n) and os.path.isfile(os.path.join(ctx.handoffs, n))]


def seen_key(name, path):
    """A handoff's watch.seen key, as bash wrote it from its $H/*.md glob: "handoffs/<name> <mtime> <status>"."""
    return "handoffs/%s %d %s" % (name, _mtime(path), handoff.field("status", path))


def _is_done(status):
    return status == "done" or status.startswith("done ")


def watch_worker(t, line, active):
    """One "## Running workers" line: a headless run from its supervisor's record; a terminal
    from its own hook events first, its screen as the fallback."""
    ctx, br, rs, pat, cfg = t.ctx, t.br, t.rs, t.pat, t.cfg
    m = _TERM.match(line)
    run = m.group(1) if m else ""
    if not run:
        return
    active.add(run)
    who = runs.short(run)
    if runs.hl_is(ctx, run):  # no screen: its supervisor's record (watch_headless)
        b = budget.budget_tick(ctx, br, run, None)
        if b:
            t.events += b
            t.kinds += " budget"
        watch_headless(t, run)
        return
    screen_rc, screen_raw, _ = br.host("read", run, pat.read_lines)
    tail = prompt_guard.screen_text(screen_raw)
    provider_observe(ctx, tail, screen_rc == 0, rs.get(run, "agent"), rs.get(run, "model"), native_run=run)
    b = budget.budget_tick(ctx, br, run, tail)
    if b:
        t.events += b
        t.kinds += " budget"
    # a worker's own hook events come first; the screen is the fallback
    ev = watch_event(ctx, run)
    ek = pe = brief = ""
    if ev:
        et, ek, eturn, en = ev
        brief = rs.get(run, "brief")
        if ek == "ended":
            key = "ended %s %s %s" % (run, en, et)
            if not handoff_since(ctx, brief, eturn) and not t.has(key):
                t.add(key)
                t.event("worker %s ended without a handoff — read its terminal" % who, "ended")
                t.log("source", "ended:event")
        # a permission event is acted on once; after that the screen decides
        if ek == "permission" and not t.has("pev %s %s %s" % (run, en, et)):
            pe = "1"
    sum_ = str(cksum.crc(tail))
    scr = os.path.join(ctx.state, "screen-" + run)
    now = _now()
    if tail and grep(pat.limit, tail):
        key = "limit %s %s" % (run, time.strftime("%Y%m%d%H"))
        if not t.has(key):
            t.add(key)
            t.event("usage limit in worker %s" % who, "limit")
    elif ek == "ended":
        pass  # the session is over: no prompt to answer, no turn to stall
    elif pe or (tail and grep(pat.prompt, tail)):
        src = "screen"
        if pe:
            src = "event"
            t.add("pev %s %s %s" % (run, en, et))
        key, auto = "prompt %s %s" % (run, sum_), "auto %s %s" % (run, sum_)
        # A successful send is not proof the UI accepted it. If this screen is
        # observed again, raise the normal deduplicated prompt event, never retry.
        if not t.has(auto) and not t.has(key) and watch_auto_prompt(t, run, tail, src):
            t.add(auto)
            return
        note = " (the automatic answer did not take)" if t.has(auto) else ""
        if not t.has(key):
            t.add(key)
            t.event("worker %s is waiting at a prompt%s — read its terminal" % (who, note), "prompt")
            t.log("source", "prompt:" + src)
    elif ek in ("stop", "waiting"):
        # its turn is over: stalled once that's JARVIS_STALL_MIN old with no handoff since the
        # turn began, and the screen has been frozen that long too. A screen that changed since
        # the event is a worker at work again, so the clock runs from the later of the two
        if _scr_get(scr) != sum_:
            _scr_put(scr, sum_)
        since = max(_mtime(scr), int(et))
        stale = _div(now - int(et), 60)
        if _div(now - since, 60) >= cfg.stall_min and not handoff_since(ctx, brief, eturn):
            watch_stall(t, run, "event", "stall %s event %s %s" % (run, en, et),
                        "worker %s finished its turn %d min ago (hook event: %s) and has no handoff — read its terminal" % (who, stale, ek))
    elif ek == "working" and tail:
        # mid-turn: a frozen screen is normal, so the limit is JARVIS_BUSY_STALL_MIN, timed like
        # the stop branch. A nudge typed into a busy agent only queues: this wakes Jarvis, once per event
        if _scr_get(scr) != sum_:
            _scr_put(scr, sum_)
        since = max(_mtime(scr), int(et))
        stale = _div(now - int(et), 60)
        key = "stall %s busy %s %s" % (run, en, et)
        if _div(now - since, 60) >= cfg.busy_min and not handoff_since(ctx, brief, eturn) and not t.has(key):
            t.add(key)
            t.event("worker %s has been mid-turn %d min (last hook event: working) with a frozen screen and no handoff — read its terminal"
                    % (who, stale), "stall")
            t.log("source", "stall:busy")
    elif tail:
        # no hook events (or a kind the branches above don't take): a working agent's screen
        # keeps changing; a frozen one with no handoff is stuck at something the patterns don't know
        if _scr_get(scr) != sum_:
            _scr_put(scr, sum_)
        else:
            stale = _div(now - _mtime(scr), 60)
            m = _LINE_BRIEF.search(line)
            if stale >= cfg.stall_min and not handoff_since(ctx, m.group(0) if m else "", 0):
                watch_stall(t, run, "screen", "stall %s %s" % (run, sum_),
                            "worker %s's screen hasn't changed in %d min and it has no handoff — read its terminal" % (who, stale))


def lead_launch_stale(ctx):
    """lead.sh's lead_launch_stale: lead.launch names another terminal than OPEN.md's Jarvis
    session, so its hooks aren't this Jarvis's. Only when both are known and differ."""
    try:
        t = records.value_of(textio.read_lines(os.path.join(ctx.state, "lead.launch")), "terminal") or ""
    except OSError:
        t = ""
    j = openmd.jarvis_terminal(ctx.open)
    return bool(t and j and t != j)


def jarvis_idle_min(ctx):
    """Minutes since Jarvis last worked, as text; "" when unknown. A non-Claude Jarvis: since its
    last stop, from its hooks' lead.stamp, mid-turn 0, and unknown for no stamp, an interrupt,
    the watcher's clear until a real turn follows it, one from the future, or a lead.launch from
    another terminal. Claude: since its transcript last changed."""
    now = _now()
    if not caps.lead_is_claude(ctx):
        if lead_launch_stale(ctx):
            return ""
        try:
            text = textio.read_text(os.path.join(ctx.state, "lead.stamp"))
        except OSError:
            return ""
        if "\n" not in text:  # read fails on a last line with no newline
            return ""
        m = _STAMP.match(text.split("\n", 1)[0].strip(" \t"))
        stamp, kind = m.group(1), m.group(2).rstrip(" \t")
        if not _DIGITS.fullmatch(stamp) or int(stamp) > now:
            return ""
        if kind == "working":
            return "0"
        if kind == "stop":
            return str(_div(now - int(stamp), 60))
        return ""
    try:
        tp = json.loads(textio.read_text(os.path.join(ctx.state, "session.json"))).get("transcript_path")
    except (OSError, ValueError, AttributeError):
        return ""
    tp = _json_text(tp)
    if not tp or not os.path.isfile(os.path.join(ctx.root, tp)):
        return ""
    return str(_div(now - _mtime(os.path.join(ctx.root, tp)), 60))


def send_jarvis(ctx, br, term, text):
    """A wake that reached Jarvis: the send went through and its screen then changed within
    JARVIS_WAKE_VERIFY_SEC (an agent that took the text redraws). A screen that can't be read
    (or a headless run) has only the send's status; 0 disables the check. Not delivered: False,
    logged once as wake-failed, and never typed again in this call."""
    sec = ctx.config.raw("JARVIS_WAKE_VERIFY_SEC", "") or ""
    if not _DIGITS.fullmatch(sec) or runs.hl_is(ctx, term):
        sec = "0"
    before = ""
    if sec != "0":
        before = _subst(br.host("read", term, "40")[1])
    if br.host("send", term, text)[0] != 0:
        logs.watch_log(ctx.state, "wake-failed", "send")
        return False
    if not before:
        return True
    for _ in range(int(sec) * 2):
        time.sleep(0.5)
        after = _subst(br.host("read", term, "40")[1])
        if after and after != before:
            return True
    logs.watch_log(ctx.state, "wake-failed", "unchanged")
    _say("%s sent to Jarvis (%s), but its screen hasn't changed in %ss: the wake didn't arrive" % (_hm(), term, sec))
    return False


def deliver(t, term, events, kinds):
    """The due batch to Jarvis: True once delivered (the caller drops watch.pending), False
    when it stays for a later tick. A non-Claude Jarvis goes through lead.sh's wake (lead-wake);
    a Claude one idle past JARVIS_IDLE_MIN is cleared first, and a clear whose fresh prompt
    didn't arrive (claude-clear-pending holds the idle minutes) sends only the prompt again."""
    ctx, br = t.ctx, t.br
    idle = jarvis_idle_min(ctx)
    if not caps.lead_is_claude(ctx):
        # a non-Claude Jarvis: its own clear command, and a failed send keeps the batch
        rc, out, err = br.run("lead-wake", idle, events, kinds)
        _relay(out, err)
        return rc == 0
    marker = os.path.join(ctx.state, "claude-clear-pending")
    if os.path.isfile(marker) or (idle and int(idle) >= t.cfg.idle_min):
        if os.path.isfile(marker):
            idle = _scr_get(marker)
        else:
            if t.pat.has_clear:
                rc, out, err = br.host("clear", term)
                _relay(out, err)
                ok = rc == 0
                if ok:
                    time.sleep(5)
            else:
                ok = send_jarvis(ctx, br, term, "/clear")
                if ok:
                    time.sleep(3)
            if not ok:
                _say("%s couldn't clear Jarvis; the events wait for the next tick" % _hm())
                return False
            _scr_put(marker, idle)
        if not send_jarvis(ctx, br, term, "[jarvis watch] Fresh session: Jarvis was idle %s min, so its cache had expired. You are Jarvis — "
                           "use the jarvis:run skill, read handoffs/JARVIS.md and %s, run handoffs/bin/jarvis status, then handle:%s"
                           % (idle, _open_name(ctx), events)):
            _say("%s cleared Jarvis but couldn't wake it; the prompt goes again next tick" % _hm())
            return False
        with contextlib.suppress(OSError):
            os.unlink(marker)
        t.log("cleared", kinds)
        _say("%s cleared Jarvis (idle %s min) and woke it:%s" % (_hm(), idle, events))
        return True
    if not send_jarvis(ctx, br, term, "[jarvis watch]" + events):
        _say("%s couldn't verify/reach Jarvis; the events wait for the next tick" % _hm())
        return False
    t.log("woke", kinds)
    _say("%s woke Jarvis:%s" % (_hm(), events))
    return True


def _drop_pending(state):
    with contextlib.suppress(OSError):
        os.unlink(pending_path(state))


def _lock(state):
    lk = pending_lock(state)
    try:
        return lk if lk.acquire() else None
    except OSError:
        return None


def watch_tick(ctx, br=None, pat=None, settings=None):
    """One pass: new handoffs, each running worker, then the batch (held JARVIS_BATCH_SEC from
    its first event so a burst costs Jarvis one turn, kept for an external Jarvis until acked)."""
    br = br or bridge.Bridge(ctx)
    pat = pat or Patterns.load(br)
    t = Tick(ctx, br, pat, settings or Settings(ctx))
    state = ctx.state
    for name, path in _handoffs(ctx):
        key = seen_key(name, path)
        if t.has(key):
            continue
        # not seen, so the rewrite with real results (a new mtime) wakes Jarvis; a worker that
        # never rewrites it is caught by the ended and stall paths
        status = handoff.field("status", path)
        if _is_done(status) and handoff_checks_pending(path):
            continue
        t.add(key)
        t.event("handoff handoffs/%s (%s)" % (name, status), "handoff")
    active = set()
    for line in openmd.running_lines(ctx.open):
        watch_worker(t, line, active)
    # a frozen-screen record whose worker is no longer running is stale (stop_run removes its own)
    try:
        names = os.listdir(state)
    except OSError:
        names = []
    for n in names:
        if n.startswith("screen-") and n[len("screen-"):] not in active and os.path.isfile(os.path.join(state, n)):
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(state, n))
    if not caps.lead_is_claude(ctx):
        term = openmd.jarvis_terminal(ctx.open)
        if term:
            _relay(*br.run("lead-watch", term)[1:])
    # this tick's events join the pending batch
    new = t.events
    lk = _lock(state)  # a lock held past its 30 s is broken; failing that, the merge goes ahead unlocked, as before
    try:
        opened = pending_get(state, "opened")
        if os.path.isfile(pending_path(state)) and not _DIGITS.fullmatch(opened):
            opened = "0"  # unreadable: send what's there now
        if new:
            opened = opened or str(_now())
            pending_put(state, opened, pending_get(state, "kinds") + t.kinds, pending_get(state, "events") + new,
                        pending_get(state, "nojarvis"), pending_get(state, "told"))
    finally:
        if lk:
            lk.release()
    if not opened:
        return 0
    # an external Jarvis (headless): nothing is typed in or cleared; the batch stays for
    # jarvis status until the lead acknowledges it (watch --ack), logged once per revision
    if openmd.jarvis_external(ctx.open) or (ctx.host == "headless" and not openmd.jarvis_terminal(ctx.open)):
        if not pending_get(state, "events"):
            return 0
        tok = pending_token(state)
        if pending_get(state, "told") == tok:
            return 0
        lk = _lock(state)
        if not lk:
            return 0
        try:
            if pending_token(state) == tok:
                pending_put(state, pending_get(state, "opened"), pending_get(state, "kinds"), pending_get(state, "events"),
                            pending_get(state, "nojarvis"), tok)
        finally:
            lk.release()
        t.log("external", pending_get(state, "kinds"))
        _say("%s alerts for the external Jarvis (jarvis status shows them; ack: jarvis watch --ack %s):%s"
             % (_hm(), tok, pending_get(state, "events")))
        return 0
    now = _now()
    if now - int(opened) < t.cfg.batch_sec:
        if new:
            _say("%s holding for the batch (due in %ds):%s" % (_hm(), int(opened) + t.cfg.batch_sec - now, new))
        return 0
    events, kinds = pending_get(state, "events"), pending_get(state, "kinds")
    if not events:
        _drop_pending(state)
        return 0
    term = openmd.jarvis_terminal(ctx.open)
    if not term:  # the batch waits for a Jarvis session; nojarvis is logged once per batch
        if not pending_get(state, "nojarvis"):
            t.log("nojarvis", kinds)
            pending_put(state, opened, kinds, events, "1")
            _say("%s events but no Jarvis session in %s:%s" % (_hm(), _open_name(ctx), events))
        elif new:
            _say("%s events but no Jarvis session in %s:%s" % (_hm(), _open_name(ctx), new))
        return 0
    if deliver(t, term, events, kinds):
        _drop_pending(state)
    return 0


# ---------------------------------------------------------------- watch --start / --stop on headless

def _owner(state):
    try:
        d = json.loads(textio.read_text(os.path.join(state, "watch.owner.json")))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else {}


def _pid_shown(state):
    """The PID in watch.pid, for "already running (pid …)"."""
    w = read_watch_pid(state)
    return w[0] if w else ""


def watch_start_headless(ctx):
    """watch --start on headless: a background job of the helper's (jarvis-watch), recorded by
    PID, start time, UID and generation in watch.owner.json; under watch.start.lock, and only
    once the loop has written its watch.pid (the ready handshake), so two starts make one loop."""
    state = ctx.state
    lock = os.path.join(state, "watch.start.lock")
    try:
        os.mkdir(lock)
    except OSError:
        a = None
        with contextlib.suppress(OSError):
            a = _now() - int(os.stat(lock).st_mtime)
        try:
            if a is None or a < 60:
                raise OSError()
            os.rmdir(lock)
            os.mkdir(lock)
        except OSError:
            raise Die("another jarvis watch --start is starting the watcher")
    try:
        if watch_running(ctx) is not None:
            print("jarvis watch is already running (pid %s)" % _pid_shown(state))
            return 0
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(state, "watch.pid"))
        rc, d = runs.hl(ctx, "job-start", "--name=jarvis-watch", "--command=handoffs/bin/jarvis watch")
        if rc != 0:
            raise Die("couldn't start the watcher: " + hl_msg(d))
        d = d or {}
        if d:
            owner = dict((k, d.get(k)) for k in ("job", "pid", "start", "uid", "generation", "log"))
            owner["root"] = ctx.rootp
            fsutil.atomic_replace(os.path.join(state, "watch.owner.json"), json.dumps(owner, indent=2, ensure_ascii=False) + "\n", 0o600)
        up = False
        for _ in range(50):
            if _scr_get(os.path.join(state, "watch.pid")):
                up = True
                break
            time.sleep(0.1)
    finally:
        with contextlib.suppress(OSError):
            os.rmdir(lock)
    if not up:
        _say("jarvis watch: started job %s, but its loop hasn't said it's up yet: its log is %s" % (hl_val(d, "job"), hl_val(d, "log")), err=True)
    print("started jarvis watch in the background on headless (job %s, pid %s); stop it: jarvis watch --stop" % (hl_val(d, "job"), hl_val(d, "pid")))
    return 0


def watch_stop_headless(ctx):
    """watch --stop: ends only the job watch --start recorded, and its files only if they are still its."""
    if ctx.host != "headless":
        raise Die("watch --stop stops a watcher that watch --start began on headless; on %s, close the watcher's terminal" % ctx.host)
    owner = _owner(ctx.state)
    if owner is None:
        print("no background watcher recorded here")
        return 0
    job, gen = _json_text(owner.get("job")), _json_text(owner.get("generation"))
    rc, d = runs.hl(ctx, "job-stop", "--job=" + job, "--grace=" + ctx.config.raw("JARVIS_STOP_GRACE", ""),
                    "--reap=" + ctx.config.raw("JARVIS_REAP", ""))
    if rc != 0:
        raise Die("watcher job %s: %s" % (job, hl_msg(d)))
    now = _owner(ctx.state)
    if now is not None and _json_text(now.get("generation")) == gen:  # its files go only if they still name the job just stopped
        for f in ("watch.owner.json", "watch.pid"):
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(ctx.state, f))
    logs.audit(ctx.state, "watch-stop", "-", "-", "job=" + job, "stopped")
    print("stopped jarvis watch (job %s)" % job)
    return 0


# ---------------------------------------------------------------- jarvis watch

def _log_tick_error(ctx):
    """A tick that crashed: its traceback in core-errors.log (0600), and the loop goes on."""
    text = "%s pid=%d argv=['watch'] (a tick; the loop went on)\n%s\n" % (logs.stamp(), os.getpid(), traceback.format_exc())
    try:
        os.makedirs(ctx.state, exist_ok=True)
        fd = os.open(os.path.join(ctx.state, ERRLOG), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(fd, textio.encode(text))
        finally:
            os.close(fd)
        return "handoffs/.jarvis/" + ERRLOG
    except OSError:
        sys.stderr.write(text)
        return "above"


def settled_stamps(stamps, tries=10, wait=1.0, stamp_fn=pkg_stamps):
    """The package's stamps once two reads a second apart agree (an upgrade mid-copy settles
    first); None while it still changes after the tries, so the loop ticks on the code it has."""
    for _ in range(tries):
        time.sleep(wait)
        again = stamp_fn()
        if again == stamps:
            return stamps
        stamps = again
    return None


def reexec(ctx):
    """The same process, back through bin/jarvis on the new files (core_exec keeps the PID)."""
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(ctx.bash, [ctx.bash, ctx.runner, "watch"], bridge.bridge_env(os.environ))


def cmd_watch(ctx, args, br=None, sleep=time.sleep, ticks=None):
    """jarvis watch [--once | --start | --stop | --ack <token>]. ticks bounds the loop (tests)."""
    arg = args[0] if args else ""
    if arg == "--ack":
        return watch_pending_ack(ctx, args[1] if len(args) > 1 else "")
    if arg == "--stop":
        return watch_stop_headless(ctx)
    runs.need_host(ctx)
    os.makedirs(ctx.state, exist_ok=True)
    br = br or bridge.Bridge(ctx)
    if arg == "--once":
        return watch_tick(ctx, br)
    if arg == "--start":
        if ctx.host == "headless":
            return watch_start_headless(ctx)
        if watch_running(ctx) is not None:
            print("jarvis watch is already running (pid %s)" % _pid_shown(ctx.state))
            return 0
        rc, out, err = br.host("run", "jarvis-watch", "handoffs/bin/jarvis watch")
        _relay(out, err)
        if rc == 0:
            print("started jarvis watch in its own terminal on %s" % ctx.host)
        return rc
    settings, sec = Settings(ctx), watch_sec(ctx)
    pid_file = os.path.join(ctx.state, "watch.pid")
    w = read_watch_pid(ctx.state)
    again = w is not None and w[0] == str(os.getpid())  # this process, back after an upgrade's re-exec
    if not again and watch_running(ctx) is not None \
            and not (ctx.config.raw("JARVIS_HEADLESS_JOB", "") and not os.path.isfile(pid_file)):
        raise Die("jarvis watch is already running (pid %s)" % _pid_shown(ctx.state))
    pat = Patterns.load(br)
    fsutil.atomic_replace(pid_file, watch_pid_line() + "\n", 0o600)
    if not again:  # the first pass only learns what's already there
        seen = os.path.join(ctx.state, "watch.seen")
        for name, path in _handoffs(ctx):
            fsutil.append_line(seen, seen_key(name, path))
    raw = ctx.config.raw
    print("jarvis watch: every %ss (handoffs, limits, prompts, workers frozen %s+ min); %s; clears Jarvis first after %s min idle. Ctrl-C to stop."
          % (raw("JARVIS_WATCH_SEC", ""), raw("JARVIS_STALL_MIN", ""),
             "batches events for %ss, then wakes Jarvis once" % raw("JARVIS_BATCH_SEC", "") if settings.batch_sec > 0 else "wakes Jarvis at once",
             raw("JARVIS_IDLE_MIN", "")))
    sys.stdout.flush()
    stamps = pkg_stamps()
    n = 0
    while ticks is None or n < ticks:
        n += 1
        sleep(sec)
        if pkg_stamps() != stamps and settled_stamps(pkg_stamps()) is not None:
            _say("%s jarvis watch: the core's files changed (an upgrade): restarting the watcher on them" % _hm())
            reexec(ctx)
        try:
            watch_tick(ctx, br, pat, settings)
        except Die as e:
            _say("jarvis: %s" % e.msg, err=True)
        except Exception as e:  # noqa: BLE001 — one bad tick must not end the watcher
            where = _log_tick_error(ctx)
            msg = ("%s: %s" % (type(e).__name__, e)).splitlines()[0] if str(e) else type(e).__name__
            _say("jarvis: internal error in a watch tick: %s (details: %s); the watcher goes on" % (msg, where), err=True)
    return 0
