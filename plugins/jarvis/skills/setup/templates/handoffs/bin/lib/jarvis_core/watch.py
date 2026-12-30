"""lib/watch.sh's watcher on the core: its primitives, read and written as bash does, and the
loop built on them.

  handoff_since / handoff_checks_pending   has the brief's worker handed off since a time?
  watch_event                              a worker's last hook event of its own run
  pending_* / watch_pending_ack            the batch held before waking Jarvis (watch.pending)
  watch_running / watch_pid_line           is a watcher alive for this checkout?
  pkg_stamps                               the core's files, so a watcher sees an upgrade
  watch_tick                               one pass: handoffs, workers' screens and events, the batch
  deliver / send_jarvis                    the batch typed into Jarvis, counted only once it arrived
  Lead                                     a managed lead as one tick sees it: the hold and the generation pin
  Handover                                 the automatic quota handover: snapshot job, decision, one request
  cmd_watch                                jarvis watch: the loop, --once, --start, --stop, --ack, --pr-status
  PrLoop / _pr_*                           opt-in PR polling (pr_watch.py) and PR alerts' wake rules (watch_pending.py)

bash keeps what it still calls itself (lib/watch.sh): the patterns, which the core reads once
through `_bridge watch-patterns`, a non-Claude Jarvis's limit check and wake (lib/lead.sh's
logic, bridged as lead-watch and lead-wake). A worker's budget is budget.py's (budget_tick).
The formats are frozen: an old bash watcher can run beside these during an upgrade."""
import concurrent.futures
import contextlib
import copy
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sys
import time
import traceback

from jarvis_core import Die, bridge, budget, caps, cksum, context, fsutil, handoff, lead_cli, lead_quota, lead_state, logs, machine, openmd, procs, pr_watch, prompt_guard, records, runs, textio, watch_pending
from jarvis_core.locks import MkdirLock

NON_HANDOFFS = ("OPEN.md", "OPEN.*.md", "OPEN-*.md", "TEMPLATE.md", "JARVIS.md", "LESSONS.md", "NOTES.md")
EVENT_AGENTS = ("claude", "codex", "opencode", "agy")
EVENT_KINDS = ("working", "stop", "permission", "waiting", "ended")

_SP = "[ \t\n\v\f\r]"  # [[:space:]]
_INT = re.compile(r"[ \t\n\v\f\r]*[-+]?[0-9]+[ \t\n\v\f\r]*")  # what test's -ge takes
_CHECKS = re.compile("^## Checks run%s*$" % _SP)
# not "no checks pending", nor a test that is called check_pending ("pytest -k check_pending: 3 passed")
_PLACEHOLDER = re.compile(r"(?<!no )(?:results|checks) pending|(?:full_brew2|check_pending)\W*$")
_LONE = re.compile(r"^(pending|tbd|todo|running\.\.\.|in progress(\.\.\.)?)$")
_BULLET = re.compile("^%s*([-*+]%s*)?" % (_SP, _SP))
_TRAIL = re.compile("%s*$" % _SP)
_BRIEF_LEAD = re.compile(r"^[^A-Za-z0-9_/]*")
_NAME_CHAR = re.compile(r"[A-Za-z0-9_.-]")
_EVENT = re.compile(r'^[{]"t":([0-9]+),"kind":"([a-z]+)","run":"([^"]*)"')
_DIGITS = re.compile(r"[0-9]+")
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")  # in an event line, a CR or LF typed into Jarvis's terminal submits it early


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


def pending_put(state, opened, kinds, events, nojarvis="", told="", meta=None):
    """The whole batch, written to a 0600 temp file beside it and renamed over it; newlines in
    events become spaces. meta: PR alerts' sixth line (watch_pending.py), never written when
    there is none. False when it couldn't be written."""
    return watch_pending.put(state, opened, kinds, events, nojarvis, told, meta)


def _pending_meta(state):
    """The batch's sixth line exactly as written (PR alerts), else None: a rewrite of
    nojarvis or told keeps it."""
    p = watch_pending.read(state)
    return p.raw if p is not None else None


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
        p = watch_pending.read(ctx.state)
        if p is not None and p.meta and not pr_watch.retire_ids(ctx.state, p.ids()):
            raise Die("can't update handoffs/.jarvis/%s: the alerts are kept; try again" % pr_watch.STATE_FILE)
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
        self.pr = pr_watch.PrConfig.from_ctx(ctx)  # off (and never read further) unless JARVIS_PR_POLL_MIN > 0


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
        self.done = set()  # running lines whose worker is through (ended, limited, exited): PR alerts needn't wait on them
        self._lead = None

    def read_lead(self):
        """The lead as this tick sees it (Lead): read once, the first time it is asked for."""
        if self._lead is None:
            self._lead = Lead(self.ctx)
        return self._lead

    lead = property(read_lead)

    def has(self, key):
        return key in self.seen

    def add(self, key):
        fsutil.append_line(self.seen_path, key)
        self.seen.add(key)

    def event(self, text, kind):
        """One event line: control characters in it (a CR or LF from a file name or status) become a space."""
        self.events += " %s;" % _CTRL.sub(" ", text)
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


def watch_once(t, key, kind, text, src="headless"):
    """An event added once, by its dedup key (a headless worker's, or this machine's)."""
    if t.has(key):
        return
    t.add(key)
    t.event(text, kind)
    t.log("source", kind + ":" + src)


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
    if ph in ("exited", "interrupted"):
        t.done.add(run)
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
            t.done.add(run)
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
        t.done.add(run)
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
            # since this run was spawned: an earlier run's handoff may still sit there
            if stale >= cfg.stall_min and not handoff_since(ctx, m.group(0) if m else "", rs.get(run, "spawned") or 0):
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
    return _send(ctx, br, term, text) == 0


def _send(ctx, br, term, text):
    """send_jarvis's answer as an exit code: 0 delivered, else the send's own (a managed lead's
    overlay says 69, 74, 75 or 76: lead_cli's HOST_*), or 1 for a screen that didn't change.
    A managed lead's (pinned) send that went through but whose screen didn't change is 74:
    the supervisor took the text, so whether it arrived is unknown, never "not sent"."""
    sec = ctx.config.raw("JARVIS_WAKE_VERIFY_SEC", "") or ""
    if not _DIGITS.fullmatch(sec) or runs.hl_is(ctx, term):
        sec = "0"
    before = ""
    if sec != "0":
        before = _subst(br.host("read", term, "40")[1])
    rc = br.host("send", term, text)[0]
    if rc != 0:
        logs.watch_log(ctx.state, "wake-failed", "send")
        return rc
    if not before:
        return 0
    for _ in range(int(sec) * 2):
        time.sleep(0.5)
        after = _subst(br.host("read", term, "40")[1])
        if after and after != before:
            return 0
    logs.watch_log(ctx.state, "wake-failed", "unchanged")
    if (getattr(br, "env", None) or {}).get(EXPECT):
        _say("%s sent to Jarvis (%s), but its screen hasn't changed in %ss: whether the wake arrived is unknown" % (_hm(), term, sec))
        return HOST_UNKNOWN
    _say("%s sent to Jarvis (%s), but its screen hasn't changed in %ss: the wake didn't arrive" % (_hm(), term, sec))
    return 1


def deliver(t, term, events, kinds):
    """The due batch to Jarvis: True once delivered (the caller drops watch.pending), False
    when it stays for a later tick. A managed lead's sends and its /clear are pinned to the
    generation this tick read (Lead), so none crosses into a new one; what the lead should
    know about an earlier wake rides along as a note (the batch itself is unchanged). Nothing
    goes while the lead is held (lead_held), whoever calls."""
    lead = t.lead
    if lead.hold is not None:
        return False
    text = events + lead.notes()
    with _pinned(t.br, lead.generation):
        rc = _deliver(t, term, text, kinds)
    lead.sent(t, rc, text)
    return rc == 0


def _deliver(t, term, events, kinds):
    """deliver's exit code: 0 delivered, else why not (_send's). A non-Claude Jarvis goes
    through lead.sh's wake (lead-wake); a Claude one idle past JARVIS_IDLE_MIN is cleared
    first, and a clear whose fresh prompt didn't arrive (claude-clear-pending holds the idle
    minutes) sends only the prompt again: to the generation that was cleared, never another."""
    ctx, br, lead = t.ctx, t.br, t.lead
    idle = jarvis_idle_min(ctx)
    if not caps.lead_is_claude(ctx):
        # a non-Claude Jarvis: its own clear command, and a failed send keeps the batch
        lead.stale_prompt(t)
        rc, out, err = br.run("lead-wake", idle, events, kinds)
        _relay(out, err)
        return rc
    marker = os.path.join(ctx.state, "claude-clear-pending")
    if os.path.isfile(marker):
        lead.stale_marker(t, marker)
    if os.path.isfile(marker) or (idle and int(idle) >= t.cfg.idle_min):
        if os.path.isfile(marker):
            idle = _scr_get(marker)
        else:
            if t.pat.has_clear:
                rc, out, err = br.host("clear", term)
                _relay(out, err)
                if rc == 0:
                    time.sleep(5)
            else:
                rc = _send(ctx, br, term, "/clear")
                if rc == 0:
                    time.sleep(3)
            if rc != 0:
                _say("%s couldn't clear Jarvis; the events wait for the next tick" % _hm())
                return rc
            lead.mark_clear(marker)
            _scr_put(marker, idle)
        rc = _send(ctx, br, term, "[jarvis watch] Fresh session: Jarvis was idle %s min, so its cache had expired. You are Jarvis — "
                   "use the jarvis:run skill, read handoffs/JARVIS.md and %s, run handoffs/bin/jarvis status, then handle:%s"
                   % (idle, _open_name(ctx), events))
        if rc != 0:
            _say("%s cleared Jarvis but couldn't wake it; the prompt goes again next tick" % _hm())
            return rc
        for f in (marker, marker + CLEAR_GEN):
            with contextlib.suppress(OSError):
                os.unlink(f)
        t.log("cleared", kinds)
        _say("%s cleared Jarvis (idle %s min) and woke it:%s" % (_hm(), idle, events))
        return 0
    rc = _send(ctx, br, term, "[jarvis watch]" + events)
    if rc != 0:
        _say("%s couldn't verify/reach Jarvis; the events wait for the next tick" % _hm())
        return rc
    t.log("woke", kinds)
    _say("%s woke Jarvis:%s" % (_hm(), events))
    return 0


# ---------------------------------------------------------------- a managed lead: hold and pin

EXPECT = "JARVIS_LEAD_EXPECT_GENERATION"  # lead_cli's pin: the supervisor refuses a send once the lead moved past it
HOST_GONE, HOST_UNKNOWN, HOST_HELD, HOST_MOVED = 69, 74, 75, 76  # lead_cli's exit codes for host ops on the lead
RUN_DIR = "lead-run"            # lead_supervisor.RUN_DIR
SEND = "watch-send.json"        # lead-run/: the last wake of a managed lead; handovers/<id>/: one the outgoing lead may have got
CLEAR_GEN = ".generation"       # claude-clear-pending.generation: the generation the watcher's /clear went to
JUST_BEFORE_SEC = 120           # a wake this close before a handover opened may not have been handled before it
_RC_SAY = {HOST_GONE: "no lead supervisor runs it", HOST_HELD: "its input is held (a handover in flight, or it is busy)",
           HOST_MOVED: "it moved to a new generation since this tick read it",
           HOST_UNKNOWN: "its supervisor took the text but never answered, so whether it arrived is unknown"}


@contextlib.contextmanager
def _pinned(br, gen):
    """The bridge's calls in this block carry JARVIS_LEAD_EXPECT_GENERATION=gen (none for None)."""
    env = getattr(br, "env", None)
    if gen is None or env is None:
        yield
        return
    old = env.get(EXPECT)
    env[EXPECT] = str(gen)
    try:
        yield
    finally:
        if old is None:
            env.pop(EXPECT, None)
        else:
            env[EXPECT] = old


def _at(rec):
    v = rec.get("at")
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            v = json.loads(fh.read(64 * 1024))
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def _private(path, base):
    """path, inside base (the state folder), as 0700 directories: each one under base made here
    0700 (handovers/ and handovers/<id>/ as lead_state.archive makes them), none a symlink;
    False when it can't be. Read as written, never normalized first: relpath would collapse
    a symlink/.. before the walk below could see the symlink, so any .. is refused."""
    root = base.rstrip(os.sep) + os.sep
    if not path.startswith(root):
        return False
    parts = [part for part in path[len(root):].split(os.sep) if part not in ("", os.curdir)]
    if not parts or os.pardir in parts:
        return False
    p = base
    for part in parts:
        p = os.path.join(p, part)
        try:
            os.mkdir(p, 0o700)
        except FileExistsError:
            pass
        except OSError:
            return False
        if os.path.islink(p) or not os.path.isdir(p):
            return False
    return True


def _write_json(path, doc, base):
    if _private(os.path.dirname(path), base):
        with contextlib.suppress(OSError, lead_state.StateError):
            lead_state.write_atomic(path, json.dumps(doc, sort_keys=True).encode("utf-8") + b"\n")


class Lead:
    """The lead as one tick sees it, lead-owner.json read once (context.effective_lead).
    managed: the owner state rules. generation: what every send and /clear this tick is
    pinned to (None: unmanaged, or nothing may be sent). hold: why nothing goes to Jarvis
    now, None when deliveries go: a handover preparing, quiescing or starting, one failed
    with no owner, or an owner state that can't be trusted. Pending events stay as they are
    and go to whoever owns the lead when it ends (the new lead after --accept, the source
    after a transition that ended before it was stopped). A stale owner (active, its
    supervisor gone) is unmanaged here, as the hooks and the host overlay have it."""

    def __init__(self, ctx):
        self.ctx = ctx
        eff = context.effective_lead(ctx)
        src = eff["source"]
        self.managed = src in ("runtime", "unavailable", "invalid")
        self.generation = eff["generation"] if src == "runtime" and eff["deliver"] else None
        self.doc = None
        if self.managed and src != "invalid":
            with contextlib.suppress(lead_state.StateError):
                self.doc = lead_state.load(ctx.state)
        self.hold, self.hold_key = None, ""
        if self.managed and not eff["deliver"]:
            req = (self.doc or {}).get("request") or {}
            self.hold = "handover %s %s" % (req["id"], eff["phase"]) if req.get("id") else (eff.get("reason") or src)
            self.hold_key = "%s %s" % (req.get("id") or "-", eff.get("phase") or src)
        self.run = os.path.join(ctx.state, RUN_DIR)
        if self.managed:
            self._archive_send()

    def _archive_send(self):
        """The last wake went to a generation now handing over (or handed over): it may have
        reached that lead too late for it to act, so it goes into the handover's archive
        (handovers/<id>/watch-send.json: generation, content hash, time), once, for the
        successor to be told. Only a wake sent JUST_BEFORE_SEC before the request opened, or
        later, or one whose outcome is unknown."""
        rec = _read_json(os.path.join(self.run, SEND))
        doc = self.doc
        if not rec or rec.get("archived") or doc is None:
            return
        req, act = doc["request"], doc["active"]
        rid = created = None
        if req and req["source"]["generation"] == rec.get("generation"):
            rid, created = req["id"], req["created_at"]
        elif act and act["generation"] != rec.get("generation"):
            rid = act.get("request_id")
            if rid:
                created = (_read_json(os.path.join(lead_state.archive_dir(self.ctx.state), rid, "request.json")) or {}).get("created_at")
        else:
            return  # the current generation's own wake: nothing to tell anyone
        if rid and (rec.get("outcome") == "unknown" or not isinstance(created, (int, float))
                    or _at(rec) >= created - JUST_BEFORE_SEC):
            path = os.path.join(lead_state.archive_dir(self.ctx.state), rid, SEND)
            if not os.path.lexists(path):
                _write_json(path, dict(rec, request_id=rid), self.ctx.state)
        _write_json(os.path.join(self.run, SEND), dict(rec, archived=rid or "-"), self.ctx.state)

    def notes(self):
        """What the lead should know about earlier wakes, as event lines: the last one to this
        generation went unanswered (so this may repeat it), or one sent to the lead it took
        over from may have reached that lead just before the handover froze."""
        if self.generation is None:
            return ""
        out = ""
        rec = _read_json(os.path.join(self.run, SEND))
        if rec and rec.get("generation") == self.generation and rec.get("outcome") == "unknown":
            out += " note: the watcher's last wake (%s) got no answer, so it may already have arrived: these alerts may repeat it;" \
                % time.strftime("%H:%M", time.localtime(_at(rec)))
        old = self._handed()
        if old:
            out += (" note: a watcher wake sent to the outgoing lead (generation %s, %s, sha256 %s) just before handover %s "
                    "froze may have reached it: reconcile what it asked before redoing it;"
                    % (old.get("generation"), time.strftime("%H:%M", time.localtime(_at(old))),
                       str(old.get("sha256", ""))[:12], old.get("request_id")))
        return out

    def _handed(self):
        act = (self.doc or {}).get("active") or {}
        rid = act.get("request_id")
        if not rid or act.get("generation") != self.generation:
            return None
        old = _read_json(os.path.join(lead_state.archive_dir(self.ctx.state), rid, SEND))
        return old if old and not old.get("told_generation") else None

    def sent(self, t, rc, text):
        """After a delivery to a managed lead: its record (lead-run/watch-send.json), and why not."""
        if self.generation is None:
            return
        if rc in (0, HOST_UNKNOWN):
            _write_json(os.path.join(self.run, SEND), {"generation": self.generation, "at": _now(),
                                                       "sha256": hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest(),
                                                       "outcome": "sent" if rc == 0 else "unknown"}, self.ctx.state)
        if rc == 0:
            old = self._handed()
            if old:
                rid = old.get("request_id")
                _write_json(os.path.join(lead_state.archive_dir(self.ctx.state), rid, SEND),
                            dict(old, told_generation=self.generation, told_at=_now()), self.ctx.state)
        elif rc in _RC_SAY:
            if rc == HOST_UNKNOWN:
                t.log("wake-unknown", str(self.generation))
            _say("%s the managed lead (generation %d): %s; the alerts stay as they are%s"
                 % (_hm(), self.generation, _RC_SAY[rc], ", and go again marked as a possible repeat" if rc == HOST_UNKNOWN else ""))

    def mark_clear(self, marker):
        """The /clear just went to this generation: claude-clear-pending's generation beside it."""
        g = marker + CLEAR_GEN
        if self.generation is None:
            with contextlib.suppress(OSError):
                os.unlink(g)
        else:
            _scr_put(g, str(self.generation))

    def _stale(self, gen):
        return (gen or "") != ("" if self.generation is None else str(self.generation))

    def stale_marker(self, t, marker):
        """A Claude lead's clear-pending marker from another generation (or none recorded while
        the lead is managed): archived and removed, its fresh prompt never sent to this lead."""
        gen = _scr_get(marker + CLEAR_GEN)
        if not self._stale(gen):
            return
        self._archive_clear(t, {"kind": "claude-clear-pending", "generation": gen, "idle": _scr_get(marker)})
        for f in (marker, marker + CLEAR_GEN):
            with contextlib.suppress(OSError):
                os.unlink(f)

    def stale_prompt(self, t):
        """A non-Claude lead's lead.state "prompt: pending" from another generation: archived
        here; lib/watch.sh's watch_lead_wake drops it by the same rule and never types it."""
        try:
            lines = textio.read_lines(os.path.join(self.ctx.state, "lead.state"))
        except OSError:
            return
        gen = records.value_of(lines, "prompt_generation") or ""
        if records.value_of(lines, "prompt") == "pending" and self._stale(gen):
            self._archive_clear(t, {"kind": "lead.state prompt pending", "generation": gen})

    def _archive_clear(self, t, what):
        act = (self.doc or {}).get("active") or {}
        req = (self.doc or {}).get("request") or {}
        rid = act.get("request_id") or req.get("id")
        d = os.path.join(lead_state.archive_dir(self.ctx.state), rid) if rid else self.run
        _write_json(os.path.join(d, "stale-clear.%d.json" % int(time.time() * 1000)),
                    dict(what, current_generation=self.generation, archived_at=_now()), self.ctx.state)
        t.log("clear-archived", what["generation"] or "-")
        _say("%s an earlier clear of Jarvis (generation %s) was for another lead: archived, its prompt not sent to this one"
             % (_hm(), what["generation"] or "unknown"))


def lead_held(t, new):
    """A managed lead's transition holds every delivery: True while it does. Nothing is typed
    and nothing in watch.pending changes (its token included); said and logged once per
    request and phase."""
    lead = t.lead
    if lead.hold is None:
        return False
    key = "lead-hold %s" % lead.hold_key
    if not t.has(key):
        t.add(key)
        t.log("lead-hold", lead.hold_key.split(" ")[-1])
        _say("%s alerts held for Jarvis: %s; they go to the lead once the handover ends (jarvis handover --status)"
             % (_hm(), lead.hold))
    elif new:
        _say("%s held for the handover:%s" % (_hm(), new))
    return True


# ---------------------------------------------------------------- the automatic handover (2C-2a)

HOLD = "handover.hold"  # why the last automatic handover was held, "<epoch> <reason>": said and logged when it changes
REFRESH_SEC = 10  # the agy quota refresh job's deadline
REFRESH_RETRY_SEC = 60  # a refresh that wrote no agy-quota.tried (a lock it couldn't take) isn't started again sooner


class Handover:
    """The watcher's automatic quota handover, run each tick after local collection and before
    the lead is read for delivery, with or without pending events. Read-only until a request
    is due: the quota snapshot runs as lead_quota's BoundedJob, polled across ticks (watch
    --once alone waits for its one bounded job), cached CACHE_SEC per generation and quota
    files; a timeout or a damaged result is unknown and asks for nothing. Each agent's
    depletion episode is kept current (written only when it changed, revision-checked), then
    decide. A request is persisted once (lead_cli.open_request on the revision decided on:
    of two watchers, or watch --once racing the loop, one wins and the other logs it) with
    its attempt consumed, then started through the supervisor: the preparation, or an
    emergency's handover. Never through deliver: the 2C-1 hold fences ordinary delivery from
    then on. While preparing, a preparation still queued is typed at the source's next stop
    (one wake: the supervisor marks it sent), and a limit bound to the source's generation
    moves the request on to quiescing (an emergency: no wait for --exec). A transition in any
    other phase is the supervisor's: nothing here resumes, resets or relaunches it.
    While agy leads or is the target, its quota is refreshed by a second BoundedJob
    (jarvis-provider.py --refresh-agy-quota, whose machine-wide lock and agy-quota.tried every
    repo shares), at most every JARVIS_AGY_QUOTA_REFRESH_MIN; the new agy-quota.json's stamp
    then invalidates the cached snapshot."""

    def __init__(self, ctx, sync=False, argv=None, clock=time.monotonic, refresh_argv=None):
        self.ctx, self.sync, self.argv, self.refresh_argv, self.clock = ctx, sync, argv, refresh_argv, clock
        self.cache = lead_quota.Cache(clock=clock)
        self.job = self.job_key = None
        self.refresh_job = self.refresh_at = None

    def shutdown(self):
        """A snapshot or refresh job still running is killed (its own session) and reaped."""
        for job in (self.job, self.refresh_job):
            if job is not None:
                job.stop()
        self.job = self.refresh_job = None

    def _reap(self):
        """Never waits: a finished child is reaped now, on every tick, whatever it returns early
        for. The snapshot's result stays for _snapshot; the refresh's is of no use."""
        if self.job is not None:
            self.job.poll()
        if self.refresh_job is not None and self.refresh_job.poll() is not None:
            self.refresh_job = None

    def _write(self, change, **checks):
        return lead_state.update(self.ctx.state, change, **checks)

    def tick(self, t):
        ctx = self.ctx
        self._reap()
        try:
            doc = lead_state.load(ctx.state)
        except lead_state.StateError:
            return  # untrusted: the 2C-1 hold has it, and nothing automatic runs
        if doc is None:
            return
        try:
            info = lead_cli.live_info(ctx, doc)
        except Die:
            info = None  # ps can't tell: no automatic move
        if doc["phase"] == "preparing":
            self._held(t, None)  # a request is open: what held the last one no longer does
            return self._preparing(t, doc, info)
        settings = lead_quota.Settings.from_ctx(ctx)
        self._refresh(doc, info, settings)  # before the gate below: a stale agy reading is when it's needed
        scope = lead_state.supported_scope(ctx)
        blank = lead_quota.observation("-")
        pre = lead_quota.decide(doc, settings, blank, blank, {}, time.time(), scope_error=scope, supervisor_ok=info is not None)
        if not pre.reason.startswith("source-unknown"):  # off, not ours, or in flight: no reading needed
            return self._held(t, None)
        snap = self._snapshot(doc)
        if snap is None or "error" in snap:
            return
        self._decide(t, doc, info, settings, scope, snap)

    def _refresh(self, doc, info, settings):
        """Starts the agy quota refresh when it is due: automatic handovers on, a live supervisor,
        an active lead with agy as it or its target, JARVIS_AGY_QUOTA_REFRESH_MIN above 0, the agy
        CLI there, and agy-quota.tried missing, unreadable, ahead of the clock or that many
        minutes old. Polled like the snapshot; only a synchronous tick (watch --once) waits."""
        ctx = self.ctx
        if self.refresh_job is not None or not settings.enabled or info is None or doc["phase"] != "active":
            return
        src = doc["active"]["agent"]
        target, _ = settings.target_for(src)
        if "agy" not in (src, target and target["agent"]):
            return
        if self.refresh_at is not None and self.clock() - self.refresh_at < REFRESH_RETRY_SEC:
            return
        mins = refresh_min(ctx)
        if not mins or shutil.which(ctx.config.raw("JARVIS_AGY_BIN") or "agy") is None:
            return
        try:
            with open(os.path.join(ctx.jhome, "agy-quota.tried"), encoding="utf-8") as fh:
                tried = fh.readline().strip()
        except (OSError, ValueError):
            tried = ""
        now = _now()
        if _DIGITS.fullmatch(tried) and int(tried) <= now and now - int(tried) < mins * 60:
            return
        argv = self.refresh_argv or [sys.executable, "-I", "-B", os.path.join(ctx.lib, os.pardir, "jarvis-provider.py"),
                                     "--refresh-agy-quota", "--home", ctx.jhome]
        self.refresh_at = self.clock()
        self.refresh_job = lead_quota.BoundedJob(argv, timeout=REFRESH_SEC, env=lead_quota.job_env(ctx), cwd=ctx.root).start()
        if self.sync:
            self.refresh_job.wait()  # watch --once: the snapshot below reads what it wrote
        self._reap()

    def _snapshot(self, doc):
        """The cached snapshot, or the job's result once it has one ({"error": why} when it
        failed); None while it runs."""
        ctx = self.ctx
        key = (doc["active"]["generation"], lead_quota.quota_stamps(ctx.jhome, ctx.state))
        snap = self.cache.get(key)
        if snap is not None:
            return snap
        if self.job is None:
            argv = self.argv or lead_quota.snapshot_argv(time.time())
            self.job = lead_quota.BoundedJob(argv, env=lead_quota.job_env(ctx), cwd=ctx.root).start()
            self.job_key = key
        res = self.job.wait() if self.sync else self.job.poll()
        if res is None:
            return None
        self.job, (status, val) = None, res
        if status != "ok" or not lead_quota.valid_snapshot(val):
            val = {"error": "%s: %s" % (status, val if status != "ok" else "a damaged snapshot")}
        self.cache.put(self.job_key, val)
        return val if self.job_key == key else None  # a quota file changed meanwhile: read again

    def _decide(self, t, doc, info, settings, scope, snap):
        ctx = self.ctx
        now = time.time()
        act = doc["active"]
        src = act["agent"]
        obs, health = snap["observations"], snap["health"]
        limit = lead_quota.bound_limit(lead_quota.read_limit(ctx.state), act, doc["terminal"])
        band = {}

        def claude_band():
            if "claude" not in band:
                band["claude"] = caps.band(t.br, timeout=2)
            return band["claude"]
        eps = {}
        for agent in lead_state.AGENTS:
            ep = doc["episodes"].get(agent)
            b = claude_band() if agent == "claude" and ep and lead_quota.healthy(obs[agent], settings) else None
            eps[agent] = lead_quota.observe_episode(ep, obs[agent], settings, now, limit and agent == src, b)
        if eps != doc["episodes"]:
            try:
                doc = self._write(lambda d: lead_state.validate(dict(d, episodes=eps)), revision=doc["revision"], phase="active")
            except (lead_state.Conflict, lead_state.Busy, lead_state.StateError):
                return  # another writer moved it: decide again next tick, on what it wrote
        target, _ = settings.target_for(src)
        tgt = target["agent"] if target else lead_cli.other(src)
        pre = lead_cli.preflight(ctx, target) if target else None
        d = lead_quota.decide(doc, settings, obs[src], obs[tgt], health[tgt], now, limit, None, scope, info is not None, pre)
        if d.action == "request" and tgt == "claude":
            d = lead_quota.decide(doc, settings, obs[src], obs[tgt], health[tgt], now, limit, claude_band(), scope, True, pre)
        if d.action == "hold":
            return self._held(t, d.reason)
        self._held(t, None)
        if d.action == "request":
            self._open(t, doc, info, settings, d, obs[src], obs[tgt], now)

    def _open(self, t, doc, info, settings, d, src_obs, tgt_obs, now):
        act = doc["active"]
        try:
            doc = lead_cli.open_request(self.ctx, doc, d.target, d.request_reason, d.emergency, settings, now,
                                        source_obs=src_obs, target_obs=tgt_obs, write=self._write)
        except (lead_state.Conflict, lead_state.Busy, lead_state.StateError) as e:
            t.log("handover-race", d.request_reason)
            _say("%s automatic handover not opened here: %s (another watcher's, or the lead's own, came first)" % (_hm(), e))
            return
        req = doc["request"]
        t._lead = None  # this tick's deliveries see the new phase, and hold
        t.log("handover-request", d.request_reason)
        _say("%s automatic handover %s: %s/%s generation %d is %s; %s/%s takes over%s"
             % (_hm(), req["id"], act["agent"], act["model"], act["generation"], d.request_reason, req["target"]["agent"],
                req["target"]["model"], " now (an emergency: no preparation turn)" if d.emergency
                else " once it has prepared (until %s)" % time.strftime("%H:%M", time.localtime(req["deadline_at"]))))
        self._start(t, doc, info)

    def _start(self, t, doc, info):
        try:
            rep = lead_cli.start_request(self.ctx, info, doc)
        except Die as e:
            rep = {"ok": False, "error": e.msg}
        req = doc["request"]
        if req["emergency"]:
            if not rep.get("ok"):
                _say("%s the supervisor didn't answer (%s): it stops the source on its own next tick" % (_hm(), rep.get("error")))
        elif rep.get("ok") and rep.get("sent") and not rep.get("already"):
            t.log("handover-prepare", req["id"][:8])
            _say("%s handover %s: preparation typed into the lead" % (_hm(), req["id"]))
        elif rep.get("ok") and rep.get("queued"):
            _say("%s handover %s: the lead is busy, its preparation goes at its next stop" % (_hm(), req["id"]))
        elif not rep.get("ok"):
            _say("%s handover %s: preparation not delivered (%s); the watcher tries at the lead's next stop, and at the "
                 "deadline the handover is written from %s" % (_hm(), req["id"], rep.get("error"), _open_name(self.ctx)))

    def _preparing(self, t, doc, info):
        """A request preparing: a limit bound to the source's generation sends it on to quiescing
        now; else a preparation not yet sent goes once the source has stopped."""
        if info is None:
            return  # its supervisor is gone: jarvis handover --status, never this watcher
        req = doc["request"]
        if lead_quota.bound_limit(lead_quota.read_limit(self.ctx.state), doc["active"], doc["terminal"]):
            try:
                self._write(lambda d: lead_state.begin_quiesce(d, req["id"]), revision=doc["revision"], phase="preparing",
                            request_id=req["id"])
            except (lead_state.Conflict, lead_state.Busy, lead_state.StateError):
                return
            t._lead = None
            t.log("handover-emergency", "limit")
            _say("%s handover %s: the lead hit its limit while preparing: it is stopped now, the handover written from %s"
                 % (_hm(), req["id"], _open_name(self.ctx)))
            with contextlib.suppress(Die):
                lead_cli.rpc(self.ctx, info, "handover", request_id=req["id"])
            return
        if req["prepare_sent"] or req["emergency"] or not lead_cli.source_idle(self.ctx, doc):
            return
        self._start(t, doc, info)

    def _held(self, t, reason):
        """The hold reason, said and logged (handover-hold) only when its kind changes; None clears it."""
        path = os.path.join(self.ctx.state, HOLD)
        if reason is None:
            with contextlib.suppress(OSError):
                os.unlink(path)
            return
        kind = reason.split(":", 1)[0]
        old = _scr_get(path).split(" ", 1)[1:]
        if old and old[0].split(":", 1)[0] == kind:
            return
        _scr_put(path, "%d %s" % (_now(), _CTRL.sub(" ", reason)[:300]))
        t.log("handover-hold", kind)
        _say("%s automatic handover held: %s" % (_hm(), reason))


def refresh_min(ctx):
    """JARVIS_AGY_QUOTA_REFRESH_MIN as band.sh takes it: whole minutes 0–1440 (0: never), 15
    when unset or not that."""
    v = ctx.config.raw("JARVIS_AGY_QUOTA_REFRESH_MIN", "15")
    return int(v) if _DIGITS.fullmatch(v or "") and len(v) <= 4 and int(v) <= 1440 else 15


def _drop_pending(state, events, kinds):
    """The delivered batch goes; what another watcher's tick (watch --once) added meanwhile stays."""
    lk = _lock(state)
    try:
        now_events, now_kinds = pending_get(state, "events"), pending_get(state, "kinds")
        if lk and now_events != events and now_events.startswith(events):
            pending_put(state, str(_now()), now_kinds[len(kinds):], now_events[len(events):], "", "", _pending_meta(state))
            return
        with contextlib.suppress(OSError):
            os.unlink(pending_path(state))
    finally:
        if lk:
            lk.release()


def _lock(state):
    lk = pending_lock(state)
    try:
        return lk if lk.acquire() else None
    except OSError:
        return None


def watch_tick(ctx, br=None, pat=None, settings=None, pr=None, ho=None):
    """One pass: new handoffs, each running worker, then the batch (held JARVIS_BATCH_SEC from
    its first event so a burst costs Jarvis one turn, kept for an external Jarvis until acked).
    pr (a PrLoop, PR polling on): a finished slice joins first, a due one is started last; with
    pr.sync (watch --once) that slice runs here, and its alerts may go if nothing went yet.
    ho (Handover): the automatic handover, before the batch; none given, a synchronous one
    for this tick alone."""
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
    for key, kind, text in machine.watch_events(ctx, t.has):  # machine load and leftover selftest tmux servers
        watch_once(t, key, kind, text, "machine")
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
        eff = context.effective_lead(ctx)
        # a managed lead's screen is read pinned to its generation: a limit it shows is that
        # generation's. With no generation to pin to (a transition, an owner state that can't be
        # trusted) it isn't read: an unscoped lead-limit then would block every scoped one after.
        if term and eff["source"] not in ("unavailable", "invalid"):
            with _pinned(br, eff["generation"] if eff["source"] == "runtime" else None):
                _relay(*br.run("lead-watch", term)[1:])
    # the automatic handover decides on what was collected, and may open a request: before the
    # lead is read, so this tick's deliveries see its phase and hold
    own = ho is None
    ho = ho or Handover(ctx, sync=True)
    try:
        ho.tick(t)
    finally:
        if own:
            ho.shutdown()
    # the lead as this tick sees it, read once here: a transition holds every delivery below and
    # every send is pinned to its generation
    t.read_lead()
    tried = _settle(t, t.events, t.kinds, pr)
    if pr is not None:
        if pr.sync:
            if pr.run_sync():  # its alerts join; they go now only if nothing was tried yet
                _settle(t, "", "", pr, send=not tried)
        else:
            pr.submit()
    return 0


def _settle(t, new, new_kinds, pr=None, send=True):
    """new joins the batch, then the batch goes to Jarvis when it's due: True when a delivery
    was tried (never with send False: the merge alone). A batch with no PR alert (none
    queued, none in the outbox) is handled exactly as it always was; one with PR alerts goes
    through _pr_merge and _pr_deliver."""
    ctx, state = t.ctx, t.ctx.state
    # this tick's events join the pending batch
    lk = _lock(state)  # a lock held past its 30 s is broken; failing that, the merge goes ahead unlocked, as before
    with_pr = False
    try:
        p = watch_pending.read(state)
        items = _pr_collect(t, pr, p) if lk else []
        with_pr = bool(items) or (p is not None and p.raw is not None)
        if with_pr:
            _pr_merge(t, new, new_kinds, p, items)
        else:
            opened = pending_get(state, "opened")
            if os.path.isfile(pending_path(state)) and not _DIGITS.fullmatch(opened):
                opened = "0"  # unreadable: send what's there now
            if new:
                opened = opened or str(_now())
                pending_put(state, opened, pending_get(state, "kinds") + new_kinds, pending_get(state, "events") + new,
                            pending_get(state, "nojarvis"), pending_get(state, "told"))
    finally:
        if lk:
            lk.release()
    if not send:
        return False
    if with_pr:
        return _pr_deliver(t, new, pr) if lk else False  # no PR delivery without the lock: next tick
    if not opened:
        return False
    # an external Jarvis (headless): nothing is typed in or cleared; the batch stays for
    # jarvis status until the lead acknowledges it (watch --ack), logged once per revision
    if openmd.jarvis_external(ctx.open) or (ctx.host == "headless" and not openmd.jarvis_terminal(ctx.open)):
        _external(t)
        return False
    if lead_held(t, new):
        return False
    now = _now()
    if now - int(opened) < t.cfg.batch_sec:
        if new:
            _say("%s holding for the batch (due in %ds):%s" % (_hm(), int(opened) + t.cfg.batch_sec - now, new))
        return False
    events, kinds = pending_get(state, "events"), pending_get(state, "kinds")
    if not events:
        _drop_pending(state, events, kinds)
        return False
    term = openmd.jarvis_terminal(ctx.open)
    if not term:  # the batch waits for a Jarvis session; nojarvis is logged once per batch
        if not pending_get(state, "nojarvis"):
            t.log("nojarvis", kinds)
            pending_put(state, opened, kinds, events, "1")
            _say("%s events but no Jarvis session in %s:%s" % (_hm(), _open_name(ctx), events))
        elif new:
            _say("%s events but no Jarvis session in %s:%s" % (_hm(), _open_name(ctx), new))
        return False
    if deliver(t, term, events, kinds):
        _drop_pending(state, events, kinds)
    return True


def _external(t):
    """An external Jarvis's batch: shown by jarvis status, logged once per revision (told), never sent."""
    state = t.ctx.state
    if not pending_get(state, "events"):
        return
    tok = pending_token(state)
    if pending_get(state, "told") == tok:
        return
    lk = _lock(state)
    if not lk:
        return
    try:
        if pending_token(state) == tok:
            pending_put(state, pending_get(state, "opened"), pending_get(state, "kinds"), pending_get(state, "events"),
                        pending_get(state, "nojarvis"), tok, _pending_meta(state))
    finally:
        lk.release()
    t.log("external", pending_get(state, "kinds"))
    _say("%s alerts for the external Jarvis (jarvis status shows them; ack: jarvis watch --ack %s):%s"
         % (_hm(), tok, pending_get(state, "events")))


# ---------------------------------------------------------------- PR alerts in the batch

def _pr_collect(t, pr, p):
    """Under watch.pending.lock: a finished poll slice merged into pr-state.json, then the outbox
    records the batch doesn't hold yet. [] with polling off (queued records wait in pr-state.json,
    which isn't read), or when the batch's PR metadata is unreadable (held for a manual ack)."""
    if pr is None or (p is not None and p.bad):
        return []
    have = p.meta["items"] if p is not None and p.meta else []
    st = pr.collect(have)
    return pr_watch.drain_outbox(st, have) if st else []


def _pr_merge(t, new, new_kinds, p, items):
    """The batch with PR alerts: worker events join the urgent aggregate, new outbox records the
    items, and the five lines are rewritten as their projection (only when something changed)."""
    state = t.ctx.state
    if p is not None and p.bad:  # unreadable PR metadata: held for an ack; worker events stay visible
        if new:
            pending_put(state, p.opened or str(_now()), p.kinds + new_kinds, p.events + new, p.nojarvis, p.told, p.raw)
        return
    meta = copy.deepcopy(p.meta) if p is not None and p.meta else watch_pending.new_meta(p)
    before = copy.deepcopy(meta)
    watch_pending.add(meta, new_kinds, new, items, _now())
    if meta != before or p is None or p.meta is None:
        watch_pending.write(state, p, meta)
    for it in items:
        t.log("source", it["kind"] + ":github")


def _active_work(t):
    """A running worker that may still wake Jarvis: not ended, limited or exited this tick, its
    record running, and no handoff for its brief since it was spawned. Unknown counts as active."""
    ctx = t.ctx
    for line in openmd.running_lines(ctx.open):
        m = _TERM.match(line)
        run = m.group(1) if m else ""
        if not run or run in t.done or t.rs.get(run, "state") not in ("", "running"):
            continue
        b = _LINE_BRIEF.search(line)
        brief = t.rs.get(run, "brief") or (b.group(0) if b else "")
        sp = t.rs.get(run, "spawned")
        if brief and handoff_since(ctx, brief, sp if _DIGITS.fullmatch(sp) else "0"):
            continue
        return True
    return False


_HOLD_SAY = {"polling-off": "PR polling is off", "workers": "workers are still active", "red": "the usage band is red",
             "amber": "the usage band is amber", "warm": "batching (Jarvis's cache is warm)", "cold": "batching (Jarvis is cold or its idle time unknown)"}


def _pr_deliver(t, new, pr):
    """The PR batch's wake, as watch_pending.decide rules (urgent first, then PR alerts by band,
    workers and the warm/cold window). An external Jarvis is never sent anything; a delivery
    retires exactly what it sent."""
    ctx, state, cfg = t.ctx, t.ctx.state, t.cfg
    p = watch_pending.read(state)
    if p is None:
        return False
    external = openmd.jarvis_external(ctx.open) or (ctx.host == "headless" and not openmd.jarvis_terminal(ctx.open))
    if p.bad or p.meta is None:
        tok = pending_token(state)
        if p.told != tok and p.events:
            lk = _lock(state)
            if lk:
                try:
                    if pending_token(state) == tok:
                        pending_put(state, p.opened, p.kinds, p.events, p.nojarvis, tok, p.raw)
                finally:
                    lk.release()
            t.log("pr-meta-invalid", p.kinds)
            _say("%s watch.pending's PR metadata is unreadable: nothing is sent until the alerts are acknowledged "
                 "(jarvis status shows them; ack: jarvis watch --ack %s)" % (_hm(), tok))
        return False
    if external:
        _external(t)
        return False
    if lead_held(t, new):  # before the PR rules: their hold and due time stay as they were
        return False
    now, conf = _now(), cfg.pr
    polling = conf.enabled and (pr is None or pr.enabled)
    memo = {}

    def band():
        if "b" not in memo:
            memo["b"] = pr_watch.pr_band(ctx, t.br, now, caps.band, caps.lead_agent)
        return memo["b"]
    action, hold, due_at = watch_pending.decide(p.meta, now, cfg.batch_sec, polling, band, lambda: _active_work(t),
                                                jarvis_idle_min(ctx), cfg.idle_min, conf.warm, conf.cold, conf.amber_min)
    if (hold, due_at) != (p.meta.get("hold", ""), p.meta.get("due_at", 0)) and action == "wait":
        _pr_hold(t, p, hold, due_at)
    if action == "wait":
        if new and hold == "urgent":
            _say("%s holding for the batch (due in %ds):%s" % (_hm(), due_at - now, new))
        return False
    term = openmd.jarvis_terminal(ctx.open)
    if not term:  # the batch waits for a Jarvis session; nojarvis is logged once per revision
        if not p.nojarvis:
            t.log("nojarvis", p.kinds)
            lk = _lock(state)
            if lk:
                try:
                    q = watch_pending.read(state)
                    if q is not None and (q.opened, q.events) == (p.opened, p.events):
                        pending_put(state, q.opened, q.kinds, q.events, "1", q.told, q.raw)
                finally:
                    lk.release()
            _say("%s events but no Jarvis session in %s:%s" % (_hm(), _open_name(ctx), p.events))
        elif new:
            _say("%s events but no Jarvis session in %s:%s" % (_hm(), _open_name(ctx), new))
        return False
    u = p.meta["urgent"]
    urgent = (u["kinds"], u["events"]) if u["events"] else None
    if action == "all":
        events, kinds, ids = p.events, p.kinds, p.ids()
    else:
        events, kinds, ids = u["events"], u["kinds"], set()
    if deliver(t, term, events, kinds):
        _pr_retire(t, urgent, ids)
    return True


def _pr_hold(t, p, hold, due_at):
    """Record why PR alerts wait and until when (scheduling only: the token stays); logged and
    said only when the reason changes."""
    state = t.ctx.state
    lk = _lock(state)
    if not lk:
        return
    try:
        q = watch_pending.read(state)
        if q is None or not q.meta or (q.opened, q.events) != (p.opened, p.events):
            return
        meta = dict(q.meta, hold=hold, due_at=due_at)
        pending_put(state, q.opened, q.kinds, q.events, q.nojarvis, q.told, meta)
    finally:
        lk.release()
    if hold != p.meta.get("hold", "") and hold not in ("", "urgent"):
        t.log("pr-hold", hold)
        when = " (due %s)" % time.strftime("%H:%M", time.localtime(due_at)) if due_at else ""
        _say("%s PR alerts wait: %s%s" % (_hm(), _HOLD_SAY.get(hold, hold), when))


def _pr_retire(t, urgent, ids):
    """After a delivery: the sent records leave pr-state.json's outbox first, then the batch,
    under watch.pending.lock. A record or worker event that arrived during the send stays.
    Should the state not be writable, the batch stays too (a repeat beats a lost alert)."""
    state = t.ctx.state
    lk = _lock(state)
    if not lk:
        _say("%s woke Jarvis but couldn't lock watch.pending to retire what it sent; it may be sent again" % _hm())
        return
    try:
        if not pr_watch.retire_ids(state, ids):
            _say("%s woke Jarvis but couldn't update %s; the alerts stay and may be sent again" % (_hm(), pr_watch.STATE_FILE))
            return
        p = watch_pending.read(state)
        if p is None or p.meta is None:
            return
        meta = copy.deepcopy(p.meta)
        watch_pending.retire(meta, urgent, ids, _now())
        watch_pending.write(state, p, meta)
    finally:
        lk.release()


class PrLoop:
    """The PR poller in one watcher: one single-worker pool, at most one slice in flight, its
    result merged on the watcher's thread under watch.pending.lock (collect). A tick never waits
    on a slice; watch --once (sync) runs one inline, after the local events had their chance."""

    def __init__(self, ctx, conf, sync=False, runner=None, git=None, clock=None):
        self.ctx, self.conf, self.sync, self.runner = ctx, conf, sync, runner
        self.clock = clock or _now
        self.repo, self.why = pr_watch.discover_repo(ctx, conf, git) if conf.enabled else (None, conf.error)
        self.pool = self.future = None

    @property
    def enabled(self):
        return self.conf.enabled and self.repo is not None

    def describe(self):
        if self.enabled:
            return "PR polling every %d min on %s" % (self.conf.poll_min, self.repo.canon)
        return "PR polling off: %s" % (self.why or "JARVIS_PR_POLL_MIN=0")

    def _say_state(self, text):
        _say("%s jarvis watch: %s" % (_hm(), text))
        pr_watch.log_line(self.ctx.state, "corrupt")

    def _take(self):
        f = self.future
        if f is None or not f.done():
            return None
        self.future = None
        try:
            return f.result()
        except Exception:  # noqa: BLE001 — a crashed slice is logged; the watcher goes on
            _say("jarvis: internal error in a PR poll slice (details: %s); the watcher goes on" % _log_tick_error(self.ctx), err=True)
            return None

    def collect(self, queued):
        """Under watch.pending.lock: the state with a finished slice merged and saved, or None when
        it can't be read or saved (then nothing drains: events are durable before they're shown)."""
        state = self.ctx.state
        st = pr_watch.load_state(state, log=self._say_state)
        if st is None:
            return None
        changed = False
        if self.enabled and st["repo"] != self.repo.canon:
            # a new repo starts a fresh baseline; the PRs already open there are alerted once it's done
            st, changed = pr_watch.new_state(self.repo.canon, keep=st, catch_up=st.get("catch_up", False) or bool(st["repo"])), True
        res = self._take()
        if res is not None:
            snap, job, items, err = res
            merged = pr_watch.apply_result(st, (snap, job, items), {i["id"] for i in queued})
            if merged is not None and merged["repo"] == st["repo"]:
                if merged.get("last_error") != st.get("last_error"):
                    code = merged.get("last_error") or "ok"
                    logs.watch_log(state, "pr-error", code)
                    _say("%s PR poll: %s" % (_hm(), "recovered" if code == "ok" else
                                            "%s (next try %s)" % (code, time.strftime("%H:%M", time.localtime(merged["next_poll_at"])))))
                st, changed = merged, True
        if changed:
            pr_watch.prune(st, self.clock(), {i["number"] for i in st["outbox"]} | {i["number"] for i in queued})
            try:
                pr_watch.save_state(state, st)
            except OSError:
                return None
        return st

    def submit(self):
        """A due slice, started in the pool; next_poll_at is saved first, so no other tick or
        watcher starts one before then."""
        if not self.enabled or self.future is not None:
            return False
        state = self.ctx.state
        lk = _lock(state)
        if not lk:
            return False
        try:
            st = pr_watch.load_state(state, log=self._say_state)
            now = self.clock()
            if st is None or st["repo"] != self.repo.canon or not pr_watch.due(st, self.conf, now):
                return False
            if pr_watch.full(st):
                if st.get("last_error") != "capacity":  # paused, never trimmed: an ack frees room
                    st["last_error"], st["last_error_at"] = "capacity", now
                    with contextlib.suppress(OSError):
                        pr_watch.save_state(state, st)
                    logs.watch_log(state, "pr-error", "capacity")
                    _say("%s PR poll paused: %s is full; acknowledge the PR alerts to make room" % (_hm(), pr_watch.STATE_FILE))
                return False
            st["next_poll_at"] = now + self.conf.poll_min * 60
            try:
                pr_watch.save_state(state, st)
            except OSError:
                return False
            snap = copy.deepcopy(st)
        finally:
            lk.release()
        if self.pool is None:
            self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis-pr")
        self.future = self.pool.submit(self._job, snap, now)
        return True

    def _job(self, snap, now):
        """On the pool's thread: reads and network only, on a copy; None when another watcher's slice runs."""
        lock = pr_watch.PollLock(self.ctx.state)
        if not lock.acquire():
            return None
        try:
            st = copy.deepcopy(snap)
            st, items, err = pr_watch.poll_slice(st, self.conf, self.repo, now, self.ctx.root, self.runner)
            return snap, st, items, err
        finally:
            lock.release()

    def run_sync(self):
        """watch --once: one due slice, waited for (it is bounded); True when there is a result to collect."""
        if not self.submit():
            return False
        with contextlib.suppress(Exception):
            self.future.result(timeout=pr_watch.SLICE_SEC + 30)
        return self.future is not None and self.future.done()

    def shutdown(self):
        """Queued work cancelled, the slice in flight joined (bounded by its own budget)."""
        if self.future is not None:
            self.future.cancel()
        if self.pool is not None:
            self.pool.shutdown(wait=True)
            self.pool = None


def pr_status(ctx):
    """jarvis watch --pr-status: the poller and its alerts from local files only (no gh, no
    network, no bridge, no agent), for jarvis status."""
    conf = pr_watch.PrConfig.from_ctx(ctx)
    st = None
    try:
        with open(pr_watch.state_path(ctx.state), "rb") as fh:
            st = json.loads(fh.read(pr_watch.STATE_MAX + 1).decode("utf-8"))
        if not pr_watch.valid_state(st):
            st = "bad"
    except FileNotFoundError:
        st = None
    except (OSError, ValueError, UnicodeDecodeError):
        st = "bad"
    hm = lambda v: time.strftime("%H:%M", time.localtime(v)) if v else "never"  # noqa: E731
    if conf.error:
        print("PR polling: off — %s (restart jarvis watch after fixing it)" % conf.error)
    elif not conf.enabled:
        print("PR polling: off (JARVIS_PR_POLL_MIN=0)")
    elif st == "bad":
        print("PR polling: every %d min · %s is unreadable: the watcher keeps it aside and reseeds" % (conf.poll_min, pr_watch.STATE_FILE))
    elif not isinstance(st, dict) or not st.get("repo"):
        print("PR polling: every %d min · %s · not polled yet (jarvis watch polls; restart it after config edits)"
              % (conf.poll_min, conf.repo or "origin's repo"))
    else:
        scan = st.get("scan") or {}
        if not st["seeded"]:
            phase = "seeding (%d PRs to baseline)" % len(scan.get("detail_queue") or []) if scan.get("phase") == "detail" else "seeding (listing PRs)"
        elif scan:
            phase = "scanning (%d PRs left)" % (len(scan.get("detail_queue") or []) + (1 if scan.get("current_detail") else 0))
        else:
            phase = "up to date"
        err = st.get("last_error")
        nxt = max(st.get("next_poll_at", 0), st.get("retry_at", 0))
        print("PR polling: every %d min · %s · %s · last success %s · next poll %s%s"
              % (conf.poll_min, st["repo"], phase, hm(st.get("last_success_at")), hm(nxt) if nxt > _now() else "due",
                 " · error: %s since %s" % (err, hm(st.get("last_error_at"))) if err else ""))
        if conf.checks and st.get("checks_off", 0) > _now():
            print("PR checks: gh's login can't read this repo's checks; next try %s"
                  % time.strftime("%Y-%m-%d %H:%M", time.localtime(st["checks_off"])))
    if conf.warning:
        print("PR polling: %s" % conf.warning)
    p = watch_pending.read(ctx.state)
    if p is not None and p.bad:
        print("PR alerts: watch.pending's PR metadata is unreadable: held until jarvis watch --ack %s" % pending_token(ctx.state))
    elif p is not None and p.meta and p.meta["items"]:
        n, hold, due_at = len(p.meta["items"]), p.meta.get("hold", ""), p.meta.get("due_at", 0)
        why = _HOLD_SAY.get(hold, hold)
        print("PR alerts: %d queued%s" % (n, " · waiting: %s%s" % (why, ", due " + hm(due_at) if due_at else "") if why else ""))
    if isinstance(st, dict):
        have = p.ids() if p is not None and p.meta else set()
        more = [i for i in st.get("outbox", []) if isinstance(i, dict) and i.get("id") not in have]
        if more:
            print("PR alerts: %d more in the outbox, joining the inbox at the watcher's next tick" % len(more))
    return 0


# ---------------------------------------------------------------- watch --start / --stop on headless

def _owner(state):
    try:
        d = json.loads(textio.read_text(os.path.join(state, "watch.owner.json")))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else {}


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
        pid = watch_running(ctx)
        if pid is not None:
            print("jarvis watch is already running (pid %d)" % pid)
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


def _pr_loop(ctx, settings, sync=False, pr=None):
    """The poller when JARVIS_PR_POLL_MIN turns it on (its one diagnostic said when its config
    or repo stops it); None when it's off, so a tick runs no gh and reads no PR state."""
    if pr is not None:
        return pr
    conf = settings.pr
    if conf.error:
        _say("jarvis watch: PR polling stays off: %s" % conf.error, err=True)
    if conf.warning:
        _say("jarvis watch: %s" % conf.warning, err=True)
    if not conf.enabled:
        return None
    loop = PrLoop(ctx, conf, sync=sync)
    if not loop.enabled:
        _say("jarvis watch: %s" % loop.describe(), err=True)
    return loop


def cmd_watch(ctx, args, br=None, sleep=time.sleep, ticks=None, pr=None):
    """jarvis watch [--once | --start | --stop | --ack <token> | --pr-status]. ticks bounds the
    loop and pr stands in for its poller (tests)."""
    arg = args[0] if args else ""
    if arg not in ("", "--once", "--start", "--stop", "--ack", "--pr-status"):
        raise Die("usage: jarvis watch [--once | --start | --stop | --ack <token> | --pr-status] (not %s)" % arg, 2)
    if arg == "--ack":
        return watch_pending_ack(ctx, args[1] if len(args) > 1 else "")
    if arg == "--stop":
        return watch_stop_headless(ctx)
    if arg == "--pr-status":
        return pr_status(ctx)
    runs.need_host(ctx)
    os.makedirs(ctx.state, exist_ok=True)
    br = br or bridge.Bridge(ctx)
    if arg == "--once":
        settings = Settings(ctx)
        loop = _pr_loop(ctx, settings, sync=True, pr=pr)
        ho = Handover(ctx, sync=True)
        try:
            return watch_tick(ctx, br, settings=settings, pr=loop, ho=ho)
        finally:
            ho.shutdown()
            if loop is not None:
                loop.shutdown()
    if arg == "--start":
        if ctx.host == "headless":
            return watch_start_headless(ctx)
        pid = watch_running(ctx)
        if pid is not None:
            print("jarvis watch is already running (pid %d)" % pid)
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
    pid = None if again else watch_running(ctx)
    if pid is not None and not (ctx.config.raw("JARVIS_HEADLESS_JOB", "") and not os.path.isfile(pid_file)):
        raise Die("jarvis watch is already running (pid %d)" % pid)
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
    loop = _pr_loop(ctx, settings, pr=pr)
    if loop is not None and loop.enabled:
        print("jarvis watch: %s (read-only; restart the watcher after editing its config)" % loop.describe())
    sys.stdout.flush()
    stamps = pkg_stamps()
    n = 0
    ho = Handover(ctx)
    try:
        while ticks is None or n < ticks:
            n += 1
            sleep(sec)
            if pkg_stamps() != stamps and settled_stamps(pkg_stamps()) is not None:
                _say("%s jarvis watch: the core's files changed (an upgrade): restarting the watcher on them" % _hm())
                ho.shutdown()
                if loop is not None:
                    loop.shutdown()
                reexec(ctx)
            try:
                watch_tick(ctx, br, pat, settings, loop, ho)
            except Die as e:
                _say("jarvis: %s" % e.msg, err=True)
            except Exception as e:  # noqa: BLE001 — one bad tick must not end the watcher
                where = _log_tick_error(ctx)
                msg = ("%s: %s" % (type(e).__name__, e)).splitlines()[0] if str(e) else type(e).__name__
                _say("jarvis: internal error in a watch tick: %s (details: %s); the watcher goes on" % (msg, where), err=True)
    finally:
        ho.shutdown()
        if loop is not None:
            loop.shutdown()
    return 0
