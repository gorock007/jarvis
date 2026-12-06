"""Offline tests of handoffs/bin/lib/jarvis_core/ (the Python core): its formats against the
bash and perl code that writes the same files, its locks against perl's, its cksum against
cksum(1), and its launch through bin/jarvis (core_env, _core selfcheck, _bridge) in a
throwaway repo. No model, no network, no real host.

  python3 -I -B eval/core_py_test.py -v

CORE_TEST_BASH picks the bash that runs bin/jarvis and the bash functions (default: bash on
PATH); selftest passes its own, so stock 3.2 is covered too. Every process a test starts is
stopped by PID in tearDown.
"""
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
TPL = HERE.parent / "plugins/jarvis/skills/setup/templates"
LIB = TPL / "handoffs/bin/lib"
MAIN = LIB / "jarvis_core/__main__.py"
sys.dont_write_bytecode = True
sys.path.insert(0, str(LIB))

from jarvis_core import Die, bridge, cksum, context, fsutil, gitio, handoff, locks, logs, merge, models, openmd, records, textio  # noqa: E402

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

    def test_rewrite_in_place_keeps_inode_and_mode(self):
        f = self.path("OPEN.md")
        with open(f, "w") as fh:
            fh.write("old\n")
        os.chmod(f, 0o644)
        ino = os.stat(f).st_ino
        fsutil.rewrite_in_place(f, "new — text\n")
        st = os.stat(f)
        self.assertEqual((st.st_ino, stat.S_IMODE(st.st_mode)), (ino, 0o644))
        with open(f, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "new — text\n")
        self.assertEqual(os.listdir(self.tmp), ["OPEN.md"])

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
        self.assertEqual(r.get("../x", "state"), "")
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
        self.assertEqual(tm.suggest("codex", "gpt-6-sol"), "workhorse")
        self.assertEqual(tm.suggest("codex", "gpt-6-sol-high"), "")  # another effort
        self.assertEqual(tm.suggest("agy", "gemini-5-neon-high"), "workhorse")
        self.assertEqual(tm.suggest("agy", "gemini-5-neon-low"), "")
        self.assertEqual(tm.suggest("opencode", "opencode/tidepool-free"), "free")
        for f in ("claude-fable-6", "CLAUDE-FABLE-5-1", "anthropic/claude-Fable-7", "opencode/fable"):
            self.assertEqual(tm.suggest("claude", f), "gated", f)
            self.assertEqual(tm.note("claude", f, "new"), "gated: jarvis fable allow")
        self.assertEqual(tm.note("codex", "gpt-6-sol", "new"), "new — suggest tier workhorse?")
        self.assertEqual(tm.note("codex", "gpt-6-sol", "seen"), "unmapped")
        self.assertEqual(tm.note("agy", "gemini-5-neon-low", "new"), "new — suggest ignore? (no mapped family)")
        self.assertEqual(tm.note("codex", "gpt-5.6-sol", "new"), "workhorse")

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
        ino = os.stat(self.conf).st_ino
        rc, out, err = self.jarvis("models", "accept", "agy", "gemini-5-neon-high", "--tier=top,light")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "JARVIS_TIER_top_agy=gemini-5-neon-high in handoffs/jarvis.conf\n"
                              "JARVIS_TIER_light_agy=gemini-5-neon-high in handoffs/jarvis.conf (was mine)\n")
        self.assertEqual(err, "note: agy gemini-5-neon-high isn't in the last listing (jarvis models); mapping it anyway\n"
                              "note: handoffs/jarvis.local.conf sets JARVIS_TIER_light_agy too, and wins for whoever uses it\n")
        self.assertEqual(self.read_conf(), "JARVIS_MAX_CLAUDE=3\nJARVIS_TIER_top_agy=gemini-5-neon-high\n"
                                           "JARVIS_TIER_light_agy=gemini-5-neon-high\n")
        self.assertEqual(os.stat(self.conf).st_ino, ino, "jarvis.conf is rewritten in place")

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
        self.assertFalse(gitio.commit(r, "m", []))
        self.assertEqual(git(r, "status", "--porcelain"), " M keep.txt\n?? bystander.txt\n", "nothing staged")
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
        ino = os.stat(f).st_ino
        self.assertTrue(openmd.drop(f, "handoffs/briefs/a.md"))
        self.assertTrue(openmd.drop(f, "a.md"))
        bash_fn('OPEN=$1; open_drop handoffs/briefs/a.md && open_drop a.md', g)
        with open(f, "rb") as a, open(g, "rb") as b:
            self.assertEqual(a.read(), b.read())
        with open(f, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "# Open\n\n## Running workers\n- now · codex/y high · term t2 · handoffs/briefs/b.md · b\n"
                             "## To-do\n  - handoffs/briefs/a.md (an indented item stays)\nprose naming handoffs/briefs/a.md stays\n")
        st = os.stat(f)
        self.assertEqual((st.st_ino, stat.S_IMODE(st.st_mode)), (ino, 0o640))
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


class ZZPycacheTest(unittest.TestCase):
    def test_no_pycache(self):
        found = [str(p) for p in (HERE.parent / "plugins").rglob("__pycache__")] + [str(p) for p in HERE.rglob("__pycache__")]
        self.assertEqual(found, [], "nothing above wrote bytecode")


if __name__ == "__main__":
    unittest.main()
