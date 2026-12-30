"""The managed lead's command line: `jarvis handover` and the small entry points bash needs
around the supervisor (lead_supervisor.py). Policy stays in lead_quota.py and the state in
lead_state.py; this module checks the caller, reads and writes through those, and talks to
the running supervisor over its socket.

  lead-handover    jarvis handover: a manual request (--to, the configured fallback, the
                   primary), --status, the outgoing lead's --exec, the incoming lead's
                   --accept, the terminal user's --retry and --cancel
  lead-prepare     the supervisor's PREPARE_ARGV halves in Python: `check --request ID` (the
                   target recheck before quiescence) and `bind ...` (launch's projections
                   and handover file, for bash's _lead-prepare launch)
  lead-start       a managed `jarvis start`: the session row to write, or a refusal
  lead-projection  the effective lead for bash (agent NUL model NUL effort NUL), as
                   caps.lead_agent resolves it; nothing when jarvis.conf's lead stands
  lead-primary     jarvis lead --primary with no supervisor: the configured primary owns
                   the lead again, after the orphan checks (codex and opencode: the managed
                   state archived and removed); --check: plain jarvis lead for those two
  lead-host        host read/send/clear on the managed lead's terminal (lib/hosts.sh's
                   overlay): over the supervisor's socket, with a generation, never the host

A caller is a managed lead's own process (JARVIS_LEAD_GENERATION and JARVIS_LEAD_BOOT, set
by the supervisor), a terminal user (none of those, no agent's or worker's markers), or a
worker (JARVIS_ROLE=worker: always refused). Exit codes: 0 done (a duplicate included),
1 refused (wrong caller, unsafe state), 2 usage, 75 busy or not eligible now."""
import contextlib
import copy
import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time

from jarvis_core import Die, bridge, caps, context, lead_quota, lead_state, lead_supervisor, procs, textio

OK, REFUSED, USAGE, BUSY = 0, 1, 2, 75
HEADINGS = ("Current objective", "User decisions and authorization", "Work completed and evidence",
            "Next actions in order", "Running workers and ownership", "Pending questions and external actions",
            "Files and unfinished changes", "Processes and long-running operations", "Recovery limits")
BODY = "lead-handover.body.md"     # in handoffs/.jarvis: what the outgoing lead writes
CANON = "lead-handover.md"         # in handoffs/.jarvis: the canonical file --exec assembles
HANDOVER = "handover.md"           # in handovers/<id>/: the immutable copy the launch reads
SNAPSHOT = "open.md"               # in handovers/<id>/: OPEN as it was at --exec (or the launch)
MAX = 64 * 1024                    # a body and a handover file
OPEN_MAX = 1024 * 1024
UNKNOWN = "unknown — not recovered from the outgoing conversation"
MARKERS = ("CLAUDECODE", "ANTIGRAVITY_AGENT", "OPENCODE", "CODEX_THREAD_ID", "CODEX_SHELL")
PROJECTIONS = ("lead.launch", "lead.state", "lead.stamp", "session.json", "lead.external.json", "lead-limit",
               "lead-limit.told", "claude-clear-pending", "claude-clear-pending.generation")
KEEP_DIRS = 4                      # per-generation support folders kept besides the current one
BOUND = ".bound"                   # in a support folder: bind ran for that generation
_BOOT = re.compile(r"[0-9a-f]{32}")
_RID = re.compile(r"[0-9a-f]{32}")
_GEN = re.compile(r"[1-9][0-9]{0,8}")
_SID = re.compile(r"[A-Za-z0-9._:/@%+-]{1,200}")
_DIR = re.compile(r"m-([0-9]{1,9})-([0-9a-f]{8})")


# ---------------------------------------------------------------- callers and the supervisor

class Caller:
    """Who runs this command: kind "lead" (gen, boot from the supervisor's environment) or "user"."""

    def __init__(self, kind, gen=None, boot=None):
        self.kind, self.gen, self.boot = kind, gen, boot

    @property
    def lead(self):
        return self.kind == "lead"


def caller(env=None):
    env = os.environ if env is None else env
    if env.get("JARVIS_ROLE") == "worker":
        raise Die("a worker can't hand the lead over (JARVIS_ROLE=worker)", REFUSED)
    g, b = env.get("JARVIS_LEAD_GENERATION", ""), env.get("JARVIS_LEAD_BOOT", "")
    if g or b:
        if not (_GEN.fullmatch(g) and _BOOT.fullmatch(b)):
            raise Die("JARVIS_LEAD_GENERATION/JARVIS_LEAD_BOOT aren't a managed lead's", REFUSED)
        return Caller("lead", int(g), b)
    return Caller("user")


def terminal_user(env=None, what="this"):
    """Refuse unless a person runs this in a plain terminal: no lead, worker or agent markers."""
    env = os.environ if env is None else env
    c = caller(env)
    marks = [k for k in MARKERS if env.get(k)] + (["JARVIS_ROLE=%s" % env["JARVIS_ROLE"]] if env.get("JARVIS_ROLE") else [])
    if c.lead or marks:
        raise Die("%s is the terminal user's, in a terminal of their own (here: %s)"
                  % (what, ", ".join(marks) or "a managed lead's environment"), REFUSED)
    return c


def load(ctx):
    try:
        return lead_state.load(ctx.state)
    except lead_state.StateError as e:
        raise Die("lead-owner.json can't be trusted: %s" % e, REFUSED)


def live_info(ctx, doc):
    """supervisor.json when it names the supervisor the owner state records and that process
    still runs; None otherwise. Die (75) when ps can't tell."""
    info = lead_supervisor.read_info(ctx.state)
    sup = doc and doc["supervisor"]
    if not info or not sup or info.get("boot_id") != sup["boot_id"] or not isinstance(info.get("socket"), str):
        return None
    try:
        return info if procs.same_proc(sup["pid"], sup["start"], strict=True) else None
    except procs.Unknown as e:
        raise Die("can't tell whether the supervisor runs (%s)" % e, BUSY)


def need_lead(c, doc, info, gen, what):
    """c is the managed lead of generation gen, under the running supervisor."""
    if not c.lead:
        raise Die("%s is the managed lead's own (no JARVIS_LEAD_GENERATION here)" % what, REFUSED)
    if info is None:
        raise Die("no lead supervisor runs here: %s needs the managed lead's" % what, REFUSED)
    if c.boot != info["boot_id"]:
        raise Die("this lead's supervisor (boot %s) is not the running one" % c.boot[:8], REFUSED)
    if c.gen != gen:
        raise Die("generation %d is not the one this needs (%s)" % (c.gen, gen), REFUSED)


def rpc(ctx, info, action, **fields):
    """One request to the running supervisor: its reply, or an absent reply."""
    if info is None:
        return {"ok": False, "code": "absent", "error": "no lead supervisor runs here"}
    req = dict(fields, action=action, boot=info["boot_id"], id=secrets.token_hex(16))
    if action != "status" and "generation" not in req:
        doc = load(ctx)
        if doc is not None:
            req["generation"] = lead_supervisor.current_generation(doc)
    try:
        return lead_supervisor.call(info["socket"], req)
    except OSError as e:
        return {"ok": False, "code": "absent", "error": "supervisor unreachable: %s" % e}


def rpc_code(rep):
    if rep.get("ok"):
        return OK
    return {"busy": BUSY, "absent": BUSY, "usage": USAGE}.get(rep.get("code"), REFUSED)


def update(ctx, change, **checks):
    for i in range(40):
        try:
            return lead_state.update(ctx.state, change, **checks)
        except lead_state.Busy:
            if i == 39:
                raise Die("lead-owner.lock stays held: try again", BUSY)
            time.sleep(0.05)
        except lead_state.Conflict as e:
            raise Die("the lead's state moved on: %s" % e, BUSY)
        except lead_state.StateError as e:
            raise Die("lead-owner.json: %s" % e, REFUSED)


def update_pair(ctx, change, **checks):
    box = {}

    def ch(d):
        new, box["closed"] = change(d)
        return new
    return update(ctx, ch, **checks), box.get("closed")


# ---------------------------------------------------------------- targets and admission

def other(agent):
    return {"claude": "agy", "agy": "claude"}[agent]


def primary_target(ctx):
    """jarvis.conf's lead as a handover target, its defaults filled in; Die when it can't be managed."""
    a, m, e = context.primary_lead(ctx.config)
    if a not in lead_state.AGENTS:
        raise Die("the primary lead is %s: only agy and claude run managed" % a, REFUSED)
    try:
        m, e = lead_quota.check_target(a, m, e)
    except ValueError as x:
        raise Die("the primary lead: %s" % x, REFUSED)
    return {"agent": a, "model": m, "effort": e}


def fallback_target(settings, source):
    """The configured fallback for a manual `jarvis handover` (automatic requests may be off)."""
    if settings.error:
        raise Die("the handover settings are invalid: %s" % settings.error, REFUSED)
    agent = other(source) if settings.agent == "auto" else settings.agent
    if agent == "none":
        raise Die("JARVIS_LEAD_FAILOVER_AGENT=none: name the target with --to agy|claude", REFUSED)
    explicit = settings.agent == agent
    try:
        return settings.manual_target(agent, settings.model if explicit else "", settings.effort if explicit else "")
    except ValueError as e:
        raise Die(str(e), REFUSED)


def preflight(ctx, target):
    """Why the target can't start here (its launch line or CLI missing), or None. No agent runs."""
    line = ctx.config.raw("JARVIS_AGENT_" + target["agent"], "") or ""
    words = line.split()
    if not words:
        return "JARVIS_AGENT_%s is empty" % target["agent"]
    exe = words[0]
    if "/" in exe:
        ok = os.access(exe, os.X_OK)
    else:
        ok = any(os.access(os.path.join(d, exe), os.X_OK) for d in os.environ.get("PATH", "").split(os.pathsep) if d)
    return None if ok else "no %s on PATH" % exe


def admission(ctx, target, settings, now=None):
    """(None or why the target is held, its observation): fresh in both windows, above the
    floor, not red, not limited, an intact ledger. Local files only (lead_quota.snapshot)."""
    now = time.time() if now is None else now
    s = copy.copy(settings)
    s.agent, s.model, s.effort, s.error = target["agent"], target["model"], target["effort"], ""
    snap = lead_quota.snapshot(ctx, now, s)
    obs, health = snap["observations"][target["agent"]], snap["health"][target["agent"]]
    band = caps.band(bridge.Bridge(ctx), timeout=2) if target["agent"] == "claude" else None
    return lead_quota.admit_target(obs, health, s, band), obs


def check(ctx, target, settings):
    """Why the target may not take the lead now, or None: preflight, then admission."""
    why = preflight(ctx, target)
    if why:
        return "target-unavailable: " + why, None
    return admission(ctx, target, settings)


# ---------------------------------------------------------------- jarvis handover

def prepare_text(rid, target, deadline):
    return ("[jarvis handover] Request %s: hand the lead over to %s/%s. Stop dispatching new work; finish or record "
            "the one action you are in; update handoffs/OPEN.md with everything live (keep its session and worker rows); "
            "write handoffs/.jarvis/%s with these sections, each a '## <heading>' line then its content or 'none': %s. "
            "Then run handoffs/bin/jarvis handover --exec %s --body handoffs/.jarvis/%s and stop: the supervisor replaces "
            "you in this terminal. Deadline %s; after it the handover is written from OPEN.md alone."
            % (rid, target["agent"], target["model"], BODY, "; ".join(HEADINGS), rid, BODY,
               time.strftime("%H:%M", time.localtime(deadline))))


def source_idle(ctx, doc):
    """The source's hooks say its last turn stopped (lead.stamp, this generation's launch)."""
    try:
        launch = textio.read_text(os.path.join(ctx.state, "lead.launch"))
        stamp = textio.read_text(os.path.join(ctx.state, "lead.stamp"))
    except OSError:
        return False
    gen = re.search(r"^generation: (.*)$", launch, re.M)
    return bool(gen and gen.group(1) == str(doc["active"]["generation"]) and stamp.split()[1:2] == ["stop"])


def open_request(ctx, doc, target, reason, emergency, settings, now, source_obs=None, target_obs=None, write=None):
    """Persist one handover request, jarvis handover's or the watcher's automatic one: opened
    on doc's revision while doc is active, its attempt consumed in that same write
    (lead_state.open_request). write(change, **checks) saves it: the command line's update
    (a busy lock retried, a lost race a Die), else lead_state.update, whose Conflict or Busy
    reach the caller with nothing opened. Returns the saved doc."""
    rid = lead_state.new_id()
    saved = settings.as_dict() if not settings.error else lead_quota.Settings().as_dict()
    write = write or (lambda change, **checks: update(ctx, change, **checks))
    return write(lambda d: lead_state.open_request(d, target, reason, emergency, saved, now, settings.grace_sec,
                                                   source_observation=source_obs, target_observation=target_obs, rid=rid),
                 revision=doc["revision"], phase="active")


def start_request(ctx, info, doc):
    """Start doc's request through the supervisor, never as an ordinary send: its preparation,
    typed now when the source is idle (lead.stamp) and else queued for its next stop (the
    watcher types it then), or an emergency's handover (no preparation turn). The reply."""
    req = doc["request"]
    if req["emergency"]:
        return rpc(ctx, info, "handover", request_id=req["id"])
    return rpc(ctx, info, "prepare", request_id=req["id"], text=prepare_text(req["id"], req["target"], req["deadline_at"]),
               idle=source_idle(ctx, doc))


def request(ctx, c, target, reason):
    scope = lead_state.supported_scope(ctx)
    if scope:
        raise Die(scope, REFUSED)
    doc = load(ctx)
    if doc is None:
        raise Die("no managed lead here: the user starts one with handoffs/bin/jarvis lead", REFUSED)
    if doc["phase"] != "active" or doc["request"] is not None:
        raise Die("a handover is in flight (phase %s): jarvis handover --status" % doc["phase"], BUSY)
    info = live_info(ctx, doc)
    if info is None:
        raise Die("the managed lead has no running supervisor: the user restarts it with handoffs/bin/jarvis lead", REFUSED)
    if c.lead:
        need_lead(c, doc, info, doc["active"]["generation"], "a handover request from a lead")
    settings = lead_quota.Settings.from_ctx(ctx)
    act = doc["active"]
    if target is None:
        target = primary_target(ctx) if reason == "primary" else fallback_target(settings, act["agent"])
    if (target["agent"], target["model"], target["effort"]) == (act["agent"], act["model"], act["effort"]):
        print("handover: %s/%s already leads (generation %d): nothing to do" % (act["agent"], act["model"], act["generation"]))
        return OK
    held, obs = check(ctx, target, settings)
    if held:
        raise Die("handover to %s/%s held: %s" % (target["agent"], target["model"], held), BUSY)
    now = time.time()
    doc = open_request(ctx, doc, target, reason, False, settings, now, target_obs=obs)
    rid = doc["request"]["id"]
    print("handover %s requested: %s/%s generation %d -> %s/%s (%s); it prepares until %s"
          % (rid, act["agent"], act["model"], act["generation"], target["agent"], target["model"], reason,
             time.strftime("%H:%M", time.localtime(now + settings.grace_sec))))
    if c.lead:  # the source asked itself: its instructions are this output, not a typed turn
        update(ctx, lambda d: lead_state.mark_prepare_sent(d, rid), phase="preparing", request_id=rid)
        print(prepare_text(rid, target, doc["request"]["deadline_at"]))
        return OK
    rep = start_request(ctx, info, doc)
    if rep.get("ok"):
        print("preparation %s" % ("typed into the lead" if rep.get("sent") else "queued for the lead's next stop"))
    else:
        print("preparation not delivered (%s): at the deadline the handover is written from OPEN.md" % rep.get("error"))
    return OK


def read_body(ctx, path):
    """The outgoing lead's body: a regular file (no symlink anywhere) inside handoffs/.jarvis, <= 64 KiB."""
    p = path if os.path.isabs(path) else os.path.join(ctx.caller_pwd or ctx.root, path)
    state = os.path.realpath(ctx.state)
    real = os.path.realpath(p)
    if os.path.commonpath([state, real]) != state or real == state:
        raise Die("--body %s is not inside handoffs/.jarvis" % path, USAGE)
    if os.path.realpath(os.path.dirname(os.path.abspath(p))) != os.path.dirname(real):
        raise Die("--body %s goes through a symlink" % path, USAGE)
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as e:
        raise Die("--body %s: %s" % (path, e.strerror), USAGE)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise Die("--body %s is not a regular file of this user" % path, USAGE)
        data = os.read(fd, MAX + 1)
    finally:
        os.close(fd)
    if len(data) > MAX:
        raise Die("--body %s is over %d bytes" % (path, MAX), USAGE)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Die("--body %s is not UTF-8" % path, USAGE)


def sections(text):
    """{heading: content} for the nine headings, in order, each with content or 'none'; Die otherwise."""
    found, cur = [], None
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.startswith("## "):
            cur = [line[3:].strip(), []]
            found.append(cur)
        elif line.startswith("# ") and not found:
            continue
        elif cur is not None:
            cur[1].append(line)
        elif line.strip():
            raise Die("the body has text before its first section", USAGE)
    names = [h for h, _ in found]
    if names != list(HEADINGS):
        raise Die("the body's sections are %s; it needs exactly, in order: %s" % (names or "none", "; ".join(HEADINGS)), USAGE)
    out = {}
    for h, lines in found:
        body = "\n".join(lines).strip("\n")
        if not body.strip():
            raise Die("section %r is empty: write its content, or none" % h, USAGE)
        out[h] = body
    return out


def front(rid, req, mode, prepared_at, open_sha):
    return ("---\nschema: 1\nrequest-id: %s\nsource-generation: %d\nsource-agent: %s\ntarget-agent: %s\nreason: %s\n"
            "mode: %s\nprepared-at: %d\nopen-sha256: %s\n---\n# Lead handover\n"
            % (rid, req["source"]["generation"], req["source"]["agent"], req["target"]["agent"], req["reason"], mode,
               int(prepared_at), open_sha))


def canonical(rid, req, secs, mode, prepared_at, open_sha):
    text = front(rid, req, mode, prepared_at, open_sha) + "".join("## %s\n%s\n\n" % (h, secs[h]) for h in HEADINGS)
    data = text.rstrip("\n").encode("utf-8", "replace") + b"\n"  # a byte OPEN.md had that isn't UTF-8 becomes ?
    if len(data) > MAX:
        raise Die("the handover is over %d bytes: shorten it" % MAX, USAGE)
    return data


def read_open(ctx):
    try:
        data = lead_state._read_capped(ctx.open, OPEN_MAX)
    except lead_state.StateError as e:
        raise Die("OPEN: %s" % e, REFUSED)
    if data is None:
        raise Die("no %s" % ctx.open, REFUSED)
    return data


def archive_path(ctx, rid, name=None):
    d = os.path.join(lead_state.archive_dir(ctx.state), rid)
    return d if name is None else os.path.join(d, name)


def private(path):
    try:
        return lead_supervisor.private_dir(path)
    except lead_supervisor.SupervisorError as e:
        raise Die(e.msg, REFUSED)


def exec_(ctx, c, rid, body_path):
    doc = load(ctx)
    req = doc and doc["request"]
    if req is None or req["id"] != rid:
        raise Die("no current handover %s" % rid, REFUSED)
    info = live_info(ctx, doc)
    need_lead(c, doc, info, req["source"]["generation"], "--exec")
    secs = sections(read_body(ctx, body_path))
    if req["ready"] is not None:
        r = req["ready"]
        data = canonical(rid, req, secs, "graceful", r["prepared_at"], r["open_sha256"])
        if hashlib.sha256(data).hexdigest() != r["sha256"]:
            raise Die("handover %s already has a different handover: nothing changed" % rid, REFUSED)
        print("handover %s: already ready with this content" % rid)
        rpc(ctx, info, "handover", request_id=rid)
        return OK
    if doc["phase"] != "preparing":
        raise Die("handover %s is %s: --exec belongs to preparing" % (rid, doc["phase"]), REFUSED)
    box = {}

    def publish(d):
        r = d["request"]
        if r is None or r["id"] != rid or d["phase"] != "preparing":
            raise lead_state.Conflict("handover %s is no longer preparing" % rid)
        if r["ready"] is not None:  # another --exec got here first: the same content or nothing
            same = canonical(rid, r, secs, "graceful", r["ready"]["prepared_at"], r["ready"]["open_sha256"])
            if hashlib.sha256(same).hexdigest() != r["ready"]["sha256"]:
                raise Die("handover %s already has a different handover: nothing changed" % rid, REFUSED)
            box["dup"] = True
            return d
        opened = read_open(ctx)
        osha, at = hashlib.sha256(opened).hexdigest(), int(time.time())
        data = canonical(rid, r, secs, "graceful", at, osha)
        sha = hashlib.sha256(data).hexdigest()
        a = private(archive_path(ctx, rid))
        lead_state.write_atomic(os.path.join(a, SNAPSHOT), opened)
        lead_state.write_atomic(os.path.join(ctx.state, CANON), data)
        lead_state.write_atomic(os.path.join(a, HANDOVER), data)
        new = lead_state.mark_ready(d, rid, c.gen, sha, osha, at)
        new["request"]["snapshot_relpath"] = "%s/%s/%s" % (lead_state.ARCHIVE, rid, HANDOVER)
        return lead_state.validate(new)
    update(ctx, publish, request_id=rid)
    rep = rpc(ctx, info, "handover", request_id=rid)
    if box.get("dup"):
        print("handover %s: already ready with this content" % rid)
    else:
        print("handover %s ready (%s/%s/%s): the supervisor stops this lead now. Stop here; do nothing else."
              % (rid, lead_state.ARCHIVE, rid, HANDOVER))
    if not rep.get("ok"):
        print("(the supervisor wasn't woken: %s; it sees the ready handover on its next tick)" % rep.get("error"))
    return OK


def accept(ctx, c, rid):
    doc = load(ctx)
    if doc is None:
        raise Die("no managed lead here", REFUSED)
    info = live_info(ctx, doc)
    if not c.lead:
        raise Die("--accept is the incoming lead's own (no JARVIS_LEAD_GENERATION here)", REFUSED)
    want = os.environ.get("JARVIS_LEAD_REQUEST", "")
    if want != rid:
        raise Die("this lead was launched for %s, not %s" % (want or "no handover", rid), REFUSED)
    act, req = doc["active"], doc["request"]
    if not (act and act.get("request_id") == rid) and not (req and req["id"] == rid):
        raise Die("no handover %s to accept" % rid, REFUSED)
    gen = act["generation"] if act and act.get("request_id") == rid else req["launch_generation"]
    need_lead(c, doc, info, gen, "--accept")
    ns = None
    agent = act["agent"] if act and act.get("request_id") == rid else req["target"]["agent"]
    if agent == "claude" and _SID.fullmatch(os.environ.get("CLAUDE_CODE_SESSION_ID", "")):
        ns = os.environ["CLAUDE_CODE_SESSION_ID"]
    rep = rpc(ctx, info, "accept", request_id=rid, generation=c.gen, native_session=ns)
    if not rep.get("ok"):
        raise Die("--accept %s refused: %s" % (rid, rep.get("error")), rpc_code(rep))
    print("handover %s accepted: generation %d leads%s" % (rid, c.gen, " (already)" if rep.get("already") else ""))
    if rep.get("archive_error"):
        print("(its archive wasn't written: %s)" % rep["archive_error"])
    return OK


def cancel(ctx, c, rid):
    doc = load(ctx)
    req = doc and doc["request"]
    if req is None or req["id"] != rid:
        raise Die("no current handover %s" % rid, REFUSED)
    info = live_info(ctx, doc)
    if c.lead:
        need_lead(c, doc, info, req["source"]["generation"], "--cancel")
    else:
        terminal_user(what="--cancel")
    if doc["phase"] != "preparing":
        raise Die("handover %s is %s: only a preparing one can be cancelled" % (rid, doc["phase"]), REFUSED)
    rep = rpc(ctx, info, "cancel", request_id=rid)
    if not rep.get("ok"):
        raise Die("--cancel %s refused: %s" % (rid, rep.get("error")), rpc_code(rep))
    print("handover %s cancelled: this lead carries on (the attempt stays used)" % rid)
    return OK


def retry(ctx, rid):
    terminal_user(what="--retry")
    doc = load(ctx)
    req = doc and doc["request"]
    if req is None or req["id"] != rid or doc["phase"] != "failed":
        raise Die("no failed handover %s (phase %s)" % (rid, doc["phase"] if doc else "none"), REFUSED)
    settings = lead_quota.Settings.from_ctx(ctx)
    held, _ = check(ctx, req["target"], settings)
    if held:
        raise Die("retry of %s held: %s" % (rid, held), BUSY)
    new_id = lead_state.new_id()
    _, closed = update_pair(ctx, lambda d: lead_state.retry(d, rid, time.time(), settings.grace_sec, new_id),
                            revision=doc["revision"], phase="failed", request_id=rid)
    with contextlib.suppress(OSError, lead_state.StateError):
        lead_state.archive(ctx.state, closed)
    info = live_info(ctx, doc)
    rep = rpc(ctx, info, "handover", request_id=new_id)
    print("handover %s retried as %s (%s/%s)" % (rid, new_id, req["target"]["agent"], req["target"]["model"]))
    if rep.get("ok"):
        print("the supervisor starts it now")
    else:
        print("no supervisor runs: the user starts it with handoffs/bin/jarvis lead")
    return OK


def status(ctx, how):
    try:
        doc = lead_state.load(ctx.state)
        err = None
    except lead_state.StateError as e:
        doc, err = None, str(e)
    eff = context.effective_lead(ctx)
    info = None
    alive = None
    if doc and doc["supervisor"]:
        try:
            info = live_info(ctx, doc)
            alive = info is not None
        except Die:
            alive = None
    out = {"effective": eff, "primary": eff.get("primary"), "phase": doc["phase"] if doc else None,
           "generation": lead_supervisor.current_generation(doc) if doc else None, "terminal": doc["terminal"] if doc else None,
           "supervisor": dict(doc["supervisor"], alive=alive) if doc and doc["supervisor"] else None,
           "request": doc["request"] if doc else None, "error": err}
    if how == "--json":
        print(json.dumps(out, sort_keys=True))
        return OK
    lines = []
    if err:
        lines.append("lead: lead-owner.json can't be trusted (%s): nothing managed starts or hands over" % err)
    elif doc is None:
        if how != "--line":
            lines.append("lead: not managed (no lead-owner.json): jarvis.conf's %s/%s" % tuple(eff["primary"][:2]))
    else:
        act = doc["active"]
        who = "%s/%s generation %d" % (act["agent"], act["model"], act["generation"]) if act else "no lead"
        sup = doc["supervisor"]
        run = ("supervisor pid %d" % sup["pid"]) if sup and alive else \
            ("supervisor pid %d not running" % sup["pid"]) if sup else "no supervisor: no lead runs; jarvis lead restarts it"
        lines.append("lead: managed · %s · phase %s · terminal %s · %s" % (who, doc["phase"], doc["terminal"], run))
        req = doc["request"]
        if req:
            t = req["target"]
            state = "error: %s" % req["error"] if req["error"] else \
                "ready" if req["ready"] else "launched generation %s" % req["launch_generation"] if req["launch_attempted"] else \
                "deadline %s" % time.strftime("%H:%M", time.localtime(req["deadline_at"]))
            lines.append("lead: handover %s -> %s/%s (%s%s) · %s" % (req["id"], t["agent"], t["model"], req["reason"],
                                                                     ", emergency" if req["emergency"] else "", state))
            if doc["phase"] == "failed":
                lines.append("lead: failed: jarvis handover --retry %s (in a terminal of your own), or jarvis lead --primary" % req["id"])
    for line in lines:
        print(line)
    return OK


def cmd_lead_handover(ctx, args):
    """jarvis handover [--to agy|claude [--model ID] [--effort LEVEL]] | --status [--json]
       | --exec ID --body PATH | --accept ID | --retry ID | --cancel ID"""
    use = ("usage: jarvis handover [--to agy|claude [--model ID] [--effort LEVEL]] | --status [--json] | "
           "--exec ID --body PATH | --accept ID | --retry ID | --cancel ID")
    if args[:1] == ["--status"]:
        if args[1:] not in ([], ["--json"], ["--line"]):
            raise Die(use, USAGE)
        return status(ctx, args[1] if len(args) > 1 else "")
    c = caller()
    if args[:1] in (["--accept"], ["--retry"], ["--cancel"]):
        if len(args) != 2 or not _RID.fullmatch(args[1]):
            raise Die(use, USAGE)
        return {"--accept": lambda: accept(ctx, c, args[1]), "--retry": lambda: retry(ctx, args[1]),
                "--cancel": lambda: cancel(ctx, c, args[1])}[args[0]]()
    if args[:1] == ["--exec"]:
        if len(args) != 4 or args[2] != "--body" or not _RID.fullmatch(args[1]):
            raise Die(use, USAGE)
        return exec_(ctx, c, args[1], args[3])
    if args == ["--primary"]:
        terminal_user(what="jarvis lead --primary")
        return request(ctx, c, None, "primary")
    vals = {}
    rest = list(args)
    while rest:
        k = rest.pop(0)
        if k not in ("--to", "--model", "--effort") or not rest or k in vals:
            raise Die(use, USAGE)
        vals[k] = rest.pop(0)
    if ("--model" in vals or "--effort" in vals) and "--to" not in vals:
        raise Die("--model and --effort go with --to", USAGE)
    target = None
    if "--to" in vals:
        try:
            target = lead_quota.Settings().manual_target(vals["--to"], vals.get("--model", ""), vals.get("--effort", ""))
        except ValueError as e:
            raise Die(str(e), USAGE)
    return request(ctx, c, target, "manual")


# ---------------------------------------------------------------- the supervisor's prepare: check and bind

def cmd_lead_prepare(ctx, args):
    """_core lead-prepare check --request ID
       _core lead-prepare bind --generation N --agent A --model M --effort E --request ID|-"""
    if args[:1] == ["check"]:
        if len(args) != 3 or args[1] != "--request" or not _RID.fullmatch(args[2]):
            raise Die("usage: jarvis _core lead-prepare check --request ID", USAGE)
        print(json.dumps(recheck(ctx, args[2])))
        return OK
    if args[:1] != ["bind"]:
        raise Die("usage: jarvis _core lead-prepare check|bind ...", USAGE)
    vals, rest = {}, list(args[1:])
    while rest:
        k = rest.pop(0)
        if k not in ("--generation", "--agent", "--model", "--effort", "--request") or not rest:
            raise Die("usage: jarvis _core lead-prepare bind --generation N --agent A --model M --effort E --request ID|-", USAGE)
        vals[k] = rest.pop(0)
    if not _GEN.fullmatch(vals.get("--generation", "")) or vals.get("--agent") not in lead_state.AGENTS \
            or not (vals.get("--request") == "-" or _RID.fullmatch(vals.get("--request", ""))):
        raise Die("lead-prepare bind: a generation, agy or claude, and a request id or -", USAGE)
    d, ho, src = bind(ctx, int(vals["--generation"]), vals["--agent"], None if vals["--request"] == "-" else vals["--request"])
    sys.stdout.write("%s\n%s\n%s\n" % (d, ho or "", src or ""))
    return OK


def recheck(ctx, rid):
    """The target recheck right before quiescence: {"eligible": bool, "reason": str}."""
    try:
        doc = lead_state.load(ctx.state)
    except lead_state.StateError as e:
        return {"eligible": False, "reason": "owner state: %s" % e}
    req = doc and doc["request"]
    if not req or req["id"] != rid:
        return {"eligible": False, "reason": "request %s is not current" % rid}
    try:
        settings = lead_quota.Settings.from_saved(req["settings"])
    except (KeyError, TypeError):
        settings = lead_quota.Settings.from_ctx(ctx)
    try:
        held, _ = check(ctx, req["target"], settings)
    except Exception as e:  # noqa: BLE001 - whatever breaks here leaves the source in charge
        held = "recheck failed: %s: %s" % (type(e).__name__, e)
    return {"eligible": held is None, "reason": held or "ok"}


class LeadLock:
    """bash's lead.lock (a directory), as lead.sh's lead_lock takes it: what hooks hold while
    they write lead.state, lead.stamp and lead-limit."""

    def __init__(self, state):
        self.path = os.path.join(state, "lead.lock")

    def __enter__(self):
        for _ in range(50):
            try:
                os.mkdir(self.path)
                return self
            except FileExistsError:
                time.sleep(0.1)
        with contextlib.suppress(OSError):
            if time.time() - os.stat(self.path).st_mtime >= 30:
                os.rmdir(self.path)
                os.mkdir(self.path)
                return self
        raise Die("can't lock %s (a hook holding it?)" % self.path, BUSY)

    def __exit__(self, *exc):
        with contextlib.suppress(OSError):
            os.rmdir(self.path)


@contextlib.contextmanager
def owner_lock(ctx):
    """lead-owner.lock, waited for a little (a writer holds it only for a read-compare-replace)."""
    for i in range(40):
        try:
            lock = lead_state.OwnerLock(ctx.state).__enter__()
            break
        except lead_state.Busy:
            if i == 39:
                raise Die("lead-owner.lock stays held: try again", BUSY)
            time.sleep(0.05)
        except lead_state.StateError as e:
            raise Die(str(e), REFUSED)
    try:
        yield lock
    finally:
        lock.__exit__(None, None, None)


def support_dir(ctx, gen, boot):
    return os.path.join(ctx.state, "launch", "lead", "m-%d-%s" % (gen, boot[:8]))


def bind(ctx, gen, agent, rid):
    """Launch's projections for generation gen of the running supervisor (JARVIS_LEAD_BOOT):
    confirmed against the owner state, the old generation's files archived into the new
    support folder, lead.launch written, the old session's bindings cleared. Returns (support
    folder, handover file, the agent before) relative to the checkout; the last two only for a
    handover: the immutable file --exec published, else an emergency one written here.

    Once per generation: a generation whose child was spawned, or that bind already bound
    (BOUND in its folder), is refused. Everything slow or fallible comes first and with no
    lock: the published file's hash, the emergency's OPEN and git reads. Then bash's lead.lock
    (hooks wait on it), then lead-owner.lock for the recheck and the projections only: the
    same order everywhere, as bash never takes the owner lock. A refusal changes no file."""
    boot = os.environ.get("JARVIS_LEAD_BOOT", "")
    info = lead_supervisor.read_info(ctx.state)
    if not _BOOT.fullmatch(boot) or not info or info.get("boot_id") != boot:
        raise Die("lead-prepare bind runs only under the running supervisor (JARVIS_LEAD_BOOT)", REFUSED)
    d = support_dir(ctx, gen, boot)
    doc = bind_check(ctx, load(ctx), boot, gen, agent, rid, d)
    req = doc["request"]
    ho = gathered = None
    if rid and req["ready"] is not None:
        ho = published(ctx, req)
    elif rid:
        opened = read_open(ctx)
        gathered = (opened, pending_alerts(ctx), _git_names(ctx))
    with LeadLock(ctx.state), owner_lock(ctx):
        now = bind_check(ctx, load(ctx), boot, gen, agent, rid, d)
        if rid and now["request"]["ready"] != req["ready"]:
            raise Die("handover %s changed while its launch was prepared: nothing starts" % rid, REFUSED)
        private(os.path.dirname(d))
        private(d)
        try:
            os.close(os.open(os.path.join(d, BOUND), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
        except FileExistsError:
            raise Die("generation %d is bound already: one launch per generation" % gen, REFUSED)
        project(ctx, d, gen, agent, now["terminal"])
    if gathered:
        ho = emergency_file(ctx, doc, req, *gathered)
    prune_dirs(ctx, d)
    rel = lambda p: os.path.relpath(p, ctx.root)  # noqa: E731
    return rel(d), rel(ho) if ho else None, req["source"]["agent"] if rid else None


def bind_check(ctx, doc, boot, gen, agent, rid, d):
    """doc names boot's supervisor and gen as its plain start's active owner or rid's launch,
    a generation not yet spawned (no live child record) and not yet bound. Returns doc."""
    if doc is None or not doc["supervisor"] or doc["supervisor"]["boot_id"] != boot:
        raise Die("the owner state names another supervisor", REFUSED)
    req = doc["request"]
    if rid is None:
        act = doc["active"]
        if doc["phase"] != "active" or not act or act["generation"] != gen or act["agent"] != agent:
            raise Die("generation %d %s is not the active owner" % (gen, agent), REFUSED)
    elif doc["phase"] != "starting" or not req or req["id"] != rid or req["launch_generation"] != gen \
            or req["launch_attempted"] or req["target"]["agent"] != agent:
        raise Die("generation %d is not handover %s's launch" % (gen, rid), REFUSED)
    for r in lead_supervisor.records(ctx.state):
        if r.get("boot_id") == boot and r["generation"] == gen and r.get("pid") and not r.get("ended_at"):
            raise Die("generation %d already has a child (pid %s): one launch per generation" % (gen, r["pid"]), REFUSED)
    if os.path.lexists(os.path.join(d, BOUND)):
        raise Die("generation %d is bound already: one launch per generation" % gen, REFUSED)
    return doc


def project(ctx, d, gen, agent, terminal):
    """The projections in their new generation: the old ones copied into d/previous first."""
    prev = os.path.join(d, "previous")
    for name in PROJECTIONS:
        src = os.path.join(ctx.state, name)
        if os.path.isfile(src) and not os.path.islink(src):
            os.makedirs(prev, mode=0o700, exist_ok=True)
            with open(src, "rb") as f:
                lead_state.write_atomic(os.path.join(prev, name), f.read(256 * 1024))
    lead_state.write_atomic(os.path.join(ctx.state, "lead.launch"),
                            ("agent: %s\nterminal: %s\ngeneration: %d\n" % (agent, terminal, gen)).encode(), 0o644)
    lead_state.write_atomic(os.path.join(ctx.state, "lead.stamp"), ("%d unknown\n" % int(time.time())).encode(), 0o644)
    for name in ("lead.state", "session.json", "lead.external.json", "lead-limit", "lead-limit.told", "claude-clear-pending",
                 "claude-clear-pending.generation"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(os.path.join(ctx.state, name))
    for name in os.listdir(ctx.state):
        if name.startswith("guard-"):
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(ctx.state, name))


def published(ctx, req):
    """The handover --exec published, checked against ready's hash (read only: a mismatch
    refuses the launch before anything moves)."""
    rid = req["id"]
    path = archive_path(ctx, rid, HANDOVER)
    try:
        data = lead_state._read_capped(path, MAX)
    except lead_state.StateError as e:
        raise Die("handover %s: %s" % (rid, e), REFUSED)
    if data is None or hashlib.sha256(data).hexdigest() != req["ready"]["sha256"]:
        raise Die("handover %s: %s doesn't match its ready hash: nothing starts" % (rid, path), REFUSED)
    return path


def emergency_file(ctx, doc, req, opened, pend, names):
    """Nothing published (an emergency or a timeout): the handover written here from local
    state read before the locks, with the partial draft and OPEN's snapshot beside it."""
    a = private(archive_path(ctx, req["id"]))
    path = os.path.join(a, HANDOVER)
    draft = os.path.join(ctx.state, BODY)
    with contextlib.suppress(OSError, lead_state.StateError):
        if os.path.isfile(draft) and not os.path.islink(draft):
            lead_state.write_atomic(os.path.join(a, "draft.md"), lead_state._read_capped(draft, MAX) or b"")
    lead_state.write_atomic(os.path.join(a, SNAPSHOT), opened)
    lead_state.write_atomic(path, emergency(doc, req, opened, pend, names))
    return path


def _open_section(text, title, limit):
    out, on = [], False
    for line in text.split("\n"):
        if line.startswith("## "):
            on = line[3:].strip().startswith(title)
            continue
        if on and line.startswith("- "):
            out.append(line[:200])
    return out[:limit]


def _git_names(ctx):
    try:
        p = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=ctx.root, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, env=bridge.bridge_env(os.environ))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    lines = [x for x in textio.split_lines(textio.decode(p.stdout[:64 * 1024])) if x.strip()]
    return ["- `%s`" % x.replace("`", "'")[:200] for x in lines[:60]] + (["- … and %d more" % (len(lines) - 60)] if len(lines) > 60 else [])


def pending_alerts(ctx):
    """The watcher's alerts not yet delivered (watch.pending's events), at most 30."""
    with contextlib.suppress(OSError):
        for line in textio.read_lines(os.path.join(ctx.state, "watch.pending"))[:200]:
            if line.startswith("events: "):
                return ["- " + e.strip()[:200] for e in line[8:].split(";") if e.strip()][:30]
    return []


def emergency(doc, req, opened, pend, names):
    """A handover written entirely in code (mode: emergency) from OPEN, the watcher's pending
    alerts and the local git status names: nothing invented. Its lists are cut shorter until the
    whole fits MAX: the outgoing lead is gone by now, so nobody could shorten it."""
    for limit in (30, 15, 5):
        try:
            return _emergency(doc, req, opened, pend[:limit], names and names[:2 * limit + 1], limit)
        except Die:
            continue
    return _emergency(doc, req, opened, pend[:1], names and names[:1], 1)


def _emergency(doc, req, opened, pend, names, limit):
    text = textio.decode(opened)
    section = lambda title: _open_section(text, title, limit)  # noqa: E731
    why = "an emergency (%s)" % req["reason"] if req["emergency"] else "no handover published by the deadline"
    secs = {
        "Current objective": "%s. See the OPEN.md snapshot beside this file (%s)." % (UNKNOWN, SNAPSHOT),
        "User decisions and authorization": UNKNOWN + ". Ask the user again before acting on anything not in OPEN.md.",
        "Work completed and evidence": "OPEN.md as it was when this was written is %s, beside this file; nothing else "
                                       "was recovered." % SNAPSHOT,
        "Next actions in order": "\n".join(["From OPEN.md's To-do, in its order:"] + section("To-do"))
        if section("To-do") else "none in OPEN.md's To-do",
        "Running workers and ownership": "\n".join(["From OPEN.md (the runs are unchanged; none was restarted):"]
                                                   + section("Running workers"))
        if section("Running workers") else "none in OPEN.md",
        "Pending questions and external actions": "\n".join(
            (["Questions in OPEN.md:"] + section("Questions for the user") if section("Questions for the user") else [])
            + (["Watcher alerts not yet delivered:"] + pend if pend else [])
            + ["Uncertain: anything the outgoing lead sent or wrote just before it stopped. Check before repeating it."]),
        "Files and unfinished changes": "\n".join(["Uncommitted, from git status (whose they are is not known):"] + names)
        if names else ("none (git status is clean)" if names == [] else "unknown: git status could not be read"),
        "Processes and long-running operations": UNKNOWN + ". The outgoing CLI and its process group were stopped by the "
                                                           "supervisor; workers run in their own terminals.",
        "Recovery limits": "Written by code, not by the outgoing lead: %s. Its reasoning, permissions and in-flight "
                           "work are %s. A partial draft, when one existed, is draft.md beside this file. Reconcile "
                           "uncertain writes before repeating them." % (why, UNKNOWN),
    }
    return canonical(req["id"], req, secs, "emergency", time.time(), hashlib.sha256(opened).hexdigest())


def prune_dirs(ctx, keep):
    """Older per-generation support folders, past the newest KEEP_DIRS: removed only when no
    child of theirs may still run (their record ended, or an earlier supervisor's with no live
    record). Never the current one, never one whose child can't be vouched for."""
    root = os.path.join(ctx.state, "launch", "lead")
    try:
        names = [n for n in os.listdir(root) if _DIR.fullmatch(n)]
    except OSError:
        return
    names.sort(key=lambda n: int(_DIR.fullmatch(n).group(1)))
    try:
        recs = lead_supervisor.records(ctx.state)
        live = {(r["boot_id"][:8], r["generation"]) for r in recs
                if not r.get("ended_at") and (not r.get("pid") or procs.same_proc(r["pid"], r.get("start"), strict=True))}
    except (procs.Unknown, KeyError, TypeError):
        return
    for n in names[:max(0, len(names) - KEEP_DIRS)]:
        m = _DIR.fullmatch(n)
        p = os.path.join(root, n)
        if p == keep or (m.group(2), int(m.group(1))) in live or os.path.islink(p):
            continue
        shutil.rmtree(p, ignore_errors=True)


# ---------------------------------------------------------------- jarvis start, the projection, --primary

def cmd_lead_start(ctx, args):
    """_core lead-start --terminal ID: a managed `jarvis start`. Prints "<agent>/<model>" when this
    is the running managed lead's current generation in its terminal; nothing when no managed
    lead runs (jarvis start's own rules apply); refuses (1) anyone else, --force or not."""
    if len(args) != 2 or args[0] != "--terminal":
        raise Die("usage: jarvis _core lead-start --terminal ID", USAGE)
    term = args[1]
    doc = load(ctx)
    if doc is None:
        return OK
    info = live_info(ctx, doc)
    if info is None:
        return OK
    gen = lead_supervisor.current_generation(doc)
    c = caller()
    if not c.lead or c.boot != info["boot_id"] or c.gen != gen or term != doc["terminal"]:
        raise Die("a managed Jarvis runs in terminal %s (generation %d, supervisor pid %d): jarvis start can't claim it "
                  "from here, --force included" % (doc["terminal"], gen, doc["supervisor"]["pid"]), REFUSED)
    who = doc["active"] or (doc["request"] or {}).get("target")
    if not who:
        raise Die("no lead owns this terminal now (phase %s)" % doc["phase"], REFUSED)
    print("%s/%s" % (who["agent"], who["model"]))
    return OK


def cmd_lead_hook(ctx, args):
    """Read-only callback fence: 0 current, 1 drop (including errors), 2 legacy.

    Phase       permitted hooks                 identity
    active      all below                       active owner
    preparing   all below                       outgoing active owner
    starting    all below                       request target / launch_generation
    quiescing   none                            source is being stopped
    failed      none                            no owner

    Hooks: prompt, jarvis (identity only), launch, working, stop, unknown,
    limit, ok, event-working/stop/ended/permission/waiting/notification/limit.
    Starting permits the target's first prompt before --accept; it never permits
    the outgoing generation. With no managed markers, absent state or a stale
    active owner takes the legacy path, just as context.effective_lead does:
    the recorded supervisor must still run (ps unknown counts as live).
    Marked callbacks never fall back to legacy. Return 2 also prints "legacy",
    so shell callers can distinguish it from a Python/CLI failure exiting 2.
    Worker markers win even when a worker inherited every lead marker.
    """
    try:
        env = os.environ
        markers = any(env.get("JARVIS_LEAD_" + k) for k in
                      ("GENERATION", "BOOT", "TERMINAL", "SOCKET", "REQUEST"))
        doc = lead_state.load(ctx.state)
        if not markers and (doc is None or (doc["phase"] == "active" and not context._supervisor_runs(ctx))):
            print("legacy")
            return 2
        if doc is None:
            return 1
        if len(args) != 5:
            return 1
        kind, gen, boot, agent, terminal = args
        if env.get("JARVIS_ROLE") != "lead" or any(env.get(k) for k in
                ("JARVIS_BRIEF", "JARVIS_RUN", "JARVIS_HEADLESS_INVOCATION", "JARVIS_HEADLESS_EVENTS")):
            return 1
        if kind not in ("prompt", "jarvis", "launch", "working", "stop", "unknown", "limit", "ok",
                        "event-working", "event-stop", "event-ended", "event-permission", "event-waiting",
                        "event-notification", "event-limit"):
            return 1
        if not _GEN.fullmatch(gen) or not _BOOT.fullmatch(boot):
            return 1
        if (gen, boot, agent, terminal) != tuple(env.get("JARVIS_LEAD_" + k) for k in
                ("GENERATION", "BOOT", "LAUNCHED_AGENT", "TERMINAL")):
            return 1
        info = live_info(ctx, doc)
        if not info or info["boot_id"] != boot or terminal != doc["terminal"]:
            return 1
        if doc["phase"] in ("active", "preparing"):
            who = doc["active"]
        elif doc["phase"] == "starting" and doc["request"]:
            req = doc["request"]
            who = dict(req["target"], generation=req["launch_generation"])
        else:
            return 1
        return 0 if who and who["generation"] == int(gen) and who["agent"] == agent else 1
    except (Die, lead_state.StateError, OSError, ValueError, TypeError, KeyError):
        return 1


def cmd_lead_projection(ctx, args):
    """_core lead-projection: the effective lead for bash, caps.lead_agent's way: agent NUL model
    NUL effort NUL from lead-owner.json (the active owner while its supervisor runs, the starting
    target, "none" after a failed handover); nothing when jarvis.conf's lead stands (no state,
    an active owner whose supervisor is gone, or a state that can't be trusted)."""
    if args:
        raise Die("usage: jarvis _core lead-projection", USAGE)
    eff = context.effective_lead(ctx)
    if eff["source"] == "runtime":
        vals = (eff["agent"], eff["model"], eff["effort"])
    elif eff["source"] == "unavailable":
        doc = None
        with contextlib.suppress(lead_state.StateError):
            doc = lead_state.load(ctx.state)
        t = (doc or {}).get("request") and doc["request"]["target"]
        vals = (t["agent"], t["model"], t["effort"]) if eff["phase"] == "starting" and t else ("none", "", "")
    else:
        return OK
    sys.stdout.write("".join("%s\0" % ("" if v is None else v) for v in vals))
    return OK


def cmd_lead_primary(ctx, args):
    """_core lead-primary [--check]: jarvis lead --primary with no supervisor running. The
    configured primary owns the lead again, once no recorded child may still run: agy or
    claude becomes the owner (the supervisor then claims it in a new generation), from active
    or from failed (its request closed and archived); codex or opencode, which never run
    managed, gets the old unmanaged lead: lead-owner.json is archived into lead-run/ and
    removed. --check is plain `jarvis lead` for a codex or opencode primary: nothing to do (0)
    unless a managed handover was left unfinished, which it refuses (1), naming --primary."""
    if args not in ([], ["--check"]):
        raise Die("usage: jarvis _core lead-primary [--check]", USAGE)
    if args:
        return primary_check(ctx)
    terminal_user(what="jarvis lead --primary")
    doc = load(ctx)
    if doc is None:
        return OK
    if live_info(ctx, doc) is not None:
        raise Die("a lead supervisor runs: jarvis lead --primary asks it for a handover instead", BUSY)
    try:
        left = lead_supervisor.leftovers(ctx.state)
    except procs.Unknown as e:
        raise Die("can't tell which processes run (%s): nothing changed" % e, REFUSED)
    if left:
        raise Die("%s may still run: jarvis lead --recover first" % ", ".join(left), REFUSED)
    if doc["phase"] not in ("active", "failed"):
        raise Die("phase %s with no supervisor: jarvis lead --recover first" % doc["phase"], REFUSED)
    a, m, _ = context.primary_lead(ctx.config)
    if a not in lead_state.AGENTS:
        return unmanage(ctx, doc, a, m)
    t = primary_target(ctx)
    box = {}

    def change(d):
        d = copy.deepcopy(d)
        if d["phase"] == "failed" and d["request"]:
            box["closed"] = dict(d["request"], closed_at=time.time(), outcome="replaced-by-primary")
            d["request"] = None
        d["phase"], d["supervisor"] = "active", None
        d["active"] = lead_state.owner_tuple(t["agent"], t["model"], t["effort"], d["last_generation"])
        return lead_state.validate(d)
    update(ctx, change, revision=doc["revision"])
    if box.get("closed"):
        with contextlib.suppress(OSError, lead_state.StateError):
            lead_state.archive(ctx.state, box["closed"])
    print("the primary %s/%s owns the lead again; it starts now" % (t["agent"], t["model"]))
    return OK


def unmanage(ctx, doc, agent, model):
    """--primary for codex or opencode: the managed state ends. lead-owner.json (unchanged
    since doc was read) is copied into lead-run/ and removed under its lock; a failed request
    is archived as replaced-by-primary first."""
    run = lead_supervisor.run_dir(ctx.state)
    lead_supervisor.private_dir(run)
    keep = os.path.join(run, "lead-owner.%d.json" % int(time.time() * 1000))
    with owner_lock(ctx):
        now = load(ctx)
        if now is None or now["revision"] != doc["revision"]:
            raise Die("lead-owner.json changed meanwhile: nothing changed; try again", BUSY)
        if now["phase"] == "failed" and now["request"]:
            with contextlib.suppress(OSError, lead_state.StateError):
                lead_state.archive(ctx.state, dict(now["request"], closed_at=time.time(), outcome="replaced-by-primary"))
        lead_state.write_atomic(keep, lead_state.dumps(now))
        os.unlink(lead_state.owner_path(ctx.state))
    print("the primary %s%s leads again, unmanaged; the managed state is kept in %s"
          % (agent, "/" + model if model else "", os.path.relpath(keep, ctx.root)))
    return OK


def primary_check(ctx):
    """jarvis lead with a codex or opencode primary: a stale active owner with no supervisor
    is ignored (as the effective lead ignores it); a live supervisor is cmd_lead's to report;
    a handover left unfinished stops it here, so the managed agent never starts silently."""
    doc = load(ctx)
    if doc is None or doc["phase"] == "active" or live_info(ctx, doc) is not None:
        return OK
    a = context.primary_lead(ctx.config)[0]
    if doc["phase"] == "failed":
        raise Die("the last managed handover failed and no lead owns this checkout: jarvis lead --primary hands "
                  "it back to jarvis.conf's %s (jarvis handover --status shows the request)" % a, REFUSED)
    raise Die("a managed handover was in phase %s when its supervisor stopped: jarvis lead --recover first, then "
              "jarvis lead --primary hands the lead back to jarvis.conf's %s" % (doc["phase"], a), REFUSED)


# ---------------------------------------------------------------- host read / send on the lead

HOST_GONE, HOST_UNKNOWN, HOST_HELD, HOST_MOVED = 69, 74, 75, 76
EXPECT = "JARVIS_LEAD_EXPECT_GENERATION"  # a caller's pin: refused once the lead has moved past it
_FKEYS = {"f1": "\x1bOP", "f2": "\x1bOQ", "f3": "\x1bOR", "f4": "\x1bOS", "f5": "\x1b[15~", "f6": "\x1b[17~",
          "f7": "\x1b[18~", "f8": "\x1b[19~", "f9": "\x1b[20~", "f10": "\x1b[21~", "f11": "\x1b[23~", "f12": "\x1b[24~"}
_KEYS = dict(_FKEYS, enter="\r", esc="\x1b", escape="\x1b", tab="\t", space=" ", backspace="\x7f",
             up="\x1b[A", down="\x1b[B", right="\x1b[C", left="\x1b[D", **{"shift+tab": "\x1b[Z"})


def key_bytes(spec):
    """Superset's key names, comma-separated (lib/hosts.sh), as the bytes a terminal sends."""
    out = []
    for k in [x for x in spec.split(",") if x]:
        if k in _KEYS:
            out.append(_KEYS[k])
        elif k.startswith("ctrl+") and len(k) == 6 and ("a" <= k[5].lower() <= "z" or k[5] in "@[\\]^_"):
            out.append(chr(ord(k[5].upper()) & 0x1f))
        elif k.startswith("alt+") and len(k) == 5:
            out.append("\x1b" + k[4])
        elif len(k) == 1:
            out.append(k)
        else:
            raise Die("lead-host: no key %r (enter, esc, tab, shift+tab, space, up, down, left, right, backspace, "
                      "ctrl+X, alt+X, f1-f12 or one character)" % k, USAGE)
    if not out:
        raise Die("lead-host: --keys needs at least one key", USAGE)
    return "".join(out)


def lead_host_call(ctx, term, action, **fields):
    """One read or send to the supervisor running the lead in terminal term, at the caller's
    pinned generation (EXPECT) or else the current one. The reply, or Die with the exit code
    the caller acts on: HOST_GONE (no supervisor runs that lead: nothing was sent), HOST_HELD (it runs,
    but input is held, a handover in flight, or it is busy: try later), HOST_MOVED (the pinned
    generation is no longer the lead's), HOST_UNKNOWN (sent, no answer: never resend as unsent),
    REFUSED (anything else)."""
    doc = load(ctx)
    if doc is None or doc["terminal"] != term:
        raise Die("lead-host: no managed lead owns terminal %s [absent]" % term, HOST_GONE)
    info = live_info(ctx, doc)
    if info is None or info.get("terminal") != term:
        raise Die("lead-host: no lead supervisor runs the lead in %s [absent]" % term, HOST_GONE)
    pin = os.environ.get(EXPECT, "")
    if pin and not _GEN.fullmatch(pin):
        raise Die("lead-host: %s=%s is not a generation" % (EXPECT, pin), USAGE)
    gen = int(pin) if pin else lead_supervisor.current_generation(doc)
    req = dict(fields, action=action, boot=info["boot_id"], id=secrets.token_hex(16), generation=gen)
    try:
        rep = lead_supervisor.call(info["socket"], req)
    except OSError as e:
        if e.errno in (errno.ENOENT, errno.ECONNREFUSED, errno.ENOTSOCK, errno.ENOTDIR):
            raise Die("lead-host: the supervisor of %s can't be reached (%s) [absent]" % (term, e.strerror or e), HOST_GONE)
        raise Die("lead-host: no answer from the supervisor of %s (%s): whether the %s arrived is unknown [unknown]"
                  % (term, e, action), HOST_UNKNOWN)
    if rep.get("ok"):
        return rep
    code = rep.get("code")
    rc = {"held": HOST_HELD, "busy": HOST_HELD, "generation": HOST_MOVED, "boot": HOST_MOVED, "absent": HOST_GONE}.get(code, REFUSED)
    raise Die("lead-host: %s on %s (generation %d): %s [%s]" % (action, term, gen, rep.get("error"), code), rc)


def cmd_lead_host(ctx, args):
    """_core lead-host is ID | read ID LINES | send ID TEXT | send ID --keys K,K: lib/hosts.sh's host
    ops on the managed lead's terminal, over its supervisor's socket (is: whether they go there). Text is typed and Enter
    pressed (a newline in it becomes a space, as on tmux); keys are pressed as their bytes.
    Exit codes: lead_host_call's."""
    if len(args) == 2 and args[0] == "is":
        # 0: the overlay's (a state that can't be trusted included: it fails closed there);
        # 1: the host's: not the lead's terminal, or a stale owner (active, its supervisor gone),
        # whose terminal is a legacy lead's again, as context.effective_lead and the hooks have it
        try:
            doc = lead_state.load(ctx.state)
        except lead_state.StateError:
            return OK
        if doc is None or doc["terminal"] != args[1]:
            return REFUSED
        return REFUSED if doc["phase"] == "active" and not context._supervisor_runs(ctx) else OK
    if len(args) == 3 and args[0] == "read":
        if not args[2].isdigit():
            raise Die("lead-host: read takes a number of lines", USAGE)
        n = int(args[2])
        rep = lead_host_call(ctx, args[1], "read", bytes=min(lead_supervisor.READ_MAX, max(4096, n * 512)))
        lines = [x.rstrip() for x in rep.get("text", "").split("\n")]
        while lines and not lines[-1]:
            lines.pop()
        sys.stdout.write("".join(x + "\n" for x in lines[-n:] if n))
        return OK
    if len(args) == 4 and args[0] == "send" and args[2] == "--keys":
        lead_host_call(ctx, args[1], "send", text=key_bytes(args[3]), enter=False)
        return OK
    if len(args) == 3 and args[0] == "send" and args[2] != "--keys":
        lead_host_call(ctx, args[1], "send", text=args[2].replace("\r\n", " ").replace("\n", " "), enter=True)
        return OK
    raise Die("usage: jarvis _core lead-host is ID | read ID LINES | send ID TEXT | send ID --keys K,K", USAGE)
