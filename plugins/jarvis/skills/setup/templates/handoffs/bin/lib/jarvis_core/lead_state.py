"""Who runs Jarvis right now: handoffs/.jarvis/lead-owner.json, the only effective-owner and
runtime-override authority for automatic lead failover between agy and Claude. jarvis.conf's
JARVIS_LEAD_AGENT/MODEL/EFFORT stay the user's primary choice; this file, when present and
valid, says which agent holds the lead now, in which generation and phase, and the one
handover request in flight.

Phases: active -> preparing -> quiescing -> starting -> active, failed when a transition ends
with no live owner (an emergency skips preparing). Every write takes lead-owner.lock
(flock, non-blocking), rereads the file, checks the revision the caller decided on, and
replaces the file atomically (temp + fsync + rename + directory fsync). A symlinked,
foreign, oversized, malformed or incompatible file is refused and kept as it is: never
repaired by starting an agent.

This module only reads and writes state. It launches, stops and messages nothing:
lead_supervisor.py does, through the transitions here."""
import contextlib
import copy
import errno
import fcntl
import json
import os
import re
import secrets
import shutil
import stat

SCHEMA = 1
OWNER = "lead-owner.json"
LOCK = "lead-owner.lock"
ARCHIVE = "handovers"
MAX_BYTES = 256 * 1024
KEEP_ARCHIVES = 20
AGENTS = ("agy", "claude")
PHASES = ("active", "preparing", "quiescing", "starting", "failed")
REASONS = ("low-5h", "low-7d", "low-both", "zero", "limit", "manual", "primary")
# the phase changes a transition may make; anything else is refused
MOVES = {("active", "preparing"), ("active", "quiescing"), ("preparing", "quiescing"), ("preparing", "active"),
         ("quiescing", "active"), ("quiescing", "starting"), ("quiescing", "failed"), ("starting", "active"),
         ("starting", "failed"), ("failed", "starting")}
_HEX32 = re.compile(r"[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_WORD = re.compile(r"[A-Za-z0-9._:/@%+-]{1,200}")
_MODEL = re.compile(r"[a-z0-9._:-]{1,100}")
OWNER_KEYS = ("schema", "revision", "checkout", "open", "host", "terminal", "supervisor", "phase", "active",
              "request", "last_attempt_at", "last_generation", "episodes")
REQUEST_KEYS = ("id", "source", "target", "reason", "emergency", "created_at", "deadline_at", "settings",
                "source_observation", "target_observation", "prepare_sent", "ready", "launch_generation",
                "launch_attempted", "accepted_at", "error", "snapshot_relpath")


class StateError(Exception):
    """lead-owner.json can't be trusted (or a write would break it): fail closed, keep the file."""


class Busy(Exception):
    """lead-owner.lock is held by another writer: try again on a later tick."""


class Conflict(Exception):
    """The state moved on since the caller read it (revision, phase, request or generation)."""


# ---------------------------------------------------------------- validation

def _num(v):
    return type(v) in (int, float) and v == v and v not in (float("inf"), float("-inf"))


def _int(v, lo=0):
    return type(v) is int and v >= lo


def _str(v, pattern=_WORD):
    return isinstance(v, str) and bool(pattern.fullmatch(v))


def _opt(v, check):
    return v is None or check(v)


def _need(cond, why):
    if not cond:
        raise StateError(why)


def valid_tuple(t, generation=True):
    """An owner tuple {agent, model, effort, generation, native_session} (plus terminal in a request's source)."""
    _need(isinstance(t, dict), "owner tuple is not an object")
    _need(t.get("agent") in AGENTS, "owner agent %r is not agy or claude" % t.get("agent"))
    _need(_str(t.get("model"), _MODEL) and "fable" not in t["model"], "owner model %r" % t.get("model"))
    _need(t.get("effort") in ("", "low", "medium", "high"), "owner effort %r" % t.get("effort"))
    _need(t["agent"] == "claude" or t["effort"] == "", "agy takes no effort")
    if generation:
        _need(_int(t.get("generation"), 1), "owner generation %r" % t.get("generation"))
        _need(_opt(t.get("native_session"), _str), "native_session %r" % t.get("native_session"))
        _need(_opt(t.get("request_id"), lambda v: _str(v, _HEX32)), "owner request_id %r" % t.get("request_id"))
    return t


def valid_request(r):
    _need(isinstance(r, dict), "request is not an object")
    miss = [k for k in REQUEST_KEYS if k not in r]
    _need(not miss, "request lacks %s" % ", ".join(miss))
    _need(_str(r["id"], _HEX32), "request id %r" % r["id"])
    valid_tuple(r["source"])
    _need(_opt(r["source"].get("terminal"), _str), "request source terminal")
    valid_tuple(r["target"], generation=False)
    _need(r["target"]["agent"] != r["source"]["agent"] or r["reason"] in ("manual", "primary"),
          "an automatic request's target is its source")
    _need(r["reason"] in REASONS, "request reason %r" % r["reason"])
    _need(type(r["emergency"]) is bool and type(r["prepare_sent"]) is bool and type(r["launch_attempted"]) is bool,
          "request flags must be booleans")
    for k in ("created_at", "deadline_at"):
        _need(_num(r[k]) and r[k] >= 0, "request %s %r" % (k, r[k]))
    _need(r["deadline_at"] >= r["created_at"], "request deadline before its creation")
    _need(isinstance(r["settings"], dict), "request settings")
    for k in ("source_observation", "target_observation"):
        _need(_opt(r[k], lambda v: isinstance(v, dict)), "request %s" % k)
    ready = r["ready"]
    _need(_opt(ready, lambda v: isinstance(v, dict) and _str(v.get("sha256"), _HEX64)
               and _str(v.get("open_sha256"), _HEX64) and _num(v.get("prepared_at"))), "request ready")
    _need(_opt(r["launch_generation"], lambda v: _int(v, 1)), "request launch_generation")
    _need(not r["launch_attempted"] or r["launch_generation"] is not None, "a launch attempt without its generation")
    _need(_opt(r["accepted_at"], _num), "request accepted_at")
    _need(_opt(r["error"], lambda v: isinstance(v, str) and len(v) <= 2000), "request error")
    _need(_opt(r["snapshot_relpath"], lambda v: isinstance(v, str) and not v.startswith("/") and ".." not in v.split("/")),
          "request snapshot_relpath")
    return r


def valid_episode(e):
    _need(isinstance(e, dict), "episode is not an object")
    _need(_str(e.get("episode_id"), _HEX32), "episode id")
    _need(_num(e.get("low_since")), "episode low_since")
    _need(type(e.get("attempted")) is bool, "episode attempted")
    _need(_int(e.get("recovered_observations")), "episode recovered_observations")
    _need(_opt(e.get("last_recovery_ts"), _num), "episode last_recovery_ts")
    return e


def validate(doc):
    """doc, if it is a schema-1 owner state whose phase, owner and request agree; else StateError."""
    _need(isinstance(doc, dict), "not a JSON object")
    _need(doc.get("schema") == SCHEMA, "schema %r is not %d" % (doc.get("schema"), SCHEMA))
    miss = [k for k in OWNER_KEYS if k not in doc]
    _need(not miss, "missing %s" % ", ".join(miss))
    _need(_int(doc["revision"], 1), "revision %r" % doc["revision"])
    for k in ("checkout", "open"):
        _need(isinstance(doc[k], str) and doc[k].startswith("/") and "\n" not in doc[k], "%s must be an absolute path" % k)
    _need(_str(doc["host"]), "host %r" % doc["host"])
    _need(_str(doc["terminal"]), "terminal %r" % doc["terminal"])
    sup = doc["supervisor"]
    _need(_opt(sup, lambda s: isinstance(s, dict) and _int(s.get("pid"), 1) and isinstance(s.get("start"), str)
               and _str(s.get("boot_id"), _HEX32)), "supervisor")
    phase = doc["phase"]
    _need(phase in PHASES, "phase %r" % phase)
    _need(_opt(doc["last_attempt_at"], _num), "last_attempt_at")
    _need(_int(doc["last_generation"]), "last_generation")
    eps = doc["episodes"]
    _need(isinstance(eps, dict) and set(eps) == set(AGENTS), "episodes must be keyed by agy and claude")
    for e in eps.values():
        _opt(e, valid_episode)
    active, req = doc["active"], doc["request"]
    if active is not None:
        valid_tuple(active)
        _need(active["generation"] <= doc["last_generation"], "active generation above last_generation")
    if req is not None:
        valid_request(req)
    if phase == "active":
        _need(active is not None and req is None, "phase active needs an owner and no request")
    elif phase in ("preparing", "quiescing"):
        _need(active is not None and req is not None, "phase %s needs its source still owning and a request" % phase)
        _need(req["source"]["generation"] == active["generation"] and req["source"]["agent"] == active["agent"],
              "the request's source is not the active owner")
        _need(phase != "preparing" or not req["emergency"], "an emergency never prepares")
    else:
        _need(active is None and req is not None, "phase %s has no owner and keeps its request" % phase)
        _need(phase != "starting" or req["launch_generation"] is not None, "starting without a launch generation")
    return doc


# ---------------------------------------------------------------- files and lock

def owner_path(state):
    return os.path.join(state, OWNER)


def archive_dir(state):
    return os.path.join(state, ARCHIVE)


def _read_capped(path, limit):
    """A regular file of ours, read without following a symlink; StateError otherwise. None when absent."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise StateError("%s is a symlink" % path)
        raise StateError("%s: %s" % (path, e.strerror))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise StateError("%s is not a regular file" % path)
        if st.st_uid != os.getuid():
            raise StateError("%s belongs to uid %d, not this user" % (path, st.st_uid))
        if st.st_size > limit:
            raise StateError("%s is %d bytes, over %d" % (path, st.st_size, limit))
        data = b""
        while len(data) <= limit:
            chunk = os.read(fd, limit + 1 - len(data))
            if not chunk:
                break
            data += chunk
        if len(data) > limit:
            raise StateError("%s grew over %d bytes" % (path, limit))
        return data
    finally:
        os.close(fd)


def load(state):
    """The validated owner state, or None when there is none (legacy: the primary lead rules).
    StateError when the file exists but can't be trusted; the file is left untouched."""
    data = _read_capped(owner_path(state), MAX_BYTES)
    if data is None:
        return None
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise StateError("%s is not valid JSON (%s)" % (owner_path(state), e))
    try:
        return validate(doc)
    except StateError as e:
        raise StateError("%s: %s" % (owner_path(state), e))


def dumps(doc):
    return (json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # not every filesystem syncs a directory
    finally:
        os.close(fd)


def write_atomic(path, data, mode=0o600):
    """data to a fresh temp file beside path (0600, fsynced), renamed over path, the directory
    fsynced. A failure at any step leaves path as it was and no temp file behind."""
    d, name = os.path.split(path)
    tmp = os.path.join(d, ".tmp.%s.%d.%s" % (name, os.getpid(), secrets.token_hex(4)))
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _fsync_dir(d)


def save(state, doc):
    """Validate doc and write it as lead-owner.json. Callers hold OwnerLock (see update)."""
    validate(doc)
    data = dumps(doc)
    if len(data) > MAX_BYTES:
        raise StateError("owner state would be %d bytes, over %d" % (len(data), MAX_BYTES))
    path = owner_path(state)
    with contextlib.suppress(FileNotFoundError):
        if stat.S_ISLNK(os.lstat(path).st_mode):
            raise StateError("%s is a symlink" % path)
    write_atomic(path, data)


class OwnerLock:
    """flock(LOCK_EX|LOCK_NB) on lead-owner.lock: Busy at once when another writer holds it.
    Held only around read-compare-replace, never around a launch, socket wait or model turn."""

    def __init__(self, state):
        self.path = os.path.join(state, LOCK)
        self.fd = None

    def __enter__(self):
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError as e:
            if e.errno == errno.ELOOP:
                raise StateError("%s is a symlink" % self.path)
            raise
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise StateError("%s is not a regular file" % self.path)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(fd)
            if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise Busy("%s is held" % self.path)
            raise
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        return False


def update(state, change, revision=None, phase=None, request_id=None, generation=None):
    """Under the lock: reread, check that the state is still the one the caller decided on
    (revision, phase, request id, active or source generation, each when given), apply
    change(doc) -> new doc (a pure transition below), bump the revision and save. Returns the
    saved doc; Conflict when the state moved on, Busy when another writer holds the lock."""
    with OwnerLock(state):
        doc = load(state)
        if doc is None:
            raise Conflict("no owner state")
        if revision is not None and doc["revision"] != revision:
            raise Conflict("revision %d, not %d" % (doc["revision"], revision))
        if phase is not None and doc["phase"] != phase:
            raise Conflict("phase %s, not %s" % (doc["phase"], phase))
        req = doc["request"]
        if request_id is not None and (req is None or req["id"] != request_id):
            raise Conflict("request %s is not current" % request_id)
        if generation is not None:
            owner = doc["active"] or (req or {}).get("source") or {}
            if owner.get("generation") != generation:
                raise Conflict("generation %s is not current" % generation)
        new = change(copy.deepcopy(doc))
        new["revision"] = doc["revision"] + 1
        save(state, new)
        return new


def create(state, doc):
    """Write the first owner state (revision 1); Conflict when one is already there."""
    os.makedirs(state, exist_ok=True)
    with OwnerLock(state):
        if load(state) is not None:
            raise Conflict("owner state already exists")
        save(state, doc)
    return doc


# ---------------------------------------------------------------- pure transitions

def new_id():
    return secrets.token_hex(16)


def owner_tuple(agent, model, effort, generation, native_session=None):
    return valid_tuple({"agent": agent, "model": model, "effort": effort, "generation": generation,
                        "native_session": native_session})


def initial(checkout, open_, host, terminal, supervisor, active):
    """A first owner state: active owns the lead, nothing in flight, no episode open."""
    return validate({"schema": SCHEMA, "revision": 1, "checkout": checkout, "open": open_, "host": host,
                     "terminal": terminal, "supervisor": supervisor, "phase": "active", "active": active,
                     "request": None, "last_attempt_at": None, "last_generation": active["generation"],
                     "episodes": {a: None for a in AGENTS}})


def _move(doc, to):
    if (doc["phase"], to) not in MOVES:
        raise Conflict("phase %s can't move to %s" % (doc["phase"], to))
    doc["phase"] = to


def _req(doc, rid):
    req = doc["request"]
    if req is None or req["id"] != rid:
        raise Conflict("request %s is not current" % rid)
    return req


def new_episode(now):
    return {"episode_id": new_id(), "low_since": now, "attempted": False, "recovered_observations": 0,
            "last_recovery_ts": None}


def open_request(doc, target, reason, emergency, settings, now, grace_sec, source_observation=None,
                 target_observation=None, rid=None):
    """The one automatic (or manual) request for the active owner. The source agent's episode
    is opened if need be and its attempt consumed, and last_attempt_at stamped, in this same
    write: before any preparation is sent or anything stopped. An emergency goes straight to
    quiescing (no preparation turn)."""
    doc = copy.deepcopy(doc)
    if doc["phase"] != "active" or doc["request"] is not None:
        raise Conflict("a transition is already in flight (phase %s)" % doc["phase"])
    if reason not in REASONS:
        raise StateError("reason %r" % reason)
    src = dict(doc["active"], terminal=doc["terminal"])
    tgt = valid_tuple({"agent": target["agent"], "model": target["model"], "effort": target.get("effort", ""),
                       "generation": None, "native_session": None}, generation=False)
    doc["request"] = {"id": rid or new_id(), "source": src, "target": tgt, "reason": reason, "emergency": bool(emergency),
                      "created_at": now, "deadline_at": now + grace_sec, "settings": dict(settings),
                      "source_observation": source_observation, "target_observation": target_observation,
                      "prepare_sent": False, "ready": None, "launch_generation": None, "launch_attempted": False,
                      "accepted_at": None, "error": None, "snapshot_relpath": None}
    if reason not in ("manual", "primary"):
        ep = doc["episodes"][src["agent"]] or new_episode(now)
        ep["attempted"] = True
        ep["recovered_observations"] = 0
        doc["episodes"][src["agent"]] = ep
        doc["last_attempt_at"] = now
    _move(doc, "quiescing" if emergency else "preparing")
    return validate(doc)


def mark_prepare_sent(doc, rid):
    doc = copy.deepcopy(doc)
    if doc["phase"] != "preparing":
        raise Conflict("phase %s sends no preparation" % doc["phase"])
    _req(doc, rid)["prepare_sent"] = True
    return validate(doc)


def mark_ready(doc, rid, generation, sha256, open_sha256, prepared_at):
    """The outgoing generation published its handover. Repeating it with identical content
    is a no-op; different content for the same request is refused."""
    doc = copy.deepcopy(doc)
    if doc["phase"] != "preparing":
        raise Conflict("phase %s takes no handover" % doc["phase"])
    req = _req(doc, rid)
    if req["source"]["generation"] != generation:
        raise Conflict("generation %s is not the outgoing one" % generation)
    ready = {"sha256": sha256, "open_sha256": open_sha256, "prepared_at": prepared_at}
    if req["ready"] is not None:
        if (req["ready"]["sha256"], req["ready"]["open_sha256"]) != (sha256, open_sha256):
            raise Conflict("request %s already has a different handover" % rid)
        return doc
    req["ready"] = ready
    return validate(doc)


def begin_quiesce(doc, rid):
    doc = copy.deepcopy(doc)
    if doc["phase"] != "preparing":
        raise Conflict("phase %s can't start quiescing" % doc["phase"])
    _req(doc, rid)
    _move(doc, "quiescing")
    return validate(doc)


def abort_request(doc, rid, error, now):
    """The transition ends before the source was stopped (a target no longer eligible, a
    cancel): the source keeps the lead and its deliveries resume. The attempt stays
    consumed. Returns (doc, the closed request for the archive)."""
    doc = copy.deepcopy(doc)
    if doc["phase"] not in ("preparing", "quiescing"):
        raise Conflict("phase %s: the source is no longer running" % doc["phase"])
    req = _req(doc, rid)
    req["error"] = error
    closed = dict(req, closed_at=now, outcome="aborted")
    doc["request"] = None
    _move(doc, "active")
    return validate(doc), closed


def cancel(doc, rid, now):
    """jarvis handover --cancel: preparing only, before quiescence."""
    if doc["phase"] != "preparing":
        raise Conflict("only a preparing request can be cancelled (phase %s)" % doc["phase"])
    return abort_request(doc, rid, "cancelled", now)


def begin_start(doc, rid):
    """The source is verified stopped: no owner, the next generation reserved for the target."""
    doc = copy.deepcopy(doc)
    req = _req(doc, rid)
    if doc["phase"] == "failed" and (req["error"] is not None or req["launch_attempted"]):
        raise Conflict("request %s failed; only an explicit retry (a new request) starts again" % rid)
    _move(doc, "starting")
    doc["active"] = None
    gen = doc["last_generation"] + 1
    doc["last_generation"] = gen
    req["launch_generation"] = gen
    req["launch_attempted"] = False
    return validate(doc)


def mark_launch_attempted(doc, rid):
    """Persisted before the single child is spawned; a second attempt is refused."""
    doc = copy.deepcopy(doc)
    if doc["phase"] != "starting":
        raise Conflict("phase %s launches nothing" % doc["phase"])
    req = _req(doc, rid)
    if req["launch_attempted"]:
        raise Conflict("request %s already attempted its launch" % rid)
    req["launch_attempted"] = True
    return validate(doc)


def accept(doc, rid, generation, native_session, now):
    """The incoming generation's --accept: it becomes the active owner. Repeating it for the
    same accepted generation is a no-op. Returns (doc, closed request or None)."""
    doc = copy.deepcopy(doc)
    act = doc["active"]
    if doc["phase"] == "active" and act and act["generation"] == generation and act.get("request_id") == rid:
        return doc, None
    if doc["phase"] != "starting":
        raise Conflict("phase %s accepts nobody" % doc["phase"])
    req = _req(doc, rid)
    if not req["launch_attempted"] or req["launch_generation"] != generation:
        raise Conflict("generation %s was not launched for request %s" % (generation, rid))
    t = req["target"]
    doc["active"] = dict(owner_tuple(t["agent"], t["model"], t["effort"], generation, native_session), request_id=rid)
    req["accepted_at"] = now
    closed = dict(req, closed_at=now, outcome="accepted")
    doc["request"] = None
    _move(doc, "active")
    return validate(doc), closed


def fail(doc, rid, error):
    """The transition ends with no live owner (quiescence unproven, launch failed, acceptance
    timed out): phase failed, the request kept for status and an explicit retry."""
    doc = copy.deepcopy(doc)
    if doc["phase"] not in ("quiescing", "starting"):
        raise Conflict("phase %s can't fail" % doc["phase"])
    _req(doc, rid)["error"] = error
    doc["active"] = None
    _move(doc, "failed")
    return validate(doc)


def retry(doc, rid, now, grace_sec, rid_new=None):
    """jarvis handover --retry ID (terminal user only): a failed request becomes a new one with
    a new id, the same target and source, ready to start again after a full preflight.
    Returns (doc, the closed failed request)."""
    doc = copy.deepcopy(doc)
    if doc["phase"] != "failed":
        raise Conflict("only a failed request can be retried (phase %s)" % doc["phase"])
    old = _req(doc, rid)
    closed = dict(old, closed_at=now, outcome="failed")
    new = copy.deepcopy(old)
    new.update(id=rid_new or new_id(), created_at=now, deadline_at=now + grace_sec, prepare_sent=False,
               launch_generation=None, launch_attempted=False, accepted_at=None, error=None)
    doc["request"] = new
    return validate(doc), closed


# ---------------------------------------------------------------- supervisor transitions (2B)

def valid_supervisor(sup):
    _need(isinstance(sup, dict) and _int(sup.get("pid"), 1) and isinstance(sup.get("start"), str)
          and _str(sup.get("boot_id"), _HEX32), "supervisor %r" % (sup,))
    return {"pid": sup["pid"], "start": sup["start"], "boot_id": sup["boot_id"]}


def claim(doc, sup, terminal=None):
    """A new supervisor takes over an active lead whose supervisor is gone (the caller proved
    it dead and no recorded child of it alive): the same owner in a new generation, so no
    callback of the old one is accepted, in this terminal (terminal: the one it runs in now).
    Only from active; a transition in flight needs --recover first."""
    doc = copy.deepcopy(doc)
    if doc["phase"] != "active":
        raise Conflict("phase %s: a transition is in flight, run jarvis lead --recover" % doc["phase"])
    act = doc["active"]
    gen = doc["last_generation"] + 1
    doc["last_generation"] = gen
    doc["active"] = owner_tuple(act["agent"], act["model"], act["effort"], gen)
    doc["supervisor"] = valid_supervisor(sup)
    if terminal is not None:
        doc["terminal"] = terminal
    return validate(doc)


def adopt(doc, sup, terminal=None):
    """A new supervisor takes a failed transition the terminal user retried (a request with no
    error and no launch attempt): nothing runs, so it may start the target. Anything else in
    failed stays failed."""
    doc = copy.deepcopy(doc)
    req = doc["request"]
    if doc["phase"] != "failed" or req is None or req["error"] is not None or req["launch_attempted"]:
        raise Conflict("phase %s: nothing a new supervisor may start" % doc["phase"])
    doc["supervisor"] = valid_supervisor(sup)
    if terminal is not None:
        doc["terminal"] = terminal
    return validate(doc)


def release(doc, boot_id):
    """The supervisor ends (its child exited or was stopped): it no longer owns anything.
    A no-op when another supervisor's boot is recorded."""
    doc = copy.deepcopy(doc)
    if doc["supervisor"] and doc["supervisor"]["boot_id"] == boot_id:
        doc["supervisor"] = None
    return validate(doc)


def interrupted(doc, error):
    """--recover after a supervisor died, its recorded children verified gone: an active lead
    keeps its owner with no supervisor (jarvis lead claims it again); a transition in flight
    ends failed with no owner, its request kept for status and an explicit retry. Never
    launches or resets an attempt."""
    doc = copy.deepcopy(doc)
    doc["supervisor"] = None
    phase = doc["phase"]
    if phase == "preparing":
        _move(doc, "quiescing")
        phase = "quiescing"
    if phase in ("quiescing", "starting"):
        doc["request"]["error"] = error
        doc["active"] = None
        _move(doc, "failed")
    return validate(doc)


# ---------------------------------------------------------------- effective owner

def effective_owner(state, primary):
    """Which agent/model/effort runs Jarvis now, for routing, hooks, caps and idle logic.
    primary = (agent, model, effort) from jarvis.conf. Returns a dict with source:
      primary      no owner state (legacy behaviour)
      runtime      the active owner (deliver False while a transition holds deliveries)
      unavailable  a transition with no live owner (starting, failed): never the primary
      invalid      the file can't be trusted: fail closed, reason says why
    supervised says a supervisor is recorded (an active owner without one has no running lead
    until jarvis lead claims it); unavailable also names the request's target agent."""
    try:
        doc = load(state)
    except StateError as e:
        return {"source": "invalid", "agent": None, "model": None, "effort": None, "generation": None,
                "phase": None, "deliver": False, "reason": str(e), "supervised": False}
    if doc is None:
        a, m, e = primary
        return {"source": "primary", "agent": a, "model": m, "effort": e, "generation": None, "phase": None,
                "deliver": True, "reason": "no owner state", "supervised": False}
    act = doc["active"]
    if act is None:
        req = doc["request"]
        return {"source": "unavailable", "agent": None, "model": None, "effort": None, "generation": None,
                "phase": doc["phase"], "deliver": False,
                "reason": "handover %s %s" % (req["id"], doc["phase"]) if req else doc["phase"],
                "supervised": doc["supervisor"] is not None, "target": req["target"]["agent"] if req else None}
    return {"source": "runtime", "agent": act["agent"], "model": act["model"], "effort": act["effort"],
            "generation": act["generation"], "phase": doc["phase"], "deliver": doc["phase"] == "active",
            "reason": "phase " + doc["phase"], "supervised": doc["supervisor"] is not None}


def bash_fields(eff):
    """agent, model and effort NUL-separated, for bash to read without sourcing anything."""
    return b"\0".join(textify(eff.get(k)) for k in ("agent", "model", "effort")) + b"\0"


def textify(v):
    return ("" if v is None else str(v)).encode("utf-8")


def supported_scope(ctx):
    """Version 1 transfers only the main checkout's own Jarvis: the default handoffs/OPEN.md,
    team role lead, and a checkout that is not a git worktree. None, or why not."""
    if os.path.normpath(ctx.open) != os.path.normpath(os.path.join(ctx.root, "handoffs", "OPEN.md")):
        return "unsupported-owner-scope: OPEN is %s, not handoffs/OPEN.md" % ctx.open
    if ctx.team_role != "lead":
        return "unsupported-owner-scope: team role %s" % ctx.team_role
    if not os.path.isdir(os.path.join(ctx.root, ".git")):
        return "unsupported-owner-scope: not the main checkout"
    return None


# ---------------------------------------------------------------- request archives

def archive(state, closed, files=()):
    """Keep a closed request in handovers/<id>/ (0700): request.json plus any (name, bytes) in
    files, each 0600. Then prune to the newest KEEP_ARCHIVES closed ones."""
    _need(_str(closed.get("id"), _HEX32), "archive id")
    root = archive_dir(state)
    os.makedirs(root, mode=0o700, exist_ok=True)
    _need(not os.path.islink(root), "%s is a symlink" % root)
    d = os.path.join(root, closed["id"])
    os.makedirs(d, mode=0o700, exist_ok=True)
    _need(not os.path.islink(d), "%s is a symlink" % d)
    for name, data in files:
        _need(re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name) is not None and name != "request.json", "archive file %r" % name)
        write_atomic(os.path.join(d, name), data)
    write_atomic(os.path.join(d, "request.json"), dumps(closed))
    return prune(state)


def prune(state, keep=KEEP_ARCHIVES, protect=()):
    """Remove the oldest closed archives past keep. The current and an unresolved failed
    request (protect, plus whatever the owner state names) and anything not a closed
    archive of ours are never touched. Returns the ids removed."""
    root = archive_dir(state)
    protect = set(protect)
    with contextlib.suppress(StateError):
        doc = load(state)
        if doc and doc["request"]:
            protect.add(doc["request"]["id"])
    closed = []
    try:
        names = os.listdir(root)
    except OSError:
        return []
    for name in names:
        d = os.path.join(root, name)
        if not _HEX32.fullmatch(name) or name in protect or os.path.islink(d) or not os.path.isdir(d):
            continue
        try:
            data = _read_capped(os.path.join(d, "request.json"), MAX_BYTES)
            r = json.loads(data.decode("utf-8")) if data else None
        except (StateError, ValueError, UnicodeDecodeError):
            continue
        if not isinstance(r, dict) or not _num(r.get("closed_at")) or r.get("id") != name:
            continue
        closed.append((r["closed_at"], name))
    closed.sort()
    gone = []
    for _, name in closed[:max(0, len(closed) - keep)]:
        shutil.rmtree(os.path.join(root, name), ignore_errors=True)
        gone.append(name)
    return gone
