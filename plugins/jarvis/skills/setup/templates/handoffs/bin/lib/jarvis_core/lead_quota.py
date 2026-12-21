"""Quota policy for automatic lead failover between agy and Claude (lead_state.py holds the
owner state it decides on). Pure and local: it reads cached quota files and the provider
ledger, never runs agy or Claude, never refreshes a reading, and launches nothing.

  Settings        the JARVIS_LEAD_HANDOVER_* / JARVIS_LEAD_FAILOVER_* block, validated from
                  raw values (defaults.sh is the source; minimal configs still validate)
  observations    {agent, observed_at, five_hour_remaining, seven_day_remaining, valid_5h,
                  valid_7d, band, limited, coverage, reason, digest}: epoch seconds,
                  remaining percent in [0,100], never rounded before a comparison
  policy          classify the source, admit the target, open/rearm depletion episodes,
                  decide none / hold / request
  BoundedJob      the one way to run the reader off the watcher's tick: a child in its own
                  session, a deadline on an injected clock, output capped, reaped on stop
                  (job_env gives it the watcher's context; valid_snapshot checks its answer)
  read_limit      lead-limit as a record, for bound_limit

Run as a script (`python3 -I -B lead_quota.py snapshot --now N`) it prints one JSON snapshot
of both agents' observations and provider health: what a BoundedJob runs."""
import hashlib
import json
import math
import os
import re
import selectors
import signal
import subprocess
import sys
import time
from datetime import datetime

if __name__ == "__main__":  # run as a script: lib/ is where jarvis_core lives
    sys.dont_write_bytecode = True
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jarvis_core import lead_state  # noqa: E402

CLAUDE_MODEL = "claude-opus-5-5"
CLAUDE_EFFORT = "high"
AGY_MODEL = "gemini-helium-high"
PROVIDERS = {"claude": "anthropic", "agy": "google"}
AGY_FRESH_S = 60 * 60          # jarvis-provider.py's AGY_FRESH, in seconds
QUOTA_MAX = 64 * 1024          # one quota file, read at most
RESULT_MAX = 64 * 1024         # one normalized snapshot
JOB_SEC = 2.0                  # the reader's deadline
CACHE_SEC = 15                 # a snapshot is reused this long
RECOVERY_GAP_S = 60            # two recovery observations at least this far apart
_INTV = re.compile(r"[0-9]{1,6}")
_MODEL = re.compile(r"[a-z0-9._:-]{1,100}")

# name: (default, low, high)
NUMBERS = {"JARVIS_LEAD_HANDOVER_PCT": (5, 0, 50), "JARVIS_LEAD_HANDOVER_COOLDOWN_MIN": (60, 1, 10080),
           "JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT": (10, 1, 49), "JARVIS_LEAD_HANDOVER_GRACE_SEC": (120, 10, 600),
           "JARVIS_LEAD_HANDOVER_READY_SEC": (90, 10, 600), "JARVIS_LEAD_HANDOVER_STALE_MIN": (20, 1, 60)}


def _num(v):
    """A finite JSON number: never a bool, NaN or infinity."""
    return type(v) in (int, float) and math.isfinite(v)


# ---------------------------------------------------------------- settings

def check_target(agent, model, effort):
    """A failover target's (model, effort) with defaults filled in, or ValueError. Fable never
    runs Jarvis; a Claude model never goes to agy nor the reverse."""
    if agent not in ("claude", "agy"):
        raise ValueError("failover agent %r: claude or agy" % agent)
    if "fable" in (model or "").lower():
        raise ValueError("JARVIS_LEAD_FAILOVER_MODEL=%s: Fable never runs Jarvis" % model)
    if model and not _MODEL.fullmatch(model):
        raise ValueError("JARVIS_LEAD_FAILOVER_MODEL=%s: one model id, lower case" % model)
    if agent == "claude":
        if model and not model.startswith("claude-"):
            raise ValueError("JARVIS_LEAD_FAILOVER_MODEL=%s is not a Claude model" % model)
        if effort not in ("", "low", "medium", "high"):
            raise ValueError("JARVIS_LEAD_FAILOVER_EFFORT=%s: low, medium or high" % effort)
        return model or CLAUDE_MODEL, effort or CLAUDE_EFFORT
    if model.startswith("claude-"):
        raise ValueError("JARVIS_LEAD_FAILOVER_MODEL=%s is a Claude model, not agy's" % model)
    if effort:
        raise ValueError("JARVIS_LEAD_FAILOVER_EFFORT=%s: agy takes none (its effort is in the model id)" % effort)
    return model or AGY_MODEL, ""


class Settings:
    """The handover block. error says why automatic requests are off when it is invalid; an
    in-progress transition keeps the settings saved in its request (from_saved)."""

    def __init__(self, pct=5, agent="auto", model="", effort="", cooldown_min=60, hysteresis=10, grace_sec=120,
                 ready_sec=90, stale_min=20, claude_stale_min=30, error=""):
        self.pct, self.agent, self.model, self.effort = pct, agent, model, effort
        self.cooldown_min, self.hysteresis, self.grace_sec, self.ready_sec = cooldown_min, hysteresis, grace_sec, ready_sec
        self.stale_min, self.claude_stale_min, self.error = stale_min, claude_stale_min, error

    @property
    def enabled(self):
        return not self.error and self.pct > 0 and self.agent != "none"

    @property
    def floor(self):
        """A target must be above this in both windows; a depleted source must be too, to rearm."""
        return self.pct + self.hysteresis

    @classmethod
    def from_raw(cls, raw):
        """raw(name, default) -> str, as Config.raw. Never raises: an invalid block comes back
        with error set and automatic requests off."""
        vals = {}
        try:
            for name, (default, lo, hi) in NUMBERS.items():
                s = (raw(name, str(default)) or str(default)).strip()
                if not _INTV.fullmatch(s) or not lo <= int(s) <= hi:
                    raise ValueError("%s=%s: give a whole number %d-%d" % (name, s, lo, hi))
                vals[name] = int(s)
            pct, hyst = vals["JARVIS_LEAD_HANDOVER_PCT"], vals["JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT"]
            if pct + hyst >= 100:
                raise ValueError("JARVIS_LEAD_HANDOVER_PCT + JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT must stay below 100")
            agent = (raw("JARVIS_LEAD_FAILOVER_AGENT", "auto") or "auto").strip()
            model = (raw("JARVIS_LEAD_FAILOVER_MODEL", "") or "").strip()
            effort = (raw("JARVIS_LEAD_FAILOVER_EFFORT", "") or "").strip()
            if agent not in ("auto", "claude", "agy", "none"):
                raise ValueError("JARVIS_LEAD_FAILOVER_AGENT=%s: auto, claude, agy or none" % agent)
            if agent in ("auto", "none") and (model or effort):
                raise ValueError("JARVIS_LEAD_FAILOVER_MODEL/EFFORT need JARVIS_LEAD_FAILOVER_AGENT=claude or agy, not %s" % agent)
            if agent in ("claude", "agy"):
                check_target(agent, model, effort)
            cs = (raw("JARVIS_STALE_MIN", "30") or "30").strip()
            claude_stale = int(cs) if _INTV.fullmatch(cs) and int(cs) > 0 else 30
        except ValueError as e:
            return cls(pct=0, agent="none", error=str(e))
        return cls(pct, agent, model, effort, vals["JARVIS_LEAD_HANDOVER_COOLDOWN_MIN"], hyst,
                   vals["JARVIS_LEAD_HANDOVER_GRACE_SEC"], vals["JARVIS_LEAD_HANDOVER_READY_SEC"],
                   vals["JARVIS_LEAD_HANDOVER_STALE_MIN"], claude_stale)

    @classmethod
    def from_ctx(cls, ctx):
        return cls.from_raw(ctx.config.raw)

    def as_dict(self):
        return {"pct": self.pct, "agent": self.agent, "model": self.model, "effort": self.effort,
                "cooldown_min": self.cooldown_min, "hysteresis": self.hysteresis, "grace_sec": self.grace_sec,
                "ready_sec": self.ready_sec, "stale_min": self.stale_min, "claude_stale_min": self.claude_stale_min}

    @classmethod
    def from_saved(cls, d):
        return cls(**{k: d[k] for k in cls().as_dict()})

    def target_for(self, source):
        """({agent, model, effort}, None) for an automatic transfer away from source, or (None, why not)."""
        if self.error:
            return None, "invalid-settings: " + self.error
        if not self.enabled:
            return None, "disabled"
        if source not in ("claude", "agy"):
            return None, "unsupported-source: %s" % source
        agent = {"claude": "agy", "agy": "claude"}[source] if self.agent == "auto" else self.agent
        if agent == source:
            return None, "target-is-source"
        model, effort = check_target(agent, self.model if self.agent == agent else "", self.effort if self.agent == agent else "")
        return {"agent": agent, "model": model, "effort": effort}, None

    def manual_target(self, agent, model="", effort=""):
        """jarvis handover --to AGENT [--model] [--effort]: the same checks, no automatic switch."""
        model, effort = check_target(agent, model or "", effort or "")
        return {"agent": agent, "model": model, "effort": effort}


# ---------------------------------------------------------------- observations

def observation(agent, observed_at=None, five=None, seven=None, valid_5h=False, valid_7d=False, band="unknown",
                limited=False, coverage="missing", reason=""):
    o = {"agent": agent, "observed_at": observed_at, "five_hour_remaining": five, "seven_day_remaining": seven,
         "valid_5h": valid_5h, "valid_7d": valid_7d, "band": band, "limited": limited, "coverage": coverage,
         "reason": reason}
    o["digest"] = hashlib.sha256(json.dumps(o, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return o


def read_capped(path, limit=QUOTA_MAX):
    """(bytes, None), or (None, "missing" | "invalid"): a regular file, no symlink, at most limit bytes."""
    try:
        data = lead_state._read_capped(path, limit)
    except lead_state.StateError:
        return None, "invalid"
    return (None, "missing") if data is None else (data, None)


def read_claude_usage(jhome, state):
    """The statusline reading band.sh would pick: the machine-wide usage.json, the checkout's
    own only when the machine file is absent or empty. A malformed or stale machine file is
    never bypassed. (dict, None) or (None, "missing" | "invalid")."""
    machine = os.path.join(jhome, "usage.json")
    path = machine
    try:
        if os.stat(machine).st_size == 0:
            path = os.path.join(state, "usage.json")
    except FileNotFoundError:
        path = os.path.join(state, "usage.json")
    except OSError:
        return None, "invalid"
    data, err = read_capped(path)
    if err:
        return None, err
    try:
        d = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "invalid"
    return (d, None) if isinstance(d, dict) else (None, "invalid")


def _fresh(ts, now, max_age):
    if not _num(ts):
        return "invalid"
    if ts > now:
        return "future"
    if now - ts > max_age:
        return "stale"
    return "fresh"


def claude_observation(data, now, settings, err=None):
    """Claude's remaining = 100 - used per window. The reading must be no older than
    min(handover stale, JARVIS_STALE_MIN) and not from the future; a window needs a numeric
    reset still ahead (passed: invalid until refreshed, never read as 100%; missing:
    unknown). A missing seven_day is unknown, never unlimited."""
    if data is None:
        return observation("claude", coverage=err or "missing", reason="claude reading %s" % (err or "missing"))
    ts = data.get("ts")
    fresh = _fresh(ts, now, min(settings.stale_min, settings.claude_stale_min) * 60)
    if fresh != "fresh":
        return observation("claude", ts if _num(ts) else None, coverage=fresh, reason="claude reading %s" % fresh)
    out, why = {}, []
    for label, key in (("5h", "five_hour"), ("7d", "seven_day")):
        w = data.get(key)
        used = w.get("used_percentage") if isinstance(w, dict) else None
        resets = w.get("resets_at") if isinstance(w, dict) else None
        if not isinstance(w, dict) or used is None:
            why.append(label + " missing")
        elif not _num(used) or not 0 <= used <= 100:
            why.append(label + " invalid")
        elif not _num(resets):
            why.append(label + " unknown (no reset)")
        elif resets <= now:
            why.append(label + " reset passed")
        else:
            out[label] = 100 - used
    return observation("claude", ts, out.get("5h"), out.get("7d"), "5h" in out, "7d" in out, coverage="fresh",
                       reason="; ".join(why))


def parse_reset(text):
    """An unambiguous reset time (ISO 8601 with Z or an offset) in epoch seconds, else None:
    agy's own "2026-12-08 12:12 AEDT" names a zone, not an offset, so it stays informational."""
    if not isinstance(text, str):
        return None
    s = text.strip()
    try:
        dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    except ValueError:
        return None
    return dt.timestamp() if dt.tzinfo is not None else None


def agy_observation(q, now, settings, qband=None):
    """agy's cached `agy -p /quota` reading (jarvis-provider.py read_agy_quota, remaining
    already), no older than min(AGY_FRESH, handover stale). qband = quota_band's tuple."""
    if q is None:
        return observation("agy", reason="agy quota reading missing or malformed")
    ts = q.get("ts")
    fresh = _fresh(ts, now, min(AGY_FRESH_S, settings.stale_min * 60))
    if fresh != "fresh":
        return observation("agy", ts if _num(ts) else None, coverage=fresh, reason="agy reading %s" % fresh)
    out, why = {}, []
    for label, key in (("5h", "five_hour"), ("7d", "weekly")):
        w = q.get(key)
        pct = w.get("remaining_pct") if isinstance(w, dict) else None
        if pct is None:
            why.append(label + " missing")
        elif not _num(pct) or not 0 <= pct <= 100:
            why.append(label + " invalid")
        else:
            at = parse_reset(w.get("resets"))
            if at is not None and at <= now:
                why.append(label + " reset passed")
            else:
                out[label] = pct
    band = qband[0] if qband else "unknown"
    return observation("agy", ts, out.get("5h"), out.get("7d"), "5h" in out, "7d" in out, band, coverage="fresh",
                       reason="; ".join(why))


def bucket(agent):
    return "%s:%s:default" % (agent, PROVIDERS[agent])


def provider_health(report, agent, model, now):
    """The provider ledger's word on agent/model as a target: {limited, damaged, reason}. A
    missing or damaged ledger is damaged (unknown), never a clean bill; an intact ledger with
    no row for the route is fine. A red row, or a limit not yet recovered nor expired,
    limits it; a model-scoped row counts only for that model."""
    if not isinstance(report, dict):
        return {"limited": False, "damaged": True, "reason": "provider report unavailable"}
    cov = report.get("coverage") or {}
    m, loc = cov.get("machine") or {}, cov.get("local") or {}
    damaged = bool(m.get("missing") or m.get("warnings") or m.get("truncated_bytes")
                   or loc.get("pending") or loc.get("mirror_pending"))
    key = bucket(agent)
    rows = [r for r in report.get("providers") or [] if isinstance(r, dict) and r.get("bucket") in (key, key + ":model:" + model)]
    now_ms = now * 1000
    limited = []
    for r in rows:
        damaged = damaged or bool(r.get("coverage_incomplete")) or (r.get("band") == "unknown" and r.get("reason") != "unobserved")
        exp = r.get("expires_at_ms")
        if r.get("band") == "red" or (r.get("last_failure") and r.get("recovery") != "verified" and _num(exp) and now_ms < exp):
            limited.append(r["bucket"])
    if limited:
        return {"limited": True, "damaged": damaged, "reason": "limited: " + ", ".join(limited)}
    return {"limited": False, "damaged": damaged, "reason": "provider telemetry damaged" if damaged else "ok"}


# ---------------------------------------------------------------- policy

def bound_limit(record, active, terminal):
    """A lead-limit record proves this lead hit its limit only when it names this agent,
    generation and terminal. A legacy unscoped record, or one from an older generation,
    never authorizes a managed emergency."""
    if not isinstance(record, dict) or not active:
        return False
    return (record.get("agent") == active["agent"] and type(record.get("generation")) is int
            and record["generation"] == active["generation"] and record.get("terminal") == terminal)


def read_limit(state):
    """lead-limit as a record (lead.sh's lead_limit_set: t, source, text, and for a managed
    lead agent, generation and terminal), for bound_limit; None when there is none or it
    can't be read. generation is an int only when it is one."""
    data, err = read_capped(os.path.join(state, "lead-limit"), 4096)
    if err:
        return None
    rec = {}
    for line in data.decode("utf-8", "replace").split("\n"):
        k, sep, v = line.partition(": ")
        if sep and k not in rec:
            rec[k] = v
    g = rec.get("generation", "")
    rec["generation"] = int(g) if re.fullmatch(r"[1-9][0-9]{0,8}", g) else None
    return rec


def classify_source(obs, settings, limit=False):
    """(kind, reason): ("emergency", "limit" | "zero"), ("low", "low-5h" | "low-7d" |
    "low-both") or (None, why not). Only fresh percentages count; a red band alone doesn't."""
    if limit:
        return "emergency", "limit"
    w = [(label, obs[k]) for label, k, v in (("5h", "five_hour_remaining", "valid_5h"), ("7d", "seven_day_remaining", "valid_7d"))
         if obs.get(v) and _num(obs.get(k))]
    if not w:
        return None, "source-unknown: " + (obs.get("reason") or obs.get("coverage") or "no reading")
    if any(pct == 0 for _, pct in w):
        return "emergency", "zero"
    low = [label for label, pct in w if pct <= settings.pct]
    if not low:
        return None, "source-ok"
    return "low", "low-both" if len(low) == 2 else "low-" + low[0]


def healthy(obs, settings, band=None):
    """Both windows fresh and above the floor, nothing limited, not red."""
    return (obs.get("valid_5h") and obs.get("valid_7d") and obs["five_hour_remaining"] > settings.floor
            and obs["seven_day_remaining"] > settings.floor and not obs.get("limited")
            and "red" not in (obs.get("band"), band))


def admit_target(obs, health, settings, band=None):
    """None when the target may take the lead, else why it is held: both windows fresh and
    above threshold + hysteresis, not red (Claude's caps band or agy's quota cuts), no
    limited provider row, ledger intact."""
    if not (obs.get("valid_5h") and obs.get("valid_7d")):
        return "target-unknown: " + (obs.get("reason") or obs.get("coverage") or "no reading")
    for label, k in (("5h", "five_hour_remaining"), ("7d", "seven_day_remaining")):
        if obs[k] <= settings.floor:
            return "target-low: %s %s%% left, needs over %d%%" % (label, obs[k], settings.floor)
    if "red" in (obs.get("band"), band):
        return "target-red"
    if obs.get("limited") or health.get("limited"):
        return "target-limited: " + health.get("reason", "")
    if health.get("damaged"):
        return "target-telemetry-damaged"
    return None


def observe_episode(ep, obs, settings, now, limit=False, band=None):
    """An agent's depletion episode after one observation (pure). A fresh low or a bound limit
    opens one; it rearms (None) only after two healthy observations with distinct, newer
    producer timestamps at least RECOVERY_GAP_S apart. A low in between starts the count
    over; a reset time passing, the same reading reread, unknown readings and settings
    changes leave it as it is."""
    kind, _ = classify_source(obs, settings, limit)
    if kind:
        ep = dict(ep) if ep else lead_state.new_episode(now)
        ep["recovered_observations"] = 0
        return ep
    if ep is None or not healthy(obs, settings, band) or not _num(obs.get("observed_at")):
        return ep
    ts, last = obs["observed_at"], ep.get("last_recovery_ts")
    if last is not None and (ts <= last or (ep["recovered_observations"] and ts - last < RECOVERY_GAP_S)):
        return ep
    ep = dict(ep, recovered_observations=ep["recovered_observations"] + 1, last_recovery_ts=ts)
    return None if ep["recovered_observations"] >= 2 else ep


class Decision:
    def __init__(self, action, reason, target=None, request_reason=None, emergency=False):
        self.action, self.reason, self.target = action, reason, target
        self.request_reason, self.emergency = request_reason, emergency

    def __repr__(self):
        return "Decision(%s, %s)" % (self.action, self.reason)


def decide(doc, settings, source_obs, target_obs, target_health, now, limit=False, target_band=None,
           scope_error=None, supervisor_ok=True, preflight_error=None):
    """none (nothing to do, or not ours to do), hold (a request is due but must wait: target,
    cooldown, a consumed attempt) or request (persist one with lead_state.open_request).
    limit = a current-generation limit (bound_limit). Pure: reads no file, writes nothing."""
    if settings.error:
        return Decision("none", "invalid-settings: " + settings.error)
    if not settings.enabled:
        return Decision("none", "disabled")
    if scope_error:
        return Decision("none", scope_error)
    if doc is None or doc.get("active") is None:
        return Decision("none", "unowned")
    if doc["phase"] != "active":
        return Decision("none", "transition-in-progress: " + doc["phase"])
    if not supervisor_ok or not doc.get("supervisor"):
        return Decision("none", "supervisor-unavailable")
    source = doc["active"]["agent"]
    target, why = settings.target_for(source)
    if target is None:
        return Decision("none", why)
    kind, why = classify_source(source_obs, settings, limit)
    if kind is None:
        return Decision("none", why)
    ep = doc["episodes"].get(source)
    if ep and ep.get("attempted"):
        return Decision("hold", "episode-attempted: %s" % ep["episode_id"])
    last = doc.get("last_attempt_at")
    if last is not None and now - last < settings.cooldown_min * 60:
        return Decision("hold", "cooldown: %d s left" % (settings.cooldown_min * 60 - (now - last)))
    if preflight_error:
        return Decision("hold", "target-unavailable: " + preflight_error)
    held = admit_target(target_obs, target_health, settings, target_band)
    if held:
        return Decision("hold", held)
    return Decision("request", why, target, why, kind == "emergency")


# ---------------------------------------------------------------- cache and bounded job

def stamp(path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def quota_stamps(jhome, state):
    return tuple(stamp(p) for p in (os.path.join(jhome, "usage.json"), os.path.join(state, "usage.json"),
                                    os.path.join(jhome, "agy-quota.json")))


class Cache:
    """One snapshot, reused for CACHE_SEC unless the owner generation or a quota file changed."""

    def __init__(self, ttl=CACHE_SEC, clock=time.monotonic):
        self.ttl, self.clock = ttl, clock
        self.key = self.value = self.at = None

    def get(self, key):
        if self.key == key and self.at is not None and self.clock() - self.at < self.ttl:
            return self.value
        return None

    def put(self, key, value):
        self.key, self.value, self.at = key, value, self.clock()


class BoundedJob:
    """One child in a session of its own: stdout read without blocking and capped at limit,
    a deadline on clock. poll() never waits; on timeout or oversize it kills the child's own
    process group (the session it made, nothing else) and reaps it. result is None while it
    runs, then (status, value): ("ok", parsed JSON), ("timeout" | "oversize" | "error", why)."""

    def __init__(self, argv, timeout=JOB_SEC, limit=RESULT_MAX, clock=time.monotonic, env=None, cwd=None):
        self.argv, self.timeout, self.limit, self.clock = list(argv), timeout, limit, clock
        self.env, self.cwd = env, cwd
        self.proc, self.buf, self.result, self.deadline = None, b"", None, None

    def start(self):
        self.deadline = self.clock() + self.timeout
        try:
            self.proc = subprocess.Popen(self.argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
                                         env=self.env, cwd=self.cwd)
        except (OSError, ValueError) as e:
            self.result = ("error", "start: %s" % e)
            return self
        os.set_blocking(self.proc.stdout.fileno(), False)
        return self

    def _read(self):
        while True:
            try:
                chunk = os.read(self.proc.stdout.fileno(), 65536)
            except BlockingIOError:
                return False
            if not chunk:
                return True
            self.buf += chunk
            if len(self.buf) > self.limit:
                return None

    def _kill(self, status, why):
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)  # its own session, started above
        except OSError:
            pass
        self._reap()
        self.result = (status, why)

    def _reap(self):
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        self.proc.stdout.close()

    def poll(self):
        if self.result is not None or self.proc is None:
            return self.result
        eof = self._read()
        if eof is None:
            self._kill("oversize", "output over %d bytes" % self.limit)
        elif eof and self.proc.poll() is not None:
            self._reap()
            if self.proc.returncode != 0:
                self.result = ("error", "exit %d" % self.proc.returncode)
            else:
                try:
                    self.result = ("ok", json.loads(self.buf.decode("utf-8")))
                except (UnicodeDecodeError, ValueError):
                    self.result = ("error", "unparseable output")
        elif self.clock() >= self.deadline:
            self._kill("timeout", "no result within %g s" % self.timeout)
        return self.result

    def wait(self, step=0.05):
        """Poll until a result (tests and a one-shot caller; the watcher polls once per tick)."""
        sel = selectors.DefaultSelector()
        if self.proc is not None and self.result is None:
            sel.register(self.proc.stdout, selectors.EVENT_READ)
        try:
            while self.poll() is None:
                sel.select(step)
        finally:
            sel.close()
        return self.result

    def stop(self):
        """Shutdown: a job still running is killed and reaped."""
        if self.proc is not None and self.result is None:
            self._kill("error", "stopped")


# ---------------------------------------------------------------- the snapshot job

_PROVIDER = {}


def provider_module(ctx):
    """jarvis-provider.py, loaded once from beside bin/jarvis (pr_watch.provider_module's pattern)."""
    if "mod" not in _PROVIDER:
        _PROVIDER["mod"] = None
        try:
            import importlib.util
            sys.dont_write_bytecode = True
            spec = importlib.util.spec_from_file_location("jarvis_provider", os.path.join(ctx.lib, os.pardir, "jarvis-provider.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _PROVIDER["mod"] = mod
        except Exception:  # noqa: BLE001 (no reading is unknown, never an error)
            pass
    return _PROVIDER["mod"]


def agy_limits(ctx, mod):
    limits = {}
    for k, v in mod.AGY_LIMITS.items():
        s = ctx.config.raw("JARVIS_AGY_QUOTA_" + k.upper(), str(v)) or str(v)
        limits[k] = int(s) if re.fullmatch(r"[0-9]{1,3}", s) and int(s) <= 100 else v
    return limits


def _minutes(ctx, name, default):
    s = ctx.config.raw(name, str(default)) or str(default)
    return int(s) if re.fullmatch(r"[0-9]{1,5}", s) and 1 <= int(s) <= 10080 else default


def snapshot(ctx, now, settings=None, mod=None):
    """Both agents' observations and provider health, read locally: what the job prints."""
    settings = settings or Settings.from_ctx(ctx)
    mod = mod or provider_module(ctx)
    data, err = read_claude_usage(ctx.jhome, ctx.state)
    obs = {"claude": claude_observation(data, now, settings, err)}
    report = None
    if mod is None:
        obs["agy"] = observation("agy", reason="provider reader unavailable")
    else:
        limits = agy_limits(ctx, mod)
        try:
            q = mod.read_agy_quota(ctx.jhome, int(now * 1000))
            qb = mod.quota_band(q, limits) if q is not None and not q.get("stale") else None
            obs["agy"] = agy_observation(q, now, settings, qb)
        except Exception as e:  # noqa: BLE001
            obs["agy"] = observation("agy", coverage="invalid", reason="agy reading: %s" % type(e).__name__)
        try:
            report = mod.report(ctx.root, ctx.jhome, ctx.state, int(now * 1000), "amber", "not read", 30,
                                _minutes(ctx, "JARVIS_PROVIDER_COOLDOWN_MIN", 15),
                                _minutes(ctx, "JARVIS_PROVIDER_QUOTA_COOLDOWN_MIN", 60),
                                _minutes(ctx, "JARVIS_PROVIDER_DECAY_MIN", 30), None, limits)
        except Exception:  # noqa: BLE001 (a damaged ledger is unknown)
            report = None
    health = {}
    for agent in ("claude", "agy"):
        explicit = settings.agent == agent and not settings.error
        model, _ = check_target(agent, settings.model if explicit else "", settings.effort if explicit else "")
        health[agent] = provider_health(report, agent, model, now)
    return {"schema": 1, "now": now, "observations": obs, "health": health}


def job_env(ctx, base=None):
    """The snapshot job's environment: base's (the process environment) less every JARVIS_*,
    plus ctx as core_env would give it (JARVIS_CORE_* and the JARVIS_* settings bash resolved),
    so the child's Context.from_env is ctx."""
    env = {k: v for k, v in (os.environ if base is None else base).items() if not k.startswith("JARVIS_")}
    for k, attr in (("ROOT", "root"), ("ROOTP", "rootp"), ("OPEN", "open"), ("HOST", "host"), ("TEAM_ROLE", "team_role"),
                    ("TEAM_CONF", "team_conf"), ("JHOME", "jhome"), ("CLAUDE_DIR", "claude_dir"), ("BASH", "bash"),
                    ("RUNNER", "runner"), ("CALLER_PWD", "caller_pwd"), ("LIB", "lib")):
        env["JARVIS_CORE_" + k] = str(getattr(ctx, attr) or "")
    env["JARVIS_CORE_ENVKEYS"] = " ".join(ctx.envkeys or ())
    env.update(ctx.config.values)
    return env


def valid_snapshot(v):
    """A job's output the policy can use: both agents' observations and health, of the right types."""
    if not isinstance(v, dict) or not isinstance(v.get("observations"), dict) or not isinstance(v.get("health"), dict):
        return False
    for agent in PROVIDERS:
        o, h = v["observations"].get(agent), v["health"].get(agent)
        if not isinstance(o, dict) or not isinstance(h, dict):
            return False
        for flag, k in (("valid_5h", "five_hour_remaining"), ("valid_7d", "seven_day_remaining")):
            if type(o.get(flag)) is not bool or (o[flag] and not (_num(o.get(k)) and 0 <= o[k] <= 100)):
                return False
        if not (_num(o.get("observed_at")) or o.get("observed_at") is None) or type(o.get("limited")) is not bool:
            return False
        if type(h.get("limited")) is not bool or type(h.get("damaged")) is not bool:
            return False
    return True


def snapshot_argv(now, python=None):
    """The job's command line: this file as a script, isolated, no bytecode."""
    return [python or sys.executable, "-I", "-B", os.path.abspath(__file__), "snapshot", "--now", repr(float(now))]


def main(argv):
    from jarvis_core import Die, context
    if len(argv) != 3 or argv[0] != "snapshot" or argv[1] != "--now":
        print("usage: lead_quota.py snapshot --now EPOCH", file=sys.stderr)
        return 2
    try:
        now = float(argv[2])
        if not math.isfinite(now):
            raise ValueError(argv[2])
        ctx = context.Context.from_env()
    except (ValueError, Die) as e:
        print("lead_quota: %s" % getattr(e, "msg", e), file=sys.stderr)
        return 2
    out = json.dumps(snapshot(ctx, now), sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(out.encode("utf-8")) > RESULT_MAX:
        print("lead_quota: snapshot over %d bytes" % RESULT_MAX, file=sys.stderr)
        return 1
    sys.stdout.write(out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
