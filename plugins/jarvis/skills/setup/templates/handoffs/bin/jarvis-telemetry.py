#!/usr/bin/env python3
"""Local telemetry v1; stdlib only, Python 3.8+. Invoke with python3 -I -B.

emit accepts schema fields plus a local-only `binding` object:
  spawned_epoch: worker's ORIGINAL registry epoch in seconds (required on run.start)
  lead_generation: verified launch generation (required for non-Claude leads)
  native_session, association: local session / terminal association
  verified: true only AFTER the producer's existing lead ownership checks
  clear: true updates a verified lead's conversation, preserving its run_id
Worker registration uses source=registry; lead registration uses registry or hook
and verified=true. Callbacks cannot register workers or promote them to leads.
An initial invocation.start establishes invocation 1's generation if the registry
did not know it. Resume emits invocation.start with the same worker identity, a NEW generation and
an explicit next invocation number (or omission to allocate it). Retries of the
same generation are idempotent. Callbacks should include generation, invocation,
and original spawned_epoch when known; ambiguous callbacks remain pending.

Optional `transition`: working/PreInvocation, stop, pause, resume translates to
turn.start/end/pause/resume. Without native turn_id, allocation is under the lock.
Native turn IDs are invocation-scoped. event_id may be a UUID or digest; other
stable tokens are hashed before storage (including in the mirror). source_key +
identity + event produces a checkout-scoped deterministic ID if event_id is omitted.
emit returns a receipt_id for the spool and the final event_id (null only when a
first-ever write times out before checkout metadata exists).
Optional producer-only `limit_input`: retry_after/retryAfter (seconds, HTTP-date,
epoch seconds/ms or ISO timestamp), retry_after_ms (relative ms), resets_at/reset_at
(absolute epoch seconds/ms or timestamp), and episode_id/request_id/requestID/
requestId/event_id/id.
Only these selected fields may enter this object. It is consumed before spooling;
invalid supplied retry metadata marks quality=incomplete, never retaining raw input.
Numeric generic values below 1e9 are seconds; 1e9..1e12 are epoch seconds; larger
values are epoch ms. Reset fields avoid this ambiguity. ISO dates require a timezone;
HTTP dates use UTC when their obsolete asctime form omits it.
Never pass prompt text, raw error text, or command lines; unknown keys are rejected.

CLI read/sync/health replay spools; Python read_events is strictly read-only.
reduce_runs returns {run_id: {...}} with seconds, exact union intervals in ms,
separate cli_lifetime_sec, model_switches, limits, handoffs and coverage flags.
Bindings and append are recovered together through a durable transaction.json.
No local and machine locks overlap. No process controls, network, prices or gates.
"""
import argparse
import contextlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import errno
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid

sys.dont_write_bytecode = True
MAX_EVENT = 16384
FIELDS = "v event_id event observed_at_ms recorded_at_ms checkout_id run_id native_run invocation generation session_key turn_id parent_run_id agent provider quota_bucket model model_source role brief source source_key quality started_at_ms ended_at_ms active_sec wall_sec timing_basis outcome limit usage handoff tap activity".split()
ENUMS = {
    "event": "run.start run.end invocation.start invocation.end turn.start turn.end turn.pause turn.resume model.observed provider.limit provider.recovered usage.observed handoff.merged claude.activity tap.observed telemetry.gap".split(),
    "source": "registry hook headless watch transcript statusline merge".split(),
    "quality": "observed inferred legacy incomplete".split(),
    "role": ["lead", "worker"],
    "model_source": "launch observed legacy unknown".split(),
    "outcome": "completed failed interrupted closed lost merged superseded unknown".split(),
    "timing_basis": ["hook_turn", "cli_lifetime"],
}
SUBFIELDS = {
    "limit": "episode_id kind status_code code retry_at_ms evidence scope_model".split(),
    "usage": "scope unit_id mode input_tokens output_tokens cache_read_tokens cache_write_tokens reasoning_tokens usd usd_basis price_source complete".split(),
    "handoff": "path merge_id status review_outcome reason_code attributed_run_ids".split(),
    "tap": "received_at_ms valid_window save_status error_code".split(),
    "activity": "kind evidence_at_ms".split(),
}
SUBENUMS = {
    "limit.kind": "rate quota credits unknown".split(),
    "limit.evidence": "structured stderr screen".split(),
    "limit.code": "RESOURCE_EXHAUSTED rate_limit_exceeded insufficient_quota quota_exceeded credits_exhausted RATE_LIMITED TOO_MANY_REQUESTS UNKNOWN".split(),
    "usage.scope": "request step turn invocation session".split(),
    "usage.mode": ["delta", "cumulative"],
    "usage.usd_basis": "api_equivalent cli_reported estimated".split(),
    "handoff.status": "done partial blocked".split(),
    "handoff.review_outcome": "clean corrected escalated respawned".split(),
    "tap.save_status": "saved no-window failed".split(),
    "tap.error_code": "parse write dependency unknown".split(),
    "activity.kind": "prompt request completion heartbeat".split(),
}
NUMBERS = set("observed_at_ms recorded_at_ms invocation started_at_ms ended_at_ms status_code retry_at_ms input_tokens output_tokens cache_read_tokens cache_write_tokens reasoning_tokens received_at_ms evidence_at_ms".split())
REALS = {"active_sec", "wall_sec", "usd"}
BOOLS = {"valid_window", "complete"}
MIRRORED = {"provider.limit", "provider.recovered", "claude.activity", "tap.observed"}
BIND_FIELDS = {"spawned_epoch", "lead_generation", "native_session", "association", "verified", "clear"}
TOKEN = re.compile(r"^[A-Za-z0-9_.:@%+/-]{1,256}$")


def digest(*parts):
    return hashlib.sha256(dump(list(parts))).hexdigest()


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def loads(data):
    def reject(_):
        raise ValueError("non-finite JSON number")
    return json.loads(data, parse_constant=reject)


def integer(value):
    return type(value) is int and value >= 0


RETRY_FIELDS = ("retry_after", "retryAfter", "retry_after_ms", "resets_at", "reset_at")
EPISODE_FIELDS = ("episode_id", "request_id", "requestID", "requestId", "event_id", "id")


def parse_retry_after(value, observed_at_ms, kind="retry_after"):
    """Pure bounded Retry-After parser; None for absent, malformed or out of range.

    `kind` preserves the units of relative-ms and absolute-reset producer fields.
    The caller distinguishes absence (None) from an invalid supplied value.
    """
    if value is None or type(value) not in (str, int, float) or not integer(observed_at_ms):
        return None
    try:
        raw = value.strip() if isinstance(value, str) else value
        if isinstance(raw, str) and not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", raw):
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                dt = parsedate_to_datetime(raw)
                # HTTP's obsolete asctime form has no zone; HTTP dates mean UTC.
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
            if dt.tzinfo is None:
                return None
            at = int(dt.astimezone(timezone.utc).timestamp() * 1000)
        else:
            number = float(raw)
            if not math.isfinite(number):
                return None
            if kind == "retry_after_ms":
                at = observed_at_ms + int(number)
            elif kind in ("resets_at", "reset_at") or number >= 1e9:
                at = int(number * 1000 if abs(number) < 1e12 else number)
            else:
                at = observed_at_ms + int(number * 1000)
        return at if observed_at_ms < at <= observed_at_ms + 7 * 86400 * 1000 else None
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def limit_input(*sources):
    """Select structured retry/identity fields only, from native error envelopes.

    The returned transient object is safe to hand to emit; no message/header dump.
    Earlier (more specific) sources win; null values allow a later source to fill in.
    """
    out = {}
    def visit(obj, depth=0):
        if not isinstance(obj, dict) or depth > 4:
            return
        for key in RETRY_FIELDS + EPISODE_FIELDS:
            if obj.get(key) is not None and key not in out:
                out[key] = obj[key]
        headers = obj.get("headers")
        if isinstance(headers, dict) and "retry_after" not in out:
            for key, value in headers.items():
                if key.lower() == "retry-after" and value is not None:
                    out["retry_after"] = value
                    break
        for key in ("limit_input", "error", "data", "result", "response", "metadata"):
            visit(obj.get(key), depth + 1)
    for source in sources:
        visit(source)
    return out


def apply_limit_input(payload, supplied, now):
    """Consume producer metadata before validation, spool or diagnostic output."""
    if not isinstance(supplied, dict) or set(supplied) - set(RETRY_FIELDS + EPISODE_FIELDS):
        raise ValueError("invalid limit input fields")
    if payload.get("event") != "provider.limit":
        raise ValueError("limit input requires provider.limit")
    limit = dict(payload.get("limit") or {})
    for key in EPISODE_FIELDS:
        value = supplied.get(key)
        if isinstance(value, str) and TOKEN.fullmatch(value):
            limit["episode_id"] = value
            break
    for key in RETRY_FIELDS:
        if supplied.get(key) is not None:
            observed = payload.get("observed_at_ms")
            at = parse_retry_after(supplied[key], now if observed is None else observed, key)
            limit["retry_at_ms"] = at
            if at is None:
                payload["quality"] = "incomplete"
            break
    payload["limit"] = limit


def relative(value):
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise ValueError("expected checkout-relative path")
    if any(p in ("", ".", "..") for p in value.split("/")) or any(ord(c) < 32 for c in value):
        raise ValueError("unsafe relative path")
    return value


def scalar(key, value):
    if value is None:
        return
    if key in NUMBERS:
        if not integer(value):
            raise ValueError("invalid nonnegative integer: " + key)
    elif key in REALS:
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError("invalid nonnegative number: " + key)
    elif key in BOOLS:
        if type(value) is not bool:
            raise ValueError("invalid boolean: " + key)
    elif key in ("brief", "path"):
        relative(value)
    elif key == "attributed_run_ids":
        if not isinstance(value, list) or any(not isinstance(x, str) or not TOKEN.fullmatch(x) for x in value):
            raise ValueError("invalid attributed_run_ids")
    elif not isinstance(value, str) or not TOKEN.fullmatch(value):
        raise ValueError("invalid identifier: " + key)


def normalize(payload, now, reading=False):
    if not isinstance(payload, dict) or set(payload) - set(FIELDS):
        raise ValueError("unknown event fields")
    if payload.get("v", 1) != 1 or type(payload.get("v", 1)) is not int:
        raise ValueError("unsupported schema")
    e = dict.fromkeys(FIELDS)
    e.update(payload)
    e["v"] = 1
    if not reading:
        e["event_id"] = e["event_id"] or str(uuid.uuid4())
        e["observed_at_ms"] = now if e["observed_at_ms"] is None else e["observed_at_ms"]
        e["recorded_at_ms"] = now
        e["source"] = e["source"] or "hook"
        e["quality"] = e["quality"] or "observed"
        e["model_source"] = e["model_source"] or "unknown"
        if e["model"] == "default":
            e["model"] = None
        if e["provider"] is None:
            e["provider"] = {"claude": "anthropic", "codex": "openai", "agy": "google"}.get(e["agent"])
            if e["agent"] == "opencode" and e["model"] and "/" in e["model"]:
                e["provider"] = e["model"].split("/", 1)[0]
        if e["quota_bucket"] is None and e["provider"] and e["agent"]:
            e["quota_bucket"] = "%s:%s:default" % (e["agent"], e["provider"])
    if e["event_id"] is not None:
        scalar("event_id", e["event_id"])
        try:
            uuid.UUID(e["event_id"])
            valid_id = True
        except ValueError:
            valid_id = bool(re.fullmatch(r"[0-9a-f]{64}", e["event_id"]))
        if not valid_id:
            if reading:
                raise ValueError("event_id is not a UUID or digest")
            e["event_id"] = digest("event-id", e["event_id"])
    if e["session_key"] is not None and not re.fullmatch(r"[0-9a-f]{64}", e["session_key"]):
        raise ValueError("session_key must be a session hash")
    if e["agent"] not in (None, "claude", "codex", "agy", "opencode") and e["provider"] is not None:
        raise ValueError("unsupported agents require null provider")
    if e["provider"] is not None and not re.fullmatch(r"[A-Za-z0-9_.-]+", e["provider"]):
        raise ValueError("invalid provider")
    if e["quota_bucket"] is not None and not re.fullmatch(r"[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+", e["quota_bucket"]):
        raise ValueError("invalid quota_bucket")
    for key in ("event_id", "event", "observed_at_ms", "recorded_at_ms", "source", "quality"):
        if e[key] is None:
            raise ValueError("missing " + key)
    for key, value in e.items():
        if key == "v":
            continue
        if key in ENUMS and value is not None and value not in ENUMS[key]:
            raise ValueError("invalid " + key)
        if key in SUBFIELDS:
            if value is None:
                continue
            if not isinstance(value, dict) or set(value) - set(SUBFIELDS[key]):
                raise ValueError("invalid " + key + " object")
            obj = dict.fromkeys(SUBFIELDS[key])
            obj.update(value)
            for k, v in obj.items():
                allowed = SUBENUMS.get(key + "." + k)
                if v is not None and allowed and v not in allowed:
                    raise ValueError("invalid " + key + "." + k)
                scalar(k, v)
            e[key] = obj
        else:
            scalar(key, value)
    if e["usage"] and e["usage"]["mode"] == "delta" and not e["usage"]["unit_id"]:
        raise ValueError("usage deltas require unit_id")
    if len(dump(e)) + 1 > MAX_EVENT:
        raise ValueError("event exceeds 16 KiB")
    return e


def envelope(payload, now):
    payload = dict(payload)
    supplied = payload.pop("limit_input", None)
    if supplied is not None:
        apply_limit_input(payload, supplied, now)
    binding = payload.pop("binding", {})
    transition = payload.pop("transition", None)
    if not isinstance(binding, dict) or set(binding) - BIND_FIELDS:
        raise ValueError("invalid binding fields")
    for key, value in binding.items():
        if key == "spawned_epoch":
            if not integer(value):
                raise ValueError("spawned_epoch must be original epoch seconds")
        elif key in ("verified", "clear"):
            if type(value) is not bool:
                raise ValueError("binding flag must be boolean")
        else:
            scalar(key, value)
    if transition is not None:
        event = {"working": "turn.start", "PreInvocation": "turn.start", "stop": "turn.end", "pause": "turn.pause", "resume": "turn.resume"}.get(transition)
        if event is None or payload.get("event", event) != event:
            raise ValueError("invalid transition")
        payload["event"] = event
    local_id = not payload.get("event_id") and bool(payload.get("source_key"))
    if local_id:
        payload["event_id"] = digest(payload.get("event"), payload.get("source_key"), payload.get("run_id"), payload.get("native_run"), payload.get("generation"), payload.get("invocation"), binding)
    return {"event": normalize(payload, now), "binding": binding, "local_id": local_id}


# Paths supplied as root/home are caller-selected anchors (macOS /tmp and /var
# are aliases). Resolve those anchors once; never follow a symlink below them.
def anchor(path):
    p = Path(path).expanduser()
    if ".." in p.parts:
        raise ValueError("unsafe anchor path")
    return Path(os.path.realpath(str(p)))


def safe_path(path, create=False):
    path = Path(path)
    current = Path(path.anchor)
    for part in path.parts[1:]:
        if part in (".", ".."):
            raise ValueError("unsafe path component")
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            if not create:
                return False
            try:
                current.mkdir(mode=0o700)
            except FileExistsError:
                pass
            mode = current.lstat().st_mode
        if not stat.S_ISDIR(mode):
            raise ValueError("unsafe directory component")
    return True


def open_file(path, flags, mode=0o600):
    safe_path(Path(path).parent)
    fd = os.open(str(path), flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("expected regular telemetry file")
    return fd


def read_bytes(path):
    fd = open_file(path, os.O_RDONLY)
    with os.fdopen(fd, "rb") as f:
        return f.read()


def write_all(fd, data):
    while data:
        n = os.write(fd, data)
        if n <= 0:
            raise OSError("short write")
        data = data[n:]


def torn_tail(fd):
    """(offset after the last newline, the bytes past it), reading back from the end only as far
    as that newline: a whole ledger is megabytes, and its last row is all a crash can tear."""
    pos, tail = os.fstat(fd).st_size, b""
    while pos > 0:
        step = min(65536, pos)
        chunk = os.pread(fd, step, pos - step)
        if len(chunk) != step:
            raise OSError("short read")
        cut = chunk.rfind(b"\n") + 1
        if cut:
            return pos - step + cut, chunk[cut:] + tail
        pos, tail = pos - step, chunk + tail
    return 0, tail


def sync_dir(path):
    fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            os.fsync(fd)
            return True
        except OSError as ex:
            if ex.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EBADF):
                raise
            return False
    finally:
        os.close(fd)


def atomic(path, data):
    path = Path(path)
    safe_path(path.parent, True)
    if path.is_symlink() or (path.exists() and not stat.S_ISREG(path.lstat().st_mode)):
        raise ValueError("unsafe atomic target")
    tmp = path.parent / (".tmp-" + uuid.uuid4().hex)
    try:
        fd = open_file(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(path))
        return sync_dir(path.parent)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


@contextlib.contextmanager
def locked(directory, timeout=2.0, shared=False, create=True):
    if create:
        safe_path(directory, True)
    fd = open_file(Path(directory) / "write.lock", os.O_RDONLY if shared else os.O_RDWR | os.O_CREAT)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("telemetry lock timeout")
                time.sleep(0.01)
        yield
    finally:
        os.close(fd)


def ledger_path(root, scope="local", jarvis_home=None):
    if scope == "local":
        return anchor(root) / "handoffs" / ".jarvis" / "telemetry"
    if scope != "machine":
        raise ValueError("invalid scope")
    return anchor(jarvis_home or os.environ.get("JARVIS_HOME") or str(Path.home() / ".jarvis")) / "telemetry"


def read_rows(data, machine, coverage, errors, seen, first=1):
    """The valid, first-seen rows of whole lines of a ledger; what is wrong with the others goes in coverage and errors."""
    events = []
    for n, line in enumerate(data.split(b"\n")[:-1], first):
        try:
            raw = loads(line)
            if isinstance(raw, dict) and raw.get("v") != 1:
                coverage["unsupported"] += 1
                errors.append({"line": n, "code": "unsupported_schema"})
                continue
            if len(line) + 1 > MAX_EVENT or set(raw) != set(FIELDS):
                raise ValueError("invalid row shape")
            e = normalize(raw, 0, reading=True)
            if machine:
                validate_mirror(e)
            if e["event_id"] in seen:
                coverage["duplicates"] += 1
                continue
            seen.add(e["event_id"])
            events.append(e)
            if e["event"] == "telemetry.gap":
                coverage["gaps"] += 1
        except (ValueError, TypeError, UnicodeError):
            coverage["malformed"] += 1
            errors.append({"line": n, "code": "malformed_row"})
    return events


def scan(directory, machine=False):
    coverage = {"missing": False, "malformed": 0, "unsupported": 0, "duplicates": 0, "truncated_bytes": 0, "quarantined": 0, "gaps": 0, "pending": 0, "mirror_pending": 0, "warnings": []}
    errors = []
    try:
        data = read_bytes(directory / "events.jsonl")
    except FileNotFoundError:
        data = b""
        coverage["missing"] = True
    tail = len(data) - (data.rfind(b"\n") + 1)
    coverage["truncated_bytes"] = tail
    if tail:
        coverage["warnings"].append("crash_truncated_suffix")
        data = data[:-tail]
    events = read_rows(data, machine, coverage, errors, set())
    finish_coverage(directory, coverage)
    return {"ok": not errors, "schema": 1, "events": events, "coverage": coverage, "errors": errors}


def finish_coverage(directory, coverage):
    """What lies beside the ledger, and the warnings."""
    for folder, key in (("pending", "pending"), ("mirror-pending", "mirror_pending")):
        if safe_path(directory / folder):
            coverage[key] = len(list((directory / folder).glob("*.json")))
    try:
        coverage["quarantined"] = len(read_bytes(directory / "quarantine.log").splitlines())
    except FileNotFoundError:
        pass
    for key in ("malformed", "unsupported", "pending", "mirror_pending", "quarantined", "gaps"):
        if coverage[key]:
            coverage["warnings"].append(key)
    if (directory / "transaction.json").exists():
        coverage["warnings"].append("transaction_pending")


VIEW = "view.json"
VIEW_SCHEMA = 1            # another number: every stored view is made again
VIEW_MIN = 256 * 1024      # a ledger's rows are read whole until this many bytes are new since its view
VIEW_CHECK = 4096          # the bytes before a view's end that must still be what they were


def scan_view(directory, machine, settle, now_ms, latest):
    """scan(), for a reader whose answer needs few of a long ledger's rows. None: use scan().

    A ledger only grows, so the rows read once are kept as `settle` (events -> the ones that can
    still matter) leaves them, in view.json beside it, and later calls read only what was appended.
    `latest` gives the latest time a row speaks of: a view answers only for a now at or past all of
    them. The view is a cache: missing, odd, or of another file, it is made again from the whole ledger."""
    fd = open_file(directory / "events.jsonl", os.O_RDONLY)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if st.st_size < VIEW_MIN:
            return None
        start, view = 0, None
        counts = {"malformed": 0, "unsupported": 0, "gaps": 0}
        try:
            v = loads(read_bytes(directory / VIEW))
            at = v["at"]
            if v["schema"] == VIEW_SCHEMA and v["machine"] is machine and v["file"] == [st.st_dev, st.st_ino] \
                    and type(at) is int and VIEW_CHECK <= at <= st.st_size and type(v["latest"]) is int \
                    and isinstance(v["events"], list) and all(type(v["counts"][k]) is int for k in counts) \
                    and hashlib.sha256(os.pread(f.fileno(), VIEW_CHECK, at - VIEW_CHECK)).hexdigest() == v["check"]:
                start, view, counts = at, v, dict(v["counts"])
        except (OSError, ValueError, TypeError, KeyError):
            pass
        f.seek(start)
        data = f.read()
        tail = len(data) - (data.rfind(b"\n") + 1)
        data = data[:len(data) - tail]
        end = start + len(data)
        check = hashlib.sha256(os.pread(f.fileno(), VIEW_CHECK, max(0, end - VIEW_CHECK))).hexdigest()
    coverage = {"missing": False, "malformed": counts["malformed"], "unsupported": counts["unsupported"], "duplicates": 0,
                "truncated_bytes": tail, "quarantined": 0, "gaps": counts["gaps"], "pending": 0, "mirror_pending": 0,
                "warnings": ["crash_truncated_suffix"] if tail else []}
    old = view["events"] if view else []
    new = read_rows(data, machine, coverage, [], {e["event_id"] for e in old})
    top = max([view["latest"] if view else 0] + [latest(e) for e in new])
    events = settle(old + new)
    if end >= VIEW_CHECK and (len(data) >= VIEW_MIN or not view):
        try:
            atomic(directory / VIEW, dump({"schema": VIEW_SCHEMA, "machine": machine, "file": [st.st_dev, st.st_ino], "at": end,
                                           "check": check, "latest": top, "events": events,
                                           "counts": {k: coverage[k] for k in counts}}))
        except (OSError, ValueError):
            pass  # a cache that can't be written costs time, nothing else
    if now_ms < top:
        return None
    finish_coverage(directory, coverage)
    bad = coverage["malformed"] + coverage["unsupported"]
    return {"ok": not bad, "schema": 1, "events": events, "coverage": coverage, "errors": [{"code": "malformed_row"}] if bad else []}


def read_view(root, settle, now_ms, latest, scope="local", jarvis_home=None):
    """read_events(), its events cut to those `settle` keeps: see scan_view."""
    directory = ledger_path(root, scope, jarvis_home)
    try:
        if safe_path(directory) and (directory / "events.jsonl").exists():
            with locked(directory, shared=True, create=False):
                result = scan_view(directory, scope == "machine", settle, now_ms, latest)
            if result is not None:
                return result
    except (OSError, ValueError):
        pass  # read_events says what is wrong
    return read_events(root, scope=scope, jarvis_home=jarvis_home)


def read_events(root, scope="local", jarvis_home=None, since_ms=None, until_ms=None):
    """Read-only shared-lock snapshot; filters are inclusive epoch milliseconds."""
    directory = ledger_path(root, scope, jarvis_home)
    try:
        if not safe_path(directory) or (not (directory / "events.jsonl").exists() and not (directory / "write.lock").exists() and not (directory / "write.lock").is_symlink()):
            result = scan(directory, machine=scope == "machine")
        else:
            with locked(directory, shared=True, create=False):
                result = scan(directory, machine=scope == "machine")
        result["events"] = [e for e in result["events"] if (since_ms is None or e["observed_at_ms"] >= since_ms) and (until_ms is None or e["observed_at_ms"] <= until_ms)]
        return result
    except (OSError, ValueError) as ex:
        # Do not disclose paths or arbitrary exception text to machine readers.
        return {"ok": False, "schema": 1, "events": [], "coverage": {"warnings": ["unreadable"], "missing": False}, "errors": [{"code": "lock_timeout" if isinstance(ex, TimeoutError) else "unreadable"}]}


def gap(event, code):
    e = dict(event)
    e.update(event="telemetry.gap", run_id=None, role=None, quality="incomplete", source_key=code,
             turn_id=None, started_at_ms=None, ended_at_ms=None, active_sec=None, timing_basis=None)
    return e


def mirror_event(event):
    """Whitelist projection: arbitrary local identifiers never enter the mirror."""
    e = dict.fromkeys(FIELDS)
    for key in ("v", "event_id", "event", "observed_at_ms", "recorded_at_ms", "checkout_id", "invocation", "agent", "provider", "quota_bucket", "model", "model_source", "source", "quality"):
        e[key] = event[key]
    for key in ("run_id", "turn_id", "generation"):
        e[key] = digest(event["checkout_id"], event[key]) if event[key] is not None else None
    if event["limit"]:
        e["limit"] = dict(event["limit"])
        if e["limit"]["episode_id"]:
            e["limit"]["episode_id"] = digest(event["checkout_id"], e["limit"]["episode_id"])
    for key in ("activity", "tap"):
        e[key] = event[key]
    return normalize(e, 0, reading=True)


def validate_mirror(e):
    allowed = {"v", "event_id", "event", "observed_at_ms", "recorded_at_ms", "checkout_id", "run_id", "invocation", "turn_id", "generation", "agent", "provider", "quota_bucket", "model", "model_source", "source", "quality", "limit", "activity", "tap"}
    if e["event"] not in MIRRORED or any(value is not None for key, value in e.items() if key not in allowed):
        raise ValueError("unredacted machine event")
    if e["invocation"] is not None and not integer(e["invocation"]):
        raise ValueError("machine invocation must be an integer")
    for key in ("run_id", "turn_id", "generation"):
        if e[key] is not None and (not isinstance(e[key], str) or not re.fullmatch(r"[0-9a-f]{64}", e[key])):
            raise ValueError("machine identity must be hashed")
    if e["limit"] and e["limit"]["episode_id"] is not None and not re.fullmatch(r"[0-9a-f]{64}", e["limit"]["episode_id"]):
        raise ValueError("machine episode identity must be hashed")


class Ledger:
    def __init__(self, root, jarvis_home=None, now_ms=None, hook=False):
        self.root = anchor(root)
        self.home = jarvis_home
        self.directory = ledger_path(root)
        self.now = int(time.time() * 1000) if now_ms is None else now_ms
        self.timeout = 0.25 if hook else 2.0
        self.warnings = []

    def put(self, path, value):
        if not atomic(path, dump(value)):
            self.warnings.append("directory_fsync_unsupported")

    def spool(self, env):
        # File names never contain producer-chosen identifiers or path separators.
        self.put(self.directory / "pending" / (digest(env["event"]["event_id"]) + ".json"), env)

    def metadata(self):
        path = self.directory / "checkout.json"
        try:
            checkout = loads(read_bytes(path))
            uuid.UUID(checkout["checkout_id"])
            if checkout["schema"] != 1 or not integer(checkout["created_at_ms"]):
                raise ValueError("invalid checkout metadata")
        except FileNotFoundError:
            checkout = {"schema": 1, "checkout_id": str(uuid.uuid4()), "created_at_ms": self.now}
            self.put(path, checkout)
        try:
            bindings = loads(read_bytes(self.directory / "bindings.json"))
            if bindings["schema"] != 1 or not isinstance(bindings["runs"], dict):
                raise ValueError("invalid bindings")
        except FileNotFoundError:
            bindings = {"schema": 1, "runs": {}, "lead": None}
        return checkout["checkout_id"], bindings

    def append(self, directory, events):
        fd = open_file(directory / "events.jsonl", os.O_RDWR | os.O_APPEND | os.O_CREAT)
        try:
            end, tail = torn_tail(fd)
            if tail:
                # Only a hash and byte count: even damaged local input may contain secrets.
                diag = {"at_ms": self.now, "bytes": len(tail), "sha256": hashlib.sha256(tail).hexdigest()}
                qfd = open_file(directory / "quarantine.log", os.O_WRONLY | os.O_APPEND | os.O_CREAT)
                try:
                    write_all(qfd, dump(diag) + b"\n")
                    os.fsync(qfd)
                finally:
                    os.close(qfd)
                os.ftruncate(fd, end)
            for event in events:
                row = dump(event) + b"\n"
                if len(row) > MAX_EVENT:
                    raise ValueError("event exceeds 16 KiB")
                write_all(fd, row)
            os.fsync(fd)
            return os.fstat(fd).st_size
        finally:
            os.close(fd)

    def known_ids(self, state):
        """Every event id already consumed. bindings.json holds them all as of the ledger size
        it names, so the ledger (which only grows) is parsed again only when that size is not
        the file's: a ledger from before the size was kept, or one something else wrote to."""
        ids, size = state.get("processed_ids"), state.get("ledger_size")
        if isinstance(ids, list) and integer(size):
            try:
                fd = open_file(self.directory / "events.jsonl", os.O_RDONLY)
            except FileNotFoundError:
                pass
            else:
                try:
                    if os.fstat(fd).st_size == size:
                        return set(ids)
                finally:
                    os.close(fd)
        # Suppressed duplicate transitions must also stay consumed: a delayed
        # retry after stop must not become a new turn merely because idle.
        return {e["event_id"] for e in scan(self.directory)["events"]} | set(ids or [])

    def finish_transaction(self):
        path = self.directory / "transaction.json"
        try:
            tx = loads(read_bytes(path))
        except FileNotFoundError:
            return
        events = [normalize(e, 0, reading=True) for e in tx["events"]]
        size = self.append(self.directory, events)
        self.put(self.directory / "bindings.json", dict(tx["bindings"], ledger_size=size))
        for e in events:
            if e["event"] in MIRRORED:
                self.put(self.directory / "mirror-pending" / (digest(e["event_id"]) + ".json"), mirror_event(e))
        for name in tx["consumed"]:
            if not re.fullmatch(r"[0-9a-f]{64}\.json", name):
                raise ValueError("invalid pending filename")
            try:
                (self.directory / "pending" / name).unlink()
            except FileNotFoundError:
                pass
        sync_dir(self.directory / "pending")
        path.unlink()
        sync_dir(self.directory)

    def register(self, event, binding, state):
        e = event
        runs = state["runs"]
        role = e["role"]
        if role == "worker":
            if e["source"] != "registry" or not e["native_run"] or "spawned_epoch" not in binding:
                return None, [gap(e, "invalid_worker_registration")]
            start = binding["spawned_epoch"] * 1000
            key = ["worker", e["native_run"], binding["spawned_epoch"]]
        elif role == "lead":
            if not binding.get("verified") or e["source"] not in ("registry", "hook") or not e["agent"]:
                return None, [gap(e, "unverified_lead")]
            if any(r["role"] == "worker" and (
                    (e["native_run"] and r["native_run"] == e["native_run"]) or
                    (binding.get("native_session") and r.get("native_session") == binding["native_session"]) or
                    (binding.get("association") and r["native_run"] == binding["association"])) for r in runs.values()):
                return None, [gap(e, "worker_cannot_bind_lead")]
            current = runs.get(state.get("lead"))
            if binding.get("clear"):
                if not current or current["agent"] != e["agent"] or (e["run_id"] and e["run_id"] != current["run_id"]) or binding.get("association") != current.get("association") or binding.get("lead_generation") != current.get("lead_generation"):
                    return None, [gap(e, "invalid_clear_association")]
                if binding.get("native_session"):
                    current["native_session"] = binding["native_session"]
                return current, []
            if e["agent"] == "claude":
                if not binding.get("native_session") or not binding.get("association"):
                    return None, [gap(e, "missing_lead_association")]
                if current and current["agent"] == "claude" and current.get("ended_ms") is None and current.get("association") == binding["association"] and current.get("native_session") == binding["native_session"]:
                    return current, []
                key = ["lead", e["agent"], binding["association"], binding["native_session"]]
            else:
                if not binding.get("lead_generation"):
                    return None, [gap(e, "missing_lead_generation")]
                key = ["lead", e["agent"], binding["lead_generation"]]
            start = e["started_at_ms"] if e["started_at_ms"] is not None else e["observed_at_ms"]
        else:
            return None, [gap(e, "missing_registration_role")]
        run_id = str(uuid.uuid5(uuid.UUID(e["checkout_id"]), digest(key)))
        if e["run_id"] and e["run_id"] != run_id:
            return None, [gap(e, "identity_mismatch")]
        if run_id in runs:
            return runs[run_id], []
        extra = []
        if role == "lead" and state.get("lead"):
            old = runs[state["lead"]]
            if start < old["spawn_ms"]:
                return None, [gap(e, "late_lead_generation")]
            if old.get("ended_ms") is None:
                end = dict(old["start_event"])
                end.update(event="run.end", event_id=digest("superseded", old["run_id"], run_id), observed_at_ms=e["observed_at_ms"], recorded_at_ms=self.now, ended_at_ms=e["observed_at_ms"], outcome="superseded", quality="incomplete")
                old["ended_ms"] = e["observed_at_ms"]
                extra.append(end)
        record = {k: e[k] for k in ("native_run", "role", "agent", "provider", "model", "model_source", "quota_bucket", "brief")}
        record.update(binding)
        record.update(run_id=run_id, spawn_ms=start, ended_ms=None, invocation=e["invocation"] or 1,
                      generation=e["generation"] or binding.get("lead_generation"), invocations={}, turns={}, sequence=0)
        record["invocations"][str(record["invocation"])] = record["generation"]
        e["generation"] = record["generation"]
        e.update(run_id=run_id, invocation=record["invocation"], started_at_ms=start)
        if binding.get("native_session"):
            e["session_key"] = digest(e["agent"], binding["native_session"])
        record["start_event"] = dict(e)
        runs[run_id] = record
        if role == "lead":
            state["lead"] = run_id
        return record, extra + [e]

    def resolve(self, e, b, state):
        candidates, ended = [], []
        for r in state["runs"].values():
            if e["run_id"] and r["run_id"] != e["run_id"]:
                continue
            if not e["run_id"] and not any((e["native_run"], b.get("native_session"), b.get("lead_generation"))):
                continue
            if e["native_run"] and r["native_run"] != e["native_run"]:
                continue
            if e["agent"] and r["agent"] != e["agent"]:
                continue
            if e["role"] and r["role"] != e["role"]:
                continue
            if "spawned_epoch" in b and r.get("spawned_epoch") != b["spawned_epoch"]:
                continue
            if b.get("lead_generation") and r.get("lead_generation") != b["lead_generation"]:
                continue
            if b.get("native_session") and r.get("native_session") and r["native_session"] != b["native_session"]:
                continue
            if r["spawn_ms"] > e["observed_at_ms"] + 2000:
                continue
            if r["ended_ms"] is not None and e["observed_at_ms"] > r["ended_ms"] + 2000:
                if e["event"] == "run.end":  # merged, then closed: bind_event drops the second end
                    ended.append(r)
                continue
            candidates.append(r)
        if not candidates and len(ended) == 1:
            candidates = ended
        if len(candidates) != 1:
            return None, "ambiguous_binding" if candidates else "unbound"
        r = candidates[0]
        if r["role"] == "lead" and r["run_id"] != state.get("lead"):
            return None, "late_generation"
        if e["event"] != "invocation.start":
            if e["generation"] and e["generation"] in r["invocations"].values() and e["generation"] != r["generation"]:
                return None, "late_generation"
            if e["invocation"] is not None and e["invocation"] < r["invocation"]:
                return None, "late_invocation"
            if e["invocation"] is not None and e["invocation"] > r["invocation"]:
                return None, "unbound"
            # Generation-less terminal/legacy events can bind without a headless
            # invocation. A generation-bearing callback must wait for its start.
            if e["generation"] and (r["generation"] is None or e["generation"] not in r["invocations"].values()):
                return None, "unbound"
        return r, None

    def bind_event(self, e, b, r):
        for k in ("run_id", "native_run", "role", "agent", "brief"):
            e[k] = r[k]
        for k in ("provider", "model", "model_source", "quota_bucket"):
            if e[k] is None or (k == "model_source" and e[k] == "unknown"):
                e[k] = r[k]
        if b.get("native_session") and not r.get("native_session"):
            r["native_session"] = b["native_session"]
        if r.get("native_session"):
            e["session_key"] = digest(r["agent"], r["native_session"])
        if e["event"] == "invocation.start":
            # A generation, rather than a callback count, identifies each resume.
            generations = r["invocations"]
            started = r.setdefault("invocation_started", [])
            known = next((int(i) for i, gen in generations.items() if gen == e["generation"]), None)
            inv = e["invocation"] or known or (r["invocation"] if r["generation"] is None else r["invocation"] + 1)
            if not e["generation"] or (known is not None and (known != r["invocation"] or inv != known)):
                return [gap(e, "invalid_resume")]
            if known is not None and str(inv) in started:
                return []
            if known is None and inv != r["invocation"] + 1 and not (inv == r["invocation"] and r["generation"] is None):
                return [gap(e, "invalid_resume")]
            r.update(invocation=inv, generation=e["generation"])
            generations[str(inv)] = e["generation"]
            started.append(str(inv))
        e["invocation"] = r["invocation"]
        e["generation"] = r["generation"]
        if e["event"] == "model.observed":
            for key in ("model", "model_source", "provider", "quota_bucket"):
                r[key] = e[key]
        if e["event"] == "run.end":
            if r["ended_ms"] is not None:
                return []
            r["ended_ms"] = e["ended_at_ms"] if e["ended_at_ms"] is not None else e["observed_at_ms"]
        if e["event"].startswith("turn."):
            e["timing_basis"] = "hook_turn"
            inv = str(e["invocation"])
            turns = r["turns"].setdefault(inv, {"current": None, "states": {}, "started": [], "stopped": False, "orphan_status": None})
            native = e["turn_id"]
            kind = e["event"]
            if native is None:
                if kind == "turn.start" and turns["current"]:
                    return []
                if kind == "turn.start":
                    r["sequence"] += 1
                    turns["current"] = "local-%d" % r["sequence"]
                native = turns["current"]
                if not native:
                    if kind == "turn.end" and not turns["stopped"]:
                        turns["stopped"] = True
                        e["quality"] = "incomplete"
                        return [e]
                    if kind in ("turn.pause", "turn.resume") and turns["orphan_status"] != kind:
                        turns["orphan_status"] = kind
                        e["quality"] = "incomplete"
                        return [e]
                    return []
                e["turn_id"] = native
            old = turns["states"].get(native)
            if kind == "turn.start" and native in turns["started"]:
                return []
            target = {"turn.start": "working", "turn.end": "stopped", "turn.pause": "paused", "turn.resume": "working"}[kind]
            if (kind == "turn.start" and old in ("working", "paused")) or (kind != "turn.start" and old == target):
                return []
            # A stop arriving first is retained; its later native start pairs in reduction.
            turns["states"][native] = target
            if kind == "turn.start":
                turns["started"].append(native)
                if old == "stopped":
                    turns["states"][native] = "stopped"
                else:
                    turns["current"] = native
                    turns["stopped"] = False
                    turns["orphan_status"] = None
            elif kind == "turn.end":
                if turns["current"] == native:
                    turns["current"] = None
                turns["stopped"] = True
            e["timing_basis"] = "hook_turn"
        return [e]

    def replay(self):
        d = self.directory
        safe_path(d, True)
        safe_path(d / "pending", True)
        safe_path(d / "mirror-pending", True)
        try:
            with locked(d, self.timeout):
                self.finish_transaction()
                checkout_id, state = self.metadata()
                existing = self.known_ids(state)
                pending = []
                for path in sorted((d / "pending").glob("*.json")):
                    try:
                        env = loads(read_bytes(path))
                        e = normalize(env["event"], 0, reading=True)
                        # Revalidate metadata from a spooled envelope, too.
                        local_id = env.get("local_id", False)
                        if type(local_id) is not bool:
                            raise ValueError("invalid local identity flag")
                        env = envelope(dict(e, binding=env.get("binding", {})), e["recorded_at_ms"])
                        if local_id:
                            env["event"]["event_id"] = digest(checkout_id, e["event_id"])
                        env["event"]["checkout_id"] = checkout_id
                        pending.append((path, env))
                    except (ValueError, KeyError, TypeError, UnicodeError):
                        self.warnings.append("invalid_pending")
                # Launches must exist before callbacks are reconciled, regardless of
                # directory ordering. Chronological registrations preserve supersession.
                pending.sort(key=lambda p: ({"run.start": 0, "invocation.start": 1}.get(p[1]["event"]["event"], 2), p[1]["event"]["observed_at_ms"], p[0].name))
                rows, consumed = [], []
                for path, env in pending:
                    e, b = env["event"], env["binding"]
                    if e["event_id"] in existing:
                        consumed.append(path.name)
                        continue
                    if e["event"] == "run.start":
                        _, additions = self.register(e, b, state)
                    else:
                        record, problem = self.resolve(e, b, state)
                        if record:
                            additions = self.bind_event(e, b, record)
                        elif problem in ("late_generation", "late_invocation"):
                            additions = [gap(e, problem)]
                        elif any((e["run_id"], e["native_run"], b.get("native_session"), b.get("lead_generation"))):
                            if self.now - e["observed_at_ms"] < 300000:
                                continue
                            additions = [gap(e, problem)]
                        else:
                            e.update(run_id=None, role=None)
                            additions = [e]
                    rows.extend(additions)
                    existing.add(e["event_id"])
                    consumed.append(path.name)
                # Re-normalize after binding expands the row (size limit still applies).
                rows = [normalize(e, 0, reading=True) for e in rows]
                state["processed_ids"] = sorted(existing | {e["event_id"] for e in rows})
                self.put(d / "transaction.json", {"events": rows, "bindings": state, "consumed": consumed})
                self.finish_transaction()
        except TimeoutError:
            self.warnings.append("local_lock_timeout")
            return
        self.replay_mirror()

    def replay_mirror(self):
        # Called ONLY after releasing the local lock. Multiple replayers may race;
        # atomic spools and event_id dedup make append-before-unlink retry harmless.
        d = ledger_path(self.root, "machine", self.home)
        try:
            paths = list((self.directory / "mirror-pending").glob("*.json"))
            if not paths and not d.exists():
                return
            safe_path(d / "pending", True)
            copied = []
            for path in paths:
                try:
                    e = normalize(loads(read_bytes(path)), 0, reading=True)
                    validate_mirror(e)
                except FileNotFoundError:
                    continue
                except (OSError, ValueError, TypeError, KeyError):
                    self.warnings.append("invalid_mirror_pending")
                    continue
                self.put(d / "pending" / path.name, e)
                copied.append(path)
            with locked(d, self.timeout):
                spool, rows = [], []
                for path in sorted((d / "pending").glob("*.json")):
                    try:
                        e = normalize(loads(read_bytes(path)), 0, reading=True)
                        validate_mirror(e)
                    except FileNotFoundError:
                        continue
                    except (OSError, ValueError, TypeError, KeyError):
                        self.warnings.append("invalid_mirror_pending")
                        continue
                    rows.append(e)
                    spool.append(path)
                self.append(d, rows)
                for path in spool:
                    path.unlink()
                sync_dir(d / "pending")
            for path in copied:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
            sync_dir(self.directory / "mirror-pending")
        except (OSError, ValueError, TypeError, KeyError):
            self.warnings.append("mirror_unavailable")

    def emit(self, payload):
        env = envelope(payload, self.now)
        self.spool(env)
        self.replay()
        receipt = env["event"]["event_id"]
        event_id = receipt
        if env["local_id"]:
            try:
                checkout = loads(read_bytes(self.directory / "checkout.json"))
                event_id = digest(checkout["checkout_id"], receipt)
            except FileNotFoundError:
                event_id = None  # A first-ever hook timed out before checkout creation.
        result = {"ok": True, "schema": 1, "event_id": event_id, "receipt_id": receipt, "warnings": sorted(set(self.warnings))}
        result["pending"] = (self.directory / "pending" / (digest(receipt) + ".json")).exists()
        return result

    def unconsumed(self):
        """spool, less the envelopes already consumed: most run records ended long ago, and each
        one spooled again costs two fsyncs only for replay to drop it. Without readable metadata
        everything is spooled, and replay decides. Reads only: a new ledger's checkout id is
        made under the lock, by replay."""
        if not (self.directory / "bindings.json").exists():
            return self.spool
        try:
            checkout_id, state = self.metadata()
            seen = set(state.get("processed_ids", []))
        except (OSError, ValueError, KeyError, TypeError):
            return self.spool

        def fresh(env):
            if not (env["local_id"] and digest(checkout_id, env["event"]["event_id"]) in seen):
                self.spool(env)
        return fresh

    def waiting(self):
        """Is there anything for replay to do? A ledger not made yet counts."""
        d = self.directory
        if not (d / "bindings.json").exists() or (d / "transaction.json").exists():
            return True
        dirs = [d / "pending", d / "mirror-pending", ledger_path(self.root, "machine", self.home) / "pending"]
        return any(safe_path(p) and next(p.glob("*.json"), None) is not None for p in dirs)

    def sync_runs(self):
        directory = self.root / "handoffs" / ".jarvis" / "runs"
        imported = 0
        fresh = self.unconsumed()
        if safe_path(directory):
            for path in sorted(directory.iterdir()):
                if not re.fullmatch(r"[A-Za-z0-9_%.-]+", path.name) or path.name.startswith("."):
                    continue
                try:
                    record = {}
                    for line in read_bytes(path).decode("utf-8").splitlines():
                        k, sep, v = line.partition(": ")
                        if sep and k not in record:
                            record[k] = v
                    spawned = int(record["spawned"])
                    if spawned < 0:
                        raise ValueError("invalid spawn")
                    common = {"native_run": path.name, "agent": record.get("agent") or None, "role": "worker", "brief": record.get("brief") or None,
                              "model": record.get("model") or None, "model_source": "legacy", "source": "registry", "quality": "legacy",
                              "binding": {"spawned_epoch": spawned}, "invocation": 1}
                    start = dict(common, event="run.start", observed_at_ms=spawned * 1000, source_key=digest("legacy-start", path.name, spawned))
                    fresh(envelope(start, self.now))
                    if record.get("state") in ("merged", "closed", "lost") and record.get("ended", "").isdigit():
                        outcome = record.get("outcome")
                        if outcome not in ENUMS["outcome"]:
                            outcome = record["state"]
                        ended = int(record["ended"]) * 1000
                        end = dict(common, invocation=None, event="run.end", observed_at_ms=ended, ended_at_ms=ended, outcome=outcome,
                                   source_key=digest("legacy-end", path.name, spawned, ended, record["state"]))
                        fresh(envelope(end, self.now))
                    imported += 1
                except (OSError, ValueError, KeyError, UnicodeError):
                    self.warnings.append("invalid_run_record")
        if self.waiting():
            self.replay()
        return {"ok": True, "schema": 1, "records": imported, "warnings": sorted(set(self.warnings))}


def union_intervals(intervals):
    merged = []
    for start, end in sorted(intervals):
        if end < start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def reduce_runs(events, cutoff_ms=None):
    """Pure reduction. Unknown measurements stay None; zero means measured zero.

    `active_sec`/`hook_turn_sec` are the union of observed working intervals,
    possibly a lower bound (see coverage). CLI lifetime is always separate.
    Open intervals stop at their last positive evidence, never at report time.
    A pause with no explicit resume makes subsequent work unknown.
    """
    cutoff = int(time.time() * 1000) if cutoff_ms is None else cutoff_ms
    groups, seen = {}, set()
    for raw in events:
        e = normalize(raw, 0, reading=True)
        if e["event_id"] in seen or e["observed_at_ms"] > cutoff:
            continue
        seen.add(e["event_id"])
        attributed = {e["run_id"]} if e["run_id"] else set()
        if e["event"] == "handoff.merged" and e["handoff"]:
            attributed.update(e["handoff"]["attributed_run_ids"] or [])
        for run_id in attributed:
            groups.setdefault(run_id, []).append(e)
    result = {}
    for run_id, rows in groups.items():
        rows.sort(key=lambda e: (e["observed_at_ms"], e["recorded_at_ms"]))
        flags, intervals, turns, cli, models, limits, handoffs = set(), [], {}, {}, [], [], []
        starts = [e["started_at_ms"] if e["started_at_ms"] is not None else e["observed_at_ms"] for e in rows if e["event"] == "run.start"]
        ends = [e["ended_at_ms"] if e["ended_at_ms"] is not None else e["observed_at_ms"] for e in rows if e["event"] == "run.end"]
        ends = [at for at in ends if at <= cutoff]
        start, end = min(starts) if starts else None, min(ends) if ends else None
        if start is None:
            flags.add("missing_run_start")
        if end is not None and start is not None and end < start:
            flags.add("clock_regression")
        positive = [(e["invocation"], e["turn_id"], e["activity"]["evidence_at_ms"]) for e in rows if e["activity"] and e["activity"]["kind"] in ("request", "completion", "heartbeat") and e["activity"]["evidence_at_ms"] is not None and e["activity"]["evidence_at_ms"] <= cutoff]
        last_model = None
        merge_ids = set()
        for e in rows:
            if e["quality"] in ("legacy", "incomplete"):
                flags.add(e["quality"])
            if e["event"] == "telemetry.gap":
                flags.add("telemetry_gap")
            if e["timing_basis"] == "cli_lifetime" and e["active_sec"] is not None:
                if e["invocation"] is None:
                    flags.add("unattributed_invocation")
                else:
                    cli[e["invocation"]] = e["active_sec"]
            if e["model"] and e["model"] != last_model:
                models.append({"at_ms": e["observed_at_ms"], "model": e["model"], "model_source": e["model_source"]})
                last_model = e["model"]
            if e["event"] in ("provider.limit", "provider.recovered"):
                limits.append(e)
            if e["event"] == "handoff.merged" and e["handoff"]:
                key = e["handoff"]["merge_id"] or e["event_id"]
                if key not in merge_ids:
                    handoffs.append(e["handoff"])
                    merge_ids.add(key)
            if e["event"].startswith("turn."):
                if e["turn_id"] is None:
                    flags.add("missing_turn_identity")
                    continue
                turns.setdefault((e["invocation"], e["turn_id"]), []).append(e)
        for key, turn in turns.items():
            def turn_order(e):
                field = {"turn.start": "started_at_ms", "turn.end": "ended_at_ms"}.get(e["event"], "observed_at_ms")
                at = e[field] if e[field] is not None else e["observed_at_ms"]
                return (at, {"turn.start": 0, "turn.pause": 1, "turn.resume": 2, "turn.end": 3}[e["event"]], e["recorded_at_ms"])
            turn.sort(key=turn_order)
            # Native stop-before-start arrival is fine when timestamps still pair.
            ts = [e["started_at_ms"] if e["started_at_ms"] is not None else e["observed_at_ms"] for e in turn if e["event"] == "turn.start"]
            te = [e["ended_at_ms"] if e["ended_at_ms"] is not None else e["observed_at_ms"] for e in turn if e["event"] == "turn.end"]
            if ts and te and min(te) < min(ts):
                flags.add("clock_regression")
            working, paused, closed, has_start = None, False, False, False
            for e in turn:
                kind, at = e["event"], e["observed_at_ms"]
                if kind == "turn.start":
                    if has_start:
                        continue
                    has_start = True
                    working = e["started_at_ms"] if e["started_at_ms"] is not None else at
                    if closed:
                        flags.add("clock_regression")
                        working = None
                elif kind == "turn.pause":
                    if working is not None:
                        if at >= working:
                            intervals.append([working, min(at, cutoff)])
                        else:
                            flags.add("clock_regression")
                    else:
                        flags.add("missing_turn_start")
                    working, paused = None, True
                elif kind == "turn.resume":
                    if paused:
                        working, paused = at, False
                    elif working is None:
                        flags.add("missing_pause")
                        working = at
                elif kind == "turn.end":
                    at = e["ended_at_ms"] if e["ended_at_ms"] is not None else at
                    if working is not None:
                        if at >= working:
                            intervals.append([working, min(at, cutoff)])
                        else:
                            flags.add("clock_regression")
                    elif not paused and not closed:
                        flags.add("missing_turn_start")
                    if paused:
                        flags.add("missing_resume")
                    working, closed = None, True
            if paused:
                flags.add("missing_resume")
            if not closed:
                flags.add("missing_turn_close")
                if working is not None:
                    # Evidence for another invocation or turn cannot extend this one.
                    invocation_end = [e["observed_at_ms"] for e in rows if e["event"] == "invocation.end" and e["invocation"] == key[0]]
                    bound = min([cutoff] + ([end] if end is not None else []) + invocation_end)
                    evidence = [at for inv, turn_id, at in positive if inv == key[0] and turn_id in (None, key[1]) and working <= at <= bound]
                    evidence += [e["observed_at_ms"] for e in rows if e["event"] in ("turn.start", "turn.resume") and e["invocation"] == key[0] and e["turn_id"] == key[1] and working <= e["observed_at_ms"] <= bound]
                    intervals.append([working, max(evidence + [working])])
        merged = union_intervals(intervals)
        active = sum(b - a for a, b in merged) / 1000.0 if merged else None
        if not turns:
            flags.add("turns_unavailable")
        if not models:
            flags.add("model_unknown")
        if end is None:
            flags.add("open_run")
        base = next((e for e in rows if e["event"] == "run.start"), rows[0])
        result[run_id] = {"run_id": run_id, "checkout_id": base["checkout_id"], "role": base["role"], "agent": base["agent"], "provider": base["provider"], "brief": base["brief"],
                          "started_at_ms": start, "ended_at_ms": end, "open": end is None,
                          "wall_sec": max(0, min(cutoff, end if end is not None else cutoff) - start) / 1000.0 if start is not None else None,
                          "working_intervals": merged, "active_sec": active, "hook_turn_sec": active,
                          "cli_lifetime_sec": sum(cli.values()) if cli else None,
                          "cli_lifetime_by_invocation": cli, "model_switches": models, "limits": limits, "handoffs": handoffs,
                          "coverage": sorted(flags)}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("emit", "sync-runs", "read", "health"))
    parser.add_argument("--root", required=True)
    parser.add_argument("--home")
    parser.add_argument("--hook", action="store_true")
    parser.add_argument("--now-ms", type=int)
    parser.add_argument("--scope", choices=("local", "machine"), default="local")
    parser.add_argument("--since-ms", type=int)
    parser.add_argument("--until-ms", type=int)
    parser.add_argument("--event", choices=ENUMS["event"])
    args = parser.parse_args(argv)
    try:
        for value in (args.now_ms, args.since_ms, args.until_ms):
            if value is not None and value < 0:
                raise ValueError("negative timestamp")
        ledger = Ledger(args.root, args.home, args.now_ms, args.hook)
        if args.command == "emit":
            # Metadata is bounded as well; no unbounded stdin in hook workers.
            data = sys.stdin.buffer.read(MAX_EVENT * 2 + 1)
            if len(data) > MAX_EVENT * 2:
                raise ValueError("payload exceeds 32 KiB")
            result = ledger.emit(loads(data))
        elif args.command == "sync-runs":
            result = ledger.sync_runs()
        else:
            ledger.replay()
            if args.command == "health":
                local = read_events(args.root, jarvis_home=args.home)
                machine = read_events(args.root, "machine", args.home)
                result = {"ok": local["ok"] and machine["ok"] and not ledger.warnings, "schema": 1,
                          "local": {"coverage": local["coverage"], "errors": local["errors"]},
                          "mirror": {"coverage": machine["coverage"], "errors": machine["errors"]}}
            else:
                result = read_events(args.root, args.scope, args.home, args.since_ms, args.until_ms)
                if args.event:
                    result["events"] = [e for e in result["events"] if e["event"] == args.event]
            result["warnings"] = sorted(set(ledger.warnings))
        print(dump(result).decode("utf-8"))
        return 0
    except (OSError, ValueError, KeyError, TypeError, UnicodeError) as ex:
        # Ordinary commands diagnose; shell hook adapter suppresses all output.
        print(dump({"ok": False, "schema": 1, "error": "io_error" if isinstance(ex, OSError) else "invalid_input", "detail": str(ex) if not isinstance(ex, OSError) else None}).decode("utf-8"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
