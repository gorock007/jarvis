"""Offline tests of jarvis-telemetry.py's view of a ledger: the provider report made from a
view and the rows added since must be the one made from every row, whatever the ledgers hold.
Random ledgers (seeded) in temp dirs; no network, no CLI, nothing outside them read.

  python3 -I -B eval/provider_view_test.py
"""
import importlib.util
import json
import os
from pathlib import Path
import random
import shutil
import sys
import tempfile
import unittest

BIN = Path(__file__).resolve().parent.parent / "plugins/jarvis/skills/setup/templates/handoffs/bin"
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("provider", BIN / "jarvis-provider.py")
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
N = 2000000000000
SEEDS = int(os.environ.get("PROVIDER_VIEW_SEEDS", "20"))
AGENTS = ("claude", "codex", "agy", "opencode")


class ViewTest(unittest.TestCase):
    def setUp(self):
        self.tm = p.telemetry()
        self.tm.VIEW_MIN = 6000  # a dozen rows, so small ledgers get a view and later chunks renew it
        real, p.telemetry = p.telemetry, lambda: self.tm
        self.addCleanup(setattr, p, "telemetry", real)
        self.parsed = 0
        rows = self.tm.read_rows

        def counted(data, *a, **kw):
            self.parsed += len(data)
            return rows(data, *a, **kw)
        self.tm.read_rows = counted
        self.root = Path(tempfile.mkdtemp(prefix="provider-view."))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.home = self.root / "home"
        self.state = self.root / "handoffs/.jarvis"
        self.dirs = {True: self.home / "telemetry", False: self.state / "telemetry"}
        for d in self.dirs.values():
            d.mkdir(parents=True)
            (d / "write.lock").touch()
            (d / "events.jsonl").touch()

    def row(self, event, at, **kw):
        r = dict(event=event, observed_at_ms=at, checkout_id="checkout-a", source="hook", quality="observed")
        r.update(kw)
        return self.tm.normalize(r, at)

    def random_row(self, rng, at):
        event = rng.choice(["tap.observed"] * 6 + ["claude.activity"] * 4 + ["run.start", "run.end", "model.observed", "turn.start",
                           "turn.end", "invocation.start", "provider.limit", "provider.recovered", "telemetry.gap"][:9 if rng.random() < .1 else 8])
        kw = {"run_id": "run-%d" % rng.randrange(8), "agent": rng.choice(AGENTS), "quality": rng.choice(["observed"] * 4 + ["inferred", "incomplete"])}
        if rng.random() < .5:
            kw["model"] = rng.choice(["model-a", "model-b", "opencode/x"])
        if event == "tap.observed":
            s = rng.choice(["saved", "saved", "no-window", "failed"])
            kw = {"agent": "claude", "tap": {"received_at_ms": at, "valid_window": s == "saved" and rng.random() < .9, "save_status": s,
                                             "error_code": rng.choice(["write", "parse"]) if s == "failed" else None}}
        elif event == "claude.activity":
            kw = {"agent": "claude", "activity": {"kind": rng.choice(["prompt", "request", "completion", "heartbeat"]),
                                                  "evidence_at_ms": rng.choice([None, at, at - 50000, at + rng.choice([0, 90000])])}}
        elif event == "run.start":
            kw["role"] = rng.choice(["lead", "worker"])
        elif event == "provider.limit":
            kw["limit"] = {"kind": rng.choice(["rate", "quota", "unknown"]), "code": "RATE_LIMITED", "status_code": rng.choice([429, None]),
                           "evidence": rng.choice(["structured", "stderr", "screen"])}
        return self.row(event, at, **kw)

    def add(self, machine, rows, raw=b""):
        with open(self.dirs[machine] / "events.jsonl", "ab") as f:
            for e in rows:
                f.write(json.dumps(self.tm.mirror_event(e) if machine else e).encode() + b"\n")
            f.write(raw)

    def report(self, now, whole=False, **kw):
        d = p.report(str(self.root), str(self.home), str(self.state), now, "green", "r", whole=whole, **kw)
        for c in d["coverage"].values():
            c.pop("duplicates", None)  # counted only in a whole read: report's json format makes one
        return d

    def same(self, now, msg=None, **kw):
        fast, whole = self.report(now, **kw), self.report(now, whole=True, **kw)
        self.assertEqual(fast, whole, msg)
        return whole

    def test_random_ledgers_say_the_same(self):
        views, states = 0, set()
        for seed in range(SEEDS):
            rng = random.Random(seed)
            for d in self.dirs.values():
                (d / "events.jsonl").write_bytes(b"")
                if (d / "view.json").exists():
                    (d / "view.json").unlink()
            at, bad = N, rng.random() < .3
            for chunk in range(rng.randrange(3, 8)):
                for machine in (True, False):
                    rows = []
                    for _ in range(rng.choice([1, 4, 25])):
                        at += rng.choice([0, 1, 1000, 40000, 700000])
                        e = self.random_row(rng, at - rng.choice([0, 0, 0, 5000, 900000]))  # some come late
                        if not machine or e["event"] in self.tm.MIRRORED:
                            rows.append(e)
                    self.add(machine, rows, rng.choice([b"not json\n", b'{"v":2}\n', b""]) if bad else b"")
                reading = {"ts": (at - rng.choice([0, 600000, 9000000])) // 1000, "five_hour": {"used_percentage": 5, "resets_at": at // 1000 + 9}}
                (self.home / "usage.json").write_text(rng.choice(["", "{", json.dumps(reading), json.dumps(reading)]))
                for now in (at + rng.choice([0, 90000, 1000000, 90000000]), at - rng.choice([1, 100000])):
                    d = self.same(now, "seed %d chunk %d now %d" % (seed, chunk, now), query={"agent": rng.choice(AGENTS), "model": "model-a"})
                    states.add(d["claude_tap"]["state"])
                    states.update(r["band"] for r in d["providers"])
            views += sum((d / "view.json").exists() for d in self.dirs.values())
        self.assertGreater(views, SEEDS, "most of these ledgers had a view")
        self.assertGreater(len(states), 7, "the ledgers reached many answers: %s" % sorted(states))

    def grow(self, n=60, start=N):
        rows = [self.random_row(random.Random(i), start + i * 1000) for i in range(n)]
        self.add(True, [e for e in rows if e["event"] in self.tm.MIRRORED])

    def test_a_claude_run_just_started_counts_though_it_is_over(self):
        self.add(True, [self.row("tap.observed", N + i, agent="claude", tap={"received_at_ms": N, "valid_window": True, "save_status": "saved"})
                        for i in range(20)])
        at = N + 3 * 3600000
        (self.home / "usage.json").write_text(json.dumps({"ts": N // 1000, "five_hour": {"used_percentage": 5, "resets_at": at // 1000 + 9}}))
        lead = dict(run_id="lead", agent="agy", role="lead")
        self.add(False, [self.row("run.start", at - 900000, **lead)] + [self.row("turn.start", at - 800000 + i, **lead) for i in range(20)])
        self.assertEqual(self.same(at)["claude_tap"]["state"], "idle/unrefreshed")
        worker = dict(run_id="w", agent="claude", role="worker")
        self.add(False, [self.row("run.start", at - 60000, **worker), self.row("run.end", at - 50000, **worker)])
        self.assertEqual(self.same(at)["claude_tap"]["state"], "stale/unknown-activity")
        self.assertTrue((self.dirs[False] / "view.json").exists())

    def test_only_new_rows_are_read(self):
        self.grow()
        size = (self.dirs[True] / "events.jsonl").stat().st_size
        self.report(N + 10**8)
        self.assertEqual(self.parsed, size, "no view yet: the whole ledger")
        self.assertEqual((self.dirs[True] / "view.json").stat().st_mode & 0o777, 0o600)
        self.parsed = 0
        self.report(N + 10**8)
        self.assertEqual(self.parsed, 0)
        self.add(True, [self.row("tap.observed", N + 10**7, agent="claude", tap={"received_at_ms": N, "valid_window": True, "save_status": "saved"})])
        self.same(N + 10**8)

    def test_a_view_of_another_file_or_a_damaged_one_is_made_again(self):
        ledger, view = self.dirs[True] / "events.jsonl", self.dirs[True] / "view.json"
        self.grow()
        self.report(N + 10**8)
        good = view.read_bytes()
        data = ledger.read_bytes()
        other = data.replace(b"claude.activity", b"claude.activitx")  # the same length, those rows now malformed

        def made_again():  # Linux may give the new file the old one's inode number, macOS doesn't
            ledger.unlink()
            ledger.write_bytes(other)

        def replaced():  # both files exist at once, so their inode numbers differ
            (self.root / "copy").write_bytes(data)
            os.replace(self.root / "copy", ledger)

        def rewritten():
            with open(ledger, "r+b") as f:
                f.write(other)

        def cut():
            os.truncate(ledger, len(data) - 700)
        for change in (rewritten, cut, made_again, replaced):  # these last: from then on the view is of another file
            with self.subTest(change.__name__):
                with open(ledger, "r+b") as f:
                    f.write(data)
                view.write_bytes(good)
                change()
                self.parsed = 0
                self.same(N + 10**8)
                self.assertGreater(self.parsed, len(data), "read whole for both reports")
        ledger.write_bytes(data)
        for junk in (b"", b"{", b"[]", b"null", good.replace(b'"schema":1', b'"schema":0'), good.replace(b'"events":[', b'"events":7,"x":['),
                     good.replace(b'"machine":true', b'"machine":false')):
            with self.subTest(junk[:20]):
                view.write_bytes(junk)
                self.same(N + 10**8)

    def test_a_torn_last_row_waits_and_a_cache_that_cannot_be_written_is_no_error(self):
        self.grow()
        self.report(N + 10**8)
        line = json.dumps(self.tm.mirror_event(self.row("provider.limit", N + 10**6, agent="codex", limit={"kind": "rate", "code": "RATE_LIMITED",
                          "status_code": 429, "evidence": "structured"}))).encode() + b"\n"
        self.add(True, [], line[:50])
        self.assertIn("crash_truncated_suffix", self.same(N + 10**6)["coverage"]["machine"]["warnings"])
        self.add(True, [], line[50:])
        d = self.same(N + 10**6)
        self.assertEqual([r["band"] for r in d["providers"] if r["bucket"].startswith("codex")], ["red"])
        (self.dirs[True] / "view.json").unlink()
        (self.dirs[True] / "view.json").mkdir()
        self.same(N + 10**8)


if __name__ == "__main__":
    unittest.main()
