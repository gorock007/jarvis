"""Offline tests of the machine checks (lib/jarvis_core/machine.py): the load warning in jarvis
status and the watcher, its selftest roots and their workers, and leftover `tmux -L
jarvis-selftest-*` servers (jarvis leftovers --selftest-tmux). ps, tmux and lsof are fakes
written into each test's temp dir and put first on PATH; the load and core count are injected.
No real tmux server is started, listed or stopped, and no real process is signalled.

  python3 -I -B eval/machine_test.py -v
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

HERE = Path(__file__).resolve().parent
TPL = HERE.parent / "plugins/jarvis/skills/setup/templates"
LIB = TPL / "handoffs/bin/lib"
sys.dont_write_bytecode = True
sys.path.insert(0, str(LIB))

from jarvis_core import context, machine  # noqa: E402

BASH = os.environ.get("CORE_TEST_BASH") or shutil.which("bash")
REAL_PS = shutil.which("ps") or "/bin/ps"
PS_ARGS = "-axww -o pid=,ppid=,uid=,stat=,etime=,lstart=,command="
UID = os.getuid()
START = "Wed Dec  9 18:10:27 2026"
RUN = "01a259b1-a056-7a77-8670-708736099820"
SID = "91780c8d-5e8d-4935-ad71-3dcd6ec6572c"
BRIEF = "handoffs/briefs/2026-12-09-1710-hot.md"
# far above any real PID (Linux's pid_max is 4194304), so /proc never answers for one
P = 9000000


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def ps_line(pid, ppid, etime, cmd, uid=UID, stat="S"):
    return "%d %d %d %s %s %s %s" % (pid, ppid, uid, stat, etime, START, cmd)


def make_ctx(root, **config):
    return context.Context(root, os.path.realpath(root), "handoffs/OPEN.md", "fakeh", "lead", "", os.path.join(root, "jh"),
                           os.path.join(root, "cc"), BASH, os.path.join(root, "handoffs/bin/jarvis"), root, str(LIB), [],
                           context.Config(config))


class Fakes:
    """ps (the one machine call answered from ps.out, anything else the real ps), tmux (each
    socket's answer from tmux.d/<sock>.out, exit status from <sock>.rc; no file = no server) and
    lsof (lsof.out), every call logged to calls.log."""

    def __init__(self, d):
        self.dir = d
        os.makedirs(os.path.join(d, "tmux.d"))
        log = os.path.join(d, "calls.log")
        write(os.path.join(d, "ps"), '#!/bin/sh\nif [ "$*" = "%s" ]; then echo "ps $*" >> %s; cat %s/ps.out 2>/dev/null; exit 0; fi\n'
              'exec %s "$@"\n' % (PS_ARGS, log, d, REAL_PS))
        write(os.path.join(d, "tmux"), '#!/bin/sh\necho "tmux $*" >> %s\n[ "$1" = -L ] || exit 2\n'
              'case "$3" in kill-server) exit 0 ;; esac\n'
              'f=%s/tmux.d/$2; [ -f "$f.out" ] || exit 1\ncat "$f.out"; [ -f "$f.rc" ] && exit "$(cat "$f.rc")"; exit 0\n'
              % (log, d))
        write(os.path.join(d, "lsof"), '#!/bin/sh\necho "lsof $*" >> %s\ncat %s/lsof.out 2>/dev/null\n' % (log, d))
        for n in ("ps", "tmux", "lsof"):
            os.chmod(os.path.join(d, n), 0o755)

    def ps(self, *lines):
        write(os.path.join(self.dir, "ps.out"), "".join(l + "\n" for l in lines))

    def tmux(self, sock, out):
        write(os.path.join(self.dir, "tmux.d", sock + ".out"), out)
        write(os.path.join(self.dir, "tmux.d", sock + ".rc"), "0")

    def lsof(self, cwds):
        write(os.path.join(self.dir, "lsof.out"), "".join("p%d\nfcwd\nn%s\n" % (p, c) for p, c in cwds.items()))

    def calls(self):
        try:
            with open(os.path.join(self.dir, "calls.log")) as fh:
                return fh.read().splitlines()
        except FileNotFoundError:
            return []


class Temp(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="machine-test."))
        self.root = os.path.join(self.tmp, "repo")
        self.state = os.path.join(self.root, "handoffs/.jarvis")
        os.makedirs(self.state)
        for s in ("selftest.sh", "machine_test.py", "selftest-leads.sh"):
            write(os.path.join(self.root, "eval", s), "")
        self.other = os.path.join(self.tmp, "other")
        write(os.path.join(self.other, "eval/selftest.sh"), "")
        self.fake = Fakes(os.path.join(self.tmp, "bin"))
        env = dict(os.environ, PATH=self.fake.dir + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin"),
                   HOME=os.path.join(self.tmp, "home"))
        self.env = unittest.mock.patch.dict(os.environ, env, clear=True)
        self.env.start()
        machine._last_tmux_scan[0] = 0.0

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ctx(self, **config):
        return make_ctx(self.root, **dict({"JARVIS_LOAD_WARN": "1.0"}, **config))


# ---------------------------------------------------------------- parsing

class ParseTest(unittest.TestCase):
    def test_etime_and_dur(self):
        self.assertEqual(machine.etime_sec("00:07"), 7)
        self.assertEqual(machine.etime_sec("04:48"), 288)
        self.assertEqual(machine.etime_sec("01:02:03"), 3723)
        self.assertEqual(machine.etime_sec("03-21:17:11"), ((3 * 24 + 21) * 60 + 17) * 60 + 11)
        self.assertIsNone(machine.etime_sec("junk"))

    def test_selftest_script(self):
        yes = {"/bin/bash eval/selftest.sh": "eval/selftest.sh",
               "/opt/homebrew/bin/bash -x /r/eval/selftest-leads.sh": "/r/eval/selftest-leads.sh",
               "python3 -I -B eval/machine_test.py -v": "eval/machine_test.py",
               "/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python -I -B /r/eval/core_py_test.py":
                   "/r/eval/core_py_test.py",
               "eval/captest.sh": "eval/captest.sh",
               "/r/eval/selftest.sh --filter core": "/r/eval/selftest.sh"}
        for cmd, want in yes.items():
            self.assertEqual(machine.selftest_script(cmd), want, cmd)
        for cmd in ("perl -MFcntl=:DEFAULT,:flock -e x /bin/bash eval/selftest.sh",
                    "perl /r/handoffs/bin/jarvis-lock.pl run selftest host 1 /r 3600 0 /bin/bash eval/selftest.sh",
                    "vim eval/selftest.sh", "/bin/bash eval/hook-payloads/x.sh",
                    "tee /tmp/x/eval/selftest.sh", "/bin/bash eval/run.sh", ""):
            self.assertEqual(machine.selftest_script(cmd), "", cmd)

    def test_tmux_socket(self):
        self.assertEqual(machine.tmux_socket("tmux -L jarvis-selftest-123 new-session -d -c /x"), "jarvis-selftest-123")
        self.assertEqual(machine.tmux_socket("/opt/homebrew/bin/tmux -Ljarvis-selftest-9 ls"), "jarvis-selftest-9")
        self.assertEqual(machine.tmux_socket("tmux: server (/tmp/tmux-501/jarvis-selftest-77)"), "jarvis-selftest-77")
        for cmd in ("tmux -L default new -d", "tmux new -d -L jarvis-selftest-1", "tmux -S /tmp/jarvis-selftest-1",
                    "vim tmux -L jarvis-selftest-1", "tmux -L jarvis-selftest-1;rm"):
            self.assertEqual(machine.tmux_socket(cmd), "", cmd)


# ---------------------------------------------------------------- load

class LoadTest(Temp):
    def test_threshold_and_off(self):
        c = self.ctx()
        self.assertIsNone(machine.load_over(c, 11.0, 11), "at the threshold is not over it")
        self.assertEqual(machine.load_over(c, 11.5, 11), (11.5, 11, 11.0))
        self.assertIsNone(machine.load_over(self.ctx(JARVIS_LOAD_WARN="1.5"), 16.0, 11))
        self.assertEqual(machine.load_over(self.ctx(JARVIS_LOAD_WARN="0.5"), 6.0, 11), (6.0, 11, 5.5))
        self.assertIsNone(machine.load_over(self.ctx(JARVIS_LOAD_WARN="0"), 99.0, 1), "0 = off")
        self.assertEqual(machine.load_over(make_ctx(self.root), 2.0, 1), (2.0, 1, 1.0), "an old snapshot: the default")
        for bad in ("x", "-1", "nan", "inf"):
            with self.assertRaises(ValueError):
                machine.load_over(self.ctx(JARVIS_LOAD_WARN=bad), 1.0, 1)

    def test_status_quiet_under_threshold(self):
        self.fake.ps(ps_line(P + 1, 1, "01:00", "/bin/bash eval/selftest.sh"))
        self.assertEqual(machine.status_lines(self.ctx(), 3.0, 11), [])
        self.assertEqual(machine.status_lines(self.ctx(JARVIS_LOAD_WARN="0"), 50.0, 11), [])
        self.assertEqual(machine.status_lines(self.ctx(JARVIS_LOAD_WARN="hot"), 50.0, 11),
                         ["JARVIS_LOAD_WARN=hot: give a number, 0 = no load warning"])

    def test_roots_of_this_checkout(self):
        self.fake.ps(
            ps_line(P + 1, 1, "10:00", "perl -MFcntl=:DEFAULT,:flock -e x /bin/bash eval/selftest.sh"),
            ps_line(P + 2, P + 1, "09:59", "/bin/bash eval/selftest.sh"),                      # the root (relative: lsof)
            ps_line(P + 3, P + 2, "05:00", "/bin/bash %s/eval/selftest-leads.sh" % self.root),  # a child suite: not a root
            ps_line(P + 4, P + 3, "04:00", "python3 -I -B %s/eval/machine_test.py" % self.root),
            ps_line(P + 5, 1, "02:00", "/bin/bash %s/eval/selftest.sh" % self.other),           # another checkout's
            ps_line(P + 6, 1, "01:00", "/bin/bash eval/selftest.sh"),                          # cwd elsewhere
            ps_line(P + 7, 1, "03:00", "/bin/bash eval/selftest.sh"),                          # cwd unknown
            ps_line(P + 8, 1, "1-02:00:00", "python3 -I -B %s/eval/machine_test.py" % self.root, uid=UID + 1),  # not ours
            ps_line(P + 9, 1, "00:30", "/bin/bash eval/selftest.sh", stat="Z"))                # a zombie
        self.fake.lsof({P + 2: self.root, P + 6: self.other, P + 9: self.root})
        lines = machine.status_lines(self.ctx(), 32.0, 11)
        self.assertEqual(lines, ["machine load 32.0 (5-min average) on 11 cores, over 11.0 (JARVIS_LOAD_WARN=1.0)"
                                 " · selftests here: pid %d eval/selftest.sh up 9m" % (P + 2)])
        calls = self.fake.calls()
        self.assertEqual([c.split()[0] for c in calls], ["ps", "lsof"], "one ps, one lsof, no tmux")
        self.assertIn("-p %d,%d,%d" % (P + 2, P + 6, P + 7), calls[1], "only the relative roots are looked up")

    def test_no_selftest_running(self):
        self.fake.ps(ps_line(P + 1, 1, "10:00", "/bin/zsh"))
        self.assertEqual(machine.status_lines(self.ctx(JARVIS_LOAD_WARN="0.5"), 6.25, 11),
                         ["machine load 6.2 (5-min average) on 11 cores, over 5.5 (JARVIS_LOAD_WARN=0.5)"
                          " · no selftest of this checkout running"])
        self.assertNotIn("lsof", " ".join(self.fake.calls()))

    def run_record(self, run, brief=BRIEF, **kv):
        write(os.path.join(self.state, "runs", run), "run: %s\nbrief: %s\nagent: claude\nspawned: 1796801142\nstate: running\n"
              % (run, brief) + "".join("%s: %s\n" % kv_ for kv_ in kv.items()))
        write(os.path.join(self.root, brief), "# hot\n")

    def test_worker_named_by_its_claude_ancestor(self):
        self.run_record(RUN)
        write(os.path.join(self.state, "sessions", RUN), SID + "\n")  # the prompt hook saw it in the run's terminal
        write(os.path.join(self.root, "cc/sessions/%d.json" % (P + 1)),
              json.dumps({"pid": P + 1, "sessionId": SID, "cwd": self.root, "procStart": START}))
        self.fake.ps(
            ps_line(P + 1, 1, "2:00:00", "claude --model claude-opus-5-5 You are a Jarvis worker."),
            ps_line(P + 2, P + 1, "00:10", "/bin/zsh -c source snapshot.sh && eval x"),
            ps_line(P + 3, P + 2, "08:00", "/bin/bash %s/eval/selftest.sh" % self.root))
        line = machine.status_lines(self.ctx(), 20.0, 11)[0]
        self.assertTrue(line.endswith("pid %d eval/selftest.sh up 8m by worker 2026-12-09-1710-hot (run 01a259b1)" % (P + 3)), line)

    def test_claude_record_must_match_start(self):
        self.run_record(RUN)
        write(os.path.join(self.state, "sessions", RUN), SID + "\n")
        write(os.path.join(self.root, "cc/sessions/%d.json" % (P + 1)),
              json.dumps({"pid": P + 1, "sessionId": SID, "cwd": self.root, "procStart": "Tue Dec  8 01:00:00 2026"}))
        self.fake.ps(ps_line(P + 1, 1, "2:00:00", "claude"), ps_line(P + 3, P + 1, "08:00", "/bin/bash %s/eval/selftest.sh" % self.root))
        line = machine.status_lines(self.ctx(), 20.0, 11)[0]
        self.assertTrue(line.endswith("eval/selftest.sh up 8m"), "a reused PID names nobody: " + line)

    def test_jarvis_session_is_not_a_worker(self):
        write(os.path.join(self.root, "cc/sessions/%d.json" % (P + 1)),
              json.dumps({"pid": P + 1, "sessionId": SID, "cwd": self.root, "procStart": START}))
        self.fake.ps(ps_line(P + 1, 1, "2:00:00", "claude"), ps_line(P + 3, P + 1, "08:00", "/bin/bash %s/eval/selftest.sh" % self.root))
        line = machine.status_lines(self.ctx(), 20.0, 11)[0]
        self.assertTrue(line.endswith("up 8m by not a worker's (session 91780c8d)"), line)

    def test_worker_named_by_headless_supervisor_and_scratch(self):
        hl = "hl-0123456789abcdef"
        self.run_record(hl, host="headless")
        self.fake.ps(
            ps_line(P + 1, 1, "1:00:00", "python3 -I -B %s/handoffs/bin/jarvis-headless.py supervise --root %s --run %s --invocation 1"
                    % (self.root, self.root, hl)),
            ps_line(P + 2, P + 1, "50:00", "claude -p x"),
            ps_line(P + 3, P + 2, "01:00", "python3 -I -B %s/eval/machine_test.py" % self.root))
        line = machine.status_lines(self.ctx(), 20.0, 11)[0]
        self.assertTrue(line.endswith("by worker 2026-12-09-1710-hot (run hl-01234)"), line)
        # an orphaned Bash-tool command: its scratch folder on an ancestor's command line
        run2 = "01a2487b-7caa-7714-bd0e-0016dcbfadd2"
        sid2 = "18641df6-c2fb-494d-9ed9-6b4000000000"
        self.run_record(run2, brief="handoffs/briefs/2026-12-09-1800-other.md")
        write(os.path.join(self.state, "sessions", run2), sid2 + "\n")
        proj = "".join(c if c.isalnum() else "-" for c in self.root)
        self.fake.ps(
            ps_line(P + 4, 1, "30:00", "/bin/zsh -c cd x && pwd -P >| /private/tmp/claude-%d/%s/%s/cwd-1" % (UID, proj, sid2)),
            ps_line(P + 5, P + 4, "20:00", "/bin/bash %s/eval/selftest.sh" % self.root))
        line = machine.status_lines(self.ctx(), 20.0, 11)[0]
        self.assertTrue(line.endswith("by worker 2026-12-09-1800-other (run 01a2487b)"), line)


# ---------------------------------------------------------------- the watcher

class WatchTest(Temp):
    def seen(self):
        s = set()
        return s, s.__contains__

    def test_load_once_per_episode(self):
        s, has = self.seen()
        self.fake.ps(ps_line(P + 1, 1, "10:00", "/bin/zsh"))
        c = self.ctx()
        ev = machine.watch_events(c, has, 20.0, 11, now=1000)
        self.assertEqual([(k.split(":")[0], kind) for k, kind, _ in ev], [("machine-load", "load")])
        self.assertIn("machine load 20.0", ev[0][2])
        self.assertNotIn(";", ev[0][2])
        s.add(ev[0][0])
        n = len(self.fake.calls())
        self.assertEqual(machine.watch_events(c, has, 25.0, 11, now=1060), [], "the same episode: no event")
        self.assertEqual(len(self.fake.calls()), n, "and no ps: the key was seen and the tmux scan isn't due")
        self.assertTrue(os.path.isfile(os.path.join(self.state, "machine-load")))
        self.assertEqual(machine.watch_events(c, has, 5.0, 11, now=1120), [])
        self.assertFalse(os.path.exists(os.path.join(self.state, "machine-load")), "back under: re-armed")
        ev2 = machine.watch_events(c, has, 20.0, 11, now=1180)
        self.assertEqual(len(ev2), 1)
        self.assertNotEqual(ev2[0][0], ev[0][0], "a new episode, a new key")
        self.assertEqual(machine.watch_events(self.ctx(JARVIS_LOAD_WARN="0"), has, 99.0, 11, now=1240), [])
        self.assertEqual(machine.watch_events(self.ctx(JARVIS_LOAD_WARN="bad"), has, 99.0, 11, now=1300), [])

    def test_load_that_is_not_ours(self):
        s, has = self.seen()
        self.fake.ps(ps_line(P + 1, 1, "10:00", "/bin/zsh"))
        self.assertEqual(machine.watch_events(self.ctx(), has, 20.0, 11, now=1000, ours=False), [], "no worker, no selftest here")
        self.assertEqual([k for _, k, _ in machine.watch_events(self.ctx(), has, 20.0, 11, now=1060)], ["load"],
                         "a worker started in the same episode")
        self.fake.ps(ps_line(P + 1, 1, "10:00", "bash %s/eval/selftest.sh" % self.root))
        self.assertEqual([k for _, k, _ in machine.watch_events(self.ctx(), has, 20.0, 11, now=1120, ours=False)], ["load"],
                         "a selftest of this checkout")

    def test_tmux_once_per_set(self):
        s, has = self.seen()
        old = [ps_line(P + 1, 1, "1-00:00:00", "tmux -L jarvis-selftest-111 new-session -d"),
               ps_line(P + 2, 1, "02:00:00", "tmux -L jarvis-selftest-222 new-session -d")]
        self.fake.ps(*old, ps_line(P + 3, 1, "10:00", "tmux -L jarvis-selftest-333 new-session -d"))
        ev = machine.watch_events(self.ctx(), has, 1.0, 11, now=10000)
        self.assertEqual(len(ev), 1)
        k, kind, text = ev[0]
        self.assertEqual(kind, "tmux")
        self.assertEqual(text, "2 selftest tmux servers up over 60 min: jarvis-selftest-111 (pid %d, up 1d00h), "
                               "jarvis-selftest-222 (pid %d, up 2h00m) · stop: handoffs/bin/jarvis leftovers --selftest-tmux --stop"
                         % (P + 1, P + 2))
        s.add(k)
        self.assertEqual(machine.watch_events(self.ctx(), has, 1.0, 11, now=10000 + machine.TMUX_SCAN_SEC), [], "the same set")
        n = len(self.fake.calls())
        self.assertEqual(machine.watch_events(self.ctx(), has, 1.0, 11, now=10060 + machine.TMUX_SCAN_SEC), [])
        self.assertEqual(len(self.fake.calls()), n, "between scans: no ps")
        self.fake.ps(old[0])
        ev = machine.watch_events(self.ctx(), has, 1.0, 11, now=10000 + 2 * machine.TMUX_SCAN_SEC)
        self.assertEqual(len(ev), 1, "a different set wakes again")
        self.assertTrue(ev[0][2].startswith("1 selftest tmux server up over 60 min: jarvis-selftest-111"))
        self.assertNotIn("tmux -L", " ".join(c for c in self.fake.calls() if c.startswith("tmux")), "the watcher never runs tmux")


# ---------------------------------------------------------------- leftovers --selftest-tmux

class TmuxTest(Temp):
    def setUp(self):
        Temp.setUp(self)
        self.fake.ps(
            ps_line(P + 1, 1, "3-01:00:00", "tmux -L jarvis-selftest-1 new-session -d -c /x -x 160 -y 40"),  # idle: stopped
            ps_line(P + 2, 1, "2-00:00:00", "tmux -L jarvis-selftest-2 new-session -d"),                      # a client
            ps_line(P + 3, 1, "1-00:00:00", "tmux -L jarvis-selftest-3 new-session -d"),                      # vim in a pane
            ps_line(P + 4, 1, "59:00", "tmux -L jarvis-selftest-4 new-session -d"),                           # too young
            ps_line(P + 5, 1, "1-00:00:00", "tmux -L jarvis-selftest-5 new-session -d"),                      # no answer
            ps_line(P + 6, 1, "5-00:00:00", "tmux -L default new-session -d"),                                # not ours to touch
            ps_line(P + 7, 1, "5-00:00:00", "tmux -L jarvis-selftest-7 new-session -d", uid=UID + 1),         # another user's
            ps_line(P + 8, 1, "1-00:00:00", "tmux -L jarvis-selftest-1 attach"))                              # a client process, younger
        self.fake.tmux("jarvis-selftest-1", "pane zsh\npane -bash\npane fish\n")
        self.fake.tmux("jarvis-selftest-2", "client /dev/ttys004\npane zsh\n")
        self.fake.tmux("jarvis-selftest-3", "pane zsh\npane vim\n")
        self.fake.tmux("jarvis-selftest-4", "pane zsh\n")

    def run_cmd(self, *args):
        out = []
        with unittest.mock.patch("builtins.print", lambda *a: out.append(" ".join(str(x) for x in a))):
            self.assertEqual(machine.cmd_machine(self.ctx(), list(args)), 0)
        return out

    def test_list(self):
        out = self.run_cmd("tmux")
        self.assertEqual(out, [
            "selftest tmux servers (jarvis-selftest-*):",
            "  jarvis-selftest-1 · pid %d · up 3d01h · idle: no clients, only shells" % (P + 1),
            "  jarvis-selftest-2 · pid %d · up 2d00h · left alone: 1 client attached" % (P + 2),
            "  jarvis-selftest-3 · pid %d · up 1d00h · left alone: a pane runs vim" % (P + 3),
            "  jarvis-selftest-4 · pid %d · up 59m · left alone: younger than 60 min" % (P + 4),
            "  jarvis-selftest-5 · pid %d · up 1d00h · left alone: tmux can't reach it (exit 1)" % (P + 5),
            "  to stop the idle one: handoffs/bin/jarvis leftovers --selftest-tmux --stop"])
        self.assertFalse([c for c in self.fake.calls() if "kill-server" in c])

    def test_stop_only_the_idle_one(self):
        out = self.run_cmd("tmux", "--stop")
        self.assertIn("  jarvis-selftest-1 · pid %d · up 3d01h · stopped (tmux -L jarvis-selftest-1 kill-server)" % (P + 1), out)
        tmux = [c for c in self.fake.calls() if c.startswith("tmux ")]
        self.assertEqual([c for c in tmux if "kill-server" in c], ["tmux -L jarvis-selftest-1 kill-server"])
        socks = [c.split()[2] for c in tmux if "list-clients" in c]
        self.assertEqual(socks, ["jarvis-selftest-1", "jarvis-selftest-2", "jarvis-selftest-3", "jarvis-selftest-5"],
                         "one call per old socket; none for the young one, default or another user's")
        self.assertEqual(sum(1 for c in self.fake.calls() if c.startswith("ps ")), 1)

    def test_status_lists_old_servers(self):
        lines = machine.status_lines(self.ctx(), 1.0, 11)
        self.assertEqual(lines, ["4 selftest tmux servers up over 60 min: jarvis-selftest-1 (pid %d, up 3d01h), "
                                 "jarvis-selftest-2 (pid %d, up 2d00h), jarvis-selftest-3 (pid %d, up 1d00h), "
                                 "jarvis-selftest-5 (pid %d, up 1d00h) · stop: handoffs/bin/jarvis leftovers --selftest-tmux --stop"
                                 % (P + 1, P + 2, P + 3, P + 5)])
        self.assertFalse([c for c in self.fake.calls() if c.startswith("tmux ")], "status never runs tmux")

    def test_none(self):
        self.fake.ps(ps_line(P + 1, 1, "5-00:00:00", "tmux -L default new -d"))
        self.assertEqual(self.run_cmd("tmux", "--stop"), ["no jarvis-selftest-* tmux servers running"])

    def test_usage(self):
        from jarvis_core import Die
        for args in ([], ["tmux", "--force"], ["nope"]):
            with self.assertRaises(Die):
                machine.cmd_machine(self.ctx(), args)


# ---------------------------------------------------------------- through bin/jarvis

class BinTest(Temp):
    """jarvis status, leftovers --selftest-tmux and watch --once in a throwaway repo, the fakes on PATH."""

    def setUp(self):
        Temp.setUp(self)
        shutil.rmtree(self.root)
        os.makedirs(self.root)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        shutil.copytree(str(TPL / "handoffs"), os.path.join(self.root, "handoffs"))
        conf = os.path.join(self.root, "handoffs/jarvis.conf")
        with open(conf) as fh:
            text = fh.read().replace("{{MAX_CLAUDE}}", "3").replace("{{AMBER}}", "50").replace("{{RED}}", "75")
        self.assertIn("\n# JARVIS_LOAD_WARN=1.0 ", text, "the template documents it, commented")
        write(conf, text + "\nJARVIS_HOST=fakeh\nJARVIS_BATCH_SEC=0\n")
        write(os.path.join(self.root, "handoffs/bin/hosts/fakeh.sh"), "fakeh_read() { :; }\nfakeh_send() { :; }\n")
        for d in ("home", "jh", "cc"):
            os.makedirs(os.path.join(self.tmp, d), exist_ok=True)
        self.benv = {"PATH": os.environ["PATH"], "HOME": os.path.join(self.tmp, "home"), "JARVIS_HOME": os.path.join(self.tmp, "jh"),
                     "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cc"), "JARVIS_MODELS_REFRESH_H": "0",
                     "JARVIS_AGY_QUOTA_REFRESH_MIN": "0", "LANG": "C"}
        self.fake.ps(ps_line(P + 1, 1, "2-00:00:00", "tmux -L jarvis-selftest-42 new-session -d"))
        self.fake.tmux("jarvis-selftest-42", "pane zsh\n")

    def jarvis(self, *args, **env):
        return subprocess.run([BASH, "handoffs/bin/jarvis"] + list(args), cwd=self.root, env=dict(self.benv, **env),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_status_and_leftovers(self):
        if os.getloadavg()[1] <= (os.cpu_count() or 1) * 0.0001:
            self.skipTest("this machine's load is too low to cross even a tiny threshold")
        out = self.jarvis("status", JARVIS_LOAD_WARN="0.0001").stdout.decode()
        self.assertIn("(JARVIS_LOAD_WARN=0.0001) · no selftest of this checkout running", out)
        self.assertIn("1 selftest tmux server up over 60 min: jarvis-selftest-42 (pid %d, up 2d00h) · stop: "
                      "handoffs/bin/jarvis leftovers --selftest-tmux --stop" % (P + 1), out)
        out = self.jarvis("status", JARVIS_LOAD_WARN="0").stdout.decode()
        self.assertNotIn("machine load", out)
        p = self.jarvis("leftovers", "--stop", "--selftest-tmux")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("jarvis-selftest-42 · pid %d · up 2d00h · stopped (tmux -L jarvis-selftest-42 kill-server)" % (P + 1),
                      p.stdout.decode())
        p = self.jarvis("leftovers", "--selftest-tmux", "--mine")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("usage: jarvis leftovers --selftest-tmux [--stop]", p.stderr.decode())

    def test_watch_once(self):
        if os.getloadavg()[1] <= (os.cpu_count() or 1) * 0.0001:
            self.skipTest("this machine's load is too low to cross even a tiny threshold")
        p = self.jarvis("watch", "--once", JARVIS_LOAD_WARN="0.0001")
        self.assertNotIn("machine load", p.stdout.decode(), "no worker here: the load isn't Jarvis's to lower")
        with open(os.path.join(self.root, "handoffs/OPEN.md"), "a") as fh:
            fh.write("\n## Running workers\n- 10:00 · claude/x high · term w1 · handoffs/briefs/w.md\n")
        os.unlink(os.path.join(self.root, "handoffs/.jarvis/watch.seen"))
        p = self.jarvis("watch", "--once", JARVIS_LOAD_WARN="0.0001")
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(os.path.join(self.root, "handoffs/.jarvis/watch.seen")) as fh:
            seen = fh.read()
        self.assertIn("machine-load:", seen)
        self.assertIn("selftest-tmux:", seen)
        out = p.stdout.decode()
        self.assertIn("machine load", out)
        self.assertIn("jarvis-selftest-42", out)
        p = self.jarvis("watch", "--once", JARVIS_LOAD_WARN="0.0001")
        self.assertNotIn("machine load", p.stdout.decode(), "once per episode")


class ZZPycacheTest(unittest.TestCase):
    def test_no_pycache(self):
        found = [str(p) for p in (HERE.parent / "plugins").rglob("__pycache__")] + [str(p) for p in HERE.rglob("__pycache__")]
        self.assertEqual(found, [], "nothing above wrote bytecode")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # -I left it off
    import partest
    partest.main()
