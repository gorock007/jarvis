#!/usr/bin/env python3
"""Read-only provider advisories; never an input to Claude enforcement.

Python 3.9+, stdlib only; invoke with python3 -I -B. Times are epoch milliseconds
internally; --now is epoch seconds. CLI/provider routes are observations, not
billing identities: multiple credentials on one route share the advisory.
"""
import argparse
import errno
import fcntl
import importlib.util
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
DEFAULTS = {"claude": "anthropic", "codex": "openai", "agy": "google"}
DAY7 = 7 * 86400000
AGY_KEY = "agy:google:default"
AGY_FRESH = 60 * 60000
AGY_LIMITS = {"amber_5h": 50, "red_5h": 20, "amber_7d": 40, "red_7d": 15}
SEVERITY = {"red": 3, "amber": 2, "green": 1, "unknown": 0}
# `agy -p /quota` rows: "Gemini Models  Five Hour Limit Remaining  71%  2026-12-08 12:12 AEDT"
QUOTA_ROW = re.compile(r"^\s*gemini\s+models\s+(weekly|five\s+hour)\s+limit\s+remaining\s+([0-9]{1,3})\s*%\s*(.*?)\s*$", re.I)


def telemetry():
    spec = importlib.util.spec_from_file_location("provider_telemetry", Path(__file__).with_name("jarvis-telemetry.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def minutes(value, default, name):
    if re.fullmatch(r"[0-9]{1,5}", str(value)) and 1 <= int(value) <= 10080:
        return int(value)
    print("jarvis: %s must be integer minutes 1–10080; using %d" % (name, default), file=sys.stderr)
    return default


def percent(value, default, name):
    if re.fullmatch(r"[0-9]{1,3}", str(value)) and int(value) <= 100:
        return int(value)
    print("jarvis: %s must be an integer percentage 0–100; using %d" % (name, default), file=sys.stderr)
    return default


def number(v):
    return type(v) in (int, float) and math.isfinite(v)


def route(e, scope=True):
    agent = e.get("agent") or "unknown"
    model = e.get("model")
    provider = e.get("provider") or DEFAULTS.get(agent)
    if not provider and agent == "opencode" and model and "/" in model:
        provider = model.split("/", 1)[0]
    key = "%s:%s:default" % (agent, provider) if provider else "%s:unknown:run-%s" % (agent, e.get("run_id") or "unbound")
    limit = e.get("limit") or {}
    scoped = limit.get("scope_model") if limit.get("evidence") == "structured" and scope else None
    return key + (":model:" + scoped if scoped else "")


def unhealthy(result):
    c = result.get("coverage", {})
    return not result.get("ok", False) or bool(result.get("errors") or c.get("warnings") or c.get("truncated_bytes"))


def episodes(events):
    """Native request IDs are authoritative; anonymous cross-source sightings match
    only within a known run/invocation and 60 seconds of the FIRST sighting.
    Do not merge two different native requests via an anonymous bridging event.
    """
    out = []
    for e in sorted(events, key=lambda r: (r["observed_at_ms"], r.get("event_id") or "")):
        lim = e.get("limit") or {}
        native = lim.get("episode_id")
        ident = (e.get("run_id"), e.get("invocation"), e.get("generation"), lim.get("code"), e.get("model"), route(e))
        match = None
        for p in reversed(out):
            if p["identity"] != ident:
                continue
            if native and p["native"] == native:
                match = p
                break
            if native and p["native"]:
                continue
            if not ident[0] or (ident[1] is None and ident[2] is None):
                continue  # legacy rows cannot prove the same invocation
            if e["observed_at_ms"] - p["at"] > 60000 or e.get("source") in p["sources"]:
                continue
            if e.get("turn_id") and p["turn"] and e["turn_id"] != p["turn"]:
                continue
            match = p
            break
        if match is None:
            match = {"identity": ident, "native": native, "turn": e.get("turn_id"), "at": e["observed_at_ms"],
                     "events": [], "sources": set()}
            out.append(match)
        match["native"] = match["native"] or native
        match["turn"] = match["turn"] or e.get("turn_id")
        match["events"].append(e)
        match["sources"].add(e.get("source"))
    return out


def reduce_providers(events, now, routes=(), damaged=False, cooldown=15, quota_cooldown=60, decay=30):
    rows = list({e["event_id"]: e for e in events if e["observed_at_ms"] <= now and e["event"] in ("provider.limit", "provider.recovered")}.values())
    keys = {route(e) for e in rows} | {route(e, False) for e in routes}
    result = []
    for key in sorted(keys):
        limits = episodes([e for e in rows if e["event"] == "provider.limit" and route(e) == key])
        failures = []
        for p in limits:
            # Structured evidence outranks stderr, then screens, without moving the
            # first sighting forward each time another source observes the episode.
            e = max(p["events"], key=lambda x: {"structured": 3, "stderr": 2, "screen": 1}.get((x.get("limit") or {}).get("evidence"), 0))
            lim = e.get("limit") or {}
            kind = lim.get("kind")
            if kind in (None, "unknown"):
                kind = {"RESOURCE_EXHAUSTED": "quota", "insufficient_quota": "quota", "quota_exceeded": "quota",
                        "credits_exhausted": "credits"}.get(lim.get("code"), kind or "unknown")
            status = lim.get("status_code")
            if status is None and any((x.get("limit") or {}).get("status_code") == 429 for x in p["events"]):
                status = 429
            retry = lim.get("retry_at_ms")
            valid_retry = type(retry) is int and e["observed_at_ms"] < retry <= e["observed_at_ms"] + DAY7
            until = retry if valid_retry else p["at"] + (quota_cooldown if kind in ("quota", "credits") else cooldown) * 60000
            failures.append({"observed_at_ms": p["at"], "red_until_ms": until, "kind": kind,
                             "status_code": status, "source_confidence": lim.get("evidence") or "unknown",
                             "incomplete": any(x.get("quality") == "incomplete" for x in p["events"]) or (retry is not None and not valid_retry),
                             "evidence_ids": [x["event_id"] for x in p["events"]], "native_request": bool(p["native"])})
        success = []
        for e in rows:
            # provider.recovered is the producer's verified-success contract. Plain
            # turn.end / working / process-exit / OpenCode idle are never sufficient.
            if e["event"] != "provider.recovered" or e.get("quality") != "observed" or e.get("source") not in ("hook", "headless"):
                continue
            if route(e, False) == key or (e.get("model") and route(e, False) + ":model:" + e["model"] == key):
                success.append(e["observed_at_ms"])
        last = max(failures, key=lambda x: x["observed_at_ms"]) if failures else None
        recovered = max(success) if success else None
        if last and (recovered is None or recovered <= last["observed_at_ms"]):
            recovered = None
        ends = [min([f["red_until_ms"]] + [t for t in success if t > f["observed_at_ms"]]) for f in failures]
        red_until = max(ends) if ends else None
        expires = red_until + decay * 60000 if red_until is not None else None
        if red_until is not None and now < red_until:
            band, reason = "red", "observed provider limit"
        elif expires is not None and now < expires:
            band, reason = "amber", "verified response; monitoring after recovery" if recovered is not None else "cooldown elapsed; recovery unverified"
        elif failures or success:
            band, reason = "green", "no recent observed limit; remaining quota unknown"
        else:
            band, reason = "unknown", "unobserved"
        if damaged and band != "red":
            band, reason = "unknown", "machine telemetry incomplete or unreadable"
        active = sorted({e.get("role") or "route" for e in routes if route(e, False) == key or key.startswith(route(e, False) + ":model:")})
        result.append({"bucket": key, "band": band, "reason": reason, "active_roles": active,
                       "red_until_ms": red_until, "expires_at_ms": expires, "last_failure": last,
                       "recovery": "verified" if recovered is not None else "unverified", "recovered_at_ms": recovered,
                       "source_confidence": last["source_confidence"] if last else "structured" if success else "unknown",
                       "coverage_incomplete": damaged or any(f["incomplete"] for f in failures),
                       "episodes_429": sum(f["status_code"] == 429 for f in failures),
                       "episodes_other": sum(f["status_code"] != 429 for f in failures), "episodes": failures})
    return result


def selected_reading(home, state):
    # Match band's -s selection, including local fallback for a zero-byte machine file.
    path = home / "usage.json"
    try:
        if path.stat().st_size == 0:
            path = state / "usage.json"
    except FileNotFoundError:
        path = state / "usage.json"
    except OSError:
        return None, "invalid"
    try:
        data = json.loads(path.read_text())
        w = data.get("five_hour", {})
        if not all(number(v) for v in (data.get("ts"), w.get("used_percentage"), w.get("resets_at"))):
            return None, "invalid"
        return data, None
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError, TypeError, AttributeError):
        return None, "invalid"


def tap_state(events, reading, file_error, now, stale=30, damaged=False, lead=None, starts=()):
    rows = [e for e in events if e["observed_at_ms"] <= now]
    taps = [e for e in rows if e["event"] == "tap.observed" and e.get("tap")]
    taps.sort(key=lambda e: e["observed_at_ms"])
    acts = [(e["activity"].get("evidence_at_ms") or e["observed_at_ms"], e["activity"]["kind"]) for e in rows
            if e["event"] == "claude.activity" and e.get("activity") and e["activity"]["kind"] in ("prompt", "request", "completion")]
    skew = any(t > now for t, _ in acts) or any(e["observed_at_ms"] > now for e in events)
    acts = [(t, k) for t, k in acts if t <= now]
    latest = max((t for t, _ in acts), default=None)
    request = max((t for t, k in acts if k != "prompt"), default=None)
    cb = taps[-1] if taps else None
    saved = any(e["tap"].get("valid_window") and e["tap"].get("save_status") == "saved" for e in taps)
    ts = reading["ts"] * 1000 if reading else None
    failure = next((e for e in reversed(taps) if e["tap"].get("save_status") == "failed" and (ts is None or e["observed_at_ms"] > ts)), None)
    out = {"state": None, "reason": None, "reading_at_ms": ts, "last_activity_at_ms": latest,
           "last_callback_at_ms": cb["observed_at_ms"] if cb else None,
           "save_failure": {"at_ms": failure["observed_at_ms"], "error_code": failure["tap"].get("error_code") or "unknown"} if failure else None}
    def done(state, reason):
        out.update(state=state, reason=reason)
        return out
    if ts is not None and 0 <= now - ts <= stale * 60000:
        return done("fresh", "selected statusline reading is fresh")
    if cb and cb["tap"].get("save_status") == "no-window" and (request is None or cb["observed_at_ms"] >= request):
        return done("tap-receiving/no-window", "callback received without a usable rate-limit window")
    if reading is None:
        if file_error == "invalid":
            return done("reading-invalid", "selected reading is invalid")
        if saved:
            return done("reading-missing", "a previously saved reading is missing")
        if failure:
            return done("tap-error", "statusline save/parse failed: " + out["save_failure"]["error_code"])
        if damaged or skew:
            return done("stale/unknown-activity", "activity coverage unavailable")
        if latest is None:
            return done("never-seen", "no reading or instrumented Claude activity observed")
        if now - latest < 120000:
            return done("awaiting-first-reading", "waiting for first callback (120s grace)")
        return done("tap-suspect", "no callback after prompt" if all(k == "prompt" for _, k in acts) else "no callback after Claude activity")
    if damaged or skew or ts > now:
        return done("stale/unknown-activity", "last reading old; activity coverage unavailable or clock skew")
    newer = [(t, k) for t, k in acts if t > ts]
    new_start = any(ts < t <= now and now - t < 120000 for t in starts)
    if (taps or acts) and not newer and not new_start and not failure and lead and 0 <= now - lead["activity_at_ms"] <= 1800000:
        return done("idle/unrefreshed", "no newer Claude activity observed; lead runs on " + lead["agent"])
    if newer and now - max(t for t, _ in newer) >= 120000 and (cb is None or cb["observed_at_ms"] < max(t for t, _ in newer)):
        if failure:
            return done("tap-error", "statusline save/parse failed: " + out["save_failure"]["error_code"])
        return done("tap-suspect", "no callback after prompt" if all(k == "prompt" for _, k in newer) else "no callback after Claude activity")
    if failure:
        return done("tap-error", "statusline save/parse failed: " + out["save_failure"]["error_code"])
    return done("stale/unknown-activity", "last reading old; activity coverage unavailable" if not acts else "waiting for fresh activity/callback evidence")


def local_context(events, now, tm):
    """Local lifecycle supplies roles and validated lead activity, never quota color.
    run.start lead rows can only be written after the lead binding is validated.
    """
    groups = {}
    starts = []
    for e in sorted(events, key=lambda x: x["observed_at_ms"]):
        if e["observed_at_ms"] > now or not e.get("run_id"):
            continue
        if e.get("agent") == "claude" and e["event"] in ("run.start", "invocation.start"):
            starts.append(e["observed_at_ms"])
        groups.setdefault(e["run_id"], []).append(e)
    routes, leads = [], []
    for rid, rows in groups.items():
        registered = next((e for e in rows if e["event"] == "run.start"), None)
        if registered is None or any(e["event"] == "run.end" for e in rows):
            continue
        current = dict(registered)
        for e in rows:
            if e["event"] == "model.observed":
                current.update({k: e[k] for k in ("model", "provider", "quota_bucket")})
        current["run_id"] = tm.digest(current["checkout_id"], rid)
        routes.append(current)
        if current.get("role") == "lead" and current.get("agent") in ("agy", "codex", "opencode") and registered.get("quality") == "observed":
            activity = [e["observed_at_ms"] for e in rows if e["event"] in ("turn.start", "turn.end", "provider.recovered") and e.get("quality") == "observed"]
            if activity:
                leads.append({"agent": current["agent"], "activity_at_ms": max(activity), "started": registered["observed_at_ms"]})
    return routes, max(leads, key=lambda x: x["started"]) if leads else None, starts


def row_time(e):
    """The latest time a row speaks of."""
    return max(e["observed_at_ms"], (e.get("activity") or {}).get("evidence_at_ms") or 0)


def in_order(events, keep):
    keep = {id(e) for e in keep}
    return [e for e in events if id(e) in keep]


def newest(rows, at=lambda e: e["observed_at_ms"]):
    """The last of the rows with the latest time, in a list (none: empty)."""
    top = max((at(e) for e in rows), default=None)
    return [e for e in rows if at(e) == top][-1:]


# What a view of a ledger keeps (jarvis-telemetry.py's scan_view): the rows that can still change
# report() for a now at or past every row's time. A change to what reduce_providers, tap_state or
# local_context reads belongs here too, with another VIEW_SCHEMA there. eval/captest.sh compares
# a report made this way with one made from every row.
def settle_machine(events):
    keep = [e for e in events if e["event"] in ("provider.limit", "provider.recovered")]
    taps = [e for e in events if e["event"] == "tap.observed" and e.get("tap")]
    keep += newest(taps) + newest([e for e in taps if e["tap"].get("save_status") == "failed"])
    keep += newest([e for e in taps if e["tap"].get("valid_window") and e["tap"].get("save_status") == "saved"])
    for kind in ("prompt", "request", "completion"):
        keep += newest([e for e in events if e["event"] == "claude.activity" and (e.get("activity") or {}).get("kind") == kind],
                       lambda e: e["activity"].get("evidence_at_ms") or e["observed_at_ms"])
    return in_order(events, keep)


def settle_local(events):
    keep = newest([e for e in events if e.get("run_id") and e.get("agent") == "claude" and e["event"] in ("run.start", "invocation.start")])
    runs = {}
    for e in events:
        if e.get("run_id"):
            runs.setdefault(e["run_id"], []).append(e)
    for rows in runs.values():
        ends = [e for e in rows if e["event"] == "run.end"]
        if ends:  # over for good: the one row says so, should a late row of the run still come
            keep.append(ends[0])
            continue
        starts = [e for e in rows if e["event"] == "run.start"]
        keep += [e for e in starts if e["observed_at_ms"] == min(x["observed_at_ms"] for x in starts)][:1]
        keep += newest([e for e in rows if e["event"] == "model.observed"])
        keep += newest([e for e in rows if e["event"] in ("turn.start", "turn.end", "provider.recovered") and e.get("quality") == "observed"])
    return in_order(events, keep)


def parse_agy_quota(text):
    out = {}
    for line in (text or "").splitlines():
        m = QUOTA_ROW.match(line)
        if not m or int(m.group(2)) > 100:
            continue
        key = "weekly" if m.group(1).lower() == "weekly" else "five_hour"
        out.setdefault(key, {"remaining_pct": int(m.group(2)), "resets": m.group(3) or None})
    return out


AGY_WINDOWS = {"5h": "five_hour", "weekly": "weekly"}


def agy_reset(v):
    """An ISO reset time as given, or None: missing, empty, unparseable, or at/before the Unix
    epoch (what agy reports for a bucket with no reset)."""
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip()
    try:
        dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return v if dt.timestamp() > 0 else None
    except (OverflowError, OSError, ValueError):
        return None


def parse_agy_usage_json(text):
    """`agy usage --json` (Antigravity 1.5.22+): the Gemini 5h and weekly buckets as
    parse_agy_quota gives them; {} when it isn't that command's successful output."""
    try:
        doc = json.loads(text or "")
        cmd = doc["command"]
        groups = cmd["data"]["groups"]
    except (ValueError, TypeError, KeyError):
        return {}
    if doc.get("status") != "SUCCESS" or not isinstance(cmd, dict) or cmd.get("name") != "usage" or not isinstance(groups, list):
        return {}
    out = {}
    for g in groups:
        if not isinstance(g, dict) or not isinstance(g.get("buckets"), list):
            continue
        gemini = isinstance(g.get("name"), str) and g["name"].strip().lower().startswith("gemini")
        for b in g["buckets"]:
            if not isinstance(b, dict):
                continue
            if not (gemini or (isinstance(b.get("id"), str) and b["id"].startswith("gemini-"))):
                continue
            key = AGY_WINDOWS.get(b.get("window")) if isinstance(b.get("window"), str) else None
            f = b.get("remaining_fraction")
            if key is None or type(f) not in (int, float) or not math.isfinite(f) or not 0.0 <= f <= 1.0:
                continue
            out.setdefault(key, {"remaining_pct": max(0, min(100, int(round(f * 100)))), "resets": agy_reset(b.get("reset_time"))})
    return out


def write_atomic(home, name, text):
    fd, tmp = tempfile.mkstemp(prefix="." + name + ".", dir=str(home))
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, str(home / name))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def agy_run(args):
    try:
        r = subprocess.run([os.environ.get("JARVIS_AGY_BIN") or "agy"] + args, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=10, text=True)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def refresh_agy_quota(home, now_s):
    """The only path that runs agy, under a lock and never a model call: `agy usage --json`,
    or, from an agy older than 1.5.22 (it fails, or prints something else), `agy -p /quota`.
    A missing, failing or unparseable agy leaves a good prior cache as it is."""
    home = Path(home)
    try:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(str(home / "agy-quota.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as e:
        if e.errno == errno.ELOOP:
            print("jarvis: %s is a symlink; not refreshing agy quota" % (home / "agy-quota.lock"), file=sys.stderr)
        return 0
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            print("jarvis: %s is not a regular file; not refreshing agy quota" % (home / "agy-quota.lock"), file=sys.stderr)
            return 0
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0  # another refresh holds it
        try:
            write_atomic(home, "agy-quota.tried", "%d\n" % now_s)
        except OSError:
            return 0
        rows = parse_agy_usage_json(agy_run(["usage", "--json"]))
        if not rows:
            out = agy_run(["-p", "/quota"])
            rows = parse_agy_quota(out) if out is not None else {}
        if not rows:
            return 0
        data = {"schema": 1, "ts": now_s, "gemini": {"five_hour": rows.get("five_hour"), "weekly": rows.get("weekly")}}
        try:
            write_atomic(home, "agy-quota.json", json.dumps(data, ensure_ascii=False) + "\n")
        except OSError:
            pass
        return 0
    finally:
        os.close(fd)


def read_agy_quota(home, now):
    """Read-only: the cached reading, or None when it is missing or malformed."""
    try:
        fd = os.open(str(Path(home) / "agy-quota.json"), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            data = json.loads(f.read(65537).decode("utf-8"))
        g = data["gemini"]
        ts = data["ts"]
        if data.get("schema") != 1 or type(ts) is not int or not isinstance(g, dict):
            return None
        windows = {}
        for key in ("five_hour", "weekly"):
            w = g.get(key)
            if w is None:
                windows[key] = None
                continue
            pct, resets = w.get("remaining_pct"), w.get("resets")
            if type(pct) is not int or not 0 <= pct <= 100 or not (resets is None or isinstance(resets, str)):
                return None
            windows[key] = {"remaining_pct": pct, "resets": resets}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    if not any(windows.values()):
        return None
    age = now - ts * 1000
    return dict(ts=ts, age_min=age // 60000, stale=not 0 <= age <= AGY_FRESH, **windows)


def quota_band(q, limits):
    if q is None or q["stale"]:
        return None
    fh = q["five_hour"]["remaining_pct"] if q["five_hour"] else None
    wk = q["weekly"]["remaining_pct"] if q["weekly"] else None
    hit = lambda pct, cut: pct is not None and pct <= cut
    if hit(fh, limits["red_5h"]) or hit(wk, limits["red_7d"]):
        return "red", hit(fh, limits["red_5h"]), hit(wk, limits["red_7d"])
    if hit(fh, limits["amber_5h"]) or hit(wk, limits["amber_7d"]):
        return "amber", hit(fh, limits["amber_5h"]), hit(wk, limits["amber_7d"])
    return "green", False, False


def reset_countdown(resets, now_ms):
    """Relative countdown like 'in 3d21h' or 'in 2h30m' for ISO UTC/offset timestamps; None otherwise."""
    if not resets or now_ms is None:
        return None
    s = resets.strip()
    try:
        dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    sec = int((dt.timestamp() * 1000 - now_ms) // 1000)
    if sec <= 0:
        return None
    if sec >= 86400:
        return "in %dd%dh" % (sec // 86400, (sec % 86400) // 3600)
    return "in %dh%02dm" % (sec // 3600, (sec % 3600) // 60)


def quota_summary(q, tight5=False, tight7=False, now_ms=None):
    parts = ["%s %d%% left" % (label, q[key]["remaining_pct"]) for label, key in (("5h", "five_hour"), ("7d", "weekly")) if q[key]]
    # The reset of the window that is tight, the weekly one first: it is the longer wait.
    w = q["weekly"] if tight7 else q["five_hour"] if tight5 else None
    if w and w["resets"]:
        rel = reset_countdown(w["resets"], now_ms)
        parts.append("resets " + w["resets"] + (" (%s)" % rel if rel else ""))
    return ", ".join(parts)


def merge_agy_quota(providers, q, limits, now, routes, damaged, cooldown, quota_cooldown, decay):
    """Advisory only: a quota reading colours agy's route row, never Claude enforcement.
    An observed limit's red is never downgraded; a stale reading never claims green."""
    if q is None:
        return providers
    qb = quota_band(q, limits)
    row = next((r for r in providers if r["bucket"] == AGY_KEY), None)
    if row is None:
        if not qb or qb[0] not in ("amber", "red"):
            return providers
        row = reduce_providers([], now, [{"agent": "agy"}], damaged, cooldown, quota_cooldown, decay)[0]
        row["active_roles"] = []
        providers = sorted(providers + [row], key=lambda r: r["bucket"])
    row["quota"] = {"ts": q["ts"], "age_min": q["age_min"], "stale": q["stale"], "band": qb[0] if qb else None,
                    "five_hour": q["five_hour"], "weekly": q["weekly"]}
    if qb is None:
        row["reason"] += "; gemini quota reading stale (%s min old)" % q["age_min"]
        return providers
    qband, tight5, tight7 = qb
    text = "gemini quota %s (%s)" % ({"red": "low", "amber": "tightening", "green": "healthy"}[qband],
                                     quota_summary(q, tight5, tight7, now))
    drives = row["band"] != "red" and (SEVERITY[qband] > SEVERITY[row["band"]] or row["band"] in ("unknown", "green"))
    if damaged and qband != "red":
        drives = False
    if drives:
        row.update(band=qband, reason=text, source_confidence="quota")
    else:
        row["reason"] += "; " + text
    return providers


def report(root, home, state, now, band, reason, stale=30, cooldown=15, quota_cooldown=60, decay=30, query=None, limits=None, whole=False):
    """whole: read every row of both ledgers, for a caller that shows how many were duplicates or malformed, and where."""
    tm = telemetry()
    if whole or not hasattr(tm, "read_view"):
        machine = tm.read_events(root, scope="machine", jarvis_home=home)
        local = tm.read_events(root)
    else:
        machine = tm.read_view(root, settle_machine, now, row_time, scope="machine", jarvis_home=home)
        local = tm.read_view(root, settle_local, now, row_time)
    routes, lead, starts = local_context(local["events"], now, tm)
    damaged = unhealthy(machine) or bool(local["coverage"].get("pending") or local["coverage"].get("mirror_pending"))
    if unhealthy(local) or machine["coverage"].get("missing", False):
        lead = None
    if query:
        routes.append(query)
    reading, err = selected_reading(Path(home), Path(state))
    providers = reduce_providers(machine["events"], now, routes, damaged, cooldown, quota_cooldown, decay)
    providers = merge_agy_quota(providers, read_agy_quota(home, now), limits or AGY_LIMITS, now, routes, damaged,
                                cooldown, quota_cooldown, decay)
    return {"schema": 1, "claude_enforcement": {"band": band, "reason": reason},
            "claude_tap": tap_state(machine["events"], reading, err, now, stale,
                                    damaged, lead, starts),
            "providers": providers,
            "coverage": {"machine": machine["coverage"], "local": local["coverage"]}}


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ms is not None else "unknown"


def provider_line(p):
    expiry = p["red_until_ms"] if p["band"] == "red" else p["expires_at_ms"]
    # A quota reading has no expiry of its own: its age says how far to trust it.
    when = "read %d min ago" % p["quota"]["age_min"] if p["source_confidence"] == "quota" else "expires " + utc(expiry)
    return "%s: %s · %s · %s · source %s%s" % (p["bucket"], p["band"], p["reason"], when, p["source_confidence"],
                                                           " (incomplete)" if p["coverage_incomplete"] else "")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root")
    p.add_argument("--home", required=True)
    p.add_argument("--state")
    p.add_argument("--now", type=float, default=None)
    p.add_argument("--band", default="amber")
    p.add_argument("--reason", default="enforcement not supplied")
    p.add_argument("--stale", type=int, default=30)
    p.add_argument("--cooldown", default="15")
    p.add_argument("--quota-cooldown", default="60")
    p.add_argument("--decay", default="30")
    p.add_argument("--format", choices=("json", "lines", "status", "advice", "availability", "agy-summary", "agy-gate"), default="json")
    p.add_argument("--agent")
    p.add_argument("--model")
    for key in AGY_LIMITS:
        p.add_argument("--agy-" + key.replace("_", "-"), dest="agy_" + key, default=str(AGY_LIMITS[key]))
    p.add_argument("--refresh-agy-quota", action="store_true", help="run `agy usage --json` (else `agy -p /quota`) once and cache it (the only mode that runs a CLI)")
    a = p.parse_args()
    if a.refresh_agy_quota:
        sys.exit(refresh_agy_quota(a.home, int(time.time() if a.now is None else a.now)))
    if not a.root or not a.state:
        p.error("--root and --state are required")
    if a.format in ("advice", "availability") and not a.agent:
        p.error("--agent is required for route advice")
    now = int((time.time() if a.now is None else a.now) * 1000)
    query = {"agent": a.agent, "model": a.model} if a.agent else None
    limits = {k: percent(getattr(a, "agy_" + k), v, "JARVIS_AGY_QUOTA_" + k.upper()) for k, v in AGY_LIMITS.items()}
    d = report(a.root, a.home, a.state, now, a.band, a.reason, a.stale,
               minutes(a.cooldown, 15, "JARVIS_PROVIDER_COOLDOWN_MIN"),
               minutes(a.quota_cooldown, 60, "JARVIS_PROVIDER_QUOTA_COOLDOWN_MIN"),
               minutes(a.decay, 30, "JARVIS_PROVIDER_DECAY_MIN"), query, limits, whole=a.format == "json")
    if a.format == "json":
        print(json.dumps(d, ensure_ascii=False, allow_nan=False))
        return
    if a.format == "agy-summary":
        row = next((r for r in d["providers"] if r["bucket"] == AGY_KEY), None)
        q = (row or {}).get("quota")
        if q and not q.get("stale") and q.get("band"):
            qb = quota_band(q, limits)
            if qb:
                qband, tight5, tight7 = qb
                print("agy: %s %s" % (qband, quota_summary(q, tight5, tight7, now)))
        return
    if a.format == "agy-gate":
        row = next((r for r in d["providers"] if r["bucket"] == AGY_KEY), None)
        q = (row or {}).get("quota")
        if q and not q.get("stale") and q.get("band") == "red":
            qb = quota_band(q, limits)
            if qb:
                _, tight5, tight7 = qb
                print(quota_summary(q, tight5, tight7, now))
        return
    if a.format == "status":
        tap = d["claude_tap"]
        print("claude caps: %s · %s (%s) · %s" % (a.band, tap["state"], tap["reason"], a.reason))
        if tap["save_failure"]:
            print("  statusline save failure: " + tap["save_failure"]["error_code"])
    if a.format in ("advice", "availability"):
        key = route(query, False)
        applicable = [row for row in d["providers"] if row["bucket"] in (key, key + ":model:" + (a.model or ""))]
        # An unobserved default bucket does not override explicit model evidence.
        observed = [row for row in applicable if row["reason"] != "unobserved"]
        chosen = max(observed or applicable, key=lambda row: {"red": 3, "unknown": 2, "amber": 1, "green": 0}[row["band"]])
        d["providers"] = [chosen]
    if a.format == "lines" and not d["providers"]:
        print("providers: unknown · " + ("machine telemetry incomplete or unreadable" if d["coverage"]["machine"].get("warnings") else "unobserved"))
    for row in d["providers"]:
        if a.format in ("advice", "availability"):
            key = route(query, False)
            if row["bucket"] != key and row["bucket"] != key + ":model:" + (a.model or ""):
                continue
            if a.format == "advice" and row["band"] == "green":
                continue
            print(("jarvis spawn: provider warning: " if a.format == "advice" else "route availability: ") + provider_line(row) + "; quota is not guaranteed")
        elif a.format == "lines" or row["active_roles"] or (row["expires_at_ms"] is not None and now < row["expires_at_ms"]) \
                or (row.get("quota") or {}).get("band") in ("amber", "red"):
            print("%s %s" % ("/".join(row["active_roles"]) or "provider", provider_line(row)))


if __name__ == "__main__":
    main()
