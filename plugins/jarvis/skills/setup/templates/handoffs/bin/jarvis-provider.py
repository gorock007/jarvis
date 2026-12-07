#!/usr/bin/env python3
"""Read-only provider advisories; never an input to Claude enforcement.

Python 3.9+, stdlib only; invoke with python3 -I -B. Times are epoch milliseconds
internally; --now is epoch seconds. CLI/provider routes are observations, not
billing identities: multiple credentials on one route share the advisory.
"""
import argparse
import importlib.util
import json
import math
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
DEFAULTS = {"claude": "anthropic", "codex": "openai", "agy": "google"}
DAY7 = 7 * 86400000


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
    run.start lead rows can only be written after Phase A's binding validation.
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


def report(root, home, state, now, band, reason, stale=30, cooldown=15, quota_cooldown=60, decay=30, query=None):
    tm = telemetry()
    machine = tm.read_events(root, scope="machine", jarvis_home=home)
    local = tm.read_events(root)
    routes, lead, starts = local_context(local["events"], now, tm)
    damaged = unhealthy(machine) or bool(local["coverage"].get("pending") or local["coverage"].get("mirror_pending"))
    if unhealthy(local) or machine["coverage"].get("missing", False):
        lead = None
    if query:
        routes.append(query)
    reading, err = selected_reading(Path(home), Path(state))
    return {"schema": 1, "claude_enforcement": {"band": band, "reason": reason},
            "claude_tap": tap_state(machine["events"], reading, err, now, stale,
                                    damaged, lead, starts),
            "providers": reduce_providers(machine["events"], now, routes, damaged, cooldown, quota_cooldown, decay),
            "coverage": {"machine": machine["coverage"], "local": local["coverage"]}}


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ms is not None else "unknown"


def provider_line(p):
    expiry = p["red_until_ms"] if p["band"] == "red" else p["expires_at_ms"]
    return "%s: %s · %s · expires %s · source %s%s" % (p["bucket"], p["band"], p["reason"], utc(expiry), p["source_confidence"],
                                                           " (incomplete)" if p["coverage_incomplete"] else "")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True)
    p.add_argument("--home", required=True)
    p.add_argument("--state", required=True)
    p.add_argument("--now", type=float, default=None)
    p.add_argument("--band", default="amber")
    p.add_argument("--reason", default="enforcement not supplied")
    p.add_argument("--stale", type=int, default=30)
    p.add_argument("--cooldown", default="15")
    p.add_argument("--quota-cooldown", default="60")
    p.add_argument("--decay", default="30")
    p.add_argument("--format", choices=("json", "lines", "status", "advice", "availability"), default="json")
    p.add_argument("--agent")
    p.add_argument("--model")
    a = p.parse_args()
    if a.format in ("advice", "availability") and not a.agent:
        p.error("--agent is required for route advice")
    now = int((time.time() if a.now is None else a.now) * 1000)
    query = {"agent": a.agent, "model": a.model} if a.agent else None
    d = report(a.root, a.home, a.state, now, a.band, a.reason, a.stale,
               minutes(a.cooldown, 15, "JARVIS_PROVIDER_COOLDOWN_MIN"),
               minutes(a.quota_cooldown, 60, "JARVIS_PROVIDER_QUOTA_COOLDOWN_MIN"),
               minutes(a.decay, 30, "JARVIS_PROVIDER_DECAY_MIN"), query)
    if a.format == "json":
        print(json.dumps(d, ensure_ascii=False, allow_nan=False))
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
        elif a.format == "lines" or row["active_roles"] or (row["expires_at_ms"] is not None and now < row["expires_at_ms"]):
            print("%s %s" % ("/".join(row["active_roles"]) or "provider", provider_line(row)))


if __name__ == "__main__":
    main()
