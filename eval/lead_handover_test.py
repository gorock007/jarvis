"""Offline tests of automatic lead handover's state and policy layer (Phase 2A), its
supervisor (2B-1: lib/jarvis_core/lead_supervisor.py, through fake CLIs in test-owned PTYs)
and the managed lead's command line (2B-2a: lib/jarvis_core/lead_cli.py, run in-process
against those supervisors):
lib/jarvis_core/lead_state.py (lead-owner.json, its lock, pure transitions, the effective-owner
resolver, request archives) and lib/jarvis_core/lead_quota.py (settings, normalized quota
readings, target admission, episodes, cooldown, decide, the bounded reader job).

Fake clocks and temp homes only for the policy: no sleep windows, no network, no live quota
read, no agent. The processes started are this suite's own: short python children
(BoundedJob; a fake agy/claude on PATH proves the snapshot job runs neither), and for the
supervisor, supervisors run through __main__.py on PTYs the test opens, the fake CLIs and
prepare commands they start, their sleep tools, and sleep processes standing in for
workers. tearDown stops each by PID, re-verified by start time; nothing else is signalled.

  python3 -I -B eval/lead_handover_test.py -v
"""
import contextlib
import copy
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import types
import unittest
import unittest.mock

HERE = Path(__file__).resolve().parent
TPL = HERE.parent / "plugins/jarvis/skills/setup/templates"
LIB = TPL / "handoffs/bin/lib"
sys.dont_write_bytecode = True
sys.path.insert(0, str(LIB))

from jarvis_core import Die, bridge, context, lead_cli, lead_quota, lead_state, lead_supervisor, pr_watch, procs, watch, watch_pending  # noqa: E402
from jarvis_core.lead_quota import Settings  # noqa: E402
from jarvis_core.lead_state import Busy, Conflict, StateError  # noqa: E402

BASH = os.environ.get("CORE_TEST_BASH") or shutil.which("bash")
PY = sys.executable
NOW = 1_800_000_000
S = Settings()
SUP = {"pid": 4242, "start": "Thu_Jan_15_08:00:00_2027", "boot_id": "b" * 32}
OK = {"limited": False, "damaged": False, "reason": "ok"}
HANDOVER_KEYS = ("JARVIS_LEAD_HANDOVER_PCT", "JARVIS_LEAD_FAILOVER_AGENT", "JARVIS_LEAD_FAILOVER_MODEL",
                 "JARVIS_LEAD_FAILOVER_EFFORT", "JARVIS_LEAD_HANDOVER_COOLDOWN_MIN",
                 "JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT", "JARVIS_LEAD_HANDOVER_GRACE_SEC",
                 "JARVIS_LEAD_HANDOVER_READY_SEC", "JARVIS_LEAD_HANDOVER_STALE_MIN")


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def usage(used5=10, used7=10, ts=NOW - 60, r5=NOW + 3600, r7=NOW + 86400):
    d = {"ts": ts}
    if used5 is not None:
        d["five_hour"] = {"used_percentage": used5, "resets_at": r5}
    if used7 is not None:
        d["seven_day"] = {"used_percentage": used7, "resets_at": r7}
    return d


def cobs(used5=10, used7=10, settings=S, **kw):
    return lead_quota.claude_observation(usage(used5, used7, **kw), NOW, settings)


def agyq(r5=80, r7=80, ts=NOW - 60, resets5=None, resets7=None):
    """read_agy_quota's shape for a fresh reading."""
    w = lambda p, r: None if p is None else {"remaining_pct": p, "resets": r}  # noqa: E731
    return {"ts": ts, "age_min": (NOW - ts) // 60, "stale": not 0 <= NOW - ts <= 3600,
            "five_hour": w(r5, resets5), "weekly": w(r7, resets7)}


def aobs(r5=80, r7=80, band="green", now=NOW, **kw):
    return lead_quota.agy_observation(agyq(r5, r7, **kw), now, S, (band, False, False) if band else None)


def owner(agent="agy", gen=1, model=None, effort=None):
    model = model or {"agy": "gemini-4-neon-high", "claude": "claude-opus-5-5"}[agent]
    effort = effort if effort is not None else ("high" if agent == "claude" else "")
    return lead_state.initial("/repo", "/repo/handoffs/OPEN.md", "tmux", "%1", dict(SUP),
                              lead_state.owner_tuple(agent, model, effort, gen))


def live_owner(agent="agy", gen=1):
    """owner(), its supervisor this test's own process: one that runs."""
    return dict(owner(agent, gen), supervisor={"pid": os.getpid(), "start": lead_supervisor.procs.lstart_of(os.getpid()),
                                               "boot_id": "b" * 32})


def tree(top):
    """Every file under top with its bytes, and every directory: what a refusal must leave as it was."""
    out = {}
    for d, dirs, files in os.walk(top):
        out[d] = None
        for n in files:
            p = os.path.join(d, n)
            with open(p, "rb") as f:
                out[p] = f.read()
    return out


def target_claude():
    return {"agent": "claude", "model": "claude-opus-5-5", "effort": "high"}


def make_ctx(root, **config):
    return context.Context(root, os.path.realpath(root), "handoffs/OPEN.md", "fakeh", "lead", "", os.path.join(root, "jh"),
                           os.path.join(root, "cc"), BASH, os.path.join(root, "handoffs/bin/jarvis"), root, str(LIB), [],
                           context.Config(config))


class Temp(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="lead-handover-test."))
        self.root = os.path.join(self.tmp, "repo")
        self.state = os.path.join(self.root, "handoffs/.jarvis")
        self.jhome = os.path.join(self.root, "jh")
        os.makedirs(self.state)
        os.makedirs(self.jhome)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, path, text, mode=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(path, mode)

    def owner_file(self):
        return lead_state.owner_path(self.state)

    def tmp_left(self):
        return [n for n in os.listdir(self.state) if n.startswith(".tmp.")]


# ---------------------------------------------------------------- settings

class SettingsTest(unittest.TestCase):
    def test_defaults_from_an_empty_config(self):
        s = Settings.from_raw(context.Config({}).raw)
        self.assertEqual(s.error, "")
        self.assertEqual(s.as_dict(), Settings().as_dict())
        self.assertEqual((s.pct, s.cooldown_min, s.hysteresis, s.grace_sec, s.ready_sec, s.stale_min), (5, 60, 10, 120, 90, 20))
        self.assertTrue(s.enabled)
        self.assertEqual(s.floor, 15)

    def test_defaults_sh_and_jarvis_conf(self):
        defaults = LIB / "defaults.sh"
        script = '. "$1"; for k in %s; do printf "%%s=%%s\\n" "$k" "${!k}"; done' % " ".join(HANDOVER_KEYS)
        env = {k: v for k, v in os.environ.items() if not k.startswith("JARVIS_")}
        out = subprocess.run([BASH, "-c", script, "x", str(defaults)], env=env, stdout=subprocess.PIPE, check=True).stdout.decode()
        vals = dict(line.split("=", 1) for line in out.splitlines())
        s = Settings.from_raw(lambda k, d=None: vals.get(k, d))
        self.assertEqual(s.error, "")
        self.assertEqual(s.as_dict(), Settings().as_dict(), "defaults.sh and lead_quota agree")
        env.update(JARVIS_LEAD_HANDOVER_PCT="7", JARVIS_LEAD_FAILOVER_MODEL="x")
        out = subprocess.run([BASH, "-c", script, "x", str(defaults)], env=env, stdout=subprocess.PIPE, check=True).stdout.decode()
        self.assertIn("JARVIS_LEAD_HANDOVER_PCT=7\n", out, "an exported value is kept")
        self.assertIn("JARVIS_LEAD_FAILOVER_MODEL=x\n", out)
        conf = (TPL / "handoffs/jarvis.conf").read_text()
        for k in HANDOVER_KEYS:
            self.assertIn("\n# %s=" % k, conf, "jarvis.conf shows %s, commented" % k)
            self.assertNotIn("\n%s=" % k, conf)

    def test_invalid_values_turn_automatic_requests_off(self):
        bad = {"JARVIS_LEAD_HANDOVER_PCT": ["51", "-1", "5.5", "x", "1e1"],
               "JARVIS_LEAD_HANDOVER_COOLDOWN_MIN": ["0", "10081"], "JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT": ["0", "50"],
               "JARVIS_LEAD_HANDOVER_GRACE_SEC": ["9", "601"], "JARVIS_LEAD_HANDOVER_READY_SEC": ["9", "601"],
               "JARVIS_LEAD_HANDOVER_STALE_MIN": ["0", "61"], "JARVIS_LEAD_FAILOVER_AGENT": ["codex", "opencode", "AUTO"]}
        for k, values in bad.items():
            for v in values:
                s = Settings.from_raw(context.Config({k: v}).raw)
                self.assertIn(k, s.error, (k, v))
                self.assertFalse(s.enabled)
                d = lead_quota.decide(owner(), s, cobs(), aobs(), OK, NOW)
                self.assertEqual(d.action, "none")
                self.assertTrue(d.reason.startswith("invalid-settings"), d.reason)
        for edge in ({"JARVIS_LEAD_HANDOVER_PCT": "50", "JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT": "49"},
                     {"JARVIS_LEAD_HANDOVER_COOLDOWN_MIN": "10080", "JARVIS_LEAD_HANDOVER_STALE_MIN": "60"}):
            self.assertEqual(Settings.from_raw(context.Config(edge).raw).error, "", edge)

    def test_auto_maps_both_directions_with_pinned_defaults(self):
        self.assertEqual(S.target_for("agy"), ({"agent": "claude", "model": "claude-opus-5-5", "effort": "high"}, None))
        self.assertEqual(S.target_for("claude"), ({"agent": "agy", "model": "gemini-4-neon-high", "effort": ""}, None))
        self.assertEqual(S.target_for("codex"), (None, "unsupported-source: codex"))
        self.assertEqual(S.target_for("opencode")[1], "unsupported-source: opencode")

    def test_explicit_targets(self):
        c = Settings.from_raw(context.Config({"JARVIS_LEAD_FAILOVER_AGENT": "claude", "JARVIS_LEAD_FAILOVER_MODEL": "claude-sonnet-5-5",
                                              "JARVIS_LEAD_FAILOVER_EFFORT": "medium"}).raw)
        self.assertEqual(c.error, "")
        self.assertEqual(c.target_for("agy")[0], {"agent": "claude", "model": "claude-sonnet-5-5", "effort": "medium"})
        self.assertEqual(c.target_for("claude"), (None, "target-is-source"), "an explicit target equal to the source suppresses transfer")
        a = Settings.from_raw(context.Config({"JARVIS_LEAD_FAILOVER_AGENT": "agy", "JARVIS_LEAD_FAILOVER_MODEL": "gemini-4-neon-low"}).raw)
        self.assertEqual(a.target_for("claude")[0], {"agent": "agy", "model": "gemini-4-neon-low", "effort": ""})
        self.assertEqual(a.target_for("agy"), (None, "target-is-source"))
        none = Settings.from_raw(context.Config({"JARVIS_LEAD_FAILOVER_AGENT": "none"}).raw)
        self.assertEqual((none.error, none.enabled, none.target_for("agy")), ("", False, (None, "disabled")))

    def test_model_and_effort_validation_and_fable(self):
        bad = [{"JARVIS_LEAD_FAILOVER_MODEL": "claude-opus-5-5"},                        # model with auto
               {"JARVIS_LEAD_FAILOVER_EFFORT": "high"},                                  # effort with auto
               {"JARVIS_LEAD_FAILOVER_AGENT": "none", "JARVIS_LEAD_FAILOVER_MODEL": "x"},
               {"JARVIS_LEAD_FAILOVER_AGENT": "claude", "JARVIS_LEAD_FAILOVER_MODEL": "claude-fable-5-1"},
               {"JARVIS_LEAD_FAILOVER_AGENT": "claude", "JARVIS_LEAD_FAILOVER_MODEL": "Claude-FABLE"},
               {"JARVIS_LEAD_FAILOVER_AGENT": "claude", "JARVIS_LEAD_FAILOVER_MODEL": "gemini-4-neon-high"},
               {"JARVIS_LEAD_FAILOVER_AGENT": "claude", "JARVIS_LEAD_FAILOVER_EFFORT": "xhigh"},
               {"JARVIS_LEAD_FAILOVER_AGENT": "claude", "JARVIS_LEAD_FAILOVER_MODEL": "claude-opus 5"},
               {"JARVIS_LEAD_FAILOVER_AGENT": "agy", "JARVIS_LEAD_FAILOVER_MODEL": "claude-opus-5-5"},
               {"JARVIS_LEAD_FAILOVER_AGENT": "agy", "JARVIS_LEAD_FAILOVER_EFFORT": "high"},
               {"JARVIS_LEAD_FAILOVER_AGENT": "agy", "JARVIS_LEAD_FAILOVER_MODEL": "fable-x"}]
        for cfg in bad:
            s = Settings.from_raw(context.Config(cfg).raw)
            self.assertTrue(s.error, cfg)
            self.assertFalse(s.enabled, cfg)
        self.assertIn("Fable never runs Jarvis", Settings.from_raw(context.Config(bad[3]).raw).error)
        for args in (("claude", "claude-fable-5-1"), ("agy", "x-fable"), ("claude", "", "max"), ("agy", "", "low"), ("codex", "gpt-6-astra")):
            with self.assertRaises(ValueError, msg=args):
                S.manual_target(*args)
        self.assertEqual(S.manual_target("claude"), target_claude())
        self.assertEqual(S.manual_target("agy", "gemini-4-neon-low"), {"agent": "agy", "model": "gemini-4-neon-low", "effort": ""})

    def test_saved_settings_round_trip(self):
        s = Settings(8, "claude", "claude-sonnet-5-5", "low", 5, 7, 300, 33, 9, 11)  # no field at its default
        self.assertEqual(Settings.from_saved(json.loads(json.dumps(s.as_dict()))).as_dict(), s.as_dict())


# ---------------------------------------------------------------- observations

class ClaudeObservationTest(Temp):
    def test_exact_boundary_and_fractions(self):
        cases = [(95, "low", "low-5h"), (95.0, "low", "low-5h"), (94.99, None, "source-ok"), (95.5, "low", "low-5h"),
                 (99.999, "low", "low-5h"), (100, "emergency", "zero"), (0, None, "source-ok")]
        for used, kind, reason in cases:
            o = cobs(used, 10)
            self.assertEqual(lead_quota.classify_source(o, S), (kind, reason), used)
        self.assertEqual(cobs(94.5, 10)["five_hour_remaining"], 5.5, "not rounded")
        self.assertEqual(lead_quota.classify_source(cobs(10, 95), S), ("low", "low-7d"))
        self.assertEqual(lead_quota.classify_source(cobs(96, 97), S), ("low", "low-both"))
        self.assertEqual(lead_quota.classify_source(cobs(97, 100), S), ("emergency", "zero"))

    def test_low_window_with_the_other_missing(self):
        o = cobs(96, None)
        self.assertEqual((o["valid_5h"], o["valid_7d"]), (True, False))
        self.assertEqual(lead_quota.classify_source(o, S), ("low", "low-5h"))
        o = cobs(None, 96)
        self.assertEqual(lead_quota.classify_source(o, S), ("low", "low-7d"))
        o = lead_quota.claude_observation(usage(96, 10, r7="soon"), NOW, S)
        self.assertEqual(lead_quota.classify_source(o, S), ("low", "low-5h"), "a 7d with no numeric reset is unknown")
        self.assertFalse(o["valid_7d"])
        self.assertIn("7d unknown", o["reason"])

    def test_bad_fields_are_never_numbers(self):
        raw = '{"ts": %d, "five_hour": {"used_percentage": NaN, "resets_at": %d}, "seven_day": {"used_percentage": Infinity, "resets_at": %d}}'
        o = lead_quota.claude_observation(json.loads(raw % (NOW - 60, NOW + 60, NOW + 60)), NOW, S)
        self.assertEqual((o["valid_5h"], o["valid_7d"]), (False, False))
        self.assertEqual(lead_quota.classify_source(o, S)[0], None)
        for bad in (True, False, "95", -1, 100.01, None, [95]):
            o = cobs(bad, None)
            self.assertFalse(o["valid_5h"], bad)
            self.assertIsNone(lead_quota.classify_source(o, S)[0], bad)
        for ts in (True, "now", None, float("nan")):
            o = lead_quota.claude_observation(usage(100, 100, ts=ts), NOW, S)
            self.assertEqual(o["coverage"], "invalid", ts)
            self.assertIsNone(lead_quota.classify_source(o, S)[0], "a zero window in a bad reading decides nothing")
        self.assertEqual(lead_quota.claude_observation(usage(100, 100, ts=NOW + 1), NOW, S)["coverage"], "future")
        self.assertEqual(lead_quota.claude_observation(usage(100, 100), NOW, S)["coverage"], "fresh")

    def test_staleness_uses_the_tighter_limit(self):
        self.assertEqual(cobs(96, 10, ts=NOW - 20 * 60)["coverage"], "fresh")
        self.assertEqual(cobs(96, 10, ts=NOW - 20 * 60 - 1)["coverage"], "stale", "handover stale 20 < JARVIS_STALE_MIN 30")
        tight = Settings.from_raw(context.Config({"JARVIS_STALE_MIN": "5"}).raw)
        self.assertEqual(cobs(96, 10, settings=tight, ts=NOW - 6 * 60)["coverage"], "stale", "JARVIS_STALE_MIN 5 wins")
        o = cobs(100, 100, ts=NOW - 3600)
        self.assertEqual(lead_quota.classify_source(o, S), (None, "source-unknown: claude reading stale"))

    def test_expired_reset_invalidates_the_window(self):
        o = cobs(96, 10, r5=NOW)
        self.assertFalse(o["valid_5h"], "a reset at now has passed: never read as 100% left")
        self.assertIn("5h reset passed", o["reason"])
        self.assertIsNone(lead_quota.classify_source(o, S)[0])

    def test_machine_file_precedence(self):
        local = os.path.join(self.state, "usage.json")
        machine = os.path.join(self.jhome, "usage.json")
        self.write(local, json.dumps(usage(96, 10)))
        self.assertEqual(lead_quota.read_claude_usage(self.jhome, self.state)[0]["five_hour"]["used_percentage"], 96, "machine absent: local")
        self.write(machine, "")
        self.assertEqual(lead_quota.read_claude_usage(self.jhome, self.state)[0]["five_hour"]["used_percentage"], 96, "machine empty: local")
        self.write(machine, "{not json")
        self.assertEqual(lead_quota.read_claude_usage(self.jhome, self.state), (None, "invalid"), "malformed machine file is not bypassed")
        self.write(machine, json.dumps(usage(10, 10, ts=NOW - 7200)))
        d, err = lead_quota.read_claude_usage(self.jhome, self.state)
        self.assertEqual(lead_quota.claude_observation(d, NOW, S, err)["coverage"], "stale", "a stale machine file is not bypassed")
        self.write(machine, json.dumps(usage(50, 10)) + " " * (64 * 1024))
        self.assertEqual(lead_quota.read_claude_usage(self.jhome, self.state), (None, "invalid"), "over 64 KiB")
        os.unlink(machine)
        os.symlink(local, machine)
        self.assertEqual(lead_quota.read_claude_usage(self.jhome, self.state), (None, "invalid"), "a symlink is refused")
        os.unlink(machine)
        os.unlink(local)
        self.assertEqual(lead_quota.read_claude_usage(self.jhome, self.state), (None, "missing"))
        self.assertEqual(lead_quota.claude_observation(None, NOW, S, "missing")["coverage"], "missing")


class AgyObservationTest(Temp):
    def setUp(self):
        Temp.setUp(self)
        self.mod = lead_quota.provider_module(make_ctx(self.root))
        self.assertIsNotNone(self.mod, "jarvis-provider.py loads")

    def read(self, five, weekly, ts=NOW - 60, r5=None, r7=None):
        data = {"schema": 1, "ts": ts, "gemini": {"five_hour": None if five is None else {"remaining_pct": five, "resets": r5},
                                                    "weekly": None if weekly is None else {"remaining_pct": weekly, "resets": r7}}}
        self.write(os.path.join(self.jhome, "agy-quota.json"), json.dumps(data))
        q = self.mod.read_agy_quota(self.jhome, NOW * 1000)
        qb = self.mod.quota_band(q, self.mod.AGY_LIMITS) if q and not q["stale"] else None
        return lead_quota.agy_observation(q, NOW, S, qb)

    def test_boundary_missing_and_zero(self):
        self.assertEqual(lead_quota.classify_source(self.read(5, 80), S), ("low", "low-5h"))
        self.assertEqual(lead_quota.classify_source(self.read(6, 80), S), (None, "source-ok"))
        self.assertEqual(lead_quota.classify_source(self.read(None, 4), S), ("low", "low-7d"), "the other window missing")
        self.assertEqual(lead_quota.classify_source(self.read(0, 80), S), ("emergency", "zero"))
        self.assertEqual(lead_quota.classify_source(self.read(18, 80), S), (None, "source-ok"), "red by agy's cut, above threshold")
        self.assertEqual(self.read(18, 80)["band"], "red")

    def test_stale_future_and_malformed(self):
        self.assertEqual(self.read(3, 80, ts=NOW - 20 * 60 - 1)["coverage"], "stale")
        self.assertEqual(self.read(3, 80, ts=NOW + 5)["coverage"], "future")
        self.assertEqual(self.read(3, 80, ts=NOW - 20 * 60)["coverage"], "fresh")
        self.assertEqual(self.read(101, 80)["coverage"], "missing", "read_agy_quota refuses it")
        self.assertIsNone(lead_quota.classify_source(self.read(3, 80, ts=NOW - 3000), S)[0])
        o = lead_quota.agy_observation(dict(agyq(), five_hour={"remaining_pct": True, "resets": None}), NOW, S)
        self.assertFalse(o["valid_5h"], "a bool is not a percentage")

    def test_expired_reset_versus_unknown_reset_string(self):
        o = self.read(3, 80, r5="2026-01-01T00:00:00Z")
        self.assertFalse(o["valid_5h"], "an ISO reset in the past invalidates the window")
        self.assertIsNone(lead_quota.classify_source(o, S)[0])
        o = self.read(3, 80, r5="2026-01-01T10:00:00+11:00")
        self.assertFalse(o["valid_5h"])
        o = self.read(3, 80, r5="2026-12-08 12:12 AEDT")
        self.assertTrue(o["valid_5h"], "a zone name is ambiguous: informational only")
        self.assertEqual(lead_quota.classify_source(o, S), ("low", "low-5h"))
        o = self.read(3, 80, r5="2027-06-01T00:00:00Z")
        self.assertTrue(o["valid_5h"], "a future reset leaves it valid")
        self.assertIsNone(lead_quota.parse_reset("2026-12-08 12:12"), "no offset: ambiguous")


# ---------------------------------------------------------------- target admission and health

def report(rows=(), machine=None, local=None):
    return {"providers": list(rows), "coverage": {"machine": machine or {"missing": False, "warnings": [], "truncated_bytes": 0},
                                                  "local": local or {"pending": 0, "mirror_pending": 0}}}


def row(bucket, band="unknown", reason="unobserved", **kw):
    r = {"bucket": bucket, "band": band, "reason": reason, "coverage_incomplete": False, "last_failure": None,
         "recovery": "unverified", "expires_at_ms": None, "red_until_ms": None}
    r.update(kw)
    return r


class TargetTest(Temp):
    def test_incomplete_target_never_admitted(self):
        for o in (cobs(10, None), cobs(None, 10), cobs(10, 10, r7=None), cobs(10, 10, r5=NOW - 1), cobs(10, 10, ts=NOW - 7200),
                  lead_quota.claude_observation(None, NOW, S), aobs(80, None), aobs(None, 80)):
            why = lead_quota.admit_target(o, OK, S)
            self.assertTrue(why and why.startswith("target-unknown"), (o, why))
            d = lead_quota.decide(owner(), S, aobs(3, 80), o, OK, NOW)
            self.assertEqual(d.action, "hold", o)

    def test_floor_is_threshold_plus_hysteresis_in_both_windows(self):
        self.assertTrue(lead_quota.admit_target(cobs(85, 10), OK, S).startswith("target-low: 5h 15"))
        self.assertTrue(lead_quota.admit_target(cobs(10, 85), OK, S).startswith("target-low: 7d"))
        self.assertIsNone(lead_quota.admit_target(cobs(84.99, 84.99), OK, S))
        self.assertTrue(lead_quota.admit_target(aobs(15, 80), OK, S).startswith("target-low"))
        self.assertIsNone(lead_quota.admit_target(aobs(16, 80, band="amber"), OK, S), "amber is fine when fresh and above the floor")

    def test_red_bands_veto(self):
        self.assertEqual(lead_quota.admit_target(cobs(76, 10), OK, S, band="red"), "target-red",
                         "Claude's caps band red (75% used) vetoes a target with 24% left")
        self.assertEqual(lead_quota.admit_target(cobs(40, 10), OK, S, band="red"), "target-red", "red from burn or pace, 60% left")
        mod = lead_quota.provider_module(make_ctx(self.root))
        q = agyq(18, 80)
        o = lead_quota.agy_observation(q, NOW, S, mod.quota_band(q, mod.AGY_LIMITS))
        self.assertEqual(o["band"], "red", "agy's red_5h cut is 20")
        self.assertEqual(lead_quota.admit_target(o, OK, S), "target-red")
        q = agyq(80, 14)
        self.assertEqual(lead_quota.admit_target(lead_quota.agy_observation(q, NOW, S, mod.quota_band(q, mod.AGY_LIMITS)), OK, S),
                         "target-low: 7d 14% left, needs over 15%")
        q = agyq(80, 16)
        self.assertEqual(mod.quota_band(q, mod.AGY_LIMITS)[0], "amber")
        self.assertIsNone(lead_quota.admit_target(lead_quota.agy_observation(q, NOW, S, mod.quota_band(q, mod.AGY_LIMITS)), OK, S),
                          "amber, fresh and above the floor: admitted")
        strict = {"red_5h": 20, "amber_5h": 50, "red_7d": 30, "amber_7d": 40}
        self.assertEqual(lead_quota.admit_target(lead_quota.agy_observation(agyq(80, 25), NOW, S, mod.quota_band(agyq(80, 25), strict)), OK, S),
                         "target-red", "a configured agy cut above the floor vetoes")

    def test_source_red_above_threshold_is_not_a_trigger(self):
        o = dict(cobs(80, 10), band="red")
        self.assertEqual(lead_quota.decide(owner("claude"), S, o, aobs(), OK, NOW).reason, "source-ok")

    def test_unobserved_versus_damaged_ledger(self):
        key = "claude:anthropic:default"
        h = lead_quota.provider_health(report([row(key)]), "claude", "claude-opus-5-5", NOW)
        self.assertEqual(h, {"limited": False, "damaged": False, "reason": "ok"}, "an unobserved route is not a veto")
        self.assertFalse(lead_quota.provider_health(report(), "claude", "claude-opus-5-5", NOW)["damaged"], "no row at all: fine")
        for bad in (None, "x", report(machine={"missing": True, "warnings": []}), report(machine={"warnings": ["unreadable"], "missing": False}),
                    report(machine={"truncated_bytes": 9}), report(local={"pending": 2}),
                    report([row(key, reason="unobserved", coverage_incomplete=True)]),
                    report([row(key, reason="machine telemetry incomplete or unreadable")])):
            h = lead_quota.provider_health(bad, "claude", "claude-opus-5-5", NOW)
            self.assertTrue(h["damaged"], bad)
            self.assertEqual(lead_quota.admit_target(cobs(), h, S), "target-telemetry-damaged")
        d = lead_quota.decide(owner(), S, aobs(3, 80), cobs(), lead_quota.provider_health(None, "claude", "x", NOW), NOW)
        self.assertEqual((d.action, d.reason), ("hold", "target-telemetry-damaged"))

    def test_model_scoped_red_from_the_real_reducer(self):
        mod = lead_quota.provider_module(make_ctx(self.root))
        ev = {"event_id": "e1", "event": "provider.limit", "observed_at_ms": (NOW - 60) * 1000, "agent": "claude",
              "model": "claude-opus-5-5", "source": "hook", "quality": "observed", "run_id": "r", "invocation": 1,
              "limit": {"evidence": "structured", "scope_model": "claude-opus-5-5", "status_code": 429, "kind": "rate"}}
        rows = mod.reduce_providers([ev], NOW * 1000, [{"agent": "claude"}])
        rep = report(rows)
        h = lead_quota.provider_health(rep, "claude", "claude-opus-5-5", NOW)
        self.assertTrue(h["limited"], rows)
        self.assertIn("claude:anthropic:default:model:claude-opus-5-5", h["reason"])
        self.assertFalse(lead_quota.provider_health(rep, "claude", "claude-sonnet-5-5", NOW)["limited"], "another model is not vetoed")
        self.assertEqual(lead_quota.admit_target(cobs(), h, S), "target-limited: " + h["reason"])
        later = NOW + 20 * 60
        rows = mod.reduce_providers([ev], later * 1000, [{"agent": "claude"}])
        self.assertTrue(lead_quota.provider_health(report(rows), "claude", "claude-opus-5-5", later)["limited"],
                        "a 429 neither recovered nor expired still vetoes")
        rec = dict(ev, event_id="e2", event="provider.recovered", observed_at_ms=(later - 30) * 1000, limit=None)
        rows = mod.reduce_providers([ev, rec], later * 1000, [{"agent": "claude"}])
        self.assertFalse(lead_quota.provider_health(report(rows), "claude", "claude-opus-5-5", later)["limited"], "verified recovery")
        agy_red = row("agy:google:default", band="red", reason="gemini quota low", source_confidence="quota")
        self.assertTrue(lead_quota.provider_health(report([agy_red]), "agy", "gemini-4-neon-high", NOW)["limited"])


# ---------------------------------------------------------------- decide

class DecideTest(unittest.TestCase):
    def test_request_both_directions(self):
        d = lead_quota.decide(owner("agy"), S, aobs(4, 80), cobs(), OK, NOW)
        self.assertEqual((d.action, d.request_reason, d.emergency, d.target), ("request", "low-5h", False, target_claude()))
        d = lead_quota.decide(owner("claude"), S, cobs(10, 96), aobs(), OK, NOW)
        self.assertEqual((d.action, d.request_reason, d.target["agent"]), ("request", "low-7d", "agy"))

    def test_zero_and_bound_limit_are_emergencies(self):
        d = lead_quota.decide(owner("agy"), S, aobs(0, 80), cobs(), OK, NOW)
        self.assertEqual((d.action, d.request_reason, d.emergency), ("request", "zero", True))
        d = lead_quota.decide(owner("agy"), S, aobs(90, 90), cobs(), OK, NOW, limit=True)
        self.assertEqual((d.action, d.request_reason, d.emergency), ("request", "limit", True), "a bound limit beats a stale high reading")
        d = lead_quota.decide(owner("agy"), S, lead_quota.observation("agy"), cobs(), OK, NOW, limit=True)
        self.assertEqual(d.request_reason, "limit", "with no reading at all")
        d = lead_quota.decide(owner("agy"), S, aobs(0, 80), cobs(10, None), OK, NOW)
        self.assertEqual(d.action, "hold", "an emergency still needs a healthy target")

    def test_unknown_source_and_disabled(self):
        self.assertEqual(lead_quota.decide(owner(), S, lead_quota.observation("agy"), cobs(), OK, NOW).action, "none")
        off = Settings.from_raw(context.Config({"JARVIS_LEAD_HANDOVER_PCT": "0"}).raw)
        for o, lim in ((aobs(0, 0), False), (aobs(90, 90), True)):
            d = lead_quota.decide(owner(), off, o, cobs(), OK, NOW, limit=lim)
            self.assertEqual((d.action, d.reason), ("none", "disabled"), "0 disables emergencies too")
        none = Settings.from_raw(context.Config({"JARVIS_LEAD_FAILOVER_AGENT": "none"}).raw)
        self.assertEqual(lead_quota.decide(owner(), none, aobs(0, 0), cobs(), OK, NOW).reason, "disabled")
        same = Settings.from_raw(context.Config({"JARVIS_LEAD_FAILOVER_AGENT": "agy"}).raw)
        self.assertEqual(lead_quota.decide(owner("agy"), same, aobs(0, 0), cobs(), OK, NOW).reason, "target-is-source")

    def test_unsupported_source_scope_unowned_and_supervisor(self):
        doc = owner()
        doc["active"] = dict(doc["active"], agent="codex")  # never valid on disk; the policy still refuses it
        self.assertEqual(lead_quota.decide(doc, S, aobs(0, 0), cobs(), OK, NOW).reason, "unsupported-source: codex")
        self.assertEqual(lead_quota.decide(owner(), S, aobs(0, 0), cobs(), OK, NOW, scope_error="unsupported-owner-scope: x").reason,
                         "unsupported-owner-scope: x")
        self.assertEqual(lead_quota.decide(None, S, aobs(0, 0), cobs(), OK, NOW).reason, "unowned")
        self.assertEqual(lead_quota.decide(owner(), S, aobs(0, 0), cobs(), OK, NOW, supervisor_ok=False).reason, "supervisor-unavailable")
        doc = owner()
        doc["supervisor"] = None
        self.assertEqual(lead_quota.decide(doc, S, aobs(0, 0), cobs(), OK, NOW).reason, "supervisor-unavailable")
        self.assertEqual(lead_quota.decide(owner(), S, aobs(3, 80), cobs(), OK, NOW, preflight_error="claude not on PATH").reason,
                         "target-unavailable: claude not on PATH")
        doc = lead_state.open_request(owner(), target_claude(), "low-5h", False, S.as_dict(), NOW, 120)
        self.assertEqual(lead_quota.decide(doc, S, aobs(0, 0), cobs(), OK, NOW).reason, "transition-in-progress: preparing")

    def test_bound_limit_needs_this_generation(self):
        act = owner("agy", gen=3)["active"]
        self.assertTrue(lead_quota.bound_limit({"agent": "agy", "generation": 3, "terminal": "%1"}, act, "%1"))
        for rec in ({"agent": "agy", "generation": 2, "terminal": "%1"}, {"agent": "agy", "terminal": "%1"},
                    {"agent": "agy", "generation": "3", "terminal": "%1"}, {"agent": "claude", "generation": 3, "terminal": "%1"},
                    {"agent": "agy", "generation": 3, "terminal": "%2"}, None, "lead-limit"):
            self.assertFalse(lead_quota.bound_limit(rec, act, "%1"), rec)
        self.assertFalse(lead_quota.bound_limit({"agent": "agy", "generation": 3, "terminal": "%1"}, None, "%1"))


# ---------------------------------------------------------------- episodes, cooldown, recovery

class EpisodeTest(Temp):
    def test_attempt_consumed_on_request_and_survives_config_changes(self):
        doc = lead_state.open_request(owner(), target_claude(), "low-5h", False, S.as_dict(), NOW, S.grace_sec)
        ep = doc["episodes"]["agy"]
        self.assertTrue(ep["attempted"])
        self.assertEqual(doc["last_attempt_at"], NOW)
        doc, _ = lead_state.abort_request(doc, doc["request"]["id"], "target went red", NOW + 5)
        self.assertEqual(doc["phase"], "active")
        self.assertTrue(doc["episodes"]["agy"]["attempted"], "failure doesn't clear the attempt")
        later = NOW + 30 * 86400
        for cfg in ({}, {"JARVIS_LEAD_HANDOVER_PCT": "20"}, {"JARVIS_LEAD_HANDOVER_COOLDOWN_MIN": "1"},
                    {"JARVIS_LEAD_HANDOVER_HYSTERESIS_PCT": "1"}, {"JARVIS_LEAD_FAILOVER_AGENT": "claude"}):
            s = Settings.from_raw(context.Config(cfg).raw)
            d = lead_quota.decide(doc, s, aobs(3, 80), cobs(), OK, later)
            self.assertEqual(d.action, "hold", cfg)
            self.assertTrue(d.reason.startswith("episode-attempted"), d.reason)
        # repeated lows, a cleared limit and unknown readings don't rearm it either
        for o in (aobs(3, 80), aobs(0, 80), lead_quota.observation("agy"), aobs(None, 60, ts=NOW - 7200)):
            doc["episodes"]["agy"] = lead_quota.observe_episode(doc["episodes"]["agy"], o, S, later)
            self.assertTrue(doc["episodes"]["agy"]["attempted"])

    def test_two_distinct_recovery_observations_rearm(self):
        ep = lead_quota.observe_episode(None, aobs(3, 80), S, NOW)
        self.assertEqual((ep["attempted"], ep["recovered_observations"], ep["low_since"]), (False, 0, NOW))
        ep["attempted"] = True
        t = NOW + 3600
        good = lambda ts, **kw: aobs(60, 60, ts=ts, now=ts + 1, **kw)  # noqa: E731
        ep = lead_quota.observe_episode(ep, good(t), S, t + 1)
        self.assertEqual(ep["recovered_observations"], 1)
        self.assertIsNotNone(lead_quota.observe_episode(ep, good(t), S, t + 100), "the same reading reread doesn't count")
        self.assertEqual(lead_quota.observe_episode(ep, good(t), S, t + 100)["recovered_observations"], 1)
        self.assertEqual(lead_quota.observe_episode(ep, good(t + 59), S, t + 100)["recovered_observations"], 1, "under 60 s apart")
        self.assertEqual(lead_quota.observe_episode(ep, aobs(15, 60, ts=t + 70, now=t + 71), S, t + 100)["recovered_observations"], 1,
                         "at the floor: neither low nor healthy, unchanged")
        self.assertEqual(lead_quota.observe_episode(ep, good(t + 70, band="red"), S, t + 100)["recovered_observations"], 1, "red isn't recovery")
        self.assertIsNone(lead_quota.observe_episode(ep, good(t + 60), S, t + 100), "two distinct observations 60 s apart: rearmed")
        low = lead_quota.observe_episode(ep, aobs(4, 60, ts=t + 61, now=t + 62), S, t + 100)
        self.assertEqual((low["recovered_observations"], low["attempted"], low["episode_id"]), (0, True, ep["episode_id"]),
                         "a low in between starts the count over, same episode")
        self.assertEqual(lead_quota.observe_episode(low, good(t - 5), S, t + 100)["recovered_observations"], 0, "an older producer timestamp")
        c = lead_quota.observe_episode(None, cobs(10, 10), S, NOW)
        self.assertIsNone(c, "healthy with no episode: nothing to open")
        self.assertIsNotNone(lead_quota.observe_episode(None, aobs(90, 90), S, NOW, limit=True), "a bound limit opens one")

    def test_reset_time_passing_is_not_recovery(self):
        ep = dict(lead_quota.observe_episode(None, cobs(97, 10), S, NOW), attempted=True)
        o = cobs(97, 10, r5=NOW - 1)  # the 5h reset has passed: invalid, not 100% left
        self.assertEqual(lead_quota.observe_episode(ep, o, S, NOW), ep)

    def test_cooldown_persisted_across_restarts(self):
        lead_state.create(self.state, owner())
        doc = lead_state.load(self.state)
        doc = lead_state.update(self.state, lambda d: lead_state.open_request(d, target_claude(), "low-5h", False, S.as_dict(), NOW, 120),
                                revision=doc["revision"])
        rid = doc["request"]["id"]
        doc = lead_state.update(self.state, lambda d: lead_state.abort_request(d, rid, "target red", NOW + 10)[0], request_id=rid)
        # the agy episode recovers and a new low opens a new one: only the cooldown stands now
        t = NOW + 600

        def rearm_then_low(d):
            for ts in (t, t + 60):
                d["episodes"]["agy"] = lead_quota.observe_episode(d["episodes"]["agy"], aobs(60, 60, ts=ts, now=ts), S, ts)
            assert d["episodes"]["agy"] is None
            d["episodes"]["agy"] = lead_quota.observe_episode(None, aobs(3, 60, ts=t + 120, now=t + 120), S, t + 120)
            return d
        lead_state.update(self.state, rearm_then_low)
        reloaded = lead_state.load(self.state)  # a restarted watcher
        self.assertFalse(reloaded["episodes"]["agy"]["attempted"])
        self.assertEqual(reloaded["last_attempt_at"], NOW)
        d = lead_quota.decide(reloaded, S, aobs(3, 60), cobs(), OK, NOW + 3599)
        self.assertEqual(d.action, "hold")
        self.assertTrue(d.reason.startswith("cooldown: 1 s"), d.reason)
        self.assertEqual(lead_quota.decide(reloaded, S, aobs(3, 60), cobs(), OK, NOW + 3600).action, "request")
        doc = lead_state.load(self.state)
        doc["active"] = dict(doc["active"], agent="claude", model="claude-opus-5-5", effort="high")
        self.assertEqual(lead_quota.decide(doc, S, cobs(97, 10), aobs(), OK, NOW + 60).action, "hold",
                         "the cooldown is checkout-wide, both directions")


# ---------------------------------------------------------------- owner state files

class StateFileTest(Temp):
    def test_create_load_and_modes(self):
        self.assertIsNone(lead_state.load(self.state))
        lead_state.create(self.state, owner())
        self.assertEqual(stat.S_IMODE(os.stat(self.owner_file()).st_mode), 0o600)
        self.assertEqual(lead_state.load(self.state), owner())
        with self.assertRaises(Conflict):
            lead_state.create(self.state, owner())
        self.assertEqual(self.tmp_left(), [])

    def test_untrusted_files_fail_closed_and_are_kept(self):
        good = lead_state.dumps(owner())
        cases = {"invalid json": b"{not json", "not an object": b"[]", "schema 2": lead_state.dumps(dict(owner(), schema=2)),
                 "bad phase": lead_state.dumps(dict(lead_state.open_request(owner(), target_claude(), "low-5h", False, S.as_dict(), NOW, 120),
                                                    active=None, phase="paused")),
                 "fable owner": good.replace(b"gemini-4-neon-high", b"claude-fable-5-1"),
                 "missing field": lead_state.dumps({k: v for k, v in owner().items() if k != "episodes"}),
                 "active without owner": lead_state.dumps(dict(owner(), active=None)),
                 "oversize": good + b" " * lead_state.MAX_BYTES, "bad utf-8": b"\xff\xfe"}
        for name, data in cases.items():
            with open(self.owner_file(), "wb") as fh:
                fh.write(data)
            with self.assertRaises(StateError, msg=name):
                lead_state.load(self.state)
            eff = lead_state.effective_owner(self.state, ("claude", "", ""))
            self.assertEqual((eff["source"], eff["agent"], eff["deliver"]), ("invalid", None, False), name)
            with self.assertRaises(StateError, msg=name):
                lead_state.update(self.state, lambda d: d)
            with open(self.owner_file(), "rb") as fh:
                self.assertEqual(fh.read(), data, "%s: left as it was" % name)
        os.unlink(self.owner_file())
        real = os.path.join(self.tmp, "elsewhere.json")
        with open(real, "wb") as fh:
            fh.write(good)
        os.symlink(real, self.owner_file())
        with self.assertRaisesRegex(StateError, "symlink"):
            lead_state.load(self.state)
        with self.assertRaisesRegex(StateError, "symlink"):
            lead_state.save(self.state, owner())
        self.assertTrue(os.path.islink(self.owner_file()))
        os.unlink(self.owner_file())
        os.mkdir(self.owner_file())
        with self.assertRaisesRegex(StateError, "not a regular file"):
            lead_state.load(self.state)
        os.rmdir(self.owner_file())
        with open(self.owner_file(), "wb") as fh:
            fh.write(good)
        st = os.stat(self.owner_file())
        with unittest.mock.patch.object(lead_state.os, "fstat", return_value=os.stat_result(
                (st.st_mode, st.st_ino, st.st_dev, st.st_nlink, os.getuid() + 1, st.st_gid, st.st_size, 0, 0, 0))):
            with self.assertRaisesRegex(StateError, "belongs to uid"):
                lead_state.load(self.state)
        os.unlink(self.owner_file())
        os.unlink(os.path.join(self.state, lead_state.LOCK))
        os.symlink(os.path.join(self.tmp, "lock-elsewhere"), os.path.join(self.state, lead_state.LOCK))
        with self.assertRaisesRegex(StateError, "symlink"):
            lead_state.create(self.state, owner())

    def test_atomic_write_fault_injection(self):
        lead_state.create(self.state, owner())
        before = Path(self.owner_file()).read_bytes()
        change = lambda d: lead_state.open_request(d, target_claude(), "low-5h", False, S.as_dict(), NOW, 120)  # noqa: E731
        faults = {"write": unittest.mock.patch.object(lead_state.os, "write", side_effect=OSError(28, "No space left")),
                  "fsync": unittest.mock.patch.object(lead_state.os, "fsync", side_effect=OSError(5, "EIO")),
                  "replace": unittest.mock.patch.object(lead_state.os, "replace", side_effect=OSError(18, "EXDEV")),
                  "interrupt": unittest.mock.patch.object(lead_state.os, "replace", side_effect=KeyboardInterrupt)}
        for name, patch in faults.items():
            with patch, self.assertRaises((OSError, KeyboardInterrupt), msg=name):
                lead_state.update(self.state, change, revision=1)
            self.assertEqual(Path(self.owner_file()).read_bytes(), before, "%s: old state kept" % name)
            self.assertEqual(self.tmp_left(), [], "%s: no temp file left" % name)
            self.assertEqual(lead_state.load(self.state)["revision"], 1)
        with unittest.mock.patch.object(lead_state, "_fsync_dir", side_effect=AssertionError("dir fsync")) as fs:
            with self.assertRaises(AssertionError):
                lead_state.update(self.state, change, revision=1)
            fs.assert_called_once_with(self.state)
        self.assertEqual(lead_state.load(self.state)["revision"], 2, "the rename landed before the directory fsync")

    def test_save_refuses_an_invalid_or_oversize_doc(self):
        lead_state.create(self.state, owner())
        with self.assertRaises(StateError):
            lead_state.update(self.state, lambda d: dict(d, phase="starting"))
        with self.assertRaisesRegex(StateError, "over"):
            lead_state.update(self.state, lambda d: lead_state.open_request(
                d, target_claude(), "low-5h", False, {"pad": "x" * lead_state.MAX_BYTES}, NOW, 120))
        self.assertEqual(lead_state.load(self.state), owner())


class ConcurrencyTest(Temp):
    def test_lock_contention_is_busy_not_a_wait(self):
        lead_state.create(self.state, owner())
        with lead_state.OwnerLock(self.state):
            with self.assertRaises(Busy):
                with lead_state.OwnerLock(self.state):
                    pass
            with self.assertRaises(Busy):
                lead_state.update(self.state, lambda d: d)
        self.assertEqual(lead_state.update(self.state, lambda d: d)["revision"], 2, "free again once released")
        lock = os.path.join(self.state, lead_state.LOCK)
        self.assertEqual(stat.S_IMODE(os.stat(lock).st_mode), 0o600)
        code = ("import fcntl, os, sys; fd = os.open(sys.argv[1], os.O_RDWR); fcntl.flock(fd, fcntl.LOCK_EX); "
                "sys.stdout.write('held\\n'); sys.stdout.flush(); sys.stdin.read()")
        p = subprocess.Popen([PY, "-I", "-B", "-c", code, lock], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.assertEqual(p.stdout.readline(), b"held\n")
            with self.assertRaises(Busy, msg="another process's flock"):
                lead_state.update(self.state, lambda d: d)
        finally:
            p.stdin.close()
            p.wait(timeout=10)
            p.stdout.close()
        lead_state.update(self.state, lambda d: d)

    def test_concurrent_requests_one_wins(self):
        lead_state.create(self.state, owner())
        seen_a = lead_state.load(self.state)
        seen_b = lead_state.load(self.state)  # a second watcher (watch --once) read the same revision
        req = lambda d: lead_state.open_request(d, target_claude(), "low-5h", False, S.as_dict(), NOW, 120)  # noqa: E731
        won = lead_state.update(self.state, req, revision=seen_a["revision"])
        with self.assertRaisesRegex(Conflict, "revision 2, not 1"):
            lead_state.update(self.state, req, revision=seen_b["revision"])
        with self.assertRaisesRegex(Conflict, "already in flight"):
            lead_state.update(self.state, req)
        self.assertEqual(lead_state.load(self.state)["request"]["id"], won["request"]["id"])
        rid = won["request"]["id"]
        with self.assertRaises(Conflict):
            lead_state.update(self.state, lambda d: d, request_id="0" * 32)
        with self.assertRaises(Conflict):
            lead_state.update(self.state, lambda d: d, phase="active")
        with self.assertRaises(Conflict):
            lead_state.update(self.state, lambda d: lead_state.mark_ready(d, rid, 1, "a" * 64, "b" * 64, NOW), generation=7)
        lead_state.update(self.state, lambda d: lead_state.mark_ready(d, rid, 1, "a" * 64, "b" * 64, NOW), generation=1, phase="preparing")


# ---------------------------------------------------------------- transitions

class TransitionTest(Temp):
    def test_graceful_path(self):
        doc = owner("agy", gen=4)
        doc = lead_state.open_request(doc, target_claude(), "low-7d", False, S.as_dict(), NOW, 120,
                                      source_observation=aobs(80, 3), target_observation=cobs())
        req = doc["request"]
        rid = req["id"]
        self.assertRegex(rid, "^[0-9a-f]{32}$")
        self.assertEqual((doc["phase"], req["deadline_at"], req["source"]["generation"], req["source"]["terminal"]),
                         ("preparing", NOW + 120, 4, "%1"))
        doc = lead_state.mark_prepare_sent(doc, rid)
        with self.assertRaises(Conflict):
            lead_state.mark_ready(doc, rid, 5, "a" * 64, "b" * 64, NOW + 30)
        doc = lead_state.mark_ready(doc, rid, 4, "a" * 64, "b" * 64, NOW + 30)
        self.assertEqual(lead_state.mark_ready(doc, rid, 4, "a" * 64, "b" * 64, NOW + 31), doc, "identical retry: no-op")
        with self.assertRaises(Conflict):
            lead_state.mark_ready(doc, rid, 4, "c" * 64, "b" * 64, NOW + 31)
        with self.assertRaises(Conflict):
            lead_state.begin_start(doc, rid)
        doc = lead_state.begin_quiesce(doc, rid)
        with self.assertRaises(Conflict):
            lead_state.cancel(doc, rid, NOW)
        doc = lead_state.begin_start(doc, rid)
        self.assertEqual((doc["phase"], doc["active"], doc["request"]["launch_generation"], doc["last_generation"]),
                         ("starting", None, 5, 5))
        eff = lead_state.effective_owner(self._save(doc), ("agy", "gemini-4-neon-high", ""))
        self.assertEqual((eff["source"], eff["agent"], eff["deliver"]), ("unavailable", None, False), "never the primary")
        with self.assertRaises(Conflict):
            lead_state.accept(doc, rid, 5, "sess", NOW)
        doc = lead_state.mark_launch_attempted(doc, rid)
        with self.assertRaises(Conflict):
            lead_state.mark_launch_attempted(doc, rid)
        with self.assertRaises(Conflict):
            lead_state.accept(doc, rid, 4, "sess", NOW)
        doc, closed = lead_state.accept(doc, rid, 5, "sess-1", NOW + 60)
        self.assertEqual((doc["phase"], doc["active"]["agent"], doc["active"]["generation"], doc["request"]),
                         ("active", "claude", 5, None))
        self.assertEqual((closed["outcome"], closed["accepted_at"]), ("accepted", NOW + 60))
        self.assertEqual(lead_state.accept(doc, rid, 5, "sess-1", NOW + 61), (doc, None), "idempotent for that generation")
        with self.assertRaises(Conflict):
            lead_state.accept(doc, "0" * 32, 5, "s", NOW)
        eff = lead_state.effective_owner(self._save(doc), ("agy", "gemini-4-neon-high", ""))
        self.assertEqual((eff["source"], eff["agent"], eff["model"], eff["effort"], eff["deliver"]),
                         ("runtime", "claude", "claude-opus-5-5", "high", True))
        self.assertEqual(lead_state.bash_fields(eff), b"claude\0claude-opus-5-5\0high\0")

    def _save(self, doc):
        with lead_state.OwnerLock(self.state):
            lead_state.save(self.state, doc)
        return self.state

    def test_emergency_skips_preparing(self):
        doc = lead_state.open_request(owner(), target_claude(), "zero", True, S.as_dict(), NOW, 120)
        self.assertEqual(doc["phase"], "quiescing")
        rid = doc["request"]["id"]
        for fn in (lambda: lead_state.mark_prepare_sent(doc, rid), lambda: lead_state.mark_ready(doc, rid, 1, "a" * 64, "a" * 64, NOW),
                   lambda: lead_state.cancel(doc, rid, NOW)):
            with self.assertRaises(Conflict):
                fn()
        bad = copy.deepcopy(doc)
        bad["phase"] = "preparing"
        with self.assertRaisesRegex(StateError, "emergency never prepares"):
            lead_state.validate(bad)
        eff = lead_state.effective_owner(self._save(doc), ("claude", "", ""))
        self.assertEqual((eff["source"], eff["agent"], eff["deliver"]), ("runtime", "agy", False), "deliveries held")

    def test_abort_cancel_fail_and_retry(self):
        doc = lead_state.open_request(owner(), target_claude(), "low-5h", False, S.as_dict(), NOW, 120)
        rid = doc["request"]["id"]
        kept, closed = lead_state.cancel(doc, rid, NOW + 3)
        self.assertEqual((kept["phase"], kept["active"], closed["error"], closed["outcome"]), ("active", doc["active"], "cancelled", "aborted"))
        self.assertTrue(kept["episodes"]["agy"]["attempted"], "cancel keeps the attempt consumed")
        q = lead_state.begin_quiesce(doc, rid)
        kept, _ = lead_state.abort_request(q, rid, "target red before quiescence", NOW + 4)
        self.assertEqual(kept["phase"], "active", "the source keeps the lead")
        failed = lead_state.fail(q, rid, "quiescence unproven")
        self.assertEqual((failed["phase"], failed["active"], failed["request"]["error"]), ("failed", None, "quiescence unproven"))
        with self.assertRaises(Conflict):
            lead_state.begin_start(failed, rid)
        with self.assertRaises(Conflict):
            lead_state.abort_request(failed, rid, "x", NOW)
        s = lead_state.mark_launch_attempted(lead_state.begin_start(q, rid), rid)
        f2 = lead_state.fail(s, rid, "acceptance timed out")
        with self.assertRaises(Conflict):
            lead_state.begin_start(f2, rid)
        r, closed = lead_state.retry(f2, rid, NOW + 900, 120)
        nid = r["request"]["id"]
        self.assertNotEqual(nid, rid)
        self.assertEqual((closed["outcome"], r["request"]["target"], r["request"]["launch_attempted"], r["request"]["error"]),
                         ("failed", f2["request"]["target"], False, None))
        r = lead_state.begin_start(r, nid)
        self.assertEqual(r["request"]["launch_generation"], 3, "a generation is never reused")
        with self.assertRaises(Conflict):
            lead_state.retry(q, rid, NOW, 120)

    def test_manual_requests_leave_episodes_alone(self):
        doc = lead_state.open_request(owner(), target_claude(), "manual", False, S.as_dict(), NOW, 120)
        self.assertEqual((doc["episodes"]["agy"], doc["last_attempt_at"]), (None, None))

    def test_transitions_never_mutate_their_input(self):
        doc = owner()
        snap = copy.deepcopy(doc)
        new = lead_state.open_request(doc, target_claude(), "low-5h", False, S.as_dict(), NOW, 120)
        self.assertEqual(doc, snap)
        snap = copy.deepcopy(new)
        lead_state.begin_start(lead_state.begin_quiesce(new, new["request"]["id"]), new["request"]["id"])
        self.assertEqual(new, snap)


class EffectiveOwnerTest(Temp):
    def test_absent_is_legacy_primary(self):
        eff = lead_state.effective_owner(self.state, ("agy", "gemini-4-neon-high", ""))
        self.assertEqual((eff["source"], eff["agent"], eff["model"], eff["deliver"]), ("primary", "agy", "gemini-4-neon-high", True))
        self.assertEqual(lead_state.bash_fields(eff), b"agy\0gemini-4-neon-high\0\0")

    def test_scope(self):
        os.makedirs(os.path.join(self.root, ".git"))
        self.assertIsNone(lead_state.supported_scope(make_ctx(self.root)))
        ctx = make_ctx(self.root)
        ctx.open = os.path.join(self.root, "handoffs/OPEN.alice.md")
        self.assertIn("unsupported-owner-scope", lead_state.supported_scope(ctx))
        ctx = make_ctx(self.root)
        ctx.team_role = "contributor"
        self.assertIn("team role contributor", lead_state.supported_scope(ctx))
        os.rmdir(os.path.join(self.root, ".git"))
        self.write(os.path.join(self.root, ".git"), "gitdir: /elsewhere\n")
        self.assertIn("not the main checkout", lead_state.supported_scope(make_ctx(self.root)))


class ArchiveTest(Temp):
    def closed(self, i, rid=None):
        doc = lead_state.open_request(owner(), target_claude(), "low-5h", False, S.as_dict(), NOW + i, 120, rid=rid)
        return lead_state.abort_request(doc, doc["request"]["id"], "x", NOW + i)[1]

    def test_retention_keeps_twenty_and_never_the_current_one(self):
        cur = lead_state.open_request(owner(), target_claude(), "low-5h", True, S.as_dict(), NOW - 10 ** 6, 120)
        lead_state.create(self.state, cur)
        cid = cur["request"]["id"]
        old = dict(cur["request"], closed_at=0, outcome="diagnostic")
        lead_state.archive(self.state, old, [("screen.txt", b"tail")])
        stray = os.path.join(lead_state.archive_dir(self.state), "not-an-id")
        os.makedirs(stray)
        with open(os.path.join(stray, "request.json"), "w") as fh:  # a closed request but for its name
            json.dump(dict(old, id="not-an-id"), fh)
        ids = []
        for i in range(25):
            c = self.closed(i)
            ids.append(c["id"])
            lead_state.archive(self.state, c, [("handover.md", b"# Lead handover\n")])
        root = lead_state.archive_dir(self.state)
        left = sorted(os.listdir(root))
        self.assertEqual(sorted(set(left) - {cid, "not-an-id"}), sorted(ids[5:]), "the newest 20 closed")
        self.assertIn(cid, left, "the current transition is never pruned")
        self.assertTrue(os.path.isdir(stray))
        self.assertEqual(stat.S_IMODE(os.stat(root).st_mode), 0o700)
        d = os.path.join(root, ids[-1])
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        for name in ("request.json", "handover.md"):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(d, name)).st_mode), 0o600)
        self.assertEqual(json.load(open(os.path.join(d, "request.json")))["outcome"], "aborted")
        self.assertEqual(lead_state.prune(self.state, keep=0, protect=[ids[-1]]), sorted(ids[5:-1], key=ids.index))
        self.assertEqual(sorted(os.listdir(root)), sorted([cid, "not-an-id", ids[-1]]))
        with self.assertRaises(StateError):
            lead_state.archive(self.state, self.closed(99), [("../escape", b"x")])


# ---------------------------------------------------------------- bounded job and cache

class BoundedJobTest(Temp):
    def child(self, code):
        return [PY, "-I", "-B", "-c", code]

    def test_ok_json(self):
        job = lead_quota.BoundedJob(self.child("import json; print(json.dumps({'a': 1}))"), timeout=30).start()
        self.assertEqual(job.wait(), ("ok", {"a": 1}))
        self.assertIsNotNone(job.proc.returncode)

    def test_timeout_on_a_fake_clock_kills_its_own_session(self):
        clock = Clock()
        job = lead_quota.BoundedJob(self.child("import sys; sys.stdin.read() if False else __import__('time').sleep(600)"),
                                    timeout=2, clock=clock).start()
        try:
            self.assertEqual(os.getpgid(job.proc.pid), job.proc.pid, "a session of its own")
            self.assertEqual(os.getsid(job.proc.pid), job.proc.pid)
            self.assertIsNone(job.poll())
            clock.t += 1.9
            self.assertIsNone(job.poll(), "deadline not reached on the fake clock")
            clock.t += 0.1
            self.assertEqual(job.poll(), ("timeout", "no result within 2 s"))
            self.assertIsNotNone(job.proc.returncode, "reaped")
        finally:
            job.stop()

    def test_oversize_error_and_stop(self):
        job = lead_quota.BoundedJob(self.child("import sys, time; sys.stdout.write('x' * 70000); sys.stdout.flush(); time.sleep(600)"),
                                    timeout=60, limit=64 * 1024).start()
        self.assertEqual(job.wait()[0], "oversize")
        self.assertIsNotNone(job.proc.returncode)
        self.assertEqual(lead_quota.BoundedJob(self.child("raise SystemExit(3)"), timeout=30).start().wait(), ("error", "exit 3"))
        self.assertEqual(lead_quota.BoundedJob(self.child("print('not json')"), timeout=30).start().wait(), ("error", "unparseable output"))
        self.assertEqual(lead_quota.BoundedJob([os.path.join(self.tmp, "no-such-binary")]).start().poll()[0], "error")
        job = lead_quota.BoundedJob(self.child("import time; time.sleep(600)"), timeout=60).start()
        job.stop()
        self.assertEqual(job.result, ("error", "stopped"))
        self.assertIsNotNone(job.proc.returncode)

    def test_cache(self):
        clock = Clock()
        c = lead_quota.Cache(clock=clock)
        k = (3, lead_quota.quota_stamps(self.jhome, self.state))
        c.put(k, {"x": 1})
        clock.t += 14.9
        self.assertEqual(c.get(k), {"x": 1})
        self.assertIsNone(c.get((4, k[1])), "owner generation changed")
        self.write(os.path.join(self.jhome, "agy-quota.json"), "{}")
        self.assertIsNone(c.get((3, lead_quota.quota_stamps(self.jhome, self.state))), "a quota file changed")
        clock.t += 0.1
        self.assertIsNone(c.get(k), "15 s old")


class SnapshotJobTest(Temp):
    def test_snapshot_job_reads_locally_and_runs_no_agent(self):
        fake = os.path.join(self.tmp, "bin")
        log = os.path.join(self.tmp, "ran.log")
        for name in ("agy", "claude", "gh"):
            self.write(os.path.join(fake, name), "#!/bin/sh\necho %s >> %s\nexit 1\n" % (name, log), 0o755)
        self.write(os.path.join(self.jhome, "usage.json"), json.dumps(usage(96, 20, ts=NOW - 30)))
        self.write(os.path.join(self.jhome, "agy-quota.json"),
                   json.dumps({"schema": 1, "ts": NOW - 30, "gemini": {"five_hour": {"remaining_pct": 70, "resets": None},
                                                                         "weekly": {"remaining_pct": 60, "resets": None}}}))
        ctx = make_ctx(self.root)
        env = {"PATH": fake + os.pathsep + "/usr/bin:/bin", "HOME": self.tmp, "JARVIS_HOME": self.jhome}
        for k in context.CORE:
            env["JARVIS_CORE_" + k] = ""
        env.update(JARVIS_CORE_ROOT=self.root, JARVIS_CORE_ROOTP=self.root, JARVIS_CORE_OPEN="handoffs/OPEN.md",
                   JARVIS_CORE_JHOME=self.jhome, JARVIS_CORE_LIB=str(LIB), JARVIS_CORE_TEAM_ROLE="lead",
                   JARVIS_LEAD_HANDOVER_PCT="5")
        job = lead_quota.BoundedJob(lead_quota.snapshot_argv(NOW), timeout=60, env=env, cwd=self.root).start()
        status, snap = job.wait()
        self.assertEqual(status, "ok", snap)
        self.assertFalse(os.path.exists(log), "no agent or gh ran")
        c, a = snap["observations"]["claude"], snap["observations"]["agy"]
        self.assertEqual((c["five_hour_remaining"], c["seven_day_remaining"], c["valid_5h"]), (4, 80, True))
        self.assertEqual((a["five_hour_remaining"], a["seven_day_remaining"], a["band"]), (70, 60, "green"))
        self.assertEqual(lead_quota.classify_source(c, S), ("low", "low-5h"))
        self.assertTrue(snap["health"]["agy"]["damaged"], "no provider ledger yet: unknown, not clean")
        self.assertEqual(lead_quota.decide(owner("claude"), S, c, a, snap["health"]["agy"], NOW).reason, "target-telemetry-damaged")
        self.assertEqual(lead_quota.snapshot(ctx, NOW)["observations"], snap["observations"], "in-process and job agree")
        p = subprocess.run(lead_quota.snapshot_argv(NOW)[:-1], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p.returncode, 2)


# ---------------------------------------------------------------- the supervisor (2B-1)

FAKE_CLI = r'''
import json, os, select, signal, socket, subprocess, sys, time
mode, gen, d = sys.argv[1], int(sys.argv[2]), sys.argv[3]


def w(name, text):
    with open(os.path.join(d, "%s-%d" % (name, gen)), "a") as f:
        f.write(text)


def is_open(fd):
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


w("fds", json.dumps([fd for fd in range(3, 256) if is_open(fd)]))
w("env", json.dumps({k: os.environ.get(k) for k in ("JARVIS_LEAD_GENERATION", "JARVIS_LEAD_REQUEST", "JARVIS_LEAD_TERMINAL")}))
stubborn = mode in ("stubborn",)
signal.signal(signal.SIGHUP, signal.SIG_IGN)
signal.signal(signal.SIGINT, lambda s, f: w("sig", "INT\n"))
signal.signal(signal.SIGTERM, (lambda s, f: w("sig", "TERM\n")) if stubborn else (lambda s, f: sys.exit(0)))
if stubborn:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
signal.signal(signal.SIGWINCH, lambda s, f: w("winch", "%d %d\n" % os.get_terminal_size(0)[::-1]))
if mode == "tool":
    w("tool", "%d\n" % subprocess.Popen(["sleep", "300"]).pid)
if mode == "detached":
    w("detached", "%d\n" % subprocess.Popen(["sleep", "300"], start_new_session=True).pid)
if mode == "flood":
    chunk = b"x" * 65536
    for _ in range(48):
        os.write(1, chunk)
    os.write(1, b"DONE\n")
if mode in ("accept", "accept-exit"):
    req = {"id": os.urandom(8).hex(), "action": "accept", "boot": os.environ["JARVIS_LEAD_BOOT"],
           "generation": int(os.environ["JARVIS_LEAD_GENERATION"]), "request_id": os.environ["JARVIS_LEAD_REQUEST"],
           "native_session": "sess-%d" % gen}
    s = socket.socket(socket.AF_UNIX)
    s.connect(os.environ["JARVIS_LEAD_SOCKET"])
    s.sendall((json.dumps(req) + "\n").encode())
    w("accept", s.makefile().readline())
    s.close()
    if mode == "accept-exit":
        sys.exit(5)
w("pid", "%d\n" % os.getpid())
sys.stdout.write("ready gen %d\n" % gen)
sys.stdout.flush()
tty_ok = True
while True:  # a hung-up terminal (its supervisor gone) leaves it running: only TERM/KILL end it
    try:
        r, _, _ = select.select([0] if tty_ok else [], [], [], 0.05)
    except InterruptedError:
        continue
    if mode == "busy" and tty_ok:
        try:
            os.write(1, b"working\n")
        except OSError:
            tty_ok = False
    if r:
        try:
            line = os.read(0, 4096)
        except OSError:
            line = b""
        if not line:
            tty_ok = False
            continue
        w("in", line.decode())
        for said in line.decode().split("SAY ")[1:]:  # a line the test has it show on its screen
            os.write(1, ("\r\n" + said.split("\r")[0].split("\n")[0] + "\r\n").encode())
'''

PREP = r'''
import json, os, sys, time
d, args = sys.argv[1], sys.argv[2:]
try:
    b = json.load(open(os.path.join(d, "behaviour.json")))
except (OSError, ValueError):
    b = {}
with open(os.path.join(d, "prep.log"), "a") as f:
    f.write(" ".join(args) + "\n")
if args[0] == "check":
    time.sleep(b.get("check_sleep", 0))
    print(json.dumps({"eligible": b.get("eligible", True), "reason": b.get("reason", "test says no")}))
    sys.exit(0)
gen = args[args.index("--generation") + 1]
mode = b.get("gen" + gen, "idle")
if b.get("bind"):  # the real launch projections and handover file (lead_cli.bind), then the fake CLI
    import subprocess
    p = subprocess.run([sys.executable, "-I", "-B", b["bind"], "lead-prepare", "bind"] + args[1:],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(os.environ, **b.get("bind_env", {})))
    with open(os.path.join(d, "bind-%s" % gen), "wb") as f:
        f.write(b"%d\n" % p.returncode + p.stdout)
if mode == "slowprep":
    with open(os.path.join(d, "prep-pid"), "w") as f:
        f.write(str(os.getpid()))
    time.sleep(60)
script = os.path.join(d, "launch-%s.sh" % gen)
with open(script, "w") as f:
    if mode == "badinterp":
        f.write("#!/nonexistent/interpreter\n")
    else:
        f.write("#!/bin/sh\nexec '%s' -I -B '%s' %s %s '%s'\n" % (sys.executable, os.path.join(d, "fake_cli.py"), mode, gen, d))
os.chmod(script, 0o644 if mode == "noexec" else 0o755)
print(json.dumps({"script": script}))
'''

MAIN = LIB / "jarvis_core/__main__.py"
OPEN_TEXT = ("# Open\r\n\nJarvis session: jt-1 · agy/gemini-4-neon-high\n## Running workers\n"
             "- 2026-12-10 · w1 · codex/gpt · term r1 · briefs/x.md\n\ntrailing without newline")


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        return not os.waitpid(pid, os.WNOHANG)[0]
    except ChildProcessError:
        return lead_supervisor.procs.lstart_of(pid) != ""


def until(cond, timeout=20.0, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out waiting for %s" % what)


class SupTemp(Temp):
    """A throwaway checkout, a short JARVIS_HOME for the socket, a fake CLI and prepare
    command, and supervisors run through __main__.py with test-owned PTYs. tearDown stops,
    by PID, every process this test started (the supervisor, fake CLIs and their tools)."""

    def setUp(self):
        Temp.setUp(self)
        os.makedirs(os.path.join(self.root, ".git"))
        self.d = os.path.join(self.tmp, "fake")
        os.makedirs(self.d)
        self.write(os.path.join(self.d, "fake_cli.py"), FAKE_CLI)
        self.prep = os.path.join(self.d, "prep.py")
        self.write(self.prep, PREP)
        self.open = os.path.join(self.root, "handoffs/OPEN.md")
        self.write(self.open, OPEN_TEXT)
        self.sjhome = tempfile.mkdtemp(prefix="lh.", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.sjhome, True)
        self.sups, self.fds, self.started = [], [], []
        self.addCleanup(self._stop_all)
        self.out = bytearray()

    def behave(self, **b):
        self.write(os.path.join(self.d, "behaviour.json"), json.dumps(b))

    def env(self, host="fakeh"):
        env = {"PATH": "/usr/bin:/bin", "HOME": self.tmp, "LC_ALL": "C"}
        for k in context.CORE:
            env["JARVIS_CORE_" + k] = ""
        env.update(JARVIS_CORE_ROOT=self.root, JARVIS_CORE_ROOTP=self.root, JARVIS_CORE_OPEN="handoffs/OPEN.md",
                   JARVIS_CORE_JHOME=self.sjhome, JARVIS_CORE_LIB=str(LIB), JARVIS_CORE_TEAM_ROLE="lead",
                   JARVIS_CORE_HOST=host, JARVIS_LEAD_HANDOVER_READY_SEC="90")
        return env

    def start_sup(self, agent="agy", model="gemini-4-neon-high", effort="", step="0.5", protect=(), wait=True,
                  terminal="jt-1", host="fakeh"):
        tm, ts = os.openpty()
        self.fds += [tm, ts]
        self.ts, self.tm = ts, tm
        self.attrs = termios.tcgetattr(ts)
        argv = [PY, "-I", "-B", str(MAIN), "lead-supervisor", "run", "--terminal", terminal, "--agent", agent,
                "--model", model, "--effort", effort, "--step-sec", step]
        for p in protect:
            argv += ["--protect", str(p)]
        argv += ["--", PY, "-I", "-B", self.prep, self.d]
        err = open(os.path.join(self.tmp, "sup.err"), "ab")
        p = subprocess.Popen(argv, stdin=ts, stdout=ts, stderr=err, env=self.env(host), cwd=self.root, start_new_session=True)
        err.close()
        self.sups.append(p)
        self.sup = p
        self.reading = True
        if wait:
            until(lambda: self.pid_of(1) or p.poll() is not None, what="generation 1")
        return p

    def pump(self, timeout=0.05):
        """Read what the supervisor wrote to its terminal (the test is the terminal)."""
        while True:
            r, _, _ = select.select([self.tm], [], [], timeout)
            if not r:
                return bytes(self.out)
            try:
                chunk = os.read(self.tm, 65536)
            except OSError:
                return bytes(self.out)
            if not chunk:
                return bytes(self.out)
            self.out += chunk
            timeout = 0.01  # a PTY hands over 1 KiB a read: keep reading while it flows

    def wait_state(self, pred, what, timeout=20.0):
        def ok():
            if self.reading:
                self.pump(0)
            try:
                doc = lead_state.load(self.state)
            except StateError:
                return None
            return doc if doc and pred(doc) else None
        return until(ok, timeout, what)

    def fake(self, name, gen):
        p = os.path.join(self.d, "%s-%d" % (name, gen))
        try:
            with open(p) as f:
                return f.read()
        except OSError:
            return None

    def pid_of(self, gen, name="pid"):
        v = self.fake(name, gen)
        if v and v.strip():
            pid = int(v.split()[0])
            self.own(pid)
            return pid
        return None

    def own(self, pid):
        """Note a process this test's fakes started, by PID and start time, for tearDown."""
        if pid not in [p for p, _ in self.started]:
            st = lead_supervisor.procs.lstart_of(pid)
            if st:
                self.started.append((pid, st))

    def rpc(self, action, **kw):
        info = lead_supervisor.read_info(self.state)
        req = dict(kw, action=action, boot=kw.pop("boot", info["boot_id"]))
        req.setdefault("id", os.urandom(8).hex())
        if action != "status" and "generation" not in req:
            req["generation"] = lead_supervisor.current_generation(lead_state.load(self.state))
        return lead_supervisor.call(info["socket"], req)

    def wait_exit(self, p, timeout=20.0):
        end = time.monotonic() + timeout
        while p.poll() is None and time.monotonic() < end:
            self.pump(0.05)
        self.assertIsNotNone(p.poll(), "the supervisor exited")
        return p.returncode

    def request(self, emergency=False, target=None, settings=None):
        rid = lead_state.new_id()
        lead_state.update(self.state, lambda d: lead_state.open_request(
            d, target or target_claude(), "zero" if emergency else "low-7d", emergency, settings or {}, time.time(), 120, rid=rid))
        return rid

    def launches(self):
        try:
            with open(os.path.join(self.d, "prep.log")) as f:
                return [line.split()[2] for line in f if line.startswith("launch")]
        except OSError:
            return []

    def _stop_all(self):
        for p in self.sups:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        for pid, start in self.started:  # each one started by this test's fakes, still that process
            if lead_supervisor.procs.same_proc(pid, start):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass

    def live_clis(self):
        out = []
        for g in range(1, 10):
            p = self.pid_of(g)
            if p and lead_supervisor.procs.lstart_of(p):
                out.append(g)
        return out

    def closed_request(self, rid):
        """A closed request's archive. Waited for: it leaves the state first and is archived a moment later."""
        p = os.path.join(lead_state.archive_dir(self.state), rid, "request.json")
        until(lambda: os.path.isfile(p), what="request %s's archive" % rid)
        with open(p) as f:
            return json.load(f)

    def only_cli(self, gen):
        """Exactly this generation's agent runs. Waited for: a fake accepts first and notes its PID a moment later."""
        until(lambda: self.live_clis() == [gen], what="generation %d to be the one agent running (now %s)" % (gen, self.live_clis()))


class SupervisorRunTest(SupTemp):
    def test_start_send_read_stop(self):
        p = self.start_sup()
        doc = self.wait_state(lambda d: d["phase"] == "active", "active")
        self.assertEqual((doc["active"]["agent"], doc["active"]["generation"], doc["supervisor"]["pid"]), ("agy", 1, p.pid))
        self.assertEqual(json.loads(self.fake("fds", 1)), [], "no supervisor descriptor reached the child")
        self.assertEqual(json.loads(self.fake("env", 1))["JARVIS_LEAD_GENERATION"], "1")
        raw = termios.tcgetattr(self.ts)
        self.assertFalse(raw[3] & termios.ICANON, "the user's terminal is raw while the lead runs")
        rec = [r for r in lead_supervisor.records(self.state) if r["generation"] == 1]
        self.assertEqual((rec[0]["pid"], rec[0]["start"]), (self.pid_of(1), lead_supervisor.procs.lstart_of(self.pid_of(1))))
        until(lambda: "ready gen 1" in self.rpc("read")["text"], what="the screen tail")
        os.write(self.tm, b"typed\r")
        until(lambda: "typed" in (self.fake("in", 1) or ""), what="user input")
        rid = os.urandom(8).hex()
        a = self.rpc("send", id=rid, text="hello", enter=True)
        b = self.rpc("send", id=rid, text="hello", enter=True)
        self.assertTrue(a["ok"] and b["ok"] and b.get("duplicate"), (a, b))
        until(lambda: "hello" in (self.fake("in", 1) or ""), what="a send")
        time.sleep(0.3)
        self.assertEqual(self.fake("in", 1).count("hello"), 1, "a deduplicated send types once")
        self.assertEqual(self.rpc("send", id=rid, text="other")["code"], "usage", "an id reused for other content")
        self.assertTrue(self.rpc("stop")["ok"])
        self.assertEqual(self.wait_exit(p), 0)
        self.assertEqual(termios.tcgetattr(self.ts), self.attrs, "terminal attributes restored")
        self.assertFalse(alive(self.pid_of(1)))
        self.assertIn("INT", self.fake("sig", 1), "INT first")
        doc = lead_state.load(self.state)
        self.assertEqual((doc["phase"], doc["supervisor"]), ("active", None))
        self.assertIsNone(lead_supervisor.read_info(self.state))
        self.assertFalse(os.path.exists(lead_supervisor.socket_path(self.sjhome, self.root, self.open)))

    def test_socket_checks(self):
        self.start_sup()
        self.wait_state(lambda d: d["phase"] == "active", "active")
        path = lead_supervisor.read_info(self.state)["socket"]
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)
        self.assertEqual(self.rpc("send", boot="0" * 32, text="x")["code"], "boot")
        self.assertEqual(self.rpc("send", generation=7, text="x")["code"], "generation")
        self.assertEqual(self.rpc("send", generation=True, text="x")["code"], "generation")
        self.assertEqual(self.rpc("send", text="y" * (lead_supervisor.MSG_MAX + 10))["code"], "size")
        self.assertEqual(self.rpc("bogus")["code"], "usage")
        self.assertEqual(self.rpc("send", id="NOTHEX", text="x")["code"], "usage")
        st = self.rpc("status")
        self.assertEqual((st["ok"], st["generation"], st["phase"], st["child"]["alive"]), (True, 1, "active", True))
        self.assertEqual(self.rpc("stop", generation=2)["code"], "generation", "a stale stop does nothing")
        self.assertTrue(alive(self.pid_of(1)))
        # only one supervisor per checkout
        p2 = subprocess.run([PY, "-I", "-B", str(MAIN), "lead-supervisor", "run", "--terminal", "jt-2", "--agent", "agy",
                             "--model", "gemini-4-neon-high", "--", PY, self.prep, self.d], env=self.env(), cwd=self.root,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p2.returncode, 75, p2.stderr)
        self.assertEqual(self.launches(), ["1"], "the refused one launched nothing")

    def test_backpressure_and_resize(self):
        self.behave(gen1="flood")
        self.start_sup(wait=False)
        self.reading = False
        time.sleep(1.0)  # the terminal reads nothing: the child must wait
        t = time.monotonic()
        st = self.rpc("status")
        self.assertTrue(st["ok"] and time.monotonic() - t < 2, "the socket answers while the terminal is full")
        self.assertIsNone(self.pid_of(1), "the child is still blocked writing")
        self.reading = True
        until(lambda: b"DONE" in self.pump(0.05), 30, "all the output")
        self.assertGreaterEqual(self.pump(0).count(b"x"), 48 * 65536)
        until(lambda: self.pid_of(1), what="the child unblocked")
        fcntl.ioctl(self.ts, termios.TIOCSWINSZ, struct.pack("HHHH", 41, 123, 0, 0))
        self.sup.send_signal(signal.SIGWINCH)
        until(lambda: "41 123" in (self.fake("winch", 1) or ""), what="the new size in the child")

    def test_one_supervisor_per_checkout_and_long_paths(self):
        long_root = os.path.join(self.tmp, "x" * 120, "y" * 120)
        p = lead_supervisor.socket_path(self.sjhome, long_root, long_root + "/handoffs/OPEN.md")
        self.assertLessEqual(len(os.fsencode(p)), lead_supervisor.SUN_PATH_MAX)
        self.assertEqual(p, lead_supervisor.socket_path(self.sjhome, long_root, long_root + "/handoffs/OPEN.md"))
        self.assertNotEqual(p, lead_supervisor.socket_path(self.sjhome, long_root, long_root + "/handoffs/OPEN-b.md"))
        with self.assertRaises(lead_supervisor.SupervisorError):
            lead_supervisor.socket_path("/tmp/" + "j" * 100, long_root, long_root + "/OPEN.md")


class HandoverRunTest(SupTemp):
    def test_graceful_handover(self):
        worker = subprocess.Popen(["sleep", "300"], start_new_session=True)  # an isolated fake worker
        self.addCleanup(lambda: (worker.kill(), worker.wait()))
        self.behave(gen2="accept")
        self.start_sup(protect=[worker.pid])
        self.wait_state(lambda d: d["phase"] == "active", "active")
        rid = self.request()
        q = self.rpc("prepare", request_id=rid, text="prepare the handover", idle=False)
        self.assertEqual((q["ok"], q["sent"], q.get("queued")), (True, False, True))
        self.assertIsNone(self.fake("in", 1), "a working source gets nothing typed")
        self.assertTrue(self.rpc("prepare", request_id=rid, idle=True)["sent"])
        self.assertTrue(self.rpc("prepare", request_id=rid, idle=True).get("already"))
        until(lambda: "prepare the handover" in (self.fake("in", 1) or ""), what="the preparation")
        self.assertTrue(lead_state.load(self.state)["request"]["prepare_sent"])
        lead_state.update(self.state, lambda d: lead_state.mark_ready(d, rid, 1, "a" * 64, "b" * 64, time.time()))
        self.assertTrue(self.rpc("handover", request_id=rid)["ok"])
        doc = self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2 accepted")
        self.assertEqual((doc["active"]["agent"], doc["active"]["native_session"], doc["active"]["request_id"]),
                         ("claude", "sess-2", rid))
        self.assertFalse(alive(self.pid_of(1)), "the source is gone")
        self.only_cli(2)
        self.assertIsNone(worker.poll(), "the worker untouched")
        self.assertEqual(self.launches(), ["1", "2"])
        with open(self.open, "rb") as f:
            got = f.read()
        self.assertEqual(got, OPEN_TEXT.replace("jt-1 · agy/gemini-4-neon-high", "jt-1 · claude/claude-opus-5-5").encode())
        self.assertEqual(self.closed_request(rid)["id"], rid)
        self.assertEqual(json.loads(self.fake("env", 2))["JARVIS_LEAD_REQUEST"], rid)
        acc = json.loads(self.fake("accept", 2))
        self.assertTrue(acc["ok"], acc)
        self.assertIn(b"accepted", self.pump(0.1))

    def test_emergency_mid_turn(self):
        self.behave(gen1="busy", gen2="accept")
        self.start_sup()
        rid = self.request(emergency=True)
        self.rpc("handover", request_id=rid)
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2")
        self.assertIn("INT", self.fake("sig", 1), "interrupted mid-turn first")
        self.only_cli(2)
        self.assertEqual(self.launches(), ["1", "2"])

    def test_stubborn_child_and_its_tool(self):
        self.behave(gen1="stubborn", gen2="accept")
        self.start_sup()
        self.request(emergency=True)
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2", 30)
        self.assertEqual(self.fake("sig", 1), "TERM\n", "INT ignored, TERM ignored, then KILL")
        self.assertFalse(alive(self.pid_of(1)))

    def test_tool_in_group_stopped(self):
        self.behave(gen1="tool", gen2="accept")
        self.start_sup()
        tool = until(lambda: self.pid_of(1, "tool"), what="the tool")
        self.request(emergency=True)
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2")
        self.assertFalse(alive(tool), "the lead's own tool went with its group")

    def test_detached_descendant_leaves_quiescence_unproven_and_blocks_a_retry(self):
        self.behave(gen1="detached", gen2="accept")
        self.start_sup()
        det = until(lambda: self.pid_of(1, "detached"), what="the detached tool")
        rid = self.request(emergency=True)
        doc = self.wait_state(lambda d: d["phase"] == "failed", "failed", 30)
        self.assertIn("quiescence unproven", doc["request"]["error"])
        self.assertEqual(doc["request"]["id"], rid)
        self.assertTrue(alive(det), "nothing outside the lead's group is signalled")
        self.assertEqual(self.launches(), ["1"], "nothing started")
        self.assertEqual(self.live_clis(), [])
        rec = [r for r in lead_supervisor.records(self.state) if r["generation"] == 1][0]
        self.assertIn(det, [x[0] for x in rec["left"]], "what still ran is on the record")
        # finding 1: a retry launches nothing while the unproven stop's leftover runs, here or after a restart
        doc = lead_state.update(self.state, lambda d: lead_state.retry(d, rid, time.time(), 120)[0])
        rid2 = doc["request"]["id"]
        self.rpc("handover", request_id=rid2)
        until(lambda: b"can't start" in self.pump(0.05), what="the retry held")
        time.sleep(0.5)
        self.assertEqual(self.launches(), ["1"], "no second agent while the first one's leftover runs")
        os.write(self.tm, b"\x03")
        self.assertEqual(self.wait_exit(self.sup), 0)
        self.assertEqual(self.wait_exit(self.start_sup(wait=False)), 1, "nor after a restart")
        self.assertEqual(self.launches(), ["1"])
        os.kill(det, signal.SIGKILL)
        until(lambda: not alive(det), what="the leftover gone")
        self.start_sup(wait=False)
        doc = self.wait_state(lambda d: d["phase"] == "active", "the retry started once it was gone", 30)
        self.assertEqual((doc["active"]["generation"], doc["active"]["request_id"]), (2, rid2))
        self.assertEqual(self.launches(), ["1", "2"])

    def test_closing_a_lead_that_prints_as_it_exits(self):
        self.behave(gen1="busy")
        p = self.start_sup()
        until(lambda: b"working" in self.pump(0.05), what="its output")
        os.kill(p.pid, signal.SIGTERM)
        self.assertEqual(self.wait_exit(p, 30), 128 + signal.SIGTERM)
        self.pump()
        self.assertNotIn(b"not stopped", bytes(self.out))
        self.assertEqual(self.live_clis(), [])
        self.assertIsNone(lead_state.load(self.state)["supervisor"], "released")

    def test_a_handover_after_a_failed_one_reads_the_row_again(self):
        """A first handover fails after it read OPEN's row; the retried lead's jarvis start then rewrites the
        row: the next handover goes by the new one, or it stops the lead and can't start another."""
        self.behave(gen1="detached", gen2="accept", gen3="accept")
        self.start_sup()
        det = until(lambda: self.pid_of(1, "detached"), what="the detached tool")
        rid = self.request(emergency=True)
        self.wait_state(lambda d: d["phase"] == "failed", "failed", 30)
        os.kill(det, signal.SIGKILL)
        until(lambda: not alive(det), what="the leftover gone")
        rid2 = lead_state.update(self.state, lambda d: lead_state.retry(d, rid, time.time(), 120)[0])["request"]["id"]
        self.rpc("handover", request_id=rid2)
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2", 30)
        with open(self.open, "w") as f:  # as jarvis start does
            f.write(OPEN_TEXT.replace("jt-1 · agy/gemini-4-neon-high", "jt-1 · claude/claude-opus-5-5 · started 10:00"))
        self.request(emergency=True, target={"agent": "agy", "model": "gemini-4-neon-high", "effort": ""})
        doc = self.wait_state(lambda d: d["phase"] == "failed" or (d["phase"] == "active" and d["active"]["generation"] == 3),
                              "generation 3", 30)
        self.assertEqual((doc["phase"], (doc["request"] or {}).get("error")), ("active", None))
        self.only_cli(3)

    def test_target_no_longer_eligible(self):
        self.behave(eligible=False, reason="target red now")
        self.start_sup()
        rid = self.request()
        lead_state.update(self.state, lambda d: lead_state.mark_ready(d, rid, 1, "a" * 64, "b" * 64, time.time()))
        doc = self.wait_state(lambda d: d["phase"] == "active" and d["request"] is None, "aborted")
        self.assertEqual(doc["active"]["generation"], 1, "the source keeps the lead")
        self.assertTrue(alive(self.pid_of(1)))
        self.assertTrue(doc["episodes"]["agy"]["attempted"], "the attempt stays consumed")
        self.assertIn("target red now", self.closed_request(rid)["error"])
        self.assertTrue(self.rpc("send", text="still here", enter=True)["ok"], "deliveries resume")

    def test_acceptance_timeout_then_retry(self):
        self.start_sup()
        rid = self.request(emergency=True, settings={"ready_sec": 2})
        doc = self.wait_state(lambda d: d["phase"] == "failed", "failed", 30)
        self.assertIn("no --accept", doc["request"]["error"])
        self.assertTrue(doc["request"]["launch_attempted"])
        self.assertEqual(self.live_clis(), [], "the unaccepted target is stopped")
        self.assertEqual(self.launches(), ["1", "2"])
        self.rpc("handover", request_id=rid)
        time.sleep(1)
        self.assertEqual(self.launches(), ["1", "2"], "a failed launch never repeats by itself")
        self.behave(gen3="accept")

        def again(d):
            d = lead_state.retry(d, rid, time.time(), 120)[0]
            d["request"]["settings"]["ready_sec"] = 90  # it keeps the 2 s that failed the first one: too short on a busy machine
            return d
        doc = lead_state.update(self.state, again)
        rid2 = doc["request"]["id"]
        self.rpc("handover", request_id=rid2)
        doc = self.wait_state(lambda d: d["phase"] == "active", "the retry accepted")
        self.assertEqual((doc["active"]["generation"], doc["active"]["request_id"]), (3, rid2))
        self.assertEqual(self.launches(), ["1", "2", "3"], "one launch per request")

    def test_startup_failures(self):
        for mode, want in (("noexec", "launch preparation"), ("badinterp", "startup")):
            with self.subTest(mode=mode):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                for n in os.listdir(self.d):
                    if n not in ("fake_cli.py", "prep.py"):
                        os.unlink(os.path.join(self.d, n))
                self.behave(gen2=mode)
                p = self.start_sup()
                self.request(emergency=True)
                doc = self.wait_state(lambda d: d["phase"] == "failed", "failed")
                self.assertIn(want, doc["request"]["error"])
                self.assertEqual(doc["request"]["launch_attempted"], mode == "badinterp")
                self.assertEqual(self.launches(), ["1", "2"])
                self.assertEqual(self.live_clis(), [])
                self.assertIn(b"failed", self.pump(0.2))
                os.write(self.tm, b"\x03")  # nothing runs: Ctrl-C leaves
                self.assertEqual(self.wait_exit(p), 0)
                self.assertEqual(termios.tcgetattr(self.ts), self.attrs)
                doc = lead_state.load(self.state)
                self.assertEqual((doc["phase"], doc["supervisor"]), ("failed", None))

    def test_crash_after_accept(self):
        self.behave(gen2="accept-exit")
        p = self.start_sup()
        self.request(emergency=True)
        self.assertEqual(self.wait_exit(p, 30), 5, "the supervisor ends with its lead")
        doc = lead_state.load(self.state)
        self.assertEqual((doc["phase"], doc["active"]["generation"], doc["supervisor"]), ("active", 2, None))
        self.assertTrue(doc["episodes"]["agy"]["attempted"], "no attempt reset")
        self.assertEqual(self.launches(), ["1", "2"], "no relaunch loop")
        eff = lead_state.effective_owner(self.state, ("agy", "", ""))
        self.assertEqual((eff["source"], eff["supervised"]), ("runtime", False))

    def test_supervisor_death_before_launch_attempted(self):
        self.behave(gen2="slowprep")
        p = self.start_sup()
        self.request(emergency=True)
        until(lambda: os.path.exists(os.path.join(self.d, "prep-pid")), what="the slow preparation")
        with open(os.path.join(self.d, "prep-pid")) as f:
            self.own(int(f.read()))
        p.kill()
        p.wait()
        doc = lead_state.load(self.state)
        self.assertEqual((doc["phase"], doc["request"]["launch_attempted"]), ("starting", False))
        self.assertFalse(alive(self.pid_of(1)), "the source was stopped before")
        p2 = self.start_sup(wait=False)
        self.assertEqual(self.wait_exit(p2), 1, "no new supervisor while the transition is unresolved")
        code, lines = lead_supervisor.recover(self.state, set(), 0.5)
        self.assertEqual(code, 0, lines)
        doc = lead_state.load(self.state)
        self.assertEqual((doc["phase"], doc["supervisor"]), ("failed", None))
        self.assertIn("supervisor died", doc["request"]["error"])
        self.assertEqual(self.launches(), ["1", "2"])
        self.assertIsNone(self.pid_of(2), "nothing started")

    def test_supervisor_death_after_launch_attempted(self):
        worker = subprocess.Popen(["sleep", "300"], start_new_session=True)
        self.addCleanup(lambda: (worker.kill(), worker.wait()))
        p = self.start_sup()
        self.request(emergency=True)
        self.wait_state(lambda d: d["phase"] == "starting" and d["request"]["launch_attempted"], "launch attempted")
        orphan = until(lambda: self.pid_of(2), what="generation 2")
        p.kill()
        p.wait()
        time.sleep(0.3)
        self.assertTrue(alive(orphan), "flock release is no proof: the child outlived its supervisor")
        p2 = self.start_sup(wait=False)
        self.assertEqual(self.wait_exit(p2), 1, "a live recorded child blocks a new supervisor")
        self.assertEqual(self.launches(), ["1", "2"])
        code, lines = lead_supervisor.recover(self.state, {worker.pid}, 0.5)
        self.assertEqual(code, 0, lines)
        self.assertFalse(alive(orphan))
        self.assertIsNone(worker.poll(), "the worker untouched")
        doc = lead_state.load(self.state)
        self.assertEqual((doc["phase"], doc["active"], doc["supervisor"]), ("failed", None, None))
        self.assertEqual(lead_supervisor.recover(self.state, set(), 0.5)[0], 0, "recover again: nothing to do")
        p3 = self.start_sup(wait=False)
        self.assertEqual(self.wait_exit(p3), 1, "a failed launch is not relaunched by a restart")
        self.assertEqual(self.launches(), ["1", "2"], "no duplicate spawn")


class QuiesceTest(SupTemp):
    def spawn_fake(self, mode, gen=1):
        script = os.path.join(self.d, "s-%d.sh" % gen)
        self.write(script, "#!/bin/sh\nexec '%s' -I -B '%s' %s %d '%s'\n" % (PY, os.path.join(self.d, "fake_cli.py"), mode, gen, self.d), 0o755)
        seen = []
        pid, start, master = lead_supervisor.spawn(script, self.root, dict(os.environ), lambda p, s: seen.append((p, s)))
        self.fds.append(master)
        self.own(pid)
        self.assertEqual(seen, [(pid, start)], "recorded before exec")
        return lead_supervisor.Child(pid, start, gen, master)

    def drained(self, q, c):
        """q.wait(), reading the child's PTY meanwhile as the supervisor does (an exiting
        process waits for its terminal output to drain)."""
        while q.poll() is None:
            r, _, _ = select.select([c.master], [], [], 0.05)
            if r:
                try:
                    os.read(c.master, 65536)
                except OSError:
                    pass
        return q.result

    def test_worker_in_the_group_is_refused(self):
        c = self.spawn_fake("tool")
        tool = until(lambda: self.pid_of(1, "tool"), what="the tool")
        q = lead_supervisor.Quiesce(c, {tool}, 0.5)
        self.assertEqual(self.drained(q, c)[0], "isolation")
        time.sleep(0.2)
        self.assertTrue(alive(c.pid) and alive(tool), "nothing signalled")
        self.assertIsNone(self.fake("sig", 1))
        kind, how = self.drained(lead_supervisor.Quiesce(c, set(), 0.5), c)
        self.assertEqual((kind, how), ("stopped", "after TERM"))
        self.assertFalse(alive(tool))

    def test_spawn_gate_refuses_unrecorded(self):
        script = os.path.join(self.d, "never.sh")
        marker = os.path.join(self.d, "ran")
        self.write(script, "#!/bin/sh\ntouch '%s'\n" % marker, 0o755)

        def boom(pid, start):
            self.own(pid)
            raise OSError("disk full")
        with self.assertRaises(OSError):
            lead_supervisor.spawn(script, self.root, dict(os.environ), boom)
        time.sleep(0.3)
        self.assertFalse(os.path.exists(marker), "a child that couldn't be recorded never execs")

    def never(self):
        script, marker = os.path.join(self.d, "never.sh"), os.path.join(self.d, "ran")
        self.write(script, "#!/bin/sh\ntouch '%s'\n" % marker, 0o755)
        return script, marker

    def supervisor(self):
        sup = lead_supervisor.Supervisor(self.state, self.root, self.open, self.sjhome, "jt-1", "fakeh", ("agy", "m", ""),
                                         ["true"], env=dict(os.environ))
        sup.sock_path = os.path.join(self.sjhome, "s")
        return sup

    def test_child_dead_at_its_gate(self):
        """Finding 9: EPIPE on the gate is a SpawnError, every descriptor closed, the child reaped."""
        script, marker = self.never()
        before = sorted(os.listdir("/dev/fd"))

        def die(pid, start):
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        with self.assertRaises(lead_supervisor.SpawnError):
            lead_supervisor.spawn(script, self.root, dict(os.environ), die)
        self.assertEqual(sorted(os.listdir("/dev/fd")), before, "no descriptor leaked")
        self.assertFalse(os.path.exists(marker))

    def test_unrecordable_launch_fails_cleanly(self):
        """Finding 9: a record that can't be written (SupervisorError from private_dir) is a failed launch, not a crash."""
        script, marker = self.never()
        self.write(lead_supervisor.run_dir(self.state), "a file where lead-run should be")
        sup = self.supervisor()
        sup._launched(("ok", {"script": script}), 1, None)
        self.assertEqual((sup.exit_code, sup.child), (1, None))
        self.assertIn("could not start", sup.notice_text)
        time.sleep(0.3)
        self.assertFalse(os.path.exists(marker), "never exec'd")

    def test_new_child_gets_nothing_of_the_old(self):
        """Finding 3: input queued for, and the screen of, an earlier generation never reach the next."""
        script = os.path.join(self.d, "s-1.sh")
        self.write(script, "#!/bin/sh\nexec '%s' -I -B '%s' idle 1 '%s'\n" % (PY, os.path.join(self.d, "fake_cli.py"), self.d), 0o755)
        sup = self.supervisor()
        sup.tail += b"the old lead's screen"
        sup.to_child.keys(b"typed for the old lead")
        sup.to_child.type(b"sent to the old lead", True)
        sup._launched(("ok", {"script": script}), 1, None)
        c = sup.child
        self.own(c.pid)
        self.fds.append(c.master)
        self.assertEqual((len(sup.to_child), bytes(sup.tail)), (0, b""))
        self.assertEqual(self.drained(lead_supervisor.Quiesce(c, set(), 0.5), c)[0], "stopped")

    def test_ps_failure_is_never_gone(self):
        """Finding 4: a ps that fails is "unknown": nothing signalled before, unproven after, refused in start and recover."""
        def broken():
            raise lead_supervisor.procs.Unknown("ps: boom")
        far = lead_supervisor.Child(4206649, "Thu_Jan_01_00:00:00_1970", 1, own=False)  # past every system's PID range
        self.assertEqual(lead_supervisor.Quiesce(far, set(), 0.5, table=broken).poll()[0], "isolation")
        c = self.spawn_fake("stubborn")
        until(lambda: self.pid_of(1), what="the fake CLI")
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) > 2:
                raise lead_supervisor.procs.Unknown("ps: boom")
            return lead_supervisor.ps_table()
        self.assertEqual(self.drained(lead_supervisor.Quiesce(c, set(), 0.5, table=flaky), c)[0], "unproven")
        self.assertTrue(alive(c.pid), "not read as gone")
        self.assertEqual(self.drained(lead_supervisor.Quiesce(c, set(), 0.2), c)[0], "stopped")
        procs = lead_supervisor.procs
        with unittest.mock.patch.object(procs, "_run_ps", return_value=(1, b"", b"ps: sysctl: no memory")):
            with self.assertRaises(procs.Unknown):
                procs.same_proc(os.getpid(), "x", strict=True)
        with unittest.mock.patch.object(procs, "_run_ps", return_value=(1, b"", b"")):
            self.assertIsNone(procs.proc_info(os.getpid(), strict=True), "ps -p matching nothing is an answer")
            with self.assertRaises(procs.Unknown):
                lead_supervisor.ps_table()
        lead_supervisor.write_record(self.state, {"boot_id": "c" * 32, "generation": 1, "request_id": None, "pid": 4206649,
                                                  "start": "Thu_Jan_01_00:00:00_1970", "script": "/x", "recorded_at": 1,
                                                  "ended_at": None})
        with unittest.mock.patch.object(procs, "_run_ps", side_effect=OSError(5, "boom")):
            self.assertFalse(procs.same_proc(os.getpid(), "x"), "the default still reads a failure as gone")
            code, lines = lead_supervisor.recover(self.state, set(), 0.5)
            self.assertEqual(code, 1, lines)
            self.assertIn("can't tell", lines[0])
            sup = lead_supervisor.Supervisor(self.state, self.root, self.open, self.sjhome, "jt-1", "fakeh",
                                             ("agy", "gemini-4-neon-high", ""), ["true"])
            with self.assertRaises(lead_supervisor.SupervisorError) as e:
                sup.start()
            self.assertIn("can't tell", e.exception.msg)
        self.assertIsNone(lead_state.load(self.state), "no owner state made")
        self.assertFalse(os.path.exists(lead_supervisor.socket_path(self.sjhome, self.root, self.open)))

    def test_one_table_per_poll_and_isolation_before_the_first_signal(self):
        """Findings 5 and 6: each poll reads ps once (ancestors from that table), and a worker that turns
        up in the lead's group before the first signal still means nothing is signalled."""
        c = self.spawn_fake("idle")
        until(lambda: self.pid_of(1), what="the fake CLI")
        calls, worker = [], 4206649

        def table():
            tab = lead_supervisor.ps_table()
            calls.append(1)
            if len(calls) >= 2:
                tab[worker] = (c.pid, c.pgid, os.getuid(), False, "Thu_Jan_01_00:00:00_1970")
            return tab
        with unittest.mock.patch.object(lead_supervisor.procs, "ancestors", side_effect=AssertionError("a second ps")):
            q = lead_supervisor.Quiesce(c, {worker}, 0.5, table=table)
            self.assertIsNone(q.result)
            self.assertEqual(q.poll()[0], "isolation")
        self.assertEqual(len(calls), 2, "one process table per poll")
        time.sleep(0.3)
        self.assertIsNone(self.fake("sig", 1), "nothing signalled")
        self.assertTrue(alive(c.pid))
        self.assertEqual(self.drained(lead_supervisor.Quiesce(c, set(), 0.5), c)[0], "stopped")

    def test_recycled_group_id_is_never_ours(self):
        """Finding 7: once the leader is gone, a process with its old group id is counted only while a
        pinned member proves the group the lead's; a recycled one is ignored, an unprovable one unproven."""
        lead, start, uid = 4206649, "Thu_Jan_01_00:00:00_1970", os.getuid()
        me = {os.getpid(): (os.getppid(), os.getpgrp(), uid, False, "Thu_Jan_01_00:00:01_1970")}
        first = dict(me)
        first[lead] = (1, lead, uid, False, start)
        first[lead + 1] = (lead, lead, uid, False, "Fri_Jan_02_00:00:00_1970")  # the lead's tool
        for reused, want in ((True, "stopped"), (False, "unproven")):
            with self.subTest(reused=reused):
                later = dict(me)
                later[lead + 2] = (1, lead, uid, False, "Sat_Jan_03_00:00:00_1970")  # a stranger, group id `lead`
                if reused:
                    later[lead] = (1, lead, uid, False, "Sat_Jan_03_00:00:00_1970")  # the PID is another's now
                tabs = [first, later]
                q = lead_supervisor.Quiesce(lead_supervisor.Child(lead, start, 1, own=False), set(), 0.5,
                                            table=lambda: tabs.pop(0) if len(tabs) > 1 else tabs[0])
                self.assertEqual(set(q.seen), {lead, lead + 1}, "pinned while the leader was there")
                self.assertEqual(q.poll()[0], want)
                self.assertNotIn(lead + 2, q.seen, "never counted the lead's")
                self.assertEqual(q.stage, -1, "nothing signalled")


class RecoverTest(SupTemp):
    def base(self, gen=3, phase_doc=None):
        doc = lead_state.initial(self.root, self.open, "fakeh", "jt-1", {"pid": 999999, "start": "Thu_Jan_01_00:00:00_1970",
                                 "boot_id": "c" * 32}, lead_state.owner_tuple("agy", "gemini-4-neon-high", "", gen))
        lead_state.create(self.state, phase_doc or doc)
        return doc

    def test_unrecorded_generation_refused(self):
        self.base()
        before = Path(self.owner_file()).read_bytes()
        code, lines = lead_supervisor.recover(self.state, set(), 0.5)
        self.assertEqual(code, 1)
        self.assertIn("no child record", lines[0])
        self.assertEqual(Path(self.owner_file()).read_bytes(), before, "state untouched")

    def test_pid_reuse_refused(self):
        self.base()
        other = subprocess.Popen(["sleep", "300"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        lead_supervisor.write_record(self.state, {"boot_id": "c" * 32, "generation": 3, "request_id": None, "pid": other.pid,
                                                  "start": "Mon_Jan_01_00:00:00_2001", "script": "/x", "recorded_at": 1,
                                                  "ended_at": None})
        code, lines = lead_supervisor.recover(self.state, set(), 0.5)
        self.assertEqual(code, 0, lines)
        self.assertIn("reused", lines[0])
        self.assertIsNone(other.poll(), "a reused PID is never signalled")
        doc = lead_state.load(self.state)
        self.assertEqual((doc["phase"], doc["active"]["generation"], doc["supervisor"]), ("active", 3, None))

    def test_live_supervisor_refused(self):
        lock = lead_supervisor.LifetimeLock(self.state).acquire()
        self.addCleanup(lock.release)
        self.assertEqual(lead_supervisor.recover(self.state, set())[0], 75)

    def test_claim_after_death(self):
        doc = self.base(gen=3)
        new = lead_state.claim(doc, dict(SUP), "jt-9")
        self.assertEqual((new["active"]["generation"], new["last_generation"], new["terminal"], new["supervisor"]),
                         (4, 4, "jt-9", SUP))
        rid = lead_state.new_id()
        busy = lead_state.open_request(doc, target_claude(), "low-7d", False, {}, NOW, 120, rid=rid)
        with self.assertRaises(Conflict):
            lead_state.claim(busy, dict(SUP))
        self.assertEqual(lead_state.interrupted(busy, "x")["phase"], "failed")
        self.assertEqual(lead_state.release(new, SUP["boot_id"])["supervisor"], None)
        self.assertEqual(lead_state.release(new, "d" * 32)["supervisor"], SUP, "another boot's release does nothing")


class StartTest(SupTemp):
    def supervisor(self, jhome):
        return lead_supervisor.Supervisor(self.state, self.root, self.open, jhome, "jt-1", "fakeh",
                                          ("agy", "gemini-4-neon-high", ""), ["true"])

    def test_socket_opens_before_the_state_changes(self):
        """Finding 8: a socket path over the limit or a bind that fails leaves the state as it was."""
        long_home = "/tmp/" + "j" * 100
        with self.assertRaises(lead_supervisor.SupervisorError):
            self.supervisor(long_home).start()
        self.assertIsNone(lead_state.load(self.state), "no owner state created")
        self.assertEqual(lead_supervisor.records(self.state), [], "no generation reserved")
        doc = lead_state.initial(self.root, self.open, "fakeh", "jt-1", dict(SUP),
                                 lead_state.owner_tuple("agy", "gemini-4-neon-high", "", 3))
        lead_state.create(self.state, lead_state.release(doc, SUP["boot_id"]))
        before = Path(self.owner_file()).read_bytes()
        path = lead_supervisor.socket_path(self.sjhome, self.root, self.open)
        os.makedirs(path)  # something in the way: the bind fails
        for home in (long_home, self.sjhome):
            with self.subTest(home=home):
                with self.assertRaises(lead_supervisor.SupervisorError) as e:
                    self.supervisor(home).start()
                self.assertIn("socket", e.exception.msg)
                self.assertEqual(Path(self.owner_file()).read_bytes(), before, "generation not bumped, nothing claimed")
        os.rmdir(path)
        sup = self.supervisor(self.sjhome)
        self.assertEqual(sup.start(), 4, "the lock was released: a good start claims the next generation")
        sup.close()


class TypingTest(unittest.TestCase):
    def test_sends_are_typed_in_pieces(self):
        """Finding 11: a send goes in pieces of at most 256 bytes cut after a space and never inside a
        character, 0.1 s apart, its Enter 0.5 s after; the user's keystrokes go as they come."""
        data = ("".join("w%03d " % i for i in range(150)) + "é" * 300).encode()
        ps = lead_supervisor.pieces(data)
        self.assertEqual(b"".join(ps), data)
        self.assertTrue(all(len(p) <= lead_supervisor.PIECE for p in ps))
        self.assertTrue(all(p.endswith(b" ") for p in ps[:3]), "cut after a space")
        for p in ps:
            p.decode("utf-8")  # whole characters only
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        t = lead_supervisor.Typing()
        t.keys(b"k")
        t.type(data, True)
        now, writes = 100.0, []
        while len(t):
            now += t.wait(now)
            t.write(w, now)
            writes.append((now, os.read(r, 65536)))
        self.assertEqual(writes[0], (100.0, b"k"))
        self.assertEqual([x for _, x in writes[1:-1]], ps)
        gaps = [round(b[0] - a[0], 6) for a, b in zip(writes[1:], writes[2:])]
        self.assertEqual(gaps, [lead_supervisor.PIECE_GAP] * (len(ps) - 1) + [lead_supervisor.ENTER_GAP])
        self.assertEqual(writes[-1][1], b"\r")


class OpenRowTest(Temp):
    def setUp(self):
        Temp.setUp(self)
        self.open = os.path.join(self.root, "handoffs/OPEN.md")
        self.write(self.open, OPEN_TEXT)
        os.chmod(self.open, 0o640)

    def test_replace_keeps_every_other_byte(self):
        ino = os.stat(self.open).st_ino
        self.assertEqual(lead_supervisor.session_row(self.open), "jt-1 · agy/gemini-4-neon-high")
        lead_supervisor.replace_session_row(self.state, self.open, "jt-1 · agy/gemini-4-neon-high", "jt-1 · claude/claude-opus-5-5")
        got = Path(self.open).read_bytes()
        self.assertEqual(got, OPEN_TEXT.replace("agy/gemini-4-neon-high", "claude/claude-opus-5-5").encode())
        self.assertEqual((os.stat(self.open).st_ino, stat.S_IMODE(os.stat(self.open).st_mode)), (ino, 0o640))

    def test_conflicts(self):
        before = Path(self.open).read_bytes()
        with self.assertRaises(Conflict):
            lead_supervisor.replace_session_row(self.state, self.open, "jt-2 · agy/x", "jt-1 · claude/y")

        def meddle():
            with open(self.open, "ab") as f:
                f.write(b"\n- a worker row added meanwhile")
        with self.assertRaises(Conflict):
            lead_supervisor.replace_session_row(self.state, self.open, "jt-1 · agy/gemini-4-neon-high", "jt-1 · claude/y",
                                                _between=meddle)
        self.assertEqual(Path(self.open).read_bytes(), before + b"\n- a worker row added meanwhile", "the meddler's write kept")
        with lead_state.OwnerLock(self.state):
            with self.assertRaises(Busy):
                lead_supervisor.replace_session_row(self.state, self.open, "jt-1 · agy/gemini-4-neon-high", "jt-1 · x/y")

    def test_a_write_meanwhile_is_a_conflict_even_with_the_same_bytes(self):
        """Finding 12: the file is checked again (inode, size, mtime, bytes) right before the in-place write."""
        before = Path(self.open).read_bytes()

        def rewrite():
            time.sleep(0.05)
            with open(self.open, "r+b") as f:
                f.write(before)
        with self.assertRaises(Conflict):
            lead_supervisor.replace_session_row(self.state, self.open, "jt-1 · agy/gemini-4-neon-high", "jt-1 · claude/y",
                                                _between=rewrite)
        self.assertEqual(Path(self.open).read_bytes(), before)

        write_all = lead_supervisor._write_all

        def replaced(fd, data, old_len):  # another writer's rename, after the last check
            self.write(self.open + ".new", before.decode())
            os.replace(self.open + ".new", self.open)
            write_all(fd, data, old_len)
        with unittest.mock.patch.object(lead_supervisor, "_write_all", replaced), self.assertRaises(Conflict):
            lead_supervisor.replace_session_row(self.state, self.open, "jt-1 · agy/gemini-4-neon-high", "jt-1 · claude/y")
        self.assertEqual(Path(self.open).read_bytes(), before)
        short = "jt-1 · a/b"
        lead_supervisor.replace_session_row(self.state, self.open, "jt-1 · agy/gemini-4-neon-high", short)
        self.assertEqual(Path(self.open).read_bytes(), before.replace(b"jt-1 \xc2\xb7 agy/gemini-4-neon-high", short.encode()),
                         "a shorter row: the file is cut to its new length")


class HandleTest(Temp):
    def test_uid_size_and_dedupe_bound(self):
        sup = lead_supervisor.Supervisor(self.state, self.root, "/x/OPEN.md", self.jhome, "jt-1", "fakeh",
                                         ("agy", "m", ""), ["true"])
        lead_state.create(self.state, owner("agy"))
        line = json.dumps({"id": "ab" * 8, "action": "status", "boot": sup.boot}).encode()
        self.assertEqual(sup.handle(line, os.getuid() + 1)["code"], "uid")
        self.assertEqual(sup.handle(line, None)["code"], "uid", "an unknown peer is refused")
        self.assertTrue(sup.handle(line, os.getuid())["ok"])
        self.assertEqual(sup.handle(b"x" * (lead_supervisor.MSG_MAX + 1), os.getuid())["code"], "size")
        for i in range(lead_supervisor.DEDUPE + 5):
            sup.handle(json.dumps({"id": "%016x" % i, "action": "status", "boot": sup.boot}).encode(), os.getuid())
        self.assertEqual(len(sup.dedupe), lead_supervisor.DEDUPE)
        self.assertEqual(lead_supervisor.sanitize(b"\x1b[1;31mred\x1b[0m\r\nok\x07\x1b]0;title\x07!"), "red\nok!")

    def test_a_bad_request_is_an_error_reply(self):
        """Finding 2 (and 10): nothing a client sends raises out of handle; read with bytes=0 reads nothing."""
        sup = lead_supervisor.Supervisor(self.state, self.root, "/x/OPEN.md", self.jhome, "jt-1", "fakeh",
                                         ("agy", "m", ""), ["true"])
        lead_state.create(self.state, owner("agy"))
        me = os.getuid()

        def req(**kw):
            return json.dumps(dict({"id": os.urandom(8).hex(), "boot": sup.boot, "generation": 1}, **kw)).encode()

        def code(raw):
            return sup.handle(raw, me).get("code")
        self.assertEqual(code(req(action="status", boot="é" * 32)), "boot", "a non-ASCII boot token")
        deep = b'{"id":"abababababababab","action":"status","x":' + b"[" * 60000 + b"]" * 60000 + b"}"
        # Python 3.14's json reads this far down, so the request gets on to its missing boot token
        self.assertIn(code(deep), ("usage", "boot"), "nesting past the recursion limit")
        self.assertEqual(code(req(action="send", text="\ud800")), "usage", "a lone surrogate")
        for action, kw in (("send", {"text": 5}), ("send", {"text": "x", "enter": "yes"}), ("read", {"bytes": True}),
                           ("accept", {"request_id": "ab" * 16, "native_session": 5}), ("cancel", {"request_id": "x"}),
                           ("prepare", {"request_id": "ab" * 16, "idle": 1})):
            with self.subTest(action=action, kw=kw):
                self.assertEqual(code(req(action=action, **kw)), "usage")
        sup.tail += b"the screen"
        self.assertEqual(sup.handle(req(action="read", bytes=0), me)["text"], "")
        self.assertEqual(sup.handle(req(action="read", bytes=6), me)["text"], "screen")
        with unittest.mock.patch.object(sup, "_rpc_read", side_effect=RuntimeError("boom")):
            rep = sup.handle(req(action="read"), me)
        self.assertEqual((rep["ok"], rep["code"]), (False, "internal"))
        rid = lead_state.new_id()
        lead_state.update(self.state, lambda d: lead_state.open_request(d, target_claude(), "low-7d", False, {}, time.time(),
                                                                        120, rid=rid))
        with unittest.mock.patch.object(lead_supervisor.lead_state, "archive", side_effect=OSError(28, "No space left")):
            rep = sup.handle(req(action="cancel", request_id=rid), me)
        self.assertTrue(rep["ok"] and "No space" in rep["archive_error"], rep)
        self.assertEqual((lead_state.load(self.state)["phase"], lead_state.load(self.state)["request"]), ("active", None))
        for fill in (b'"', b"\xff"):  # each takes more bytes in the reply than on the screen
            sup.tail[:] = fill * lead_supervisor.READ_MAX + b"the end"
            rep = sup.handle(req(action="read", bytes=lead_supervisor.READ_MAX), me)
            self.assertTrue(rep["text"].endswith("the end") and len(rep["text"]) > 10000)
            self.assertLessEqual(len(json.dumps(rep, separators=(",", ":"), ensure_ascii=False).encode()), lead_supervisor.MSG_MAX)
        a, b = socket.socketpair()
        self.addCleanup(b.close)
        x = lead_supervisor._Conn(a, 0)
        sup.conns.append(x)
        sup._reply(x, {"ok": False, "error": "echoed \ud800"})
        self.assertEqual(json.loads(b.recv(65536))["error"], "echoed \ud800", "an unencodable reply goes escaped")

    def test_a_target_that_never_accepted_and_wasnt_stopped(self):
        sup = lead_supervisor.Supervisor(self.state, self.root, "/x/OPEN.md", self.jhome, "jt-1", "fakeh",
                                         ("agy", "m", ""), ["true"])
        lead_state.create(self.state, owner("agy"))
        rid = lead_state.new_id()
        lead_state.update(self.state, lambda d: lead_state.open_request(d, target_claude(), "low-7d", True, {}, NOW, 120, rid=rid))
        doc = lead_state.update(self.state, lambda d: lead_state.begin_start(d, rid))
        doc["request"]["launch_attempted"] = True
        doc["supervisor"] = dict(doc["supervisor"] or {"pid": os.getpid(), "start": "x", "socket": "/x"}, boot_id=sup.boot)
        lead_state.update(self.state, lambda d: doc)
        sup.child = types.SimpleNamespace(gen=doc["request"]["launch_generation"], exited=False, poll=lambda: None, status=None,
                                          master=None)
        sup.accept_by = 0
        with unittest.mock.patch.object(sup, "protected", return_value=None):
            sup.tick()
        doc = lead_state.load(self.state)
        self.assertEqual(doc["phase"], "failed")
        self.assertIn("no --accept within the deadline; not stopped: ", doc["request"]["error"])

    def test_ctrl_c_leaves_when_the_lead_cant_be_stopped(self):
        """The workers' PIDs can't be listed, so nothing is signalled: input stays held, but Ctrl-C ends the supervisor."""
        sup = lead_supervisor.Supervisor(self.state, self.root, "/x/OPEN.md", self.jhome, "jt-1", "fakeh",
                                         ("agy", "m", ""), ["true"])
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        sup.stdin, sup.child, sup.frozen = r, types.SimpleNamespace(exited=False), True
        os.write(w, b"\x03")
        sup._from_user()
        self.assertIsNone(sup.exit_code, "while a stop may still work, input is only held")
        got = []
        with unittest.mock.patch.object(sup, "protected", return_value=None):
            sup._stop_child(got.append)
        self.assertEqual(got[0][0], "isolation")
        os.write(w, b"\x03")
        sup._from_user()
        self.assertEqual(sup.exit_code, 0)


# ---------------------------------------------------------------- the managed lead's command line (2B-2a)

BODY = "# Lead handover\n" + "".join("## %s\n%s\n" % (h, "Ship the parser." if i == 0 else "none")
                                     for i, h in enumerate(lead_cli.HEADINGS))


class CliTemp(SupTemp):
    """lead_cli's commands in-process, as the managed lead (JARVIS_LEAD_GENERATION/BOOT), the
    terminal user (no markers) or a worker, against a supervisor this test runs."""

    def ctx(self, **config):
        c = make_ctx(self.root, **config)
        c.jhome = self.sjhome
        return c

    def boot(self):
        return lead_supervisor.read_info(self.state)["boot_id"]

    def as_lead(self, gen, boot=None, rid=None, **extra):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": self.tmp,
               "JARVIS_LEAD_GENERATION": str(gen), "JARVIS_LEAD_BOOT": boot or self.boot(), "JARVIS_ROLE": "lead"}
        if rid:
            env["JARVIS_LEAD_REQUEST"] = rid
        env.update(extra)
        return env

    def as_user(self, **extra):
        return dict({"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": self.tmp}, **extra)

    def cli(self, fn, env, *args, **config):
        """(exit code, output) of lead_cli's fn(ctx, args) with os.environ as env."""
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out):
            try:
                code = fn(self.ctx(**config), list(args))
            except Die as e:
                return e.code, e.msg
        return code, out.getvalue()

    def body(self, text=BODY, name=lead_cli.BODY):
        p = os.path.join(self.state, name)
        self.write(p, text)
        return p

    def handover(self, env, *args):
        return self.cli(lead_cli.cmd_lead_handover, env, *args)

    def ready_request(self):
        """A request whose source published a handover (with the state's own transitions)."""
        rid = self.request()
        lead_state.update(self.state, lambda d: lead_state.mark_ready(d, rid, 1, "a" * 64, "b" * 64, time.time()))
        self.rpc("handover", request_id=rid)
        return rid


class ExecTest(CliTemp):
    def test_exec_publishes_once_and_refuses_other_content(self):
        self.behave(gen2="accept", check_sleep=4)
        self.start_sup()
        self.wait_state(lambda d: d["phase"] == "active", "active")
        rid = self.request()
        self.body()
        self.assertEqual(self.handover(self.as_lead(2), "--exec", rid, "--body", lead_cli.BODY)[0], 1, "not the source generation")
        self.assertEqual(self.handover(self.as_user(), "--exec", rid, "--body", lead_cli.BODY)[0], 1, "not a lead at all")
        self.assertEqual(self.handover(self.as_lead(1, "c" * 32), "--exec", rid, "--body", lead_cli.BODY)[0], 1, "another boot")
        code, out = self.handover(self.as_lead(1), "--exec", rid, "--body", "handoffs/.jarvis/" + lead_cli.BODY)
        self.assertEqual(code, 0, out)
        doc = lead_state.load(self.state)
        ready = doc["request"]["ready"]
        a = os.path.join(lead_state.archive_dir(self.state), rid)
        with open(os.path.join(a, "handover.md"), "rb") as f:
            data = f.read()
        self.assertEqual(hashlib.sha256(data).hexdigest(), ready["sha256"])
        with open(self.open, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), ready["open_sha256"])
        with open(os.path.join(a, "open.md"), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), ready["open_sha256"], "OPEN's snapshot archived")
        with open(os.path.join(self.state, lead_cli.CANON), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual(doc["request"]["snapshot_relpath"], "handovers/%s/handover.md" % rid)
        text = data.decode()
        self.assertTrue(text.startswith("---\nschema: 1\nrequest-id: %s\nsource-generation: 1\nsource-agent: agy\n"
                                        "target-agent: claude\nreason: low-7d\nmode: graceful\nprepared-at: " % rid), text)
        self.assertIn("## Current objective\nShip the parser.\n\n## User decisions", text)
        # the same content again: a duplicate, nothing rewritten; other content: refused
        code, out = self.handover(self.as_lead(1), "--exec", rid, "--body", "handoffs/.jarvis/" + lead_cli.BODY)
        self.assertEqual(code, 0, out)
        self.assertIn("already", out)
        self.body(BODY.replace("Ship the parser.", "Something else."))
        code, out = self.handover(self.as_lead(1), "--exec", rid, "--body", "handoffs/.jarvis/" + lead_cli.BODY)
        self.assertEqual(code, 1, out)
        with open(os.path.join(a, "handover.md"), "rb") as f:
            self.assertEqual(f.read(), data, "the published handover is immutable")
        self.assertEqual(lead_state.load(self.state)["request"]["ready"], ready)
        doc = self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2", 40)
        self.assertEqual(doc["active"]["request_id"], rid)

    def test_body_must_be_ours_and_complete(self):
        self.behave(check_sleep=30)
        self.start_sup()
        rid = self.request()
        lead = self.as_lead(1)
        cases = {"missing": BODY.replace("## Recovery limits\nnone\n", ""),
                 "empty": BODY.replace("## Recovery limits\nnone\n", "## Recovery limits\n\n"),
                 "reordered": BODY.replace("## Current objective", "## Zcurrent").replace("## Zcurrent", "## Recovery x"),
                 "prose first": "hello\n" + BODY}
        for name, text in cases.items():
            with self.subTest(name):
                self.body(text)
                self.assertEqual(self.handover(lead, "--exec", rid, "--body", "handoffs/.jarvis/" + lead_cli.BODY)[0], 2)
        outside = os.path.join(self.tmp, "body.md")
        self.write(outside, BODY)
        self.assertEqual(self.handover(lead, "--exec", rid, "--body", outside)[0], 2, "outside handoffs/.jarvis")
        os.symlink(outside, os.path.join(self.state, "link.md"))
        self.assertEqual(self.handover(lead, "--exec", rid, "--body", "handoffs/.jarvis/link.md")[0], 2, "a symlink")
        self.body("x" * (lead_cli.MAX + 1))
        self.assertEqual(self.handover(lead, "--exec", rid, "--body", "handoffs/.jarvis/" + lead_cli.BODY)[0], 2, "oversize")
        self.assertIsNone(lead_state.load(self.state)["request"]["ready"], "nothing published")
        self.assertEqual(self.handover(lead, "--exec", "z" * 32, "--body", "x")[0], 2)


class AcceptCancelRetryTest(CliTemp):
    def test_accept_only_by_the_launched_generation(self):
        self.behave(gen2="idle")
        self.start_sup()
        rid = self.ready_request()
        self.wait_state(lambda d: d["phase"] == "starting" and d["request"]["launch_attempted"], "launched")
        until(lambda: self.pid_of(2), what="generation 2")
        self.assertEqual(self.handover(self.as_lead(1, rid=rid), "--accept", rid)[0], 1, "the old generation")
        self.assertEqual(self.handover(self.as_lead(2, rid="d" * 32), "--accept", rid)[0], 1, "launched for another request")
        self.assertEqual(self.handover(self.as_lead(2, "c" * 32, rid=rid), "--accept", rid)[0], 1, "another boot")
        self.assertEqual(self.handover(self.as_user(), "--accept", rid)[0], 1, "the terminal user")
        self.assertEqual(self.handover(self.as_lead(2, rid=rid, JARVIS_ROLE="worker"), "--accept", rid)[0], 1, "a worker")
        code, out = self.handover(self.as_lead(2, rid=rid), "--accept", rid)
        self.assertEqual(code, 0, out)
        doc = lead_state.load(self.state)
        self.assertEqual((doc["phase"], doc["active"]["generation"], doc["active"]["agent"]), ("active", 2, "claude"))
        code, out = self.handover(self.as_lead(2, rid=rid), "--accept", rid)
        self.assertEqual(code, 0, out)
        self.assertIn("already", out)
        self.assertEqual(lead_state.load(self.state)["revision"], doc["revision"], "the repeat changes nothing")

    def test_cancel_while_preparing(self):
        self.start_sup()
        self.wait_state(lambda d: d["phase"] == "active", "active")
        rid = self.request()
        self.assertEqual(self.handover(self.as_lead(1, JARVIS_ROLE="worker"), "--cancel", rid)[0], 1)
        self.assertEqual(self.handover(self.as_user(CLAUDECODE="1"), "--cancel", rid)[0], 1, "an agent is no terminal user")
        code, out = self.handover(self.as_lead(1), "--cancel", rid)
        self.assertEqual(code, 0, out)
        doc = lead_state.load(self.state)
        self.assertEqual((doc["phase"], doc["request"], doc["active"]["generation"]), ("active", None, 1))
        with open(os.path.join(lead_state.archive_dir(self.state), rid, "request.json")) as f:
            self.assertEqual(json.load(f)["error"], "cancelled")
        self.assertEqual(self.handover(self.as_lead(1), "--cancel", rid)[0], 1, "nothing left to cancel")
        rid2 = self.request()
        self.assertEqual(self.handover(self.as_user(), "--cancel", rid2)[0], 0, "the terminal user cancels too")
        self.assertEqual(self.launches(), ["1"], "nothing launched")

    def test_retry_after_a_failure_launches_once(self):
        self.behave(gen2="badinterp", gen3="accept")
        self.start_sup()
        rid = self.ready_request()
        self.wait_state(lambda d: d["phase"] == "failed", "failed")
        with unittest.mock.patch.object(lead_cli, "check", return_value=("target-low: 5h 3% left", None)):
            self.assertEqual(self.handover(self.as_user(), "--retry", rid)[0], 75, "held by its target")
        with unittest.mock.patch.object(lead_cli, "check", return_value=(None, None)):
            self.assertEqual(self.handover(self.as_lead(2), "--retry", rid)[0], 1, "a lead can't retry")
            self.assertEqual(self.handover(self.as_user(JARVIS_ROLE="lead"), "--retry", rid)[0], 1, "lead markers")
            code, out = self.handover(self.as_user(), "--retry", rid)
        self.assertEqual(code, 0, out)
        doc = self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 3, "generation 3", 30)
        self.assertNotEqual(doc["active"]["request_id"], rid)
        self.assertEqual(self.launches(), ["1", "2", "3"], "one launch per request")
        with open(os.path.join(lead_state.archive_dir(self.state), rid, "request.json")) as f:
            self.assertEqual(json.load(f)["outcome"], "failed")
        self.assertEqual(self.handover(self.as_user(), "--retry", rid)[0], 1, "an old request retries no more")


class RequestStatusTest(CliTemp):
    def test_requests(self):
        self.start_sup()
        self.wait_state(lambda d: d["phase"] == "active", "active")
        self.assertEqual(self.handover(self.as_user(), "--to", "claude", "--model", "claude-fable-5-1")[0], 2, "Fable never leads")
        self.assertEqual(self.handover(self.as_user(), "--model", "x")[0], 2)
        self.assertEqual(self.handover(self.as_user(), "--to", "codex")[0], 2)
        self.assertEqual(self.handover(self.as_user(JARVIS_ROLE="worker"), "--to", "claude")[0], 1, "a worker")
        self.assertEqual(self.handover(self.as_lead(2), "--to", "claude")[0], 1, "a stale generation")
        with unittest.mock.patch.object(lead_cli, "check", return_value=("target-red", None)):
            self.assertEqual(self.handover(self.as_user(), "--to", "claude")[0], 75)
        self.assertIsNone(lead_state.load(self.state)["request"], "a held request is no request")
        with unittest.mock.patch.object(lead_cli, "check", return_value=(None, None)) as chk:
            code, out = self.handover(self.as_user(), "--to", "agy")
            self.assertEqual((code, chk.call_count), (0, 0), "already the lead: nothing to do")
            code, out = self.handover(self.as_lead(1), "--to", "claude", "--effort", "medium")
        self.assertEqual(code, 0, out)
        doc = lead_state.load(self.state)
        req = doc["request"]
        self.assertEqual((doc["phase"], req["reason"], req["target"]["agent"], req["target"]["model"], req["target"]["effort"]),
                         ("preparing", "manual", "claude", "claude-opus-5-5", "medium"))
        self.assertTrue(req["prepare_sent"], "the source asked: its instructions are the output")
        self.assertIn("handover --exec %s --body handoffs/.jarvis/lead-handover.body.md" % req["id"], out)
        self.assertIsNone(self.fake("in", 1), "nothing typed into it")
        with unittest.mock.patch.object(lead_cli, "check", return_value=(None, None)):
            self.assertEqual(self.handover(self.as_user(), "--to", "claude")[0], 75, "one in flight")
        code, out = self.handover(self.as_user(), "--status", "--json")
        st = json.loads(out)
        self.assertEqual((st["phase"], st["request"]["id"], st["supervisor"]["alive"], st["effective"]["agent"]),
                         ("preparing", req["id"], True, "agy"))
        code, out = self.handover(self.as_user(), "--status")
        self.assertIn("phase preparing", out)
        self.assertIn(req["id"], out)
        self.assertEqual(self.handover(self.as_user(), "--status", "--yaml")[0], 2)

    def test_a_user_request_is_queued_for_a_working_lead(self):
        self.start_sup()
        self.wait_state(lambda d: d["phase"] == "active", "active")
        with unittest.mock.patch.object(lead_cli, "check", return_value=(None, None)):
            code, out = self.handover(self.as_user(), "--to", "claude")
        self.assertEqual(code, 0, out)
        self.assertIn("queued for the lead's next stop", out)
        st = self.rpc("status")
        self.assertTrue(st["pending_prepare"])
        self.assertFalse(lead_state.load(self.state)["request"]["prepare_sent"])

    def test_no_supervisor_no_request(self):
        lead_state.create(self.state, owner())
        self.assertEqual(self.handover(self.as_user(), "--to", "claude")[0], 1)
        code, out = self.handover(self.as_user(), "--status")
        self.assertIn("pid 4242 not running", out)


class StartProjectionTest(CliTemp):
    def test_start_check(self):
        start = lambda env, t="jt-1": self.cli(lead_cli.cmd_lead_start, env, "--terminal", t)  # noqa: E731
        self.assertEqual(start(self.as_user()), (0, ""), "no managed lead: jarvis start's own rules")
        self.start_sup()
        self.wait_state(lambda d: d["phase"] == "active", "active")
        self.assertEqual(start(self.as_lead(1)), (0, "agy/gemini-4-neon-high\n"))
        row = lead_supervisor.session_row(self.open)
        self.assertEqual(row, "jt-1 · " + start(self.as_lead(1))[1].strip(), "the row the supervisor writes")
        for env, t in ((self.as_user(), "jt-1"), (self.as_lead(2), "jt-1"), (self.as_lead(1), "jt-9"),
                       (self.as_lead(1, "c" * 32), "jt-1")):
            code, msg = start(env, t)
            self.assertEqual(code, 1, (env, t))
            self.assertIn("--force included", msg)

    def test_projection(self):
        proj = lambda **c: self.cli(lead_cli.cmd_lead_projection, self.as_user(), **c)  # noqa: E731
        self.assertEqual(proj(), (0, ""))
        lead_state.create(self.state, live_owner("claude", 3))
        self.assertEqual(proj(), (0, "claude\0claude-opus-5-5\0high\0"), "its supervisor runs: the runtime owner")
        lead_state.update(self.state, lambda d: dict(d, supervisor=dict(SUP)))
        self.assertEqual(proj(JARVIS_LEAD_AGENT="agy"), (0, ""), "its supervisor is gone: jarvis.conf's")
        lead_state.update(self.state, lambda d: dict(d, supervisor=None))
        self.assertEqual(proj(JARVIS_LEAD_AGENT="agy"), (0, ""), "released: jarvis.conf's")
        rid = lead_state.new_id()
        lead_state.update(self.state, lambda d: lead_state.open_request(d, {"agent": "agy", "model": "gemini-4-neon-high"},
                                                                         "zero", True, {}, NOW, 120, rid=rid))
        lead_state.update(self.state, lambda d: lead_state.begin_start(d, rid))
        self.assertEqual(proj(), (0, "agy\0gemini-4-neon-high\0\0"), "starting: its target")
        lead_state.update(self.state, lambda d: lead_state.fail(d, rid, "x"))
        self.assertEqual(proj(), (0, "none\0\0\0"), "failed: no lead")
        self.write(self.owner_file(), "{")
        self.assertEqual(proj(), (0, ""), "untrusted: jarvis.conf's")

    def test_primary_without_a_supervisor(self):
        lead_state.create(self.state, owner("agy", 2))
        rid = lead_state.new_id()
        lead_state.update(self.state, lambda d: lead_state.open_request(d, target_claude(), "zero", True, {}, NOW, 120, rid=rid))
        lead_state.update(self.state, lambda d: lead_state.fail(d, rid, "quiescence unproven"))
        prim = lambda env: self.cli(lead_cli.cmd_lead_primary, env, JARVIS_LEAD_AGENT="claude")  # noqa: E731
        self.assertEqual(prim(self.as_lead(2, "b" * 32))[0], 1, "the terminal user's only")
        code, out = prim(self.as_user())
        self.assertEqual(code, 0, out)
        doc = lead_state.load(self.state)
        self.assertEqual((doc["phase"], doc["request"], doc["active"]["agent"], doc["active"]["model"], doc["active"]["generation"]),
                         ("active", None, "claude", "claude-opus-5-5", 2))
        with open(os.path.join(lead_state.archive_dir(self.state), rid, "request.json")) as f:
            self.assertEqual(json.load(f)["outcome"], "replaced-by-primary")


class StaleOwnerTest(CliTemp):
    """lead-owner.json left by a managed lead whose supervisor is gone: jarvis.conf's lead stands
    again (the caps, --check, --primary for codex and opencode)."""

    def stale(self, agent="agy", phase="active"):
        lead_state.create(self.state, owner(agent, 2))
        if phase == "active":
            lead_state.update(self.state, lambda d: lead_state.release(d, SUP["boot_id"]))
            return None
        rid = lead_state.new_id()
        lead_state.update(self.state, lambda d: lead_state.open_request(d, target_claude(), "zero", True, {}, NOW, 120, rid=rid))
        lead_state.update(self.state, lambda d: lead_state.begin_start(d, rid))
        if phase == "failed":
            lead_state.update(self.state, lambda d: lead_state.fail(d, rid, "x"))
        lead_state.update(self.state, lambda d: lead_state.release(d, SUP["boot_id"]))
        return rid

    def test_caps_count_jarvis_conf_lead(self):
        from jarvis_core import caps
        self.stale("agy")
        c = self.ctx(JARVIS_LEAD_AGENT="claude")
        eff = context.effective_lead(c)
        self.assertEqual((eff["source"], eff["agent"], eff.get("stale")), ("primary", "claude", True))
        self.assertEqual((caps.lead_agent(c), caps.lead_n(c)), ("claude", 1), "the hand-opened Claude lead counts")
        self.write(self.open, "# Open\n## Running workers\n- w1 · claude/claude-opus-5-5 · term r1\n")
        self.assertEqual(caps.claude_sessions(c), 2, "Jarvis plus one Claude worker")
        for a in ("codex", "opencode"):
            self.assertEqual((caps.lead_agent(self.ctx(JARVIS_LEAD_AGENT=a)), caps.lead_n(self.ctx(JARVIS_LEAD_AGENT=a))), (a, 0))
        lead_state.update(self.state, lambda d: dict(d, supervisor=live_owner()["supervisor"]))
        self.assertEqual(caps.lead_agent(self.ctx(JARVIS_LEAD_AGENT="claude")), "agy", "a live supervisor's owner rules")
        with unittest.mock.patch.object(lead_supervisor.procs, "same_proc", side_effect=lead_supervisor.procs.Unknown("ps")):
            self.assertEqual(caps.lead_agent(self.ctx(JARVIS_LEAD_AGENT="claude")), "agy", "ps can't tell: still the owner")
        self.stale_starting_and_failed_keep_their_answers()

    def test_a_context_sees_the_supervisor_die(self):
        """jarvis watch keeps one context: the supervisor's death shows there too, though it leaves the file as it was."""
        lead_state.create(self.state, live_owner("agy"))
        c, clock = self.ctx(JARVIS_LEAD_AGENT="claude"), [1000.0]
        with unittest.mock.patch.object(time, "monotonic", lambda: clock[0]), \
                unittest.mock.patch.object(lead_supervisor.procs, "same_proc", return_value=True) as ps:
            for _ in range(5):
                self.assertEqual(context.effective_lead(c)["agent"], "agy")
            self.assertEqual(ps.call_count, 1, "one ps for calls close together")
            ps.return_value = False
            clock[0] += 60  # the watcher's next tick
            eff = context.effective_lead(c)
            self.assertEqual((eff["source"], eff["agent"], eff.get("stale")), ("primary", "claude", True))
            self.assertFalse(watch.Lead(c).managed)

    def stale_starting_and_failed_keep_their_answers(self):
        from jarvis_core import caps
        os.unlink(self.owner_file())
        self.stale("agy", "starting")
        self.assertEqual(caps.lead_agent(self.ctx(JARVIS_LEAD_AGENT="codex")), "claude", "starting: its target (--recover)")
        os.unlink(self.owner_file())
        self.stale("agy", "failed")
        self.assertEqual(caps.lead_agent(self.ctx(JARVIS_LEAD_AGENT="codex")), "none", "failed: no lead")

    def test_check_for_an_unmanaged_primary(self):
        chk = lambda: self.cli(lead_cli.cmd_lead_primary, self.as_user(), "--check", JARVIS_LEAD_AGENT="codex")  # noqa: E731
        self.assertEqual(chk(), (0, ""), "no state")
        self.stale("agy")
        self.assertEqual(chk(), (0, ""), "a stale active owner is ignored")
        os.unlink(self.owner_file())
        self.stale("agy", "failed")
        code, msg = chk()
        self.assertEqual(code, 1)
        self.assertIn("jarvis lead --primary", msg)
        os.unlink(self.owner_file())
        self.stale("agy", "starting")
        code, msg = chk()
        self.assertEqual(code, 1)
        self.assertIn("jarvis lead --recover first, then jarvis lead --primary", msg)
        self.assertEqual(self.cli(lead_cli.cmd_lead_primary, self.as_user(), "--bogus")[0], 2)

    def test_primary_codex_or_opencode_ends_the_managed_state(self):
        prim = lambda a: self.cli(lead_cli.cmd_lead_primary, self.as_user(), JARVIS_LEAD_AGENT=a)  # noqa: E731
        self.stale("claude")
        before = lead_state.load(self.state)
        code, out = prim("codex")
        self.assertEqual(code, 0, out)
        self.assertIn("codex leads again, unmanaged", out)
        self.assertFalse(os.path.lexists(self.owner_file()))
        kept = [n for n in os.listdir(lead_supervisor.run_dir(self.state)) if n.startswith("lead-owner.")]
        self.assertEqual(len(kept), 1)
        with open(os.path.join(lead_supervisor.run_dir(self.state), kept[0]), "rb") as f:
            self.assertEqual(json.load(f), json.loads(lead_state.dumps(before)), "kept as it was")
        rid = self.stale("agy", "failed")
        code, out = prim("opencode")
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.lexists(self.owner_file()))
        with open(os.path.join(lead_state.archive_dir(self.state), rid, "request.json")) as f:
            self.assertEqual(json.load(f)["outcome"], "replaced-by-primary")
        self.stale("agy")
        live = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (live.kill(), live.wait()))
        lead_supervisor.write_record(self.state, {"boot_id": SUP["boot_id"], "generation": 2, "pid": live.pid,
                                                  "start": lead_supervisor.procs.lstart_of(live.pid), "ended_at": None})
        code, msg = prim("codex")
        self.assertEqual(code, 1, msg)
        self.assertIn("--recover", msg)
        self.assertTrue(os.path.isfile(self.owner_file()), "a child that may still run: nothing changed")


class BindTest(CliTemp):
    """lead-prepare bind: the projections and the handover file, without a supervisor running
    (supervisor.json and the owner state name the boot this test passes)."""

    BOOT = "b" * 32

    def setUp(self):
        CliTemp.setUp(self)
        lead_supervisor.private_dir(lead_supervisor.run_dir(self.state))
        lead_state.write_atomic(os.path.join(lead_supervisor.run_dir(self.state), "supervisor.json"),
                                lead_state.dumps({"boot_id": self.BOOT, "socket": "/nonexistent", "pid": 4242}))

    def bind(self, gen, agent, rid=None, boot=None):
        env = self.as_user(JARVIS_LEAD_BOOT=boot or self.BOOT)
        return self.cli(lead_cli.cmd_lead_prepare, env, "bind", "--generation", str(gen), "--agent", agent,
                        "--model", "m", "--effort", "", "--request", rid or "-")

    def test_projections_move_to_the_new_generation(self):
        lead_state.create(self.state, owner("agy", 1))
        old = {"lead.launch": "agent: agy\nterminal: jt-1\ngeneration: 7\n", "session.json": '{"session_id": "old-sid"}',
               "lead.external.json": '{"session_id": "old-sid"}', "lead-limit": "t: 1\nsource: screen\n",
               "lead.state": "root: old-root\n", "claude-clear-pending": "70", "claude-clear-pending.generation": "6\n",
               "guard-old-sid": ""}
        for name, text in old.items():
            self.write(os.path.join(self.state, name), text)
        olddir = os.path.join(self.state, "launch/lead/m-7-cccccccc")
        self.write(os.path.join(olddir, ".agents/hooks.json"), "{}")
        self.assertEqual(self.bind(2, "agy")[0], 1, "generation 2 is not the owner")
        self.assertEqual(self.bind(1, "claude")[0], 1, "nor is claude")
        self.assertEqual(self.bind(1, "agy", boot="c" * 32)[0], 1, "another supervisor's job")
        code, out = self.bind(1, "agy")
        self.assertEqual(code, 0, out)
        d = out.split("\n")[0]
        self.assertEqual(d, "handoffs/.jarvis/launch/lead/m-1-bbbbbbbb")
        for name in ("session.json", "lead.external.json", "lead-limit", "lead.state", "claude-clear-pending",
                     "claude-clear-pending.generation", "guard-old-sid"):
            self.assertFalse(os.path.exists(os.path.join(self.state, name)), name)
        for name in ("session.json", "lead-limit", "lead.launch", "claude-clear-pending.generation"):
            with open(os.path.join(self.root, d, "previous", name)) as f:
                self.assertEqual(f.read(), old[name], "archived, not lost")
        with open(os.path.join(self.state, "lead.launch")) as f:
            self.assertEqual(f.read(), "agent: agy\nterminal: /repo\ngeneration: 1\n".replace("/repo", owner()["terminal"]))
        with open(os.path.join(self.state, "lead.stamp")) as f:
            self.assertTrue(f.read().endswith(" unknown\n"))
        self.assertTrue(os.path.isfile(os.path.join(olddir, ".agents/hooks.json")), "the old generation's folder stays")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.root, d)).st_mode), 0o700)

    def starting(self, ready=None):
        lead_state.create(self.state, owner("agy", 1))
        rid = lead_state.new_id()
        lead_state.update(self.state, lambda d: lead_state.open_request(d, target_claude(), "low-7d", False, {}, NOW, 120, rid=rid))
        if ready:
            lead_state.update(self.state, lambda d: lead_state.mark_ready(d, rid, 1, ready, "b" * 64, NOW))
        lead_state.update(self.state, lambda d: lead_state.begin_quiesce(d, rid))
        lead_state.update(self.state, lambda d: lead_state.begin_start(d, rid))
        return rid

    def test_emergency_handover_written_from_local_state(self):
        rid = self.starting()
        self.write(self.open, "# Open\nJarvis session: jt-1 · agy/x\n## Questions for the user\n- which DB?\n"
                              "## Running workers\n- w1 · codex/gpt · term r1\n## To-do\n- ship 2B-2b\n")
        self.body("partial draft")
        self.write(os.path.join(self.state, "watch.pending"), "opened: 1\nevents: handoff a.md; handoff b.md\n")
        self.assertEqual(self.bind(2, "agy", rid)[0], 1, "the target is claude")
        self.assertEqual(self.bind(3, "claude", rid)[0], 1, "generation 2 is the launch")
        code, out = self.bind(2, "claude", rid)
        self.assertEqual(code, 0, out)
        d, ho, src = out.split("\n")[:3]
        self.assertEqual((ho, src), ("handoffs/.jarvis/handovers/%s/handover.md" % rid, "agy"))
        with open(os.path.join(self.root, ho)) as f:
            text = f.read()
        self.assertIn("mode: emergency\n", text)
        for h in lead_cli.HEADINGS:
            self.assertIn("## %s\n" % h, text)
        for want in ("- which DB?", "- w1 · codex/gpt · term r1", "- ship 2B-2b", "- handoff a.md", "unknown — not recovered",
                     "no handover published by the deadline"):
            self.assertIn(want, text)
        lead_cli.sections(text.split("---\n", 2)[2])  # the same format --exec takes
        with open(os.path.join(self.root, os.path.dirname(ho), "draft.md")) as f:
            self.assertEqual(f.read(), "partial draft", "the partial draft kept apart")

    def test_an_emergency_handover_is_always_written(self):
        """OPEN.md past the size limit in 4-byte letters, and a byte that isn't UTF-8: the lead is gone, so it's cut to fit."""
        rows = "".join("- %s\n" % ("\U0001d538" * 300) for _ in range(40)).encode()
        with open(self.open, "wb") as f:
            f.write(b"# Open\nJarvis session: jt-1 \xc2\xb7 agy/x\n## Questions for the user\n- caf\xe9?\n" + rows
                    + b"## Running workers\n" + rows + b"## To-do\n- ship it\n" + rows)
        rid = self.starting()
        code, out = self.bind(2, "claude", rid)
        self.assertEqual(code, 0, out)
        with open(os.path.join(self.root, out.split("\n")[1]), "rb") as f:
            data = f.read()
        self.assertLessEqual(len(data), lead_cli.MAX)
        self.assertIn("- ship it", data.decode("utf-8"))
        self.assertIn("- caf?", data.decode("utf-8"))

    def test_published_handover_must_match(self):
        data = b"published\n"
        rid = self.starting(ready=hashlib.sha256(data).hexdigest())
        a = os.path.join(lead_state.archive_dir(self.state), rid)
        self.write(os.path.join(a, "handover.md"), "tampered\n")
        code, msg = self.bind(2, "claude", rid)
        self.assertEqual(code, 1, msg)
        self.assertIn("doesn't match", msg)
        with open(os.path.join(a, "handover.md"), "wb") as f:
            f.write(data)
        code, out = self.bind(2, "claude", rid)
        self.assertEqual(code, 0, out)

    def test_a_generation_binds_once(self):
        lead_state.create(self.state, owner("agy", 1))
        self.assertEqual(self.bind(1, "agy")[0], 0)
        before = tree(self.state)
        code, msg = self.bind(1, "agy")
        self.assertEqual(code, 1, msg)
        self.assertIn("bound already", msg)
        self.assertEqual(tree(self.state), before, "a refusal changes no file")

    def test_a_live_generation_is_refused(self):
        lead_state.create(self.state, owner("agy", 1))
        self.write(os.path.join(self.state, "session.json"), '{"session_id": "live"}')
        lead_supervisor.write_record(self.state, {"boot_id": self.BOOT, "generation": 1, "pid": None, "start": None,
                                                  "ended_at": None})
        before = tree(self.state)
        lead_supervisor.write_record(self.state, {"boot_id": self.BOOT, "generation": 1, "pid": os.getpid(),
                                                  "start": lead_supervisor.procs.lstart_of(os.getpid()), "ended_at": None})
        code, msg = self.bind(1, "agy")
        self.assertEqual(code, 1, msg)
        self.assertIn("already has a child", msg)
        lead_supervisor.write_record(self.state, {"boot_id": self.BOOT, "generation": 1, "pid": None, "start": None,
                                                  "ended_at": None})
        self.assertEqual(tree(self.state), before, "the live session's files untouched")
        self.assertEqual(self.bind(1, "agy")[0], 0, "a reservation (no child yet) binds")

    def test_a_handover_binds_once(self):
        rid = self.starting()
        self.assertEqual(self.bind(2, "claude", rid)[0], 0)
        before = tree(self.state)
        code, msg = self.bind(2, "claude", rid)
        self.assertEqual(code, 1, msg)
        self.assertEqual(tree(self.state), before, "the emergency file and projections stay as the first bind left them")

    def test_a_hash_mismatch_moves_nothing(self):
        rid = self.starting(ready=hashlib.sha256(b"published\n").hexdigest())
        self.write(os.path.join(lead_state.archive_dir(self.state), rid, "handover.md"), "tampered\n")
        for name, text in (("lead.launch", "agent: agy\nterminal: jt-1\ngeneration: 1\n"), ("session.json", "{}"),
                           ("lead.stamp", "1 stopped\n"), ("lead-limit", "t: 1\n")):
            self.write(os.path.join(self.state, name), text)
        before = tree(self.state)
        code, msg = self.bind(2, "claude", rid)
        self.assertEqual(code, 1, msg)
        self.assertEqual(tree(self.state), before, "lead.launch, session.json and the rest untouched, no folder made")

    def test_the_owner_lock_is_free_while_lead_lock_waits(self):
        lead_state.create(self.state, owner("agy", 1))
        os.mkdir(os.path.join(self.state, "lead.lock"))  # a hook holds it
        probe = ("import sys; sys.path.insert(0, %r); from jarvis_core import lead_state\n"
                 "with lead_state.OwnerLock(%r): print('free')" % (str(LIB), self.state))
        box = {}
        import threading
        t = threading.Thread(target=lambda: box.update(res=self.bind(1, "agy")))
        t.start()
        try:
            time.sleep(0.5)
            self.assertTrue(t.is_alive(), "bind waits for lead.lock")
            p = subprocess.run([PY, "-I", "-B", "-c", probe], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
            self.assertEqual((p.returncode, p.stdout), (0, b"free\n"), p.stderr)
        finally:
            os.rmdir(os.path.join(self.state, "lead.lock"))
            t.join(20)
        self.assertEqual(box["res"][0], 0, box["res"])

    def test_old_support_folders_pruned_only_when_dead(self):
        lead_state.create(self.state, owner("agy", 9))
        root = os.path.join(self.state, "launch/lead")
        for g in range(1, 9):
            os.makedirs(os.path.join(root, "m-%d-dddddddd" % g))
        live = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (live.kill(), live.wait()))
        lead_supervisor.write_record(self.state, {"boot_id": "d" * 32, "generation": 2, "pid": live.pid,
                                                  "start": lead_supervisor.procs.lstart_of(live.pid), "ended_at": None})
        self.assertEqual(self.bind(9, "agy")[0], 0)
        left = sorted(os.listdir(root), key=lambda n: int(n.split("-")[1]))
        self.assertEqual(left, ["m-2-dddddddd", "m-6-dddddddd", "m-7-dddddddd", "m-8-dddddddd", "m-9-bbbbbbbb"],
                         "the newest four kept, and the one whose child may still run")


class HookFenceTest(Temp):
    """Real shell entry points, isolated config, fake Vision, and this test's own PID as owner."""

    def setUp(self):
        super().setUp()
        shutil.copytree(TPL / "handoffs", Path(self.root) / "handoffs", dirs_exist_ok=True)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self.jarvis = os.path.join(self.root, "handoffs/bin/jarvis")
        self.write(os.path.join(self.root, "handoffs/jarvis.conf"),
                   "JARVIS_HOST=tmux\nJARVIS_LEAD_AGENT=claude\nJARVIS_VISION=1\nJARVIS_AGY_QUOTA_REFRESH_MIN=0\n")
        self.write(os.path.join(self.root, "handoffs/OPEN.md"), "# Open\nJarvis session: %1\n")
        self.transcript = os.path.join(self.tmp, "transcript.jsonl")
        self.write(self.transcript, "")
        self.vision = os.path.join(self.tmp, "vision")
        self.write(self.vision, '#!/bin/sh\ncat >> "$JARVIS_HOME/vision"\n', 0o755)
        with open(os.path.join(self.root, "handoffs/jarvis.conf"), "a") as conf:
            conf.write("JARVIS_VISION_BIN=" + shlex.quote(self.vision) + "\n")
        self.env = {"PATH": os.environ["PATH"], "HOME": self.tmp, "JARVIS_HOME": self.jhome,
                    "CLAUDE_PROJECT_DIR": self.root, "TMUX_PANE": "%1", "JARVIS_ROLE": "lead",
                    "JARVIS_LEAD_GENERATION": "1", "JARVIS_LEAD_BOOT": SUP["boot_id"],
                    "JARVIS_LEAD_TERMINAL": "%1", "JARVIS_LEAD_LAUNCHED_AGENT": "claude",
                    "JARVIS_VISION_BIN": self.vision}
        self.doc = live_owner("claude")
        lead_supervisor.private_dir(lead_supervisor.run_dir(self.state))
        lead_state.create(self.state, self.doc)
        lead_state.write_atomic(os.path.join(lead_supervisor.run_dir(self.state), "supervisor.json"),
                                lead_state.dumps(dict(self.doc["supervisor"], socket="unused", terminal="%1")))
        self.write(os.path.join(self.state, "lead.launch"), "agent: claude\nterminal: %1\ngeneration: 1\n")
        self.payload = {"session_id": "test-session", "prompt_id": "prompt-1", "prompt": "Please fix the parser",
                        "transcript_path": self.transcript}

    def hook(self, *args, **overrides):
        env = dict(self.env, **overrides)
        result = subprocess.run([BASH, self.jarvis, "hook"] + list(args), input=json.dumps(self.payload),
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.root, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def protected(self):
        return tree(self.state), tree(self.jhome)

    def test_current_claude_and_duplicate_callbacks(self):
        self.hook("prompt")
        session = json.loads(Path(self.state, "session.json").read_text())
        self.assertEqual((session["generation"], session["session_id"]), (1, "test-session"))
        self.hook("lead", "working", "claude", "1")
        self.hook("lead", "stop", "claude", "1")
        stamp = Path(self.state, "lead.stamp").read_text()
        self.assertEqual(stamp.split()[1:], ["stop", "generation:", "1"])
        self.assertTrue(lead_cli.source_idle(make_ctx(self.root), self.doc))
        self.hook("event", "stop")
        before = self.protected()
        for args in [("prompt",), ("lead", "stop", "claude", "1"), ("event", "stop")]:
            self.hook(*args)
            self.assertEqual(self.protected(), before, args)
        first = dict(self.payload)
        self.payload.update(prompt_id="prompt-2", prompt="And add tests")
        self.hook("prompt")
        before = self.protected()
        self.payload = first
        self.hook("prompt")
        self.assertEqual(self.protected(), before, "delayed duplicate prompt does not recapture or count")
        self.hook("lead", "unknown", "claude", "1")
        self.assertFalse(lead_cli.source_idle(make_ctx(self.root), self.doc))

    def test_stale_callbacks_leave_all_files_unchanged(self):
        self.hook("prompt")
        self.write(os.path.join(self.state, "lead-limit"), "source: hook\ngeneration: 1\n")
        variants = [{"JARVIS_LEAD_GENERATION": "2"}, {"JARVIS_LEAD_BOOT": "c" * 32},
                    {"JARVIS_LEAD_LAUNCHED_AGENT": "agy"}, {"JARVIS_LEAD_TERMINAL": "%2"},
                    {"TMUX_PANE": "%2"}, {"JARVIS_ROLE": "worker"}, {"JARVIS_RUN": "worker-run"}]
        # A worker's ordinary session accounting is allowed; these checks focus on lead paths.
        for env in variants:
            for args in [("lead", "stop", "claude", "1"), ("event", "stop")]:
                before = self.protected()
                self.hook(*args, **env)
                self.assertEqual(self.protected(), before, (args, env))
            before = self.protected()
            self.hook("prompt", **env)
            self.assertEqual(self.protected(), before, env)
        before = self.protected()
        self.hook("lead", "stop", "agy", "1")
        self.assertEqual(self.protected(), before)

    def test_agy_limits_vision_and_duplicates_are_fenced(self):
        self.doc = live_owner("agy")
        lead_state.write_atomic(self.owner_file(), lead_state.dumps(self.doc))
        self.write(os.path.join(self.state, "lead.launch"), "agent: agy\nterminal: %1\ngeneration: 1\n")
        self.env["JARVIS_LEAD_LAUNCHED_AGENT"] = "agy"
        self.payload = {"conversationId": "agy-session", "invocationNum": 0, "lastUserInput": "Make it blue"}
        self.hook("lead", "working", "agy", "1")
        self.assertEqual(Path(self.jhome, "vision").read_text(), "Make it blue")
        before = self.protected()
        self.hook("lead", "working", "agy", "1")
        self.assertEqual(self.protected(), before)
        self.payload = {"error": "RESOURCE_EXHAUSTED (429)", "modelName": "gemini-4-neon-high"}
        self.hook("lead", "stop", "agy", "1")
        self.assertIn("generation: 1", Path(self.state, "lead-limit").read_text())
        rec = lead_quota.read_limit(self.state)
        self.assertEqual((rec["source"], rec["agent"], rec["generation"], rec["terminal"]), ("hook", "agy", 1, "%1"))
        self.assertTrue(lead_quota.bound_limit(rec, self.doc["active"], self.doc["terminal"]),
                        "a managed hook's limit binds to its own generation")
        before = self.protected()
        self.hook("lead", "stop", "agy", "1")
        self.assertEqual(self.protected(), before)
        self.payload = {"error": "", "terminationReason": "STOP", "conversationId": "agy-session",
                        "invocationNum": 0, "lastUserInput": "A stale message"}
        for env in [{"JARVIS_LEAD_GENERATION": "2"}, {"JARVIS_LEAD_BOOT": "c" * 32},
                    {"JARVIS_LEAD_LAUNCHED_AGENT": "claude"}, {"TMUX_PANE": "%2"}, {"JARVIS_ROLE": "worker"}]:
            for kind in ("working", "stop"):
                self.hook("lead", kind, "agy", "1", **env)
                self.assertEqual(self.protected(), before, (kind, env))
        self.hook("lead", "stop", "agy", "1")
        self.assertFalse(Path(self.state, "lead-limit").exists(), "the current clean Stop can clear its limit")

    def test_stale_owner_without_markers_uses_legacy_claude_and_agy(self):
        # Both a released supervisor and a recorded process whose identity is gone.
        unmarked = {k: v for k, v in self.env.items() if not k.startswith("JARVIS_LEAD_")}
        unmarked.pop("JARVIS_ROLE")
        for supervisor in (None, dict(self.doc["supervisor"], start="gone")):
            self.doc["supervisor"] = supervisor
            lead_state.write_atomic(self.owner_file(), lead_state.dumps(self.doc))
            self.env = dict(unmarked)
            self.hook("prompt")
            session = json.loads(Path(self.state, "session.json").read_text())
            self.assertEqual(session["session_id"], "test-session")
            self.assertNotIn("generation", session)
            before = self.protected()
            self.hook("event", "stop")
            self.assertNotEqual(self.protected(), before, "legacy completion still emits telemetry")
        # The configured agy also works over the stale Claude owner, with no launch markers.
        with open(os.path.join(self.root, "handoffs/jarvis.conf"), "a") as conf:
            conf.write("JARVIS_LEAD_AGENT=agy\n")
        self.write(os.path.join(self.state, "lead.launch"), "agent: agy\nterminal: %1\ngeneration: 1\n")
        self.payload = {"conversationId": "agy-session", "invocationNum": 0, "lastUserInput": "Legacy agy"}
        self.hook("lead", "working", "agy", "1")
        self.assertEqual(Path(self.state, "lead.stamp").read_text().split()[1:], ["working"])
        self.assertTrue(Path(self.jhome, "vision").read_text().endswith("Legacy agy"))
        self.payload = {"error": "RESOURCE_EXHAUSTED (429)"}
        self.hook("lead", "stop", "agy", "1")
        self.assertTrue(Path(self.state, "lead-limit").exists())

    def test_stale_owner_with_generation_markers_still_drops(self):
        self.hook("prompt")
        for supervisor in (None, dict(self.doc["supervisor"], start="gone")):
            self.doc["supervisor"] = supervisor
            lead_state.write_atomic(self.owner_file(), lead_state.dumps(self.doc))
            before = self.protected()
            for args in [("prompt",), ("lead", "stop", "claude", "1"), ("event", "stop")]:
                self.hook(*args)
                self.assertEqual(self.protected(), before, (supervisor, args))

    def test_unmarked_fence_uses_recorded_supervisor_and_ps_unknown_is_live(self):
        args = ["prompt", "", "", "claude", "%1"]
        with unittest.mock.patch.dict(os.environ, {}, clear=True):
            # Missing supervisor.json alone never makes a recorded live owner legacy.
            os.unlink(os.path.join(lead_supervisor.run_dir(self.state), "supervisor.json"))
            self.assertEqual(lead_cli.cmd_lead_hook(make_ctx(self.root), args), 1)
            with unittest.mock.patch.object(lead_cli.procs, "same_proc", side_effect=lead_cli.procs.Unknown("ps")):
                self.assertEqual(lead_cli.cmd_lead_hook(make_ctx(self.root), args), 1)
            with unittest.mock.patch.object(lead_cli.procs, "same_proc", return_value=False), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(lead_cli.cmd_lead_hook(make_ctx(self.root), args), 2)
                self.assertEqual(out.getvalue(), "legacy\n")

    def test_missing_state_and_python_errors_drop_managed_markers(self):
        os.unlink(self.owner_file())
        before = self.protected()
        for args in [("prompt",), ("lead", "stop", "claude", "1"), ("event", "stop")]:
            self.hook(*args)
            self.assertEqual(self.protected(), before)
        lead_state.create(self.state, self.doc)
        fakebin = os.path.join(self.tmp, "bin")
        self.write(os.path.join(fakebin, "python3"), "#!/bin/sh\nexit 2\n", 0o755)
        before = self.protected()
        for args in [("prompt",), ("lead", "stop", "claude", "1"), ("event", "stop")]:
            self.hook(*args, PATH=fakebin + os.pathsep + self.env["PATH"])
            self.assertEqual(self.protected(), before)

    def test_phases_fence_source_and_allow_starting_target(self):
        rid = lead_state.new_id()
        target = {"agent": "agy", "model": "gemini-4-neon-high", "effort": ""}
        doc = lead_state.open_request(self.doc, target, "manual", False, {}, time.time(), 120, rid=rid)
        lead_state.write_atomic(self.owner_file(), lead_state.dumps(doc))
        self.hook("prompt")  # source can prepare
        self.assertTrue(Path(self.state, "session.json").exists())
        doc = lead_state.begin_quiesce(doc, rid)
        lead_state.write_atomic(self.owner_file(), lead_state.dumps(doc))
        before = self.protected()
        for args in [("prompt",), ("lead", "stop", "claude", "1"), ("event", "stop")]:
            self.hook(*args)
            self.assertEqual(self.protected(), before)
        doc = lead_state.begin_start(doc, rid)
        lead_state.write_atomic(self.owner_file(), lead_state.dumps(doc))
        self.write(os.path.join(self.state, "lead.launch"), "agent: agy\nterminal: %1\ngeneration: 2\n")
        before = self.protected()
        self.hook("prompt")
        self.assertEqual(self.protected(), before)
        self.payload = {"conversationId": "agy-session", "invocationNum": 0, "lastUserInput": "Make it blue"}
        self.hook("lead", "working", "agy", "2", JARVIS_LEAD_GENERATION="2", JARVIS_LEAD_LAUNCHED_AGENT="agy")
        self.assertIn("working", Path(self.state, "lead.stamp").read_text())
        before = self.protected()
        self.hook("lead", "working", "agy", "2", JARVIS_LEAD_GENERATION="2", JARVIS_LEAD_LAUNCHED_AGENT="agy")
        self.assertEqual(self.protected(), before)

    def test_legacy_and_worker_events_keep_their_behavior(self):
        os.unlink(self.owner_file())
        self.env = {k: v for k, v in self.env.items() if not k.startswith("JARVIS_LEAD_")}
        self.hook("prompt")
        self.assertNotIn("generation", json.loads(Path(self.state, "session.json").read_text()))
        self.hook("lead", "stop", "claude", "1")
        self.assertFalse(Path(self.state, "lead.stamp").exists())
        self.hook("event", "stop")
        lead_state.create(self.state, self.doc)
        self.env.update(JARVIS_LEAD_GENERATION="1", JARVIS_LEAD_BOOT=SUP["boot_id"],
                        JARVIS_LEAD_TERMINAL="%1", JARVIS_LEAD_LAUNCHED_AGENT="claude")
        self.hook("event", "stop", JARVIS_ROLE="worker", JARVIS_RUN="worker-run", JARVIS_BRIEF="handoffs/briefs/worker.md")
        event = json.loads(Path(self.state, "events/worker.jsonl").read_text())
        self.assertEqual((event["kind"], event["run"]), ("stop", "worker-run"))
        # A host-created worker need not have JARVIS_ROLE; its run record still counts.
        self.write(os.path.join(self.state, "runs/%2"), "state: running\nagent: claude\nspawned: 1\n")
        before = Path(self.state, "session.json").read_bytes()
        self.hook("prompt", JARVIS_ROLE="", TMUX_PANE="%2")
        self.assertEqual(Path(self.state, "sessions/%2").read_text().strip(), "test-session")
        self.assertEqual(Path(self.state, "session.json").read_bytes(), before)


    def test_agy_working_releases_lead_lock_before_vision(self):
        self.doc = live_owner("agy")
        lead_state.write_atomic(self.owner_file(), lead_state.dumps(self.doc))
        self.write(os.path.join(self.state, "lead.launch"), "agent: agy\nterminal: %1\ngeneration: 1\n")
        self.env["JARVIS_LEAD_LAUNCHED_AGENT"] = "agy"
        # Vision can take a second: it must never run while lead.lock is held
        self.write(self.vision, '#!/bin/sh\nif [ -d %s ]; then echo held; else echo free; fi >> "$JARVIS_HOME/vision-lock"\n'
                   'cat >> "$JARVIS_HOME/vision"\n' % shlex.quote(os.path.join(self.state, "lead.lock")), 0o755)
        self.payload = {"conversationId": "agy-session", "invocationNum": 0, "lastUserInput": "Make it blue"}
        self.hook("lead", "working", "agy", "1")
        self.assertEqual(Path(self.jhome, "vision").read_text(), "Make it blue")
        self.assertEqual(Path(self.jhome, "vision-lock").read_text(), "free\n")
        self.assertEqual(Path(self.state, "lead.stamp").read_text().split()[1:], ["working", "generation:", "1"],
                         "the stamp was written under the lock before Vision")
        self.assertFalse(Path(self.state, "lead.lock").exists())

    def test_headless_lead_is_its_jl_id_from_the_supervisor_environment(self):
        jl = "jl-0123456789abcdef"
        conf = os.path.join(self.root, "handoffs/jarvis.conf")
        self.write(conf, Path(conf).read_text().replace("JARVIS_HOST=tmux", "JARVIS_HOST=headless"))
        self.doc = dict(live_owner("claude"), host="headless", terminal=jl)
        lead_state.write_atomic(self.owner_file(), lead_state.dumps(self.doc))
        lead_state.write_atomic(os.path.join(lead_supervisor.run_dir(self.state), "supervisor.json"),
                                lead_state.dumps(dict(self.doc["supervisor"], socket="unused", terminal=jl)))
        self.write(os.path.join(self.state, "lead.launch"), "agent: claude\nterminal: %s\ngeneration: 1\n" % jl)
        open_path = os.path.join(self.root, "handoffs/OPEN.md")
        self.write(open_path, "# Open\nJarvis session: %s · claude/claude-opus-5-5\n" % jl)
        del self.env["TMUX_PANE"]
        self.env["JARVIS_LEAD_TERMINAL"] = jl
        before = self.protected()
        for env in [{"JARVIS_LEAD_TERMINAL": "jl-fedcba9876543210"}, {"JARVIS_LEAD_TERMINAL": "external"},
                    {"JARVIS_LEAD_BOOT": "c" * 32}]:
            for args in [("prompt",), ("lead", "stop", "claude", "1"), ("event", "stop")]:
                self.hook(*args, **env)
                self.assertEqual(self.protected(), before, (args, env))
        self.hook("prompt")
        session = json.loads(Path(self.state, "session.json").read_text())
        self.assertEqual((session["terminal"], session["generation"]), (jl, 1))
        self.hook("lead", "stop", "claude", "1")
        self.assertEqual(Path(self.state, "lead.stamp").read_text().split()[1:], ["stop", "generation:", "1"])
        self.hook("event", "stop")
        self.assertIn("callback-event", Path(self.state, "lead.state").read_text(), "the early event branch bound it by its jl id")

        def start(**over):
            env = dict(self.env, JARVIS_LEAD_LAUNCHED_AGENT="claude", JARVIS_LEAD_AGENT="claude", **over)
            return subprocess.run([BASH, self.jarvis, "start"], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=self.root, env=env, timeout=120)
        self.write(open_path, "# Open\nJarvis session: external · claude/default\n")
        r = start(JARVIS_LEAD_TERMINAL="jl-fedcba9876543210")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("can't claim it", r.stderr)
        r = start()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(Path(open_path).read_text().splitlines()[1], "Jarvis session: %s · claude/claude-opus-5-5" % jl)


# ---------------------------------------------------------------- the managed lead's terminal on each host

FAKE_HOST = r"""#!/bin/sh
n=${0##*/}
printf '%s\n' "$n $*" >> "$FAKE_HOST_LOG"
case "$n $1 $2" in
  "superset terminals read") echo '{"text":"worker screen"}' ;;
  "superset terminals send") echo '{"terminalId":"x","submitted":true}' ;;
  "superset terminals list") echo '{"sessions":[]}' ;;
  "ultron term get") echo '{"transport":"pty"}' ;;
  "ultron term read") echo '{"screen":"worker screen"}' ;;
  "ultron term list") echo '[]' ;;
  "rex capture -b"|"tmux capture-pane -p") echo "worker screen" ;;
esac
exit 0
"""
HOSTS = {  # host: (its environment in the terminals the tests run in, the lead's id, a worker's id)
    "rex": ({"REX_BLOCK": "block:0198aa-lead", "REX_SERVER": "unix:///nonexistent"}, "0198aa-lead", "0198aa-work"),
    "superset": ({"SUPERSET_WORKSPACE_ID": "ws", "SUPERSET_TERMINAL_ID": "lead-t"}, "lead-t", "work-t"),
    "tmux": ({"TMUX": "/nonexistent/tmux,1,0", "TMUX_PANE": "%1"}, "%1", "%7"),
    "ultron": ({"ULTRON_SESSION_ID": "u-lead"}, "u-lead", "u-work"),
}
CREATE_CLOSE = re.compile(r"\b(create|close|clear|new|new-window|kill-pane|kill-window|respawn-pane|split-window|split)\b")


class LeadHostTest(SupTemp):
    """lib/hosts.sh's overlay through the real bin/jarvis: the managed lead's terminal is read
    and typed into over its supervisor's socket, never through the host, whose fake binaries
    (rex, superset, tmux, ultron) log every call; a worker's terminal still goes to the host; a
    handover makes no host call and keeps every id. On headless the lead's jl-… id never
    reaches the headless worker ops. The supervisors are real (fake CLI, fake prepare)."""

    def setUp(self):
        super().setUp()
        shutil.copytree(TPL / "handoffs", Path(self.root) / "handoffs", dirs_exist_ok=True)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self.jarvis = os.path.join(self.root, "handoffs/bin/jarvis")
        self.bin = os.path.join(self.tmp, "hostbin")
        for n in ("rex", "superset", "tmux", "ultron"):
            self.write(os.path.join(self.bin, n), FAKE_HOST, 0o755)
        self.hlog = os.path.join(self.tmp, "host.log")

    def conf(self, host):
        self.write(os.path.join(self.root, "handoffs/jarvis.conf"),
                   "JARVIS_HOST=%s\nJARVIS_LEAD_AGENT=agy\nJARVIS_AGY_QUOTA_REFRESH_MIN=0\n" % host)

    def jv(self, *args, **env):
        e = {"PATH": self.bin + ":" + os.environ["PATH"], "HOME": self.tmp, "JARVIS_HOME": self.sjhome, "LC_ALL": "C",
             "FAKE_HOST_LOG": self.hlog, "JARVIS_SEND_CHECK_SEC": "0", "JARVIS_MODELS_REFRESH_H": "0"}
        e.update(env)
        return subprocess.run([BASH, self.jarvis] + list(args), cwd=self.root, env=e, text=True,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)

    def host_log(self):
        try:
            with open(self.hlog) as f:
                return f.read()
        except OSError:
            return ""

    def open_text(self, lead, worker, who="agy/gemini-4-neon-high"):
        return ("# Open\nJarvis session: %s · %s\n## Running workers\n"
                "- 2026-12-10 · w1 · codex/gpt · term %s · handoffs/briefs/x.md\n" % (lead, who, worker))

    def to_claude(self):
        rid = self.request()
        self.assertTrue(self.rpc("prepare", request_id=rid, text="prepare the handover", idle=True)["sent"])
        lead_state.update(self.state, lambda d: lead_state.mark_ready(d, rid, 1, "a" * 64, "b" * 64, time.time()))
        self.assertTrue(self.rpc("handover", request_id=rid)["ok"])
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2 accepted")

    def host_case(self, host):
        env, lead, worker = HOSTS[host]
        self.conf(host)
        self.write(self.open, self.open_text(lead, worker))
        self.behave(gen2="accept")
        self.start_sup(terminal=lead, host=host)
        self.wait_state(lambda d: d["phase"] == "active", "active")
        until(lambda: "ready gen 1" in self.rpc("read")["text"], what="the screen tail")

        r = self.jv("read", lead, "20", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ready gen 1", r.stdout)
        r = self.jv("send", lead, "hello there", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        until(lambda: "hello there" in (self.fake("in", 1) or ""), what="a send over the socket")
        r = self.jv("send", lead, "--keys", "y,enter", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        until(lambda: "\ny\n" in (self.fake("in", 1) or ""), what="keys over the socket")
        r = self.jv("send", lead, "--keys", "ctrl+c", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        until(lambda: "INT" in (self.fake("sig", 1) or ""), what="ctrl+c as its byte")
        self.assertEqual(self.jv("send", lead, "--keys", "nokey", **env).returncode, 2, "an unknown key sends nothing")
        r = self.jv("_bridge", "host", "clear", lead, **env)  # the watcher's clear, whatever the host's own clear does
        self.assertEqual(r.returncode, 0, r.stderr)
        until(lambda: "/clear" in (self.fake("in", 1) or ""), what="the clear typed by the supervisor")
        r = self.jv("read", worker, "5", **env)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "worker screen"), r.stderr)
        self.assertIn(worker, self.host_log(), "a worker's terminal still goes to the host")

        self.to_claude()
        # the watcher's path and jarvis send both keep the overlay's exit code, and say why
        r = self.jv("_bridge", "host", "send", lead, "stale words", JARVIS_LEAD_EXPECT_GENERATION="1", **env)
        self.assertEqual(r.returncode, lead_cli.HOST_MOVED, r.stderr)
        r = self.jv("send", lead, "stale words", JARVIS_LEAD_EXPECT_GENERATION="1", **env)
        self.assertEqual(r.returncode, lead_cli.HOST_MOVED, r.stderr)
        self.assertIn("[generation]", r.stderr)
        self.assertIn("moved to a new generation", r.stderr)
        r = self.jv("send", lead, "fresh words", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        until(lambda: "fresh words" in (self.fake("in", 2) or ""), what="a send to generation 2")
        time.sleep(0.3)
        self.assertNotIn("stale words", (self.fake("in", 1) or "") + (self.fake("in", 2) or ""), "never into another generation")
        r = self.jv("read", lead, "20", **env)
        self.assertIn("ready gen 2", r.stdout)
        r = self.jv("_bridge", "host", "close", lead, **env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("managed lead's terminal", r.stderr)

        log = self.host_log()
        self.assertNotIn(lead, log, "the lead's terminal never reached the host")
        self.assertIsNone(CREATE_CLOSE.search(log), "no host create, close or clear: %s" % log)
        with open(self.open) as f:
            self.assertEqual(f.read(), self.open_text(lead, worker, "claude/claude-opus-5-5"), "the lead's and the worker's ids kept")
        self.only_cli(2)

    def test_rex(self):
        self.host_case("rex")

    def test_superset(self):
        self.host_case("superset")

    def test_tmux(self):
        self.host_case("tmux")

    def test_ultron(self):
        self.host_case("ultron")

    def test_a_stale_owner_leaves_its_terminal_to_the_host(self):
        env, lead, worker = HOSTS["tmux"]
        self.conf("tmux")
        self.write(self.open, self.open_text(lead, worker))
        p = self.start_sup(terminal=lead, host="tmux")
        self.wait_state(lambda d: d["phase"] == "active", "active")
        self.assertEqual(self.jv("_bridge", "host", "read", lead, "5", **env).returncode, 0)
        self.assertNotIn(lead, self.host_log())
        self.assertTrue(self.rpc("stop")["ok"])
        self.wait_exit(p)
        self.assertEqual(lead_state.load(self.state)["supervisor"], None, "active, its supervisor gone: stale")
        r = self.jv("read", lead, "5", **env)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "worker screen"), r.stderr)
        self.assertIn("capture-pane -p -J -t %s " % lead, self.host_log(), "a legacy lead's terminal again: the host's")

    def test_headless_jl_never_reaches_the_headless_worker_ops(self):
        jl, hl = "jl-0123456789abcdef", "hl-0123456789abcdef"
        self.conf("headless")
        self.write(os.path.join(self.root, "handoffs/bin/hosts/headless.sh"),
                   'headless_read() { echo "HEADLESS read $*" >> "$FAKE_HOST_LOG"; echo "worker log"; }\n'
                   'headless_send() { echo "HEADLESS send $*" >> "$FAKE_HOST_LOG"; }\n'
                   'headless_close() { echo "HEADLESS close $*" >> "$FAKE_HOST_LOG"; }\n')
        self.write(os.path.join(self.state, "runs", hl), "run: %s\nhost: headless\nstate: running\n" % hl)
        for args, rc in [(("read", jl, "5"), lead_cli.HOST_GONE), (("send", jl, "hi"), lead_cli.HOST_GONE),
                         (("_bridge", "host", "send", jl, "hi"), lead_cli.HOST_GONE),
                         (("_bridge", "host", "send", jl, "--keys", "esc"), lead_cli.HOST_GONE),
                         (("_bridge", "host", "clear", jl), lead_cli.HOST_GONE), (("_bridge", "host", "close", jl), 1)]:
            r = self.jv(*args)
            self.assertEqual(r.returncode, rc, (args, r.stderr))
        self.assertEqual(self.host_log(), "", "no managed lead: a jl id is refused, never a headless run")
        bad = subprocess.run([PY, "-I", "-B", str(MAIN), "lead-supervisor", "run", "--terminal", "external", "--agent", "agy",
                              "--model", "m", "--", PY, self.prep, self.d], env=self.env("headless"), cwd=self.root,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
        self.assertEqual(bad.returncode, 2, bad.stderr)
        self.assertIn("jl-<16 hex>", bad.stderr)
        self.write(self.open, self.open_text(jl, hl))
        self.start_sup(terminal=jl, host="headless")
        self.wait_state(lambda d: d["phase"] == "active", "active")
        until(lambda: "ready gen 1" in self.rpc("read")["text"], what="the screen tail")
        r = self.jv("read", jl, "20")
        self.assertIn("ready gen 1", r.stdout, r.stderr)
        self.assertEqual(self.jv("send", jl, "hello headless").returncode, 0)
        until(lambda: "hello headless" in (self.fake("in", 1) or ""), what="a send over the socket")
        self.assertEqual(self.jv("read", hl, "5").stdout.strip(), "worker log")
        self.assertEqual(self.jv("_bridge", "host", "read", "jl-fedcba9876543210", "5").returncode, lead_cli.HOST_GONE,
                         "another jl id: refused")
        r = self.jv("status")
        self.assertIn("a managed lead with no terminal (%s)" % jl, r.stdout, r.stderr)
        log = self.host_log()
        self.assertEqual(log, "HEADLESS read %s 5\n" % hl, "only the worker's run went to headless")

    def test_detach_registers_in_a_session_of_its_own(self):
        jl = "jl-00000000000000aa"
        argv = [PY, "-I", "-B", str(MAIN), "lead-supervisor", "run", "--detach", "--terminal", jl, "--agent", "agy",
                "--model", "gemini-4-neon-high", "--step-sec", "0.5", "--", PY, "-I", "-B", self.prep, self.d]
        r = subprocess.run(argv, env=self.env("headless"), cwd=self.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, timeout=120)
        m = re.search(r"pid ([0-9]+), terminal (\S+), log (.+)", r.stdout)
        self.assertTrue(r.returncode == 0 and m, r.stdout + r.stderr)
        pid, log = int(m.group(1)), m.group(3)
        self.own(pid)
        self.assertEqual(m.group(2), jl)
        info = lead_supervisor.read_info(self.state)
        self.assertEqual((info["pid"], info["terminal"]), (pid, jl), "registered before the command returned")
        self.assertEqual(log, os.path.join(self.state, "launch/lead", info["boot_id"], "supervisor.log"))
        self.assertEqual(os.getsid(pid), pid, "a new OS session")
        self.assertNotEqual(os.getsid(pid), os.getsid(0))
        if shutil.which("lsof"):
            out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "0", "-Fn"], stdout=subprocess.PIPE, text=True).stdout
            self.assertIn("n/dev/null", out, "no input")
        until(lambda: self.pid_of(1), what="generation 1")
        until(lambda: "ready gen 1" in Path(log).read_text(errors="replace"), what="the lead's screen in its log")
        self.assertEqual([n for n in os.listdir(os.path.join(self.state, "launch/lead")) if n.startswith("detach.")], [])
        self.assertEqual(lead_state.load(self.state)["terminal"], jl)
        os.truncate(log, 0)  # as _bound does once it is too long
        self.rpc("send", text="SAY after the cut", enter=True)
        until(lambda: "after the cut" in Path(log).read_text(errors="replace"), what="the log going on")
        self.assertNotIn("\0", Path(log).read_text(errors="replace"), "from its new end, not after a hole")
        again = subprocess.run(argv, env=self.env("headless"), cwd=self.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, timeout=120)
        self.assertNotEqual(again.returncode, 0, again.stdout)
        self.assertNotIn("runs detached", again.stdout)
        self.assertEqual([n for n in os.listdir(os.path.join(self.state, "launch/lead")) if n.startswith("detach.")], [],
                         "a supervisor that never registered leaves no log behind")
        self.assertTrue(alive(pid), "the first one untouched")
        self.assertTrue(self.rpc("stop")["ok"])
        until(lambda: not lead_supervisor.procs.lstart_of(pid), what="the detached supervisor's exit")
        self.assertIsNone(lead_state.load(self.state)["supervisor"])
        self.assertEqual(subprocess.run(argv[:5] + ["run", "--detach", "--terminal", jl, "--agent", "agy", "--model", "m", "--", "x"],
                                        env=self.env("tmux"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, cwd=self.root, timeout=30).returncode, 2, "--detach: headless only")

    def test_custom_host_without_lead_supervised_gets_a_diagnostic(self):
        self.conf("mine")
        self.write(os.path.join(self.root, "handoffs/bin/hosts/mine.sh"),
                   'mine_self() { echo m-1; }\nmine_list() { echo m-1; }\nmine_read() { :; }\nmine_send() { :; }\n')
        r = self.jv("lead")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("doesn't declare lead-supervised", r.stderr)
        self.assertFalse(os.path.exists(self.owner_file()))
        self.assertIsNone(lead_supervisor.read_info(self.state), "nothing started")


class RecBridge:
    """The watcher's bridge, recorded: each call with the generation it was pinned to
    (JARVIS_LEAD_EXPECT_GENERATION in its environment). Sends pass; on_send runs first."""

    def __init__(self, band="green"):
        self.env, self.calls, self.band, self.on_send = {}, [], band, None

    def _log(self, *call):
        self.calls.append(call + (self.env.get(watch.EXPECT),))

    def run(self, op, *args, timeout=None):
        self._log(op, *args)
        if op == "band":
            return 0, "%s\tfake\n" % self.band, ""
        if op == "watch-patterns":
            return 0, "limit reached\0do you trust\0" "15\0" "0\0", ""
        if op == "lead-wake" and self.on_send:
            self.on_send()
        return 0, "", ""

    def host(self, op, *args, timeout=None):
        self._log("host", op, *args)
        if op == "send" and self.on_send:
            self.on_send()
        return 0, "", ""

    def typed(self):
        """Every call that types into or clears the lead: (op, its text or events, pin)."""
        out = []
        for c in self.calls:
            if c[0] == "lead-wake":
                out.append(("lead-wake", c[2], c[-1]))
            elif c[0] == "host" and c[1] in ("send", "clear"):
                out.append((c[1], c[3] if c[1] == "send" else "", c[-1]))
        return out


class WatchTemp(SupTemp):
    """A throwaway checkout with the real bin/jarvis on a fake tmux, and the watcher's tick run
    in-process: through the real bridge to the real supervisor (its fake CLI records what it
    is typed), or through RecBridge. Events are handoffs; machine load stays out."""

    LEAD = "%1"

    def setUp(self):
        super().setUp()
        shutil.copytree(TPL / "handoffs", Path(self.root) / "handoffs", dirs_exist_ok=True)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self.jarvis = os.path.join(self.root, "handoffs/bin/jarvis")
        self.bin = os.path.join(self.tmp, "hostbin")
        self.write(os.path.join(self.bin, "tmux"), FAKE_HOST, 0o755)
        self.hlog = os.path.join(self.tmp, "host.log")
        self.write(os.path.join(self.root, "handoffs/jarvis.conf"),
                   "JARVIS_HOST=tmux\nJARVIS_LEAD_AGENT=agy\nJARVIS_AGY_QUOTA_REFRESH_MIN=0\nJARVIS_WAKE_VERIFY_SEC=0\n")
        self.write(self.open, "# Open\nJarvis session: %s · agy/gemini-4-neon-high\n## Running workers\n" % self.LEAD)
        self.cfg = {"JARVIS_FASTPATH": "", "JARVIS_STALL_MIN": "15", "JARVIS_BUSY_STALL_MIN": "45", "JARVIS_BATCH_SEC": "0",
                    "JARVIS_IDLE_MIN": "55", "JARVIS_WAKE_VERIFY_SEC": "0", "JARVIS_WATCH_SEC": "60", "JARVIS_STOP_GRACE": "0",
                    "JARVIS_REAP": "1", "JARVIS_LEAD_AGENT": "agy", "JARVIS_LEAD_MODEL": "gemini-4-neon-high",
                    # the watcher's agy quota refresh off, and no agy to find: never the host's
                    "JARVIS_AGY_QUOTA_REFRESH_MIN": "0", "JARVIS_AGY_BIN": "/nonexistent/agy"}
        self.n = 0

    def wctx(self):
        return context.Context(self.root, self.root, "handoffs/OPEN.md", "tmux", "lead", "", self.sjhome,
                               os.path.join(self.tmp, "cc"), BASH, self.jarvis, self.root,
                               os.path.join(self.root, "handoffs/bin/lib"), [], context.Config(self.cfg))

    def real_bridge(self, ctx):
        return bridge.Bridge(ctx, env={"PATH": self.bin + ":" + os.environ["PATH"], "HOME": self.tmp, "LC_ALL": "C",
                                       "JARVIS_HOME": self.sjhome, "FAKE_HOST_LOG": self.hlog, "TMUX": "/nonexistent/tmux,1,0",
                                       "TMUX_PANE": self.LEAD, "JARVIS_CORE_ENVKEYS": "JARVIS_HOME"})

    def tick(self, br=None, pr=None, ho=None):
        ctx = self.wctx()
        br = br or self.real_bridge(ctx)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), \
                unittest.mock.patch.object(watch.machine, "watch_events", lambda *a, **k: []):
            self.assertEqual(watch.watch_tick(ctx, br, watch.Patterns.load(br), pr=pr, ho=ho), 0)
        return out.getvalue()

    def handoff(self, name=None):
        self.n += 1
        name = name or "2026-12-10-00%02d-h%d.md" % (self.n, self.n)
        self.write(os.path.join(self.root, "handoffs", name), "# h\nstatus: blocked\nbrief: handoffs/briefs/x.md\n")
        return name

    def jload(self, path):
        with open(path) as f:
            return json.load(f)

    def text(self, path):
        with open(path) as f:
            return f.read()

    def pend(self, key="events"):
        return watch.pending_get(self.state, key)

    def pending_bytes(self):
        try:
            with open(watch.pending_path(self.state), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def log(self):
        try:
            with open(os.path.join(self.state, "watch.log")) as f:
                return f.read()
        except OSError:
            return ""

    def typed_into(self, gen):
        return self.fake("in", gen) or ""

    def run_sup(self):
        self.start_sup(terminal=self.LEAD, host="tmux")
        self.wait_state(lambda d: d["phase"] == "active", "active")
        until(lambda: "ready gen 1" in self.rpc("read")["text"], what="the screen tail")

    def hand_over(self, rid):
        """rid, opened already, through preparation to generation 2 (claude) accepting."""
        self.assertTrue(self.rpc("prepare", request_id=rid, text="prepare the handover", idle=True)["sent"])
        lead_state.update(self.state, lambda d: lead_state.mark_ready(d, rid, 1, "a" * 64, "b" * 64, time.time()))
        self.assertTrue(self.rpc("handover", request_id=rid)["ok"])
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2 accepted")

    def archive(self, rid, name):
        d = os.path.join(lead_state.archive_dir(self.state), rid)
        return [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.startswith(name)] if os.path.isdir(d) else []

    def own_sup(self):
        return {"pid": os.getpid(), "start": procs.lstart_of(os.getpid()), "boot_id": "c" * 32}

    def owner(self, agent="agy", gen=1, sup=None):
        """lead-owner.json with no supervisor process: this test's own PID stands in for a live one."""
        model = "gemini-4-neon-high" if agent == "agy" else "claude-opus-5-5"
        doc = lead_state.initial(self.root, self.open, "tmux", self.LEAD, sup or self.own_sup(),
                                 lead_state.owner_tuple(agent, model, "", gen))
        lead_state.create(self.state, doc)


class WatchFenceTest(WatchTemp):
    """watch.py's deliveries to a managed lead (2C-1): held while a handover is in flight, pinned
    to the generation each tick read, the pending batch untouched by a failed or stale send,
    old clear markers archived, and a wake that may have reached the outgoing lead noted."""

    def test_events_during_a_handover_reach_the_new_lead_after_accept(self):
        self.behave(gen2="accept")
        self.run_sup()
        first = self.handoff()
        self.tick()
        until(lambda: first in self.typed_into(1), what="a wake to generation 1")
        self.assertIsNone(self.pending_bytes())
        sent = self.jload(os.path.join(self.state, "lead-run", watch.SEND))
        self.assertEqual((sent["generation"], sent["outcome"]), (1, "sent"))

        rid = self.request()
        a = self.handoff()
        self.tick()
        tok = watch.pending_token(self.state)
        self.assertIn(a, self.pend())
        b = self.handoff()
        self.tick()
        self.assertIn(b, self.pend(), "worker events keep collecting while held")
        tok = watch.pending_token(self.state)
        self.tick()
        self.assertEqual(watch.pending_token(self.state), tok, "the hold alone never changes the token")
        self.assertEqual(self.log().count("\tlead-hold\t"), 1, "logged once per request and phase")
        r = subprocess.run([BASH, self.jarvis, "status"], cwd=self.root, text=True, stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=60, env={"PATH": self.bin + ":" + os.environ["PATH"], "HOME": self.tmp, "LC_ALL": "C",
                                            "JARVIS_HOME": self.sjhome, "FAKE_HOST_LOG": self.hlog, "TMUX": "/nonexistent/tmux,1,0",
                                            "TMUX_PANE": self.LEAD, "JARVIS_MODELS_REFRESH_H": "0"})
        self.assertIn("held: phase preparing — they go to the lead once the handover ends", r.stdout, r.stdout + r.stderr)
        self.assertTrue(self.archive(rid, watch.SEND), "the wake just before the request: archived for the successor")
        self.assertEqual(self.jload(self.archive(rid, watch.SEND)[0])["generation"], 1)

        self.hand_over(rid)
        self.assertEqual(watch.pending_token(self.state), tok, "--accept acknowledged nothing")
        self.tick()
        until(lambda: b in self.typed_into(2), what="the held batch at generation 2")
        got = self.typed_into(2)
        self.assertIn(a, got)
        self.assertIn("may have reached it", got, "the successor is told about the outgoing lead's last wake")
        self.assertNotIn(a, self.typed_into(1), "nothing held went to the outgoing lead")
        self.assertIsNone(self.pending_bytes())
        self.assertEqual(self.jload(self.archive(rid, watch.SEND)[0])["told_generation"], 2)
        c = self.handoff()
        self.tick()
        until(lambda: c in self.typed_into(2), what="the next wake")
        self.assertEqual(self.typed_into(2).count("may have reached it"), 1, "told once")

    def test_a_transition_ended_before_the_stop_resumes_the_source(self):
        self.run_sup()
        rid = self.request()
        a = self.handoff()
        self.tick()
        self.assertNotIn(a, self.typed_into(1))
        self.assertTrue(self.rpc("cancel", request_id=rid)["ok"])
        self.wait_state(lambda d: d["phase"] == "active" and d["request"] is None, "the source active again")
        self.tick()
        until(lambda: a in self.typed_into(1), what="the batch at the source")
        self.assertIsNone(self.pending_bytes())

    def test_a_send_refused_just_before_the_write_leaves_pending_unchanged(self):
        self.behave(gen2="accept")
        self.run_sup()
        ctx = self.wctx()
        br = self.real_bridge(ctx)

        def tick_then(change):
            """A tick that read generation 1, with change made before its send."""
            t = watch.Tick(ctx, br, watch.Patterns.load(br), watch.Settings(ctx))
            self.assertEqual(t.read_lead().generation, 1)
            name = self.handoff()
            t.event("handoff handoffs/%s (blocked)" % name, "handoff")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                watch._settle(t, t.events, t.kinds, send=False)
                before = self.pending_bytes()
                change()
                self.assertTrue(watch._settle(t, "", ""), "a delivery was tried")
            self.assertEqual(self.pending_bytes(), before, "the refused send left watch.pending exactly as it was")
            return name, out.getvalue()

        rid = None

        def open_request():
            nonlocal rid
            rid = self.request()
        a, out = tick_then(open_request)  # preparing: the supervisor holds input (75)
        self.assertIn("input is held", out)
        self.assertNotIn(a, self.typed_into(1))
        self.assertTrue(self.rpc("cancel", request_id=rid)["ok"])
        self.wait_state(lambda d: d["phase"] == "active", "active")

        b, out = tick_then(lambda: self.hand_over(self.request()))  # moved on to generation 2 (76)
        self.assertIn("moved to a new generation", out)
        time.sleep(0.3)
        self.assertNotIn(b, self.typed_into(1) + (self.typed_into(2)))
        self.tick()  # the next tick reads generation 2
        until(lambda: b in self.typed_into(2), what="the batch at generation 2")
        self.assertIn(a, self.typed_into(2))

    def test_clear_markers_of_another_generation_are_archived_not_replayed(self):
        self.behave(gen2="accept")
        self.run_sup()
        # agy (generation 1): a prompt owed after a clear recorded for no generation
        self.write(os.path.join(self.state, "lead.state"), "prompt: pending\n")
        a = self.handoff()
        self.tick()
        until(lambda: a in self.typed_into(1), what="the plain wake")
        self.assertNotIn("Fresh session", self.typed_into(1), "the old prompt is never typed")
        self.assertNotIn("prompt: pending", self.text(os.path.join(self.state, "lead.state")))
        self.assertTrue([n for n in os.listdir(os.path.join(self.state, "lead-run")) if n.startswith("stale-clear.")])
        # the same generation's owed prompt is sent as before
        self.write(os.path.join(self.state, "lead.state"), "prompt: pending\nprompt_generation: 1\n")
        b = self.handoff()
        self.tick()
        until(lambda: "Fresh session" in self.typed_into(1), what="the owed prompt")
        self.assertIn(b, self.typed_into(1))

        rid = self.request()
        self.hand_over(rid)
        marker = os.path.join(self.state, "claude-clear-pending")
        self.write(marker, "70\n")
        self.write(marker + ".generation", "1\n")  # the clear went to generation 1
        c = self.handoff()
        self.tick()
        until(lambda: c in self.typed_into(2), what="a wake at generation 2")
        self.assertNotIn("Fresh session", self.typed_into(2))
        self.assertFalse(os.path.exists(marker))
        arch = self.archive(rid, "stale-clear.")
        self.assertEqual(len(arch), 1)
        self.assertEqual(self.jload(arch[0])["generation"], "1")
        self.write(marker, "70\n")
        self.write(marker + ".generation", "2\n")
        d = self.handoff()
        self.tick()
        until(lambda: "Fresh session: Jarvis was idle 70 min" in self.typed_into(2), what="this generation's owed prompt")
        self.assertIn(d, self.typed_into(2))
        self.assertFalse(os.path.exists(marker))

    def test_no_clear_before_preparation(self):
        self.behave(gen2="accept")
        self.run_sup()
        self.hand_over(self.request())
        tp = os.path.join(self.root, "t.jsonl")
        self.write(tp, "{}\n")
        old = time.time() - 3 * 3600
        os.utime(tp, (old, old))
        self.write(os.path.join(self.state, "session.json"), json.dumps({"transcript_path": tp}))
        rid = self.request(target={"agent": "agy", "model": "gemini-4-neon-high", "effort": ""})
        a = self.handoff()
        self.tick()
        time.sleep(0.5)
        self.assertNotIn("/clear", self.typed_into(2), "an idle lead preparing a handover is never cleared")
        self.assertNotIn(a, self.typed_into(2))
        self.assertFalse(os.path.exists(os.path.join(self.state, "claude-clear-pending")))
        self.assertTrue(self.rpc("cancel", request_id=rid)["ok"])

    def test_an_unknown_send_is_recorded_and_jarvis_send_says_so(self):
        self.run_sup()
        info_path = os.path.join(self.state, "lead-run", lead_supervisor.INFO)
        with open(info_path) as f:
            info = f.read()
        mute = os.path.join(self.sjhome, "mute.sock")
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(mute)
        srv.listen(8)
        srv.settimeout(0.2)
        stop = []

        def serve():  # takes each request and never answers
            while not stop:
                try:
                    c, _ = srv.accept()
                except OSError:
                    continue
                with contextlib.suppress(OSError):
                    c.settimeout(2)
                    c.recv(65536)
                c.close()
        th = threading.Thread(target=serve, daemon=True)
        th.start()
        try:
            lead_state.write_atomic(info_path, json.dumps(dict(json.loads(info), socket=mute)).encode())
            r = subprocess.run([BASH, self.jarvis, "send", self.LEAD, "hello"], cwd=self.root, text=True, stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=60,
                               env={"PATH": self.bin + ":" + os.environ["PATH"], "HOME": self.tmp, "JARVIS_HOME": self.sjhome,
                                    "LC_ALL": "C", "FAKE_HOST_LOG": self.hlog, "TMUX": "/nonexistent/tmux,1,0", "TMUX_PANE": self.LEAD,
                                    "JARVIS_SEND_CHECK_SEC": "0"})
            self.assertEqual(r.returncode, lead_cli.HOST_UNKNOWN, r.stderr)
            self.assertIn("is unknown", r.stderr)
            self.assertNotIn("nothing was sent", r.stderr)
            a = self.handoff()
            out = self.tick()
            self.assertIn("whether it arrived is unknown", out)
            self.assertIn(a, self.pend(), "the batch stays")
            sent = self.jload(os.path.join(self.state, "lead-run", watch.SEND))
            self.assertEqual((sent["generation"], sent["outcome"]), (1, "unknown"))
            self.assertIn("\twake-unknown\t", self.log())
        finally:
            lead_state.write_atomic(info_path, info.encode())
            stop.append(1)
            th.join(5)
            srv.close()
        self.tick()
        until(lambda: a in self.typed_into(1), what="the batch again")
        self.assertIn("may already have arrived", self.typed_into(1), "marked as a possible repeat, never as unsent")
        self.assertIsNone(self.pending_bytes())


class WatchHoldTest(WatchTemp):
    """The hold and the pin through RecBridge, the owner state written directly (this test's
    own PID stands in for a live supervisor): every held phase holds both the plain and the
    PR batch with the token unchanged; PR rules after accept; legacy leads unchanged."""

    PR = {"JARVIS_PR_POLL_MIN": "1", "JARVIS_PR_REPO": "github.com/o/r", "JARVIS_GH_BIN": "/nonexistent/gh",
          "JARVIS_PR_WARM_SEC": "0", "JARVIS_PR_COLD_SEC": "0"}

    def outbox(self, *nums, rev="0123456789abcdef", seq=0):
        st = pr_watch.load_state(self.state) or pr_watch.new_state("github.com/o/r")
        now = int(time.time())
        for i, n in enumerate(nums):
            st["outbox"].append({"id": hashlib.sha256(("%d %s" % (n, rev)).encode()).hexdigest(), "seq": seq + i + 1,
                                 "repo": "github.com/o/r", "number": n, "kind": "pr-opened", "object_id": n, "revision": rev,
                                 "first_at": now - 60, "last_at": now - 60, "head_sha": "c" * 40, "count": 1})
        pr_watch.save_state(self.state, st)

    def pr(self):
        state = self.state

        class Idle:  # polling on, no slice due: the saved state drains as it is
            sync, enabled = False, True

            def collect(self, queued):
                return pr_watch.load_state(state)

            def submit(self):
                pass
        return Idle()

    def phase(self, phase, agent="agy"):
        """lead-owner.json in phase, its source agent generation 1."""
        self.owner(agent)
        tgt = {"agent": "agy", "model": "gemini-4-neon-high", "effort": ""} if agent == "claude" else target_claude()
        rid = lead_state.new_id()
        lead_state.update(self.state, lambda d: lead_state.open_request(d, tgt, "zero" if phase != "preparing" else "low-7d",
                                                                        phase != "preparing", {}, time.time(), 120, rid=rid))
        if phase in ("starting", "failed"):
            lead_state.update(self.state, lambda d: lead_state.begin_start(d, rid))
        if phase == "failed":
            lead_state.update(self.state, lambda d: lead_state.fail(d, rid, "launch failed"))
        self.assertEqual(lead_state.load(self.state)["phase"], phase)
        return rid

    def accept(self, rid, gen=2):
        lead_state.update(self.state, lambda d: lead_state.mark_launch_attempted(d, rid))
        lead_state.update(self.state, lambda d: lead_state.accept(d, rid, gen, None, time.time())[0])

    def test_every_held_phase_holds_both_paths(self):
        self.cfg.update(self.PR)
        for agent in ("agy", "claude"):
            for phase in ("preparing", "quiescing", "starting", "failed"):
                with self.subTest(agent=agent, phase=phase):
                    shutil.rmtree(self.state, ignore_errors=True)
                    os.makedirs(self.state)
                    self.cfg["JARVIS_LEAD_AGENT"] = agent
                    if agent == "claude":  # idle three hours: a clear would be due
                        tp = os.path.join(self.root, "t.jsonl")
                        self.write(tp, "{}\n")
                        os.utime(tp, (time.time() - 3 * 3600,) * 2)
                        self.write(os.path.join(self.state, "session.json"), json.dumps({"transcript_path": tp}))
                    self.phase(phase, agent)
                    br = RecBridge()
                    self.handoff()
                    self.tick(br)  # the plain batch
                    tok = watch.pending_token(self.state)
                    self.tick(br)
                    self.assertEqual(watch.pending_token(self.state), tok)
                    self.outbox(1)
                    self.tick(br, self.pr())  # the PR alert joins: collection goes on
                    self.assertIn("pr-opened", self.pend("kinds"))
                    tok = watch.pending_token(self.state)
                    meta = watch_pending.read(self.state).meta
                    self.tick(br, self.pr())
                    self.assertEqual(watch.pending_token(self.state), tok, "the token unchanged by the hold")
                    self.assertEqual(watch_pending.read(self.state).meta, meta, "nor the PR rules' hold and due time")
                    self.assertEqual(br.typed(), [], "nothing typed, nothing cleared")
                    self.assertEqual(self.log().count("\tlead-hold\t"), 1)

    def test_prs_after_accept_keep_their_rules(self):
        self.cfg.update(self.PR)
        rid = self.phase("starting")
        br = RecBridge(band="red")
        self.outbox(1)
        self.tick(br, self.pr())
        tok = watch.pending_token(self.state)
        a = self.handoff()
        self.tick(br, self.pr())
        self.assertEqual(br.typed(), [])
        tok = watch.pending_token(self.state)
        self.accept(rid)
        self.assertEqual(watch.pending_token(self.state), tok, "--accept never acknowledges PR alerts")
        self.cfg["JARVIS_LEAD_AGENT"] = "agy"  # the primary; the effective lead is claude generation 2
        self.tick(br, self.pr())
        typed = br.typed()
        self.assertEqual(len(typed), 1)
        self.assertIn(a, typed[0][1], "urgent first in red")
        self.assertNotIn("PR github.com/o/r#1", typed[0][1], "the PR alert stays in red")
        self.assertEqual(typed[0][2], "2", "pinned to the new lead's generation")
        self.assertEqual(self.pend("kinds"), " pr-opened")
        self.tick(br, self.pr())
        self.assertEqual(len(br.typed()), 1, "a PR-only batch stays held in red")
        self.assertIn("\tpr-hold\tred", self.log())
        br.band = "green"
        late = []

        def revise():  # a later revision of the same PR arrives while the wake is sent
            if not late:
                late.append(1)
                self.outbox(1, rev="fedcba9876543210", seq=10)
        br.on_send = revise
        self.tick(br, self.pr())
        self.assertEqual(len(br.typed()), 2)
        self.assertIn("PR github.com/o/r#1 opened", br.typed()[1][1])
        later = [r for r in pr_watch.load_state(self.state)["outbox"] if r["revision"] == "fedcba9876543210"]
        self.assertEqual(len(later), 1, "retirement took exactly what was sent, never the later revision")
        br.band = "red"
        self.tick(br, self.pr())
        self.assertEqual(self.pend("kinds"), " pr-opened", "the later revision waits in the batch")

    def test_disabled_pr_polling_stays_disabled(self):
        self.cfg.update(self.PR)
        rid = self.phase("preparing")
        br = RecBridge()
        self.outbox(1)
        self.tick(br, self.pr())
        self.cfg["JARVIS_PR_POLL_MIN"] = "0"
        lead_state.update(self.state, lambda d: lead_state.begin_quiesce(d, rid))
        lead_state.update(self.state, lambda d: lead_state.begin_start(d, rid))
        self.accept(rid)
        self.tick(br)
        self.assertEqual(br.typed(), [], "a PR-only batch with polling off: still held")
        self.assertIn("\tpr-hold\tpolling-off", self.log())
        a = self.handoff()
        self.tick(br)
        self.assertEqual(len(br.typed()), 1)
        self.assertIn(a, br.typed()[0][1])
        self.assertNotIn("PR github.com", br.typed()[0][1], "urgent only with polling off")

    def test_no_owner_and_a_stale_owner_are_the_legacy_lead(self):
        br = RecBridge()
        a = self.handoff()
        self.tick(br)
        self.assertEqual([(op, pin) for op, _, pin in br.typed()], [("lead-wake", None)], "no owner state: unpinned, as before")
        self.assertIn(a, br.typed()[0][1])
        self.assertFalse(os.path.exists(os.path.join(self.state, "lead-run", watch.SEND)), "nothing recorded for a legacy lead")
        dead = {"pid": 4242, "start": "Thu_Jan_15_08:00:00_2027", "boot_id": "d" * 32}
        self.owner("claude", gen=3, sup=dead)  # active, its supervisor gone: stale
        lead_state.update(self.state, lambda d: lead_state.release(d, "d" * 32))
        br = RecBridge()
        b = self.handoff()
        self.tick(br)
        self.assertEqual([(op, pin) for op, _, pin in br.typed()], [("lead-wake", None)],
                         "a stale owner: jarvis.conf's agy, legacy wake, no pin")
        self.assertIn(b, br.typed()[0][1])
        self.assertNotIn("lead-hold", self.log())


class AutoTemp(WatchTemp, CliTemp):
    """The automatic handover (2C-2a) end to end: an agy lead (generation 1) under a real
    supervisor in the WatchTemp checkout, Claude its configured fallback. Quota files
    (JARVIS_HOME's agy-quota.json and usage.json) and an intact, empty provider ledger are
    written here; the target's CLI is a fake that records it ran (the preflight only looks
    for it); the snapshot job is the real one. Ticks run in-process over the real bridge."""

    def setUp(self):
        super().setUp()
        self.ran = os.path.join(self.tmp, "agent-ran")
        claude = os.path.join(self.tmp, "agentbin", "claude")
        self.write(claude, "#!/bin/sh\necho claude >> %s\nexit 1\n" % self.ran, 0o755)
        self.cfg.update(JARVIS_AGENT_claude=claude + " --dangerously-skip-permissions", JARVIS_AGENT_agy="/nonexistent/agy",
                        JARVIS_STALE_MIN="30")
        tel = os.path.join(self.sjhome, "telemetry")
        os.makedirs(tel, mode=0o700)
        for name in ("events.jsonl", "write.lock"):
            self.write(os.path.join(tel, name), "", 0o600)
        self.quota()

    def quota(self, agy=(80, 80), claude=(10, 10), agy_age=30):
        """Fresh readings: agy's remaining percent (5h, 7d) agy_age seconds old, Claude's used percent."""
        now = time.time()
        self.write(os.path.join(self.sjhome, "agy-quota.json"), json.dumps(
            {"schema": 1, "ts": int(now - agy_age), "gemini": {"five_hour": {"remaining_pct": agy[0], "resets": None},
                                                                "weekly": {"remaining_pct": agy[1], "resets": None}}}))
        self.write(os.path.join(self.sjhome, "usage.json"), json.dumps(
            {"ts": int(now - 30), "five_hour": {"used_percentage": claude[0], "resets_at": int(now + 3600)},
             "seven_day": {"used_percentage": claude[1], "resets_at": int(now + 86400)}}))

    def stamp(self, kind, gen=1, agent="agy"):
        """The lead's hooks: lead.launch for gen, lead.stamp kind (stop: idle, working: busy)."""
        self.write(os.path.join(self.state, "lead.launch"), "agent: %s\nterminal: %s\ngeneration: %d\n" % (agent, self.LEAD, gen))
        self.write(os.path.join(self.state, "lead.stamp"), "%d %s\n" % (int(time.time()), kind))

    def limit(self, gen=1, agent="agy", scoped=True):
        """lead-limit as lead_limit_set writes it from a managed lead's hook (scoped) or a legacy one."""
        text = "t: %d\nsource: hook\ntext: RESOURCE_EXHAUSTED (code 429)\n" % int(time.time())
        if scoped:
            text += "agent: %s\ngeneration: %d\nterminal: %s\n" % (agent, gen, self.LEAD)
        self.write(os.path.join(self.state, "lead-limit"), text)

    def doc(self):
        return lead_state.load(self.state)

    def rid(self):
        return self.doc()["request"]["id"]

    def requests(self):
        """Every request ever opened: the current one and the archived ones."""
        d = lead_state.archive_dir(self.state)
        doc = self.doc()
        rid, cur = (doc["active"] or {}).get("request_id"), doc["request"]
        if rid and not (cur and cur["id"] == rid):
            self.closed_request(rid)  # accepted: its archive is on its way
        done = sorted(n for n in os.listdir(d) if os.path.isfile(os.path.join(d, n, "request.json"))) if os.path.isdir(d) else []
        return done + ([cur["id"]] if cur and cur["id"] not in done else [])

    def preps(self, gen=1):
        return self.typed_into(gen).count("[jarvis handover] Request")

    def exec_(self, rid, gen=1):
        return self.handover(self.as_lead(gen), "--exec", rid, "--body", self.body())


class AutoHandoverTest(AutoTemp):
    """The watcher opens a quota handover on its own, once, and starts its preparation through
    the supervisor (never through deliver); the 2C-1 hold fences delivery from then on."""

    def test_low_quota_with_no_events_one_request_one_preparation(self):
        self.behave(gen2="accept")
        self.run_sup()
        self.stamp("stop")
        out = self.tick()
        self.assertIsNone(self.doc()["request"], "a healthy source: nothing")
        self.assertFalse(os.path.exists(os.path.join(self.state, watch.HOLD)))
        self.quota(agy=(3, 80))
        out = self.tick()
        doc = self.doc()
        req = doc["request"]
        self.assertIsNotNone(req, out)
        self.assertEqual((doc["phase"], req["reason"], req["emergency"], req["target"]["agent"], req["target"]["model"]),
                         ("preparing", "low-5h", False, "claude", "claude-opus-5-5"))
        self.assertTrue(doc["episodes"]["agy"]["attempted"], "the attempt is consumed with the request")
        self.assertEqual(doc["last_attempt_at"], req["created_at"])
        self.assertEqual(req["source_observation"]["five_hour_remaining"], 3)
        self.assertIsNone(self.pending_bytes(), "no events were pending, and none were made up")
        until(lambda: self.preps() == 1, what="the preparation typed into generation 1")
        self.assertIn(req["id"], self.typed_into(1))
        self.assertTrue(self.doc()["request"]["prepare_sent"])
        self.assertIn("automatic handover %s" % req["id"], out)
        for _ in range(2):
            self.tick()
        time.sleep(0.5)
        self.assertEqual(self.preps(), 1, "one preparation wake")
        self.assertEqual(self.log().count("\thandover-request\t"), 1)
        self.assertEqual(self.requests(), [req["id"]])
        a = self.handoff()
        self.tick()
        self.assertIn(a, self.pend(), "the 2C-1 hold fences ordinary delivery")
        self.assertNotIn(a, self.typed_into(1))
        code, out = self.exec_(req["id"])
        self.assertEqual(code, 0, out)
        code, again = self.exec_(req["id"])
        self.assertEqual((code, "already ready" in again), (0, True), "--exec is idempotent after an automatic request")
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2 accepted")
        self.tick()
        until(lambda: a in self.typed_into(2), what="the held batch at the new lead")
        self.tick()
        self.assertEqual(self.requests(), [req["id"]], "Claude, healthy, leads: no second request")
        self.assertFalse(os.path.exists(self.ran), "no agent CLI ran outside the supervisor")

    def test_a_busy_source_gets_its_preparation_at_its_next_stop(self):
        self.run_sup()
        self.stamp("working")
        self.quota(agy=(80, 4))
        self.tick()
        req = self.doc()["request"]
        self.assertEqual((req["reason"], req["prepare_sent"]), ("low-7d", False))
        self.assertTrue(self.rpc("status")["pending_prepare"], "queued at the supervisor")
        self.tick()
        time.sleep(0.5)
        self.assertEqual(self.preps(), 0, "never typed into a running turn")
        self.stamp("stop")
        self.tick()
        until(lambda: self.preps() == 1, what="the preparation at the source's next stop")
        self.assertTrue(self.doc()["request"]["prepare_sent"])
        self.stamp("stop")
        self.tick()
        self.tick()
        time.sleep(0.5)
        self.assertEqual(self.preps(), 1, "at most one preparation wake")
        self.assertEqual(self.log().count("\thandover-prepare\t"), 1)
        self.assertEqual(len(self.requests()), 1)

    def test_grace_timeout_is_an_emergency_with_the_partial_draft(self):
        self.cfg["JARVIS_LEAD_HANDOVER_GRACE_SEC"] = "10"
        self.behave(gen2="accept", bind=str(MAIN), bind_env=self.env("tmux"))
        self.run_sup()
        self.stamp("working")
        self.quota(agy=(2, 80))
        self.tick()
        rid = self.rid()
        self.write(os.path.join(self.state, lead_cli.BODY), "## Current objective\nhalf written before the deadline\n")
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2 after the deadline",
                        timeout=60)
        self.assertEqual((self.fake("bind", 2) or "").split("\n")[0], "0", self.fake("bind", 2))
        ho = self.text(os.path.join(lead_state.archive_dir(self.state), rid, lead_cli.HANDOVER))
        self.assertIn("mode: emergency", ho)
        self.assertIn("no handover published by the deadline", ho)
        self.assertIn("half written", self.text(os.path.join(lead_state.archive_dir(self.state), rid, "draft.md")))
        self.assertEqual(self.preps(), 0, "the busy source was never typed into")

    def test_a_limit_before_preparation_is_an_emergency_with_no_prepare_turn(self):
        self.behave(gen2="accept")
        self.run_sup()
        self.stamp("stop")
        self.quota(agy=(95, 95), agy_age=3 * 3600)  # high, but stale: unknown
        self.tick()
        self.assertIsNone(self.doc()["request"], "a stale reading asks for nothing")
        self.limit(scoped=False)
        self.tick()
        self.assertIsNone(self.doc()["request"], "a legacy, unscoped limit never authorizes a managed emergency")
        self.limit(gen=2)
        self.tick()
        self.assertIsNone(self.doc()["request"], "nor another generation's")
        self.limit(gen=1)
        self.tick()
        rid = self.rid() if self.doc()["request"] else self.requests()[0]
        req = self.closed_request(rid) if not self.doc()["request"] \
            else self.doc()["request"]
        self.assertEqual((req["reason"], req["emergency"]), ("limit", True), "the bound limit beats the stale high quota")
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2")
        self.assertEqual(self.preps(), 0, "an emergency has no preparation turn")
        self.assertEqual(self.requests(), [rid])

    def test_the_same_limit_after_preparation_moves_on_without_a_second_request(self):
        self.behave(gen2="accept")
        self.run_sup()
        self.stamp("stop")
        self.quota(agy=(3, 80))
        self.tick()
        rid = self.rid()
        until(lambda: self.preps() == 1, what="the preparation")
        self.limit(gen=1)
        out = self.tick()
        self.assertIn("hit its limit while preparing", out)
        self.assertIn("\thandover-emergency\tlimit", self.log())
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2")
        self.tick()
        self.assertEqual(self.requests(), [rid], "no second request")
        self.assertEqual(self.closed_request(rid)["reason"], "low-5h")

    def test_target_no_longer_eligible_before_the_stop_keeps_the_source(self):
        self.behave(eligible=False, reason="target-red")
        self.run_sup()
        self.stamp("stop")
        self.quota(agy=(3, 80))
        self.tick()
        rid = self.rid()
        until(lambda: self.preps() == 1, what="the preparation")
        a = self.handoff()
        self.tick()
        self.assertNotIn(a, self.typed_into(1))
        self.assertEqual(self.exec_(rid)[0], 0)
        doc = self.wait_state(lambda d: d["request"] is None, "the request called off")
        self.assertEqual((doc["phase"], doc["active"]["generation"]), ("active", 1), "the source keeps the lead")
        closed = self.closed_request(rid)
        self.assertIn("target-red", closed["error"])
        self.tick()
        until(lambda: a in self.typed_into(1), what="delivery resumed to the source")
        self.tick()
        self.assertTrue(self.doc()["episodes"]["agy"]["attempted"], "the attempt stays consumed")
        self.assertEqual(self.requests(), [rid], "no new request for the same episode")
        self.assertIn("episode-attempted", self.text(os.path.join(self.state, watch.HOLD)))
        self.assertEqual(self.log().count("\thandover-hold\tepisode-attempted"), 1, "a hold reason logged once")
        self.only_cli(1)

    def test_no_supervisor_no_request(self):
        self.quota(agy=(3, 80))
        self.stamp("stop")
        dead = {"pid": 4242, "start": "Thu_Jan_15_08:00:00_2027", "boot_id": "d" * 32}
        for sup in (dead, None):  # a dead one, then this test's own PID with no supervisor.json
            with self.subTest(sup=bool(sup)):
                shutil.rmtree(self.state, ignore_errors=True)
                os.makedirs(self.state)
                self.owner(sup=sup)
                rev = self.doc()["revision"]
                self.tick(RecBridge())
                doc = self.doc()
                self.assertEqual((doc["revision"], doc["request"]), (rev, None))
                self.assertNotIn("handover-", self.log())

    def test_disabled_after_a_request_finishes_it_and_opens_no_other(self):
        self.behave(gen2="accept")
        self.run_sup()
        self.stamp("working")
        self.quota(agy=(3, 80))
        self.tick()
        rid = self.rid()
        self.cfg["JARVIS_LEAD_HANDOVER_PCT"] = "0"
        self.stamp("stop")
        self.tick()
        until(lambda: self.preps() == 1, what="the open request's preparation, settings off or not")
        self.assertEqual(self.exec_(rid)[0], 0)
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2")
        self.quota(agy=(80, 80), claude=(98, 10))  # the new lead low too: automatic requests are off
        self.stamp("stop", gen=2, agent="claude")
        self.tick()
        self.assertEqual(self.requests(), [rid])
        self.assertFalse(os.path.exists(os.path.join(self.state, watch.HOLD)))

    def test_two_watchers_open_one_request(self):
        self.run_sup()
        self.stamp("stop")
        self.quota(agy=(3, 80))
        ctx = self.wctx()
        br = self.real_bridge(ctx)
        ep = lead_state.new_episode(time.time() - 60)  # open already: both decide on the same state
        stale = lead_state.update(self.state, lambda d: lead_state.validate(dict(d, episodes=dict(d["episodes"], agy=ep))))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            first = watch.Handover(ctx, sync=True)
            first.tick(watch.Tick(ctx, br, watch.Patterns.load(br), watch.Settings(ctx)))
            rid = self.rid()
            late = watch.Handover(ctx, sync=True)  # decided on the state before the first one wrote
            t = watch.Tick(ctx, br, watch.Patterns.load(br), watch.Settings(ctx))
            late._decide(t, stale, lead_cli.live_info(ctx, stale), Settings.from_ctx(ctx), None, late._snapshot(stale))
            first.shutdown()
            late.shutdown()
        self.assertEqual(self.requests(), [rid], "the revision check decided: one request")
        self.assertIn("\thandover-race\t", self.log())
        self.assertIn("not opened here", out.getvalue())
        until(lambda: self.preps() == 1, what="the winner's preparation")
        time.sleep(0.5)
        self.assertEqual(self.preps(), 1)

    def test_watch_once_racing_the_loop_opens_one_request(self):
        self.run_sup()
        self.stamp("stop")
        self.quota(agy=(3, 80))
        ctx = self.wctx()
        go = threading.Barrier(2)
        errs = []

        def run():
            try:
                br = self.real_bridge(ctx)
                t = watch.Tick(ctx, br, watch.Patterns.load(br), watch.Settings(ctx))
                ho = watch.Handover(ctx, sync=True)
                go.wait(10)
                try:
                    ho.tick(t)
                finally:
                    ho.shutdown()
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        with contextlib.redirect_stdout(io.StringIO()):
            ths = [threading.Thread(target=run) for _ in range(2)]
            for th in ths:
                th.start()
            for th in ths:
                th.join(60)
        self.assertEqual(errs, [])
        self.assertEqual(len(self.requests()), 1)
        self.assertEqual(self.log().count("\thandover-request\t"), 1)
        until(lambda: self.preps() == 1, what="one preparation")
        time.sleep(0.5)
        self.assertEqual(self.preps(), 1)

    def test_a_slow_snapshot_job_never_holds_up_worker_events(self):
        self.run_sup()
        self.stamp("stop")
        self.quota(agy=(3, 80))
        ctx = self.wctx()
        ho = watch.Handover(ctx, argv=[PY, "-I", "-B", "-c", "import time; time.sleep(120)"])
        self.addCleanup(ho.shutdown)
        a = self.handoff()
        self.tick(ho=ho)
        # not a stopwatch, which a busy machine fails: a tick that waited would come back with the job killed
        self.assertIsNone(ho.job.proc.returncode, "the tick never waits on the job")
        until(lambda: a in self.typed_into(1), what="the worker event delivered meanwhile")
        pid = ho.job.proc.pid
        self.assertTrue(alive(pid))
        time.sleep(lead_quota.JOB_SEC + 0.2)
        b = self.handoff()
        self.tick(ho=ho)
        self.assertIsNone(ho.job, "timed out: killed and reaped")
        self.assertFalse(alive(pid))
        until(lambda: b in self.typed_into(1), what="the next event")
        self.assertEqual(self.requests(), [], "a timeout is unknown: no request")
        ho2 = watch.Handover(ctx, argv=[PY, "-I", "-B", "-c", "import time; time.sleep(120)"])
        self.tick(ho=ho2)
        pid = ho2.job.proc.pid
        ho2.shutdown()
        self.assertFalse(alive(pid), "shutdown reaps a running job")

    def test_a_restart_in_any_phase_resumes_without_repeating(self):
        self.run_sup()
        self.stamp("stop")
        self.quota(agy=(3, 80))
        ep = dict(lead_state.new_episode(time.time() - 600), attempted=True)
        lead_state.update(self.state, lambda d: lead_state.validate(dict(d, episodes=dict(d["episodes"], agy=ep))))
        self.tick()
        doc = self.doc()
        self.assertIsNone(doc["request"], "active with an attempted episode: held")
        self.assertEqual(doc["episodes"]["agy"]["episode_id"], ep["episode_id"])
        self.assertTrue(doc["episodes"]["agy"]["attempted"], "a restart never resets the attempt")
        self.assertIn("episode-attempted", self.text(os.path.join(self.state, watch.HOLD)))
        lead_state.update(self.state, lambda d: lead_state.validate(dict(d, episodes=dict(d["episodes"], agy=None),
                                                                        last_attempt_at=time.time() - 60)))
        self.tick()
        self.assertIsNone(self.doc()["request"], "the checkout-wide cooldown holds too")
        self.assertIn("cooldown", self.text(os.path.join(self.state, watch.HOLD)))
        self.assertEqual(self.log().count("\thandover-hold\t"), 2, "one line per change of reason")
        # preparing, its preparation sent: never a second one
        lead_state.update(self.state, lambda d: lead_state.validate(dict(d, last_attempt_at=None)))
        self.tick()
        until(lambda: self.preps() == 1, what="a preparation")
        self.tick()
        time.sleep(0.5)
        self.assertEqual(self.preps(), 1)
        self.assertTrue(self.rpc("cancel", request_id=self.rid())["ok"])
        self._stop_all()
        # quiescing, starting and failed (no live supervisor): nothing written, nothing started
        for phase in ("quiescing", "starting", "failed"):
            with self.subTest(phase=phase):
                shutil.rmtree(self.state, ignore_errors=True)
                os.makedirs(self.state)
                WatchHoldTest.phase(self, phase)
                before = self.text(self.owner_file())
                self.tick(RecBridge())
                self.assertEqual(self.text(self.owner_file()), before)


class AutoScreenTest(AutoTemp):
    """A managed agy lead's screen limit: read pinned to its generation and recorded with it
    (lead.sh's lead_limit_set); a line quoting the error in backticks is no limit."""

    def say(self, text):
        self.assertTrue(self.rpc("send", text="SAY " + text, enter=True)["ok"])
        until(lambda: text in self.rpc("read")["text"], what="the line on the screen")

    def test_a_quoted_limit_never_triggers_a_real_one_does(self):
        self.behave(gen2="accept")
        self.run_sup()
        self.stamp("stop")
        self.say("agy prints `RESOURCE_EXHAUSTED (code 429)` when it is out")
        self.tick()
        self.assertFalse(os.path.exists(os.path.join(self.state, "lead-limit")), "a quoted line is no limit")
        self.assertIsNone(self.doc()["request"])
        self.say("RESOURCE_EXHAUSTED (code 429)")
        self.tick()
        rec = lead_quota.read_limit(self.state)
        self.assertEqual((rec["source"], rec["agent"], rec["generation"], rec["terminal"]), ("screen", "agy", 1, self.LEAD))
        req = self.doc()["request"] or self.jload(os.path.join(lead_state.archive_dir(self.state), self.requests()[0], "request.json"))
        self.assertEqual((req["reason"], req["emergency"]), ("limit", True))
        self.wait_state(lambda d: d["phase"] == "active" and d["active"]["generation"] == 2, "generation 2")
        self.assertEqual(self.preps(), 0)


def zombie(pid):
    """pid has exited and no one has reaped it yet (ps, so nothing here reaps it)."""
    r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return r.stdout.strip().startswith("Z")


class AgyRefreshTest(AutoTemp):
    """The watcher's agy quota refresh (2C-2b): a second BoundedJob in watch.Handover, run by
    the real jarvis-provider.py on a fake agy, or a fake argv; never the host's agy."""

    USAGE = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.8, "reset_time": "2026-12-21T00:36:36Z"},
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.03, "reset_time": "1970-01-01T00:00:00Z"}]},
        {"name": "Claude and GPT models", "buckets": [
            {"id": "3p-5h", "window": "5h", "remaining_fraction": 1.0, "reset_time": "2026-12-14T05:36:36Z"}]}]}}}

    def setUp(self):
        super().setUp()
        self.agy = os.path.join(self.tmp, "agybin", "agy")
        self.agy_calls = os.path.join(self.tmp, "agy-calls")
        self.write(os.path.join(self.tmp, "agy-usage.json"), json.dumps(self.USAGE))
        self.write(self.agy, '#!/bin/sh\necho "$*" >> %s\n[ "$1" = usage ] && exec cat %s\nexit 1\n'
                   % (shlex.quote(self.agy_calls), shlex.quote(os.path.join(self.tmp, "agy-usage.json"))), 0o755)
        self.cfg.update(JARVIS_AGY_BIN=self.agy, JARVIS_AGY_QUOTA_REFRESH_MIN="15")
        self.marker = os.path.join(self.tmp, "refreshes")
        self.tried = os.path.join(self.sjhome, "agy-quota.tried")

    def calls(self):
        try:
            with open(self.agy_calls) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def counting(self):
        """A refresh argv that only counts its runs."""
        return [PY, "-I", "-B", "-c", "import sys; open(sys.argv[1], 'a').write('x')", self.marker]

    def runs(self):
        try:
            with open(self.marker) as f:
                return len(f.read())
        except OSError:
            return 0

    def test_once_refreshes_a_stale_agy_reading_before_it_decides(self):
        self.behave(gen2="accept")
        self.run_sup()
        self.stamp("stop")
        self.quota(agy=(95, 95), agy_age=3 * 3600)  # high, but stale: unknown, asks for nothing
        self.cfg["JARVIS_AGY_QUOTA_REFRESH_MIN"] = "0"
        self.tick()
        self.assertIsNone(self.doc()["request"], "refresh off: the stale reading stays and asks for nothing")
        self.assertEqual(self.calls(), [])
        self.cfg["JARVIS_AGY_QUOTA_REFRESH_MIN"] = "15"
        out = self.tick()
        self.assertEqual(self.calls(), ["usage --json"], "agy usage --json, by the real jarvis-provider.py")
        q = self.jload(os.path.join(self.sjhome, "agy-quota.json"))
        self.assertEqual(q["gemini"], {"five_hour": {"remaining_pct": 3, "resets": None},
                                       "weekly": {"remaining_pct": 80, "resets": "2026-12-21T00:36:36Z"}})
        self.assertLessEqual(abs(int(self.text(self.tried)) - time.time()), 5)
        req = self.doc()["request"]
        self.assertIsNotNone(req, out)
        self.assertEqual((req["reason"], req["source_observation"]["five_hour_remaining"]), ("low-5h", 3),
                         "watch --once decides on the reading it refreshed in the same tick")
        self.tick()
        self.assertEqual(self.calls(), ["usage --json"], "not again within JARVIS_AGY_QUOTA_REFRESH_MIN")

    def test_when_a_refresh_is_due(self):
        ctx = self.wctx()
        settings = Settings.from_ctx(ctx)
        agy = {"phase": "active", "active": {"agent": "agy"}}
        claude = {"phase": "active", "active": {"agent": "claude"}}

        def runs_with(doc=agy, info=None, cfg=None, tried=None, settings=settings):
            if tried is None:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(self.tried)
            else:
                self.write(self.tried, tried)
            before, saved = self.runs(), dict(self.cfg)
            self.cfg.update(cfg or {})
            ctx = self.wctx()
            self.cfg = saved
            ho = watch.Handover(ctx, sync=True, refresh_argv=self.counting())
            self.addCleanup(ho.shutdown)
            ho._refresh(doc, {} if info is None else info, settings)
            self.assertIsNone(ho.refresh_job, "a synchronous tick waited for it and reaped it")
            return self.runs() - before
        now = int(time.time())
        self.assertEqual(runs_with(), 1, "agy leads, nothing tried yet")
        self.assertEqual(runs_with(claude), 1, "agy is Claude's target")
        self.assertEqual(runs_with(claude, settings=Settings.from_raw(dict(JARVIS_LEAD_FAILOVER_AGENT="agy").get)), 1)
        self.assertEqual(runs_with(claude, settings=Settings.from_raw(dict(JARVIS_LEAD_FAILOVER_AGENT="claude").get)), 0,
                         "neither leads nor is the target")
        self.assertEqual(runs_with(settings=Settings.from_raw(dict(JARVIS_LEAD_FAILOVER_AGENT="none").get)), 0, "disabled")
        self.assertEqual(runs_with(settings=Settings.from_raw(dict(JARVIS_LEAD_HANDOVER_PCT="0").get)), 0, "disabled")
        self.assertEqual(runs_with(settings=Settings.from_raw(dict(JARVIS_LEAD_HANDOVER_PCT="x").get)), 0, "invalid settings")
        self.assertEqual(runs_with(dict(agy, phase="preparing")), 0, "only while active")
        before = self.runs()
        ho = watch.Handover(ctx, sync=True, refresh_argv=self.counting())
        ho._refresh(agy, None, settings)
        self.assertEqual((ho.refresh_job, self.runs()), (None, before), "no live supervisor: none")
        for tried, n, why in (("%d\n" % now, 0, "tried just now"), ("%d\n" % (now - 14 * 60), 0, "14 min ago"),
                              ("%d\n" % (now - 15 * 60), 1, "15 min ago"), ("%d\n" % (now + 3600), 1, "ahead of the clock"),
                              ("soon\n", 1, "unreadable"), ("", 1, "empty")):
            self.assertEqual(runs_with(tried=tried), n, why)
        stale = "%d\n" % (now - 20 * 60)
        self.assertEqual(runs_with(tried=stale, cfg={"JARVIS_AGY_QUOTA_REFRESH_MIN": "0"}), 0, "0: never")
        self.assertEqual(runs_with(tried=stale, cfg={"JARVIS_AGY_QUOTA_REFRESH_MIN": "30"}), 0, "30 min not up yet")
        self.assertEqual(runs_with(tried=stale, cfg={"JARVIS_AGY_QUOTA_REFRESH_MIN": "1441"}), 1, "out of range: 15")
        self.assertEqual(runs_with(tried=stale, cfg={"JARVIS_AGY_QUOTA_REFRESH_MIN": "soon"}), 1, "not a number: 15")
        self.assertEqual(runs_with(cfg={"JARVIS_AGY_BIN": os.path.join(self.tmp, "no-such-agy")}), 0, "no agy CLI")
        plain = os.path.join(self.tmp, "agy-not-executable")
        self.write(plain, "#!/bin/sh\n", 0o644)
        self.assertEqual(runs_with(cfg={"JARVIS_AGY_BIN": plain}), 0, "not executable")
        self.assertEqual(self.calls(), [], "the fake argv only: no agy ran")

    def test_a_slow_refresh_never_holds_up_the_tick_and_is_reaped(self):
        self.run_sup()
        self.stamp("stop")
        ctx = self.wctx()
        slow = [PY, "-I", "-B", "-c", "import time; time.sleep(120)"]
        with unittest.mock.patch.object(watch, "REFRESH_SEC", 2):
            ho = watch.Handover(ctx, refresh_argv=slow)
            self.addCleanup(ho.shutdown)
            a = self.handoff()
            self.tick(ho=ho)
            until(lambda: a in self.typed_into(1), what="the worker event delivered meanwhile")
            job = ho.refresh_job
            self.assertIsNotNone(job)
            self.assertIsNone(job.proc.returncode, "the tick never waits on the refresh: it would come back with it killed")
            time.sleep(max(0, job.deadline - time.monotonic()) + 0.2)
            self.tick(ho=ho)
            self.assertIsNone(ho.refresh_job, "timed out")
            self.assertIsNotNone(job.proc.returncode, "killed and reaped")
            self.assertEqual(job.result[0], "timeout")
            self.tick(ho=ho)
            self.assertIsNone(ho.refresh_job, "not started again at once (agy-quota.tried never written)")
        ho2 = watch.Handover(ctx, refresh_argv=slow, argv=slow)
        self.tick(ho=ho2)
        jobs = [ho2.job, ho2.refresh_job]
        self.assertTrue(all(j is not None and j.proc.returncode is None for j in jobs), "both running")
        ho2.shutdown()
        self.assertEqual((ho2.job, ho2.refresh_job), (None, None))
        for j in jobs:
            self.assertIsNotNone(j.proc.returncode, "shutdown kills and reaps both")
            self.assertFalse(alive(j.proc.pid))

    def test_a_missing_or_failing_agy_never_fails_the_tick(self):
        self.run_sup()
        self.stamp("stop")
        good = self.text(os.path.join(self.sjhome, "agy-quota.json"))
        self.write(self.agy, "#!/bin/sh\necho \"$*\" >> %s\necho garbage\nexit 3\n" % shlex.quote(self.agy_calls), 0o755)
        self.tick()
        self.assertEqual(self.calls(), ["usage --json", "-p /quota"])
        self.assertEqual(self.text(os.path.join(self.sjhome, "agy-quota.json")), good, "the prior reading stays")
        self.assertTrue(os.path.exists(self.tried))
        self.assertIsNone(self.doc()["request"])
        os.unlink(self.tried)
        lock = os.open(os.path.join(self.sjhome, "agy-quota.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # another repo's refresh holds it
        self.tick()
        self.assertEqual(len(self.calls()), 2, "the lock is taken: agy not run")
        self.assertFalse(os.path.exists(self.tried))

    def test_early_returns_reap_finished_jobs_and_preparing_clears_the_hold(self):
        ctx = self.wctx()
        ho = watch.Handover(ctx)
        self.addCleanup(ho.shutdown)
        quick = [PY, "-I", "-B", "-c", "print('{}')"]
        ho.job = lead_quota.BoundedJob(quick).start()
        ho.refresh_job = lead_quota.BoundedJob(quick).start()
        jobs = [ho.job, ho.refresh_job]
        for j in jobs:
            until(lambda: zombie(j.proc.pid), what="the job exited")
        self.assertIsNone(self.doc(), "no owner state: tick returns at once")
        self.tick(ho=ho)
        self.assertIsNone(ho.refresh_job, "a finished refresh is dropped")
        self.assertIs(ho.job, jobs[0], "the snapshot's result stays for _snapshot")
        self.assertEqual(ho.job.result, ("ok", {}))
        for j in jobs:
            self.assertEqual(j.proc.returncode, 0, "reaped")
        self.behave(gen2="accept")
        self.run_sup()
        self.stamp("working")
        self.cfg["JARVIS_AGY_QUOTA_REFRESH_MIN"] = "0"
        self.quota(agy=(3, 80))
        ho = watch.Handover(ctx)
        self.addCleanup(ho.shutdown)
        until(lambda: self.tick(ho=ho) is not None and self.doc()["phase"] == "preparing", what="a request preparing")
        self.write(os.path.join(self.state, watch.HOLD), "%d cooldown: 60 s left\n" % int(time.time()))
        ho.refresh_job = lead_quota.BoundedJob(quick).start()
        job = ho.refresh_job
        until(lambda: zombie(job.proc.pid), what="the job exited")
        self.tick(ho=ho)
        self.assertFalse(os.path.exists(os.path.join(self.state, watch.HOLD)), "a request is open: the old hold is gone")
        self.assertIsNone(ho.refresh_job)
        self.assertEqual(job.proc.returncode, 0, "reaped while preparing")


class ScreenScopeTest(AutoTemp):
    """2C-2a review: a lead's screen is never read with no generation to pin to, and a screen
    limit never takes a hook's generation from the environment."""

    def test_no_screen_read_while_the_owner_is_unavailable_or_invalid(self):
        for phase in ("starting", "failed"):
            with self.subTest(phase=phase):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(lead_state.owner_path(self.state))
                rid = self.open_phase(phase)
                self.assertEqual(context.effective_lead(self.wctx())["source"], "unavailable", rid)
                br = RecBridge()
                self.tick(br)
                self.assertNotIn("lead-watch", [c[0] for c in br.calls], "no generation to pin a limit to")
        self.write(lead_state.owner_path(self.state), "{not json")
        br = RecBridge()
        self.tick(br)
        self.assertNotIn("lead-watch", [c[0] for c in br.calls], "an owner state that can't be trusted")
        os.unlink(lead_state.owner_path(self.state))
        br = RecBridge()
        self.tick(br)
        self.assertIn("lead-watch", [c[0] for c in br.calls], "a legacy agy lead is read as before")

    def open_phase(self, phase):
        doc = lead_state.initial(self.root, self.open, "tmux", self.LEAD,
                                 {"pid": os.getpid(), "start": procs.lstart_of(os.getpid()), "boot_id": "c" * 32},
                                 lead_state.owner_tuple("agy", "gemini-4-neon-high", "", 1))
        lead_state.create(self.state, doc)
        rid = lead_state.new_id()
        lead_state.update(self.state, lambda d: lead_state.open_request(d, target_claude(), "zero", True, {}, time.time(), 120,
                                                                        rid=rid))
        lead_state.update(self.state, lambda d: lead_state.begin_start(d, rid))
        if phase == "failed":
            lead_state.update(self.state, lambda d: lead_state.fail(d, rid, "launch failed"))
        return rid

    def test_only_a_hook_takes_its_generation_from_the_environment(self):
        script = 'now() { date +%%s; }; STATE=%s; . %s; rm -f "$STATE/lead-limit"; lead_limit_set "$@"; cat "$STATE/lead-limit"' % (
            shlex.quote(self.state), shlex.quote(str(LIB / "lead.sh")))
        env = dict(os.environ, JARVIS_LEAD_GENERATION="4", JARVIS_LEAD_LAUNCHED_AGENT="agy", JARVIS_LEAD_TERMINAL="%9")

        def rec(*args):
            r = subprocess.run([BASH, "-c", script, "lead-test"] + list(args), env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout
        out = rec("hook", "RESOURCE_EXHAUSTED (code 429)")
        self.assertIn("source: hook\n", out)
        self.assertIn("agent: agy\ngeneration: 4\nterminal: %9\n", out, "a managed lead's hook: its own environment")
        out = rec("screen", "RESOURCE_EXHAUSTED (code 429)")
        self.assertNotIn("generation:", out, "an unpinned screen read stays unscoped, whatever the environment says")
        out = rec("screen", "RESOURCE_EXHAUSTED (code 429)", "2", "agy", "%1")
        self.assertIn("agent: agy\ngeneration: 2\nterminal: %1\n", out, "a pinned one: what the watcher gave")
        out = rec("hook", "x", "3", "claude", "%2")
        self.assertIn("agent: claude\ngeneration: 3\nterminal: %2\n", out, "given arguments win over the environment")


class RcBridge(RecBridge):
    """RecBridge whose next sends (lead-wake, host send or clear) exit with rcs, in order, and
    whose host read is screen (None: RecBridge's empty answer)."""

    def __init__(self, rcs=(), screen=None, **kw):
        super().__init__(**kw)
        self.rcs, self.screen = list(rcs), screen

    def run(self, op, *args, timeout=None):
        if op == "lead-wake" and self.rcs:
            self._log(op, *args)
            return self.rcs.pop(0), "", ""
        return super().run(op, *args, timeout=timeout)

    def host(self, op, *args, timeout=None):
        if op in ("send", "clear") and self.rcs:
            self._log("host", op, *args)
            return self.rcs.pop(0), "", ""
        if op == "read" and self.screen is not None:
            self._log("host", op, *args)
            return 0, self.screen, ""
        return super().host(op, *args, timeout=timeout)


class WatchFollowUpTest(WatchTemp):
    """The 2C-1 review's follow-ups: unknown outcomes, deliver's own hold check, private
    archive folders, refused PR deliveries and Claude clears, the pin on every Claude send."""

    PR, outbox, pr, phase = WatchHoldTest.PR, WatchHoldTest.outbox, WatchHoldTest.pr, WatchHoldTest.phase

    def claude(self, idle_h=0):
        self.cfg["JARVIS_LEAD_AGENT"] = "claude"
        self.owner("claude")
        tp = os.path.join(self.root, "t.jsonl")
        self.write(tp, "{}\n")
        os.utime(tp, (time.time() - idle_h * 3600,) * 2)
        self.write(os.path.join(self.state, "session.json"), json.dumps({"transcript_path": tp}))

    def quick_tick(self, br, pr=None):
        with unittest.mock.patch.object(watch.time, "sleep", lambda s: None):
            return self.tick(br, pr)

    def test_an_unverified_managed_send_is_unknown(self):
        self.cfg["JARVIS_WAKE_VERIFY_SEC"] = "1"
        self.claude()
        a = self.handoff()
        out = self.quick_tick(RcBridge(screen="Jarvis\n> \n"))
        self.assertIn("whether the wake arrived is unknown", out)
        self.assertIn(a, self.pend(), "the batch stays")
        sent = self.jload(os.path.join(self.state, "lead-run", watch.SEND))
        self.assertEqual((sent["generation"], sent["outcome"]), (1, "unknown"), "recorded as unknown, not as a plain failure")
        br = RecBridge()
        self.cfg["JARVIS_WAKE_VERIFY_SEC"] = "0"
        self.quick_tick(br)
        self.assertIn("may already have arrived", br.typed()[0][1], "the next delivery says it may repeat")
        shutil.rmtree(self.state)
        os.makedirs(self.state)
        self.cfg["JARVIS_WAKE_VERIFY_SEC"] = "1"
        self.handoff()
        out = self.quick_tick(RcBridge(screen="Jarvis\n> \n"))
        self.assertIn("the wake didn't arrive", out, "a legacy lead: a plain failure, as before")
        self.assertFalse(os.path.exists(os.path.join(self.state, "lead-run", watch.SEND)))

    def test_deliver_refuses_while_held(self):
        self.phase("preparing")
        ctx = self.wctx()
        br = RecBridge()
        t = watch.Tick(ctx, br, watch.Patterns.load(br), watch.Settings(ctx))
        self.assertIsNotNone(t.lead.hold)
        self.assertFalse(watch.deliver(t, self.LEAD, " handoff x;", " handoff"))
        self.assertEqual(br.typed(), [])

    def test_archive_folders_are_private_and_never_symlinks(self):
        rid = "e" * 32
        path = os.path.join(lead_state.archive_dir(self.state), rid, watch.SEND)
        watch._write_json(path, {"a": 1}, self.state)
        for d in (lead_state.archive_dir(self.state), os.path.dirname(path)):
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700, d)
        shutil.rmtree(lead_state.archive_dir(self.state))
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, lead_state.archive_dir(self.state))
        watch._write_json(path, {"a": 1}, self.state)
        self.assertEqual(os.listdir(elsewhere), [], "nothing written through a symlinked handovers/")
        self.assertFalse(watch._private(os.path.join(self.tmp, "outside"), self.state), "only inside the state folder")

    def test_a_refused_pr_delivery_leaves_pr_meta_and_the_outbox_unchanged(self):
        self.cfg.update(self.PR)
        self.claude()  # an agy lead with no quota reading would hold PR alerts as amber
        self.outbox(1)
        self.tick(RcBridge([75]), self.pr())
        for rc in (75, 76, 69):
            with self.subTest(rc=rc):
                before, box = self.pending_bytes(), pr_watch.load_state(self.state)["outbox"]
                self.assertIn(b"pr_meta: ", before)
                br = RcBridge([rc])
                self.tick(br, self.pr())
                self.assertEqual(len(br.typed()), 1, "the delivery was tried")
                self.assertEqual(self.pending_bytes(), before, "watch.pending, its PR meta included, exactly as it was")
                self.assertEqual(pr_watch.load_state(self.state)["outbox"], box, "the outbox unchanged")
        br = RecBridge()
        self.tick(br, self.pr())
        self.assertIn("PR github.com/o/r#1 opened", br.typed()[0][1])
        self.assertEqual(br.typed()[0][2], "1")

    def test_an_unknown_claude_clear_or_prompt_keeps_the_marker_and_the_batch(self):
        self.claude(idle_h=3)
        marker = os.path.join(self.state, "claude-clear-pending")
        a = self.handoff()
        br = RcBridge([watch.HOST_UNKNOWN])
        self.quick_tick(br)
        self.assertEqual([(op, text, pin) for op, text, pin in br.typed()], [("send", "/clear", "1")])
        self.assertIn(a, self.pend(), "the batch kept")
        self.assertFalse(os.path.exists(marker), "a /clear of unknown outcome marks nothing: the next may clear again")
        br = RcBridge([0, watch.HOST_UNKNOWN])
        self.quick_tick(br)
        self.assertEqual([(op, pin) for op, _, pin in br.typed()], [("send", "1"), ("send", "1")])
        self.assertIn("Fresh session", br.typed()[1][1])
        self.assertTrue(os.path.exists(marker), "the clear went: its marker stays for the owed prompt")
        self.assertEqual(self.text(marker + ".generation").strip(), "1")
        self.assertIn(a, self.pend(), "the batch kept")
        br = RecBridge()
        self.quick_tick(br)
        typed = br.typed()
        self.assertEqual(len(typed), 1, "only the owed prompt, never a second /clear")
        self.assertIn("Fresh session", typed[0][1])
        self.assertIn(a, typed[0][1])
        self.assertEqual(typed[0][2], "1", "a replayed same-generation marker is pinned")
        self.assertFalse(os.path.exists(marker))
        self.assertIsNone(self.pending_bytes())

    def test_a_plain_claude_send_is_pinned(self):
        self.claude()
        a = self.handoff()
        br = RecBridge()
        self.tick(br)
        self.assertEqual([(op, pin) for op, _, pin in br.typed()], [("send", "1")])
        self.assertIn(a, br.typed()[0][1])


class SectionsTest(unittest.TestCase):
    def test_sections(self):
        got = lead_cli.sections(BODY)
        self.assertEqual(list(got), list(lead_cli.HEADINGS))
        self.assertEqual(got["Current objective"], "Ship the parser.")
        with self.assertRaises(Die):
            lead_cli.sections(BODY + "## Extra\nx\n")
        self.assertEqual(lead_cli.sections(BODY.replace("\n", "\r\n"))["Recovery limits"], "none")


class ZZPycacheTest(unittest.TestCase):
    def test_no_pycache(self):
        found = [str(p) for p in (HERE.parent / "plugins").rglob("__pycache__")] + [str(p) for p in HERE.rglob("__pycache__")]
        self.assertEqual(found, [], "nothing above wrote bytecode")


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))  # -I left it off
    import partest
    partest.main()
