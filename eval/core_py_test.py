"""Offline tests of handoffs/bin/lib/jarvis_core/ (the Python core): its formats against the
bash and perl code that writes the same files, its locks against perl's, its cksum against
cksum(1), and its launch through bin/jarvis (core_env, _core selfcheck, _bridge) in a
throwaway repo. No model, no network, no real host.

  python3 -I -B eval/core_py_test.py -v

CORE_TEST_BASH picks the bash that runs bin/jarvis and the bash functions (default: bash on
PATH); selftest passes its own, so stock 3.2 is covered too. Every process a test starts is
stopped by PID in tearDown.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import tracemalloc
import types
import unittest
import unittest.mock

HERE = Path(__file__).resolve().parent
TPL = HERE.parent / "plugins/jarvis/skills/setup/templates"
LIB = TPL / "handoffs/bin/lib"
MAIN = LIB / "jarvis_core/__main__.py"
sys.dont_write_bytecode = True
sys.path.insert(0, str(LIB))

from jarvis_core import Die, bridge, budget, caps, cksum, context, fsutil, gitio, handoff, lead_state, locks, logs, merge, models, openmd, procs, prompt_guard, records, runs, textio, watch  # noqa: E402

# this machine's real load and leftover selftest servers stay out of the watcher's ticks (eval/machine_test.py covers them)
watch.machine.watch_events = lambda *a, **k: []

BASH = os.environ.get("CORE_TEST_BASH") or shutil.which("bash")
PY = sys.executable
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
# bash sets these for itself; they say nothing about the environment handed on
BASH_OWN = {"PWD", "OLDPWD", "SHLVL", "_"}


def bash_fn(script, *args, env=None, check=True):
    """Run script in BASH with lib/core.sh sourced and $L = lib/; returns stdout bytes."""
    p = subprocess.run([BASH, "-c", '. "$L/core.sh"\n' + script, "bash"] + list(args), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env=dict(env or os.environ, L=str(LIB)), stdin=subprocess.DEVNULL)
    if check and p.returncode != 0:
        raise AssertionError("bash failed (%d): %s" % (p.returncode, p.stderr.decode(errors="replace")))
    return p


class Temp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="core-py-test.")
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)


class TextioTest(Temp):
    def test_split_lines_like_awk(self):
        self.assertEqual(textio.split_lines(""), [])
        self.assertEqual(textio.split_lines("a\n"), ["a"])
        self.assertEqual(textio.split_lines("a"), ["a"])
        self.assertEqual(textio.split_lines("a\n\nb\n"), ["a", "", "b"])
        self.assertEqual(textio.split_lines("a\r\nb\r\n"), ["a\r", "b\r"])  # CR kept, as awk keeps it
        self.assertEqual(textio.split_lines("a\x0bb\x0cc d"), ["a\x0bb\x0cc d"])  # only \n splits

    def test_bytes_round_trip(self):
        raw = b"ok \xff\xfe caf\xc3\xa9 \xe2\x80\x94\n"
        f = self.path("x")
        with open(f, "wb") as fh:
            fh.write(raw)
        t = textio.read_text(f)
        self.assertIn("café", t)
        self.assertEqual(textio.encode(t), raw)

    def test_words_like_bash_ifs(self):
        self.assertEqual(textio.words("  a\tb\n c  "), ["a", "b", "c"])
        self.assertEqual(textio.words("a\rb\x0bc"), ["a\rb\x0bc"])
        self.assertEqual(textio.words(""), [])


class FsutilTest(Temp):
    def test_atomic_replace(self):
        f = self.path("rec")
        fsutil.atomic_replace(f, "a: 1\n")
        fsutil.atomic_replace(f, "a: 2\n")
        with open(f) as fh:
            self.assertEqual(fh.read(), "a: 2\n")
        self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
        self.assertEqual(os.listdir(self.tmp), ["rec"])

    def test_rewrite_is_never_seen_half_done(self):
        """By both writers, fsutil.rewrite and core.sh's: who has the file open keeps the whole old text."""
        old = "Jarvis session: old\n"
        for how in ("python", "bash"):
            with self.subTest(how):
                f = self.path("OPEN.%s.md" % how)
                write(f, old)
                os.chmod(f, 0o640)

                def change(path=f):
                    if how == "python":
                        return fsutil.rewrite(path, "Jarvis session: new — text\n")
                    return bash_fn('OPEN=$1; open_set "Jarvis session" "new — text" 2>/dev/null || echo refused', path)
                with open(f, encoding="utf-8") as reader:
                    change()
                    self.assertEqual(reader.read(), old)
                self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o640)
                with open(f, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), "Jarvis session: new — text\n")
                write(f, old)
                link = self.path("link.%s.md" % how)
                os.symlink(f, link)
                change(link)
                self.assertTrue(os.path.islink(link), "a link stays a link")
                with open(f, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), "Jarvis session: new — text\n")
                write(f, old)
                os.chmod(f, 0o440)
                if os.getuid():  # root writes a read-only file
                    if how == "python":
                        with self.assertRaises(PermissionError):
                            change()
                    else:
                        change()
                    with open(f, encoding="utf-8") as fh:
                        self.assertEqual(fh.read(), old, "a read-only file is left alone")
        self.assertEqual([n for n in os.listdir(self.tmp) if ".tmp." in n], [])

    def test_append_line(self):
        f = self.path("log")
        fsutil.append_line(f, "one")
        fsutil.append_line(f, "two")
        with open(f) as fh:
            self.assertEqual(fh.read(), "one\ntwo\n")


class LocksTest(Temp):
    def test_mkdir_lock(self):
        a = locks.MkdirLock(self.path("x.lock"), 30, tries=3, interval=0.01)
        self.assertTrue(a.acquire())
        b = locks.MkdirLock(self.path("x.lock"), 30, tries=3, interval=0.01)
        self.assertFalse(b.acquire(), "a fresh lock someone holds is not taken")
        a.release()
        self.assertFalse(os.path.exists(self.path("x.lock")))
        with b:
            self.assertTrue(os.path.isdir(self.path("x.lock")))
        self.assertFalse(os.path.exists(self.path("x.lock")))

    def test_mkdir_lock_stale(self):
        d = self.path("watch.pending.lock")
        os.mkdir(d)
        old = time.time() - 31
        os.utime(d, (old, old))
        p = locks.MkdirLock.pending(self.tmp)
        p.tries, p.interval = 2, 0.01
        self.assertTrue(p.acquire(), "pending_lock: 30 s old is stale")
        p.release()
        d = self.path("models.lock")
        os.mkdir(d)
        os.utime(d, (time.time() - 100, time.time() - 100))
        m = locks.MkdirLock.models(self.tmp)
        m.tries, m.interval = 2, 0.01
        self.assertFalse(m.acquire(), "models_lock: under 2 minutes is not stale")
        os.utime(d, (time.time() - 125, time.time() - 125))
        self.assertTrue(m.acquire(), "models_lock: past 2 minutes is stale")
        m.release()

    def test_a_stale_lock_that_cant_be_removed(self):
        """A file in it (Finder's .DS_Store): given up after the usual tries, not spun on for ever."""
        old = time.time() - 600
        for make in (locks.MkdirLock.pending, locks.MkdirLock.models):
            lk = make(self.tmp)
            lk.tries, lk.interval = 3, 0.01
            os.mkdir(lk.path)
            write(os.path.join(lk.path, ".DS_Store"))
            os.utime(lk.path, (old, old))
            with unittest.mock.patch.object(locks.os, "rmdir", side_effect=OSError(66, "not empty")) as rm:
                rm.side_effect = [OSError(66, "not empty")] * 10 + [KeyboardInterrupt]
                self.assertFalse(lk.acquire(), lk.path)

    def test_flock_excludes_perl_flock(self):
        lk = self.path("r.write-lock")
        ready = self.path("ready")
        p = subprocess.Popen(["perl", "-e", 'use Fcntl qw(:DEFAULT :flock); sysopen(my $l, $ARGV[0], O_RDWR | O_CREAT, 0600) or die;'
                              ' flock($l, LOCK_EX) or die; open(my $r, ">", $ARGV[1]); close $r; select(undef, undef, undef, 1.0);',
                              lk, ready])
        self.procs.append(p)
        end = time.monotonic() + 10
        while not os.path.exists(ready) and time.monotonic() < end:
            time.sleep(0.01)
        t = time.monotonic()
        with locks.FlockFile(lk):
            waited = time.monotonic() - t
        p.wait()
        self.assertGreater(waited, 0.5, "the Python flock waited for perl's")

    def test_no_lockf(self):
        src = (LIB / "jarvis_core/locks.py").read_text()
        self.assertIn("fcntl.flock(", src)
        self.assertNotIn("fcntl.lockf(", src)


RECORD = "run: t1\nbrief: handoffs/briefs/x.md\nzeta: keep me\nstate: running\nstate: dup\nempty:\nalpha: last\n"
CASES = [
    ("", [("state", "running")]),
    (RECORD, [("state", "merged"), ("ended", "123")]),
    (RECORD, [("empty", "now set"), ("zeta", "a\nb\nc")]),
    (RECORD, [("state", "x"), ("state", "y"), ("new", "")]),
    ("no newline at end", [("k", "v")]),
    ("a: 1\r\nb: 2\r\n", [("a", "9")]),
    ("café: —\n", [("k", "café · x")]),
]


class RecordsTest(Temp):
    def perl_write(self, state, run, need, ck, cv, pairs):
        flat = [x for kv in pairs for x in kv]
        p = bash_fn('STATE=$1; shift; . "$L/runs.sh"; run_write "$@"', state, run, need, ck, cv, *flat, check=False)
        return p.returncode

    def test_merge_matches_run_set_pl(self):
        for i, (start, pairs) in enumerate(CASES):
            a, b = self.path("a%d" % i), self.path("b%d" % i)
            for s in (a, b):
                os.makedirs(os.path.join(s, "runs"))
                with open(os.path.join(s, "runs", "r1"), "wb") as fh:
                    fh.write(textio.encode(start))
            self.assertEqual(self.perl_write(a, "r1", "0", "", "", pairs), 0)
            self.assertEqual(records.RecordStore(b).update("r1", pairs), records.OK)
            with open(os.path.join(a, "runs", "r1"), "rb") as x, open(os.path.join(b, "runs", "r1"), "rb") as y:
                self.assertEqual(y.read(), x.read(), "case %d" % i)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(b, "runs", "r1")).st_mode), 0o600)
            self.assertEqual(sorted(os.listdir(os.path.join(b, "runs"))), ["r1"], "no temp file left")

    def test_conditions_match_run_set_pl(self):
        for need, ck, cv, want in (("1", "", "", records.MISSING), ("0", "state", "running", records.OK),
                                   ("0", "state", "merged", records.CHANGED), ("0", "nokey", "", records.OK)):
            a, b = self.path("ca" + need + ck + cv), self.path("cb" + need + ck + cv)
            for s in (a, b):
                os.makedirs(os.path.join(s, "runs"))
                if need == "0":
                    with open(os.path.join(s, "runs", "r1"), "w") as fh:
                        fh.write(RECORD)
            got = records.RecordStore(b).update("r1", [("k", "v")], need=need == "1", if_key=ck, if_value=cv)
            self.assertEqual(got, want)
            self.assertEqual(self.perl_write(a, "r1", need, ck, cv, [("k", "v")]), want)

    def test_budget_folder_locks_under_its_name(self):
        r = records.RecordStore(self.tmp, "budget")
        r.update("t1", [("min", "5")])
        self.assertTrue(os.path.exists(self.path("run-locks", "budget", "t1.write-lock")))
        self.assertEqual(r.get("t1", "min"), "5")

    def test_get_matches_run_get(self):
        os.makedirs(self.path("runs"))
        with open(self.path("runs", "r1"), "w") as fh:
            fh.write(RECORD)
        r = records.RecordStore(self.tmp)
        for key in ("state", "empty", "zeta", "missing", "run"):
            want = bash_fn('STATE=$1; . "$L/runs.sh"; run_get r1 "$2"', self.tmp, key).stdout.decode()
            self.assertEqual(r.get("r1", key) + ("\n" if want else ""), want, key)
        with open(self.path("x"), "w") as fh:  # there to be read: only the name keeps it out
            fh.write(RECORD)
        self.assertEqual(r.get("../x", "state"), "")
        with self.assertRaises(ValueError):
            r.update("../x", [("k", "v")])
        self.assertFalse(records.run_ok("a/b") or records.run_ok("..") or records.run_ok(""))
        self.assertTrue(records.run_ok("hl-0123abcd%2.x_y"))

    def test_concurrent_with_bash_run_set(self):
        os.makedirs(self.path("runs"))
        with open(self.path("runs", "r1"), "w") as fh:
            fh.write("run: r1\nbrief: b.md\nunknown_key: kept\n")
        env = dict(os.environ, L=str(LIB))
        p = subprocess.Popen([BASH, "-c", '. "$L/core.sh"; STATE=$1; . "$L/runs.sh"; i=0\n'
                              'while [ $i -lt 200 ]; do i=$((i + 1)); run_set r1 "b$i" "v$i" || exit 1; done', "bash", self.tmp],
                             env=env, stdin=subprocess.DEVNULL)
        self.procs.append(p)
        r = records.RecordStore(self.tmp)
        for i in range(1, 201):
            self.assertEqual(r.update("r1", [("p%d" % i, "v%d" % i)]), records.OK)
        self.assertEqual(p.wait(), 0)
        lines = textio.read_lines(self.path("runs", "r1"))
        self.assertEqual(lines[:3], ["run: r1", "brief: b.md", "unknown_key: kept"])
        keys = {ln.split(": ", 1)[0] for ln in lines}
        lost = [k for k in ["b%d" % i for i in range(1, 201)] + ["p%d" % i for i in range(1, 201)] if k not in keys]
        self.assertEqual(lost, [], "no key lost")
        self.assertEqual(len(lines), 403)


OPEN_FIXTURES = [
    "# Open\nJarvis session: abc123 · claude/claude-opus-5-5\n\n## Running workers\n- 1 · claude/x · term t1 · b\n- 2\nnot an item\n## To-do\n- not running\n",
    "Jarvis session:   external · codex/gpt-6-astra\n## Running workers\n",
    "Jarvis session: <terminal id>\n",
    "Jarvis session:\n## Running workers (2)\n- x\n",
    "  Jarvis session: indented\nJarvis session: second\nJarvis session: third\n",
    "Jarvis session:\tt9\r\n## Running workers\r\n- crlf\r\n## Done\r\n- no\r\n",
    "Jarvis session: externally\n",
    "no session line\n## Running workersX\n- counted, as awk's prefix match counts it\n",
]


class OpenmdTest(Temp):
    def bash_open(self, path):
        out = bash_fn('OPEN=$1; printf "%s\\0" "$(jarvis_terminal)"; if jarvis_external; then printf "yes\\0"; else printf "no\\0"; fi; running_lines',
                      path, check=False).stdout.decode("utf-8", "surrogateescape")  # awk exits 2 on a missing file
        t, e, rl = out.split("\0", 2)
        return t, e == "yes", rl

    def test_matches_core_sh(self):
        for i, text in enumerate(OPEN_FIXTURES + [None]):
            f = self.path("OPEN%d.md" % i)
            if text is not None:
                with open(f, "w", encoding="utf-8") as fh:
                    fh.write(text)
            want = self.bash_open(f)
            got = (openmd.jarvis_terminal(f), openmd.jarvis_external(f), textio.join_lines(openmd.running_lines(f)))
            self.assertEqual(got, want, "fixture %d" % i)
        self.assertEqual(openmd.jarvis_terminal(self.path("OPEN0.md")), "abc123")
        self.assertTrue(openmd.jarvis_external(self.path("OPEN1.md")))


class LogsTest(Temp):
    def test_lines_match_bash(self):
        a, b = self.path("a"), self.path("b")
        bash_fn('STATE=$1; . "$L/runs.sh"; . "$L/watch.sh"\n'
                'audit close r1 "" terminal=t1 ok; audit stop hl-1 handoffs/briefs/x.md "pid=12 procstart=Mon_Dec_1_10:00:00_2026" TERM\n'
                'watch_log woke "handoff stall handoff"; watch_log cleared ""; watch_log auto "nudge"', a)
        logs.audit(b, "close", "r1", "", "terminal=t1", "ok")
        logs.audit(b, "stop", "hl-1", "handoffs/briefs/x.md", "pid=12 procstart=Mon_Dec_1_10:00:00_2026", "TERM")
        logs.watch_log(b, "woke", "handoff stall handoff")
        logs.watch_log(b, "cleared", "")
        logs.watch_log(b, "auto", ["nudge"])
        for name in ("audit.log", "watch.log"):
            want = textio.read_lines(os.path.join(a, name))
            got = textio.read_lines(os.path.join(b, name))
            self.assertEqual(len(got), len(want))
            for g, w in zip(got, want):
                self.assertTrue(STAMP.match(g) and STAMP.match(w), (g, w))
                self.assertEqual(STAMP.sub("T", g, 1), STAMP.sub("T", w, 1))

    def test_fixed_time(self):
        self.assertEqual(logs.audit_line("a", "r", "", "x=1", "ok", t=0), "1970-01-01T00:00:00Z a run=r brief=- x=1 result=ok")
        self.assertEqual(logs.watch_line("woke", "b a b", t=0), "1970-01-01T00:00:00Z\twoke\ta,b\t3")


class CksumTest(unittest.TestCase):
    def test_matches_cksum(self):
        exe = "/usr/bin/cksum" if os.access("/usr/bin/cksum", os.X_OK) else shutil.which("cksum")
        rnd = random.Random(20261206)
        inputs = [b"", b"a", b"abc", "café — ·".encode(), b"\xff\x00\n" * 7, bytes(range(256)) * 300]
        inputs += [bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 5000))) for _ in range(40)]
        for data in inputs:
            out = subprocess.run([exe], input=data, stdout=subprocess.PIPE, check=True).stdout.decode().split()
            self.assertEqual(cksum.cksum(data), "%s %s" % (out[0], out[1]), "%d bytes" % len(data))
        self.assertEqual(cksum.crc("1|x"), cksum.crc(b"1|x"))


class ContextTest(unittest.TestCase):
    def env(self, **kw):
        e = {"JARVIS_CORE_" + k: "" for k in context.CORE}
        e.update({"JARVIS_CORE_ROOT": "/r", "JARVIS_CORE_OPEN": "handoffs/OPEN.md", "JARVIS_CORE_ENVKEYS": "JARVIS_ROLE JARVIS_HOME ",
                  "JARVIS_STALL_MIN": "15", "JARVIS_FASTPATH": "trust  edit\nnudge", "JARVIS_BAD": "1x"})
        e.update(kw)
        return e

    def test_from_env(self):
        c = context.Context.from_env(self.env())
        self.assertEqual(c.open, "/r/handoffs/OPEN.md")
        self.assertEqual(c.state, "/r/handoffs/.jarvis")
        self.assertEqual(c.envkeys, ["JARVIS_ROLE", "JARVIS_HOME"])
        self.assertEqual(context.Context.from_env(self.env(JARVIS_CORE_OPEN="/abs/OPEN.x.md")).open, "/abs/OPEN.x.md")
        self.assertEqual(c.config.int("JARVIS_STALL_MIN"), 15)
        self.assertEqual(c.config.words("JARVIS_FASTPATH"), ["trust", "edit", "nudge"])
        self.assertFalse(c.config.has("JARVIS_CORE_ROOT"))
        self.assertIsNone(c.config.raw("JARVIS_NOPE"))
        with self.assertRaises(Die) as e:
            c.config.int("JARVIS_BAD")
        self.assertIn("JARVIS_BAD=1x", e.exception.msg)
        with self.assertRaises(Die):
            c.config.int("JARVIS_UNSET")

    def test_missing_core_env(self):
        e = self.env()
        del e["JARVIS_CORE_RUNNER"]
        with self.assertRaises(Die) as d:
            context.Context.from_env(e)
        self.assertEqual(d.exception.code, 2)
        self.assertIn("JARVIS_CORE_RUNNER", d.exception.msg)

    def test_bridge_env(self):
        e = {"PATH": "/bin", "JARVIS_CORE_ROOT": "/r", "JARVIS_CORE_DEPTH": "1", "JARVIS_CORE_ENVKEYS": "JARVIS_ROLE JARVIS_X",
             "JARVIS_ROLE": "worker", "JARVIS_X": "a\nb", "JARVIS_STALL_MIN": "15", "OTHER": "o"}
        self.assertEqual(bridge.bridge_env(e), {"PATH": "/bin", "JARVIS_ROLE": "worker", "JARVIS_X": "a\nb", "OTHER": "o"})


class MainTest(Temp):
    """__main__.py: the version gate, the context check, and the exit-code contract."""

    def harness(self, body, env):
        code = ("import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('jc_main', %r)\n"
                "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                "from jarvis_core import cli\n" % str(MAIN)) + body
        return subprocess.Popen([PY, "-I", "-B", "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL)

    def test_version_gate(self):
        code = ("import runpy, sys\nsys.version_info = (3, 8, 10, 'final', 0)\nsys.argv = [%r, 'selfcheck']\n"
                "runpy.run_path(%r, run_name='__main__')\n" % (str(MAIN), str(MAIN)))
        p = subprocess.run([PY, "-I", "-B", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((p.returncode, p.stderr.decode()), (2, "jarvis: python3 is 3.8; Jarvis needs 3.9 or newer\n"))

    def test_outside_bin_jarvis(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("JARVIS_CORE_")}
        p = subprocess.run([PY, "-I", "-B", "-X", "utf8", str(MAIN), "selfcheck"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stderr.decode(), "jarvis: the Python core runs through handoffs/bin/jarvis (no JARVIS_CORE_ROOT in its environment)\n")
        p = subprocess.run([PY, "-I", "-B", str(MAIN), "nope"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p.returncode, 2)
        self.assertIn("_core: no command nope", p.stderr.decode())

    def test_lead_commands_registered(self):
        root = self.path("r")
        os.makedirs(os.path.join(root, "handoffs/.jarvis"))
        env = {"PATH": "/usr/bin:/bin", "HOME": self.tmp}
        for k in context.CORE:
            env["JARVIS_CORE_" + k] = ""
        env.update(JARVIS_CORE_ROOT=root, JARVIS_CORE_ROOTP=root, JARVIS_CORE_OPEN="handoffs/OPEN.md", JARVIS_CORE_LIB=str(LIB),
                   JARVIS_LEAD_AGENT="agy", JARVIS_LEAD_MODEL="gemini-4-neon-high")
        p = subprocess.run([PY, "-I", "-B", str(MAIN), "lead-effective"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((p.returncode, p.stdout), (0, b"agy\0gemini-4-neon-high\0\0"), p.stderr)
        p = subprocess.run([PY, "-I", "-B", str(MAIN), "lead-effective", "--json"], env=env, stdout=subprocess.PIPE)
        self.assertEqual(json.loads(p.stdout)["source"], "primary")
        for argv, code in ((["lead-supervisor"], 2), (["lead-supervisor", "run"], 2), (["lead-supervisor", "rpc", "nope"], 2),
                           (["lead-supervisor", "rpc", "status"], 75), (["lead-supervisor", "recover"], 0),
                           (["lead-handover", "--status"], 0), (["lead-handover", "--bogus"], 2),
                           (["lead-handover", "--to", "claude"], 1), (["lead-prepare"], 2), (["lead-prepare", "bind"], 2),
                           (["lead-prepare", "check", "--request", "a" * 32], 0), (["lead-start", "--terminal", "t"], 0),
                           (["lead-start"], 2), (["lead-projection"], 0), (["lead-primary"], 0)):
            p = subprocess.run([PY, "-I", "-B", str(MAIN)] + argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               stdin=subprocess.DEVNULL)
            self.assertEqual(p.returncode, code, (argv, p.stdout, p.stderr))
        p = subprocess.run([PY, "-I", "-B", str(MAIN), "lead-handover", "--to", "claude"], env=dict(env, JARVIS_ROLE="worker"),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        self.assertEqual((p.returncode, b"JARVIS_ROLE=worker" in p.stderr), (1, True), "a worker never hands the lead over")
        p = subprocess.run([PY, "-I", "-B", str(MAIN), "lead-projection"], env=env, stdout=subprocess.PIPE)
        self.assertEqual(p.stdout, b"", "no owner state: jarvis.conf's lead, nothing projected")

    def test_lightweight_command_imports_only_its_dependencies(self):
        handoff_file = self.path("handoff.md")
        with open(handoff_file, "w") as fh:
            fh.write("# Test\n## Files\n- a.txt — modified\n## Checks run\nnone\n")
        code = ("import json, sys\n"
                "sys.path.insert(0, %r)\n"
                "from jarvis_core import cli\n"
                "before = sorted(n for n in sys.modules if n.startswith('jarvis_core.'))\n"
                "rc = cli.main(['handoff', 'files', %r])\n"
                "after = sorted(n for n in sys.modules if n.startswith('jarvis_core.'))\n"
                "print(json.dumps([before, after, rc]))\n" % (str(LIB), handoff_file))
        env = dict(os.environ)
        for key in context.CORE:
            env["JARVIS_CORE_" + key] = self.tmp
        p = subprocess.run([PY, "-I", "-B", "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        before, after, rc = json.loads(p.stdout.decode().splitlines()[-1])
        self.assertEqual(rc, 0)
        self.assertNotIn("jarvis_core.watch", before + after)
        self.assertNotIn("jarvis_core.merge", before + after)
        self.assertIn("jarvis_core.handoff", after)

    def test_preload_all_includes_every_package_module(self):
        code = ("import json, sys\n"
                "sys.path.insert(0, %r)\n"
                "from jarvis_core import cli\n"
                "cli.preload_all()\n"
                "print(json.dumps(sorted(n for n in sys.modules if n.startswith('jarvis_core.'))))\n" % str(LIB))
        p = subprocess.run([PY, "-I", "-B", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        loaded = set(json.loads(p.stdout.decode()))
        expected = {"jarvis_core." + path.stem for path in (LIB / "jarvis_core").glob("*.py")
                    if path.stem not in ("__init__", "__main__")}
        self.assertTrue(expected <= loaded, sorted(expected - loaded))

    def test_internal_error(self):
        env = dict(os.environ, JARVIS_CORE_ROOT=self.tmp)
        p = self.harness("def boom(argv): raise RuntimeError('kaboom\\nsecond line')\ncli.main = boom\nsys.exit(m.run(['boom', 'x']))\n", env)
        self.procs.append(p)
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 70)
        self.assertEqual(err.decode(), "jarvis: internal error in boom: RuntimeError: kaboom (details: handoffs/.jarvis/core-errors.log)\n")
        log = self.path("handoffs/.jarvis/core-errors.log")
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)
        with open(log) as fh:
            text = fh.read()
        self.assertIn("Traceback", text)
        self.assertIn("kaboom", text)
        self.assertIn("argv=['boom', 'x']", text)

    def test_keyboard_interrupt(self):
        p = self.harness("def k(argv): raise KeyboardInterrupt\ncli.main = k\nsys.exit(m.run(['w']))\n", dict(os.environ))
        self.procs.append(p)
        out, err = p.communicate(timeout=30)
        self.assertEqual((p.returncode, err), (130, b""))

    def test_restore_env(self):
        e = {"LC_CTYPE": "C.UTF-8", "JARVIS_CORE_LC_CTYPE": "u"}
        context.restore_env(e)
        self.assertNotIn("LC_CTYPE", e)
        e = {"LC_CTYPE": "C.UTF-8", "JARVIS_CORE_LC_CTYPE": "sC"}
        context.restore_env(e)
        self.assertEqual(e["LC_CTYPE"], "C")

    def test_sigterm(self):
        p = self.harness("import time\ndef w(argv):\n    print('ready', flush=True); time.sleep(30)\ncli.main = w\nsys.exit(m.run(['w']))\n",
                         dict(os.environ))
        self.procs.append(p)
        self.assertEqual(p.stdout.readline(), b"ready\n")
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=30)
        self.assertEqual((p.returncode, err), (143, b""))


class BinJarvisTest(Temp):
    """bin/jarvis → core_env → the core → _bridge, in a throwaway repo."""

    MULTI = 'line one\nline two "quoted" \'single\' $HOME ${JARVIS_MODEL:+--model "$JARVIS_MODEL"} `cmd` \\back'

    def setUp(self):
        Temp.setUp(self)
        self.repo = self.path("repo")
        os.makedirs(os.path.join(self.repo, "sub"))
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        shutil.copytree(str(TPL / "handoffs"), os.path.join(self.repo, "handoffs"))
        conf = os.path.join(self.repo, "handoffs/jarvis.conf")
        with open(conf) as fh:
            text = fh.read()
        text = text.replace("{{MAX_CLAUDE}}", "3").replace("{{AMBER}}", "50").replace("{{RED}}", "75")
        # a multi-line, quoted, $-holding agent command, as jarvis.conf may define one
        text += "\nJARVIS_HOST=fakeh\nJARVIS_AGENT_multi='%s'\nJARVIS_X_DOLLAR='$PATH and $(date)'\n" % self.MULTI.replace("'", "'\\''")
        with open(conf, "w") as fh:
            fh.write(text)
        os.makedirs(os.path.join(self.repo, "handoffs/bin/hosts"))
        with open(os.path.join(self.repo, "handoffs/bin/hosts/fakeh.sh"), "w") as fh:
            fh.write('fakeh_read() { printf "read:%s|" "$@"; printf "role=%s" "${JARVIS_ROLE:-}"; }\n'
                     'fakeh_spawn() { echo SPAWNED >> "$SPAWNED_FILE"; }\n')
        for d in ("home", "jh", "cc"):
            os.makedirs(self.path(d))
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": self.path("home"), "JARVIS_HOME": self.path("jh"),
                    "CLAUDE_CONFIG_DIR": self.path("cc"), "JARVIS_MODELS_REFRESH_H": "0", "LANG": "C",
                    "JARVIS_ROLE": "worker", "JARVIS_BRIEF": "handoffs/briefs/a b.md",
                    "JARVIS_FOO": "two\nlines $x 'q' \"dq\"", "OTHER_VAR": "a\nb $c",
                    "SPAWNED_FILE": self.path("spawned")}

    def jarvis(self, *args, env=None, cwd=None, runner="../handoffs/bin/jarvis"):
        return subprocess.run([BASH, runner] + list(args), cwd=cwd or os.path.join(self.repo, "sub"), env=env or self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)

    def capture(self):
        """bin/jarvis _core selfcheck with a python3 shim first on PATH: the argv and environment core_exec gives the core."""
        shim = self.path("shim")
        os.makedirs(shim)
        out = self.path("captured.json")
        with open(os.path.join(shim, "python3"), "w") as fh:
            fh.write('#!/bin/sh\nexec %s -I -c \'import json, os, sys; json.dump({"argv": sys.argv[1:], "env": dict(os.environ)}, '
                     'open(%s, "w"))\' "$@"\n' % (PY, json.dumps(out)))
        os.chmod(os.path.join(shim, "python3"), 0o755)
        env = dict(self.env, PATH=shim + os.pathsep + self.env["PATH"])
        self.caller = env
        p = self.jarvis("_core", "selfcheck", env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(out) as fh:
            return json.load(fh)

    def test_launch_and_snapshot(self):
        c = self.capture()
        argv, env = c["argv"], c["env"]
        self.assertEqual(argv[:4], ["-I", "-B", "-X", "utf8"])
        self.assertEqual(os.path.realpath(argv[4]), os.path.realpath(str(self.repo) + "/handoffs/bin/lib/jarvis_core/__main__.py"))
        self.assertEqual(argv[5:], ["selfcheck"])
        self.assertEqual(env["JARVIS_CORE_DEPTH"], "1")
        self.assertEqual(os.path.realpath(env["JARVIS_CORE_ROOT"]), os.path.realpath(self.repo))
        self.assertEqual(os.path.realpath(env["JARVIS_CORE_CALLER_PWD"]), os.path.realpath(os.path.join(self.repo, "sub")))
        self.assertEqual(os.path.realpath(env["JARVIS_CORE_RUNNER"]), os.path.realpath(os.path.join(self.repo, "handoffs/bin/jarvis")))
        self.assertEqual(env["JARVIS_CORE_HOST"], "fakeh")
        self.assertEqual(env["JARVIS_CORE_OPEN"], "handoffs/OPEN.md")
        for k in ("JARVIS_HOOK_IN", "JARVIS_M", "JARVIS_M_F", "JARVIS_LINK"):
            self.assertNotIn(k, env)
        # the snapshot: every setting as bash resolved it, values verbatim
        self.assertEqual(env["JARVIS_AGENT_multi"], self.MULTI)
        self.assertEqual(env["JARVIS_X_DOLLAR"], "$PATH and $(date)")
        want = bash_fn('. "$L/defaults.sh"; printf %s "$JARVIS_AGENT_claude"').stdout.decode()
        self.assertEqual(env["JARVIS_AGENT_claude"], want)
        self.assertIn("${JARVIS_MODEL:+", env["JARVIS_AGENT_claude"])
        self.assertEqual(env["JARVIS_STALL_MIN"], "15")
        self.assertEqual(env["JARVIS_FOO"], self.env["JARVIS_FOO"])
        cfg = context.Context.from_env(env).config
        self.assertEqual(cfg.int("JARVIS_WATCH_SEC"), 60)
        self.assertEqual(cfg.words("JARVIS_FASTPATH"), ["trust", "edit", "nudge"])
        # the bridge's environment is the caller's: its own JARVIS_* and nothing of the snapshot
        self.assertEqual(set(textio.words(env["JARVIS_CORE_ENVKEYS"])), {k for k in self.env if k.startswith("JARVIS_")})
        context.restore_env(env)  # as cli.main does first: the shim's python coerced LC_CTYPE too
        b = {k: v for k, v in bridge.bridge_env(env).items() if k not in BASH_OWN and not k.startswith("__")}
        self.assertEqual(b, self.caller)

    def test_selfcheck(self):
        p = self.jarvis("_core", "selfcheck")
        out = p.stdout.decode()
        self.assertEqual(p.returncode, 0, p.stderr.decode() + out)
        self.assertRegex(out, r"(?m)^python3: 3\.[0-9]+\.[0-9]+ at ")
        self.assertRegex(out, r"(?m)^config: [0-9]+ settings, the same in a fresh bash through the bridge \([0-9]+ ms\)$")
        self.assertTrue(out.endswith("selfcheck: ok\n"))
        self.assertEqual(p.stderr, b"")

    def test_selfcheck_catches_drift(self):
        # a jarvis.conf that appends to an inherited value resolves differently in the bridge's bash: said, exit 1
        with open(os.path.join(self.repo, "handoffs/jarvis.conf"), "a") as fh:
            fh.write('JARVIS_FOO="$JARVIS_FOO+"\n')
        p = self.jarvis("_core", "selfcheck")
        self.assertEqual(p.returncode, 1)
        self.assertIn("config: JARVIS_FOO differs", p.stdout.decode())
        self.assertEqual(p.stderr.decode(), "jarvis: selfcheck: 1 setting the bridge's bash resolves differently\n")

    def test_bridge_host(self):
        c = self.capture()
        ctx = context.Context.from_env(c["env"])
        br = bridge.Bridge(ctx, env=c["env"])
        rc, out, err = br.host("read", "t 1", "it's $x")
        self.assertEqual((rc, out, err), (0, "read:t 1|read:it's $x|role=worker", ""))
        with self.assertRaises(Die):
            br.host("spawn", "claude")
        rc, out, err = br.run("host", "spawn", "claude", "m", "high", "p", "n")
        self.assertEqual(rc, 1)
        self.assertEqual(err, "jarvis: _bridge host spawn: spawn stays in bash\n")
        self.assertFalse(os.path.exists(self.path("spawned")))
        rc, out, err = br.run("nope")
        self.assertEqual((rc, err), (1, "jarvis: _bridge: no nope\n"))
        for bad in ("PATH", "JARVIS_CORE_ROOT", "JARVIS_A;b", "JARVIS_"):
            rc, out, err = br.run("config", bad)
            self.assertEqual(rc, 1, bad)
        self.assertEqual(br.config(["JARVIS_AGENT_multi", "JARVIS_NOT_SET", "JARVIS_ROLE"]),
                         {"JARVIS_AGENT_multi": self.MULTI, "JARVIS_NOT_SET": None, "JARVIS_ROLE": "worker"})

    def test_no_recursion(self):
        p = self.jarvis("_core", "selfcheck", env=dict(self.env, JARVIS_CORE_DEPTH="1"))
        self.assertEqual((p.returncode, p.stderr.decode()), (1, "jarvis: internal: the Python core called back into itself (selfcheck)\n"))


def defaults_env():
    """JARVIS_TIER_* and JARVIS_MODELS_* as lib/defaults.sh sets them."""
    out = bash_fn('ROOT=/r; . "$L/defaults.sh"; for v in $(compgen -v JARVIS_TIER_) '
                  '$(compgen -v JARVIS_MODELS_); do printf "%s=%s\\0" "$v" "${!v}"; done').stdout.decode()
    return dict(kv.split("=", 1) for kv in out.split("\0") if kv)


def models_ctx(tmp, **config):
    """A Context on checkout tmp with config as its JARVIS_* snapshot."""
    env = {"JARVIS_CORE_" + k: "" for k in context.CORE}
    env.update({"JARVIS_CORE_ROOT": tmp, "JARVIS_CORE_OPEN": "handoffs/OPEN.md", "JARVIS_CORE_BASH": "/bin/bash",
                "JARVIS_CORE_RUNNER": os.path.join(tmp, "handoffs/bin/jarvis"), "JARVIS_CORE_DEPTH": "1",
                "JARVIS_CORE_ENVKEYS": "JARVIS_MODELS_REFRESH_H"})
    env.update(config)
    return context.Context.from_env(env)


class ModelsParseTest(unittest.TestCase):
    """models.py's parser and suggester (MODELS_AWK's parse/family/suggest/mapped/note)."""

    def test_parse_every_shape(self):
        want = {
            "claude-opus-5-5": ("claude-opus", "5.5", ""), "claude-haiku-5-5": ("claude-haiku", "5.5", ""),
            "claude-fable-5-1": ("claude-fable", "5.1", ""), "claude-opus-6": ("claude-opus", "6", ""),
            "gpt-6-astra": ("gpt-astra", "6", ""), "gpt-5.6-sol": ("gpt-sol", "5.6", ""),
            "gpt-5.6-luna": ("gpt-luna", "5.6", ""), "gpt-5.6-sol-high": ("gpt-sol", "5.6", "high"),
            "gemini-4-neon-high": ("gemini-neon", "4", "high"), "gemini-4-neon-xhigh": ("gemini-neon", "4", "xhigh"),
            "opencode/beam-free": ("beam-free", "", ""), "openrouter/anthropic/claude-sonnet-5-5": ("claude-sonnet", "5.5", ""),
            "a--b-1": ("a--b", "1", ""), "x-max-high": ("x-max", "", "high"), "7": ("", "7", ""), "": ("", "", ""),
        }
        for i, w in want.items():
            self.assertEqual(models.parse(i), w, i)
        # every id defaults.sh names parses to a family
        d = defaults_env()
        ids = [v for k, v in d.items() if k.startswith("JARVIS_TIER_")] + \
            [w for k, v in d.items() if k.startswith("JARVIS_MODELS_") and k[14:] in models.CLIS for w in v.split()]
        self.assertGreater(len(ids), 10)
        for i in ids:
            self.assertTrue(models.parse(i)[0], i)

    def test_newer(self):
        self.assertTrue(models.newer("6", "5.6"))
        self.assertTrue(models.newer("5.10", "5.9"))
        self.assertFalse(models.newer("5.6", "5.6.0"))
        self.assertFalse(models.newer("", "1"))
        self.assertTrue(models.newer("1", ""))

    def test_suggest_and_note_on_the_default_map(self):
        d = defaults_env()
        tm = models.TierMap.from_config(context.Config(d))
        self.assertEqual(tm.mapped("claude", "claude-opus-5-5"), "top, workhorse")
        self.assertEqual(tm.suggest("claude", "claude-opus-6"), "top,workhorse")
        self.assertEqual(tm.suggest("claude", "claude-sonnet-6"), "light")
        self.assertEqual(tm.suggest("claude", "claude-opus-4-8"), "")  # older
        self.assertEqual(tm.suggest("codex", "gpt-6.3-sol"), "workhorse")
        self.assertEqual(tm.suggest("codex", "gpt-6.3-sol-high"), "")  # another effort
        self.assertEqual(tm.suggest("agy", "gemini-5-neon-high"), "workhorse")
        self.assertEqual(tm.suggest("agy", "gemini-5-neon-low"), "")
        self.assertEqual(tm.suggest("opencode", "opencode/tidepool-free"), "free")
        for f in ("claude-fable-6", "CLAUDE-FABLE-5-1", "anthropic/claude-Fable-7", "opencode/fable"):
            self.assertEqual(tm.suggest("claude", f), "gated", f)
            self.assertEqual(tm.note("claude", f, "new"), "gated: jarvis fable allow")
        self.assertEqual(tm.note("codex", "gpt-6.3-sol", "new"), "new — suggest tier workhorse?")
        self.assertEqual(tm.note("codex", "gpt-6.3-sol", "seen"), "unmapped")
        self.assertEqual(tm.note("agy", "gemini-5-neon-low", "new"), "new — suggest ignore? (no mapped family)")
        self.assertEqual(tm.note("codex", "gpt-6.2-sol", "new"), "workhorse")

    def test_well_formed(self):
        self.assertEqual(models.well_formed(["a-1\tName", "bad id", "a-1", "", "-x", "x" * 101, "o/p@q:r+s"]), ["a-1", "o/p@q:r+s"])


class ModelsSeenTest(Temp):
    """models.seen: the fold, ignore (mark), the gone-once rewrite, and status's line."""

    def setUp(self):
        Temp.setUp(self)
        os.makedirs(self.path("handoffs/.jarvis"))
        self.ctx = models_ctx(self.tmp, JARVIS_MODELS_REFRESH_H="24", JARVIS_TIER_workhorse_codex="gpt-5.6-sol",
                              JARVIS_TIER_light_codex="gpt-5.6-terra")
        self.tm = models.TierMap.from_config(self.ctx.config)

    def seen(self, text=None):
        f = self.path("handoffs/.jarvis/models.seen")
        if text is not None:
            with open(f, "w") as fh:
                fh.write(text)
        with open(f) as fh:
            return fh.read()

    def listing(self, now, listed=None):
        lst = models.Listing()
        lst.now = now
        lst.listed = sorted({c for c, _ in now}) if listed is None else listed
        return lst

    def test_fold(self):
        tm = self.tm
        # a first listing is a quiet baseline: only a newer version of a mapped family is new
        rows = models.fold(tm, self.listing([("codex", "gpt-5.6-sol"), ("codex", "gpt-6-sol"), ("codex", "gpt-6-astra"),
                                             ("codex", "gpt-7-fable"), ("codex", "gpt-6-sol")]), [])
        self.assertEqual(rows, [("codex", "gpt-5.6-sol", "seen"), ("codex", "gpt-6-sol", "new"),
                                ("codex", "gpt-6-astra", "seen"), ("codex", "gpt-7-fable", "seen")])
        # later: anything unseen is new, a vanished id of a listed CLI is gone, a returning one seen again,
        # an unlisted CLI's rows (and malformed rows) kept as they were
        old = rows + [("codex", "gpt-old", "gone"), ("agy", "g-1", "new"), ("garbage", "", "")]
        rows = models.fold(tm, self.listing([("codex", "gpt-old"), ("codex", "gpt-6-sol"), ("codex", "brand-new"),
                                             ("codex", "gpt-5.6-terra")], listed=["codex"]), old)
        self.assertEqual(rows, [("codex", "gpt-old", "seen"), ("codex", "gpt-6-sol", "new"), ("codex", "brand-new", "new"),
                                ("codex", "gpt-5.6-terra", "seen"),
                                ("codex", "gpt-5.6-sol", "gone"), ("codex", "gpt-6-astra", "gone"), ("codex", "gpt-7-fable", "gone"),
                                ("agy", "g-1", "new"), ("garbage", "", "")])

    def test_mark_ignore_and_gone_once(self):
        self.seen("codex\ta\tnew\ncodex\tb\tgone\ncodex\ta\tnew\nodd line\n")
        self.assertEqual(models.mark(self.ctx, "codex", "a"), 0)
        self.assertEqual(self.seen(), "codex\ta\tseen\ncodex\tb\tgone\nodd line\t\t\n")
        self.assertEqual(models.mark(self.ctx, "agy", "z"), 0)
        self.assertTrue(self.seen().endswith("agy\tz\tseen\n"))
        self.assertFalse(os.path.exists(self.path("handoffs/.jarvis/models.lock")))
        out, err = self.capture(models.print_check, self.ctx, self.tm, self.listing([]))
        self.assertEqual(out, "gone: codex b\n")
        self.assertNotIn("\tgone", self.seen())
        # a held, fresh lock: mark says so and fails, models.seen untouched
        before = self.seen()
        os.mkdir(self.path("handoffs/.jarvis/models.lock"))
        real = locks.MkdirLock.models
        locks.MkdirLock.models = classmethod(lambda cls, st: cls(os.path.join(st, "models.lock"), 120, tries=2, interval=0.01,
                                                                 stale_each_try=True, stale_strict=True))
        try:
            out, err = self.capture(models.mark, self.ctx, "codex", "q")
        finally:
            locks.MkdirLock.models = real
        self.assertEqual(err, "jarvis models: handoffs/.jarvis/models.lock is held; try again\n")
        self.assertEqual(self.seen(), before)

    def capture(self, fn, *args):
        import io
        o, e = io.StringIO(), io.StringIO()
        so, se = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = o, e
        try:
            fn(*args)
        finally:
            sys.stdout, sys.stderr = so, se
        return o.getvalue(), e.getvalue()

    def status(self):
        calls = []

        class FakePopen:
            def __init__(self, argv, **kw):
                calls.append((argv, kw))
        real = models.subprocess.Popen
        models.subprocess.Popen = FakePopen
        try:
            out, err = self.capture(models.status_line, self.ctx)
        finally:
            models.subprocess.Popen = real
        return out, calls

    def test_status_line(self):
        checked = self.path("handoffs/.jarvis/models.checked")
        self.seen("codex\ta\tnew\ncodex\tb\tnew\nagy\tc\tgone\ngarbage\n\n")
        with unittest.mock.patch.dict(os.environ, {"JARVIS_CORE_DEPTH": "1"}):
            out, calls = self.status()
        self.assertEqual(out, "models: 2 new, 1 gone — jarvis models check\n")
        # no models.checked: a refresh through bin/jarvis, detached, without the core's own environment
        self.assertEqual(len(calls), 1)
        argv, kw = calls[0]
        self.assertEqual(argv, ["/bin/bash", self.ctx.runner, "models", "_refresh"])
        self.assertTrue(kw["start_new_session"])
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        self.assertEqual(kw["cwd"], self.tmp)
        self.assertFalse([k for k in kw["env"] if k.startswith("JARVIS_CORE_")])
        self.assertTrue(os.path.exists(checked))
        self.assertTrue(os.path.exists(self.path("handoffs/.jarvis/models.log")))
        # within JARVIS_MODELS_REFRESH_H: none
        self.seen("codex\ta\tgone\n")
        out, calls = self.status()
        self.assertEqual((out, calls), ("models: 1 gone — jarvis models check\n", []))
        # stale models.checked but models.lock present: none, and models.checked left as it was
        old = time.time() - 25 * 3600
        os.utime(checked, (old, old))
        os.mkdir(self.path("handoffs/.jarvis/models.lock"))
        self.seen("codex\ta\tseen\n")
        out, calls = self.status()
        self.assertEqual((out, calls), ("", []))
        self.assertLess(os.stat(checked).st_mtime, time.time() - 24 * 3600)
        os.rmdir(self.path("handoffs/.jarvis/models.lock"))
        out, calls = self.status()
        self.assertEqual(len(calls), 1)
        # 0 (or not a number): never
        os.utime(checked, (old, old))
        for h in ("0", "x"):
            self.ctx.config.values["JARVIS_MODELS_REFRESH_H"] = h
            out, calls = self.status()
            self.assertEqual(calls, [], h)


class ModelsRunTest(Temp):
    def test_timeout_stops_the_whole_group(self):
        pidf = self.path("child.pid")
        script = self.path("hang")
        with open(script, "w") as fh:
            fh.write('#!/bin/sh\necho first-id\nsleep 60 &\necho $! > "%s"\nwait\n' % pidf)
        os.chmod(script, 0o755)
        t = time.monotonic()
        out = models.run_listing([script], 1)
        self.assertLess(time.monotonic() - t, 10)
        self.assertEqual(out, "first-id\n")  # what it printed before the cut is kept
        with open(pidf) as fh:
            child = int(fh.read())
        for _ in range(50):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            os.kill(child, signal.SIGKILL)
            self.fail("the listing's own child outlived the timeout")
        self.assertEqual(models.run_listing([self.path("missing")], 1), "")


class ModelsBinTest(Temp):
    """jarvis models accept/ignore through bin/jarvis (core_exec): jarvis.conf before and after."""

    def setUp(self):
        Temp.setUp(self)
        self.repo = self.path("repo")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        shutil.copytree(str(TPL / "handoffs"), os.path.join(self.repo, "handoffs"))
        os.makedirs(os.path.join(self.repo, "handoffs/.jarvis"))
        self.conf = os.path.join(self.repo, "handoffs/jarvis.conf")
        for d in ("home", "jh", "cc", "nocli"):
            os.makedirs(self.path(d))
        mb = self.path("bin")
        os.makedirs(mb)
        for t in ("git", "jq", "perl", "python3"):
            c = shutil.which(t)
            if c:
                os.symlink(c, os.path.join(mb, t))
        # no agent CLI on PATH: nothing real is ever asked
        self.env = {"PATH": mb + ":/usr/bin:/bin:/usr/sbin:/sbin", "HOME": self.path("home"), "JARVIS_HOME": self.path("jh"),
                    "CLAUDE_CONFIG_DIR": self.path("cc"), "JARVIS_MODELS_REFRESH_H": "0", "LANG": "C"}

    def write_conf(self, text):
        with open(self.conf, "w") as fh:
            fh.write(text)

    def read_conf(self):
        with open(self.conf) as fh:
            return fh.read()

    def jarvis(self, *args):
        p = subprocess.run([BASH, "handoffs/bin/jarvis"] + list(args), cwd=self.repo, env=self.env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    BASE = ("JARVIS_MAX_CLAUDE=3\n# the tier map\n# JARVIS_TIER_top_codex=commented\n"
            "JARVIS_TIER_workhorse_codex=gpt-5.6-sol\nJARVIS_OTHER=1\nJARVIS_TIER_workhorse_codex=dup\n")

    def test_accept_goldens(self):
        self.write_conf(self.BASE)
        with open(os.path.join(self.repo, "handoffs/.jarvis/models.seen"), "w") as fh:
            fh.write("codex\tgpt-6-sol\tnew\n")
        rc, out, err = self.jarvis("models", "accept", "codex", "gpt-6-sol", "--tier", "workhorse")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out, "JARVIS_TIER_workhorse_codex=gpt-6-sol in handoffs/jarvis.conf (was dup)\n")
        self.assertEqual(self.read_conf(), "JARVIS_MAX_CLAUDE=3\n# the tier map\n# JARVIS_TIER_top_codex=commented\n"
                                           "JARVIS_TIER_workhorse_codex=gpt-6-sol\nJARVIS_OTHER=1\n")
        with open(os.path.join(self.repo, "handoffs/.jarvis/models.seen")) as fh:
            self.assertEqual(fh.read(), "codex\tgpt-6-sol\tseen\n")
        # new keys, several tiers, a file with no final newline, a local conf that overrides
        self.write_conf("JARVIS_MAX_CLAUDE=3")
        with open(os.path.join(self.repo, "handoffs/jarvis.local.conf"), "w") as fh:
            fh.write("  JARVIS_TIER_light_agy=mine\n")
        os.chmod(self.conf, 0o640)
        rc, out, err = self.jarvis("models", "accept", "agy", "gemini-5-neon-high", "--tier=top,light")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "JARVIS_TIER_top_agy=gemini-5-neon-high in handoffs/jarvis.conf\n"
                              "JARVIS_TIER_light_agy=gemini-5-neon-high in handoffs/jarvis.conf (was mine)\n")
        self.assertEqual(err, "note: agy gemini-5-neon-high isn't in the last listing (jarvis models); mapping it anyway\n"
                              "note: handoffs/jarvis.local.conf sets JARVIS_TIER_light_agy too, and wins for whoever uses it\n")
        self.assertEqual(self.read_conf(), "JARVIS_MAX_CLAUDE=3\nJARVIS_TIER_top_agy=gemini-5-neon-high\n"
                                           "JARVIS_TIER_light_agy=gemini-5-neon-high\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.conf).st_mode), 0o640, "jarvis.conf keeps its mode")

    def test_accept_refusals_leave_conf(self):
        self.write_conf(self.BASE)
        cases = [
            (("accept", "claude", "Claude-FABLE-6", "--tier", "top"), 1, "is Fable: never mapped to a tier"),
            (("accept", "claude", "anthropic/claude-fable-6", "--tier", "top"), 1, "jarvis fable allow"),
            (("accept", "codex", "gpt-6-sol", "--tier", "huge"), 2, "unknown tier 'huge'"),
            (("accept", "nope", "x", "--tier", "top"), 2, "unknown CLI 'nope'"),
            (("accept", "codex", "a b", "--tier", "top"), 2, "'a b' isn't a model id"),
            (("accept", "codex", "gpt-6-sol"), 2, "usage: jarvis models accept <cli> <model> --tier <top|workhorse|light|trivial|free>"),
            (("accept", "codex", "gpt-6-sol", "x", "--tier", "top"), 2, "usage: jarvis models accept"),
            (("ignore", "codex"), 2, "usage: jarvis models ignore <cli> <model>"),
            (("bogus",), 2, "usage: jarvis models [check | accept"),
        ]
        for args, code, msg in cases:
            rc, out, err = self.jarvis("models", *args)
            self.assertEqual(rc, code, args)
            self.assertIn(msg, err, args)
            self.assertEqual(self.read_conf(), self.BASE, args)
        rc, out, err = self.jarvis("models", "ignore", "agy", "gemini-5-neon-low")
        self.assertEqual((rc, out), (0, "ignored: agy gemini-5-neon-low (seen, not mapped)\n"))
        rc, out, err = self.jarvis("models")
        self.assertEqual((rc, out), (0, "no agent CLI found (looked for: claude codex opencode agy)\n"))


# lib/merge.sh's listed_files before the port, kept here as the reference the Python is held to
OLD_LISTED_FILES = r'''awk '/^## /{on = ($0 ~ /^## Files/); next} on && /^[[:space:]]*[-*] /' "$1" \
    | sed -E -e 's/^[[:space:]]*[-*][[:space:]]+//' -e 's/`//g' \
             -e 's/[[:space:]]+(—|–|--|-|\().*$//' -e 's/[[:space:]]+$//' \
    | grep -v '^path/relative' | grep -v '^$'
'''
HANDOFF_FIXTURES = [
    "# T\nstatus: done\nagent: claude claude-opus-5-5\nbrief: handoffs/briefs/x.md\n## Files\n"
    "- a.txt — created\n- b.txt – modified\n- c.txt -- deleted\n- d.txt - created\n- e.txt (new)\n"
    "- `f g.txt` — created\n- path/relative/to/repo — created\n-\n- \n\n* star.md — modified\n"
    "  - indented.md — x\n-\tnotab.md\n- it's.md\n- -dash.md — created\n- dir with space/x — created\n"
    "- café — not cut by the em dash without a blank—x\n- trailing.md   \n- crlf.md\r\n"
    "- a-b.md\n- ends-with -\n## Checks run\n- not.md — after the section\n",
    "status:   blocked  extra\nbrief:\n## Filesystem\n- counted.md\n## Files\n## Files\n- again.md\n",
    "no fields at all\n- loose.md\n",
    "",
]


class HandoffParseTest(Temp):
    """handoff.listed_files and handoff.field against the bash they replace (listed_files from
    lib/merge.sh before the port, field from lib/core.sh)."""

    def test_matches_bash(self):
        for i, text in enumerate(HANDOFF_FIXTURES):
            f = self.path("h%d.md" % i)
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(text)
            for loc in ("C", "en_US.UTF-8"):
                env = dict(os.environ, LC_ALL=loc)
                want = bash_fn(OLD_LISTED_FILES, f, env=env, check=False).stdout.decode("utf-8", "surrogateescape")
                self.assertEqual(textio.join_lines(handoff.listed_files(f)), want, "fixture %d, %s" % (i, loc))
            for key in ("status", "brief", "agent", "nope"):
                want = bash_fn('field "$1" "$2"', key, f).stdout.decode("utf-8", "surrogateescape")
                self.assertEqual(handoff.field(key, f) + ("\n" if want else ""), want, "fixture %d %s" % (i, key))
        self.assertEqual(handoff.listed_files(self.path("h0.md"))[:7],
                         ["a.txt", "b.txt", "c.txt", "d.txt", "e.txt", "f g.txt", "star.md"])
        self.assertIn("dir with space/x", handoff.listed_files(self.path("h0.md")))
        self.assertEqual(handoff.listed_files(self.path("missing.md")), [])
        self.assertEqual(handoff.field("status", self.path("missing.md")), "")

    def test_the_verifier_reads_the_same_files(self):
        """merge commits what merge --check --verify tests: + items count, fenced lines don't, whatever the nesting."""
        f, v = self.path("h.md"), verify_module()
        text = "# T\n## Files\n- a.py — modified\n+ b.py — modified\n````\n```\n- no.py — created\n```\n- no2.py\n````\n- c.py — created\n~~~\n- no3.py\n~~~\n"
        write(f, text)
        self.assertEqual(handoff.listed_files(f), ["a.py", "b.py", "c.py"])
        self.assertEqual([p for p, _ in v.parse_files(text, "handoffs/h.md")], ["a.py", "b.py", "c.py"])
        write(f, "## Files\n- a.py\n```\n- b.py\n")
        self.assertEqual(handoff.listed_files(f), ["a.py", "b.py"], "an unclosed fence hides nothing")

    def test_brief_of(self):
        f = self.path("h.md")
        for value in ("handoffs/briefs/x.md", "`handoffs/briefs/x.md`", "./handoffs/briefs/x.md (respawn)", "`./handoffs/briefs/x.md`"):
            write(f, "brief: %s\n" % value)
            self.assertEqual(handoff.brief_of(f), "handoffs/briefs/x.md", value)
        write(f, "brief:\n")
        self.assertEqual(handoff.brief_of(f), "")


def verify_module():
    spec = importlib.util.spec_from_file_location("jarvis_verify", str(TPL / "handoffs/bin/jarvis-verify.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ScopeUnitTest(Temp):
    def test_a_scope_heading_that_ends_the_brief(self):
        spec = importlib.util.spec_from_file_location("jarvis_scope", str(TPL / "handoffs/bin/jarvis-scope.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        b = self.path("b.md")
        write(b, "# x\n\n## Scope")
        with self.assertRaisesRegex(mod.Unknown, "no '- May touch:' row"):
            mod.scope_of(b, self.tmp)


class VerifyUnitTest(Temp):
    def test_the_timeout_message_leaves_out_the_lease_wait(self):
        mod = verify_module()
        v = mod.Verify(types.SimpleNamespace(root=self.path("."), bash=BASH))
        v.attempt = v.results = v.tree = self.path("a")
        os.mkdir(v.attempt)
        v.blocks = [{"n": 1, "body": "true\n", "class": "light", "timeout": 1}]
        v.save_result = lambda **kw: None

        def supervise(*args):
            time.sleep(1.1)  # the wait for the lease
            return None, "timeout", 0
        v.supervise = supervise
        with self.assertRaises(mod.Fail) as e, contextlib.redirect_stdout(io.StringIO()):
            v.run_checks()
        self.assertEqual((e.exception.code, e.exception.msg), (124, "check 1/1 timed out after 0s (timeout=1)"))


def git(repo, *args):
    return subprocess.run(["git", "-C", repo] + list(args), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout.decode("utf-8", "surrogateescape")


def git_repo(path):
    os.makedirs(path)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@example.invalid")
    git(path, "config", "user.name", "t")
    git(path, "config", "commit.gpgsign", "false")
    return path


def write(path, text="x\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class GitioTest(Temp):
    def setUp(self):
        Temp.setUp(self)
        self.repo = git_repo(self.path("repo"))
        for f in ("old.txt", "keep.txt", "plain-old.txt", "*.md"):
            write(os.path.join(self.repo, f), f + "\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")

    def test_changed_paths(self):
        r = self.repo
        names = ["a b.txt", "it's.md", "dir with space/x", "-dash.md", 'q"uote.md', "café.md", "tab\there.md"]
        for n in names:
            write(os.path.join(r, n))
        git(r, "mv", "old.txt", "new name.txt")               # staged rename: R  new\0old\0
        os.rename(os.path.join(r, "plain-old.txt"), os.path.join(r, "plain new.txt"))  # a plain mv: D + ??
        write(os.path.join(r, "keep.txt"), "changed\n")
        got = gitio.changed_paths(r)
        self.assertEqual(sorted(got), sorted(names + ["new name.txt", "plain-old.txt", "plain new.txt", "keep.txt"]))
        self.assertNotIn("old.txt", got)
        self.assertIn(("R ", "new name.txt", "old.txt"), gitio.status_entries(r))

    def test_tracked_ignored_stat_literal(self):
        r = self.repo
        write(os.path.join(r, ".gitignore"), "ign*\n")
        write(os.path.join(r, "ign.txt"))
        write(os.path.join(r, "*.md"), "changed\n")
        write(os.path.join(r, "x.md"))
        self.assertTrue(gitio.check_ignore(r, "ign.txt"))
        self.assertFalse(gitio.check_ignore(r, "keep.txt"))
        self.assertTrue(gitio.is_tracked(r, "*.md"))
        self.assertFalse(gitio.is_tracked(r, "x.md"))
        self.assertFalse(gitio.is_tracked(r, "-dash.md"))
        git(r, "add", "x.md")
        write(os.path.join(r, "x.md"), "changed\n")  # what *.md would match too, as a pattern
        st = gitio.diff_stat(r, ["*.md"])
        self.assertIn("*.md", st)
        self.assertIn("1 file changed", st)  # the literal *.md only, not every .md

    def test_branches_and_commit(self):
        r = self.repo
        self.assertEqual(gitio.default_branch(r), "main")
        self.assertEqual(gitio.current_branch(r), "main")
        self.assertEqual(gitio.remotes(r), [])
        self.assertEqual(gitio.catch_up(r), ("", ""))  # no upstream: nothing to do
        git(r, "checkout", "-q", "-b", "topic")
        git(r, "branch", "-q", "-m", "main", "master")
        self.assertEqual(gitio.default_branch(r), "master")
        write(os.path.join(r, "-dash.md"))
        write(os.path.join(r, "other.md"))
        self.assertTrue(gitio.add(r, ["-dash.md"]))
        self.assertTrue(gitio.commit(r, "subject", ["-dash.md"], "Co-Authored-By: X <m> worker"))
        self.assertEqual(git(r, "show", "--name-only", "--format=%B", "HEAD"),
                         "subject\n\nCo-Authored-By: X <m> worker\n\n\n-dash.md\n")
        self.assertEqual(gitio.head_short(r), git(r, "rev-parse", "--short", "HEAD").strip())
        git(r, "checkout", "-q", "--detach")
        self.assertEqual(gitio.current_branch(r), "")

    def test_empty_path_lists_touch_nothing(self):
        r = self.repo
        write(os.path.join(r, "keep.txt"), "changed\n")
        write(os.path.join(r, "bystander.txt"))
        head = git(r, "rev-parse", "HEAD")
        self.assertEqual(gitio.diff_stat(r, []), "")  # not the whole checkout's stat
        self.assertTrue(gitio.add(r, []))
        self.assertEqual(git(r, "status", "--porcelain"), " M keep.txt\n?? bystander.txt\n", "nothing staged")
        git(r, "add", "keep.txt")
        self.assertFalse(gitio.commit(r, "m", []), "not even what is staged")
        self.assertEqual(git(r, "rev-parse", "HEAD"), head)

    def test_catch_up(self):
        origin = self.path("origin.git")
        subprocess.run(["git", "clone", "-q", "--bare", self.repo, origin], check=True)
        r = self.repo
        git(r, "remote", "add", "origin", origin)
        git(r, "fetch", "-q", "origin")
        git(r, "branch", "-q", "-u", "origin/main")
        other = self.path("other")
        subprocess.run(["git", "clone", "-q", origin, other], check=True, stderr=subprocess.DEVNULL)
        for k in ("user.email", "user.name"):
            git(other, "config", k, "t")
        write(os.path.join(other, "theirs.txt"))
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "theirs")
        git(other, "push", "-q")
        self.assertEqual(gitio.catch_up(r), ("merge: fast-forwarded 1 commit(s) from origin/main first", ""))
        self.assertTrue(os.path.isfile(os.path.join(r, "theirs.txt")))
        write(os.path.join(other, "more.txt"))
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "more")
        git(other, "push", "-q")
        write(os.path.join(r, "mine.txt"))
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "mine")
        msg, err = gitio.catch_up(r)
        self.assertEqual(msg, "")
        self.assertIn("can't fast-forward to (1 on origin/main)", err)


class OpenmdDropTest(Temp):
    TEXT = ("# Open\n\n## Running workers\n- now · claude/x high · term t1 · handoffs/briefs/a.md · a\n"
            "- now · codex/y high · term t2 · handoffs/briefs/b.md · b\n## To-do\n- merge handoffs/a.md\n"
            "  - handoffs/briefs/a.md (an indented item stays)\nprose naming handoffs/briefs/a.md stays\n- last, no newline a.md")

    def test_drop_matches_open_drop(self):
        f = self.path("OPEN.md")
        g = self.path("OPEN.bash.md")
        for p in (f, g):
            write(p, self.TEXT)
        os.chmod(f, 0o640)
        self.assertTrue(openmd.drop(f, "handoffs/briefs/a.md"))
        self.assertTrue(openmd.drop(f, "a.md"))
        bash_fn('OPEN=$1; open_drop handoffs/briefs/a.md && open_drop a.md', g)
        with open(f, "rb") as a, open(g, "rb") as b:
            self.assertEqual(a.read(), b.read())
        with open(f, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "# Open\n\n## Running workers\n- now · codex/y high · term t2 · handoffs/briefs/b.md · b\n"
                             "## To-do\n  - handoffs/briefs/a.md (an indented item stays)\nprose naming handoffs/briefs/a.md stays\n")
        st = os.stat(f)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o640)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["OPEN.bash.md", "OPEN.md"])
        self.assertFalse(openmd.drop(self.path("none.md"), "x"))
        self.assertFalse(os.path.exists(self.path("none.md")))


class MergeUnitTest(Temp):
    def test_log_file(self):
        self.assertEqual(merge.log_file(models_ctx(self.tmp), "2026-12"), "handoffs/log/2026-12.md")
        self.assertEqual(merge.log_file(models_ctx(self.tmp, JARVIS_OWNER=""), "2026-12"), "handoffs/log/2026-12.md")
        self.assertEqual(merge.log_file(models_ctx(self.tmp, JARVIS_OWNER="ana"), "2026-12"), "handoffs/log/2026-12.ana.md")
        want = bash_fn('H=handoffs; . "$L/status.sh"; log_file 2026-12', env=dict(os.environ, JARVIS_OWNER="ana")).stdout.decode()
        self.assertEqual(want, "handoffs/log/2026-12.ana.md")

    def test_newline_in_a_listed_path_is_refused(self):
        repo = git_repo(self.path("repo"))
        write(os.path.join(repo, "handoffs/h.md"), "# H\nstatus: done\n## Files\n- a.txt\n")
        ctx = models_ctx(repo, JARVIS_PUSH="1")
        real = handoff.listed_files
        handoff.listed_files = lambda p: ["a.txt", "two\nlines.txt"]
        try:
            with self.assertRaises(Die) as e:
                merge.cmd_merge(ctx, ["handoffs/h.md"])
        finally:
            handoff.listed_files = real
        self.assertIn("a path with a newline in it", e.exception.msg)
        self.assertEqual(e.exception.code, 1)


class MergeBinTest(Temp):
    """jarvis merge through bin/jarvis (core_exec): refusals, exit codes, and a clean merge of awkward names."""

    def setUp(self):
        Temp.setUp(self)
        self.repo = git_repo(self.path("repo"))
        shutil.copytree(str(TPL / "handoffs"), os.path.join(self.repo, "handoffs"))
        os.makedirs(os.path.join(self.repo, "handoffs/.jarvis"))
        write(os.path.join(self.repo, "old.txt"))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        for d in ("home", "jh", "cc"):
            os.makedirs(self.path(d))
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": self.path("home"), "JARVIS_HOME": self.path("jh"),
                    "CLAUDE_CONFIG_DIR": self.path("cc"), "JARVIS_MODELS_REFRESH_H": "0", "LANG": "C", "JARVIS_HOST": "none",
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
                    "GIT_COMMITTER_EMAIL": "t@example.invalid"}

    def jarvis(self, *args, **env):
        p = subprocess.run([BASH, "handoffs/bin/jarvis"] + list(args), cwd=self.repo, env=dict(self.env, **env),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout.decode("utf-8", "surrogateescape"), p.stderr.decode("utf-8", "surrogateescape")

    def handoff(self, name, files, status="done"):
        write(os.path.join(self.repo, "handoffs", name),
              "# Awkward names\nstatus: %s\nagent: codex gpt-5.6-sol\n## Files\n%s" % (status, "".join("- %s — x\n" % f for f in files)))
        return "handoffs/" + name

    def test_refusals(self):
        head = git(self.repo, "rev-parse", "HEAD")
        write(os.path.join(self.repo, "a.txt"))
        ho = self.handoff("h.md", ["a.txt"])
        cases = [
            (["merge"], 1, "jarvis: usage: jarvis merge <handoffs/file.md>"),
            (["merge", "handoffs/nope.md"], 1, "jarvis: usage: jarvis merge"),
            (["merge", ho, "--outcome", "bogus"], 1, "jarvis: --outcome bogus: give clean, corrected, escalated or respawned"),
            (["merge", ho, "--outcome", "corrected"], 1, "jarvis: --outcome corrected needs --reason checks|scope|logic|other"),
            (["merge", ho, "--outcome", "clean", "--reason", "checks"], 1, "jarvis: --reason goes only with --outcome corrected"),
            (["merge", ho, "--outcome", "corrected", "--reason", "x"], 1, "jarvis: --reason x: give checks, scope, logic or other"),
            (["merge", ho, "--verify"], 2, "jarvis merge: --verify goes with --check: jarvis merge <handoff> --check --verify"),
            (["merge", ho, "--check", "--reuse"], 2, "jarvis merge: --reuse goes with --check --verify"),
            (["merge", ho, "--check", "--verify", "--keep-open"], 2, "jarvis merge: --keep-open is for a merge; --check --verify commits nothing"),
            (["merge", "handoffs/nope.md", "--check", "--verify"], 2, "jarvis merge: usage: jarvis merge <handoffs/file.md> --check --verify"),
        ]
        for args, code, err in cases:
            rc, out, e = self.jarvis(*args)
            self.assertEqual(rc, code, (args, out, e))
            self.assertTrue(e.startswith(err), (args, e))
        rc, out, e = self.jarvis("merge", ho, "--check", "--verify", "--reuse", JARVIS_REUSE_MAX_AGE="soon")
        self.assertEqual((rc, e), (2, "jarvis merge: JARVIS_REUSE_MAX_AGE takes whole seconds (0 = never reuse), not 'soon'\n"))
        blocked = self.handoff("hb.md", ["a.txt"], status="blocked")
        rc, out, e = self.jarvis("merge", blocked, "--no-push")
        self.assertEqual((rc, e), (1, "jarvis: status is blocked — answer its questions first\n"))
        empty = os.path.join(self.repo, "handoffs/he.md")
        write(empty, "# E\nstatus: done\n## Files\n- path/relative/to/repo — created\n")
        self.assertEqual(self.jarvis("merge", "handoffs/he.md")[2], "jarvis: handoffs/he.md lists no files under ## Files\n")
        bad = self.handoff("hx.md", ["a.txt", "unchanged.txt"])
        rc, out, e = self.jarvis("merge", bad, "--check")
        self.assertEqual(rc, 1)
        self.assertIn("  ✗ listed but not changed: unchanged.txt\n", out)
        rc, out, e = self.jarvis("merge", bad, "--no-push")
        self.assertEqual((rc, e), (1, "jarvis: file list doesn't match git status — send it back, or --force\n"))
        # a contributor never commits on the default branch, nor on a detached HEAD
        write(os.path.join(self.repo, "handoffs/jarvis.local.conf"), "JARVIS_ROLE=contributor\n")
        rc, out, e = self.jarvis("merge", ho, "--no-push", JARVIS_OWNER="ana")
        self.assertEqual((rc, e), (1, "jarvis: contributor Jarvis: never commit on main. Start a branch first: git switch -c ana/<topic> origin/main\n"))
        git(self.repo, "checkout", "-q", "--detach")
        rc, out, e = self.jarvis("merge", ho, "--no-push")
        self.assertEqual((rc, e), (1, "jarvis: contributor Jarvis: HEAD is detached. Start a branch first: git switch -c <name>/<topic> origin/main\n"))
        write(os.path.join(self.repo, "handoffs/jarvis.local.conf"), "JARVIS_ROLE=boss\n")
        rc, out, e = self.jarvis("merge", ho, "--no-push")
        self.assertEqual((rc, e), (1, "jarvis: JARVIS_ROLE=boss in handoffs/jarvis.local.conf: give lead or contributor\n"))
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head, "no refusal committed anything")
        for h in (ho, blocked, bad):
            self.assertTrue(os.path.isfile(os.path.join(self.repo, h)), h)

    def test_awkward_names(self):
        r = self.repo
        names = ["a b.txt", "it's.md", "dir with space/x", "-dash.md", "café *.md"]
        for n in names:
            write(os.path.join(r, n))
        git(r, "mv", "old.txt", "new name.txt")
        write(os.path.join(r, "bystander.txt"))
        ho = self.handoff("hw.md", names + ["new name.txt", "old.txt"])
        rc, out, e = self.jarvis("merge", ho, "--check")
        self.assertEqual((rc, e), (0, ""), out)
        self.assertNotIn("✗", out)
        self.assertIn("  other changes in the checkout (another worker's, or missing from this list):\n    bystander.txt\n", out)
        self.assertIn("   new: a b.txt (1 lines)\n", out)
        self.assertIn("   new: -dash.md (1 lines)\n", out)
        rc, out, e = self.jarvis("merge", ho, "--no-push", "--outcome", "clean")
        self.assertEqual((rc, e), (0, ""), out)
        sha = git(r, "rev-parse", "--short", "HEAD").strip()
        self.assertIn("merged %s · 7 files · not pushed · OPEN.md updated in the same commit\n" % sha, out)
        got = git(r, "-c", "core.quotepath=false", "show", "--name-status", "-z", "--format=", "HEAD").split("\0")
        self.assertEqual(sorted(x for x in got if x and not x.isupper() and not x.startswith("R")),
                         sorted(names + ["new name.txt", "old.txt", "handoffs/merged/hw.md"]))  # OPEN.md: unchanged, so not in it
        self.assertEqual(git(r, "status", "--porcelain", "--", ".", ":!handoffs/.jarvis"), "?? bystander.txt\n")
        self.assertIn("Co-Authored-By: Codex <gpt-5.6-sol> worker", git(r, "log", "-1", "--format=%B"))
        with open(os.path.join(r, "handoffs/.jarvis/audit.log")) as fh:
            self.assertRegex(fh.read(), r"merge-outcome run=- brief=- outcome=clean reason=- result=%s\n" % sha)

    def test_git_mv_then_a_new_file_at_the_old_path(self):
        r = self.repo
        git(r, "mv", "old.txt", "new.txt")
        write(os.path.join(r, "old.txt"), "a new file where the old one was\n")
        write(os.path.join(r, "bystander.txt"))
        ho = self.handoff("hm.md", ["new.txt", "old.txt"])
        rc, out, e = self.jarvis("merge", ho, "--check")
        self.assertEqual((rc, e), (0, ""), out)
        rc, out, e = self.jarvis("merge", ho, "--no-push")
        self.assertEqual((rc, e), (0, ""), out)
        self.assertEqual(git(r, "show", "--no-renames", "--name-status", "--format=", "HEAD"),
                         "A\thandoffs/merged/hm.md\nA\tnew.txt\nM\told.txt\n")
        self.assertEqual(git(r, "show", "HEAD:old.txt"), "a new file where the old one was\n")
        self.assertEqual(git(r, "status", "--porcelain", "--", ".", ":!handoffs/.jarvis"), "?? bystander.txt\n")

    def test_git_rm_and_a_name_that_is_no_file(self):
        """Neither is on disk or in the index, which git add refuses: the merge still commits the rest."""
        r = self.repo
        write(os.path.join(r, "dir/x.txt"))
        git(r, "add", "dir")
        git(r, "commit", "-q", "-m", "dir")
        git(r, "rm", "-q", "-r", "old.txt", "dir")
        write(os.path.join(r, "a.txt"))
        ho = self.handoff("hr.md", ["old.txt", "dir/x.txt", "a.txt"])
        rc, out, e = self.jarvis("merge", ho, "--no-push")
        self.assertEqual((rc, e), (0, ""), out)
        self.assertEqual(git(r, "show", "--no-renames", "--name-status", "--format=", "HEAD"),
                         "A\ta.txt\nD\tdir/x.txt\nA\thandoffs/merged/hr.md\nD\told.txt\n")
        write(os.path.join(r, "b.txt"))
        ho = self.handoff("ht.md", ["b.txt", "typo.txt"])
        rc, out, e = self.jarvis("merge", ho, "--no-push")
        self.assertEqual((rc, os.path.isfile(os.path.join(r, ho))), (1, True), "refused without --force, the handoff where it was")
        rc, out, e = self.jarvis("merge", ho, "--no-push", "--force")
        self.assertEqual((rc, e), (0, ""), out)
        self.assertIn("merge: not committed (no such file): typo.txt\n", out)
        self.assertEqual(git(r, "show", "--no-renames", "--name-status", "--format=", "HEAD"), "A\tb.txt\nA\thandoffs/merged/ht.md\n")
        self.assertEqual(git(r, "status", "--porcelain", "--", ".", ":!handoffs/.jarvis"), "")

    def test_mv_then_git_add_n(self):
        r = self.repo
        os.rename(os.path.join(r, "old.txt"), os.path.join(r, "new.txt"))
        git(r, "add", "-N", "new.txt")
        ho = self.handoff("hn.md", ["old.txt", "new.txt"])
        rc, out, e = self.jarvis("merge", ho, "--no-push")
        self.assertEqual((rc, e), (0, ""), out)
        self.assertEqual(git(r, "show", "--no-renames", "--name-status", "--format=", "HEAD"),
                         "A\thandoffs/merged/hn.md\nA\tnew.txt\nD\told.txt\n")

    def test_a_refused_commit_says_how_to_go_on(self):
        r = self.repo
        write(os.path.join(r, "a.txt"))
        hook = os.path.join(r, ".git/hooks/pre-commit")
        write(hook, "#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)
        rc, out, e = self.jarvis("merge", self.handoff("hc.md", ["a.txt"]), "--no-push")
        self.assertEqual(rc, 1)
        self.assertTrue(e.endswith("jarvis: commit failed. The handoff has moved to handoffs/merged/hc.md: once that is fixed, "
                                   "merge it from there: handoffs/bin/jarvis merge handoffs/merged/hc.md\n"), e)
        os.unlink(hook)
        rc, out, e = self.jarvis("merge", "handoffs/merged/hc.md", "--no-push")
        self.assertEqual((rc, e), (0, ""), out)
        self.assertEqual(git(r, "show", "--name-status", "--format=", "HEAD"), "A\ta.txt\nA\thandoffs/merged/hc.md\n")

    def test_ignored_handoffs_and_only_a_git_mv_source(self):
        r = self.repo
        git(r, "rm", "-r", "-q", "--cached", "handoffs")
        git(r, "commit", "-q", "-m", "handoffs kept local")
        with open(os.path.join(r, ".git/info/exclude"), "a") as fh:
            fh.write("handoffs/\n")
        git(r, "mv", "old.txt", "new.txt")
        write(os.path.join(r, "bystander.txt"))
        ho = self.handoff("hz.md", ["old.txt"])
        rc, out, e = self.jarvis("merge", ho, "--no-push")
        self.assertEqual((rc, e), (0, ""), out)
        self.assertIn("merge: not committed (git-ignored): handoffs/merged/hz.md", out)
        self.assertEqual(git(r, "show", "--no-renames", "--name-status", "--format=", "HEAD"), "D\told.txt\n")
        # nothing to git add, and no bare `git add -A --` across the checkout: the bystander stays untracked
        self.assertEqual(git(r, "status", "--porcelain"), "A  new.txt\n?? bystander.txt\n")


# ---------------------------------------------------------------- P3: procs.py and runs.py

# lib/runs.sh's run_resolve, runs_of and brief_runs as they were before P3 moved them here
OLD_RUNS = r'''
run_resolve() {
  local f m="" n=0
  run_ok "$1" && [ ! -f "$RUNS/$1" ] || { printf '%s\n' "$1"; return 0; }
  for f in "$RUNS/$1"*; do
    [ -f "$f" ] || continue
    case ${f##*/} in .*) continue ;; esac
    m="$m ${f##*/}"; n=$((n + 1))
  done
  [ "$n" -le 1 ] || die "$1 starts $n runs:$m; give more of the id"
  m=${m# }
  printf '%s\n' "${m:-$1}"
}
runs_of() {
  local b=$1 s=${2:-}
  set -- "$RUNS"/*
  [ -f "$1" ] || return 0
  awk -v b="$b" -v s="$s" '
    FNR == 1 { n++; f[n] = FILENAME; sub(/.*\//, "", f[n]) }
    index($0, "brief: ") == 1 { br[n] = substr($0, 8) }
    index($0, "state: ") == 1 { st[n] = substr($0, 8) }
    index($0, "spawned: ") == 1 { sp[n] = substr($0, 10) + 0 }
    END { for (i = 1; i <= n; i++) if (br[i] == b && (s == "" || st[i] == s)) print sp[i] + 0, f[i] }' "$@" \
    | sort -n | awk '{print $2}'
}
brief_runs() {
  { runs_of "$1" running
    brief_terminal "$1"
    running_lines | awk -v b="$1" '{n = split($0, f, " · "); for (i = 1; i <= n; i++) if (f[i] == b) print}' \
      | sed -n 's/.*· term \([^ ]*\) ·.*/\1/p'
  } | awk 'NF && !seen[$0]++' | while read -r r; do
    case "$(run_get "$r" state)" in ""|running) echo "$r" ;; esac
  done
}
'''
# the bash modules sourced in the checkout $1 (cd'd into), with STATE/RUNS/OPEN/H as bin/jarvis sets them
RUNS_PRELUDE = 'cd "$1" || exit 1; shift; H=handoffs; STATE=handoffs/.jarvis; OPEN=handoffs/OPEN.md; . "$L/runs.sh"; ' \
               '. "$L/host-headless.sh"; . "$L/leftovers.sh"\n'
C_ENV = dict(os.environ, LC_ALL="C")


def runs_ctx(root, host="fakeh", lib=None, **config):
    cfg = {"JARVIS_STOP_GRACE": "0", "JARVIS_REAP": "1"}
    cfg.update(config)
    return context.Context(root, os.path.realpath(root), "handoffs/OPEN.md", host, "lead", "", os.path.join(root, "jh"),
                           os.path.join(root, "cc"), BASH, os.path.join(root, "handoffs/bin/jarvis"), root,
                           lib or str(LIB), [], context.Config(cfg))


def audit_lines(state):
    try:
        with open(os.path.join(state, "audit.log")) as fh:
            return [STAMP.sub("T", line.rstrip("\n"), 1) for line in fh]
    except FileNotFoundError:
        return []


TERM_TRAP = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)"


class ProcTemp(Temp):
    def tearDown(self):
        Temp.tearDown(self)
        for p in self.procs:
            if p.stdout:
                p.stdout.close()

    def spawn(self, *argv, ready=False, **kw):
        """A child of this test, stopped by PID in tearDown; ready: wait for its first line."""
        p = subprocess.Popen(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if ready else subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **kw)
        self.procs.append(p)
        if ready:
            self.assertEqual(p.stdout.readline().strip(), b"ready")
        for _ in range(50):
            if procs.lstart_of(p.pid):
                break
            time.sleep(0.02)
        return p


class ProcsTest(ProcTemp):
    def test_lstart_parity(self):
        p = self.spawn("sleep", "30")
        st = procs.lstart_of(p.pid)
        self.assertRegex(st, r"^[A-Z][a-z]{2}_[A-Z][a-z]{2}_[0-9]{1,2}_[0-9]{2}:[0-9]{2}:[0-9]{2}_[0-9]{4}$")
        self.assertEqual(st, bash_fn('. "$L/runs.sh"; lstart_of "$1"', str(p.pid)).stdout.decode().strip())
        self.assertEqual(procs.proc_info(p.pid), {"uid": os.getuid(), "start": st})
        self.assertTrue(procs.same_proc(p.pid, st))
        self.assertTrue(procs.same_proc(str(p.pid), st, uid=os.getuid()))
        self.assertFalse(procs.same_proc(p.pid, st, uid=os.getuid() + 1), "another UID's process is never ours")
        self.assertFalse(procs.same_proc(p.pid, "Mon_Jan_1_00:00:00_2001"))
        self.assertFalse(procs.same_proc(p.pid, ""))
        for bad in ("", "abc", "-1", "12 34"):
            self.assertEqual(procs.lstart_of(bad), "")
            self.assertIsNone(procs.proc_info(bad))
        p.kill()
        p.wait()
        self.assertEqual(procs.lstart_of(p.pid), "")
        self.assertFalse(procs.same_proc(p.pid, st))

    def test_zombie_is_gone(self):
        p = self.spawn("sleep", "30")
        st = procs.lstart_of(p.pid)
        os.kill(p.pid, signal.SIGKILL)  # our own child, not reaped yet: a zombie
        for _ in range(100):
            if procs.lstart_of(p.pid) == "":
                break
            time.sleep(0.02)
        self.assertEqual(procs.lstart_of(p.pid), "")
        self.assertEqual(bash_fn('. "$L/runs.sh"; lstart_of "$1"', str(p.pid)).stdout, b"")
        self.assertFalse(procs.same_proc(p.pid, st))
        p.wait()

    def test_start_epoch_and_after_end(self):
        st = procs.lstart_of(os.getpid())
        e = procs.start_epoch(st)
        self.assertEqual(e, int(bash_fn('. "$L/runs.sh"; start_epoch "$1"', st).stdout))
        fixed = "Sun_Dec_6_17:27:00_2026"
        self.assertEqual(procs.start_epoch(fixed), 1796578020)
        self.assertEqual(int(bash_fn('. "$L/runs.sh"; start_epoch "$1"', fixed).stdout), 1796578020)
        self.assertIsNone(procs.start_epoch("bogus"))
        self.assertIsNone(procs.start_epoch(""))
        self.assertFalse(procs.after_end(st, str(e - 60)), "60 s after the end is still the run's")
        self.assertTrue(procs.after_end(st, str(e - 61)))
        self.assertFalse(procs.after_end(st, str(e)))
        for end in ("", "12a", " 12", "-5", "1.5"):
            self.assertFalse(procs.after_end(st, end), end)
        self.assertFalse(procs.after_end("bogus", "1"))

    def test_ancestors(self):
        p = self.spawn("sleep", "30")
        a = procs.ancestors()
        self.assertIn(os.getpid(), a)
        self.assertIn(os.getppid(), a)
        self.assertNotIn(1, a)
        self.assertNotIn(p.pid, a)
        b = procs.ancestors(p.pid)
        self.assertTrue({p.pid, os.getpid()} <= b)

    def test_signal_procs_refuses(self):
        state = self.path("state")
        p = self.spawn("sleep", "30")
        st = procs.lstart_of(p.pid)
        me = procs.lstart_of(os.getpid())
        procs.signal_procs(state, "TERM", [(str(p.pid), "Mon_Jan_1_00:00:00_2001", "s1", "-")], "run1", "b.md")
        procs.signal_procs(state, "KILL", ["%d %s s2 busy" % (os.getpid(), me)], "run1", "")
        procs.signal_procs(state, "KILL", ["%d %s" % (os.getppid(), procs.lstart_of(os.getppid()))], "run1", "")
        procs.signal_procs(state, "TERM", ["1 x", "abc y", ""], "run1", "b.md")
        procs.signal_procs(state, "TERM", [(str(p.pid), st)], "run1", "b.md", protect={p.pid})
        procs.signal_procs(state, "TERM", [(str(p.pid), st)], "run1", "b.md", protect=set())  # protect given: not the default
        self.assertEqual(p.wait(timeout=10), -signal.SIGTERM)
        pp = os.getppid()
        self.assertEqual(audit_lines(state), [
            "T signal run=run1 brief=b.md pid=%d procstart=Mon_Jan_1_00:00:00_2001 result=skipped: no longer that process" % p.pid,
            "T signal run=run1 brief=- pid=%d procstart=%s result=skipped: this command or one above it" % (os.getpid(), me),
            "T signal run=run1 brief=- pid=%d procstart=%s result=skipped: this command or one above it" % (pp, procs.lstart_of(pp)),
            "T signal run=run1 brief=b.md pid=1 procstart=x result=skipped: no longer that process",
            "T signal run=run1 brief=b.md pid=abc procstart=y result=skipped: no longer that process",
            "T signal run=run1 brief=b.md pid=%d procstart=%s result=skipped: this command or one above it" % (p.pid, st),
            "T signal run=run1 brief=b.md pid=%d procstart=%s result=TERM sent" % (p.pid, st)])

    def test_reap_left(self):
        state = self.path("state")
        p1 = self.spawn("sleep", "30")
        p2 = self.spawn(PY, "-I", "-c", TERM_TRAP, ready=True)
        s1, s2 = procs.lstart_of(p1.pid), procs.lstart_of(p2.pid)
        lines = "%d %s sid1 -\n%d %s sid2 busy\n" % (p1.pid, s1, p2.pid, s2)
        slept = []
        out = procs.reap_left(state, lines, "run2", "b.md", timeout=1, sleep_fn=lambda s: (slept.append(s), time.sleep(s)))
        self.assertEqual(out, [(str(p1.pid), "stopped (TERM)"), (str(p2.pid), "stopped (KILL)")])
        self.assertEqual(slept, [1, 1], "one poll of the TERM wait, then the second after KILL")
        self.assertEqual((p1.wait(timeout=10), p2.wait(timeout=10)), (-signal.SIGTERM, -signal.SIGKILL))
        self.assertEqual(audit_lines(state), [
            "T signal run=run2 brief=b.md pid=%d procstart=%s result=TERM sent" % (p1.pid, s1),
            "T signal run=run2 brief=b.md pid=%d procstart=%s result=TERM sent" % (p2.pid, s2),
            "T signal run=run2 brief=b.md pid=%d procstart=%s result=KILL sent" % (p2.pid, s2)])
        # a row already gone: audited as skipped, reported stopped (TERM), no wait
        out = procs.reap_left(state, [(str(p1.pid), s1)], "run3", "", sleep_fn=lambda s: self.fail("no wait"))
        self.assertEqual(out, [(str(p1.pid), "stopped (TERM)")])
        self.assertEqual(audit_lines(state)[-1],
                         "T signal run=run3 brief=- pid=%d procstart=%s result=skipped: no longer that process" % (p1.pid, s1))

    def test_reap_left_when_ps_fails(self):
        p = self.spawn("sleep", "30")
        row = (str(p.pid), procs.lstart_of(p.pid))
        with unittest.mock.patch.object(procs, "_run_ps", side_effect=OSError(35, "no more processes")):
            out = procs.reap_left(self.path("state"), [row], "r", "b.md", protect=set(), sleep_fn=lambda s: None)
        self.assertEqual(out[0][0], str(p.pid))
        self.assertIn("unknown, may still run (ps: ", out[0][1])
        self.assertIsNone(p.poll())

    def test_claude_here(self):
        root = self.path("repo")
        os.makedirs(root)
        ctx = runs_ctx(root)
        sess = os.path.join(ctx.claude_dir, "sessions")
        os.makedirs(sess)
        os.makedirs(self.path("home", ".claude"))
        os.symlink(sess, self.path("home", ".claude", "sessions"))  # the same folder twice: read once
        os.makedirs(self.path("bin"))
        # a script, not a symlink to sleep: a multi-call coreutils (uutils, Ubuntu 26.04's) picks the tool by
        # the name it's run as, so a "claude" link to it exits at once instead of sleeping
        with open(self.path("bin", "claude"), "w") as fh:
            fh.write("#!%s -I\nimport sys, time\ntime.sleep(float(sys.argv[1]))\n" % sys.executable)
        os.chmod(self.path("bin", "claude"), 0o755)
        ok = self.spawn("sleep", "30")
        bad = self.spawn("sleep", "30")
        nostart = self.spawn("sleep", "30")
        claude = self.spawn(self.path("bin", "claude"), "30")
        elsewhere = self.spawn("sleep", "30")
        ls = {p.pid: procs.lstart_of(p.pid) for p in (ok, bad, nostart, claude, elsewhere)}

        def rec(name, d):
            with open(os.path.join(sess, name), "w") as fh:
                fh.write(d if isinstance(d, str) else json.dumps(d))
        spaced = " " + ls[ok.pid].replace("_", " \t ") + " "  # Claude Code's spacing: blanks are collapsed
        rec("1.json", {"pid": ok.pid, "sessionId": "sid-ok", "cwd": root, "procStart": spaced, "status": "busy"})
        rec("2.json", {"pid": bad.pid, "sessionId": "sid-bad", "cwd": root, "procStart": "Mon Jan 1 00:00:00 2001"})
        rec("3.json", {"pid": nostart.pid, "sessionId": "sid-nostart", "cwd": root})
        rec("4.json", {"pid": str(claude.pid), "sessionId": "sid-c", "cwd": ctx.rootp, "procStart": None, "status": ""})
        rec("5.json", {"pid": elsewhere.pid, "sessionId": "sid-e", "cwd": self.path("other"),
                       "procStart": ls[elsewhere.pid].replace("_", " ")})
        rec("6.json", "{not json")
        rec("7.json", "[1, 2]")
        rec("8.json", {"sessionId": "no-pid", "cwd": root})
        rec("9.json", {"pid": os.getpid(), "cwd": root})
        rec(".hidden.json", {"pid": nostart.pid, "sessionId": "dot", "cwd": root, "procStart": ls[nostart.pid].replace("_", " ")})
        old = os.environ.get("HOME")
        os.environ["HOME"] = self.path("home")
        try:
            got = sorted(procs.claude_here(ctx))
        finally:
            os.environ["HOME"] = old
        self.assertEqual(got, sorted([(str(ok.pid), ls[ok.pid], "sid-ok", "busy"),
                                      (str(claude.pid), ls[claude.pid], "sid-c", "-")]))


class RunsBase(ProcTemp):
    def setUp(self):
        Temp.setUp(self)
        self.root = self.path("repo")
        for d in ("handoffs/.jarvis/runs", "handoffs/briefs"):
            os.makedirs(os.path.join(self.root, d))
        self.ctx = runs_ctx(self.root)
        self.state = self.ctx.state

    def rec(self, name, text):
        with open(os.path.join(self.state, "runs", name), "w") as fh:
            fh.write(text)

    def put(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def old(self, script, *args):
        return bash_fn(RUNS_PRELUDE + OLD_RUNS + script, self.root, *args, env=C_ENV, check=False)


class RunsTest(RunsBase):
    def test_hl_id_and_hl_is_match_bash(self):
        self.rec("hl-aaaaaaaaaaaaaaaa", "run: hl-aaaaaaaaaaaaaaaa\nhost: headless\n")
        self.put("handoffs/.jarvis/headless/hl-bbbbbbbbbbbbbbbb/current.json", "{}")
        self.rec("hl-cccccccccccccccc", "host: fakeh\n")
        self.rec("term-1", "host: headless\n")
        ids = ["hl-aaaaaaaaaaaaaaaa", "hl-bbbbbbbbbbbbbbbb", "hl-cccccccccccccccc", "term-1", "hl-0123456789abcdef",
               "hl-0123456789ABCDEF", "hl-0123456789abcde", "hl-0123456789abcdef0", "hl-0123456789abcdeg",
               "xhl-0123456789abcdef", "hl-", "", "hl-0123456789abcde\n"]
        want = bash_fn(RUNS_PRELUDE + 'for r; do hl_id "$r" && a=1 || a=0; hl_is "$r" && b=1 || b=0; echo "$a$b"; done',
                       self.root, *ids).stdout.decode().split()
        got = ["%d%d" % (runs.hl_id(r), runs.hl_is(self.ctx, r)) for r in ids]
        self.assertEqual(got, want)
        self.assertEqual(got[:5], ["11", "11", "10", "00", "10"])

    def test_run_resolve(self):
        for n in ("term-abc1", "term-abc2", "term-xyz", "term-ab", ".tmp.term-q.1"):
            self.rec(n, "run: %s\n" % n)
        os.makedirs(os.path.join(self.state, "runs", "term-dir1"))
        for arg in ("term-xyz", "term-x", "term-ab", "term-abc", "term-a", "term-d", "zzz", ".tmp", "a b", "", "term-abc1"):
            p = self.old('run_resolve "$1"', arg)
            try:
                got = (0, runs.run_resolve(self.ctx, arg) + "\n", "")
            except Die as e:
                got = (e.code, "", "jarvis: %s\n" % e.msg)
            self.assertEqual(got, (p.returncode, p.stdout.decode(), p.stderr.decode()), arg)
        with self.assertRaises(Die) as e:
            runs.run_resolve(self.ctx, "term-a")
        self.assertEqual(e.exception.msg, "term-a starts 3 runs: term-ab term-abc1 term-abc2; give more of the id")

    def test_brief_of_session_reads_either_claude_folder(self):
        proj = re.sub(r"[^A-Za-z0-9]", "-", self.root)
        self.put("handoffs/briefs/x.md", "# x\n")
        home = self.path("home")
        write(os.path.join(home, ".claude/projects", proj, "sid-h.jsonl"), json.dumps(
            {"message": {"content": "You are a Jarvis worker. Read AGENTS.md, then do the task in handoffs/briefs/x.md. Go."}}) + "\n")
        with unittest.mock.patch.dict(os.environ, HOME=home):
            self.assertEqual(runs.brief_of_session(self.ctx, "sid-h"), "handoffs/briefs/x.md")

    def test_brief_of_session_takes_the_whole_terminal_id(self):
        """After /clear only sessions/<terminal> ties a session to its brief: tmux's %1 isn't %12."""
        self.put("handoffs/.jarvis/sessions/%1", "sid-1\n")
        self.put("handoffs/briefs/a.md", "# a\nstarted: 2026-10-19 10:00 · terminal: %12\n")
        self.assertEqual(runs.brief_of_session(self.ctx, "sid-1"), "", "no brief was started in %1")
        for end in ("", "\n", " \n", "\t(respawn)\n"):
            self.put("handoffs/briefs/b.md", "# b\nstarted: 2026-10-19 10:00 · terminal: %1" + end)
            self.assertEqual(runs.brief_of_session(self.ctx, "sid-1"), "handoffs/briefs/b.md", repr(end))

    def test_runs_of(self):
        self.rec("a", "brief: B\nstate: running\nspawned: 300\n")
        self.rec("b", "brief: B\nstate: merged\nspawned: 100\n")
        self.rec("c", "brief: X\nbrief: B\nstate: closed\nstate: running\nspawned: 200\n")  # the last line counts
        self.rec("d", "brief: B\nstate: running\nspawned: abc\n")
        self.rec("e", "brief: B\nstate: running\n")
        self.rec("f", "")
        self.rec("g", "brief: B\nbrief: X\n")
        self.rec("h", "spawned: 150.7junk\nbrief: B\n")
        self.rec("i", "brief: B \nspawned: 1\n")
        self.rec(".tmp.z.1", "brief: B\n")
        for b, s in (("B", ""), ("B", "running"), ("B", "merged"), ("X", ""), ("nosuch", ""), ("", "")):
            want = self.old('runs_of "$1" "$2"', b, s).stdout.decode().split()
            self.assertEqual(runs.runs_of(self.ctx, b, s), want, (b, s))
        self.assertEqual(runs.runs_of(self.ctx, "B"), ["d", "e", "b", "h", "c", "a"])
        self.assertEqual(runs.runs_of(self.ctx, "B", "running"), ["d", "e", "c", "a"])

    def test_brief_terminal_matches_bash(self):
        cases = ["started: 2026-12-06 17:27 · terminal: term-1\n", "started: x · terminal: <terminal id>\n",
                 "no line\n", "a terminal:\tterm-2 tail\nterminal: term-3\n", "x terminal: a terminal: b\n",
                 "terminal:\n", "terminal:  term-4\n"]
        for i, text in enumerate(cases):
            f = self.put("handoffs/briefs/t%d.md" % i, text)
            want = bash_fn(RUNS_PRELUDE + 'brief_terminal "$1"', self.root, f).stdout.decode().rstrip("\n")
            self.assertEqual(runs.brief_terminal(f), want, text)
        self.assertEqual(runs.brief_terminal(self.path("missing.md")), "")

    def test_brief_runs(self):
        b = "handoffs/briefs/b.md"
        self.put(b, "# b\nstarted: 2026-12-06 12:00 · terminal: term-L\n")
        self.rec("r1", "brief: %s\nstate: running\nspawned: 1\n" % b)
        self.rec("r2", "brief: %s\nstate: closed\nspawned: 2\n" % b)
        self.rec("term-O", "brief: %s\nstate: merged\n" % b)
        self.put("handoffs/OPEN.md", "# Open\nJarvis session: jt\n\n## Running workers\n"
                 "- 12:00 · claude/opus high · term term-O · %s · x\n"
                 "- 12:01 · claude/opus high · term r1 · %s · y\n"
                 "- 12:02 · codex/x · term term-N · %s · z\n"
                 "- 12:03 · codex · term term-Z · handoffs/briefs/bb.md · w\n"
                 "- 12:04 · codex · term term-P · %s/x · w\n"
                 "## Other\n- term term-Q · %s ·\n" % (b, b, b, b, b))
        want = self.old('brief_runs "$1"', b).stdout.decode().split()
        self.assertEqual(runs.brief_runs(self.ctx, b), want)
        self.assertEqual(want, ["r1", "term-L", "term-N"])

    def test_run_by_start(self):
        b = "handoffs/briefs/b.md"
        e = 1796578020
        st = time.strftime("%a_%b_%d_%H:%M:%S_%Y", time.gmtime(e))
        self.rec("r1", "brief: %s\nspawned: %d\n" % (b, e - 100))
        self.rec("r2", "brief: %s\nspawned: %d\n" % (b, e + 1))
        self.rec("r3", "brief: %s\nspawned: %d\n" % (b, e + 2))
        self.rec("r4", "brief: %s\nspawned: soon\n" % b)
        self.assertEqual(runs.run_by_start(self.ctx, b, st), "r2")
        self.assertEqual(runs.run_by_start(self.ctx, b, "bogus"), "")
        self.assertEqual(runs.run_by_start(self.ctx, "nosuch", st), "")
        os.unlink(os.path.join(self.state, "runs", "r1"))
        os.unlink(os.path.join(self.state, "runs", "r2"))
        self.assertEqual(runs.run_by_start(self.ctx, b, st), "r4", "spawned: soon counts as 0")

    def test_cmd_run_set(self):
        import contextlib
        import io
        f = os.path.join(self.state, "runs", "t1")
        self.rec("t1", "run: t1\nverify_attempt: a1\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            codes = [runs.cmd_run_set(self.ctx, a) for a in (
                ["nosuch", "k", "v"], ["--if"], ["--if", "k"], ["t1", "k"], ["bad name", "k", "v"], [],
                ["--if", "k", "v"], ["--if", "verify_attempt", "zz", "t1", "verify_status", "failed"])]
        self.assertEqual(codes, [4, 2, 2, 2, 4, 4, 4, 3])
        self.assertFalse(os.path.exists(os.path.join(self.state, "runs", "nosuch")))
        with open(f) as fh:
            self.assertEqual(fh.read(), "run: t1\nverify_attempt: a1\n")
        self.assertEqual(runs.cmd_run_set(self.ctx, ["--if", "verify_attempt", "a1", "t1", "verify_status", "passed",
                                                     "k2", "two\nlines"]), 0)
        self.assertEqual(runs.cmd_run_set(self.ctx, ["t1"]), 0)
        with open(f) as fh:
            self.assertEqual(fh.read(), "run: t1\nverify_attempt: a1\nverify_status: passed\nk2: two lines\n")

    def test_close_refusals_without_host(self):
        self.put("handoffs/OPEN.md", "Jarvis session: jt-1 · claude\n")
        ctx = runs_ctx(self.root, host="")
        use = "usage: jarvis close <terminal>"
        for args, msg in (([], use), ([""], use),
                          (["t-1"], "no host: run Jarvis in a Superset terminal, an Ultron session, a Rex tab or inside "
                                    "tmux, or set JARVIS_HOST in handoffs/jarvis.conf")):
            with self.assertRaises(Die) as e:
                runs.cmd_close(ctx, args)
            self.assertEqual(e.exception.msg, msg)
        with self.assertRaises(Die) as e:
            runs.cmd_close(self.ctx, ["jt-1"])
        self.assertEqual(e.exception.msg, "jt-1 is Jarvis's own terminal")
        with self.assertRaises(Die) as e:
            runs.cmd_close(self.ctx, ["hl-0123456789abcdef"])
        self.assertEqual(e.exception.msg, "hl-0123456789abcdef: no headless run of this checkout (nothing closed)")
        self.assertEqual(os.listdir(os.path.join(self.state, "runs")), [])


FAKE_HL = r'''import json, os, sys
d = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(d, "calls.log"), "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\n")
with open(os.path.join(d, "control.json")) as fh:
    c = json.load(fh)[sys.argv[1]]
sys.stdout.write(c["out"] if isinstance(c["out"], str) else json.dumps(c["out"]))
sys.exit(c["rc"])
'''


class HeadlessRunsTest(RunsBase):
    """The headless branch against a fake jarvis-headless.py beside a fake lib/ (canned JSON, argv logged)."""

    RUN = "hl-00000000000000aa"

    def setUp(self):
        RunsBase.setUp(self)
        self.fb = self.path("fb")
        os.makedirs(os.path.join(self.fb, "lib"))
        with open(os.path.join(self.fb, "jarvis-headless.py"), "w") as fh:
            fh.write(FAKE_HL)
        self.ctx = runs_ctx(self.root, lib=os.path.join(self.fb, "lib"))
        self.rec(self.RUN, "run: %s\nbrief: handoffs/briefs/b.md\nhost: headless\nstate: running\n" % self.RUN)
        self.control = {"describe": {"rc": 0, "out": {"ok": True}}, "close": {"rc": 0, "out": {"ok": True}}}

    def set(self, sub, rc, out):
        self.control[sub] = {"rc": rc, "out": out}
        with open(os.path.join(self.fb, "control.json"), "w") as fh:
            json.dump(self.control, fh)

    def calls(self):
        with open(os.path.join(self.fb, "calls.log")) as fh:
            return [json.loads(line) for line in fh]

    def test_procs_declared_and_close(self):
        self.assertEqual(runs.hl_py(self.ctx), os.path.join(self.fb, "jarvis-headless.py"))
        cli = self.spawn("sleep", "30")
        kid = self.spawn("sleep", "30", start_new_session=True)
        other = self.spawn("sleep", "30", start_new_session=True)
        st = {p.pid: procs.lstart_of(p.pid) for p in (cli, kid, other)}
        self.set("describe", 0, {"ok": True, "cli": {"pid": cli.pid, "start": st[cli.pid], "alive": True},
                                 "supervisor": {"pid": 5, "start": "x", "alive": False},
                                 "descendants": [{"pid": kid.pid, "start": st[kid.pid], "role": "descendant"},
                                                 {"pid": other.pid, "start": st[other.pid], "role": "descendant"}]})
        self.assertEqual(runs.headless_procs(self.ctx, self.RUN), [
            (str(cli.pid), st[cli.pid], "cli"), (str(kid.pid), st[kid.pid], "descendant"),
            (str(other.pid), st[other.pid], "descendant")])
        self.assertEqual(self.calls()[-1], ["describe", "--root", self.ctx.rootp, "--run=" + self.RUN])
        self.assertEqual(runs.agent_procs(self.ctx, self.RUN), [
            (str(cli.pid), st[cli.pid], self.RUN, "cli"), (str(kid.pid), st[kid.pid], self.RUN, "descendant"),
            (str(other.pid), st[other.pid], self.RUN, "descendant")])
        ho = self.put("handoffs/h.md", "# h\n## Processes left running\n- `pid %d` — a server\n- 99999999 — gone\n"
                      "  * PID 7 x\n- pid: 8\n## Notes\n- %d\n" % (kid.pid, other.pid))
        self.assertEqual(runs.declared_pids(ho), [str(kid.pid), "99999999", "7"])
        self.assertEqual(runs.declared_pids(ho), bash_fn(RUNS_PRELUDE + 'declared_pids "$1"', self.root, ho).stdout.decode().split())
        self.assertEqual(runs.headless_declared(self.ctx, self.RUN, "handoffs/h.md"), ["%d:%s" % (kid.pid, st[kid.pid])])
        self.assertEqual(runs.headless_declared(self.ctx, self.RUN, "handoffs/none.md"), [])

        # a merge: the helper closes it, keeping the declared descendant; the cap index entries go
        jh = os.path.join(self.ctx.jhome, "headless-active")
        os.makedirs(jh)
        crc = cksum.crc(self.ctx.rootp)
        for n in ("%d.%s.1" % (crc, self.RUN), "%d.%s.2" % (crc, self.RUN), "%d.hl-00000000000000bb.1" % crc, "9.%s.1" % self.RUN):
            open(os.path.join(jh, n), "w").close()
        ok, out = runs.stop_run(self.ctx, self.RUN, "merged", "merged abc1234", "handoffs/h.md")
        self.assertEqual((ok, out), (True, "closed hl-00000 · kept pid %d (declared under Processes left running)" % kid.pid))
        self.assertEqual(self.calls()[-1], ["close", "--root", self.ctx.rootp, "--run=" + self.RUN, "--grace=0", "--reap=1",
                                            "--keep=%d:%s" % (kid.pid, st[kid.pid])])
        self.assertEqual(sorted(os.listdir(jh)), sorted(["%d.hl-00000000000000bb.1" % crc, "9.%s.1" % self.RUN]))
        s = records.RecordStore(self.state)
        self.assertEqual([s.get(self.RUN, k) for k in ("state", "reason", "outcome", "headless_phase")],
                         ["merged", "merged abc1234", out, "closed"])
        self.assertRegex(s.get(self.RUN, "ended"), r"^[0-9]+$")
        self.assertEqual(audit_lines(self.state), ["T close run=%s brief=handoffs/briefs/b.md run=%s result=ok" % (self.RUN, self.RUN)])
        for p in (cli, kid, other):
            self.assertIsNone(p.poll(), "the fake helper signals nothing")

    def test_close_failures(self):
        s = records.RecordStore(self.state)
        self.set("close", 1, {"ok": False, "remaining": [{"pid": 11}, {"pid": 12}]})
        self.assertEqual(runs.headless_close(self.ctx, self.RUN),
                         (False, "pid 11, 12 still running after close; the run stays closing: close it again"))
        ctx0 = runs_ctx(self.root, lib=os.path.join(self.fb, "lib"), JARVIS_REAP="0")
        self.assertEqual(runs.headless_close(ctx0, self.RUN),
                         (False, "pid 11, 12 still running after close (JARVIS_REAP=0); the run stays closing: close it again"))
        self.assertEqual(self.calls()[-1][-1], "--reap=0")
        self.set("close", 2, {"ok": False, "error": "invalid", "message": "boom"})
        ok, out = runs.stop_run(self.ctx, self.RUN, "closed", "jarvis close")
        self.assertEqual((ok, out), (False, "close FAILED for hl-00000: boom"))
        self.assertEqual([s.get(self.RUN, k) for k in ("state", "outcome", "headless_phase", "ended")], ["running", out, "closing", ""])
        self.assertEqual(audit_lines(self.state)[-1], "T close run=%s brief=handoffs/briefs/b.md run=%s result=FAILED: boom" % (self.RUN, self.RUN))
        self.set("close", 3, "not json")
        self.assertEqual(runs.headless_close(self.ctx, self.RUN), (False, "the headless helper gave no reason"))
        self.assertEqual(runs.headless_close(self.ctx, "hl-00000000000000ff"),
                         (False, "hl-00000000000000ff is not a headless run of this checkout"))


class RunsBinTest(ProcTemp):
    """jarvis close and _run-set through bin/jarvis (core_exec) in a throwaway repo with a fake host."""

    def setUp(self):
        Temp.setUp(self)
        self.repo = self.path("repo")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        shutil.copytree(str(TPL / "handoffs"), os.path.join(self.repo, "handoffs"))
        conf = os.path.join(self.repo, "handoffs/jarvis.conf")
        with open(conf) as fh:
            text = fh.read().replace("{{MAX_CLAUDE}}", "3").replace("{{AMBER}}", "50").replace("{{RED}}", "75")
        with open(conf, "w") as fh:
            fh.write(text + "\nJARVIS_HOST=fakeh\nJARVIS_STOP_GRACE=1\n")
        os.makedirs(os.path.join(self.repo, "handoffs/bin/hosts"))
        with open(os.path.join(self.repo, "handoffs/bin/hosts/fakeh.sh"), "w") as fh:
            fh.write('fakeh_close() { echo "close $1" >> "$FAKE_LOG"; [ "$1" != fail-1 ] || { echo >&2; echo "jarvis: Error: no such terminal" >&2; return 1; }; }\n'
                     'fakeh_list() { cat "$FAKE_LIST" 2>/dev/null; }\n')
        self.write("handoffs/OPEN.md", "# Open\nJarvis session: jt-1 · claude/opus\n\n## Running workers\n"
                   "- 12:00 · claude/opus high · term t-run1 · handoffs/briefs/b.md · x\n"
                   "- 12:01 · codex/y · term t-legacy · handoffs/briefs/leg.md · y\n\n## Next\n- keep me\n")
        self.write("handoffs/briefs/st.md", "# st\nstarted: 2026-12-06 12:00 · terminal: t-st\n")
        os.makedirs(os.path.join(self.repo, "handoffs/.jarvis/runs"), exist_ok=True)
        for d in ("home", "jh", "cc"):
            os.makedirs(self.path(d))
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": self.path("home"), "JARVIS_HOME": self.path("jh"),
                    "CLAUDE_CONFIG_DIR": self.path("cc"), "JARVIS_MODELS_REFRESH_H": "0", "LANG": "C",
                    "FAKE_LOG": self.path("fake.log"), "FAKE_LIST": self.path("fake.list")}
        self.runs = os.path.join(self.repo, "handoffs/.jarvis/runs")

    def write(self, rel, text):
        p = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)

    def jarvis(self, *args):
        p = subprocess.run([BASH, "handoffs/bin/jarvis"] + list(args), cwd=self.repo, env=self.env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def fake_log(self):
        try:
            with open(self.path("fake.log")) as fh:
                return fh.read().splitlines()
        except FileNotFoundError:
            return []

    def get(self, run, key):
        return records.RecordStore(os.path.join(self.repo, "handoffs/.jarvis")).get(run, key)

    def open_md(self):
        with open(os.path.join(self.repo, "handoffs/OPEN.md")) as fh:
            return fh.read()

    def test_close_refusals(self):
        self.assertEqual(self.jarvis("close"), (1, "", "jarvis: usage: jarvis close <terminal>\n"))
        self.assertEqual(self.jarvis("close", "jt-1"), (1, "", "jarvis: jt-1 is Jarvis's own terminal\n"))
        self.assertEqual(self.jarvis("close", "hl-0123456789abcdef"),
                         (1, "", "jarvis: hl-0123456789abcdef: no headless run of this checkout (nothing closed)\n"))
        self.assertEqual((self.fake_log(), os.listdir(self.runs)), ([], []))

    def test_close_closes(self):
        self.write("handoffs/.jarvis/runs/t-run1", "run: t-run1\nbrief: handoffs/briefs/b.md\nhost: fakeh\nstate: running\n")
        self.write("handoffs/.jarvis/screen-t-run1", "frozen\n")
        self.assertEqual(self.jarvis("close", "t-run"), (0, "closed t-run1 · dropped it from Running workers\n", ""))
        self.assertEqual(self.fake_log(), ["close t-run1"])
        self.assertEqual([self.get("t-run1", k) for k in ("state", "reason", "outcome")], ["closed", "jarvis close", "closed t-run1"])
        self.assertRegex(self.get("t-run1", "ended"), r"^[0-9]+$")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "handoffs/.jarvis/screen-t-run1")))
        self.assertNotIn("t-run1", self.open_md())
        self.assertIn("term t-legacy", self.open_md())
        self.assertEqual(audit_lines(os.path.join(self.repo, "handoffs/.jarvis")),
                         ["T close run=t-run1 brief=handoffs/briefs/b.md terminal=t-run1 result=ok"])
        # terminals from before the registry: the brief from the Running workers line, else a started: line
        self.assertEqual(self.jarvis("close", "t-legacy")[0], 0)
        self.assertEqual([self.get("t-legacy", k) for k in ("run", "brief", "host", "state")],
                         ["t-legacy", "handoffs/briefs/leg.md", "fakeh", "closed"])
        self.assertEqual(self.jarvis("close", "t-st")[:2], (0, "closed t-st · dropped it from Running workers\n"))
        self.assertEqual(self.get("t-st", "brief"), "handoffs/briefs/st.md")
        self.assertEqual(self.open_md(), "# Open\nJarvis session: jt-1 · claude/opus\n\n## Running workers\n\n## Next\n- keep me\n")

    def test_close_failure_and_still_listed(self):
        rc, out, err = self.jarvis("close", "fail-1")
        self.assertEqual((rc, out, err), (1, "close FAILED for fail-1: Error: no such terminal\n", ""))
        self.assertEqual([self.get("fail-1", k) for k in ("state", "outcome")], ["closed", out.rstrip("\n")])
        self.assertEqual(audit_lines(os.path.join(self.repo, "handoffs/.jarvis"))[-1],
                         "T close run=fail-1 brief=- terminal=fail-1 result=FAILED: Error: no such terminal")
        self.write("handoffs/.jarvis/runs/t-run1", "run: t-run1\nbrief: handoffs/briefs/b.md\nstate: running\n")
        with open(self.path("fake.list"), "w") as fh:
            fh.write("other\nt-run1\n")
        t = time.monotonic()
        rc, out, err = self.jarvis("close", "t-run1")
        self.assertEqual((rc, out), (0, "closed t-run1 · terminal t-run1 still listed after 1 s · dropped it from Running workers\n"))
        self.assertGreaterEqual(time.monotonic() - t, 1.0, "it waited the grace")

    def test_run_set(self):
        self.write("handoffs/.jarvis/runs/t1", "run: t1\nverify_attempt: a1\n")
        self.assertEqual(self.jarvis("_run-set", "nosuch", "k", "v")[0], 4)
        self.assertEqual(self.jarvis("_run-set", "--if", "k")[0], 2)
        self.assertEqual(self.jarvis("_run-set", "t1", "k")[0], 2)
        self.assertEqual(self.jarvis("_run-set", "--if", "verify_attempt", "zz", "t1", "k", "v")[0], 3)
        self.assertFalse(os.path.exists(os.path.join(self.runs, "nosuch")))
        # the record's lock: perl's RUN_SET_PL takes the same kernel flock, so a holder of it blocks _run-set
        with locks.FlockFile(os.path.join(self.repo, "handoffs/.jarvis/run-locks/t1.write-lock")):
            p = subprocess.Popen([BASH, "handoffs/bin/jarvis", "_run-set", "t1", "verify_status", "running"], cwd=self.repo,
                                 env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.procs.append(p)
            time.sleep(1.0)
            self.assertIsNone(p.poll(), "_run-set waits for the record's lock")
        self.assertEqual(p.wait(timeout=20), 0)
        self.assertEqual(self.get("t1", "verify_status"), "running")
        rc = bash_fn('STATE=$1/handoffs/.jarvis; . "$L/runs.sh"; run_set t1 from_bash yes', self.repo).returncode
        self.assertEqual((rc, self.get("t1", "from_bash")), (0, "yes"))

    def test_bridge_ops_gone_and_runs_op(self):
        rc, out, err = self.jarvis("_bridge", "brief-runs", "handoffs/briefs/b.md")
        self.assertEqual((rc, err), (1, "jarvis: _bridge: no brief-runs\n"))
        rc, out, err = self.jarvis("_bridge", "stop-run", "t-run1", "closed", "x")
        self.assertEqual((rc, err), (1, "jarvis: _bridge: no stop-run\n"))
        self.assertEqual(self.fake_log(), [])
        self.write("handoffs/.jarvis/runs/t-run1", "run: t-run1\nbrief: handoffs/briefs/b.md\nstate: running\nspawned: 5\n")
        self.assertEqual(self.jarvis("_core", "runs", "of", "handoffs/briefs/b.md"), (0, "t-run1\n", ""))
        self.assertEqual(self.jarvis("_core", "runs", "brief-runs", "handoffs/briefs/b.md"), (0, "t-run1\n", ""))
        self.assertEqual(self.jarvis("_core", "runs", "resolve", "t-r"), (0, "t-run1\n", ""))
        self.assertEqual(self.jarvis("_core", "runs", "after-end", "Sun_Dec_6_17:27:00_2026", "1")[0], 0)
        self.assertEqual(self.jarvis("_core", "runs", "after-end", "Sun_Dec_6_17:27:00_2026", "")[0], 1)
        self.assertEqual(self.jarvis("_core", "runs", "nope")[0], 2)


# ---------------------------------------------------------------- caps (P4): lib/caps.sh as it was, the parity reference

OLD_CAPS = r'''
proj_root() { # $1 = a physical path: the nearest directory above it (or it) with a .git, else itself
  local d=$1
  while [ -n "$d" ] && [ "$d" != / ]; do
    [ -e "$d/.git" ] && { printf '%s\n' "$d"; return; }
    d=${d%/*}
  done
  printf '%s\n' "$1"
}

sess_model() { # $1 = cwd, $2 = session id: the last assistant model in its transcript (tail only)
  local p t
  p=$(printf '%s' "$1" | sed 's#[^A-Za-z0-9]#-#g')
  for t in "$CLAUDE_DIR/projects/$p/$2.jsonl" "$HOME/.claude/projects/$p/$2.jsonl"; do
    [ -f "$t" ] || continue
    tail -n 200 "$t" | grep '"type":"assistant"' \
      | jq -r '.message.model // empty | select(. != "<synthetic>")' 2>/dev/null | tail -n 1
    return
  done
}

# "<pid>\t<session>\t<project root or cwd>\t<model>\t<why>\t<started ms>\t<updated ms>",
# one line per session that counts toward the caps. why: busy (its status), recent
# (updated in the last JARVIS_ACTIVE_MIN minutes), jarvis (this checkout's Jarvis or
# one of its running workers, whatever its status), pending (a spawn whose session
# record hasn't appeared yet: pid -, its entry's name as the session). Idle sessions
# burn nothing and don't count; $1 = --all lists them too, why idle. model is
# fable | opus | sonnet | haiku | unknown: a worker of this checkout's from the run
# registry, else its transcript's; unknown counts as Opus.
claude_active() {
  local all=${1:-} a b d f r recs="" q jar="" regm="" sid pid cwd why st up proj m used="" ep pr pm pn tmp
  have jq || return 0
  q='select(type == "object" and .pid != null and .sessionId != null)
     | [(.pid | tostring), .sessionId, (.cwd // ""), (.procStart // ""), (.status // ""),
        ([.updatedAt, .statusUpdatedAt, 0] | map(numbers) | max | floor | tostring),
        ([.startedAt, 0] | map(numbers) | max | floor | tostring), (.entrypoint // "")] | @tsv'
  a=$(cd "$CLAUDE_DIR/sessions" 2>/dev/null && pwd -P)
  b=$(cd "$HOME/.claude/sessions" 2>/dev/null && pwd -P)
  [ "$a" = "$b" ] && b=""
  for d in "$a" "$b"; do
    [ -n "$d" ] || continue
    set -- "$d"/*.json
    [ -f "$1" ] || continue
    recs="$recs$(jq -r "$q" "$@" 2>/dev/null || for f; do jq -r "$q" "$f" 2>/dev/null; done)
"
  done
  # Jarvis's sessions (none when it runs on agy) and its running workers', with the model each worker was spawned on
  lead_is_claude && jar=$(cat "$STATE/sessions/$(jarvis_terminal)" 2>/dev/null; jq -r '.session_id // empty' "$STATE/session.json" 2>/dev/null)
  for f in "$RUNS"/*; do
    [ -f "$f" ] && grep -qx 'state: running' "$f" || continue
    r=${f##*/}
    m=$(run_get "$r" model)
    for sid in $(cat "$STATE/sessions/$r" 2>/dev/null); do jar="$jar
$sid"; regm="$regm$sid $m
"; done
  done
  tmp=$(mktemp "${TMPDIR:-/tmp}/jarvis-active.XXXXXX") || return 0
  [ -n "$recs" ] && TZ=UTC LC_ALL=C ps -axww -o pid=,uid=,stat=,lstart=,command= 2>/dev/null \
    | J_RECS="$recs" J_UID=$(id -u) J_JAR="$jar" J_NOW="$(now)000" J_WIN=$((JARVIS_ACTIVE_MIN * 60000)) J_ALL="$all" awk '
      BEGIN {
        n = split(ENVIRON["J_JAR"], j, "\n"); for (i = 1; i <= n; i++) if (j[i] != "") jar[j[i]] = 1
        n = split(ENVIRON["J_RECS"], r, "\n")
        for (i = 1; i <= n; i++) {
          if (split(r[i], f, "\t") < 7 || f[8] ~ /^sdk-/) continue
          ps = f[4]; gsub(/[ \t]+/, " ", ps); sub(/^ /, "", ps); sub(/ $/, "", ps)
          sid[f[1]] = f[2]; cwd[f[1]] = f[3]; start[f[1]] = ps; st[f[1]] = f[5]; up[f[1]] = f[6] + 0; born[f[1]] = f[7] + 0
        }
      }
      $2 == ENVIRON["J_UID"] && ($1 in sid) && $3 !~ /^Z/ {
        p = $1; ls = $4 " " $5 " " $6 " " $7 " " $8
        if (start[p] != "") { if (start[p] != ls) next }
        else { c = $0; for (k = 0; k < 8; k++) sub(/^[ \t]*[^ \t]+[ \t]+/, "", c); if (c !~ /(^|\/)claude( |$)/) next }
        why = st[p] == "busy" ? "busy" : up[p] >= ENVIRON["J_NOW"] - ENVIRON["J_WIN"] ? "recent" : (sid[p] in jar) ? "jarvis" : "idle"
        if (why == "idle" && ENVIRON["J_ALL"] == "") next
        print p "\t" sid[p] "\t" cwd[p] "\t" why "\t" born[p] "\t" up[p]
      }' > "$tmp"
  # per session: its project and model
  while IFS=$TAB read -r pid sid cwd why st up; do
    [ -n "$pid" ] || continue
    proj=$(cd "$cwd" 2>/dev/null && proj_root "$(pwd -P)")
    [ -n "$proj" ] || proj=$cwd
    m=-
    if [ "$why" != idle ]; then
      m=$(printf '%s' "$regm" | awk -v s="$sid" '$1 == s {print $2; exit}')
      [ -n "$m" ] || m=$(sess_model "$cwd" "$sid")
      if [ -z "$m" ]; then m=unknown; else m=$(model_canon claude "$m") || m=unknown; fi
    fi
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$pid" "$sid" "$proj" "$m" "$why" "$st" "$up"
  done < "$tmp" > "$tmp.l"
  # headless Claude invocations, once each: a session record naming the same process gives way
  # to the index entry, which knows the model the run was spawned on
  headless_cap_entries > "$tmp.h"
  awk -F'\t' 'FILENAME == ARGV[1] { p[$1] = 1; s[$2] = 1; next } !($1 in p) && !($2 in s)' "$tmp.h" "$tmp.l" > "$tmp.n" \
    && mv "$tmp.n" "$tmp.l"
  cat "$tmp.l"
  cut -f1-7 "$tmp.h"
  # a spawn counts until a session that started after it shows up in its project, its
  # run has ended, or JARVIS_PENDING_SEC has passed; a headless one until its own
  # invocation is in the index (never "some new session in the project")
  for f in "$JHOME"/spawning/*; do
    [ -f "$f" ] || continue
    ep=$(rec_get "$f" epoch); pr=$(rec_get "$f" project); pm=$(rec_get "$f" model); pn=$(rec_get "$f" run)
    case "$ep" in ""|*[!0-9]*) continue ;; esac
    [ $(( $(now) - ep )) -lt "$JARVIS_PENDING_SEC" ] || continue
    if [ -n "$pn" ] && run_ok "$pn" && [ -f "$pr/$STATE/runs/$pn" ] && ! grep -qx 'state: running' "$pr/$STATE/runs/$pn"; then continue; fi
    if hl_id "$pn"; then
      awk -F'\t' -v k="hl:$pn:$(rec_get "$f" invocation)" '$8 == k {f = 1} END {exit !f}' "$tmp.h" && continue
      printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' - "${f##*/}" "$pr" "${pm:-unknown}" pending "${ep}000" "${ep}000"
      continue
    fi
    sid=$(awk -F'\t' -v p="$pr" -v t=$(( (ep - 5) * 1000 )) -v used="$used" '
      $5 != "idle" && $3 == p && $6 + 0 >= t && index(used, " " $2 " ") == 0 {print $2; exit}' "$tmp.l")
    if [ -n "$sid" ]; then used="$used $sid "; continue; fi
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' - "${f##*/}" "$pr" "${pm:-unknown}" pending "${ep}000" "${ep}000"
  done
  rm -f "$tmp" "$tmp.l" "$tmp.h"
}

# The headless host's index of live Claude invocations, any checkout's, as claude_active
# lines: "<cli pid>\t<session>\t<root>\t<model>\tbusy\t<started ms>\t<now ms>\thl:<run>:<invocation>".
# Each is verified against ps (PID, start time, this user); one whose CLI has gone, or
# whose PID was reused, is dropped from the index and not counted.
headless_cap_entries() {
  local f pid st sid m ep
  for f in "$JHOME"/headless-active/*; do
    [ -f "$f" ] || continue
    case ${f##*/} in *.tmp.*) continue ;; esac
    [ "$(rec_get "$f" uid)" = "$(id -u)" ] || continue
    pid=$(rec_get "$f" cli_pid); st=$(rec_get "$f" cli_start)
    case "$pid" in ""|*[!0-9]*) pid=0 ;; esac
    if [ "$pid" -le 1 ] || ! same_proc "$pid" "$st"; then rm -f "$f"; continue; fi
    sid=$(rec_get "$f" session); m=$(rec_get "$f" model); ep=$(rec_get "$f" epoch)
    case "$m" in fable|opus|sonnet|haiku) ;; *) m=unknown ;; esac
    case "$ep" in ""|*[!0-9]*) ep=$(now) ;; esac
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$pid" "${sid:-hl:$(rec_get "$f" run)}" "$(rec_get "$f" root)" "$m" busy \
      "${ep}000" "$(now)000" "hl:$(rec_get "$f" run):$(rec_get "$f" invocation)"
  done
  return 0
}

heavy() { case "$1" in opus|fable|unknown) return 0 ;; esac; return 1; } # counts toward the Opus cap

jarvis_sids() { # $1 = a project root: the session ids of its Jarvis coordinators, one a line (none without one)
  local t f
  [ "$1" = "$ROOTP" ] && ! lead_is_claude && return 0   # this checkout's Jarvis runs on agy: no Claude session
  # every notes file there: in team mode each person's Jarvis has its own (docs/teams.md);
  # and this one's own, wherever JARVIS_OPEN puts it
  set -- "$1" "$1/$H"/OPEN*.md
  case "$OPEN" in "$H"/OPEN*.md|/*) ;; *) [ "$1" = "$ROOTP" ] && set -- "$@" "$1/$OPEN" ;; esac
  for f in "${@:2}"; do
    [ -f "$f" ] || continue
    t=$(sed -n 's/^Jarvis session:[[:space:]]*//p' "$f" 2>/dev/null | head -n 1 | awk '{print $1}' | grep -v '^<')
    case "$t" in ""|*/*|.*) continue ;; esac
    cat "$1/$STATE/sessions/$t" 2>/dev/null
  done
  have jq && jq -r '.session_id // empty' "$1/$STATE/session.json" 2>/dev/null
  return 0
}

# Sets CAP_BAND, the effective caps CAP_G (machine) CAP_P (this checkout) CAP_O (Opus),
# the counts N_ALL N_HERE N_OPUS, N_OPEN (OPEN.md's, Jarvis included on Claude), CAP_LINES (the
# sessions that count), CAP_IDLE (the idle ones) and CAP_JARVIS (" <sid> " for each
# Jarvis coordinator session, any repo's). This checkout counts as whichever is higher:
# OPEN.md's Jarvis + running Claude workers, or its active sessions; so Jarvis and its
# workers always count, whatever their status, and none counts twice. The machine-wide
# and Opus caps leave out every repo's Jarvis: they count workers and the user's own
# sessions (a pending spawn always counts).
# $1 = a continuation run (cap_claim's check for a headless resume): that run's own OPEN.md
# slot is left out of the count, so its next invocation replaces it instead of adding one.
cap_counts() {
  local all pid sid proj m why rest here=0 here_w=0 hh=0 oth=0 oh=0 open_h=0 roots=$TAB s j cont=${1:-} line
  CAP_BAND=$(band | cut -f1)
  case "$CAP_BAND" in
    red) CAP_G=$JARVIS_RED_GLOBAL; CAP_O=$JARVIS_RED_OPUS ;;
    amber) CAP_G=$JARVIS_AMBER_GLOBAL; CAP_O=$JARVIS_AMBER_OPUS ;;
    *) CAP_G=$JARVIS_MAX_CLAUDE_GLOBAL; CAP_O=$JARVIS_MAX_OPUS ;;
  esac
  # a band never raises a cap set lower for green
  [ "$CAP_G" -gt "$JARVIS_MAX_CLAUDE_GLOBAL" ] && CAP_G=$JARVIS_MAX_CLAUDE_GLOBAL
  [ "$CAP_O" -gt "$JARVIS_MAX_OPUS" ] && CAP_O=$JARVIS_MAX_OPUS
  CAP_P=$JARVIS_MAX_CLAUDE
  all=$(claude_active --all)
  CAP_LINES=$(printf '%s\n' "$all" | awk -F'\t' 'NF >= 5 && $5 != "idle"')
  CAP_IDLE=$(printf '%s\n' "$all" | awk -F'\t' 'NF >= 5 && $5 == "idle"')
  CAP_JARVIS=" "
  while IFS=$TAB read -r pid sid proj m why rest; do
    [ -n "$pid" ] || continue
    j=0
    if [ "$pid" != - ]; then
      case "$roots" in *"$TAB$proj$TAB"*) ;; *) # each root's Jarvis read once
        roots="$roots$proj$TAB"
        for s in $(jarvis_sids "$proj"); do CAP_JARVIS="$CAP_JARVIS$s "; done ;;
      esac
      case "$CAP_JARVIS" in *" $sid "*) j=1 ;; esac
    fi
    if [ "$proj" = "$ROOTP" ]; then
      here=$((here + 1))
      [ "$j" = 1 ] || { here_w=$((here_w + 1)); heavy "$m" && hh=$((hh + 1)); }
    elif [ "$j" = 0 ]; then oth=$((oth + 1)); heavy "$m" && oh=$((oh + 1)); fi
  done <<LINES
$CAP_LINES
LINES
  N_OPEN=$(claude_sessions)
  for m in $(running_lines | sed -n 's/.*· claude\/\([^ ]*\).*/\1/p'); do
    heavy "$(model_canon claude "$m" || echo unknown)" && open_h=$((open_h + 1))
  done
  if [ -n "$cont" ]; then
    line=$(running_lines | grep -F "· term $cont ·" | head -n 1)
    case "$line" in *"· claude/"*)
      N_OPEN=$((N_OPEN - 1))
      m=$(printf '%s' "$line" | sed -n 's/.*· claude\/\([^ ]*\).*/\1/p')
      heavy "$(model_canon claude "$m" || echo unknown)" && [ "$open_h" -gt 0 ] && open_h=$((open_h - 1)) ;;
    esac
  fi
  N_HERE=$here; [ "$N_OPEN" -gt "$N_HERE" ] && N_HERE=$N_OPEN
  [ "$open_h" -gt "$hh" ] && hh=$open_h
  [ $((N_OPEN - $(lead_n))) -gt "$here_w" ] && here_w=$((N_OPEN - $(lead_n))) # OPEN.md's workers, without Jarvis
  N_ALL=$((oth + here_w))
  N_OPUS=$((oh + hh))
}

cap_summary() { # after cap_counts
  printf '%s of %s machine-wide (%s of %s here · opus %s of %s)' "$N_ALL" "$CAP_G" "$N_HERE" "$CAP_P" "$N_OPUS" "$CAP_O"
  [ "$CAP_BAND" = green ] || printf ' — band %s caps' "$CAP_BAND"
  echo
}

# shellcheck disable=SC2088 # a path shown to the user, not expanded
tilde() { case "$1" in "$HOME"/*) printf '~/%s' "${1#"$HOME"/}" ;; *) printf '%s' "$1" ;; esac; }

cap_holders() { # stdin: claude_active lines → "  pid 123 · ~/repo · opus · busy"
  local pid sid proj m why rest
  while IFS=$TAB read -r pid sid proj m why rest; do
    [ -n "$pid" ] || continue
    if [ "$pid" = - ]; then printf '  pending spawn %s · %s · %s\n' "$sid" "$(tilde "$proj")" "$m"
    else printf '  pid %s · %s · %s · %s\n' "$pid" "$(tilde "$proj")" "$m" "$why"; fi
  done
}
'''
CAPS_PRELUDE = ('cd "$1" || exit 1; shift; ROOT=$PWD; ROOTP=$(pwd -P); H=handoffs; STATE=handoffs/.jarvis; '
                'OPEN=${J_OPEN:-handoffs/OPEN.md}; TAB=$(printf "\\t"); JHOME=$J_JHOME; CLAUDE_DIR=$J_CC; '
                '. "$L/defaults.sh"; eval "$J_CONF"; . "$L/runs.sh"; . "$L/host-headless.sh"; . "$L/lead.sh"; . "$L/fable.sh"; '
                'band() { printf "%s\\tstub\\n" "$J_BAND"; }\n')
HL_HERE = "hl-0123456789abcdef"
HL_THERE = "hl-00000000000000bb"


def no_jarvis_env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("JARVIS_")}
    env.update(extra)
    return env


# the numeric caps the fixtures opt into (by default every cap is unlimited), as the caps were before
NUMERIC_CAPS = {"JARVIS_MAX_CLAUDE": "3", "JARVIS_MAX_CLAUDE_GLOBAL": "4", "JARVIS_MAX_OPUS": "2", "JARVIS_AMBER_GLOBAL": "3",
                "JARVIS_AMBER_OPUS": "2", "JARVIS_RED_GLOBAL": "2", "JARVIS_RED_OPUS": "0"}


def caps_defaults():
    out = bash_fn('ROOT=/r; . "$L/defaults.sh"; for v in $(compgen -v JARVIS_); do printf "%s=%s\\0" "$v" "${!v}"; done',
                  env=no_jarvis_env()).stdout.decode()
    return dict(kv.split("=", 1) for kv in out.split("\0") if kv)


class FakeBand:
    """The bridge, as far as the caps use it: `_bridge band`."""

    def __init__(self, band="green", rc=0):
        self.band, self.rc, self.calls = band, rc, 0

    def run(self, op, *args, timeout=None):
        assert (op, args) == ("band", ()), (op, args)
        self.calls += 1
        return (self.rc, "%s\tstub why\n" % self.band if self.rc == 0 else "", "boom\n" if self.rc else "")


class CapsBase(ProcTemp):
    """Two checkouts, fake Claude session records for `sleep` children of this test, and HOME,
    CLAUDE_DIR and JARVIS_HOME of its own: ~/.claude and ~/.jarvis are never read."""

    @classmethod
    def setUpClass(cls):
        cls.defaults = dict(caps_defaults(), **NUMERIC_CAPS)

    def setUp(self):
        Temp.setUp(self)
        self.tmp = os.path.realpath(self.tmp)
        self._home = os.environ.get("HOME")
        os.environ["HOME"] = self.path("home")
        self.root, self.other = self.path("repo"), self.path("other")
        for r in (self.root, self.other):
            for d in (".git", "handoffs/.jarvis/runs", "handoffs/.jarvis/sessions"):
                os.makedirs(os.path.join(r, d))
        for d in ("home", "cc/sessions", "jh", "repo/sub"):
            os.makedirs(self.path(d), exist_ok=True)
        self.put(self.root, "handoffs/OPEN.md", "# Open\nJarvis session: jt-1 · claude/opus\n\n## Running workers\n\n## Next\n")
        self.ctx = self.mkctx()

    def tearDown(self):
        os.environ["HOME"] = self._home
        ProcTemp.tearDown(self)

    def mkctx(self, open_="handoffs/OPEN.md", lib=None, **conf):
        cfg = dict(self.defaults)
        cfg.update(conf)
        return context.Context(self.root, self.root, open_, "fakeh", "lead", "", self.path("jh"), self.path("cc"), BASH,
                               os.path.join(self.root, "handoffs/bin/jarvis"), self.root, lib or str(LIB), [],
                               context.Config(cfg))

    def put(self, base, rel, text):
        p = os.path.join(base, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def transcript(self, cwd, sid, lines, base=None):
        d = os.path.join(base or self.path("cc"), "projects", re.sub(r"[^A-Za-z0-9]", "-", cwd))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, sid + ".jsonl"), "w") as fh:
            fh.write("".join(x + "\n" for x in lines))

    def sess(self, cwd, status, ago, model="-", entry="cli", start=None, born_ago=0):
        """A `sleep` standing in for a claude process, with its session record (and a transcript naming model)."""
        p = self.spawn("sleep", "60")
        n = int(time.time())
        rec = {"pid": p.pid, "sessionId": "s%d" % p.pid, "cwd": cwd, "status": status, "updatedAt": (n - ago) * 1000,
               "statusUpdatedAt": (n - ago) * 1000, "startedAt": (n - born_ago) * 1000, "entrypoint": entry, "kind": "interactive"}
        if start is not False:
            rec["procStart"] = procs.lstart_of(p.pid).replace("_", " ") if start is None else start
        with open(self.path("cc/sessions/%d.json" % p.pid), "w") as fh:
            json.dump(rec, fh)
        if model != "-":
            self.transcript(cwd, "s%d" % p.pid, [json.dumps({"type": "assistant", "message": {"model": model, "content": [
                {"type": "tool_use", "input": {"model": "haiku"}}]}}, separators=(",", ":"))])
        return p.pid

    def hl_entry(self, name, root, run, inv, pid, start, model="opus", session="", epoch=None, uid=None):
        return self.put(self.path("jh"), "headless-active/" + name,
                        "root: %s\nrun: %s\ninvocation: %s\ngeneration: 0\nmodel: %s\nuid: %s\nsupervisor_pid: 1\n"
                        "supervisor_start: x\ncli_pid: %s\ncli_start: %s\nsession: %s\nepoch: %s\n"
                        % (root, run, inv, model, os.getuid() if uid is None else uid, pid, start, session,
                           int(time.time()) if epoch is None else epoch))

    def pending(self, name, epoch, project, model="sonnet", run="", inv=""):
        text = "epoch: %s\nproject: %s\nmodel: %s\nbrief: handoffs/briefs/x.md\n" % (epoch, project, model)
        text += ("run: %s\n" % run if run else "") + ("invocation: %s\n" % inv if inv else "")
        return self.put(self.path("jh"), "spawning/" + name, text)

    def need_jq(self):
        if not shutil.which("jq"):
            self.skipTest("the bash reference reads session records with jq, and jq isn't installed")

    def old(self, script, *args, band="green", conf=None, open_=None):
        env = no_jarvis_env(J_JHOME=self.path("jh"), J_CC=self.path("cc"), J_BAND=band, HOME=self.path("home"),
                            J_CONF="".join("%s=%s\n" % (k, shlex.quote(v)) for k, v in dict(NUMERIC_CAPS, **(conf or {})).items()))
        if open_:
            env["J_OPEN"] = open_
        return bash_fn(CAPS_PRELUDE + OLD_CAPS + script, self.root, *args, env=env)


def norm_rows(text):
    """CAP_LINES with a headless row's "now" field blanked: it is read when the row is made."""
    out = []
    for line in text.split("\n") if text else []:
        f = line.split("\t")
        if len(f) >= 7 and f[1].startswith("hl:"):
            f[6] = "N"
        out.append("\t".join(f))
    return "\n".join(out)


class CapsHelpersTest(CapsBase):
    def owner_state(self, phase, agent="agy", target="claude"):
        """A managed lead's lead-owner.json in phase (active, starting or failed), its supervisor
        this test's own process: a live one."""
        model = {"agy": "gemini-4-neon-high", "claude": "claude-opus-5-5"}
        doc = lead_state.initial(self.root, os.path.join(self.root, "handoffs/OPEN.md"), "fakeh", "jt-1",
                                 {"pid": os.getpid(), "start": procs.lstart_of(os.getpid()), "boot_id": "b" * 32},
                                 lead_state.owner_tuple(agent, model[agent], "high" if agent == "claude" else "", 1))
        if phase != "active":
            doc = lead_state.open_request(doc, {"agent": target, "model": model[target], "effort": "high" if target == "claude" else ""},
                                          "zero", True, {}, 1000, 120)
            rid = doc["request"]["id"]
            doc = lead_state.begin_start(doc, rid)
            if phase == "failed":
                doc = lead_state.fail(doc, rid, "test")
        path = lead_state.owner_path(os.path.join(self.root, "handoffs/.jarvis"))
        with open(path, "w") as fh:
            fh.write(lead_state.dumps(doc).decode())
        return path

    def test_effective_lead(self):
        """A managed lead's runtime owner overrides jarvis.conf for the caps; no state, or an
        unreadable one, leaves the configured lead (bash's lead_agent) in charge."""
        agy = self.mkctx(JARVIS_LEAD_AGENT="agy", JARVIS_LEAD_MODEL="gemini-4-neon-high")
        self.assertEqual(context.primary_lead(agy.config), ("agy", "gemini-4-neon-high", ""))
        self.assertEqual(context.primary_lead(self.mkctx(JARVIS_LEAD_AGENT="bogus").config)[0], "claude")
        self.assertEqual((caps.lead_agent(agy), context.effective_lead(agy)["model"], context.effective_lead(agy)["source"]),
                         ("agy", "gemini-4-neon-high", "primary"))
        path = self.owner_state("active", agent="claude")
        self.assertEqual((caps.lead_agent(agy), context.effective_lead(agy)["model"], caps.lead_n(agy)), ("claude", "claude-opus-5-5", 1),
                         "the runtime owner, not jarvis.conf's agy")
        self.assertEqual(context.effective_lead(agy)["primary"], ["agy", "gemini-4-neon-high", ""])
        self.owner_state("starting", agent="agy", target="claude")
        self.assertEqual((caps.lead_agent(agy), caps.lead_n(agy)), ("claude", 1), "the starting target counts")
        self.owner_state("failed", agent="agy", target="claude")
        self.assertEqual((caps.lead_agent(agy), caps.lead_n(agy), caps.lead_is_claude(agy)), ("none", 0, False))
        self.assertIn("no Jarvis runs", caps.lead_who(agy))
        with open(path, "w") as fh:
            fh.write("{broken")
        self.assertEqual((caps.lead_agent(agy), context.effective_lead(agy)["source"]), ("agy", "invalid"))
        os.unlink(path)
        self.assertEqual(caps.lead_agent(agy), "agy")

    def test_model_canon_matches_fable_sh(self):
        models_ = ["fable", "FABLE", "claude-fable-5-1", "claude-fable-5-1[1m]", "opus", "OPUS", "Opus[1M]", "claude-opus-5-5",
                   "claude-opus-5-5[1m]", "opus[1m]", "sonnet", "claude-sonnet-5-5", "claude-sonnet-5-5[1m]", "haiku",
                   "claude-haiku-5-5", "best", "default", "opusplan", "", "unknown", "claude-opus", "opus-5", "my model",
                   "x[fable]", "opus[", "opus[1m", "claude-sonnet-5-5[1m]x", "a/b", "claude-opus-5-5\n", "\nopus",
                   "gpt-6-astra", "my-fable[x]", "claude-opus-5-5 ", "sonnet[]", "haiku:1"]
        pairs = [("claude", m) for m in models_] + [(a, m) for a in ("codex", "agy", "opencode", "")
                                                   for m in ("gpt-6-astra", "fable", "my-fable[x]", "x[fable]", "", "opus")]
        flat = [x for p in pairs for x in p]
        out = bash_fn('. "$L/fable.sh"; while [ $# -gt 0 ]; do r=$(model_canon "$1" "$2") || r=NONE; printf "%s\\0" "$r"; '
                      'shift 2; done', *flat).stdout.decode().split("\0")[:-1]
        self.assertEqual([caps.model_canon(a, m) or "NONE" for a, m in pairs], out)
        self.assertEqual(caps.canon_or_unknown("best"), "unknown")

    def test_small_helpers_match_bash(self):
        a = self.path("a")
        for d in ("a/.git", "a/b/c", "nogit/x"):
            os.makedirs(self.path(d))
        open(self.path("a/b/.git"), "w").close()  # a worktree's .git file counts too
        paths = [a, self.path("a/b/c"), self.path("a/b/c/missing"), self.path("nogit/x"), "/", "/nonexistent/z", self.path("a/.git")]
        want = bash_fn('for p; do proj_root "$p"; done', *paths).stdout.decode().splitlines()
        self.assertEqual([caps.proj_root(p) for p in paths], want)
        self.assertEqual(caps.proj_root(self.path("a/b/c")), self.path("a/b"))
        self.assertEqual(caps.proj_root("rel"), "rel", "a bare name stops (bash would loop)")
        secs = ["0", "59", "60", "3599", "3600", "3661", "86399", "86400", "90061", "999999", "-5"]
        want = bash_fn('for s; do dur "$s"; echo; done', *secs).stdout.decode().splitlines()
        self.assertEqual([caps.dur(s) for s in secs], want)
        self.assertEqual([caps.dur(s) for s in (45, 7 * 60, 5 * 3600 + 600, 2 * 86400 + 3 * 3600)], ["0m", "7m", "5h10m", "2d03h"])
        names = ["opus", "fable", "unknown", "sonnet", "haiku", "other", "-", ""]
        want = bash_fn('for m; do heavy "$m" && echo 1 || echo 0; done', *names).stdout.decode().split()
        self.assertEqual(["1" if caps.heavy(m) else "0" for m in names], want)
        h = self.path("home")
        tp = [h + "/x/y", h, h + "x", "/other/z", ""]
        want = self.old('for p; do tilde "$p"; printf "\\0"; done', *tp).stdout.decode().split("\0")[:-1]
        self.assertEqual([caps.tilde(p) for p in tp], want)
        self.assertEqual(caps.tilde(h + "/x"), "~/x")
        rec = self.put(self.tmp, "rec", "keyx: no\nkey:nospace\n key: indented\nkey: first: v\nkey: second\n")
        for k in ("key", "keyx", "nope", "ke"):
            self.assertEqual(caps.rec_get(rec, k), bash_fn('. "$L/fable.sh"; rec_get "$1" "$2"', rec, k).stdout.decode().rstrip("\n"))
        self.assertEqual(caps.rec_get(rec, "key"), "first: v")
        self.assertEqual(caps.rec_get(self.path("missing"), "key"), "")
        # a session's cwd, as `cd "$cwd" && proj_root "$(pwd -P)"` resolved it
        os.symlink(self.path("a/b/c"), self.path("link"))
        self.assertEqual(caps.proj_of(self.ctx, self.path("link")), self.path("a/b"))
        self.assertEqual(caps.proj_of(self.ctx, self.path("gone")), self.path("gone"))
        self.assertEqual(caps.proj_of(self.ctx, "sub"), self.root, "a relative cwd is the checkout's")
        self.assertEqual(caps.proj_of(self.ctx, ""), "")

    def test_lead(self):
        self.assertEqual((caps.lead_agent(self.ctx), caps.lead_n(self.ctx)), ("claude", 1))
        for a, want in (("codex", "codex"), ("agy", "agy"), ("opencode", "opencode"), ("", "claude"), ("bogus", "claude")):
            self.assertEqual(caps.lead_agent(self.mkctx(JARVIS_LEAD_AGENT=a)), want)
        self.put(self.root, "handoffs/OPEN.md", "Jarvis session: jt-1\n## Running workers\n- a · claude/opus · term r1 · b\n"
                 "- a · codex/x · term r2 · b\n- a · claude/sonnet · term r3 · b\n")
        self.assertEqual((caps.claude_sessions(self.ctx), caps.lead_who(self.ctx)), (3, "Jarvis + 2 running Claude worker(s)"))
        cx = self.mkctx(JARVIS_LEAD_AGENT="codex")
        self.assertEqual((caps.claude_sessions(cx), caps.lead_who(cx)), (2, "2 running Claude worker(s) (Jarvis runs on codex)"))
        for ctx in (self.ctx, cx):
            a = ctx.config.raw("JARVIS_LEAD_AGENT")
            want = self.old('claude_sessions; lead_who', conf={"JARVIS_LEAD_AGENT": a}).stdout.decode()
            self.assertEqual("%d\n%s" % (caps.claude_sessions(ctx), caps.lead_who(ctx)), want)

    def test_sess_model(self):
        self.need_jq()
        cwd = "/x/my repo.v2"
        line = lambda m: json.dumps({"type": "assistant", "message": {"model": m}}, separators=(",", ":"))  # noqa: E731
        user = '{"type":"user","message":{"content":"hi"}}'
        cases = {
            "tail": ([line("claude-opus-5-5")] + [user] * 250 + [line("claude-sonnet-5-5"), line("<synthetic>"), user], "claude-sonnet-5-5"),
            "outside": ([line("claude-opus-5-5")] + [user] * 205, ""),
            "tool": (['{"type":"assistant","message":{"content":[{"type":"tool_use","input":{"model":"haiku"}}]}}'], ""),
            "broken": ([line("claude-opus-5-5"), 'garbage "type":"assistant"', line("claude-haiku-5-5")], "claude-opus-5-5"),
            "string": ([line("opus"), '{"type":"assistant","message":"x"}', line("haiku")], "haiku"),
            "shapes": ([line("opus"), '[{"type":"assistant"}]', '{"type":"assistant","message":[1]}',
                        '{"type":"assistant","message":{"model":null}}', '{"type":"assistant","message":{"model":false}}'], "opus"),
            "nulls": ([line("opus"), '{"type":"assistant","message":null}', line(None)], "opus"),
            "synthetic": ([line("<synthetic>")], ""),
        }
        for sid, (lines, want) in cases.items():
            self.transcript(cwd, sid, lines)
            old = self.old('sess_model "$@"', cwd, sid).stdout.decode().rstrip("\n")
            self.assertEqual((caps.sess_model(self.ctx, cwd, sid), old), (want, want), sid)
        self.assertEqual(caps.sess_model(self.ctx, cwd, "none"), "")
        # ~/.claude's when CLAUDE_DIR has none; the first that exists only
        self.transcript(cwd, "home1", [line("haiku")], base=self.path("home/.claude"))
        self.assertEqual(caps.sess_model(self.ctx, cwd, "home1"), "haiku")
        self.transcript(cwd, "both", [user])
        self.transcript(cwd, "both", [line("haiku")], base=self.path("home/.claude"))
        self.assertEqual((caps.sess_model(self.ctx, cwd, "both"), self.old('sess_model "$@"', cwd, "both").stdout), ("", b""))
        # a big transcript: only its end is read, a line cut at the read boundary isn't taken
        self.transcript(cwd, "big", [line("opus") + " " * 70000] * 3 + [user] * 199 + [line("claude-haiku-5-5")])
        self.assertEqual(caps.sess_model(self.ctx, cwd, "big"), "claude-haiku-5-5")
        p = os.path.join(self.path("cc"), "projects", re.sub(r"[^A-Za-z0-9]", "-", cwd), "big.jsonl")
        self.assertEqual(list(caps._tail(p, 3)), [user, user, line("claude-haiku-5-5")])

    def test_tail_is_the_last_lines_and_holds_one(self):
        p = self.path("t")
        rnd = random.Random(7)
        for case in range(60):
            data = b"\n".join(b"x" * rnd.choice((0, 1, 5, 65535, 65536, 65537, 150000)) for _ in range(rnd.randrange(9)))
            data += rnd.choice((b"", b"\n", b"\n\n"))
            with open(p, "wb") as f:
                f.write(data)
            for n in (1, 2, 5, 200):
                # worked out here, not by the machine's tail: Ubuntu 26.04's prints nothing for case 11
                want = textio.decode(data).split("\n")
                want = (want[:-1] if want[-1] == "" else want)[-n:]
                self.assertTrue(list(caps._tail(p, n)) == want, (case, n))
        # a transcript full of images: 40 MB in its last 200 lines, one 1 MB line in memory at a time
        with open(p, "wb") as f:
            for _ in range(40):
                f.write(b"i" * (1 << 20) + b"\n")
        tracemalloc.start()
        try:
            self.assertEqual(sum(1 for _ in caps._tail(p, 200)), 40)
            self.assertLess(tracemalloc.get_traced_memory()[1], 8 << 20)
        finally:
            tracemalloc.stop()

    def test_headless_cap_entries(self):
        live = self.spawn("sleep", "60")
        other = self.spawn("sleep", "60")
        gone = self.spawn("sleep", "60")
        gst = procs.lstart_of(gone.pid)
        gone.kill()
        gone.wait()
        st = procs.lstart_of(live.pid)
        keep = [self.hl_entry("1.%s.1" % HL_HERE, self.root, HL_HERE, "1", live.pid, st, model="sonnet", session="sess-1", epoch=100),
                self.hl_entry("1.%s.2" % HL_THERE, self.other, HL_THERE, "2", live.pid, st, model="Opus", epoch="x")]
        drop = [self.hl_entry("dead", self.root, HL_HERE, "3", gone.pid, gst),
                self.hl_entry("reused", self.root, HL_HERE, "4", other.pid, "Mon_Jan_1_00:00:00_2001"),
                self.hl_entry("one", self.root, HL_HERE, "5", 1, "x"),
                self.hl_entry("nopid", self.root, HL_HERE, "6", "abc", st)]
        skip = [self.hl_entry("theirs", self.root, HL_HERE, "7", live.pid, st, uid=os.getuid() + 1),
                self.hl_entry("x.tmp.9", self.root, HL_HERE, "8", live.pid, st),
                self.hl_entry(".dot", self.root, HL_HERE, "9", live.pid, st)]
        t = int(time.time())
        rows = caps.headless_cap_entries(self.ctx)
        self.assertEqual([r[:6] + r[7:] for r in rows], [  # in file-name order
            (str(live.pid), "hl:" + HL_THERE, self.other, "unknown", "busy", rows[0][5], "hl:%s:2" % HL_THERE),
            (str(live.pid), "sess-1", self.root, "sonnet", "busy", "100000", "hl:%s:1" % HL_HERE)])
        self.assertTrue(abs(int(rows[0][5]) // 1000 - t) <= 2 and abs(int(rows[1][6]) // 1000 - t) <= 2)
        self.assertEqual([os.path.exists(f) for f in keep + drop + skip], [True] * 2 + [False] * 4 + [True] * 3)
        self.assertTrue(procs.same_proc(other.pid, procs.lstart_of(other.pid)), "a reused PID's process is left alone")

    def test_jarvis_sids(self):
        self.need_jq()
        R, O = self.root, self.other
        for f, t in (("OPEN.md", "jt-1"), ("OPEN.alice.md", "jt-2 · claude/opus"), ("OPEN.bob.md", "<terminal id>"),
                     ("OPEN.w.md", "x/evil"), ("OPEN.x.md", "../evil"), ("OPEN.y.md", ".hidden"), ("OPEN.z.md", "")):
            self.put(R, "handoffs/" + f, "# n\nJarvis session: %s\n" % t)
        self.put(R, "notes/open.md", "Jarvis session:\tjt-3\n")
        for t, s in (("jt-1", "a1\na2 a3\n"), ("jt-2", "b1\n"), ("jt-3", "c1\n"), ("evil", "zz\n"), ("../evil", "zz\n"),
                     ("x/evil", "zz\n"), (".hidden", "zz\n")):
            self.put(R, "handoffs/.jarvis/sessions/" + t, s)
        self.put(R, "handoffs/.jarvis/session.json", '{"terminal": "jt-1", "session_id": "d1"}')
        self.put(O, "handoffs/OPEN.md", "Jarvis session: jt-9\n")
        self.put(O, "handoffs/.jarvis/sessions/jt-9", "e1\n")
        self.put(O, "handoffs/.jarvis/session.json", "{not json")
        cases = [("notes/open.md", {}, R, ["a1", "a2", "a3", "b1", "c1", "d1"]),
                 ("handoffs/OPEN.alice.md", {}, R, ["a1", "a2", "a3", "b1", "d1"]),
                 ("/elsewhere/open.md", {}, R, ["a1", "a2", "a3", "b1", "d1"]),
                 ("notes/open.md", {}, O, ["e1"]),
                 ("notes/open.md", {"JARVIS_LEAD_AGENT": "codex"}, R, []),
                 ("notes/open.md", {"JARVIS_LEAD_AGENT": "codex"}, O, ["e1"]),
                 ("notes/open.md", {}, self.path("nothing"), [])]
        for open_, conf, proj, want in cases:
            got = caps.jarvis_sids(self.mkctx(open_=open_, **conf), proj)
            old = self.old('jarvis_sids "$1"', proj, conf=conf, open_=open_).stdout.decode().split()
            self.assertEqual((sorted(got), sorted(old)), (want, want), (open_, conf, proj))


class CapsCountTest(CapsBase):
    def fixture(self):
        R, O, E = self.root, self.other, self.path("elsewhere")
        self.put(R, "handoffs/OPEN.md", "# Open\nJarvis session: jt-1 · claude/opus\n\n## Running workers\n"
                 "- 12:00 · claude/sonnet high · term r1 · handoffs/briefs/a.md · a\n"
                 "- 12:01 · claude/claude-opus-5-5 high · term %s · handoffs/briefs/b.md · b\n"
                 "- 12:02 · codex/gpt-6-astra high · term c1 · handoffs/briefs/c.md · c\n"
                 "- 12:03 · claude/best · term r3 · handoffs/briefs/d.md · d\n\n## Next\n- x · claude/opus\n" % HL_HERE)
        s = {}
        s["jarvis"] = self.sess(R, "idle", 10800, "claude-opus-5-5")  # this checkout's Jarvis: idle, still counted
        self.put(R, "handoffs/.jarvis/sessions/jt-1", "s%d\n" % s["jarvis"])
        s["worker"] = self.sess(R, "idle", 10800, "claude-haiku-5-5")  # a running worker: on its registry model
        self.put(R, "handoffs/.jarvis/runs/r1", "run: r1\nmodel: sonnet\nstate: running\n")
        self.put(R, "handoffs/.jarvis/sessions/r1", "s%d\n" % s["worker"])
        s["ended"] = self.sess(R, "idle", 10800, "claude-opus-5-5")  # a merged run's: idle like any other
        self.put(R, "handoffs/.jarvis/runs/r2", "run: r2\nmodel: opus\nstate: merged\n")
        self.put(R, "handoffs/.jarvis/sessions/r2", "s%d\n" % s["ended"])
        s["mine"] = self.sess(os.path.join(R, "sub"), "busy", 5, "claude-opus-5-5")  # the user's own, in a subfolder
        s["bjarvis"] = self.sess(O, "busy", 5, "claude-opus-5-5", born_ago=3600)  # the other repo's Jarvis
        self.put(O, "handoffs/.jarvis/session.json", json.dumps({"terminal": "x", "session_id": "s%d" % s["bjarvis"]}))
        s["unknown"] = self.sess(E, "busy", 5)
        s["recent"] = self.sess(E, "idle", 60, "claude-sonnet-5-5")
        s["idle"] = self.sess(E, "idle", 10800, "claude-sonnet-5-5", born_ago=36000)
        self.sess(E, "busy", 5, "claude-sonnet-5-5", entry="sdk-cli")
        self.sess(E, "busy", 5, "claude-sonnet-5-5", start="Mon Jan 1 00:00:00 2001")
        self.sess(E, "busy", 5, start=False)  # no procStart and its command isn't claude
        gone = self.spawn("sleep", "60")
        gone.kill()
        gone.wait()
        with open(self.path("cc/sessions/%d.json" % gone.pid), "w") as fh:
            json.dump({"pid": gone.pid, "sessionId": "sgone", "cwd": E, "status": "busy"}, fh)
        with open(self.path("cc/sessions/bad.json"), "w") as fh:
            fh.write("{nope")
        cli = self.spawn("sleep", "60")
        s["cli"] = cli.pid
        n = int(time.time())
        self.hl_entry("9.%s.1" % HL_THERE, O, HL_THERE, "1", cli.pid, procs.lstart_of(cli.pid), epoch=n - 1000)
        self.pending("p.new", n, O)  # no session has started in the other repo since
        self.pending("p.match", n, R, model="opus")  # the user's new session in sub/ is the one it became
        self.pending("p.old", n - 200, O)
        self.put(O, "handoffs/.jarvis/runs/rz", "run: rz\nstate: merged\n")
        self.pending("p.ended", n, O, run="rz")
        self.pending("p.hl-in", n, O, run=HL_THERE, inv="1")
        self.pending("p.hl-out", n, R, model="", run=HL_HERE, inv="2")
        self.pending("p.bad", "x", O)
        return s

    def py(self, band="green", cont="", rc=0, **conf):
        c = caps.cap_counts(self.mkctx(**conf), cont, FakeBand(band, rc))
        return {k: norm_rows(caps._lines(v)) if isinstance(v, list) else str(v) for k, v in c.items()}, c

    def test_counts_match_the_bash(self):
        self.need_jq()
        s = self.fixture()
        for band, cont, conf in (("green", "", {}), ("amber", "", {"JARVIS_AMBER_GLOBAL": "50"}), ("red", HL_HERE, {}),
                                 ("green", "", {"JARVIS_LEAD_AGENT": "codex"}), ("amber", "r1", {"JARVIS_ACTIVE_MIN": "0"})):
            got, _ = self.py(band, cont, **conf)
            out = self.old('cap_counts "$@"; for v in %s; do printf "%%s\\0" "${!v}"; done' % " ".join(caps.FIELDS),
                           *([cont] if cont else []), band=band, conf=conf).stdout.decode().split("\0")[:-1]
            want = dict(zip(caps.FIELDS, out))
            want["CAP_LINES"], want["CAP_IDLE"] = norm_rows(want["CAP_LINES"]), norm_rows(want["CAP_IDLE"])
            for k in caps.FIELDS:
                if k == "CAP_JARVIS":
                    self.assertEqual(sorted(got[k].split()), sorted(want[k].split()), (band, cont, conf))
                else:
                    self.assertEqual(got[k], want[k], (k, band, cont, conf))
        # and what they are
        got, c = self.py()
        R, O, E = self.root, self.other, self.path("elsewhere")
        rows = {r[1]: r for r in c["CAP_LINES"]}
        self.assertEqual({k: v for k, v in got.items() if k.startswith(("N_", "CAP_G", "CAP_O", "CAP_P", "CAP_B"))},
                         {"CAP_BAND": "green", "CAP_G": "4", "CAP_O": "2", "CAP_P": "3", "N_OPEN": "4", "N_HERE": "4",
                          "N_ALL": "7", "N_OPUS": "4"})
        self.assertEqual(rows["s%d" % s["jarvis"]][2:5], (R, "opus", "jarvis"))
        self.assertEqual(rows["s%d" % s["worker"]][2:5], (R, "sonnet", "jarvis"))
        self.assertEqual(rows["s%d" % s["mine"]][2:5], (R, "opus", "busy"))
        self.assertEqual(rows["s%d" % s["bjarvis"]][2:5], (O, "opus", "busy"))
        self.assertEqual(rows["s%d" % s["unknown"]][2:5], (E, "unknown", "busy"))
        self.assertEqual(rows["s%d" % s["recent"]][2:5], (E, "sonnet", "recent"))
        self.assertEqual(rows["hl:" + HL_THERE][:5], (str(s["cli"]), "hl:" + HL_THERE, O, "opus", "busy"))
        self.assertEqual(rows["p.new"][:5], ("-", "p.new", O, "sonnet", "pending"))
        self.assertEqual(rows["p.hl-out"][:5], ("-", "p.hl-out", R, "unknown", "pending"))
        self.assertEqual(len(rows), 9)
        self.assertEqual(sorted(r[1] for r in c["CAP_IDLE"]), sorted(["s%d" % s["ended"], "s%d" % s["idle"]]))
        self.assertTrue(all(r[3] == "-" for r in c["CAP_IDLE"]))
        self.assertEqual(sorted(c["CAP_JARVIS"].split()), sorted(["s%d" % s["jarvis"], "s%d" % s["bjarvis"]]))
        # a band lowers the caps, never above green's; an unreadable band is amber
        self.assertEqual([self.py(b, **cf)[1][k] for b, cf in (("amber", {}), ("red", {}), ("amber", {"JARVIS_AMBER_GLOBAL": "50",
                          "JARVIS_AMBER_OPUS": "9"})) for k in ("CAP_G", "CAP_O")], [3, 2, 2, 0, 4, 2])
        self.assertEqual(self.py("green", rc=1)[1]["CAP_BAND"], "amber")
        # a codex Jarvis: no Claude session of its own, and lead_n 0
        got, c = self.py(JARVIS_LEAD_AGENT="codex")
        self.assertEqual((got["N_OPEN"], got["N_HERE"], got["N_ALL"]), ("3", "3", "7"))
        self.assertIn("s%d" % s["jarvis"], [r[1] for r in c["CAP_IDLE"]])
        # a continuation run's own OPEN.md slot is left out
        self.assertEqual(self.py(cont=HL_HERE)[1]["N_OPEN"], 3)
        self.assertEqual(self.py(cont="c1")[1]["N_OPEN"], 4, "a codex line is no Claude slot")
        self.assertTrue(os.path.exists(self.path("jh/spawning/p.old")), "counting never deletes a pending entry")


class CapsClaimTest(CapsBase):
    BRIEF = "handoffs/briefs/son.md"
    OPTS = ("Options: queue it under To-do in OPEN.md; route it to Codex or OpenCode; or close one of your own idle sessions "
            "(handoffs/bin/jarvis sessions lists them)")

    def claim(self, canon, force="0", cont=None, band="green", ctx=None):
        entry = self.path("jh/spawning/son.%d" % random.randint(0, 10 ** 9))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = caps.cmd_claim(ctx or self.ctx, [canon, force, self.BRIEF, entry] + ([cont] if cont else []), br=FakeBand(band))
        return rc, err.getvalue(), entry

    def test_machine_wide(self):
        pids = [self.sess(self.path("home/o%d" % i), "busy", 5, "claude-sonnet-5-5") for i in range(4)]
        held = sorted("  pid %d · ~/o%d · sonnet · busy" % (p, i) for i, p in enumerate(pids))
        rc, err, entry = self.claim("sonnet")
        lines = err.splitlines()
        self.assertEqual((rc, lines[:2], sorted(lines[2:6]), lines[6:]),
                         (1, ["jarvis: Claude cap reached: machine-wide, 4 of 4", "held by:"], held, [self.OPTS + ". --force passes this cap (logged)."]))
        self.assertFalse(os.path.exists(self.path("jh/spawning")), "a refusal takes no slot")
        rc, err, entry = self.claim("sonnet", band="amber")
        self.assertEqual((rc, err.splitlines()[0]), (1, "jarvis: Claude cap reached: machine-wide, 4 of 3 (band amber: caps lowered)"))
        # --force: past it, audited, the slot taken; expired and unreadable entries go, a live one stays
        n = int(time.time())
        old, bad, live = self.pending("old", n - 181, "/x"), self.pending("bad", "x", "/x"), self.pending("live", n, "/x")
        rc, err, entry = self.claim("sonnet", force="1")
        self.assertEqual((rc, err), (0, "jarvis: --force: past the machine-wide Claude cap (5 of 4, band green); logged in "
                                        "handoffs/.jarvis/audit.log\n"))
        self.assertEqual(audit_lines(self.ctx.state), ["T cap-force run=- brief=%s cap=machine-wide n=5 limit=4 band=green result=passed" % self.BRIEF])
        with open(entry) as fh:
            text = fh.read()
        self.assertRegex(text, r"^epoch: [0-9]+\nproject: %s\nmodel: sonnet\nbrief: %s\n$" % (re.escape(self.root), re.escape(self.BRIEF)))
        self.assertTrue(abs(int(text.split()[1]) - n) <= 2)
        self.assertEqual(stat.S_IMODE(os.stat(entry).st_mode), 0o600)
        self.assertEqual([os.path.exists(f) for f in (old, bad, live)], [False, False, True])
        self.assertFalse([f for f in os.listdir(self.path("jh/spawning")) if ".tmp" in f])

    def test_checkout_and_opus(self):
        pids = [self.sess(self.root, "busy", 5, "claude-sonnet-5-5") for _ in range(3)]
        rc, err, entry = self.claim("sonnet")
        lines = err.splitlines()
        self.assertEqual((rc, lines[0], sorted(lines[2:5]), lines[5:]), (
            1, "jarvis: Claude cap reached: this checkout, 3 of 3", sorted("  pid %d · %s · sonnet · busy" % (p, self.root) for p in pids),
            ["  OPEN.md: Jarvis + 0 running Claude worker(s)", self.OPTS + ". --force passes this cap (logged)."]))
        self.assertEqual(self.claim("sonnet", force="1")[:2],
                         (0, "jarvis: --force: past the this checkout Claude cap (3 of 3, band green); logged in handoffs/.jarvis/audit.log\n"))
        self.assertEqual(stat.S_IMODE(os.stat(self.path("jh/spawning")).st_mode), 0o700, "made as umask 077 made it")
        for f in os.listdir(self.path("jh/spawning")):
            os.unlink(self.path("jh/spawning", f))
        for p in pids:
            os.unlink(self.path("cc/sessions/%d.json" % p))
        opus = [self.sess(self.path("home/o%d" % i), "busy", 5, "claude-opus-5-5") for i in range(2)]
        held = sorted("  pid %d · ~/o%d · opus · busy" % (p, i) for i, p in enumerate(opus))
        for canon in ("opus", "fable", "unknown"):
            rc, err, entry = self.claim(canon)
            lines = err.splitlines()
            self.assertEqual((rc, lines[0], sorted(lines[2:4]), lines[4:]),
                             (1, "jarvis: Claude cap reached: Opus, 2 of 2", held,
                              [self.OPTS + "; or give it model: sonnet. --force passes this cap (logged)."]), canon)
        rc, err, entry = self.claim("sonnet")
        self.assertEqual((rc, err, os.path.isfile(entry)), (0, "", True))
        # the new pending sonnet slot counts here, not toward Opus
        c = caps.cap_counts(self.ctx, "", FakeBand())
        self.assertEqual((c["N_ALL"], c["N_HERE"], c["N_OPUS"]), (3, 1, 2))

    def test_usage(self):
        for args in ([], ["a", "0", "b"], ["a", "0", "b", "c", "d", "e"]):
            with self.assertRaises(Die) as e:
                caps.cmd_claim(self.ctx, args, br=FakeBand())
            self.assertEqual(e.exception.code, 2)


class CapsUnlimitedTest(CapsBase):
    """The default: every cap unlimited. A whole number (0 included) opts into one."""
    BRIEF = CapsClaimTest.BRIEF
    claim = CapsClaimTest.claim
    UNCAPPED = {k: "unlimited" for k in NUMERIC_CAPS}

    def test_defaults_are_unlimited(self):
        d = caps_defaults()
        self.assertEqual({k: d[k] for k in NUMERIC_CAPS}, self.UNCAPPED)
        self.assertEqual((d["JARVIS_AMBER"], d["JARVIS_RED"]), ("50", "75"), "the band thresholds stay")

    def test_cap_limit(self):
        for v, want in (("unlimited", None), ("off", None), ("", None), (" Unlimited ", None), ("OFF", None),
                        ("0", 0), (" 0", 0), ("2", 2), ("12", 12)):
            self.assertEqual(caps.cap_limit(context.Config({"JARVIS_MAX_OPUS": v}), "JARVIS_MAX_OPUS"), want, repr(v))
        self.assertIsNone(caps.cap_limit(context.Config({}), "JARVIS_MAX_OPUS"), "unset: unlimited")
        for v in ("-1", "3.5", "lots", "1e3", "none", "0x2"):
            with self.assertRaises(Die) as e:
                caps.cap_limit(context.Config({"JARVIS_MAX_OPUS": v}), "JARVIS_MAX_OPUS")
            self.assertEqual(str(e.exception), "JARVIS_MAX_OPUS=%s: give a whole number or unlimited" % v.lower())
        self.assertEqual([caps._min_cap(a, b) for a, b in ((None, None), (3, None), (None, 2), (5, 2), (0, 4))],
                         [None, 3, 2, 2, 0])

    def test_counts_uncapped_and_mixed(self):
        for band in ("green", "amber", "red"):
            c = caps.cap_counts(self.mkctx(**self.UNCAPPED), "", FakeBand(band))
            self.assertEqual((c["CAP_G"], c["CAP_P"], c["CAP_O"]), ("unlimited",) * 3, band)
        for band, conf, want in (
                ("green", {"JARVIS_MAX_OPUS": "2"}, ("unlimited", "unlimited", 2)),
                ("amber", {"JARVIS_MAX_OPUS": "2"}, ("unlimited", "unlimited", 2)),  # an unlimited band cap keeps green's
                ("amber", {"JARVIS_AMBER_OPUS": "1"}, ("unlimited", "unlimited", 1)),  # a band cap alone applies in its band
                ("green", {"JARVIS_AMBER_OPUS": "1"}, ("unlimited", "unlimited", "unlimited")),
                ("red", {"JARVIS_MAX_CLAUDE_GLOBAL": "2", "JARVIS_RED_GLOBAL": "5"}, (2, "unlimited", "unlimited")),
                ("red", {"JARVIS_RED_OPUS": "0", "JARVIS_MAX_CLAUDE": "4"}, ("unlimited", 4, 0))):
            c = caps.cap_counts(self.mkctx(**dict(self.UNCAPPED, **conf)), "", FakeBand(band))
            self.assertEqual((c["CAP_G"], c["CAP_P"], c["CAP_O"]), want, (band, conf))
        sh = dict(line.split("=", 1) for line in caps.shell_lines(caps.cap_counts(self.mkctx(**self.UNCAPPED), "", FakeBand())))
        self.assertEqual((sh["CAP_G"], sh["CAP_P"], sh["CAP_O"]), ("unlimited",) * 3)
        with self.assertRaises(Die) as e:
            caps.cap_counts(self.mkctx(**dict(self.UNCAPPED, JARVIS_RED_GLOBAL="many")), "", FakeBand("red"))
        self.assertEqual(str(e.exception), "JARVIS_RED_GLOBAL=many: give a whole number or unlimited")

    def test_claim_uncapped(self):
        ctx = self.mkctx(**self.UNCAPPED)
        for i in range(6):
            self.sess(self.path("home/o%d" % i), "busy", 5, "claude-opus-5-5")
        for _ in range(3):
            self.sess(self.root, "busy", 5, "claude-opus-5-5", born_ago=3600)  # older than the spawns: none of theirs
        old = self.pending("old", int(time.time()) - 181, "/x")
        for canon in ("opus", "opus", "unknown", "sonnet", "opus"):
            rc, err, entry = self.claim(canon, ctx=ctx, band="amber")
            self.assertEqual((rc, err, os.path.isfile(entry)), (0, "", True), canon)
        self.assertFalse(os.path.exists(old), "an expired entry still goes")
        c = caps.cap_counts(ctx, "", FakeBand())
        self.assertEqual((c["N_ALL"], c["N_HERE"], c["N_OPUS"]), (14, 8, 13), "every pending spawn still counts")
        self.assertEqual(caps.cap_summary(c), "14 machine-wide (8 here · opus 13) — uncapped")
        self.assertFalse(os.path.exists(os.path.join(self.ctx.state, "audit.log")), "no cap-force")

    def test_zero_is_a_cap(self):
        rc, err, entry = self.claim("opus", ctx=self.mkctx(**dict(self.UNCAPPED, JARVIS_MAX_OPUS="0")))
        self.assertEqual((rc, err.splitlines()[0], os.path.exists(entry)), (1, "jarvis: Claude cap reached: Opus, 0 of 0", False))
        rc, err, entry = self.claim("sonnet", ctx=self.mkctx(**dict(self.UNCAPPED, JARVIS_MAX_OPUS="0")))
        self.assertEqual((rc, err), (0, ""))
        rc, err, entry = self.claim("sonnet", ctx=self.mkctx(**dict(self.UNCAPPED, JARVIS_MAX_CLAUDE="0")))
        self.assertEqual((rc, err.splitlines()[0]), (1, "jarvis: Claude cap reached: this checkout, 1 of 0"))
        rc, err, entry = self.claim("sonnet", ctx=self.mkctx(**dict(self.UNCAPPED, JARVIS_RED_GLOBAL="0")), band="red")
        self.assertEqual((rc, err.splitlines()[0]), (1, "jarvis: Claude cap reached: machine-wide, 1 of 0 (band red: caps lowered)"))

    def test_mixed_claim(self):
        ctx = self.mkctx(**dict(self.UNCAPPED, JARVIS_MAX_OPUS="1"))
        self.sess(self.path("home/o0"), "busy", 5, "claude-opus-5-5")
        for i in range(1, 7):
            self.sess(self.path("home/o%d" % i), "busy", 5, "claude-sonnet-5-5")
        rc, err, entry = self.claim("opus", ctx=ctx)
        self.assertEqual((rc, err.splitlines()[0]), (1, "jarvis: Claude cap reached: Opus, 1 of 1"))
        rc, err, entry = self.claim("sonnet", ctx=ctx)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(caps.cap_summary(caps.cap_counts(ctx, "", FakeBand())), "8 machine-wide (1 here · opus 1 of 1)")

    def test_invalid_refuses_cleanly(self):
        ctx = self.mkctx(**dict(self.UNCAPPED, JARVIS_MAX_CLAUDE="three"))
        entry = self.path("jh/spawning/son.1")
        with self.assertRaises(Die) as e:
            caps.cmd_claim(ctx, ["sonnet", "0", self.BRIEF, entry], br=FakeBand())
        self.assertEqual(str(e.exception), "JARVIS_MAX_CLAUDE=three: give a whole number or unlimited")
        self.assertFalse(os.path.exists(entry))
        with self.assertRaises(Die):
            caps.cmd_claim(ctx, ["sonnet", "1", self.BRIEF, entry], br=FakeBand())  # --force doesn't skip it

    def test_summary_parity(self):
        n = {"N_ALL": 1, "N_HERE": 0, "N_OPUS": 1}
        U = "unlimited"
        cases = [
            ((U, U, U), "green", "1 machine-wide (0 here · opus 1) — uncapped"),
            ((U, U, U), "amber", "1 machine-wide (0 here · opus 1) — uncapped"),
            ((U, U, U), "red", "1 machine-wide (0 here · opus 1) — uncapped"),
            ((4, 3, 2), "green", "1 of 4 machine-wide (0 of 3 here · opus 1 of 2)"),
            ((3, 3, 2), "amber", "1 of 3 machine-wide (0 of 3 here · opus 1 of 2) — band amber caps"),
            ((U, 3, U), "green", "1 machine-wide (0 of 3 here · opus 1)"),
            ((U, 3, U), "amber", "1 machine-wide (0 of 3 here · opus 1)"),  # only the checkout cap: no band ones set
            ((U, U, 0), "red", "1 machine-wide (0 here · opus 1 of 0) — band red caps"),
            ((2, U, U), "amber", "1 of 2 machine-wide (0 here · opus 1) — band amber caps"),
            ((0, 0, 0), "green", "1 of 0 machine-wide (0 of 0 here · opus 1 of 0)"),
        ]
        for (g, p, o), band, want in cases:
            c = dict(n, CAP_G=g, CAP_P=p, CAP_O=o, CAP_BAND=band)
            self.assertEqual(caps.cap_summary(c), want, (g, p, o, band))
            sh = bash_fn("N_ALL=1 N_HERE=0 N_OPUS=1 CAP_G=%s CAP_P=%s CAP_O=%s CAP_BAND=%s; cap_summary" % (g, p, o, band))
            self.assertEqual(sh.stdout.decode(), want + "\n", (g, p, o, band))

    def test_bin_sessions_uncapped(self):
        shutil.rmtree(os.path.join(self.root, "handoffs"))
        shutil.copytree(str(TPL / "handoffs"), os.path.join(self.root, "handoffs"))
        conf = os.path.join(self.root, "handoffs/jarvis.conf")
        with open(conf) as fh:
            text = fh.read().replace("{{MAX_CLAUDE}}", "unlimited").replace("{{AMBER}}", "50").replace("{{RED}}", "75")
        with open(conf, "w") as fh:
            fh.write(text)
        self.put(self.root, "handoffs/OPEN.md", "# Open\nJarvis session: jt-1 · claude/opus\n\n## Running workers\n")
        self.sess(self.path("home/o1"), "busy", 5, "claude-opus-5-5")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": self.path("home"), "JARVIS_HOME": self.path("jh"),
               "CLAUDE_CONFIG_DIR": self.path("cc"), "JARVIS_MODELS_REFRESH_H": "0", "LANG": "C"}
        p = subprocess.run([BASH, "handoffs/bin/jarvis", "sessions"], cwd=self.root, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        self.assertEqual((p.returncode, p.stdout.decode().splitlines()[0]),
                         (0, "claude sessions: 1 machine-wide (1 here · opus 1) — uncapped"), p.stderr)
        with open(conf, "a") as fh:
            fh.write("JARVIS_MAX_OPUS=lots\n")
        p = subprocess.run([BASH, "handoffs/bin/jarvis", "sessions"], cwd=self.root, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("JARVIS_MAX_OPUS=lots: give a whole number or unlimited", p.stderr.decode())
        self.assertNotIn("Traceback", p.stderr.decode())


class CapsContTest(CapsBase):
    BRIEF = CapsClaimTest.BRIEF

    def setUp(self):
        CapsBase.setUp(self)
        self.fb = self.path("fb")
        os.makedirs(os.path.join(self.fb, "lib"))
        with open(os.path.join(self.fb, "jarvis-headless.py"), "w") as fh:
            fh.write(FAKE_HL)
        self.ctx = self.mkctx(lib=os.path.join(self.fb, "lib"))
        self.put(self.root, "handoffs/OPEN.md", "# Open\nJarvis session: jt-1 · claude/opus\n\n## Running workers\n"
                 "- 12:00 · claude/sonnet high · term r1 · handoffs/briefs/a.md · a\n"
                 "- 12:01 · claude/sonnet high · term %s · handoffs/briefs/b.md · b\n" % HL_HERE)
        self.rec("host: headless\nagent: claude\nstate: running\n")
        self.describe(0, {"cli": {"alive": False}, "supervisor": {"alive": False}, "phase": "exited"})

    def rec(self, text):
        self.put(self.root, "handoffs/.jarvis/runs/" + HL_HERE, "run: %s\n%s" % (HL_HERE, text))

    def describe(self, rc, out):
        with open(os.path.join(self.fb, "control.json"), "w") as fh:
            json.dump({"describe": {"rc": rc, "out": out}}, fh)

    def test_cont_ok(self):
        self.assertTrue(caps.cap_cont_ok(self.ctx, HL_HERE))
        with open(os.path.join(self.fb, "calls.log")) as fh:
            self.assertEqual(json.loads(fh.readline()), ["describe", "--root", self.root, "--run=" + HL_HERE])
        self.describe(0, {"cli": {"alive": False}, "supervisor": {}, "phase": "interrupted"})
        self.assertTrue(caps.cap_cont_ok(self.ctx, HL_HERE))
        for rc, out in ((0, {"cli": {"alive": True}, "supervisor": {"alive": False}, "phase": "exited"}),
                        (0, {"cli": {"alive": False}, "supervisor": {"alive": "true"}, "phase": "exited"}),
                        (0, {"cli": {"alive": False}, "supervisor": {"alive": False}, "phase": "running"}),
                        (0, {"phase": ["exited"]}), (1, {"phase": "exited"}), (0, "not json")):
            self.describe(rc, out)
            self.assertFalse(caps.cap_cont_ok(self.ctx, HL_HERE), out)
        self.describe(0, {"phase": "exited"})
        for text in ("host: headless\nagent: codex\nstate: running\n", "host: headless\nagent: claude\nstate: closed\n",
                     "host: tmux\nagent: claude\nstate: running\n"):
            self.rec(text)
            self.assertFalse(caps.cap_cont_ok(self.ctx, HL_HERE), text)
        self.assertFalse(caps.cap_cont_ok(self.ctx, "hl-00000000000000cc"), "no record")
        self.assertFalse(caps.cap_cont_ok(self.ctx, "r1"), "not a headless id")

    def test_claim_replaces_its_own_slot(self):
        claim = CapsClaimTest.claim
        rc, err, entry = claim(self, "sonnet")
        self.assertEqual((rc, err.splitlines()[0]), (1, "jarvis: Claude cap reached: this checkout, 3 of 3"))
        rc, err, entry = claim(self, "sonnet", cont=HL_HERE)
        self.assertEqual((rc, err, os.path.isfile(entry)), (0, "", True))
        self.describe(0, {"cli": {"alive": True}, "phase": "running"})
        rc, err, entry = claim(self, "sonnet", cont=HL_HERE)
        self.assertEqual((rc, err, os.path.exists(entry)), (1, "jarvis: %s can't take its own slot again: not a running headless Claude "
                                                             "run of this checkout whose last invocation has ended\n" % HL_HERE, False))
        rc, err, entry = claim(self, "sonnet", cont="r1")
        self.assertEqual((rc, os.path.exists(entry)), (1, False))


def path_without(tmp, names):
    """A PATH of one folder: every command on PATH but names."""
    farm = os.path.join(tmp, "path-without")
    os.makedirs(farm)
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not os.path.isdir(d):
            continue
        for n in os.listdir(d):
            p = os.path.join(d, n)
            if n in names or os.path.lexists(os.path.join(farm, n)) or not (os.path.isfile(p) and os.access(p, os.X_OK)):
                continue
            os.symlink(p, os.path.join(farm, n))
    return farm


class CapsBinTest(CapsBase):
    """jarvis sessions, _claim and _core caps through bin/jarvis in a throwaway repo; the core.sh wrappers."""

    def setUp(self):
        CapsBase.setUp(self)
        shutil.rmtree(os.path.join(self.root, "handoffs"))
        shutil.copytree(str(TPL / "handoffs"), os.path.join(self.root, "handoffs"))
        conf = os.path.join(self.root, "handoffs/jarvis.conf")
        with open(conf) as fh:
            text = fh.read().replace("{{MAX_CLAUDE}}", "3").replace("{{AMBER}}", "50").replace("{{RED}}", "75")
        with open(conf, "w") as fh:
            fh.write(text + "".join("%s=%s\n" % kv for kv in NUMERIC_CAPS.items()))
        self.put(self.root, "handoffs/OPEN.md", "# Open\nJarvis session: jt-1 · claude/opus\n\n## Running workers\n"
                 "- 12:00 · claude/sonnet high · term r1 · handoffs/briefs/a.md · a\n\n## Next\n")
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": self.path("home"), "JARVIS_HOME": self.path("jh"),
                    "CLAUDE_CONFIG_DIR": self.path("cc"), "JARVIS_MODELS_REFRESH_H": "0", "LANG": "C"}

    def jarvis(self, *args, env=None):
        p = subprocess.run([BASH, "handoffs/bin/jarvis"] + list(args), cwd=self.root, env=env or self.env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def test_sessions_without_jq(self):
        env = dict(self.env, PATH=path_without(self.tmp, {"jq"}))
        self.assertEqual(subprocess.run([BASH, "-c", "command -v jq"], env=env, stdout=subprocess.DEVNULL).returncode, 1)
        busy = self.sess(self.path("home/o1"), "busy", 5, "claude-sonnet-5-5")
        old = self.sess(self.path("home/o2"), "idle", 32400, "claude-sonnet-5-5", born_ago=36000)
        self.sess(self.path("home/o3"), "idle", 3600, "claude-sonnet-5-5", born_ago=7200)
        rc, out, err = self.jarvis("sessions", env=env)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out, "claude sessions: 2 of 3 machine-wide (2 of 3 here · opus 0 of 2) — band amber caps\n"
                              "counting toward the caps (busy, active in the last 10 min, Jarvis's, or being spawned):\n"
                              "  %-7s busy    sonnet  ~/o1  %s\n"
                              "  (OPEN.md here: Jarvis + 1 running Claude worker(s))\n"
                              "idle, open more than 8 h (they burn nothing; close the ones you're done with yourself — jarvis never stops them):\n"
                              "  pid %d · ~/o2 · open 10h00m · last active 9h00m ago\n" % (busy, ("s%d" % busy)[:8], old))
        self.assertEqual(self.jarvis("band", "--claude", env=env)[1], "amber unknown band, treated as amber: jq not installed\n")
        for p in (busy,):
            os.unlink(self.path("cc/sessions/%d.json" % p))
        self.put(self.root, "handoffs/OPEN.md", "# Open\nJarvis session: jt-1\n\n## Running workers\n")
        rc, out, err = self.jarvis("sessions", env=env)
        self.assertEqual(out.splitlines()[1:3], ["counting toward the caps (busy, active in the last 10 min, Jarvis's, or being spawned):",
                                                 "  none"])

    def test_shell_round_trip_and_claim(self):
        weird = self.path("home", "it's \"q\" $x `y` \\ b")
        self.sess(weird, "busy", 5, "claude-opus-5-5")
        self.sess(self.root, "busy", 5, "claude-sonnet-5-5", born_ago=3600)  # older than any spawn below
        rc, js, err = self.jarvis("_core", "caps", "counts")
        self.assertEqual((rc, err), (0, ""))
        want = json.loads(js)
        p = subprocess.run([BASH, "-c", 's=$("$0" handoffs/bin/jarvis _core caps counts --shell) || exit 9; eval "$s"; '
                            'for v in %s; do printf "%%s\\0" "${!v}"; done' % " ".join(caps.FIELDS), BASH],
                           cwd=self.root, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p.returncode, 0, p.stderr)
        got = dict(zip(caps.FIELDS, p.stdout.decode().split("\0")))
        for k in caps.FIELDS:
            v = want[k]
            self.assertEqual(got[k], "\n".join("\t".join(r) for r in v) if isinstance(v, list) else str(v), k)
        self.assertIn(weird, got["CAP_LINES"])
        self.assertEqual((got["N_ALL"], got["N_OPUS"], got["N_HERE"]), ("2", "1", "2"))
        sh = self.jarvis("_core", "caps", "counts", "--shell")[1]
        self.assertEqual([line.split("=", 1)[0] for line in sh.splitlines() if re.match(r"[A-Z_]+=", line)], list(caps.FIELDS))
        self.assertEqual(self.jarvis("_core", "caps", "nope")[0], 2)
        self.assertEqual(self.jarvis("_core", "caps", "counts", "a", "b")[0], 2)
        # _claim through bin/jarvis (jarvis-lock.pl runs it so under the spawn lease)
        entry = self.path("jh/spawning/x.1")
        self.assertEqual(self.jarvis("_claim", "sonnet", "0", "handoffs/briefs/x.md", entry), (0, "", ""))
        self.assertTrue(os.path.isfile(entry))
        rc, out, err = self.jarvis("_claim", "sonnet", "0", "handoffs/briefs/x.md", entry + "b")
        self.assertEqual((rc, err.splitlines()[:1]), (1, ["jarvis: Claude cap reached: machine-wide, 3 of 3 (band amber: caps lowered)"]))
        self.assertIn("  pending spawn x.1 · %s · sonnet" % self.root, err.splitlines())
        self.assertFalse(os.path.exists(entry + "b"))
        self.assertEqual(self.jarvis("_claim")[0], 2)
        self.assertEqual(self.jarvis("_bridge", "band")[1], "amber\tunknown band, treated as amber: no statusline reading yet — check `/usage`\n")

    def test_core_sh_wrappers(self):
        c = {"CAP_BAND": "amber", "CAP_G": 3, "CAP_P": 3, "CAP_O": 2, "N_ALL": 1, "N_HERE": 2, "N_OPUS": 0, "N_OPEN": 2,
             "CAP_LINES": [("12", "s1", "/a/it's $x \"q\"\\", "opus", "busy", "1", "2"), ("-", "p.1", "/b", "sonnet", "pending", "3", "3")],
             "CAP_IDLE": [], "CAP_JARVIS": " s1 s2 "}
        sh = "\n".join(caps.shell_lines(c))
        script = ('core_py() { printf "%s|" "$@" > "$ARGS"; [ "$1 $2 $3" = "caps counts --shell" ] || return 9; printf "%s\\n" "$SH"; }\n'
                  'CAP_IDLE=stale; cap_counts hl-x; printf "rc=%s\\0" "$?"; for v in ' + " ".join(caps.FIELDS) +
                  '; do printf "%s\\0" "${!v}"; done; cap_summary')
        args = self.path("args")
        out = bash_fn(script, env=dict(os.environ, SH=sh, ARGS=args)).stdout.decode().split("\0")
        with open(args) as fh:
            self.assertEqual(fh.read(), "caps|counts|--shell|hl-x|")
        self.assertEqual(out[0], "rc=0")
        self.assertEqual(dict(zip(caps.FIELDS, out[1:12])),
                         {k: caps._lines(v) if isinstance(v, list) else str(v) for k, v in c.items()})
        self.assertEqual(out[12], caps.cap_summary(c) + "\n")
        self.assertEqual(out[12], "1 of 3 machine-wide (2 of 3 here · opus 0 of 2) — band amber caps\n")
        green = dict(c, CAP_BAND="green")
        self.assertEqual(bash_fn('N_ALL=1 CAP_G=3 N_HERE=2 CAP_P=3 N_OPUS=0 CAP_O=2 CAP_BAND=green; cap_summary').stdout.decode(),
                         caps.cap_summary(green) + "\n")
        # a failed count leaves the globals alone and returns its code
        out = bash_fn('core_py() { return 3; }; CAP_G=keep; cap_counts; echo "rc=$? $CAP_G"').stdout.decode()
        self.assertEqual(out, "rc=3 keep\n")
        out = bash_fn('core_py() { printf "%s|" "$@"; return 7; }; cap_claim opus 0 "b c" e; echo " rc=$?"').stdout.decode()
        self.assertEqual(out, "claim|opus|0|b c|e| rc=7\n")


# lib/watch.sh's watcher functions as bash ran them before P5b moved the watcher to the core
# (lib/jarvis_core/watch.py and prompt_guard.py): the parity reference, frozen here, as OLD_RUNS is.
OLD_WATCH = r'''
fastpath_on() { case " $JARVIS_FASTPATH " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

# Return kind<TAB>key<TAB>path only for a fully recognized, allowlisted prompt.
# Python supplies realpath (including missing files below symlinked parents). Missing
# Python, malformed scope, truncated headers and unknown UI shapes all fail closed.
watch_prompt_action() { # $1 run, $2 screen
  local agent brief screen=$2
  agent=$(run_get "$1" agent); brief=$(run_get "$1" brief)
  [ "$(run_get "$1" state)" = running ] && [ -f "$brief" ] && have python3 || return 1
  case "$agent" in codex) fastpath_on trust ;; claude) fastpath_on edit ;; *) return 1 ;; esac || return 1
  # detection saw watch_tick's WATCH_READ_LINES rows; the edit attempt alone re-reads 80, for
  # the header above a full diff. A failed read is an empty screen, which fails closed. The
  # re-read must end with the very rows detection saw (the dedupe key comes from them): if the
  # screen moved between the reads, fail closed and let the prompt path wake Jarvis once.
  if [ "$agent" = claude ]; then
    screen=$(host read "$1" 80 2>/dev/null | sed -e 's/[[:space:]]*$//')
    [ -n "$2" ] && [ "$(printf '%s\n' "$screen" | tail -n "$(printf '%s\n' "$2" | wc -l | tr -d ' ')")" = "$2" ] || return 1
  fi
  python3 -I - "$ROOTP" "$brief" "$agent" "$(run_get "$1" spawned)" "$screen" <<'PY'
import os, re, sys
from pathlib import Path

root, brief, agent, spawned, screen = sys.argv[1:]
def deny():
    sys.exit(1)

# Do not interpret terminal escape/control sequences as a path or an approval.
if any(ord(c) < 32 and c not in "\n\t" for c in screen):
    deny()
raw_lines = [s.rstrip() for s in screen.splitlines()]
# Both layouts below are copied from live screens (Claude Code 2.1.311, Codex
# 0.157.1; eval/terminals/41-48). Any other shape, wording or width fails closed.
if agent == "codex":
    # The trust prompt is a full screen of its own: blank rows, then exactly
    #   Folder access / <checkout path, maybe wrapped> / blank / the paragraph /
    #   blank / › 1. Trust and continue / 2. Quit / blank / enter continue · esc quit
    rows = raw_lines
    while rows and not rows[0]:
        rows = rows[1:]
    gaps = [i for i, s in enumerate(rows) if not s]
    if len(gaps) != 3 or rows[0] != "  Folder access" or gaps[0] < 2:
        deny()
    folder, para, menu, foot = rows[1:gaps[0]], rows[gaps[0] + 1:gaps[1]], rows[gaps[1] + 1:gaps[2]], rows[gaps[2] + 1:]
    text = "Trust this folder? Codex can read, edit, and run files here, subject to your permission settings. " \
        "Folder settings can run code automatically, even without a model request. " \
        "Continue only if you trust these files. Your trust decision will be saved."
    if any(not s.startswith("  ") or s[2:3] == " " for s in folder + para) or " ".join(s[2:] for s in para) != text \
            or menu != ["› 1. Trust and continue", "  2. Quit"] or foot != ["  enter continue · esc quit"]:
        deny()
    # A wrapped path is split mid-word, so its rows join with nothing between them.
    shown = "".join(s[2:] for s in folder)
    try:
        if not os.path.isabs(shown) or not os.path.samefile(shown, root):
            deny()
    except OSError:
        deny()
    # Trust highlighted: Enter confirms it. A digit only moves the highlight in
    # this menu, so with Quit highlighted nothing is sent (the menu check above).
    print("trust\tenter\ttrust")
    sys.exit(0)

# Claude's edit dialog ends the screen, nothing in a box or gutter:
#   ⏺ Update|Write(<path>)        the tool header, if it hasn't scrolled off
#   ──────────                    full-width rule
#    Edit file | Create file | Overwrite file
#    <path>                       one row; a long one is shortened to …<tail>
#   ╌╌╌╌╌╌╌╌╌╌                    then diff rows, then ╌╌╌╌╌╌╌╌╌╌ again
#    Do you want to make this edit to <name>? | create <name>? | overwrite <name>?
#    ❯ 1. Yes / 2. Yes, and switch to accept edits (…) / 3. No / blank / footer
# The path comes only from the row under the title. Diff rows are untrusted text,
# but each starts with its line number or, wrapped, with 3+ spaces, so none can
# pass for a rule or title row (column 0 or 1).
kinds = {"Edit file": ("Update", r"make this edit to"), "Create file": ("Write", r"create"),
         "Overwrite file": ("Write", r"overwrite")}
tail = raw_lines
while tail and not tail[-1]:
    tail = tail[:-1]
if len(tail) < 12 or tail[-1] != " Esc to cancel · Tab to amend" or tail[-2] != "":
    deny()
end = len(tail) - 2
opts = [i for i in range(end) if tail[i].startswith(" ❯ 1. ")]
if len(opts) != 1 or tail[end - 1] != "   3. No":
    deny()
idx = opts[0] - 1   # the question, and the only prompt-like row on the screen
if any(re.search(r"(?i)would you like|do you want|bash command|allow once", s) for i, s in enumerate(tail) if i != idx):
    deny()
option2 = " ".join(s.strip() for s in tail[opts[0] + 1:end - 1])
if tail[opts[0]] != " ❯ 1. Yes" or not tail[opts[0] + 1].startswith("   2. ") \
        or any(not s.startswith("      ") for s in tail[opts[0] + 2:end - 1]) \
        or option2 != "2. Yes, and switch to accept edits (auto-approve file edits and common file commands) for this session (shift+tab)":
    deny()
low = idx - 1
if low < 5 or not re.fullmatch(r"╌{20,}", tail[low]):
    deny()
high = low - 1
while high >= 0 and re.match(r" {0,6}\d+(?: |$)| {3,}\S", tail[high]):
    # A row that echoes a tool header or dialog title is not trusted as plain diff.
    if re.search(r"⏺|(?:Edit|Create|Overwrite) file", tail[high]):
        deny()
    high -= 1
if high < 3 or tail[high] != tail[low] or len(tail[high - 3]) != len(tail[low]) \
        or not re.fullmatch(r"─+", tail[high - 3]) or high == low - 1:
    deny()
title, path = tail[high - 2][1:], tail[high - 1][1:]
if tail[high - 2][:1] != " " or tail[high - 1][:1] != " " or title not in kinds:
    deny()
tool, ask = kinds[title]
prompt = re.fullmatch(r" Do you want to " + ask + r" ([^/?]+)\?", tail[idx])
if not prompt or not path or path != path.strip() or os.path.basename(path) != prompt[1]:
    deny()
# Above the dialog: no rule or title row (dialog chrome there means this
# "dialog" sits inside another one), and the nearest line, if any is visible, is
# the matching tool header, not itself under another pending edit header.
if any(re.fullmatch(r"─{20,}|╌{20,}| (?:Edit|Create|Overwrite) file", s) for s in tail[:high - 3]):
    deny()
above = [s.strip() for s in tail[:high - 3] if s.strip()]
if above:
    head = re.fullmatch(r"⏺ (Update|Write)\(([^()]+)\)", above[-1])
    if not head or head[1] != tool or head[2] != path or (len(above) > 1 and re.match(r"⏺ (?:Update|Write)\(", above[-2])):
        deny()

def resolve(p):
    if not re.fullmatch(r"[A-Za-z0-9_./@+ -]+", p) or ".." in p.split("/"):
        deny()
    lexical = os.path.abspath(os.path.join(root, p))
    try:
        real = str(Path(lexical).resolve())
        # Even an intermediate symlink outside followed by one back inside is
        # outside this allowlist. Check each prefix, including missing parents.
        prefix = lexical
        while prefix != root and os.path.commonpath([root, prefix]) == root:
            if os.path.commonpath([root, str(Path(prefix).resolve())]) != root:
                deny()
            prefix = os.path.dirname(prefix)
    except (OSError, RuntimeError):
        deny()
    if any(os.path.commonpath([root, x]) != root for x in (lexical, real)):
        deny()
    return lexical, real

lexical, real = resolve(path)
try:
    content = Path(brief).read_text()
    scopes = re.findall(r"(?ms)^## Scope\s*\n(.*?)(?=^## |\Z)", content)
    if len(scopes) != 1:
        deny()
    def entries(label):
        rows = re.findall(r"(?m)^- " + label + r":(.*)$", scopes[0])
        if len(rows) > 1 or (label == "May touch" and not rows):
            deny()
        if not rows or rows[0].strip().lower() in ("", "none"):
            return []
        result = []
        for entry in rows[0].split(","):
            entry = entry.strip()
            spans = re.findall(r"`([^`]*)`", entry)
            if re.fullmatch(r"`[^`]*`", entry):
                entry = spans[0]
            elif len(spans) == 1 and entry.count("`") == 2:
                # Prose around one backticked path ("root `handoffs/`", "new files in `x/`").
                # As an exclusion it names the whole path, which only widens it; as a
                # grant the prose may narrow it, so the entry grants nothing.
                if label == "May touch":
                    continue
                entry = spans[0]
            elif "`" in entry or re.search(r"\s", entry):
                deny()
            a, b = resolve(entry)
            result.append((a, b, entry.endswith("/") or os.path.isdir(a)))
        return result
    allow, block = entries("May touch"), entries("Must not touch")
    def matches(entry, folded=False):
        a, b, directory = entry
        xs, ys = (lexical, real), (a, b)
        if folded:
            xs, ys = [x.casefold() for x in xs], [y.casefold() for y in ys]
        return any(x == y or (directory and x.startswith(y.rstrip("/") + "/"))
                   for x in xs for y in ys)
    def same(entry):  # the file, or a folder above it, is an existing exclusion
        a, b, directory = entry
        p = real
        while os.path.commonpath([root, p]) == root:
            if os.path.exists(p) and os.path.exists(b) and os.path.samefile(p, b):
                return True
            if not directory or p == root:
                return False
            p = os.path.dirname(p)
        return False
    # Be conservative on every filesystem: case variants of an exclusion stay
    # excluded, and an allow entry with different casing never grants access.
    if (not any(map(matches, allow)) or any(matches(e, True) for e in block)
            or any(map(same, block)) or any(matches(e, True) and not matches(e) for e in allow)):
        deny()
    for candidate in (lexical, real):
        rel = os.path.relpath(candidate, root)
        parts = rel.lower().split("/")
        name = parts[-1]
        if any(p in (".claude", ".git") for p in parts) or name.startswith(("settings", ".env")) or name.endswith((".pem", ".key")) or name == "jarvis.conf":
            deny()
        if parts[0] == "handoffs":
            # Only an identifiable handoff from this run, explicitly listed as a
            # file, can bypass the root handoffs exclusion. New/unknown ones wake.
            if len(parts) != 2 or not name.endswith(".md") or not any(a == lexical and not d for a, b, d in allow):
                deny()
            handoff = Path(candidate)
            owners = re.findall(r"(?m)^brief:\s*(\S+)\s*$", handoff.read_text())
            if owners != [brief] or handoff.stat().st_mtime < int(spawned):
                deny()
    print("edit\tenter\t" + os.path.relpath(lexical, root))
except (OSError, ValueError):
    deny()
PY
}

pending_put() { # $1 = opened, $2 = kinds, $3 = events, $4 = nojarvis, $5 = told; written to a temp file, then moved
  local tmp
  mkdir -p "$STATE" && tmp=$(mktemp "$STATE/.pending.XXXXXX") || return 1
  printf 'opened: %s\nkinds: %s\nevents: %s\nnojarvis: %s\ntold: %s\n' "$1" "$2" "$(printf '%s' "$3" | tr '\n' ' ')" "$4" "${5:-}" > "$tmp" \
    && mv "$tmp" "$PENDING"
}

pending_lock() { # short: a tick's merge or an ack
  local i=0
  mkdir -p "$STATE" || return 1
  until mkdir "$STATE/watch.pending.lock" 2>/dev/null; do
    i=$((i + 1))
    if [ $i -ge 50 ]; then
      [ $(( $(now) - $(mtime "$STATE/watch.pending.lock") )) -ge 30 ] && rmdir "$STATE/watch.pending.lock" 2>/dev/null && continue
      return 1
    fi
    sleep 0.1
  done
}
pending_unlock() { rmdir "$STATE/watch.pending.lock" 2>/dev/null; return 0; }

watch_pending_ack() { # $1 = the token jarvis status showed: clears exactly that batch, never a newer one
  local tok=${1:-} cur
  [ -n "$tok" ] || die "usage: jarvis watch --ack <token> (jarvis status shows it beside the alerts)"
  pending_lock || die "can't lock $STATE/watch.pending.lock: try again"
  if [ ! -f "$PENDING" ]; then pending_unlock; echo "no alerts waiting"; return 0; fi
  cur=$(pending_token)
  if [ "$cur" != "$tok" ]; then
    pending_unlock
    die "stale ack: alerts arrived after the ones you saw (kept, all of them): run jarvis status again"
  fi
  cur=$(pending_get kinds)
  rm -f "$PENDING"
  pending_unlock
  watch_log acked "$cur"
  echo "acknowledged the alerts ($tok)"
}

# A worker's last hook event (jarvis hook event) of its own run since it was spawned, so
# a respawn of the brief starts clean and the old worker's late lines (its ended after
# jarvis close) don't count; a line with no run counts for none: "<t> <kind> <turn> <line>", where turn
# is when its current turn began (its last working event, else the spawn) and line the
# event's line number (with t, the dedup key). Empty: no events file, or an agent that
# writes none (Claude does; Codex, OpenCode and agy on tmux).
# A headless run's rows also carry "invocation" and "generation": only its current
# invocation's count ($2 = its generation), so an old invocation's ended never wins after
# a resume.
watch_event() { # $1 = run, $2 = a headless run's current generation
  local brief f
  case "$(run_get "$1" agent)" in claude|codex|opencode|agy) ;; *) return 0 ;; esac
  brief=$(run_get "$1" brief)
  f="$STATE/events/$(basename "${brief:-@}" .md).jsonl"
  [ -n "$brief" ] && [ -f "$f" ] || return 0
  awk -v sp="$(run_get "$1" spawned | grep -Ex '[0-9]+' || echo 0)" -v run="$1" -v gen="${2:-}" '
    match($0, /^[{]"t":[0-9]+,"kind":"[a-z]+","run":"[^"]*"/) {
      h = substr($0, 6, RLENGTH - 6); t = h; sub(/,.*/, "", t); k = h; sub(/.*"kind":"/, "", k); sub(/".*/, "", k)
      r = h; sub(/.*"run":"/, "", r)
      if (r != run || t + 0 < sp + 0 || k !~ /^(working|stop|permission|waiting|ended)$/) next
      if (gen != "" && index($0, ",\"generation\":\"" gen "\"") == 0) next
      if (k == "working") w = t
      lt = t; lk = k; ln = NR }
    END { if (ln) print lt, lk, (w ? w : sp + 0), ln }' "$f"
}

handoff_since() { # $1 = brief, $2 = epoch: a handoff for the brief in handoffs/, written (or rewritten) at or after it
  local ho b
  [ -n "$1" ] || return 1
  for ho in "$H"/*.md; do
    [ -f "$ho" ] || continue
    case "${ho##*/}" in OPEN.md|OPEN.*.md|OPEN-*.md|TEMPLATE.md|JARVIS.md|LESSONS.md|NOTES.md) continue ;; esac
    # the brief's path on its brief: line as merge finds it, with ./, quotes or a note
    # around it; it must end there (x.md.old isn't x.md)
    # an absolute path counts when it is this checkout's (as git or pwd -P names it) plus the brief
    b=$(field brief "$ho" | sed 's#^[^A-Za-z0-9_/]*##')
    case "$b" in
      "$ROOT/${1#./}"|"$ROOT/${1#./}"[!A-Za-z0-9_.-]*|"$ROOTP/${1#./}"|"$ROOTP/${1#./}"[!A-Za-z0-9_.-]*) ;;
      *) b=${b#"${b%%[!/]*}"}; case "$b" in "${1#./}"|"${1#./}"[!A-Za-z0-9_.-]*) ;; *) continue ;; esac ;;
    esac
    # one still waiting on its checks isn't the handoff yet (see handoff_checks_pending)
    case "$(field status "$ho")" in done|"done "*) handoff_checks_pending "$ho" && continue ;; esac
    [ "$(mtime "$ho")" -ge "$2" ] && return 0
  done
  return 1
}

# A done handoff whose ## Checks run still holds a placeholder (RESULTS PENDING, a lone
# TBD, an empty body) is a worker that wrote it before its checks finished: the wake
# waits for the rewrite. No ## Checks run heading at all is not pending.
handoff_checks_pending() { # $1 = handoff
  awk '
    /^## / { if (on) exit; if ($0 ~ /^## Checks run[[:space:]]*$/) { on = 1; found = 1 }; next }
    on {
      l = tolower($0)
      if (l ~ /results pending|full_brew2|check_pending|checks pending/) p = 1
      t = l; sub(/^[[:space:]]*([-*+][[:space:]]*)?/, "", t); sub(/[[:space:]]*$/, "", t)
      if (t ~ /^(pending|tbd|todo|running\.\.\.|in progress(\.\.\.)?)$/) p = 1
      if (t != "") body = 1
    }
    END { exit !(found && (p || !body)) }' "$1" 2>/dev/null
}
'''
GUARD_HEREDOC = re.search(r"<<'PY'\n(.*?\n)PY\n", OLD_WATCH, re.S).group(1)
TERMINALS = HERE / "terminals"
FP_RULE = "─" * 80
FP_DASH = "╌" * 80


def capture(n):
    """eval/terminals/<n>-*.txt as the watcher holds a screen: no trailing newline."""
    (f,) = TERMINALS.glob("%d-*.txt" % n)
    return f.read_text(encoding="utf-8").rstrip("\n")


def fp_box(header, path, question, rows="", title="Edit file", opt1=" ❯ 1. Yes"):
    """selftest's fp_box: the live Claude Code 2.1.311 edit dialog at 80 columns."""
    out = (header + "\n\n") if header else ""
    out += "%s\n %s\n %s\n%s\n" % (FP_RULE, title, path, FP_DASH)
    out += (rows + "\n") if rows else ""
    out += " 1 -old = 1\n 1 +new = 1\n%s\n %s\n%s\n" % (FP_DASH, question, opt1)
    out += ("   2. Yes, and switch to accept edits (auto-approve file edits and common file\n"
            "      commands) for this session (shift+tab)\n   3. No\n\n Esc to cancel · Tab to amend")
    return out


def fp_edit(path, name=None):
    return fp_box("⏺ Update(%s)" % path, path, "Do you want to make this edit to %s?" % (name or os.path.basename(path)))


def fp_trust(folder_rows, option1="› 1. Trust and continue", extra=""):
    """The live Codex 0.157.1 trust screen (eval/terminals/47), folder rows replaced."""
    rows = capture(47).split("\n")
    i = rows.index("  Folder access")
    j = rows.index("", i)
    rows[i + 1:j] = folder_rows
    out = "\n".join(rows).replace("› 1. Trust and continue", option1)
    return out + extra


class PromptGuardTest(Temp):
    """prompt_guard.evaluate on the live captures and on everything it must deny, each case
    also run through the bash watcher's own heredoc (OLD_WATCH): the two must agree on every screen."""

    BRIEF = "handoffs/briefs/fp.md"

    def setUp(self):
        Temp.setUp(self)
        self.root = os.path.join(os.path.realpath(self.tmp), "repo")
        self.out = os.path.join(os.path.realpath(self.tmp), "outside")
        for d in ("src", "config", ".claude", ".git/info", "handoffs/briefs"):
            os.makedirs(os.path.join(self.root, d))
        os.makedirs(self.out)
        for f in ("src/widget.py", "src/private.py", "src/secret.py", "src/long.py", "config/settings.py"):
            write(os.path.join(self.root, f))
        os.symlink(self.out, os.path.join(self.root, "src/escape"))
        os.symlink(os.path.join(self.root, "src"), os.path.join(self.out, "back"))
        os.symlink("../.claude", os.path.join(self.root, "src/hidden"))
        os.symlink("../config/settings.py", os.path.join(self.root, "src/alias.py"))
        self.spawned = str(int(time.time()) - 100)

    def scope(self, may, must="none"):
        write(os.path.join(self.root, self.BRIEF), "# fast path\nworker: claude\n\n## Scope\n- May touch: %s\n- Must not touch: %s\n" % (may, must))

    def heredoc(self, screen, agent):
        p = subprocess.run([PY, "-I", "-", self.root, self.BRIEF, agent, self.spawned, screen], input=GUARD_HEREDOC.encode(),
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=self.root)
        if p.returncode != 0:
            return None
        return tuple(p.stdout.decode().rstrip("\n").split("\t"))

    def judge(self, screen, agent="claude"):
        got = prompt_guard.evaluate(self.root, self.BRIEF, agent, self.spawned, screen)
        if agent in ("claude", "codex"):  # watch_prompt_action never ran the heredoc for another agent
            self.assertEqual(got, self.heredoc(screen, agent), "the Python guard and the bash heredoc disagree on:\n" + screen)
        return got

    def allowed(self, screen, path, agent="claude"):
        self.assertEqual(self.judge(screen, agent), ("edit", "enter", path), screen)

    def denied(self, screen, agent="claude"):
        self.assertIsNone(self.judge(screen, agent), screen)

    def test_live_edit_captures(self):
        for n, f in ((41, "widget"), (43, "helpers"), (44, "widget"), (46, "widget"), (49, "long")):
            with self.subTest(capture=n):
                self.scope("`src/`")
                self.allowed(capture(n), "src/%s.py" % f)
                self.scope("`src/%s.py`" % f)
                self.allowed(capture(n), "src/%s.py" % f)
                self.scope("`src/other.py`")
                self.denied(capture(n))
                self.scope("`src/`", "`src/%s.py`" % f)
                self.denied(capture(n))
                self.scope("`src/`", "`src/`")
                self.denied(capture(n))
                self.scope("`src/`")
                self.denied(capture(n), agent="codex")
                self.denied(capture(n), agent="opencode")

    def test_live_captures_always_denied(self):
        for may in ("`src/`", "`src/marker.txt`", "`src/`, `src/very/`"):
            self.scope(may)
            self.denied(capture(42))  # a path shortened to …tail
            self.denied(capture(45))  # a Bash command
            self.denied(capture(45), agent="codex")

    def test_live_trust_captures(self):
        self.scope("`src/`")
        half = len(self.root) // 2
        for rows in (["  " + self.root], ["  " + self.root[:half], "  " + self.root[half:]]):
            self.assertEqual(self.judge(fp_trust(rows), "codex"), ("trust", "enter", "trust"))
            self.denied(fp_trust(rows), agent="claude")
            self.denied(fp_trust(rows, option1="  1. Trust and continue").replace("  2. Quit", "› 2. Quit"), agent="codex")
            self.denied(fp_trust(rows, extra="\n  more text"), agent="codex")
        for n in (47, 48):  # as captured: another machine's folder
            self.denied(capture(n), agent="codex")
        self.denied(fp_trust(["  " + self.out]), agent="codex")
        self.denied(fp_trust(["  " + self.root + "/src"]), agent="codex")
        self.denied(fp_trust(["  repo"]), agent="codex")
        self.denied(fp_trust(["  " + self.root[:half], "   " + self.root[half:]]), agent="codex")
        link = os.path.join(self.out, "link")
        os.symlink(self.root, link)
        self.assertEqual(self.judge(fp_trust(["  " + link]), "codex"), ("trust", "enter", "trust"), "the same folder by another name")

    def test_synthetic_layouts(self):
        self.scope("`src/`")
        self.allowed(fp_edit("src/widget.py"), "src/widget.py")
        self.allowed(fp_box("⏺ Write(src/new.py)", "src/new.py", "Do you want to create new.py?", title="Create file"), "src/new.py")
        self.allowed(fp_box("", "src/new.py", "Do you want to make this edit to new.py?"), "src/new.py")
        rows = "\n".join(" %d  ctx = %d" % (i, i) for i in range(2, 22))
        self.allowed(fp_box("⏺ Update(src/widget.py)", "src/widget.py", "Do you want to make this edit to widget.py?", rows), "src/widget.py")
        self.allowed(fp_edit(self.root + "/src/widget.py"), "src/widget.py")
        self.allowed(fp_edit("src/widget.py") + "\n   \n\n", "src/widget.py")
        for screen in (
            capture(44).replace("⏺ Write(", "⏺ Update("),
            fp_box("⏺ Update(src/new.py)", "src/new.py", "Do you want to create new.py?", title="Create file"),
            fp_box("⏺ Update(src/new.py)", "src/new.py", "Do you want to create new.py?"),
            fp_box("⏺ Update(src/widget.py)", "src/widget.py", "Do you want to make this edit to widget.py?", opt1=" ❯ 1. Yes, allow all edits during this session"),
            fp_edit("src/widget.py").replace("switch to accept edits", "allow all edits"),
            fp_edit("src/widget.py").replace(" ❯ 1. Yes\n", "   1. Yes\n").replace("   3. No", " ❯ 3. No"),
            fp_edit("src/widget.py").replace("\n src/widget.py\n", "\n src/widget.py\n src/other.py\n"),
            "\n".join(fp_edit("src/widget.py").split("\n")[5:]),
            fp_edit("src/widget.py").replace(" 1 +new = 1\n", " 1 +new = 1\n continued text\n"),
            "Edit file: src/new.py\nDo you want to make this edit to new.py?\n❯ 1. Yes",
            fp_edit("src/widget.py", "other.py"),
            "Do you want to make this edit to widget.py?\n❯ 1. Yes",
            fp_box("⏺ Update(src/widget.py)", "src/private.py", "Do you want to make this edit to private.py?"),
            "⏺ Update(src/widget.py)\n⏺ Bash(echo hello)\nDo you want to proceed?\n❯ 1. Yes",
            fp_edit("src/widget.py") + "\n  some text below the dialog",
            fp_box("⏺ Update(scripts/foo.sh)", "scripts/foo.sh", "Do you want to make this edit to foo.sh?", "⏺ Update(src/foo.sh)"),
            fp_box("⏺ Update(src/x.py)", "src/x.py", "Do you want to make this edit to x.py?", " 3 +⏺ Update(src/foo.sh)"),
            fp_box("⏺ Update(src/x.py)", "src/x.py", "Do you want to make this edit to x.py?",
                   "⏺ Update(src/foo.sh)\n\n%s\n Edit file\n src/foo.sh\n%s" % (FP_RULE, FP_DASH)),
            fp_box("⏺ Update(src/x.py)", "src/x.py", "Do you want to make this edit to x.py?",
                   "".join(" %d +x\n" % i for i in (3, 4, 5, 6)) + FP_DASH + "\n Do you want to make this edit to x.py?\n ❯ 1. Yes"),
            "⏺ Update(src/a.py)\n\n" + fp_edit("src/widget.py"),
            "",
        ):
            with self.subTest(screen=screen[-200:]):
                self.denied(screen)

    def test_control_characters(self):
        self.scope("`src/`")
        for bad in ("\x1b[0m", "\x07", "\r", "\x1f", "\x0b"):
            self.denied(fp_edit("src/widget.py").replace(" Edit file", " Edit file" + bad))
        self.denied(fp_edit("src/widget.py").replace("src/widget.py", "src/\x1b[1mwidget.py"))
        self.denied(fp_trust(["  " + self.root], extra="\x1b[0m"), agent="codex")

    def test_paths_outside_or_protected(self):
        self.scope("`src/`, `.claude/`, `.git/`, `config/`, `handoffs/`")
        for path in ("other.py", "src/../src/widget.py", ".claude/rules.md", ".git/info/exclude", "config/settings.py",
                     "config/settings.local.json", "config/.env.local", "config/server.pem", "config/server.key",
                     "config/jarvis.conf", "config/Jarvis.conf", "config/.ENV", "handoffs/OPEN.md", "src/escape/new.py",
                     "src/escape/back/widget.py", "src/hidden/new.py", "src/alias.py", self.out + "/new.py", "src/a;b.py",
                     "src/$x.py"):
            with self.subTest(path=path):
                self.denied(fp_edit(path))

    def test_case_folded_exclusions(self):
        os.link(os.path.join(self.root, "src/private.py"), os.path.join(self.root, "src/hard.py"))
        for may, must, path in (("`src/`", "`src/secret.py`", "src/Secret.py"), ("`src/`", "`SRC/`", "src/widget.py"),
                                ("`src/widget.py`", "none", "src/Widget.py"), ("`src/`", "`src/private.py`", "src/hard.py"),
                                ("`src/`", "`src/escape/`", "src/escape/x.py")):
            with self.subTest(must=must, path=path):
                self.scope(may, must)
                self.denied(fp_edit(path))

    def test_scope_parsing(self):
        for scope in ("`src/`\n- May touch: `src/`", "src/ and more", "`src/` `x`", "", "none"):
            self.scope(scope)
            self.denied(fp_edit("src/widget.py"))
        self.scope("new files in `src/`")  # prose around a grant grants nothing
        self.denied(fp_edit("src/widget.py"))
        self.scope("`src/`", "root `src/widget.py` itself")  # as an exclusion it still excludes
        self.denied(fp_edit("src/widget.py"))
        self.scope("src/widget.py")  # a bare path, no prose
        self.allowed(fp_edit("src/widget.py"), "src/widget.py")
        write(os.path.join(self.root, self.BRIEF), "## Scope\n- May touch: `src/`\n## Scope\n- May touch: `src/`\n")
        self.denied(fp_edit("src/widget.py"))
        os.unlink(os.path.join(self.root, self.BRIEF))
        self.denied(fp_edit("src/widget.py"))

    def test_handoff_edits(self):
        mine = os.path.join(self.root, "handoffs/mine.md")
        self.scope("`handoffs/mine.md`")
        write(mine, "# phase\nstatus: blocked\nbrief: %s\n" % self.BRIEF)
        self.allowed(fp_edit("handoffs/mine.md"), "handoffs/mine.md")
        self.scope("`handoffs/`")
        self.denied(fp_edit("handoffs/mine.md"))  # only as a listed file
        self.scope("`handoffs/mine.md`")
        write(mine, "# phase\nbrief: handoffs/briefs/other.md\n")
        self.denied(fp_edit("handoffs/mine.md"))
        write(mine, "# phase\nbrief: %s\nbrief: %s\n" % (self.BRIEF, self.BRIEF))
        self.denied(fp_edit("handoffs/mine.md"))
        write(mine, "# phase\nbrief: %s\n" % self.BRIEF)
        old = int(self.spawned) - 50
        os.utime(mine, (old, old))
        self.denied(fp_edit("handoffs/mine.md"))  # written before this run
        os.utime(mine, None)
        self.scope("`handoffs/new.md`")
        self.denied(fp_edit("handoffs/new.md"))  # unknown: wakes
        self.scope("`handoffs/briefs/fp.md`")
        self.denied(fp_edit("handoffs/briefs/fp.md"))
        self.spawned = "soon"
        self.scope("`handoffs/mine.md`")
        self.denied(fp_edit("handoffs/mine.md"))

    def test_tail_matches(self):
        full = fp_edit("src/widget.py")
        tail15 = "\n".join(full.split("\n")[-15:])
        moved = full.replace("+new = 1", "+newer = 1")
        cases = [(full, tail15, True), (full, "\n".join(moved.split("\n")[-15:]), False), (full, "", False),
                 (tail15, full, False), (full, full, True), ("", "x", False), ("a\nb", "b", True), ("a\nb\n", "b", False),
                 ("a\nb", "b\n", False), ("a\nb", "a", False)]
        for screen, seen, want in cases:
            self.assertIs(prompt_guard.tail_matches(screen, seen), want, (screen[-40:], seen[-40:]))
            p = bash_fn('[ -n "$2" ] && [ "$(printf \'%s\\n\' "$1" | tail -n "$(printf \'%s\\n\' "$2" | wc -l | tr -d \' \')")" = "$2" ]',
                        screen, seen, check=False)
            self.assertEqual(p.returncode == 0, want, "the bash watcher's re-read check: %r" % seen[-40:])

    def test_screen_text(self):
        raw = "a  \nb\t\r\n\n  c \x0b\n\n\n"
        self.assertEqual(prompt_guard.screen_text(raw), "a\nb\n\n  c")
        p = bash_fn('x=$(printf \'%s\' "$1" | sed -e \'s/[[:space:]]*$//\'); printf \'%s\' "$x"', raw)
        self.assertEqual(p.stdout.decode(), prompt_guard.screen_text(raw))

    def test_heredoc_is_the_source(self):
        """The ported body is the heredoc's, line for line, apart from the documented seams."""
        src = (LIB / "jarvis_core/prompt_guard.py").read_text(encoding="utf-8")
        for line in GUARD_HEREDOC.split("\n"):
            s = line.strip()
            if not s or s in ('print("trust\\tenter\\ttrust")', "sys.exit(0)", "sys.exit(1)", "def deny():", "import os, re, sys",
                              "root, brief, agent, spawned, screen = sys.argv[1:]", "content = Path(brief).read_text()",
                              'print("edit\\tenter\\t" + os.path.relpath(lexical, root))', "from pathlib import Path"):
                continue
            self.assertIn(s, src, "the bash guard's line missing from prompt_guard.py")


# runs.sh and what's left of watch.sh, then the frozen bash watcher (OLD_WATCH) over them
WATCH_PRELUDE = ('cd "$1" || exit 1; ROOT=$2; ROOTP=$3; shift 3; H=handoffs; STATE=handoffs/.jarvis; OPEN=handoffs/OPEN.md; '
                 '. "$L/runs.sh"; . "$L/lead.sh"; . "$L/watch.sh"\n') + OLD_WATCH + "\n"


def watch_ctx(root, rootp=None, **config):
    cfg = {"JARVIS_FASTPATH": "trust edit nudge", "JARVIS_AGY_QUOTA_REFRESH_MIN": "0", "JARVIS_AGY_BIN": "/nonexistent/agy"}  # never the host's agy
    cfg.update(config)
    return context.Context(root, rootp or os.path.realpath(root), "handoffs/OPEN.md", "fakeh", "lead", "", os.path.join(root, "jh"),
                           os.path.join(root, "cc"), BASH, os.path.join(root, "handoffs/bin/jarvis"), root, str(LIB), [],
                           context.Config(cfg))


class WatchBase(ProcTemp):
    def setUp(self):
        ProcTemp.setUp(self)
        self.root = os.path.join(os.path.realpath(self.tmp), "repo")
        os.makedirs(os.path.join(self.root, "handoffs/.jarvis"))
        self.ctx = watch_ctx(self.root)
        self.state = self.ctx.state

    def sh(self, script, *args, ctx=None, check=True):
        ctx = ctx or self.ctx
        return bash_fn(WATCH_PRELUDE + script, self.root, ctx.root, ctx.rootp, *args, check=check)

    def py_ack(self, tok):
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                rc = watch.watch_pending_ack(self.ctx, tok)
            err = ""
        except Die as e:
            rc, err = e.code, "jarvis: %s\n" % e.msg
        return rc, out.getvalue(), err


class ProviderWatchTest(WatchBase):
    def setUp(self):
        super().setUp()
        from types import SimpleNamespace
        self.ctx = SimpleNamespace(rootp=self.root, state=self.state, jhome=os.path.join(self.tmp,"home"), lib=str(LIB))
        spec = importlib.util.spec_from_file_location("watch_test_telemetry", LIB.parent / "jarvis-telemetry.py")
        self.tm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tm)
        self.patch = unittest.mock.patch.dict(runs._TELEMETRY, {"mod":self.tm})
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.at = int(time.time()*1000)-10000
        self.emit({"event":"run.start","source":"registry","role":"worker","native_run":"worker-a","agent":"codex",
                   "model":"model-a","binding":{"spawned_epoch":self.at//1000}})
        self.emit({"event":"invocation.start","native_run":"worker-a","generation":"gen-a","invocation":1})

    def emit(self, payload):
        return self.tm.Ledger(self.root,self.ctx.jhome,now_ms=self.at).emit(payload)

    def limits(self):
        return [e for e in self.tm.read_events(self.root)["events"] if e["event"]=="provider.limit"]

    def observe(self, text="rate_limit_exceeded (429)", ok=True, **kw):
        watch.provider_observe(self.ctx,text,ok,"codex","model-a",native_run="worker-a",**kw)

    def test_frozen_screen_empty_failed_and_rearm(self):
        self.observe()
        first = self.limits()
        self.assertEqual(len(first),1)
        self.observe(); self.observe("",False); self.observe("all fine",False); self.observe("   "); self.observe()
        self.assertEqual(self.limits(),first)
        self.observe("working on the task")
        self.observe()
        self.assertEqual(len(self.limits()),2)
        # The state holds hashes/identity and first timestamps, never the captured text.
        state = list(Path(self.state).glob("provider-episode-*.json"))
        self.assertEqual(len(state),1)
        self.assertNotIn("rate_limit",state[0].read_text())
        mirror = self.tm.read_events(self.root,scope="machine",jarvis_home=self.ctx.jhome)
        self.assertTrue(mirror["ok"])
        self.assertEqual(len(mirror["events"]),2)

    def test_new_turn_invocation_and_stderr(self):
        self.observe()
        self.emit({"transition":"working","native_run":"worker-a","generation":"gen-a","turn_id":"turn-new"})
        self.observe()
        self.assertEqual(len(self.limits()),2)
        self.at += 1000
        self.emit({"event":"invocation.start","native_run":"worker-a","generation":"gen-b","invocation":2})
        self.observe(invocation="1")
        self.assertEqual(len(self.limits()),2)
        self.observe(invocation="2",evidence="stderr")
        self.assertEqual(len(self.limits()),3)
        self.assertEqual(self.limits()[-1]["limit"]["evidence"],"stderr")
        self.assertEqual(self.limits()[-1]["invocation"],2)

    def test_quotes_tools_and_agent_specific_matching(self):
        for text in ('`rate_limit_exceeded (429)`', '> rate_limit_exceeded (429)', '"rate_limit_exceeded (429)"',
                     '```text\nrate_limit_exceeded (429)\n```', '~~~\nrate_limit_exceeded (429)\n~~~',
                     'curl: unexpected status 429', 'tool output:\nrate_limit_exceeded (429)',
                     '• Ran curl test.invalid\nunexpected status 429', '⏺ Bash(curl test.invalid)\nunexpected status 429',
                     'HTTPError: unexpected status 429', 'example: rate_limit_exceeded (429)', '429', 'HTTP 429',
                     'The error says "rate_limit_exceeded (429)"', "The error says 'rate_limit_exceeded (429)'"):
            self.assertEqual(watch.provider_errors("codex",text),{},text)
        for agent,text in (("codex","You've hit your usage limit. Try again tomorrow"),
                           ("agy","RESOURCE_EXHAUSTED (code 429)"),("opencode","too many requests"),
                           ("claude","You've hit your limit · resets 5pm")):
            self.assertTrue(watch.provider_errors(agent,text),agent)
        self.assertFalse(watch.provider_errors("unknown","rate_limit_exceeded (429)"))
        a = watch.provider_errors("codex","rate_limit_exceeded retry in 50 seconds")
        b = watch.provider_errors("codex","rate_limit_exceeded retry in 49 seconds")
        self.assertEqual(a,b)

    def test_pure_episode_does_not_rearm_on_failed_new_turn(self):
        err = watch.provider_errors("codex","rate_limit_exceeded (429)")
        state, rows = watch.provider_episode(None,["r",1,"g","t"],err,True,True,1000)
        self.assertEqual(len(rows),1)
        unchanged, rows = watch.provider_episode(state,["r",2,"g2","t2"],err,False,True,2000)
        self.assertEqual((unchanged,rows),(state,[]))
        _, rows = watch.provider_episode(state,["r",2,"g2","t2"],err,True,True,3000)
        self.assertEqual(len(rows),1)

    def test_lead_screen_uses_separate_episode_state(self):
        self.emit({"event":"run.start","role":"lead","agent":"codex","source":"registry",
                   "binding":{"verified":True,"lead_generation":"lead-generation"}})
        Path(self.state,"lead-limit").write_text("source: hook\nt: 123\n")
        for _ in range(2):
            watch.provider_observe(self.ctx,"rate_limit_exceeded (429)",True,"codex",lead_generation="lead-generation")
        self.assertEqual(len(self.limits()),1)
        watch.provider_observe(self.ctx,"working",True,"codex",lead_generation="lead-generation")
        self.assertEqual(Path(self.state,"lead-limit").read_text(),"source: hook\nt: 123\n")
        self.assertFalse(Path(self.state,"watch.pending").exists())


class WatchHandoffTest(WatchBase):
    CHECKS = [
        ("## Checks run\n- all passed\n", False),
        ("## Checks run\nRESULTS PENDING\n", True),
        ("## Checks run\n- selftest: results pending (full_brew2)\n", True),
        ("## Checks run\n  * TBD  \n", True),
        ("## Checks run\n+ todo\n", True),
        ("## Checks run\n- In progress...\n", True),
        ("## Checks run\n- in progress\n", True),
        ("## Checks run\n- running...\n", True),
        ("## Checks run\n- running\n", False),
        ("## Checks run\n\n   \n## Notes\nx\n", True),
        ("## Checks run\n", True),
        ("## Checks run   \n- ok\n", False),
        ("## Checks run (partial)\n", False),
        ("## Checks\nTBD\n", False),
        ("no heading at all\n", False),
        ("## Checks run\n- ok\n## Notes\nchecks pending\n", False),
        ("## Checks run\n- pending review: ok\n", False),
        ("## Checks run\n- check_pending\n", True),
        ("## Checks run\r\n- ok\r\n", False),
        ("## Checks run\n- caf\xe9 tbd\n", False),
    ]

    def test_checks_pending_parity(self):
        f = os.path.join(self.root, "handoffs/h.md")
        for body, want in self.CHECKS:
            with self.subTest(body=body):
                write(f, "# t\nstatus: done\nbrief: x\n\n" + body)
                self.assertIs(watch.handoff_checks_pending(f), want)
                self.assertEqual(self.sh('handoff_checks_pending "$1"', f, check=False).returncode == 0, want)
        self.assertFalse(watch.handoff_checks_pending(os.path.join(self.root, "handoffs/none.md")))
        for line, want in (("pytest -k check_pending: 3 passed", False), ("selftest ok; no checks pending", False),
                           ("selftest: CHECK_PENDING.", True), ("two checks pending", True)):
            write(f, "# t\nstatus: done\n## Checks run\n- %s\n" % line)
            self.assertIs(watch.handoff_checks_pending(f), want, line)

    def since(self, value, brief="handoffs/briefs/x.md", epoch="0", status="done", name="2026-10-20-1200-h.md", ctx=None, extra=""):
        ctx = ctx or self.ctx
        h = os.path.join(self.root, "handoffs")
        for n in os.listdir(h):
            if n.endswith(".md"):
                os.unlink(os.path.join(h, n))
        write(os.path.join(h, name), "# t\nstatus: %s\nbrief: %s\n%s" % (status, value, extra))
        got = watch.handoff_since(ctx, brief, epoch)
        self.assertEqual(self.sh('handoff_since "$1" "$2"', brief, epoch, ctx=ctx, check=False).returncode == 0, got,
                         "handoff_since parity: brief: %s" % value)
        return got

    def test_since_selftest_cases(self):
        R = self.root
        for v in ("handoffs/briefs/x.md", "./handoffs/briefs/x.md", "`handoffs/briefs/x.md` (rerun)", '"handoffs/briefs/x.md"',
                  R + "/handoffs/briefs/x.md", R + "/handoffs/briefs/x.md (rerun)", "/handoffs/briefs/x.md",
                  "//handoffs/briefs/x.md", "//handoffs/briefs/x.md (rerun)", "handoffs/briefs/x.md, again", "handoffs/briefs/x.md\t# note"):
            self.assertTrue(self.since(v), v)
        for v in ("handoffs/briefs/x.md.old", R + "/handoffs/briefs/x.md.old", "handoffs/briefs/y.md", R + "/handoffs/briefs/y.md",
                  self.tmp + "/other/repo/handoffs/briefs/x.md", "handoffs/briefs/x.mdx", "handoffs/briefs/x.md-2", "handoffs/briefs/x.md_b",
                  "", "x.md", "sub/handoffs/briefs/x.md"):
            self.assertFalse(self.since(v), v)
        self.assertTrue(self.since("handoffs/briefs/x.md", brief="./handoffs/briefs/x.md"))
        self.assertFalse(self.since("handoffs/briefs/x.md", brief=""))

    def test_since_root_and_rootp(self):
        link = os.path.join(os.path.realpath(self.tmp), "link")
        os.symlink(self.root, link)
        ctx = watch_ctx(link, self.root)
        for v, want in ((self.root + "/handoffs/briefs/x.md", True), (self.root + "/handoffs/briefs/x.md (rerun)", True),
                        (self.root + "/handoffs/briefs/x.md.old", False), (self.root + "/handoffs/briefs/y.md", False),
                        (link + "/handoffs/briefs/x.md", True)):
            self.assertIs(self.since(v, ctx=ctx), want, v)

    def test_since_skips_and_mtime(self):
        for name in ("OPEN.md", "OPEN.team.md", "OPEN-b.md", "TEMPLATE.md", "JARVIS.md", "LESSONS.md", "NOTES.md", ".hidden.md", "h.txt"):
            self.assertFalse(self.since("handoffs/briefs/x.md", name=name), name)
        self.assertTrue(self.since("handoffs/briefs/x.md", name="open.md"))
        self.assertFalse(self.since("handoffs/briefs/x.md", extra="## Checks run\nRESULTS PENDING\n"))
        self.assertFalse(self.since("handoffs/briefs/x.md", status="done (with notes)", extra="## Checks run\nTBD\n"))
        self.assertTrue(self.since("handoffs/briefs/x.md", status="blocked", extra="## Checks run\nTBD\n"))
        self.assertTrue(self.since("handoffs/briefs/x.md", status="doneish", extra="## Checks run\nTBD\n"))
        self.assertTrue(self.since("handoffs/briefs/x.md", extra="## Checks run\n- all passed\n"))
        f = os.path.join(self.root, "handoffs/h.md")
        for epoch, want in ((1000, True), (999, True), (1001, False), ("1000", True), ("x", False), ("", False)):
            self.since("handoffs/briefs/x.md", name="h.md")
            os.utime(f, (1000, 1000))
            self.assertEqual(watch.handoff_since(self.ctx, "handoffs/briefs/x.md", epoch), want, epoch)
            self.assertEqual(self.sh('handoff_since "$1" "$2"', "handoffs/briefs/x.md", str(epoch), check=False).returncode == 0, want)

    def test_names_and_fastpath(self):
        for name, want in (("OPEN.md", False), ("OPEN.team.md", False), ("OPEN-x.md", False), ("TEMPLATE.md", False),
                           ("JARVIS.md", False), ("LESSONS.md", False), ("NOTES.md", False), ("open.md", True),
                           ("2026-12-06-1906-x.md", True), ("OPENER.md", True)):
            self.assertIs(watch.is_handoff_name(name), want, name)
        for value in ("trust edit nudge", "edit", "", "trusted edits", " edit ", "nudge\tedit", "trust  edit"):
            for word in ("edit", "trust", "nudge"):
                ctx = watch_ctx(self.root, JARVIS_FASTPATH=value)
                p = bash_fn('JARVIS_FASTPATH=$1\n' + OLD_WATCH + '\nfastpath_on "$2"', value, word, check=False)
                self.assertEqual(watch.fastpath_on(ctx, word), p.returncode == 0, (value, word))


class WatchEventTest(WatchBase):
    LINES = [
        '{"t":900,"kind":"working","run":"r1"}',
        '{"t":1000,"kind":"working","run":"r1","invocation":"1","generation":"g1"}',
        '{"t":1005,"kind":"stop","run":"r2"}',
        'not json at all',
        '{"t":1010,"kind":"permission","run":"r1","generation":"g2"}',
        '{"t":1020,"kind":"bogus","run":"r1"}',
        '{"t": 1030,"kind":"stop","run":"r1"}',
        '{"t":1015,"kind":"stop","run":"r1","generation":"g10"}',
        '{"t":1016,"kind":"waiting","run":"r1x"}',
        '{"kind":"stop","t":1040,"run":"r1"}',
    ]

    def record(self, run, **kv):
        records.RecordStore(self.state).update(run, list(kv.items()))

    def both(self, run, gen=""):
        got = watch.watch_event(self.ctx, run, gen)
        out = self.sh('watch_event "$1" "$2"', run, gen).stdout.decode().rstrip("\n")
        self.assertEqual(" ".join(got) if got else "", out, (run, gen))
        return got

    def test_parity(self):
        self.record("r1", brief="handoffs/briefs/x.md", agent="claude", spawned="1000")
        os.makedirs(os.path.join(self.state, "events"))
        f = os.path.join(self.state, "events/x.jsonl")
        write(f, "\n".join(self.LINES) + "\n")
        self.assertEqual(self.both("r1"), ("1015", "stop", "1000", "8"))
        self.assertEqual(self.both("r1", "g1"), ("1000", "working", "1000", "2"))
        self.assertEqual(self.both("r1", "g2"), ("1010", "permission", "1000", "5"))
        self.assertEqual(self.both("r1", "g10"), ("1015", "stop", "1000", "8"))
        self.assertIsNone(self.both("r1", "g3"))
        self.assertIsNone(self.both("r2"), "r2 has no record: no agent")
        self.record("r2", brief="handoffs/briefs/x.md", agent="codex", spawned="1001")
        self.assertEqual(self.both("r2"), ("1005", "stop", "1001", "3"))
        self.record("r2", spawned="1006")
        self.assertIsNone(self.both("r2"), "an event before the spawn is the old worker's")
        self.record("r2", spawned="soon")
        self.assertEqual(self.both("r2"), ("1005", "stop", "0", "3"))
        for agent in ("aider", "", "Claude"):
            self.record("r1", agent=agent)
            self.assertIsNone(self.both("r1"), agent)
        self.record("r1", agent="agy", brief="")
        self.assertIsNone(self.both("r1"))
        self.record("r1", brief="handoffs/briefs/none.md")
        self.assertIsNone(self.both("r1"))
        write(f, '{"t":0,"kind":"working","run":"r0"}\n{"t":007,"kind":"stop","run":"r0"}')
        self.record("r0", brief="x.md", agent="opencode", spawned="0")
        self.assertEqual(self.both("r0"), ("007", "stop", "0", "2"))
        self.record("r9", brief="handoffs/briefs/x.md/", agent="claude", spawned="1")
        self.assertEqual(self.both("r9"), None)
        write(f, '{"t":5,"kind":"waiting","run":"r9"}\n')
        self.assertEqual(self.both("r9"), ("5", "waiting", "1", "1"))

    def test_slug(self):
        for brief in ("handoffs/briefs/x.md", "x", "a/.md", "a/b.md/", ".md", "", "a.md.md"):
            want = bash_fn('basename "${1:-@}" .md', brief).stdout.decode().rstrip("\n")
            self.assertEqual(watch._brief_slug(brief), want, brief)


class WatchPendingTest(WatchBase):
    def pending(self):
        with open(watch.pending_path(self.state), encoding="utf-8") as fh:
            return fh.read()

    def test_put_get_token_parity(self):
        self.assertEqual(watch.pending_token(self.state), self.sh("pending_token").stdout.decode().strip())
        self.assertTrue(watch.pending_put(self.state, "1700000000", "prompt stall", "worker a — waiting;\nworker b: café;", "", ""))
        self.assertEqual(self.pending(), "opened: 1700000000\nkinds: prompt stall\nevents: worker a — waiting; worker b: café;\nnojarvis: \ntold: \n")
        self.assertEqual(stat.S_IMODE(os.stat(watch.pending_path(self.state)).st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(self.state)), ["watch.pending"])
        for key in ("opened", "kinds", "events", "nojarvis", "told", "missing"):
            self.assertEqual(watch.pending_get(self.state, key), self.sh('pending_get "$1"', key).stdout.decode().rstrip("\n"), key)
        tok = watch.pending_token(self.state)
        self.assertEqual(tok, self.sh("pending_token").stdout.decode().strip())
        self.assertEqual(tok, str(cksum.crc("1700000000|worker a — waiting; worker b: café;")))
        os.unlink(watch.pending_path(self.state))
        self.sh('pending_put "$@"', "17", "limit", "one\ntwo\n", "1", "123")
        for key in ("opened", "kinds", "events", "nojarvis", "told"):
            self.assertEqual(watch.pending_get(self.state, key), self.sh('pending_get "$1"', key).stdout.decode().rstrip("\n"), key)
        self.assertEqual(watch.pending_get(self.state, "events"), "one two ")
        self.assertEqual(watch.pending_token(self.state), self.sh("pending_token").stdout.decode().strip())
        bash_text = self.pending()
        watch.pending_put(self.state, "17", "limit", "one\ntwo\n", "1", "123")
        self.assertEqual(self.pending(), bash_text, "the same bytes as bash's pending_put")

    def test_lock_shape(self):
        lk = watch.pending_lock(self.state)
        self.assertEqual((lk.path, lk.stale_sec, lk.tries, lk.interval, lk.stale_each_try, lk.stale_strict),
                         (os.path.join(self.state, "watch.pending.lock"), 30, 50, 0.1, False, False))

    def ack_both(self, setup, tok):
        """The same fixture acked by the bash watcher and by watch.py: rc, stdout, stderr, files and watch.log agree."""
        res = []
        for side in ("bash", "py"):
            shutil.rmtree(self.state)
            os.makedirs(self.state)
            setup()
            if side == "bash":
                p = self.sh('watch_pending_ack "$1"', tok, check=False)
                r = (p.returncode, p.stdout.decode(), p.stderr.decode())
            else:
                r = self.py_ack(tok)
            try:
                with open(os.path.join(self.state, "watch.log")) as fh:
                    log = [STAMP.sub("T", x, 1) for x in fh.read().splitlines()]
            except FileNotFoundError:
                log = []
            res.append((r, sorted(os.listdir(self.state)), log))
        self.assertEqual(res[0], res[1])
        return res[1]

    def test_ack_parity(self):
        put = lambda: watch.pending_put(self.state, "100", "prompt stall prompt", "a; b;", "1", "")  # noqa: E731
        tok = str(cksum.crc("100|a; b;"))
        r = self.ack_both(put, tok)
        self.assertEqual(r, ((0, "acknowledged the alerts (%s)\n" % tok, ""), ["watch.log"], ["T\tacked\tprompt,stall\t3"]))
        r = self.ack_both(put, "123")
        self.assertEqual(r[0], (1, "", "jarvis: stale ack: alerts arrived after the ones you saw (kept, all of them): run jarvis status again\n"))
        self.assertEqual(r[1:], (["watch.pending"], []), "a stale ack keeps the batch")
        r = self.ack_both(lambda: None, tok)
        self.assertEqual(r, ((0, "no alerts waiting\n", ""), [], []))
        r = self.ack_both(put, "")
        self.assertEqual(r[0], (1, "", "jarvis: usage: jarvis watch --ack <token> (jarvis status shows it beside the alerts)\n"))
        self.assertEqual(r[1], ["watch.pending"])

    def test_ack_lock(self):
        watch.pending_put(self.state, "100", "prompt", "a;", "", "")
        tok = watch.pending_token(self.state)
        lk = os.path.join(self.state, "watch.pending.lock")
        os.mkdir(lk)
        orig = watch.pending_lock
        watch.pending_lock = lambda state: locks.MkdirLock(os.path.join(state, "watch.pending.lock"), 30, tries=3, interval=0.01)
        try:
            self.assertEqual(self.py_ack(tok), (1, "", "jarvis: can't lock handoffs/.jarvis/watch.pending.lock: try again\n"))
            self.assertTrue(os.path.isfile(watch.pending_path(self.state)) and os.path.isdir(lk), "a held lock: nothing touched")
            old = time.time() - 31
            os.utime(lk, (old, old))
            self.assertEqual(self.py_ack(tok), (0, "acknowledged the alerts (%s)\n" % tok, ""), "a 30 s old lock is stale")
            self.assertFalse(os.path.exists(lk) or os.path.exists(watch.pending_path(self.state)))
        finally:
            watch.pending_lock = orig


    def test_pr_meta_line_parity(self):
        """A batch with PR alerts: bash's pending_get and pending_token read its five lines as
        before (the sixth is invisible to them), and the token is still cksum("opened|events")."""
        from jarvis_core import watch_pending
        meta = watch_pending.new_meta(None)
        watch_pending.add(meta, " stall", " worker w1 stalled;", [], 100)
        meta["items"] = [{"id": "a" * 64, "seq": 1, "repo": "github.com/o/r", "number": 7, "kind": "pr-comment", "object_id": 9,
                          "revision": "0123456789abcdef", "first_at": 90, "last_at": 90, "head_sha": "b" * 40, "count": 2}]
        self.assertTrue(watch_pending.write(self.state, None, meta))
        text = self.pending()
        self.assertEqual(text.splitlines()[5][:9], "pr_meta: ")
        self.assertEqual(len(text.splitlines()), 6)
        for key in ("opened", "kinds", "events", "nojarvis", "told"):
            self.assertEqual(watch.pending_get(self.state, key), self.sh('pending_get "$1"', key).stdout.decode().rstrip("\n"), key)
        self.assertEqual(watch.pending_get(self.state, "events"),
                         " worker w1 stalled; PR github.com/o/r#7 comments: 2 changes (latest id 9, rev 01234567);")
        tok = watch.pending_token(self.state)
        self.assertEqual(tok, self.sh("pending_token").stdout.decode().strip())
        self.assertEqual(tok, str(cksum.crc("90|" + watch.pending_get(self.state, "events"))))
        r = self.py_ack(tok)
        self.assertEqual(r[0], 0)
        self.assertFalse(os.path.exists(watch.pending_path(self.state)))

class WatchRunningTest(WatchBase):
    def owner(self, pid, start):
        write(os.path.join(self.state, "watch.owner.json"), json.dumps({"job": "w", "pid": pid, "start": start, "generation": "g"}))

    def pidfile(self, text):
        write(os.path.join(self.state, "watch.pid"), text)

    def bash_running(self):
        return self.sh("watch_running", check=False).returncode == 0

    def test_owner_and_pid_files(self):
        self.assertIsNone(watch.watch_running(self.ctx))
        p = self.spawn("sleep", "30")
        st = procs.lstart_of(p.pid)
        self.owner(p.pid, st)
        self.assertEqual(watch.watch_running(self.ctx), p.pid)
        if shutil.which("jq"):
            self.assertTrue(self.bash_running())
        self.owner(str(p.pid), st)
        self.assertEqual(watch.watch_running(self.ctx), p.pid)
        self.owner(p.pid, "Mon_Jan_1_00:00:00_2001")
        self.assertIsNone(watch.watch_running(self.ctx), "a reused PID is not the owner")
        self.owner(None, st)
        self.assertIsNone(watch.watch_running(self.ctx))
        write(os.path.join(self.state, "watch.owner.json"), "{not json")
        self.assertIsNone(watch.watch_running(self.ctx))
        os.unlink(os.path.join(self.state, "watch.owner.json"))
        self.pidfile("%d %s\n" % (p.pid, st))
        self.assertEqual(watch.read_watch_pid(self.state), (str(p.pid), st))
        self.assertEqual(watch.watch_running(self.ctx), p.pid)
        self.assertTrue(self.bash_running(), "bash's watch_running reads the Python watcher's <pid> <lstart>")
        self.pidfile("%d %s" % (p.pid, st))
        self.assertTrue(self.bash_running() and watch.watch_running(self.ctx) == p.pid, "no trailing newline")
        self.pidfile("%d Mon_Jan_1_00:00:00_2001\n" % p.pid)
        self.assertIsNone(watch.watch_running(self.ctx), "same PID, another start: not our watcher")
        self.assertFalse(self.bash_running())
        self.pidfile("%d\n" % p.pid)
        self.assertIsNone(watch.watch_running(self.ctx), "a bare PID whose command isn't jarvis watch")
        self.assertFalse(self.bash_running())
        for text in ("", "\n", "abc", "-1", " %d" % p.pid, "%d " % p.pid, "x%d %s" % (p.pid, st), "%d  %s" % (p.pid, st)):
            self.pidfile(text)
            self.assertIsNone(watch.watch_running(self.ctx), repr(text))
            self.assertFalse(self.bash_running(), repr(text))
        p.kill()
        p.wait()
        self.pidfile("%d %s\n" % (p.pid, st))
        self.assertIsNone(watch.watch_running(self.ctx), "a dead watcher")
        self.assertFalse(self.bash_running())

    def test_legacy_bash_watcher(self):
        p = self.spawn(PY, "-c", "import time; time.sleep(30)", "jarvis", "watch")
        self.pidfile("%d\n" % p.pid)
        self.assertEqual(watch.read_watch_pid(self.state), (str(p.pid), ""))
        self.assertEqual(watch.watch_running(self.ctx), p.pid)
        self.assertTrue(self.bash_running())
        self.owner(p.pid, "Mon_Jan_1_00:00:00_2001")  # a stale owner falls through to watch.pid
        self.assertEqual(watch.watch_running(self.ctx), p.pid)
        self.assertTrue(self.bash_running())

    def test_pid_line(self):
        line = watch.watch_pid_line()
        self.assertEqual(line, "%d %s" % (os.getpid(), procs.lstart_of(os.getpid())))
        self.pidfile(line + "\n")
        self.assertEqual(watch.watch_running(self.ctx), os.getpid())
        self.assertTrue(self.bash_running())

    def test_pkg_stamps(self):
        self.assertIn("watch.py", watch.pkg_stamps())
        self.assertIn("cli.py", watch.pkg_stamps())
        pkg = self.path("pkg")
        shutil.copytree(str(LIB / "jarvis_core"), pkg, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        a = watch.pkg_stamps(pkg)
        self.assertEqual(sorted(a), sorted(n for n in os.listdir(pkg) if n.endswith(".py")))
        self.assertEqual(a, watch.pkg_stamps(pkg))
        os.makedirs(os.path.join(pkg, "__pycache__"))
        write(os.path.join(pkg, "__pycache__/x.py"))
        write(os.path.join(pkg, "notes.txt"))
        self.assertEqual(a, watch.pkg_stamps(pkg), "only the package's own .py files")
        with open(os.path.join(pkg, "watch.py"), "a") as fh:
            fh.write("\n")
        b = watch.pkg_stamps(pkg)
        self.assertNotEqual(a["watch.py"], b["watch.py"])
        f = os.path.join(pkg, "cli.py")
        shutil.copy2(f, f + ".new")
        st = os.stat(f)
        os.replace(f + ".new", f)
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertNotEqual(b["cli.py"], watch.pkg_stamps(pkg)["cli.py"], "replaced with the same mtime and size")
        write(os.path.join(pkg, "added.py"))
        self.assertIn("added.py", watch.pkg_stamps(pkg), "a module an upgrade adds")


_PATTERNS = []


def bash_patterns():
    """LIMIT_RE, PROMPT_RE and WATCH_READ_LINES as lib/watch.sh defines them (their one source)."""
    if not _PATTERNS:
        out = bash_fn('STATE=x; . "$L/watch.sh"; printf \'%s\\0%s\\0%s\\0\' "$LIMIT_RE" "$PROMPT_RE" "$WATCH_READ_LINES"').stdout.decode()
        _PATTERNS.extend(out.split("\0")[:3])
    return _PATTERNS


class FakeBridge:
    """The core's bridge to bash, faked: each terminal's screen (read N gives its last N rows, or
    a queue of whole reads), sends that pass or fail, and each other op's answer. Every call is logged."""

    def __init__(self):
        self.calls = []
        self.screens = {}
        self.queue = {}
        self.fail = lambda term, args: False
        self.answers = {}
        self.budget = {}
        self.budget_screens = []

    def run(self, op, *args, timeout=None):
        self.calls.append((op,) + args)
        a = self.answers.get(op, (0, "", ""))
        return a(*args) if callable(a) else a

    def host(self, op, *args, timeout=None):
        self.calls.append(("host", op) + args)
        if op == "read":
            term, n = args
            q = self.queue.get(term)
            if q:
                return 0, (q.pop(0) if len(q) > 1 else q[0]) + "\n", ""
            rows = self.screens.get(term, "").split("\n")
            return 0, "\n".join(rows[-int(n):]) + "\n", ""
        if op == "send":
            if self.fail(args[0], args[1:]):
                return 1, "", "jarvis: superset refused the send\n"
            return 0, "", ""
        a = self.answers.get("host " + op, (0, "", ""))
        return a(*args) if callable(a) else a

    def sends(self, term):
        return [c[3:] for c in self.calls if c[:2] == ("host", "send") and c[2] == term]

    def reads(self, term):
        return [c[3] for c in self.calls if c[:2] == ("host", "read") and c[2] == term]


def watch_log_lines(state):
    try:
        with open(os.path.join(state, "watch.log")) as fh:
            return [STAMP.sub("T", x, 1) for x in fh.read().splitlines()]
    except FileNotFoundError:
        return []


class TickBase(WatchBase):
    RUN = "w1"
    BRIEF = "handoffs/briefs/w.md"
    CFG = {"JARVIS_STALL_MIN": "15", "JARVIS_BUSY_STALL_MIN": "45", "JARVIS_BATCH_SEC": "0", "JARVIS_IDLE_MIN": "55",
           "JARVIS_WAKE_VERIFY_SEC": "0", "JARVIS_WATCH_SEC": "60", "JARVIS_STOP_GRACE": "0", "JARVIS_REAP": "1"}

    def setUp(self):
        WatchBase.setUp(self)
        self.cfg = dict(self.CFG)
        self.ctx = watch_ctx(self.root, **self.cfg)
        self.br = FakeBridge()
        lim, pr, n = bash_patterns()
        self.pat = watch.Patterns(lim, pr, n, False)
        self.now = int(time.time())
        self.spawned = self.now - 3600
        write(os.path.join(self.root, self.BRIEF), "# w\nworker: claude\n\n## Scope\n- May touch: `src/`\n- Must not touch: none\n")
        os.makedirs(os.path.join(self.root, "src"))
        write(os.path.join(self.root, "src/widget.py"))
        self.open_md("jt · claude/opus", ["- 2026-12-06 10:00 · claude/opus high · term %s · %s · w" % (self.RUN, self.BRIEF)])
        self.record(self.RUN, run=self.RUN, brief=self.BRIEF, agent="claude", state="running", spawned=str(self.spawned))

    def config(self, **kv):
        self.cfg.update(kv)
        self.ctx = watch_ctx(self.root, **self.cfg)

    def open_md(self, session, running=()):
        text = "# Open\n\n"
        if session is not None:
            text += "Jarvis session: %s\n" % session
        text += "\n## Running workers\n" + "".join(x + "\n" for x in running) + "\n## Next\n- not a worker · term zz\n"
        write(os.path.join(self.root, "handoffs/OPEN.md"), text)

    def record(self, name, **kv):
        records.RecordStore(self.state).update(name, list(kv.items()))

    def events(self, *rows, run=None):
        os.makedirs(os.path.join(self.state, "events"), exist_ok=True)
        write(os.path.join(self.state, "events/w.jsonl"),
              "".join('{"t":%d,"kind":"%s","run":"%s"}\n' % (t, k, run or self.RUN) for t, k in rows))

    def handoff(self, name="2026-12-06-1000-w.md", status="done", checks="- all passed", brief=None, mtime=None):
        f = os.path.join(self.root, "handoffs", name)
        write(f, "# w\nstatus: %s\nbrief: %s\n\n## Checks run\n%s\n" % (status, brief or self.BRIEF, checks))
        if mtime:
            os.utime(f, (mtime, mtime))
        return f

    real_budget = False  # True: budget.budget_tick runs for real, else the fake's answer

    def fake_budget(self, ctx, br, run, screen):
        self.br.budget_screens.append((run, screen))
        return self.br.budget.get(run, "")

    def tick(self, pr=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                unittest.mock.patch.object(budget, "budget_tick", budget.budget_tick if self.real_budget else self.fake_budget):
            self.assertEqual(watch.watch_tick(self.ctx, self.br, self.pat, pr=pr), 0)
        self.err = err.getvalue()
        self.assertFalse([c for c in self.br.calls if c[0] == "budget-tick"], "budget never goes over the bridge")
        return out.getvalue()

    def seen(self):
        with open(os.path.join(self.state, "watch.seen")) as fh:
            return fh.read().splitlines()

    def age(self, path, minutes):
        t = self.now - minutes * 60
        os.utime(path, (t, t))

    def scr(self, run=None):
        return os.path.join(self.state, "screen-" + (run or self.RUN))

    def pending(self, key):
        return watch.pending_get(self.state, key)

    def has_pending(self):
        return os.path.isfile(watch.pending_path(self.state))

    def audit(self):
        return audit_lines(self.state)


class WatchTickTest(TickBase):
    """watch_tick against a fake bridge: what the bash watcher did, event for event, key for key."""

    def test_handoff_wake(self):
        self.br.screens[self.RUN] = "Working… esc to interrupt"
        write(os.path.join(self.root, "handoffs/NOTES.md"), "status: done\n")
        f = self.handoff(checks="RESULTS PENDING")
        self.assertEqual(self.tick(), "")
        self.assertEqual(self.br.sends("jt"), [], "a done handoff whose checks are pending waits for its rewrite")
        self.assertFalse(self.has_pending())
        self.handoff(checks="- all passed", mtime=self.now + 5)
        out = self.tick()
        key = "handoffs/2026-12-06-1000-w.md %d done" % (self.now + 5)
        self.assertIn(key, self.seen())
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] handoff handoffs/2026-12-06-1000-w.md (done);",)])
        self.assertRegex(out, r"^[0-9]{2}:[0-9]{2} woke Jarvis: handoff handoffs/2026-12-06-1000-w\.md \(done\);\n$")
        self.assertEqual(watch_log_lines(self.state)[-1], "T\twoke\thandoff\t1")
        self.assertFalse(self.has_pending(), "delivered: the batch goes")
        self.assertEqual(self.tick(), "")
        self.assertEqual(len(self.br.sends("jt")), 1, "a seen handoff never wakes twice")
        self.assertEqual(self.br.budget_screens[0], (self.RUN, "Working… esc to interrupt"), "budget_tick gets the screen, called directly")
        self.assertFalse([n for n in os.listdir(self.state) if n.startswith(".budget-screen.")], "no temp file")
        os.unlink(f)

    def test_no_owner_state_runs_no_handover_job(self):
        """A legacy lead (no lead-owner.json): the automatic handover reads nothing and starts no
        quota job; delivery and its log are as they always were."""
        self.br.screens[self.RUN] = "busy"
        self.handoff()
        with unittest.mock.patch.object(watch.lead_quota, "BoundedJob", side_effect=AssertionError("a job ran")), \
                unittest.mock.patch.object(watch.lead_state, "update", side_effect=AssertionError("the owner state written")):
            self.tick()
        self.assertEqual(len(self.br.sends("jt")), 1)
        self.assertFalse(os.path.exists(os.path.join(self.state, watch.HOLD)))
        self.assertFalse([line for line in watch_log_lines(self.state) if "\thandover-" in line])

    def test_budget_events(self):
        self.br.screens[self.RUN] = "busy"
        self.br.budget[self.RUN] = " worker w1 hit its time budget — asked for a partial handoff;"
        self.tick()
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] worker w1 hit its time budget — asked for a partial handoff;",)])
        self.assertEqual(watch_log_lines(self.state)[-1], "T\twoke\tbudget\t1")

    def test_budget_for_real(self):
        """watch_tick → budget.budget_tick itself: working time counted, the ask typed, its event batched."""
        self.real_budget = True
        self.config(JARVIS_BUDGET_MIN="1", JARVIS_BUDGET_USD="15", JARVIS_BUDGET_CTX="600000", JARVIS_BUDGET_TESTS="6",
                    JARVIS_BUDGET_ATTEMPTS="2", JARVIS_BUDGET_SEC="300", JARVIS_BUDGET_GRACE_MIN="10")
        self.br.screens[self.RUN] = "busy"
        bs = records.RecordStore(self.state, "budget")
        bs.update(self.RUN, [("seen", str(self.now - 30)), ("screen", "0"), ("work", "50")])
        self.tick()
        self.assertEqual(bs.get(self.RUN, "screen"), str(cksum.crc("busy")))
        self.assertGreaterEqual(int(bs.get(self.RUN, "work")), 80)
        sends = self.br.sends(self.RUN)
        self.assertEqual(len(sends), 1)
        self.assertTrue(sends[0][0].startswith("[jarvis] Budget reached (min: 1m/1m)."))
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] worker w1 hit its min budget — asked for a partial handoff;",)])
        self.assertRegex(self.rs_get("budget"), r"^min 1m/1m [0-9]+$")
        self.assertEqual(watch_log_lines(self.state)[-1], "T\twoke\tbudget\t1")

    def rs_get(self, key, run=None):
        return records.RecordStore(self.state).get(run or self.RUN, key)

    def test_screen_stall_beside_an_earlier_runs_handoff(self):
        self.handoff(mtime=self.spawned - 3600)
        self.br.screens[self.RUN] = "frozen"
        self.tick()
        self.age(self.scr(), 16)
        self.tick()
        self.assertEqual(self.br.sends(self.RUN), [(watch.NUDGE,)], "that handoff isn't this run's")

    def test_machine_events_are_logged_as_the_machines(self):
        self.br.screens[self.RUN] = "busy"
        with unittest.mock.patch.object(watch.machine, "watch_events", return_value=[("machine-load:1", "load", " machine load 99;")]):
            self.tick()
        self.assertIn("T\tsource\tload:machine\t1", watch_log_lines(self.state))

    def test_an_event_added_during_the_send_stays(self):
        """jarvis watch --once beside the loop: what it adds while the loop's send runs isn't dropped with the batch sent."""
        self.handoff()
        real = watch.deliver

        def deliver(t, term, events, kinds):
            watch.pending_put(self.state, self.pending("opened"), kinds + " prompt", events + " worker w9 waits;")
            return real(t, term, events, kinds)
        with unittest.mock.patch.object(watch, "deliver", deliver):
            self.tick()
        self.assertEqual((self.pending("kinds"), self.pending("events")), (" prompt", " worker w9 waits;"))
        self.tick()
        self.assertEqual(self.br.sends("jt")[-1], ("[jarvis watch] worker w9 waits;",))
        self.assertFalse(self.has_pending())

    def test_batch_hold(self):
        self.config(JARVIS_BATCH_SEC="600")
        self.handoff()
        out = self.tick()
        self.assertRegex(out, r"^[0-9:]{5} holding for the batch \(due in (599|600)s\): handoff handoffs/2026-12-06-1000-w\.md \(done\);\n$")
        self.assertTrue(self.pending("opened").isdigit())
        self.assertEqual(self.br.sends("jt"), [])
        self.assertEqual(self.tick(), "", "nothing new: the hold is quiet")
        self.handoff(name="2026-12-06-1001-w.md")
        self.assertIn("(due in", self.tick())
        self.assertEqual(self.pending("kinds"), " handoff handoff")
        watch.pending_put(self.state, str(self.now - 700), self.pending("kinds"), self.pending("events"))
        out = self.tick()
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] handoff handoffs/2026-12-06-1000-w.md (done); handoff handoffs/2026-12-06-1001-w.md (done);",)])
        self.assertEqual(watch_log_lines(self.state)[-1], "T\twoke\thandoff\t2")
        self.assertFalse(self.has_pending())
        watch.pending_put(self.state, "garbage", "", "")
        self.tick()
        self.assertFalse(self.has_pending(), "an unreadable opened is due now; with no events the batch just goes")

    def test_no_jarvis(self):
        self.open_md("<terminal id>", [])
        self.handoff()
        out = self.tick()
        self.assertRegex(out, r"^[0-9:]{5} events but no Jarvis session in %s: handoff handoffs/2026-12-06-1000-w\.md \(done\);\n$"
                         % re.escape(self.ctx.open))
        self.assertEqual(self.pending("nojarvis"), "1")
        self.assertEqual(watch_log_lines(self.state), ["T\tnojarvis\thandoff\t1"])
        self.assertEqual(self.tick(), "", "logged once per batch")
        self.handoff(name="2026-12-06-1001-w.md")
        out = self.tick()
        self.assertTrue(out.endswith(":%s: handoff handoffs/2026-12-06-1001-w.md (done);\n" % self.ctx.open[-3:]) or "1001-w.md (done);" in out)
        self.assertNotIn("1000-w.md", out, "only the new event is said again")
        self.assertEqual(len(watch_log_lines(self.state)), 1)
        self.assertEqual(self.pending("events"), " handoff handoffs/2026-12-06-1000-w.md (done); handoff handoffs/2026-12-06-1001-w.md (done);")
        self.open_md("jt", [])
        self.tick()
        self.assertEqual(len(self.br.sends("jt")), 1, "a Jarvis session appears: the whole batch goes")
        self.assertFalse(self.has_pending())

    def test_external(self):
        for session, host in (("external · codex/gpt", "fakeh"), (None, "headless")):
            with self.subTest(session=session):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                self.record(self.RUN, run=self.RUN, brief=self.BRIEF, agent="claude", state="running", spawned=str(self.spawned))
                self.open_md(session, [])
                self.ctx.host = host
                self.handoff(mtime=self.now - len(self.br.calls))
                out = self.tick()
                tok = watch.pending_token(self.state)
                self.assertRegex(out, r"^[0-9:]{5} alerts for the external Jarvis \(jarvis status shows them; ack: jarvis watch --ack %s\): "
                                      r"handoff handoffs/2026-12-06-1000-w\.md \(done\);\n$" % tok)
                self.assertEqual(self.pending("told"), tok)
                self.assertEqual(watch_log_lines(self.state)[-1], "T\texternal\thandoff\t1")
                self.assertEqual(self.tick(), "", "told once per revision")
                self.assertTrue(self.has_pending(), "kept until the lead acks it")
                self.assertEqual(self.br.sends("jt"), [])

    def test_event_ended(self):
        self.br.screens[self.RUN] = "$ "
        self.events((self.spawned + 10, "working"), (self.spawned + 20, "ended"))
        self.tick()
        key = "ended w1 2 %d" % (self.spawned + 20)
        self.assertIn(key, self.seen())
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] worker w1 ended without a handoff — read its terminal;",)])
        self.assertIn("T\tsource\tended:event\t1", watch_log_lines(self.state))
        self.tick()
        self.assertEqual(len(self.br.sends("jt")), 1)
        self.events((self.spawned + 10, "working"), (self.spawned + 30, "ended"))
        self.handoff(mtime=self.spawned + 15)
        self.tick()
        self.assertNotIn("ended w1 2 %d" % (self.spawned + 30), self.seen(), "a handoff since the turn began: no alert")
        self.br.screens[self.RUN] = "Do you want to proceed? (y/n)"
        self.tick()
        self.assertFalse([s for s in self.br.sends("jt") if "prompt" in s[0]], "ended: no prompt to answer")

    def test_event_permission(self):
        self.br.screens[self.RUN] = "nothing that looks like a prompt"
        self.events((self.spawned + 10, "permission"))
        self.tick()
        self.assertIn("pev w1 1 %d" % (self.spawned + 10), self.seen())
        self.assertEqual(self.br.reads(self.RUN), ["15", "80"], "claude: the guard re-reads 80 rows")
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] worker w1 is waiting at a prompt — read its terminal;",)])
        self.assertIn("T\tsource\tprompt:event\t1", watch_log_lines(self.state))
        self.tick()
        self.assertEqual(len(self.br.sends("jt")), 1, "a permission event is acted on once")

    def test_event_stop_nudge_then_stall(self):
        self.br.screens[self.RUN] = "> "
        self.events((self.spawned + 10, "working"), (self.now - 20 * 60, "stop"))
        self.tick()
        self.assertEqual(self.br.sends(self.RUN), [], "the screen's first look is a change")
        self.age(self.scr(), 20)
        self.tick()
        self.assertEqual(self.br.sends(self.RUN), [(watch.NUDGE,)])
        self.assertTrue(records.RecordStore(self.state).get(self.RUN, "nudged").isdigit())
        self.assertEqual(self.audit()[-1], "T auto-nudge run=w1 brief=handoffs/briefs/w.md prompt=stall key=enter result=sent")
        self.assertEqual(watch_log_lines(self.state)[-2:], ["T\tsource\tnudge:event\t1", "T\tauto\tnudge\t1"])
        self.assertEqual(self.br.sends("jt"), [])
        self.tick()
        self.assertEqual(len(self.br.sends(self.RUN)), 1, "one nudge; then JARVIS_STALL_MIN to wait")
        self.assertEqual(self.br.sends("jt"), [])
        self.record(self.RUN, nudged=str(self.now - 16 * 60))
        self.tick()
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] worker w1 finished its turn 20 min ago (hook event: stop) and has no handoff — read its terminal;",)])
        self.assertIn("stall w1 event 2 %d" % (self.now - 20 * 60), self.seen())
        self.assertIn("T\tsource\tstall:event\t1", watch_log_lines(self.state))
        self.tick()
        self.assertEqual(len(self.br.sends("jt")), 1)

    def test_event_stop_screen_moved(self):
        self.br.screens[self.RUN] = "> "
        self.events((self.now - 20 * 60, "waiting"))
        self.config(JARVIS_FASTPATH="trust edit")
        self.tick()
        self.assertEqual(self.br.sends("jt"), [], "the screen changed since the event: the clock runs from then")
        self.age(self.scr(), 16)
        self.handoff(mtime=self.spawned + 5)
        self.tick()
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] handoff handoffs/2026-12-06-1000-w.md (done);",)],
                         "a handoff since the turn began (the spawn here): it wakes Jarvis, the stall doesn't")
        os.unlink(os.path.join(self.root, "handoffs/2026-12-06-1000-w.md"))
        self.tick()
        self.assertEqual(self.br.sends(self.RUN), [], "no nudge without the fast path")
        self.assertEqual(self.br.sends("jt")[1:], [("[jarvis watch] worker w1 finished its turn 20 min ago (hook event: waiting) and has no handoff — read its terminal;",)])

    def test_event_working_busy(self):
        self.br.screens[self.RUN] = "⠋ Thinking"
        self.events((self.now - 50 * 60, "working"))
        self.tick()
        self.age(self.scr(), 50)
        self.tick()
        self.assertEqual(self.br.sends(self.RUN), [], "a busy worker is never nudged")
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] worker w1 has been mid-turn 50 min (last hook event: working) with a frozen screen and no handoff — read its terminal;",)])
        self.assertIn("stall w1 busy 1 %d" % (self.now - 50 * 60), self.seen())
        self.assertIn("T\tsource\tstall:busy\t1", watch_log_lines(self.state))
        self.events((self.now - 40 * 60, "working"))
        self.age(self.scr(), 40)
        self.tick()
        self.assertEqual(len(self.br.sends("jt")), 1, "under JARVIS_BUSY_STALL_MIN")

    def test_limit(self):
        self.br.screens[self.RUN] = "■ You've hit your usage limit. Try again at 5pm."
        self.tick()
        self.assertIn("limit w1 %s" % time.strftime("%Y%m%d%H"), self.seen())
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] usage limit in worker w1;",)])
        self.assertEqual(watch_log_lines(self.state)[-1], "T\twoke\tlimit\t1")
        self.tick()
        self.assertEqual(len(self.br.sends("jt")), 1, "once an hour")

    def test_screen_stall(self):
        self.br.screens[self.RUN] = "frozen"
        self.tick()
        sum_ = str(cksum.crc("frozen"))
        with open(self.scr()) as fh:
            self.assertEqual(fh.read(), sum_ + "\n")
        self.age(self.scr(), 16)
        self.tick()
        self.assertEqual(self.br.sends(self.RUN), [(watch.NUDGE,)])
        self.assertEqual(watch_log_lines(self.state)[-2:], ["T\tsource\tnudge:screen\t1", "T\tauto\tnudge\t1"])
        self.record(self.RUN, nudged=str(self.now - 16 * 60))
        self.tick()
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] worker w1's screen hasn't changed in 16 min and it has no handoff — read its terminal;",)])
        self.assertIn("stall w1 %s" % sum_, self.seen())
        self.br.screens[self.RUN] = "moved"
        self.tick()
        self.age(self.scr(), 30)
        self.handoff(mtime=self.spawned + 5)
        self.tick()
        self.assertEqual([s[0] for s in self.br.sends("jt")][1:], ["[jarvis watch] handoff handoffs/2026-12-06-1000-w.md (done);"],
                         "a handoff for the line's brief since the run was spawned: no stall")

    def test_stale_screens(self):
        for n in ("screen-gone", "screen-" + self.RUN, ".screen-x", "screen-"):
            write(os.path.join(self.state, n), "1\n")
        self.br.screens[self.RUN] = "x"
        self.tick()
        left = sorted(n for n in os.listdir(self.state) if "screen" in n)
        self.assertEqual(left, [".screen-x", "screen-" + self.RUN])

    def test_auto_edit(self):
        full = fp_edit("src/widget.py")
        self.br.screens[self.RUN] = full
        self.tick()
        sum_ = str(cksum.crc("\n".join(full.split("\n")[-15:])))
        self.assertEqual(self.br.sends(self.RUN), [("--keys", "enter")])
        self.assertIn("auto w1 %s" % sum_, self.seen())
        self.assertEqual(self.audit(), ["T auto-edit run=w1 brief=handoffs/briefs/w.md path=src/widget.py key=enter result=sent"])
        self.assertEqual(watch_log_lines(self.state), ["T\tsource\tedit:screen\t1", "T\tauto\tedit\t1"])
        self.assertEqual(self.br.sends("jt"), [], "answered: nothing for Jarvis")
        self.tick()
        self.assertEqual(len(self.br.sends(self.RUN)), 1, "never retried")
        self.assertEqual(self.br.sends("jt"), [("[jarvis watch] worker w1 is waiting at a prompt (the automatic answer did not take) — read its terminal;",)])
        self.assertIn("prompt w1 %s" % sum_, self.seen())

    def gate(self, run, detected, src="screen"):
        t = watch.Tick(self.ctx, self.br, self.pat, watch.Settings(self.ctx))
        return watch.watch_auto_prompt(t, run, detected, src)

    def test_auto_prompt_gates(self):
        full = fp_edit("src/widget.py")
        tail = "\n".join(full.split("\n")[-15:])
        self.br.screens[self.RUN] = full
        self.assertTrue(self.gate(self.RUN, tail, ""))
        self.assertEqual(watch_log_lines(self.state)[0], "T\tsource\tedit:screen\t1", "no source given: screen")
        n = len(self.br.sends(self.RUN))
        self.br.screens[self.RUN] = full.replace("+new = 1", "+newer = 1")
        self.assertFalse(self.gate(self.RUN, tail), "the screen moved between the reads")
        self.br.screens[self.RUN] = full
        self.assertFalse(self.gate(self.RUN, ""), "no detected rows")
        self.config(JARVIS_FASTPATH="trust nudge")
        self.assertFalse(self.gate(self.RUN, tail), "edit not in JARVIS_FASTPATH")
        self.config(JARVIS_FASTPATH="trust edit nudge")
        self.record(self.RUN, state="done")
        self.assertFalse(self.gate(self.RUN, tail), "not running")
        self.record(self.RUN, state="running", brief="handoffs/briefs/none.md")
        self.assertFalse(self.gate(self.RUN, tail), "no brief file")
        self.record(self.RUN, brief=self.BRIEF, agent="opencode")
        self.assertFalse(self.gate(self.RUN, tail), "only claude and codex")
        self.record(self.RUN, agent="claude")
        self.br.fail = lambda term, args: True
        self.assertFalse(self.gate(self.RUN, tail), "a failed send records nothing")
        self.assertEqual(len(self.br.sends(self.RUN)), n + 1)
        self.assertEqual(len(self.audit()), 1)
        self.br.fail = lambda term, args: False
        trust = fp_trust(["  " + self.ctx.rootp])
        self.record("c1", run="c1", brief=self.BRIEF, agent="codex", state="running", spawned=str(self.spawned))
        self.assertTrue(self.gate("c1", trust, "event"))
        self.assertEqual(self.br.reads("c1"), [], "codex is judged on the rows detection saw")
        self.assertEqual(self.br.sends("c1"), [("--keys", "enter")])
        self.assertEqual(self.audit()[-1], "T auto-trust run=c1 brief=handoffs/briefs/w.md path=trust key=enter result=sent")
        self.assertEqual(watch_log_lines(self.state)[-2:], ["T\tsource\ttrust:event\t1", "T\tauto\ttrust\t1"])
        self.config(JARVIS_FASTPATH="edit nudge")
        self.assertFalse(self.gate("c1", trust), "trust not in JARVIS_FASTPATH")
        self.config(JARVIS_FASTPATH="trust edit nudge")
        self.assertFalse(self.gate("c1", capture(47)), "another folder")

    def test_non_claude_lead(self):
        self.config(JARVIS_LEAD_AGENT="agy")
        write(os.path.join(self.state, "lead.stamp"), "%d stop\n" % (self.now - 125))
        self.br.answers["lead-watch"] = (0, "LEAD-WATCH says hi\n", "")
        self.br.answers["lead-wake"] = (1, "12:00 couldn't reach Jarvis; the events wait for the next tick\n", "")
        self.handoff()
        out = self.tick()
        self.assertIn(("lead-watch", "jt"), self.br.calls)
        self.assertIn(("lead-wake", "2", " handoff handoffs/2026-12-06-1000-w.md (done);", " handoff"), self.br.calls)
        self.assertEqual(out, "LEAD-WATCH says hi\n12:00 couldn't reach Jarvis; the events wait for the next tick\n")
        self.assertTrue(self.has_pending(), "lead-wake's 1: the batch stays")
        self.br.answers["lead-wake"] = (0, "12:01 woke Jarvis: handoff\n", "")
        self.assertIn("woke Jarvis", self.tick())
        self.assertFalse(self.has_pending())
        self.assertEqual(self.br.sends("jt"), [], "lead.sh types it, not the core")

    def claude_idle(self, minutes):
        tp = os.path.join(self.root, "transcript.jsonl")
        write(tp)
        self.age(tp, minutes)
        write(os.path.join(self.state, "session.json"), json.dumps({"transcript_path": tp}))

    def test_claude_clear(self):
        self.config(JARVIS_WAKE_VERIFY_SEC="0")
        self.claude_idle(70)
        self.handoff()
        sleeps = []
        with unittest.mock.patch.object(watch.time, "sleep", sleeps.append):
            self.br.fail = lambda term, args: term == "jt" and args[0] == "/clear"
            out = self.tick()
            self.assertRegex(out, "couldn't clear Jarvis; the events wait for the next tick\n$")
            self.assertTrue(self.has_pending())
            self.assertFalse(os.path.exists(os.path.join(self.state, "claude-clear-pending")))
            self.br.fail = lambda term, args: term == "jt" and "Fresh session" in args[0]
            out = self.tick()
            self.assertIn("cleared Jarvis but couldn't wake it; the prompt goes again next tick", out)
            with open(os.path.join(self.state, "claude-clear-pending")) as fh:
                self.assertEqual(fh.read(), "70\n")
            self.assertEqual(sleeps, [3], "/clear went in: 3 s for the fresh session")
            self.br.fail = lambda term, args: False
            self.claude_idle(1)
            out = self.tick()
        sends = [s[0] for s in self.br.sends("jt")]
        self.assertEqual([s[:30] for s in sends], ["/clear", "/clear", "[jarvis watch] Fresh session: ", "[jarvis watch] Fresh session: "],
                         "the prompt again, never a second /clear")
        self.assertEqual(sends[-1], "[jarvis watch] Fresh session: Jarvis was idle 70 min, so its cache had expired. You are Jarvis — use the "
                                    "jarvis:run skill, read handoffs/JARVIS.md and %s, run handoffs/bin/jarvis status, then handle: handoff "
                                    "handoffs/2026-12-06-1000-w.md (done);" % self.ctx.open)
        self.assertRegex(out, r"cleared Jarvis \(idle 70 min\) and woke it: handoff handoffs/2026-12-06-1000-w\.md \(done\);\n$")
        self.assertFalse(os.path.exists(os.path.join(self.state, "claude-clear-pending")))
        self.assertFalse(self.has_pending())
        self.assertEqual(watch_log_lines(self.state)[-1], "T\tcleared\thandoff\t1")

    def test_claude_host_clear(self):
        self.claude_idle(70)
        self.pat.has_clear = True
        self.handoff()
        self.br.answers["host clear"] = (1, "", "")
        with unittest.mock.patch.object(watch.time, "sleep", lambda s: None):
            self.assertIn("couldn't clear Jarvis", self.tick())
            self.br.answers["host clear"] = (0, "", "")
            self.assertIn("cleared Jarvis (idle 70 min)", self.tick())
        self.assertEqual([c for c in self.br.calls if c[:2] == ("host", "clear")], [("host", "clear", "jt")] * 2)
        self.assertEqual(len(self.br.sends("jt")), 1, "the host's clear, then only the fresh prompt is typed")

    def test_send_jarvis_verify(self):
        self.config(JARVIS_WAKE_VERIFY_SEC="1")
        with unittest.mock.patch.object(watch.time, "sleep", lambda s: None):
            self.br.queue["jt"] = ["before", "before", "after"]
            self.assertTrue(watch.send_jarvis(self.ctx, self.br, "jt", "hello"))
            self.assertEqual(self.br.reads("jt"), ["40", "40", "40"])
            self.br.queue["jt"] = ["same"]
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertFalse(watch.send_jarvis(self.ctx, self.br, "jt", "hello"))
            self.assertRegex(out.getvalue(), r"^[0-9:]{5} sent to Jarvis \(jt\), but its screen hasn't changed in 1s: the wake didn't arrive\n$")
            self.assertEqual(len(self.br.reads("jt")), 3 + 1 + 2, "before, then sec * 2 polls")
            self.assertEqual(watch_log_lines(self.state)[-1], "T\twake-failed\tunchanged\t1")
            self.br.queue["jt"] = [""]
            self.assertTrue(watch.send_jarvis(self.ctx, self.br, "jt", "x"), "an unreadable screen: the send decides")
            self.br.fail = lambda term, args: True
            self.assertFalse(watch.send_jarvis(self.ctx, self.br, "jt", "x"))
            self.assertEqual(watch_log_lines(self.state)[-1], "T\twake-failed\tsend\t1")
            self.br.fail = lambda term, args: False
            for v in ("0", "", "x", "-1"):
                self.config(JARVIS_WAKE_VERIFY_SEC=v)
                n = len(self.br.reads("jt"))
                self.assertTrue(watch.send_jarvis(self.ctx, self.br, "jt", "x"))
                self.assertEqual(len(self.br.reads("jt")), n, "verification off: %r" % v)
            self.config(JARVIS_WAKE_VERIFY_SEC="1")
            hl = "hl-0123456789abcdef"
            self.record(hl, host="headless")
            n = len(self.br.reads(hl))
            self.assertTrue(watch.send_jarvis(self.ctx, self.br, hl, "x"))
            self.assertEqual(len(self.br.reads(hl)), n, "a headless run has no screen")
        self.assertEqual(len([s for s in self.br.sends("jt") if s == ("hello",)]), 2, "typed once per call")

    def test_idle_min_parity(self):
        stamp = os.path.join(self.state, "lead.stamp")
        cases = ["%d working\n" % self.now, "%d stop\n" % (self.now - 125), "%d cleared\n" % (self.now - 3700),
                 "%d interrupted\n" % (self.now - 60), "%d stop\n" % (self.now + 100), "abc stop\n", "%d stop" % (self.now - 125),
                 "", "  %d   stop  \n" % (self.now - 125), "%d\tstop\n" % (self.now - 125), "%d stop extra\n" % self.now, None]
        self.config(JARVIS_LEAD_AGENT="codex")
        for text in cases:
            with self.subTest(text=text):
                if text is None:
                    os.unlink(stamp)
                else:
                    write(stamp, text)
                got = watch.jarvis_idle_min(self.ctx)
                env = dict(os.environ, JARVIS_LEAD_AGENT="codex")
                p = bash_fn(WATCH_PRELUDE + "jarvis_idle_min", self.root, self.ctx.root, self.ctx.rootp, env=env, check=False)
                self.assertEqual(got, p.stdout.decode().rstrip("\n"))
                if text and text.endswith(" cleared\n"):
                    self.assertEqual(got, "", "the watcher's clear is no turn: unknown until a real one")
        # lead.launch: its terminal against OPEN.md's Jarvis session (jt); a mismatch is unknown idle
        write(stamp, "%d stop\n" % (self.now - 125))
        launch = os.path.join(self.state, "lead.launch")
        for body, want in (("agent: codex\nterminal: jt\ngeneration: g\n", "2"), ("agent: codex\nterminal: other-t\ngeneration: g\n", ""),
                           ("agent: codex\nterminal: \ngeneration: g\n", "2"), (None, "2")):
            with self.subTest(launch=body):
                if body is None:
                    os.unlink(launch)
                else:
                    write(launch, body)
                got = watch.jarvis_idle_min(self.ctx)
                env = dict(os.environ, JARVIS_LEAD_AGENT="codex")
                p = bash_fn(WATCH_PRELUDE + "jarvis_idle_min", self.root, self.ctx.root, self.ctx.rootp, env=env, check=False)
                self.assertEqual((got, p.stdout.decode().rstrip("\n")), (want, want))
        self.config(JARVIS_LEAD_AGENT="")
        self.assertEqual(watch.jarvis_idle_min(self.ctx), "", "no session.json")
        self.claude_idle(70)
        self.assertEqual(watch.jarvis_idle_min(self.ctx), "70")
        if shutil.which("jq"):
            env = dict(os.environ)
            env.pop("JARVIS_LEAD_AGENT", None)
            p = bash_fn(WATCH_PRELUDE + "jarvis_idle_min", self.root, self.ctx.root, self.ctx.rootp, env=env)
            self.assertEqual(p.stdout.decode().strip(), "70")
        write(os.path.join(self.state, "session.json"), '{"transcript_path": null}')
        self.assertEqual(watch.jarvis_idle_min(self.ctx), "")
        write(os.path.join(self.state, "session.json"), '{"transcript_path": "/nonexistent/x"}')
        self.assertEqual(watch.jarvis_idle_min(self.ctx), "")


class WatchHeadlessTest(TickBase):
    """watch_headless: a headless worker from its supervisor's describe, never a screen."""

    HL = "hl-0123456789abcdef"

    def setUp(self):
        TickBase.setUp(self)
        self.open_md("jt", ["- 2026-12-06 10:00 · claude/opus high · term %s · %s · w" % (self.HL, self.BRIEF)])
        self.record(self.HL, run=self.HL, host="headless", brief=self.BRIEF, agent="claude", state="running", spawned=str(self.spawned))
        self.desc = (0, {})
        self.hl_calls = []

    def fake_hl(self, ctx, sub, *flags):
        self.hl_calls.append((sub,) + flags)
        return self.desc

    def tick(self):
        with unittest.mock.patch.object(runs, "hl", self.fake_hl):
            return TickBase.tick(self)

    def describe(self, **d):
        self.desc = (0, d)

    def jt(self):
        return [s[0] for s in self.br.sends("jt")]

    def test_unreadable(self):
        self.desc = (1, None)
        self.tick()
        self.assertEqual(self.jt(), ["[jarvis watch] worker hl-01234's headless state can't be read — jarvis doctor;"])
        self.assertIn("hlstate " + self.HL, self.seen())
        self.assertIn("T\tsource\tunknown:headless\t1", watch_log_lines(self.state))
        self.assertEqual(self.br.reads(self.HL), [], "no screen is read")
        self.assertEqual(self.br.budget_screens, [(self.HL, None)], "budget_tick with no screen")
        self.assertEqual(self.hl_calls[0], ("describe", "--run=" + self.HL))

    def test_limit_permission_orphan_unknown(self):
        self.describe(phase="running", effective_phase="orphaned", invocation=2, started=self.now,
                      result={"diagnostics": [{"kind": "quota"}, {"kind": "permission"}], "stderr_tail": []})
        self.tick()
        self.assertEqual(self.jt(), ["[jarvis watch] usage limit in worker hl-01234 (its CLI reported it) — read its log; "
                                     "worker hl-01234 was refused a permission or asked a question it couldn't — read its log; "
                                     "worker hl-01234's supervisor is gone but its CLI still runs (orphaned, still counted in the caps) — jarvis doctor;"])
        r = records.RecordStore(self.state)
        self.assertEqual((r.get(self.HL, "headless_phase"), r.get(self.HL, "headless_invocation"), r.get(self.HL, "headless_exit")), ("orphaned", "2", ""))
        self.tick()
        self.assertEqual(len(self.jt()), 1, "once per invocation")
        self.describe(phase="exited", effective_phase="unknown", invocation=3, result={"stderr_tail": ["Error: rate limit exceeded"]})
        self.tick()
        self.assertEqual(self.jt()[-1], "[jarvis watch] usage limit in worker hl-01234 (its CLI reported it) — read its log; "
                                        "worker hl-01234's invocation 3 vanished without a result — jarvis doctor;")
        self.describe(phase="exited", effective_phase="exited", invocation=4, result={"stderr_tail": "not a list", "diagnostics": ["x"]})
        self.handoff(mtime=self.now + 5)
        self.tick()
        self.assertEqual(len(self.jt()), 3, "a handoff since: nothing; nor a malformed result")

    def test_busy(self):
        self.describe(phase="running", effective_phase="running", invocation=1, started=self.now - 3600, last_output=self.now - 50 * 60)
        self.tick()
        self.assertEqual(self.jt(), ["[jarvis watch] worker hl-01234 has run 50 min with no output and no handoff — read its log;"])
        self.assertIn("stall %s busy 1 %d" % (self.HL, self.now - 50 * 60), self.seen())
        self.describe(phase="running", effective_phase="starting", invocation=1, started=self.now - 3600, last_output=1.5)
        self.tick()
        self.assertEqual(len(self.jt()), 2, "a last_output that isn't whole seconds: from the start")
        self.assertEqual(self.br.sends(self.HL), [], "silent thinking is never nudged")

    def test_exit_nudge_escalation(self):
        self.describe(phase="exited", effective_phase="exited", invocation=1, started=self.now - 3600, ended=self.now - 60, exit_code=0)
        self.tick()
        self.assertEqual(self.jt(), ["[jarvis watch] worker hl-01234's turn exited (0) without a handoff — read its log (jarvis read hl-01234);"])
        self.assertEqual(self.br.sends(self.HL), [], "not JARVIS_STALL_MIN old yet")
        self.describe(phase="exited", effective_phase="exited", invocation=1, started=self.now - 3600, ended=self.now - 16 * 60, exit_code=0)
        self.tick()
        self.assertEqual(self.br.sends(self.HL), [(watch.NUDGE,)])
        r = records.RecordStore(self.state)
        self.assertEqual(r.get(self.HL, "nudged_inv"), "1")
        self.assertEqual(self.audit()[-1], "T auto-nudge run=%s brief=handoffs/briefs/w.md prompt=exit resume result=sent" % self.HL)
        self.assertEqual(len(self.jt()), 1, "the alert was once per invocation")
        self.describe(phase="interrupted", effective_phase="interrupted", invocation=2, started=self.now - 60, ended=self.now - 20 * 60, signal="INT")
        self.tick()
        self.assertEqual(self.jt()[-1], "[jarvis watch] worker hl-01234 exited again (signal INT) without a handoff after its nudge — no more nudges; read its log;")
        self.assertEqual(len(self.br.sends(self.HL)), 1, "never a second nudge")

    def test_nudge_gates_and_failure(self):
        ended = dict(phase="exited", effective_phase="exited", invocation=1, started=self.now - 3600, ended=self.now - 16 * 60, exit_code=1)
        self.describe(**ended)
        self.record(self.HL, budget="time 60 1")
        self.tick()
        self.assertEqual(self.br.sends(self.HL), [], "over budget: no paid turn")
        self.record(self.HL, budget="")
        self.config(JARVIS_FASTPATH="trust edit")
        self.tick()
        self.assertEqual(self.br.sends(self.HL), [], "nudge not in JARVIS_FASTPATH")
        self.config(JARVIS_FASTPATH="trust edit nudge")
        self.br.fail = lambda term, args: True
        self.tick()
        self.assertEqual(self.jt()[-1], "[jarvis watch] worker hl-01234 couldn't be nudged (superset refused the send) — read its log;")
        self.assertIn("hlnudge %s 1" % self.HL, self.seen())
        self.record(self.HL, nudged=str(self.now - 7200), nudged_inv="")
        self.br.fail = lambda term, args: False
        self.describe(**dict(ended, invocation=2))
        self.tick()
        self.assertIn("exited again (1)", self.jt()[-1], "an older record (nudged, no nudged_inv): by time")

    def test_hl_val(self):
        d = {"a": 1, "b": 1.0, "c": 1.5, "d": True, "e": None, "f": "s", "g": {"x": [1, "y"]}, "h": False, "i": "é"}
        want = {"a": "1", "b": "1.0", "c": "1.5", "d": "true", "e": "", "f": "s", "g": '{"x":[1,"y"]}', "h": "false", "i": "é", "z": ""}
        for k, v in want.items():
            self.assertEqual(watch.hl_val(d, k), v, k)
            if shutil.which("jq") and (k != "b" or bash_fn("jq -n 1.0").stdout.strip() == b"1.0"):  # jq 1.6 prints 1
                p = bash_fn('. "$L/host-headless.sh"; hl_val "$1" ".$2"', json.dumps(d), k)
                self.assertEqual(p.stdout.decode().rstrip("\n"), v, "jq: " + k)
        self.assertEqual(watch.hl_val({"a": {"b": 2}}, "a", "b"), "2")
        self.assertEqual(watch.hl_val({"a": 3}, "a", "b"), "")
        self.assertEqual(watch.hl_msg(None), "the headless helper gave no reason")
        self.assertEqual(watch.hl_msg({"message": "busy"}), "busy")


class WatchPrTest(TickBase):
    """PR alerts in a real tick (pr_watch_test.py covers the poller itself): the batch stays the
    plain five lines without them, and a running worker holds a PR-only wake until it is through."""

    PR = {"JARVIS_PR_POLL_MIN": "1", "JARVIS_PR_REPO": "github.com/o/r", "JARVIS_GH_BIN": "/nonexistent/gh",
          "JARVIS_PR_WARM_SEC": "0", "JARVIS_PR_COLD_SEC": "0"}

    def setUp(self):
        TickBase.setUp(self)
        from jarvis_core import pr_watch
        self.prw = pr_watch
        self.br.answers["band"] = (0, "green\tfine\n", "")

    def outbox(self, n=1):
        st = self.prw.new_state("github.com/o/r")
        st["outbox"] = [{"id": ("%x" % i) * 64, "seq": i, "repo": "github.com/o/r", "number": i, "kind": "pr-opened", "object_id": i,
                         "revision": "0123456789abcdef", "first_at": self.now - 60, "last_at": self.now - 60, "head_sha": "c" * 40,
                         "count": 1} for i in range(1, n + 1)]
        self.prw.save_state(self.state, st)

    def tick(self):
        """Polling on with no slice due: the saved state drains as it is (with polling off nothing is read)."""
        prw, state = self.prw, self.state

        class Idle:
            sync, enabled = False, True

            def collect(self, queued):
                return prw.load_state(state)

            def submit(self):
                pass
        return TickBase.tick(self, Idle())

    def test_empty_pr_state_keeps_legacy_bytes(self):
        self.config(**self.PR)
        self.prw.save_state(self.state, self.prw.new_state("github.com/o/r"))
        self.br.screens[self.RUN] = "Working… esc to interrupt"
        self.config(JARVIS_BATCH_SEC="600", **self.PR)
        self.handoff(status="blocked", brief="handoffs/briefs/other.md")
        self.tick()
        with open(watch.pending_path(self.state)) as fh:
            text = fh.read()
        self.assertEqual(len(text.splitlines()), 5, "no PR alert: the plain batch")
        self.assertNotIn("pr_meta", text)

    def test_active_worker_holds_then_rides_along(self):
        self.config(**self.PR)
        self.outbox()
        self.br.screens[self.RUN] = "Working… esc to interrupt"
        self.tick()
        self.assertEqual(self.br.sends("jt"), [], "PR only while a worker runs: held for its wake")
        self.assertEqual(watch.pending_get(self.state, "kinds"), " pr-opened")
        self.assertIn("pr-hold", "\n".join(watch_log_lines(self.state)))
        self.assertFalse([c for c in self.br.calls if c[0] == "band"], "workers decide it first: no band read")
        self.handoff()
        self.tick()
        sends = self.br.sends("jt")
        self.assertEqual(len(sends), 1)
        self.assertIn("handoff handoffs/2026-12-06-1000-w.md (done); PR github.com/o/r#1 opened (head cccccccccccc);", sends[0][0])
        self.assertFalse(self.has_pending())

    def test_worker_through_without_a_wake(self):
        self.config(**self.PR)
        self.outbox()
        self.br.screens[self.RUN] = "Working… esc to interrupt"
        self.tick()
        self.assertEqual(self.br.sends("jt"), [])
        self.record(self.RUN, state="closed")
        self.tick()
        self.assertEqual(len(self.br.sends("jt")), 1, "no worker left: the PR alert goes on its own")
        self.assertIn("PR github.com/o/r#1 opened", self.br.sends("jt")[0][0])

class BudgetTest(WatchBase):
    """budget.py: lib/budget.sh's limits, working time, ask and pause, respawn gate and jarvis budget."""

    RUN = "w1"
    HL = "hl-0123456789abcdef"
    BRIEF = "handoffs/briefs/w.md"
    CFG = {"JARVIS_BUDGET_MIN": "90", "JARVIS_BUDGET_USD": "15", "JARVIS_BUDGET_CTX": "600000", "JARVIS_BUDGET_TESTS": "6",
           "JARVIS_BUDGET_ATTEMPTS": "2", "JARVIS_BUDGET_SEC": "300", "JARVIS_BUDGET_GRACE_MIN": "10", "JARVIS_WATCH_SEC": "60"}

    def setUp(self):
        WatchBase.setUp(self)
        self.cfg = dict(self.CFG)
        self.ctx = watch_ctx(self.root, **self.cfg)
        self.br = FakeBridge()
        self.now = int(time.time())
        write(os.path.join(self.root, self.BRIEF), "# w\nworker: claude\n\n## Scope\n")
        self.record(self.RUN, run=self.RUN, brief=self.BRIEF, agent="claude", state="running", spawned=str(self.now - 3600))
        self.rs = records.RecordStore(self.state)
        self.bs = budget.bud(self.ctx)
        self.desc = (0, {})
        self.hl_calls = []

    def config(self, **kv):
        self.cfg.update(kv)
        self.ctx = watch_ctx(self.root, **self.cfg)

    def record(self, name, **kv):
        records.RecordStore(self.state).update(name, list(kv.items()))

    def fake_hl(self, ctx, sub, *flags):
        self.hl_calls.append((sub,) + flags)
        if sub == "interrupt":
            return self.interrupt
        return self.desc

    def handoff(self, status="partial", mtime=None, name="2026-12-06-1000-w.md", brief=None):
        f = os.path.join(self.root, "handoffs", name)
        write(f, "# w\nstatus: %s\nbrief: %s\n" % (status, brief or self.BRIEF))
        if mtime:
            os.utime(f, (mtime, mtime))
        return f

    def tick(self, screen="busy", run=None):
        with unittest.mock.patch.object(runs, "hl", self.fake_hl):
            return budget.budget_tick(self.ctx, self.br, run or self.RUN, screen)

    # -- limits

    def test_parse_kv(self):
        P = budget.parse_kv
        self.assertEqual(P("min=120"), ("min", "120"))
        self.assertEqual(P("ctx=350k"), ("ctx", "350000"))
        self.assertEqual(P("ctx=350K"), ("ctx", "350000"))
        self.assertEqual(P("usd=12.5"), ("usd", "12.5"))
        self.assertEqual(P("attempts=3"), ("attempts", "3"))
        for bad in ("min", "min=", "min=1.5", "usd=1.", "usd=.5", "usd=x", "tests=-1", "foo=1", "min=12k", "=3"):
            self.assertIsNone(P(bad), bad)
        self.assertEqual(P("ctx=k"), ("ctx", "000"), "as budget_kv: k alone is 000")

    def test_limits(self):
        L = budget.limits
        self.assertEqual(L(self.ctx, self.BRIEF), {"min": "90", "usd": "15", "ctx": "600000", "tests": "6", "attempts": "2"})
        write(os.path.join(self.root, self.BRIEF), "# w\nbudget: min=120 usd=25 ctx=350k bogus=1 tests=x attempts=3\nbudget: min=1\n## Goal\nbudget: min=2\n")
        self.assertEqual(L(self.ctx, self.BRIEF), {"min": "120", "usd": "25", "ctx": "350000", "tests": "6", "attempts": "3"})
        self.record(self.RUN, limits="usd=30 min=200")
        self.assertEqual(L(self.ctx, self.BRIEF, self.RUN)["usd"], "30")
        self.assertEqual(L(self.ctx, self.BRIEF, self.RUN)["min"], "200")
        write(os.path.join(self.root, self.BRIEF), "# w\nbudget: <min=… usd=…>\n")
        self.assertEqual(L(self.ctx, self.BRIEF)["min"], "90", "a placeholder is no budget")
        write(os.path.join(self.root, self.BRIEF), "# w\n## Goal\nbudget: min=5\n")
        self.assertEqual(L(self.ctx, self.BRIEF)["min"], "90", "only the header counts")
        self.assertEqual(L(self.ctx, "handoffs/briefs/none.md")["min"], "90")

    def test_handoff_of_prefers_the_one_to_merge(self):
        write(os.path.join(self.root, "handoffs/merged/2026-12-09-1000-old.md"), "# o\nstatus: partial\nbrief: %s\n" % self.BRIEF)
        self.assertEqual(budget.handoff_of(self.ctx, self.BRIEF), "handoffs/merged/2026-12-09-1000-old.md")
        self.handoff()
        sh = lambda: bash_fn(RUNS_PRELUDE + 'handoff_of "$1"', self.root, self.BRIEF, env=C_ENV).stdout.decode().strip()  # noqa: E731
        self.assertEqual((budget.handoff_of(self.ctx, self.BRIEF), sh()), ("handoffs/2026-12-06-1000-w.md",) * 2)

    def test_settings(self):
        """jarvis.conf's own values: unlimited is no limit, 600k is read as a brief's is, and one that can't be
        read stops the next spawn, never a running worker."""
        self.bs.update(self.RUN, [("work", "60000"), ("usd", "99"), ("ctx", "590000"), ("tests", "50"), ("read", str(self.now))])
        U = lambda: budget.usage(self.ctx, self.RUN)  # noqa: E731
        self.assertEqual(budget.reached(*U()), "min: 1000m/90m")
        for none in ("unlimited", "", " off ", "Unlimited"):
            with self.subTest(none=none):
                self.config(**{"JARVIS_BUDGET_" + k: none for k in ("MIN", "USD", "CTX", "TESTS", "ATTEMPTS")})
                use, lims = U()
                self.assertEqual(set(lims.values()), {""})
                self.assertIsNone(budget.reached(use, lims))
                self.assertEqual([budget.fmt(k, use, lims) for k in budget.KEYS],
                                 ["1000m/unlimited", "$99.0/unlimited", "590k/unlimited", "50/unlimited"])
                self.assertEqual(self.tick(), "", "never asked to stop")
                self.assertEqual(self.br.sends(self.RUN), [])
                for i in range(3):
                    self.record("old%d" % i, brief="handoffs/briefs/o.md", state="merged", spawned="1")
                budget.budget_gate(self.ctx, "handoffs/briefs/o.md")  # no attempts limit either
        self.config(JARVIS_BUDGET_CTX="600k")
        self.assertIsNone(budget.reached(*U()))
        self.bs.update(self.RUN, [("ctx", "600000")])
        self.assertEqual(budget.reached(*U()), "ctx: 600k/600k")
        for k, bad, want in (("MIN", "90m", "a whole number or unlimited"), ("USD", "15usd", "a number or unlimited"),
                             ("CTX", "1M", "a whole number (600k works too) or unlimited"), ("TESTS", "-1", "a whole number or"),
                             ("ATTEMPTS", "two", "a whole number or")):
            with self.subTest(bad=bad):
                self.config(**dict(self.CFG, **{"JARVIS_BUDGET_" + x: "unlimited" for x in ("MIN", "USD", "CTX", "TESTS")}))
                self.config(**{"JARVIS_BUDGET_" + k: bad})
                self.assertIsNone(budget.reached(*U()), "a typo never stops a worker")
                with self.assertRaises(Die) as e:
                    budget.budget_gate(self.ctx, "handoffs/briefs/new.md")
                self.assertIn("JARVIS_BUDGET_%s=%s: give %s" % (k, bad, want), e.exception.msg)

    # -- working time

    def test_record_screen(self):
        budget.record_screen(self.ctx, self.RUN, "111")
        self.assertEqual(self.bs.get(self.RUN, "work"), "0", "no earlier tick: nothing counted")
        self.assertEqual(self.bs.get(self.RUN, "screen"), "111")
        self.bs.update(self.RUN, [("seen", str(self.now - 30))])
        budget.record_screen(self.ctx, self.RUN, "222")
        self.assertIn(int(self.bs.get(self.RUN, "work")), (30, 31))
        self.assertEqual(self.bs.get(self.RUN, "changed"), self.bs.get(self.RUN, "seen"))
        self.bs.update(self.RUN, [("seen", str(self.now - 3600)), ("work", "10")])
        budget.record_screen(self.ctx, self.RUN, "333")
        self.assertEqual(self.bs.get(self.RUN, "work"), "130", "at most two ticks' worth")
        self.bs.update(self.RUN, [("seen", str(self.now - 30)), ("changed", "5")])
        budget.record_screen(self.ctx, self.RUN, "333")
        self.assertEqual((self.bs.get(self.RUN, "work"), self.bs.get(self.RUN, "changed")), ("130", "5"), "unchanged: only seen moves")

    def test_record_headless(self):
        with unittest.mock.patch.object(runs, "hl", self.fake_hl):
            budget.record_headless(self.ctx, self.HL, {"active_sec_total": 90.7})
            self.assertEqual((self.bs.get(self.HL, "work"), self.bs.get(self.HL, "hl_sec")), ("90", "90"))
            budget.record_headless(self.ctx, self.HL, {"active_sec_total": 90})
            self.assertEqual(self.bs.get(self.HL, "work"), "90", "the same clock adds nothing")
            budget.record_headless(self.ctx, self.HL, {"active_sec_total": 50})
            self.assertEqual(self.bs.get(self.HL, "work"), "90", "nor does a smaller one")
            self.desc = (0, {"active_sec_total": 150})
            budget.record_headless(self.ctx, self.HL)
            self.assertEqual((self.bs.get(self.HL, "work"), self.bs.get(self.HL, "hl_sec")), ("150", "150"), "described when not given")
            for bad in ({}, {"active_sec_total": None}, {"active_sec_total": "x"}, {"active_sec_total": True}):
                budget.record_headless(self.ctx, self.HL, bad)
            self.desc = (1, None)
            budget.record_headless(self.ctx, self.HL)
        self.assertEqual(self.bs.get(self.HL, "work"), "150")

    # -- use and format

    def test_fmt_reached_parity_with_awk(self):
        cases = [("usd", "6.05", "15"), ("usd", "6.15", "15.50"), ("usd", "0", "15"), ("ctx", "180499", "600000"),
                 ("ctx", "180500", "350000"), ("ctx", "999", "1499"), ("min", "42", "90"), ("tests", "1", "6")]
        for k, u, lim in cases:
            prog = {"usd": 'printf "$%.1f/$%s", u, l', "ctx": 'printf "%dk/%dk", u / 1000 + 0.5, l / 1000 + 0.5'}.get(k)
            if prog:
                want = subprocess.run(["awk", "-v", "u=" + u, "-v", "l=" + lim, "BEGIN { %s }" % prog],
                                      stdout=subprocess.PIPE, check=True).stdout.decode()
            else:
                want = ("%sm/%sm" if k == "min" else "%s/%s") % (u, lim)
            self.assertEqual(budget.fmt(k, {k: u}, {k: lim}), want, (k, u, lim))
        lims = {"min": "90", "usd": "15", "ctx": "600000", "tests": "6"}
        self.assertIsNone(budget.reached({"min": "89", "usd": "", "ctx": "", "tests": ""}, lims))
        self.assertEqual(budget.reached({"min": "10", "usd": "15.0", "ctx": "700000", "tests": ""}, lims), "usd: $15.0/$15")
        self.assertEqual(budget.reached({"min": "90", "usd": "20", "ctx": "", "tests": ""}, lims), "min: 90m/90m", "min first")
        self.assertEqual(budget.reached({"min": "0", "usd": "", "ctx": "", "tests": "6"}, lims), "tests: 6/6")
        self.assertEqual(budget.fmt("usd", {"usd": ""}, lims), "$0.0/$15", "unread shows 0")

    def test_usage_and_line(self):
        self.bs.update(self.RUN, [("work", "125"), ("usd", "6.1"), ("ctx", "180000"), ("tests", "7"), ("measured", str(self.now))])
        use, lims = budget.usage(self.ctx, self.RUN)
        self.assertEqual(use, {"min": "2", "usd": "6.1", "ctx": "180000", "tests": "7"})
        self.record(self.RUN, budget_asked="0", paused="60")
        line = budget.format_line(self.ctx, self.RUN)
        hm = lambda e: time.strftime("%H:%M", time.localtime(e))  # noqa: E731
        self.assertEqual(line, "2m/90m working (1h00m since spawn) · $6.1/$15 · ctx 180k/600k · tests 7/6 (over) · "
                               "asked for a partial handoff %s · paused %s" % (hm(0), hm(60)))
        self.record("c1", run="c1", brief=self.BRIEF, agent="codex", state="running", spawned=str(self.now))
        self.assertEqual(budget.usage(self.ctx, "c1")[0], {"min": "0", "usd": "", "ctx": "", "tests": ""})
        self.assertEqual(budget.format_line(self.ctx, "c1"), "0m/90m working (0m since spawn)")
        self.record("c2", run="c2", brief=self.BRIEF, agent="claude", state="running", spawned=str(self.now))
        self.assertEqual(budget.format_line(self.ctx, "c2"), "0m/90m working (0m since spawn) · no transcript found yet")
        self.assertTrue(budget.bud(self.ctx).get("c2", "measured"), "measured now, none found")
        self.record(self.HL, run=self.HL, host="headless", brief=self.BRIEF, agent="codex", state="running", spawned=str(self.now))
        self.desc = (0, {"active_sec_total": 61})
        with unittest.mock.patch.object(runs, "hl", self.fake_hl):
            self.assertEqual(budget.format_line(self.ctx, self.HL),
                             "1m/90m working (0m since spawn) · USD/context/test budgets unavailable for this CLI")
            self.record(self.HL, agent="claude", pause_failed="120")
            self.assertEqual(budget.format_line(self.ctx, self.HL),
                             "1m/90m working (0m since spawn) · USD/context/tests unknown: no transcript of its session found "
                             "(telemetry warning) · pause FAILED %s" % hm(120))

    def test_measure_reads_transcripts(self):
        proj = re.sub(r"[^A-Za-z0-9]", "-", self.root)
        d = os.path.join(self.ctx.claude_dir, "projects", proj)
        write(os.path.join(self.state, "sessions", self.RUN), "s1\n")
        write(os.path.join(d, "s1.jsonl"), "")
        write(os.path.join(d, "s1/subagents/a.jsonl"), "")
        write(os.path.join(d, "s1/subagents/notes.txt"), "")
        self.assertEqual(budget.transcript_files(self.ctx, self.RUN), [os.path.join(d, "s1.jsonl"), os.path.join(d, "s1/subagents/a.jsonl")])
        got = []

        def fake_run(argv, **kw):
            got.append(argv)
            return subprocess.CompletedProcess(argv, 0, b"4.2 120000 3\n", b"")
        with unittest.mock.patch.object(budget.subprocess, "run", fake_run):
            budget.measure(self.ctx, self.RUN)
            self.assertEqual(argv_tail(got[0]), ["--budget", os.path.join(self.state, "budget", self.RUN + ".json"),
                                                 os.path.join(d, "s1.jsonl"), os.path.join(d, "s1/subagents/a.jsonl")])
            self.assertEqual(got[0][:3], [sys.executable, "-I", "-B"])
            self.assertTrue(got[0][3].endswith("handoffs/bin/cc_usage_audit.py"))
            self.assertEqual([self.bs.get(self.RUN, k) for k in ("usd", "ctx", "tests")], ["4.2", "120000", "3"])
            budget.measure(self.ctx, self.RUN)
            self.assertEqual(len(got), 1, "at most every JARVIS_BUDGET_SEC")
            budget.measure(self.ctx, self.RUN, True)
            self.assertEqual(len(got), 2, "now: read again")
        self.record(self.RUN, agent="codex")
        budget.measure(self.ctx, self.RUN, True)
        self.assertEqual(len(got), 2, "only a Claude worker has transcripts")

    def test_find_session(self):
        sdir = os.path.join(self.ctx.claude_dir, "sessions")
        os.makedirs(os.path.join(self.root, ".git"))
        sp = self.now - 3600
        proj = re.sub(r"[^A-Za-z0-9]", "-", self.root)
        tr = os.path.join(self.ctx.claude_dir, "projects", proj)
        spawn = "You are a Jarvis worker. Read AGENTS.md, then do the task in %s." % self.BRIEF
        write(os.path.join(tr, "s-good.jsonl"), json.dumps({"message": spawn}) + "\n")
        write(os.path.join(tr, "s-other.jsonl"), json.dumps({"message": "hello"}) + "\n")
        write(os.path.join(sdir, "1.json"), json.dumps({"sessionId": "s-old", "startedAt": (sp - 60) * 1000, "cwd": self.root}))
        write(os.path.join(sdir, "2.json"), json.dumps({"sessionId": "s-other", "startedAt": sp * 1000, "cwd": self.root}))
        write(os.path.join(sdir, "3.json"), json.dumps({"sessionId": "s-good", "startedAt": (sp + 9) * 1000, "cwd": self.root + "/handoffs"}))
        write(os.path.join(sdir, "4.json"), "not json")
        self.assertEqual(budget.find_session(self.ctx, self.RUN), "s-good")
        self.assertEqual(budget.transcript_files(self.ctx, self.RUN), [os.path.join(tr, "s-good.jsonl")])
        self.assertEqual(self.bs.get(self.RUN, "sid"), "s-good", "kept for the next read")
        self.record(self.RUN, spawned="")
        self.assertEqual(budget.find_session(self.ctx, self.RUN), "")

    # -- the watcher's tick (terminal)

    def over(self, **kv):
        self.bs.update(self.RUN, [("work", str(100 * 60))] + list(kv.items()))

    def test_tick_ask_grace_escape(self):
        self.assertEqual(self.tick(), "", "under budget: nothing")
        self.assertEqual(self.bs.get(self.RUN, "screen"), str(cksum.crc("busy")))
        self.over(measured=str(self.now))
        ev = self.tick()
        self.assertEqual(ev, " worker w1 hit its min budget — asked for a partial handoff;")
        self.assertEqual(self.br.sends(self.RUN), [("[jarvis] Budget reached (min: 100m/90m). Stop the current approach now. Write your handoff "
                                                    "with status: partial — what's done, what's left, what you tried that failed and why — then stop.",)])
        asked = int(self.rs.get(self.RUN, "budget_asked"))
        self.assertEqual(self.rs.get(self.RUN, "budget"), "min 100m/90m %d" % asked)
        self.assertEqual(self.tick(), "", "asked once; inside the grace nothing more")
        self.record(self.RUN, budget_asked=str(self.now - 11 * 60))
        self.bs.update(self.RUN, [("changed", str(self.now - 1000))])
        self.assertEqual(self.tick(screen=""), "", "past the grace but not working: no Escape")
        self.assertEqual(self.tick(screen="moving"), " worker w1 paused over budget, no handoff — read its terminal;")
        self.assertEqual(self.br.sends(self.RUN)[-1], ("--keys", "esc"))
        self.assertTrue(self.rs.get(self.RUN, "paused"))
        n = len(self.br.calls)
        self.assertEqual(self.tick(screen="moving more"), "", "paused once")
        self.assertEqual(len(self.br.calls), n)

    def test_tick_failed_sends(self):
        self.br.fail = lambda term, args: True
        self.over(measured=str(self.now))
        self.assertEqual(self.tick(), " worker w1 hit its min budget, and the ask couldn't be typed into its terminal — read it;")
        self.record(self.RUN, budget_asked=str(self.now - 11 * 60))
        self.assertEqual(self.tick(screen="moving"), " worker w1 is over budget with no handoff, and its terminal took no Escape — read it;")
        self.assertTrue(self.rs.get(self.RUN, "pause_failed"))
        self.assertEqual(self.tick(screen="again"), "")

    def test_tick_handed_off(self):
        self.over(measured=str(self.now))
        self.handoff(status="blocked", mtime=self.now)
        self.assertNotEqual(self.tick(), "", "a blocked handoff doesn't end it")
        self.record(self.RUN, budget="", budget_asked="")
        self.handoff(status="partial", mtime=self.now, name="2026-12-06-1001-w.md")
        self.assertEqual(self.tick(), "", "a handoff since spawn: finished")
        self.record(self.RUN, budget_asked=str(self.now - 11 * 60))
        self.assertEqual(self.tick(screen="moving"), "", "a handoff since the ask: no Escape")
        self.record(self.RUN, state="merged")
        self.assertEqual(self.tick(), "")
        self.assertEqual(budget.budget_tick(self.ctx, self.br, "../x", "s"), "")
        self.assertEqual(budget.budget_tick(self.ctx, self.br, "nosuch", "s"), "")

    # -- the watcher's tick (headless)

    def hl_record(self, **kv):
        self.record(self.HL, run=self.HL, host="headless", brief=self.BRIEF, agent="claude", state="running",
                    spawned=str(self.now - 3600), **kv)

    def test_tick_headless(self):
        self.hl_record()
        self.desc = (0, {"active_sec_total": 100 * 60, "cli": {"alive": True}})
        ev = self.tick(run=self.HL, screen=None)
        self.assertEqual(ev, " worker hl-01234 hit its min budget mid-turn; the ask for a partial handoff couldn't be delivered "
                             "(headless: a running turn takes no message) — it is interrupted after 10 min without a handoff;")
        self.assertEqual(self.br.sends(self.HL), [], "no send to a headless run")
        self.assertEqual(self.tick(run=self.HL, screen=None), "")
        self.record(self.HL, budget_asked=str(self.now - 11 * 60))
        self.interrupt = (0, {"ok": True})
        self.assertEqual(self.tick(run=self.HL, screen=None), " worker hl-01234 paused over budget (its turn interrupted), no handoff — read its log;")
        self.assertEqual(self.hl_calls[-1], ("interrupt", "--run=" + self.HL))
        self.assertTrue(self.rs.get(self.HL, "paused"))

    def test_tick_headless_exited_rc5_and_remaining(self):
        self.hl_record()
        self.desc = (0, {"active_sec_total": 100 * 60, "cli": {"alive": False}})
        self.assertEqual(self.tick(run=self.HL, screen=None),
                         " worker hl-01234 hit its min budget with its turn over; no new turn is started for the ask — read its log;")
        self.record(self.HL, budget_asked=str(self.now - 11 * 60))
        self.assertEqual(self.tick(run=self.HL, screen=None), "", "its turn over: nothing to interrupt")
        self.desc = (0, {"active_sec_total": 100 * 60, "cli": {"alive": True}})
        self.interrupt = (5, None)
        self.assertEqual(self.tick(run=self.HL, screen=None), "", "rc 5: its turn ended meanwhile")
        self.assertEqual(self.rs.get(self.HL, "paused") + self.rs.get(self.HL, "pause_failed"), "")
        self.interrupt = (1, {"remaining": [{"pid": 4242}, {"pid": "77"}]})
        self.assertEqual(self.tick(run=self.HL, screen=None),
                         " worker hl-01234 is over budget with no handoff, and the interrupt left pid 4242, 77 running — read it;")
        self.assertTrue(self.rs.get(self.HL, "pause_failed"))
        self.assertEqual(budget._remaining(None), "")
        self.assertEqual(budget._remaining({"remaining": [1]}), "")
        self.desc = (1, None)
        self.record(self.HL, pause_failed="")
        self.assertEqual(self.tick(run=self.HL, screen=None), "", "unreadable: nothing")

    # -- spawn's gate

    def gate(self, after="", force=False):
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                budget.budget_gate(self.ctx, self.BRIEF, after, force)
            return None, err.getvalue()
        except Die as e:
            return e.msg, err.getvalue()

    def test_gate(self):
        self.assertEqual(self.gate(), (None, ""), "one run of two")
        self.record(self.RUN, budget="usd $16.0/$15 %d" % self.now)
        msg, _ = self.gate()
        self.assertEqual(msg, "%s can't be respawned yet: a run of it reached its budget: w1 (usd $16.0/$15). Read its partial handoff, "
                              "sharpen or split the brief, then respawn with --after <that handoff>. --force passes this (logged)." % self.BRIEF)
        self.handoff(mtime=self.now - 7200)
        msg, _ = self.gate()
        self.assertIn("Read its partial handoff (handoffs/2026-12-06-1000-w.md), sharpen", msg)
        msg, _ = self.gate("handoffs/2026-12-06-1000-w.md")
        self.assertEqual(msg, "%s can't be respawned yet: a run of it reached its budget: w1 (usd $16.0/$15). --after handoffs/2026-12-06-1000-w.md "
                              "was written before its latest run started: ask that worker for its handoff, or --force" % self.BRIEF)
        self.handoff(name="2026-12-06-1100-x.md", brief="handoffs/briefs/x.md")
        msg, _ = self.gate("handoffs/2026-12-06-1100-x.md")
        self.assertTrue(msg.endswith("--after handoffs/2026-12-06-1100-x.md isn't a handoff for it (its brief: is 'handoffs/briefs/x.md')"))
        self.handoff(name="2026-12-06-1200-w.md", brief="./" + self.BRIEF)
        self.assertEqual(self.gate("handoffs/2026-12-06-1200-w.md"), (None, ""), "a fresh handoff, ./ or not")
        self.assertEqual(self.gate(force=True), (None, "jarvis: --force: past the respawn gate (a run of it reached its budget: w1 (usd $16.0/$15)); "
                                                       "logged in handoffs/.jarvis/audit.log\n"))
        self.assertEqual(audit_lines(self.state)[-1], "T budget-force run=- brief=%s runs=1 attempts=2 budget=reached result=passed" % self.BRIEF)

    def test_gate_attempts(self):
        self.record("w2", run="w2", brief=self.BRIEF, agent="claude", state="merged", spawned=str(self.now - 60))
        msg, _ = self.gate()
        self.assertTrue(msg.startswith("%s can't be respawned yet: it has used its 2 attempts (w1, w2). Read" % self.BRIEF), msg)
        write(os.path.join(self.root, self.BRIEF), "# w\nbudget: attempts=3\n")
        self.assertEqual(self.gate(), (None, ""))

    # -- jarvis budget

    def cmd(self, *args):
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                rc = budget.cmd_budget(self.ctx, list(args))
            return rc, out.getvalue(), ""
        except Die as e:
            return e.code, out.getvalue(), e.msg

    def test_cmd_budget(self):
        self.bs.update(self.RUN, [("measured", str(self.now))])
        self.assertEqual(self.cmd()[2], "usage: jarvis budget <terminal> [min=N] [usd=N] [ctx=N[k]] [tests=N]")
        self.assertEqual(self.cmd("nosuch")[2], "no run nosuch in handoffs/.jarvis/runs")
        rc, out, _ = self.cmd("w")
        self.assertEqual((rc, out), (0, "0m/90m working (1h00m since spawn) · no transcript found yet\n"), "a prefix resolves")
        self.assertEqual(self.cmd(self.RUN, "attempts=3")[2], "attempts=3: give min=, usd=, ctx= or tests= a number (attempts is per brief: its budget: line)")
        self.assertEqual(self.cmd(self.RUN, "usd=x")[2].split(":")[0], "usd=x")
        self.record(self.RUN, limits="usd=20 min=100", budget="usd $21.0/$20 5", budget_asked="5", paused="6", pause_failed="7")
        rc, out, _ = self.cmd(self.RUN, "usd=30", "ctx=400k")
        self.assertEqual(rc, 0)
        self.assertEqual(out, "run w1: limits min=100 usd=30 ctx=400000; its ask and pause are re-armed\n"
                              "0m/100m working (1h00m since spawn) · no transcript found yet\n")
        self.assertEqual(self.rs.get(self.RUN, "limits"), "min=100 usd=30 ctx=400000")
        self.assertEqual(self.rs.get(self.RUN, "budget_was"), "usd $21.0/$20 5")
        for k in ("budget", "budget_asked", "paused", "pause_failed"):
            self.assertEqual(self.rs.get(self.RUN, k), "", k)
            self.assertIn(k + ": ", self.rs.lines(self.RUN), "the key kept, emptied, as run_set writes it")
        self.assertEqual(audit_lines(self.state)[-1], "T budget-raise run=w1 brief=%s limits=min=100,usd=30,ctx=400000 result=set" % self.BRIEF)
        self.cmd(self.RUN, "min=5")
        self.assertEqual(self.rs.get(self.RUN, "budget_was"), "usd $21.0/$20 5", "no budget: budget_was kept")

    def test_budget_op(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(budget.cmd_budget_op(self.ctx, ["check", self.RUN]), 1)
            self.over()
            self.assertEqual(budget.cmd_budget_op(self.ctx, ["check", self.RUN]), 0)
        self.assertEqual(out.getvalue(), "min: 100m/90m\n")
        with self.assertRaises(Die) as e:
            budget.cmd_budget_op(self.ctx, ["nope"])
        self.assertEqual(e.exception.code, 2)


def argv_tail(argv):
    return argv[4:]


class WatchLoopTest(TickBase):
    """cmd_watch: its flags, the loop's start (watch.pid, the seen seed, the banner) and the re-exec on an upgrade."""

    def run_cmd(self, args, **kw):
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = watch.cmd_watch(self.ctx, args, br=self.br, **kw)
        except Die as e:
            rc, err = e.code, io.StringIO("jarvis: %s\n" % e.msg)
        return rc, out.getvalue(), err.getvalue()

    def patterns_answer(self):
        self.br.answers["watch-patterns"] = (0, "\0".join(bash_patterns()) + "\0" + "0\0", "")

    def test_flags(self):
        self.assertEqual(self.run_cmd(["--ack"]), (1, "", "jarvis: usage: jarvis watch --ack <token> (jarvis status shows it beside the alerts)\n"))
        self.assertEqual(self.run_cmd(["--ack", "123"]), (0, "no alerts waiting\n", ""))
        self.assertEqual(self.run_cmd(["--stop"]), (1, "", "jarvis: watch --stop stops a watcher that watch --start began on headless; on fakeh, close the watcher's terminal\n"))
        self.ctx.host = ""
        rc, out, err = self.run_cmd(["--once"])
        self.assertEqual((rc, err), (1, "jarvis: no host: run Jarvis in a Superset terminal, an Ultron session, a Rex tab or inside tmux, "
                                        "or set JARVIS_HOST in handoffs/jarvis.conf\n"))
        self.ctx.host = "fakeh"
        self.patterns_answer()
        self.handoff()
        self.assertEqual(self.run_cmd(["--once"])[0], 0)
        self.assertEqual(len(self.br.sends("jt")), 1)

    def test_start_terminal_host(self):
        rc, out, err = self.run_cmd(["--start"])
        self.assertEqual((rc, out), (0, "started jarvis watch in its own terminal on fakeh\n"))
        self.assertIn(("host", "run", "jarvis-watch", "handoffs/bin/jarvis watch"), self.br.calls)
        write(os.path.join(self.state, "watch.pid"), watch.watch_pid_line() + "\n")
        self.assertEqual(self.run_cmd(["--start"]), (0, "jarvis watch is already running (pid %d)\n" % os.getpid(), ""))
        self.br.answers["host run"] = (1, "", "no such window\n")
        os.unlink(os.path.join(self.state, "watch.pid"))
        self.assertEqual(self.run_cmd(["--start"]), (1, "", "no such window\n"))

    def headless_hl(self, ctx, sub, *flags):
        self.hl_calls.append((sub,) + flags)
        if sub == "job-start":
            write(os.path.join(self.state, "watch.pid"), "4242 Sat_Dec__6_10:00:00_2026\n")  # the loop says it's up
            return 0, {"job": "jb-1", "pid": 4242, "start": "Sat_Dec__6_10:00:00_2026", "uid": 501, "generation": "g1", "log": "/l", "x": 1}
        if sub == "job-stop":
            return self.stop_answer
        return 1, None

    def test_headless_start_stop(self):
        self.ctx.host = "headless"
        self.hl_calls = []
        self.stop_answer = (0, {"ok": True})
        with unittest.mock.patch.object(runs, "hl", self.headless_hl):
            self.assertEqual(self.run_cmd(["--stop"]), (0, "no background watcher recorded here\n", ""))
            rc, out, err = self.run_cmd(["--start"])
            self.assertEqual((rc, out, err), (0, "started jarvis watch in the background on headless (job jb-1, pid 4242); stop it: jarvis watch --stop\n", ""))
            self.assertEqual(self.hl_calls[0], ("job-start", "--name=jarvis-watch", "--command=handoffs/bin/jarvis watch"))
            with open(os.path.join(self.state, "watch.owner.json")) as fh:
                text = fh.read()
            self.assertEqual(json.loads(text), {"job": "jb-1", "pid": 4242, "start": "Sat_Dec__6_10:00:00_2026", "uid": 501,
                                                "generation": "g1", "log": "/l", "root": self.ctx.rootp})
            self.assertTrue(text.startswith('{\n  "job": "jb-1",\n') and text.endswith("}\n"), "jq's layout")
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.state, "watch.owner.json")).st_mode), 0o600)
            self.assertFalse(os.path.exists(os.path.join(self.state, "watch.start.lock")))
            os.mkdir(os.path.join(self.state, "watch.start.lock"))
            self.assertEqual(self.run_cmd(["--start"])[2], "jarvis: another jarvis watch --start is starting the watcher\n")
            self.age(os.path.join(self.state, "watch.start.lock"), 2)
            self.assertEqual(self.run_cmd(["--start"])[0], 0, "a start lock 60 s old is stale")
            self.stop_answer = (1, {"message": "no such job"})
            self.assertEqual(self.run_cmd(["--stop"]), (1, "", "jarvis: watcher job jb-1: no such job\n"))
            self.stop_answer = (0, {})
            self.assertEqual(self.run_cmd(["--stop"]), (0, "stopped jarvis watch (job jb-1)\n", ""))
            self.assertEqual(self.hl_calls[-1], ("job-stop", "--job=jb-1", "--grace=0", "--reap=1"))
            self.assertFalse(os.path.exists(os.path.join(self.state, "watch.owner.json")) or os.path.exists(os.path.join(self.state, "watch.pid")))
            self.assertEqual(self.audit()[-1], "T watch-stop run=- brief=- job=jb-1 result=stopped")
            p = self.spawn("sleep", "30")
            write(os.path.join(self.state, "watch.owner.json"), json.dumps({"job": "jb-2", "pid": p.pid, "start": procs.lstart_of(p.pid)}))
            n = len(self.hl_calls)
            self.assertEqual(self.run_cmd(["--start"]), (0, "jarvis watch is already running (pid %d)\n" % p.pid, ""))
            rc, out, err = self.run_cmd(["--onec"])
            self.assertEqual((rc, out), (2, ""))
            self.assertIn("usage: jarvis watch [--once", err)
            self.assertEqual(len(self.hl_calls), n, "no second job")

    def test_headless_start_failure(self):
        self.ctx.host = "headless"
        self.hl_calls = []
        with unittest.mock.patch.object(runs, "hl", lambda ctx, sub, *f: (1, {"message": "helper missing"})):
            self.assertEqual(self.run_cmd(["--start"]), (1, "", "jarvis: couldn't start the watcher: helper missing\n"))
        self.assertFalse(os.path.exists(os.path.join(self.state, "watch.start.lock")))

    def test_loop_start(self):
        self.patterns_answer()
        self.handoff(mtime=self.now - 10)
        write(os.path.join(self.root, "handoffs/NOTES.md"), "x\n")
        ticks = []
        with unittest.mock.patch.object(watch, "watch_tick", lambda *a: ticks.append(a)):
            rc, out, err = self.run_cmd([], sleep=lambda s: ticks.append(s), ticks=2)
        self.assertEqual(rc, 0)
        self.assertEqual(out, "jarvis watch: every 60s (handoffs, limits, prompts, workers frozen 15+ min); wakes Jarvis at once; "
                              "clears Jarvis first after 55 min idle. Ctrl-C to stop.\n")
        self.assertEqual([x for x in ticks if not isinstance(x, tuple)], [60.0, 60.0])
        self.assertEqual(len([x for x in ticks if isinstance(x, tuple)]), 2)
        with open(os.path.join(self.state, "watch.pid")) as fh:
            self.assertEqual(fh.read(), watch.watch_pid_line() + "\n")
        self.assertEqual(self.seen(), ["handoffs/2026-12-06-1000-w.md %d done" % (self.now - 10)], "the first pass only learns")
        self.config(JARVIS_BATCH_SEC="90")
        with unittest.mock.patch.object(watch, "watch_tick", lambda *a: None):
            rc, out, err = self.run_cmd([], sleep=lambda s: None, ticks=0)
        self.assertIn("; batches events for 90s, then wakes Jarvis once; ", out)
        self.assertEqual(len(self.seen()), 1, "watch.pid names this very process: a re-exec, no second seed")

    def test_loop_already_running(self):
        self.patterns_answer()
        p = self.spawn("sleep", "30")
        write(os.path.join(self.state, "watch.pid"), "%d %s\n" % (p.pid, procs.lstart_of(p.pid)))
        self.assertEqual(self.run_cmd([], sleep=lambda s: None, ticks=0), (1, "", "jarvis: jarvis watch is already running (pid %d)\n" % p.pid))
        os.unlink(os.path.join(self.state, "watch.pid"))
        write(os.path.join(self.state, "watch.owner.json"), json.dumps({"job": "j", "pid": p.pid, "start": procs.lstart_of(p.pid)}))
        self.assertEqual(self.run_cmd([], sleep=lambda s: None, ticks=0)[0], 1, "a live headless job")
        self.config(JARVIS_HEADLESS_JOB="j")
        self.assertEqual(self.run_cmd([], sleep=lambda s: None, ticks=0)[0], 0, "that job's own loop, before its watch.pid")
        self.config(JARVIS_WATCH_SEC="soon")
        os.unlink(os.path.join(self.state, "watch.pid"))
        self.assertEqual(self.run_cmd([], ticks=0)[2], "jarvis: JARVIS_WATCH_SEC=soon: give a number of seconds\n")
        self.config(JARVIS_WATCH_SEC="0.5", JARVIS_STALL_MIN="x")
        self.assertEqual(self.run_cmd([], ticks=0)[2], "jarvis: JARVIS_STALL_MIN=x: give a whole number\n")

    def test_upgrade_reexec(self):
        self.patterns_answer()
        stamps = iter([{"a.py": 1}, {"a.py": 1}, {"a.py": 2}, {"a.py": 2}])
        execs = []

        class Exec(Exception):
            pass

        def fake_reexec(ctx):
            execs.append(ctx)
            raise Exec()

        ticks = []
        with unittest.mock.patch.object(watch, "pkg_stamps", lambda: next(stamps)), \
                unittest.mock.patch.object(watch, "settled_stamps", lambda s: s), \
                unittest.mock.patch.object(watch, "reexec", fake_reexec), \
                unittest.mock.patch.object(watch, "watch_tick", lambda *a: ticks.append(1)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(Exec):
                watch.cmd_watch(self.ctx, [], br=self.br, sleep=lambda s: None, ticks=5)
        self.assertEqual(ticks, [1], "one tick on the old files, then the re-exec instead of a tick")
        self.assertEqual(execs, [self.ctx])
        self.assertRegex(out.getvalue().splitlines()[-1], r"^[0-9:]{5} jarvis watch: the core's files changed \(an upgrade\): restarting the watcher on them$")
        stamps = iter([{"a.py": 1}, {"a.py": 2}, {"a.py": 2}])
        with unittest.mock.patch.object(watch, "pkg_stamps", lambda: next(stamps)), \
                unittest.mock.patch.object(watch, "settled_stamps", lambda s: None), \
                unittest.mock.patch.object(watch, "reexec", fake_reexec), \
                unittest.mock.patch.object(watch, "watch_tick", lambda *a: ticks.append(2)):
            self.run_cmd([], sleep=lambda s: None, ticks=1)
        self.assertEqual(ticks, [1, 2], "still mid-copy: tick on the code already loaded")

    def test_settled_and_reexec_argv(self):
        seq = iter([{"a": 2}, {"a": 3}, {"a": 3}])
        with unittest.mock.patch.object(watch.time, "sleep", lambda s: None):
            self.assertEqual(watch.settled_stamps({"a": 1}, stamp_fn=lambda: next(seq)), {"a": 3})
            self.assertIsNone(watch.settled_stamps({"a": 0}, tries=3, stamp_fn=iter([{"a": 1}, {"a": 2}, {"a": 3}]).__next__))
        got = []
        env = {"PATH": "/bin", "JARVIS_CORE_DEPTH": "1", "JARVIS_CORE_ENVKEYS": "JARVIS_HEADLESS_JOB", "JARVIS_HEADLESS_JOB": "j", "JARVIS_STALL_MIN": "15"}
        with unittest.mock.patch.object(os, "execve", lambda *a: got.append(a)), unittest.mock.patch.dict(os.environ, env, clear=True):
            watch.reexec(self.ctx)
        self.assertEqual(got, [(self.ctx.bash, [self.ctx.bash, self.ctx.runner, "watch"], {"PATH": "/bin", "JARVIS_HEADLESS_JOB": "j"})],
                         "core_exec refuses JARVIS_CORE_DEPTH; settings bash resolves again")

    def test_tick_errors(self):
        self.patterns_answer()

        def boom(*a):
            raise RuntimeError("boom\nsecond line")

        with unittest.mock.patch.object(watch, "watch_tick", boom):
            rc, out, err = self.run_cmd([], sleep=lambda s: None, ticks=2)
        self.assertEqual(rc, 0, "the loop went on")
        self.assertEqual(err.count("jarvis: internal error in a watch tick: RuntimeError: boom (details: handoffs/.jarvis/core-errors.log); the watcher goes on\n"), 2)
        with open(os.path.join(self.state, "core-errors.log")) as fh:
            self.assertIn("RuntimeError: boom", fh.read())
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.state, "core-errors.log")).st_mode), 0o600)

        def die(*a):
            raise Die("the bridge failed (exit 1): no")

        with unittest.mock.patch.object(watch, "watch_tick", die):
            self.assertEqual(self.run_cmd([], sleep=lambda s: None, ticks=1)[2], "jarvis: the bridge failed (exit 1): no\n")
        self.br.answers["watch-patterns"] = (0, "a\0b\0", "")
        os.unlink(os.path.join(self.state, "watch.pid"))
        self.assertEqual(self.run_cmd([], ticks=0)[2], "jarvis: the bridge's watch-patterns answer has 2 fields for 4\n")
        self.br.answers["watch-patterns"] = (0, "(\x00b\x0015\x000\x00", "")
        self.assertIn("lib/watch.sh's patterns don't compile", self.run_cmd([], ticks=0)[2])


class WatchBinTest(Temp):
    """jarvis watch through bin/jarvis, core_exec and the _bridge rows, in a throwaway repo with a fake host."""

    MULTI = BinJarvisTest.MULTI
    jarvis = BinJarvisTest.jarvis

    def setUp(self):
        BinJarvisTest.setUp(self)
        self.env["JARVIS_LOAD_WARN"] = "0"  # this machine's real load stays out of the tick

    def test_bridge_rows(self):
        p = self.jarvis("_bridge", "watch-patterns")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.decode().split("\0"), bash_patterns() + ["0", ""])
        with open(os.path.join(self.repo, "handoffs/bin/hosts/fakeh.sh"), "a") as fh:
            fh.write("fakeh_clear() { :; }\n")
        self.assertEqual(self.jarvis("_bridge", "watch-patterns").stdout.decode().split("\0")[3], "1")
        p = self.jarvis("_bridge", "budget-tick", "nosuch", "")
        self.assertEqual(p.returncode, 1, "budget-tick is gone: budget is the core's own")
        self.assertIn(b"_bridge: no budget-tick", p.stderr)

    def test_budget_through_bin(self):
        """jarvis budget → core_exec budget, and lib/budget.sh's wrappers → core_py budget-op."""
        p = self.jarvis("budget", "nosuch")
        self.assertEqual((p.returncode, p.stderr), (1, b"jarvis: no run nosuch in handoffs/.jarvis/runs\n"))
        st = os.path.join(self.repo, "handoffs/.jarvis")
        brief = "handoffs/briefs/b.md"
        write(os.path.join(self.repo, brief), "# b\nbudget: min=1 attempts=1\n")
        records.RecordStore(st).update("r1", [("run", "r1"), ("brief", brief), ("agent", "codex"), ("state", "running"),
                                              ("spawned", str(int(time.time())))])
        records.RecordStore(st, "budget").update("r1", [("work", "120")])
        p = self.jarvis("budget", "r1", "min=5")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.decode(), "run r1: limits min=5; its ask and pause are re-armed\n2m/5m working (0m since spawn)\n")
        p = self.jarvis("_core", "budget-op", "check", "r1")
        self.assertEqual(p.returncode, 1, "2m of 5m: not reached")
        p = self.jarvis("_core", "budget-op", "line", "r1")
        self.assertEqual(p.stdout.decode(), "2m/5m working (0m since spawn)\n")
        p = self.jarvis("_core", "budget-op", "gate", brief, "", "0")
        self.assertEqual(p.returncode, 1)
        self.assertIn(b"it has used its 1 attempts (r1)", p.stderr)
        self.assertEqual(self.jarvis("_core", "budget-op", "gate", brief, "", "1").returncode, 0)

    def conf(self, text):
        with open(os.path.join(self.repo, "handoffs/jarvis.conf"), "a") as fh:
            fh.write(text)

    def test_once_and_flags(self):
        self.conf("JARVIS_BATCH_SEC=0\n")
        env = self.env
        write(os.path.join(self.repo, "handoffs/2026-12-06-1000-x.md"), "# x\nstatus: done\nbrief: handoffs/briefs/x.md\n")
        p = self.jarvis("watch", "--once", env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout.decode(), r"^[0-9:]{5} events but no Jarvis session in handoffs/OPEN\.md: handoff handoffs/2026-12-06-1000-x\.md \(done\);\n$")
        p = self.jarvis("watch", "--ack", env=env)
        self.assertEqual((p.returncode, p.stderr.decode()), (1, "jarvis: usage: jarvis watch --ack <token> (jarvis status shows it beside the alerts)\n"))
        p = self.jarvis("watch", "--stop", env=env)
        self.assertIn("on fakeh, close the watcher's terminal", p.stderr.decode())

    def test_loop_pid_and_reexec(self):
        """The real loop: watch.pid is bin/jarvis's own PID (core_exec), and replacing a core file re-execs it in place."""
        self.conf("JARVIS_WATCH_SEC=0.2\nJARVIS_BATCH_SEC=0\n")
        env = self.env
        log = self.path("watch.out")
        with open(log, "wb") as fh:
            p = subprocess.Popen([BASH, "../handoffs/bin/jarvis", "watch"], cwd=os.path.join(self.repo, "sub"), env=env,
                                 stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT)
        self.procs.append(p)
        state = os.path.join(self.repo, "handoffs/.jarvis")
        pid_file = os.path.join(state, "watch.pid")

        def wait(cond, sec=20):
            end = time.time() + sec
            while time.time() < end:
                if cond():
                    return True
                time.sleep(0.05)
            return False

        def text():
            with open(log, encoding="utf-8", errors="replace") as fh:
                return fh.read()

        self.assertTrue(wait(lambda: os.path.isfile(pid_file) and "Ctrl-C to stop" in text()), text())
        with open(pid_file) as fh:
            first = fh.read()
        self.assertEqual(first, "%d %s\n" % (p.pid, procs.lstart_of(p.pid)))
        self.assertTrue(bash_fn('cd "$1"; STATE=handoffs/.jarvis; . "$L/runs.sh"; . "$L/watch.sh"; watch_running', self.repo, check=False).returncode == 0,
                        "status's bash watch_running sees the Python watcher")
        r = self.jarvis("watch", env=env)
        self.assertEqual((r.returncode, r.stderr.decode()), (1, "jarvis: jarvis watch is already running (pid %d)\n" % p.pid))
        write(os.path.join(self.repo, "handoffs/2026-12-06-1100-y.md"), "# y\nstatus: done\nbrief: handoffs/briefs/y.md\n")
        self.assertTrue(wait(lambda: "1100-y.md (done);" in text()), text())
        with open(os.path.join(self.repo, "handoffs/bin/lib/jarvis_core/watch.py"), "a") as fh:
            fh.write("\n# upgraded\n")
        self.assertTrue(wait(lambda: text().count("Ctrl-C to stop") == 2), text())
        self.assertIn("restarting the watcher on them", text())
        self.assertEqual(p.poll(), None, "the same process, still running")
        with open(pid_file) as fh:
            self.assertEqual(fh.read(), first, "the same PID and start time after the re-exec")
        write(os.path.join(self.repo, "handoffs/2026-12-06-1200-z.md"), "# z\nstatus: done\nbrief: handoffs/briefs/z.md\n")
        self.assertTrue(wait(lambda: "1200-z.md (done);" in text()), text())
        self.assertEqual(text().count("1100-y.md (done);"), 1, "the re-exec didn't re-seed or re-announce")
        p.terminate()
        self.assertEqual(p.wait(10), 143)


class ZZPycacheTest(unittest.TestCase):
    def test_no_pycache(self):
        found = [str(p) for p in (HERE.parent / "plugins").rglob("__pycache__")] + [str(p) for p in HERE.rglob("__pycache__")]
        self.assertEqual(found, [], "nothing above wrote bytecode")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # -I left it off
    import partest
    partest.main()
