"""Offline tests of handoffs/bin/jarvis-headless.py: fake CLIs in temp folders, no model calls.

  python3 -I -B eval/headless_py_test.py -v

Every process a test starts (supervisors, fake CLIs, their children, sentinels, jobs) is
recorded with its start time and stopped by PID in tearDown.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
import unittest.mock

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "plugins/jarvis/skills/setup/templates/handoffs/bin/jarvis-headless.py"
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("jarvis_headless", str(SCRIPT))
hl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hl)

CODEX_ID = "0199a1b2-c3d4-4e5f-8a9b-0c1d2e3f4a5b"
AGY_ID = "5f0c2d1e-8a7b-4c6d-9e0f-1a2b3c4d5e6f"
OC_ID = "ses_fake0001"
OTHER_ID = "11111111-2222-4333-8444-555555555555"

# One fake for all four CLIs: argv[0]'s name picks the protocol, $HL_FAKE_MODE the behaviour.
FAKE = r'''
import json, os, signal, subprocess, sys, time
agent = os.path.basename(sys.argv[0])
mode = os.environ.get("HL_FAKE_MODE", "ok")
d = os.environ["HL_FAKE_DIR"]
dn = os.stat(os.devnull)
st0 = os.fstat(0)
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps({"agent": agent, "argv": sys.argv[1:], "cwd": os.getcwd(), "pid": os.getpid(),
                        "stdin_null": (st0.st_rdev, st0.st_ino) == (dn.st_rdev, dn.st_ino),
                        "env": dict(os.environ)}) + "\n")
def emit(o):
    sys.stdout.write((o if isinstance(o, str) else json.dumps(o)) + "\n"); sys.stdout.flush()
def after(flag):
    a = sys.argv[1:]
    return a[a.index(flag) + 1] if flag in a else None
child = None
def spawn_child(ignore_term=False):
    global child
    code = "import signal,time\n" + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_term else "") \
        + "time.sleep(60)\n"
    child = subprocess.Popen([sys.executable, "-I", "-c", code])
    with open(os.path.join(d, "child-%d" % child.pid), "w") as f:
        f.write(str(child.pid))
def on_int(s, fr):
    if child:
        child.terminate(); child.wait()
    os._exit(130)
signal.signal(signal.SIGINT, signal.SIG_IGN if mode == "ignore-int" else on_int)
def hold():
    end = time.time() + 30
    while time.time() < end and not os.path.exists(os.path.join(d, "release")):
        time.sleep(0.05)
claude_id = after("--session-id") or after("--resume")
if agent == "claude":
    sid = OTHER if mode == "conflict" else claude_id
    emit({"type": "system", "subtype": "init", "session_id": sid})
elif agent == "codex":
    tid = (sys.argv[sys.argv.index("--") + 1] if "resume" in sys.argv else CODEX_ID)
    if mode == "malformed":
        tid = "../etc/passwd"
    if mode != "nosession":
        emit({"type": "thread.started", "thread_id": tid})
    if mode == "conflict":
        emit({"type": "thread.started", "thread_id": OTHER})
    emit({"type": "turn.started"})
elif agent == "opencode":
    sid = after("--session") or OC_ID
    if mode == "nosession":
        emit({"type": "step_start", "part": {}})
    else:
        emit({"type": "step_start", "sessionID": sid, "part": {}})
elif agent == "agy":
    cid = after("--conversation") or AGY_ID
    emit({"event": "init", "conversation_id": cid})
    emit({"event": "init", "conversation_id": OTHER, "parent_conversation_id": cid})
if mode == "big":
    emit("{\"type\": \"assistant\", \"pad\": \"" + "x" * (1536 * 1024) + "\"}")
    sys.stdout.buffer.write(b"\xff\xfe not utf-8 \x80\n"); sys.stdout.flush()
    emit({"type": "brand.new.envelope", "x": 1})
    emit([1, 2, 3])
if mode in ("child", "children", "child-ignore-term", "leave-child", "leave-child-ignore-term"):
    spawn_child(ignore_term=mode.endswith("ignore-term"))
    if mode == "children":
        spawn_child()
    time.sleep(0.8)
if mode in ("sleep", "child", "children", "child-ignore-term", "ignore-int"):
    emit({"type": "note"} if agent != "agy" else {"event": "note"})
    hold()
sys.stderr.write("fake %s on stderr\n" % agent); sys.stderr.flush()
if agent == "claude":
    emit({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
        {"type": "text", "text": "hello from claude"}, {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}})
    emit({"type": "assistant", "parent_tool_use_id": "toolu_1", "message": {"content": [
        {"type": "text", "text": "subagent chatter"}]}})
    if mode == "fail":
        emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": claude_id,
              "result": "Claude AI usage limit reached"})
    else:
        emit({"type": "result", "subtype": "success", "is_error": False, "session_id": claude_id,
              "result": "done, handoff written", "total_cost_usd": 0.01, "usage": {"input_tokens": 3}})
elif agent == "codex":
    emit({"type": "item.started", "item": {"type": "command_execution", "command": "ls -la"}})
    emit({"type": "item.completed", "item": {"type": "command_execution", "command": "ls -la", "exit_code": 0}})
    emit({"type": "item.completed", "item": {"type": "agent_message", "text": "hello from codex"}})
    if mode == "fail":
        emit({"type": "turn.failed", "error": {"message": "You've hit your usage limit"}})
    else:
        emit({"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 2}})
elif agent == "opencode":
    sid = after("--session") or OC_ID
    for i in (1, 2):
        rec = {"type": "text", "part": {"type": "text", "text": "hello from opencode %d" % i}}
        if mode != "nosession":
            rec["sessionID"] = sid
        emit(rec)
        emit({"type": "step_finish", "sessionID": sid, "part": {"tokens": {"input": i}, "cost": 0}}
             if mode != "nosession" else {"type": "step_finish", "part": {}})
    if mode == "conflict":
        emit({"type": "text", "sessionID": "ses_other", "part": {"type": "text", "text": "x"}})
elif agent == "agy":
    cid = after("--conversation") or AGY_ID
    emit({"event": "step_update", "text_delta": "hello "})
    emit({"event": "step_update", "text_delta": "from agy\nsecond"})
    rid = OTHER if mode == "conflict" else cid
    emit({"event": "result", "conversation_id": rid,
          "result": {"response": "agy done", "status": "error" if mode == "fail" else "success",
                     "usage": {"total_tokens": 9}}})
if mode == "big":
    sys.stdout.write('{"type": "partial'); sys.stdout.flush()
if mode in ("leave-child", "leave-child-ignore-term"):
    os._exit(0)
sys.exit(2 if mode == "fail" else 0)
'''


def write_fake(bindir, name, mode=0o700, shebang=None):
    p = bindir / name
    p.write_text("#!%s\nOTHER = %r\nCODEX_ID = %r\nAGY_ID = %r\nOC_ID = %r\n%s" % (
        shebang or (sys.executable + " -I"), OTHER_ID, CODEX_ID, AGY_ID, OC_ID, FAKE))
    p.chmod(mode)


def wait_until(pred, sec=15, msg="condition"):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out waiting for " + msg)


class Pure(unittest.TestCase):
    """Functions with no processes behind them."""

    def test_argv_templates(self):
        P, U = "do the brief", "6f1c2a3b-4d5e-4f60-8a1b-2c3d4e5f6a7b"
        rest = ["--permission-prompts", "none", "--model", "opus", "--effort", "high", "-p", "--output-format", "stream-json",
                "--verbose", "--session-id", U, "--", P]
        self.assertEqual(hl.build_argv("claude", "opus", "high", P, U), ["claude", "--permission-mode", "auto"] + rest)
        self.assertEqual(hl.build_argv("claude", "opus", "high", P, U, deny="Bash(git commit *),Bash(git push *)"),
                         ["claude", "--disallowedTools", "Bash(git commit *),Bash(git push *)", "--permission-mode", "auto"] + rest)
        self.assertEqual(hl.build_argv("claude", "opus", "high", P, U, permissions="full", deny="Bash(git commit *)"),
                         ["claude", "--dangerously-skip-permissions"] + rest)
        for agent, sid in (("codex", None), ("opencode", None), ("agy", None)):   # theirs don't change
            self.assertEqual(hl.build_argv(agent, "m", "", P, sid, permissions="auto", deny="x"),
                             hl.build_argv(agent, "m", "", P, sid, permissions="full"))
        self.assertEqual(hl.build_argv("claude", "opus", "high", P, U, resume=True)[-4:], ["--resume", U, "--", P])
        self.assertEqual(hl.build_argv("codex", "gpt-6-astra", "high", P), [
            "codex", "--no-daemon", "exec", "--json", "--dangerously-bypass-approvals-and-sandbox",
            "--dangerously-bypass-hook-trust", "-m", "gpt-6-astra", "-c", "model_reasoning_effort=high", "--", P])
        self.assertEqual(hl.build_argv("codex", "gpt-6-astra", "high", P, CODEX_ID, resume=True), [
            "codex", "--no-daemon", "exec", "resume", "--json", "--dangerously-bypass-approvals-and-sandbox",
            "--dangerously-bypass-hook-trust", "-m", "gpt-6-astra", "-c", "model_reasoning_effort=high", "--",
            CODEX_ID, P])
        self.assertEqual(hl.build_argv("opencode", "opencode/big-pickle", "high", P), [
            "opencode", "run", "--format", "json", "--agent", "build", "--auto", "-m", "opencode/big-pickle", "--", P])
        self.assertEqual(hl.build_argv("opencode", "opencode/big-pickle", "", P, OC_ID, resume=True), [
            "opencode", "run", "--format", "json", "--agent", "build", "--auto", "-m", "opencode/big-pickle",
            "--session", OC_ID, "--", P])
        self.assertEqual(hl.build_argv("agy", "gemini-4-neon", "high", P), [
            "agy", "--dangerously-skip-permissions", "--model", "gemini-4-neon", "--effort", "high",
            "--output-format", "stream-json", "-p", P])
        self.assertEqual(hl.build_argv("agy", "gemini-4-neon", "high", P, AGY_ID, resume=True), [
            "agy", "--dangerously-skip-permissions", "--model", "gemini-4-neon", "--effort", "high",
            "--output-format", "stream-json", "--conversation", AGY_ID, "-p", P])

    def test_argv_options(self):
        U = "6f1c2a3b-4d5e-4f60-8a1b-2c3d4e5f6a7b"
        self.assertNotIn("--effort", hl.build_argv("agy", "gemini-4-neon-high", "low", "x"))
        for m in ("", "default"):
            self.assertNotIn("-m", hl.build_argv("codex", m, "", "x"))
        self.assertNotIn("-c", hl.build_argv("codex", "default", "", "x"))
        a = hl.build_argv("claude", "claude-fable-5-1", "high", "x", U, settings="/tmp/fable-settings.json")
        self.assertEqual(a[a.index("--settings") + 1], "/tmp/fable-settings.json")
        self.assertLess(a.index("--settings"), a.index("-p"))
        for bad in (dict(agent="claude", model="claude-fable-5-1", session=U),        # no authorization
                    dict(agent="claude", model="fable[1m]", session=U),
                    dict(agent="codex", model="x", settings="/tmp/s.json"),
                    dict(agent="codex", model="bad model"), dict(agent="codex", model="-x"),
                    dict(agent="codex", effort='high"\nsandbox="none'), dict(agent="aider")):
            with self.assertRaises(hl.Fail, msg=bad):
                hl.build_argv(bad["agent"], bad.get("model", "m"), bad.get("effort", ""), "x",
                              bad.get("session"), settings=bad.get("settings"))
        with self.assertRaises(hl.Fail):
            hl.build_argv("codex", "m", "", "x", None, resume=True)
        with self.assertRaises(hl.Fail):
            hl.build_argv("opencode", "m", "", "x", "../ses", resume=True)
        with self.assertRaises(hl.Fail):
            hl.build_argv("claude", "m", "", "x", "not-a-uuid")

    def test_prompt_is_one_argument(self):
        U = "6f1c2a3b-4d5e-4f60-8a1b-2c3d4e5f6a7b"
        nasty = "-rf --help\n$(touch /tmp/pwned) `id` 'quote' \"dq\" ; | & > * ?"
        for agent, sid in (("claude", U), ("codex", None), ("opencode", None), ("agy", None)):
            a = hl.build_argv(agent, "m", "", nasty, sid)
            self.assertEqual(a[-1], nasty)
            self.assertEqual(a.count(nasty), 1)

    def test_child_env(self):
        base = {"PATH": "/bin", "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "TMUX": "t", "TMUX_PANE": "%1",
                "SUPERSET_TERMINAL_ID": "x", "ULTRON_SESSION_ID": "u", "ANTIGRAVITY_AGENT": "1",
                "JARVIS_HEADLESS_PREPARE_SEC": "1", "JARVIS_SPAWN_LEASE": "l", "ANTHROPIC_MODEL": "claude-FABLE-5",
                "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-opus-5-5", "JARVIS_OWNER": "team-a"}
        cur = {"brief": "handoffs/briefs/b.md"}
        env, cache = hl.child_env(base, "hl-0123456789abcdef", cur, 2, "a" * 16, "/s")
        for k in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "TMUX", "TMUX_PANE", "SUPERSET_TERMINAL_ID",
                  "ULTRON_SESSION_ID", "ANTIGRAVITY_AGENT", "JARVIS_HEADLESS_PREPARE_SEC", "JARVIS_SPAWN_LEASE",
                  "ANTHROPIC_MODEL"):
            self.assertNotIn(k, env)
        self.assertEqual(env["ANTHROPIC_DEFAULT_OPUS_MODEL"], "claude-opus-5-5")
        self.assertEqual(env["JARVIS_OWNER"], "team-a")
        self.assertEqual((env["JARVIS_ROLE"], env["JARVIS_BRIEF"], env["JARVIS_RUN"]),
                         ("worker", "handoffs/briefs/b.md", "hl-0123456789abcdef"))
        self.assertEqual((env["JARVIS_HEADLESS_INVOCATION"], env["JARVIS_HEADLESS_GENERATION"],
                          env["JARVIS_HEADLESS_EVENTS"], env["JARVIS_HEADLESS_SCRATCH"]), ("2", "a" * 16, "1", "/s"))
        self.assertEqual((env["FORCE_PROMPT_CACHING_5M"], cache), ("1", "FORCE_PROMPT_CACHING_5M=1"))
        env, cache = hl.child_env(dict(base, DISABLE_PROMPT_CACHING="1"), "hl-0123456789abcdef", cur, 1, "a" * 16, "/s")
        self.assertNotIn("FORCE_PROMPT_CACHING_5M", env)
        self.assertEqual(env["DISABLE_PROMPT_CACHING"], "1")

    def feed(self, agent, recs, session=None):
        st = hl.new_stream(agent, session)
        acts = []
        for r in recs:
            line = r if isinstance(r, bytes) else json.dumps(r).encode()
            acts += hl.render_stdout(line, False, st)
        return st, [t for k, t in acts if k == "log"], [t for k, t in acts if k == "stop"]

    def test_claude_says_when_auto_mode_was_not_to_be_had(self):
        init = {"type": "system", "subtype": "init"}
        for mode, n in (("auto", 0), ("bypassPermissions", 0), (None, 0), ("default", 1)):
            st, _, _ = self.feed("claude", [dict(init, permissionMode=mode) if mode else init])
            self.assertEqual([d["kind"] for d in st["diagnostics"]], ["permission"] * n, mode)
        self.assertIn("started in default mode, not auto", st["diagnostics"][0]["text"])

    def test_normalize_claude(self):
        U = "6f1c2a3b-4d5e-4f60-8a1b-2c3d4e5f6a7b"
        st, logs, stops = self.feed("claude", [
            {"type": "system", "subtype": "init", "session_id": OTHER_ID},
            {"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
                {"type": "text", "text": "line one\nline two"}, {"type": "tool_use", "name": "Edit",
                                                                 "input": {"file_path": "a.py"}}]}},
            {"type": "assistant", "parent_tool_use_id": "t1", "message": {"content": [{"type": "text", "text": "sub"}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "nope"}]}},
            {"type": "result", "subtype": "success", "session_id": U, "result": "all done", "total_cost_usd": 0.5,
             "permission_denials": [{"tool_name": "WebFetch"}, {"tool_name": "Bash", "tool_input": {"command": "git commit\n-m x"}}]}],
            session=U)
        self.assertEqual(st["session"], U)                  # the allocated id is never rebound
        self.assertFalse(st["session_bad"])
        self.assertTrue(any("another session" in w for w in st["warnings"]))
        self.assertIn("line one", logs)
        self.assertIn("[tool] Edit: a.py", logs)
        self.assertNotIn("sub", logs)
        self.assertIn("[tool result] error: nope", logs)
        self.assertEqual(stops, ["all done"])
        self.assertEqual(st["cost"], 0.5)
        self.assertEqual([(d["kind"], d["text"]) for d in st["diagnostics"]], [
            ("permission", "permission denied: WebFetch"), ("permission", "permission denied: Bash: git commit -m x")])
        st, _, _ = self.feed("claude", [{"type": "result", "subtype": "error_during_execution", "is_error": True,
                                         "result": "Claude AI usage limit reached"}], session=U)
        self.assertEqual(st["diagnostics"][0]["kind"], "quota")

    def test_normalize_codex(self):
        st, logs, stops = self.feed("codex", [
            {"type": "thread.started", "thread_id": CODEX_ID}, {"type": "turn.started"},
            {"type": "item.started", "item": {"type": "command_execution", "command": "make"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "finished"}},
            {"type": "turn.completed", "usage": {"input_tokens": 1}}])
        self.assertEqual((st["session"], st["result"]), (CODEX_ID, True))
        self.assertIn("[tool] shell: make", logs)
        self.assertEqual(stops, ["finished"])
        st, _, _ = self.feed("codex", [{"type": "thread.started", "thread_id": CODEX_ID},
                                       {"type": "thread.started", "thread_id": OTHER_ID}])
        self.assertTrue(st["session_bad"])
        st, _, _ = self.feed("codex", [{"type": "thread.started", "thread_id": "a/b"}])
        self.assertTrue(st["session_bad"])
        st, _, stops = self.feed("codex", [{"type": "turn.failed", "error": {"message": "rate limit hit"}}])
        self.assertEqual((stops, st["diagnostics"][0]["kind"]), ([], "quota"))

    def test_normalize_opencode(self):
        st, logs, stops = self.feed("opencode", [
            {"type": "step_start", "sessionID": OC_ID, "part": {}},
            {"type": "text", "sessionID": OC_ID, "part": {"text": "hi"}},
            {"type": "tool_use", "sessionID": OC_ID, "part": {"tool": "bash", "state": {"status": "error",
                                                                                         "title": "ls", "error": "x"}}},
            {"type": "step_finish", "sessionID": OC_ID, "part": {"tokens": {"input": 1}}},
            {"type": "text", "sessionID": OC_ID, "part": {"text": "again"}}])
        self.assertEqual(st["session"], OC_ID)
        self.assertEqual(stops, [])                         # step_finish is not the end of the turn
        self.assertIn("[tool] bash: ls", logs)
        self.assertIn("again", logs)
        st, _, _ = self.feed("opencode", [{"type": "text", "sessionID": OC_ID, "part": {}},
                                          {"type": "text", "sessionID": "ses_2", "part": {}}])
        self.assertTrue(st["session_bad"])
        st, _, _ = self.feed("opencode", [{"type": "text", "sessionID": "../x", "part": {}}])
        self.assertTrue(st["session_bad"])

    def test_normalize_agy(self):
        st, logs, stops = self.feed("agy", [
            {"event": "init", "conversation_id": AGY_ID},
            {"event": "init", "conversation_id": OTHER_ID, "parent_conversation_id": AGY_ID},
            {"event": "step_update", "text_delta": "hel"}, {"event": "step_update", "text_delta": "lo\nwor"},
            {"event": "result", "conversation_id": AGY_ID, "result": {"response": "ok", "status": "success",
                                                                       "usage": {"t": 1}}},
            {"event": "result", "conversation_id": AGY_ID, "result": {"status": "success", "usage": {"t": 2}}}])
        self.assertEqual((st["session"], st["session_bad"]), (AGY_ID, False))
        self.assertEqual(logs[:2], ["hello", "wor"])
        self.assertEqual(stops[0], "ok")
        self.assertEqual(st["usage"], [{"t": 2}])           # cumulative: the last stands, never summed
        st, _, _ = self.feed("agy", [{"event": "init", "conversation_id": AGY_ID},
                                     {"event": "result", "conversation_id": OTHER_ID, "result": {}}])
        self.assertTrue(st["session_bad"])

    def test_bad_records_are_data(self):
        st, logs, _ = self.feed("codex", [b"\xff\xfe\x80 bad", b"not json", b"[1,2]", b"{\"type\":\"future\"}",
                                          {"type": "item.completed", "item": "not a dict"}])
        self.assertTrue(any(l.startswith("[stdout]") for l in logs))
        self.assertGreaterEqual(st["unknown"], 2)

    def test_tail_limits(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(d))
        p = d / "out"
        p.write_bytes(b"a" * (hl.LINE_LIMIT + 10) + b"\nshort\n" + b"b" * 10)
        t = hl.Tail(str(p))
        got = t.read()
        self.assertEqual([c for _, c in got], [True, False])
        self.assertEqual(got[1][0], b"short")
        self.assertEqual(t.read(), [])
        with open(p, "ab") as f:
            f.write(b"c" * (hl.LINE_LIMIT + 5))
        self.assertEqual([c for _, c in t.read()], [True])      # never buffered past the limit
        with open(p, "ab") as f:
            f.write(b"tail\nend")
        self.assertEqual(t.read(), [])                         # the rest of the cut line is skipped
        self.assertEqual(t.rest(), [(b"end", False)])
        self.assertEqual(p.stat().st_size, 2 * hl.LINE_LIMIT + 40)

    def test_event_row(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(d))
        hl.append_event(str(d), "2026-11-30-brief", "stop", "hl-0123456789abcdef", "a\nb\t" + "x" * 300, 2, "f" * 16)
        hl.append_event(str(d), "../evil", "stop", "r", "d", 1, "f" * 16)
        line = (d / "events/2026-11-30-brief.jsonl").read_text()
        self.assertEqual(list(json.loads(line)), ["t", "kind", "run", "detail", "invocation", "generation"])
        self.assertEqual(len(json.loads(line)["detail"]), 200)
        self.assertNotIn("\n", json.loads(line)["detail"])
        self.assertEqual(os.listdir(str(d / "events")), ["2026-11-30-brief.jsonl"])

    def test_snapshot_owned(self):
        cli = {"pid": 100, "start": "S100", "uid": 501}
        table = {100: {"ppid": 50, "uid": 501, "start": "S100"}, 101: {"ppid": 100, "uid": 501, "start": "S101"},
                 102: {"ppid": 101, "uid": 501, "start": "S102"}, 103: {"ppid": 100, "uid": 0, "start": "S103"},
                 104: {"ppid": 50, "uid": 501, "start": "S104"}, 50: {"ppid": 1, "uid": 501, "start": "S50"}}
        known = hl.snapshot_owned(cli, {}, table)
        self.assertEqual(sorted((e["pid"], e["depth"]) for e in known.values()), [(101, 1), (102, 2)])
        table[102]["ppid"] = 1                                # reparented: still the same process, still ours
        del table[100], table[101]
        table[105] = {"ppid": 102, "uid": 501, "start": "S105"}
        hl.snapshot_owned(cli, known, table)
        self.assertTrue(known["102:S102"]["alive"] and not known["101:S101"]["alive"])
        self.assertIn("105:S105", known)
        table[102]["start"] = "REUSED"                        # a reused PID is not ours
        hl.snapshot_owned(cli, known, table)
        self.assertFalse(known["102:S102"]["alive"])

    def test_state_files(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(d))
        hl.atomic_json(str(d / "a.json"), {"x": 1})
        self.assertEqual(stat.S_IMODE((d / "a.json").stat().st_mode), 0o600)
        os.symlink(str(d / "a.json"), str(d / "b.json"))
        with self.assertRaises(hl.Fail):
            hl.read_json(str(d / "b.json"))
        (d / "c.json").write_text("[1]")
        with self.assertRaises(hl.Fail):
            hl.read_json(str(d / "c.json"))
        for bad in ("hl-xyz", "hl-0123456789ABCDEF", "../hl-0123456789abcdef", "", None, "hl-0123456789abcdef/"):
            with self.assertRaises(hl.Fail):
                hl.validate_run(bad)
        hl.validate_run("hl-0123456789abcdef")


class Live(unittest.TestCase):
    """The real helper and supervisor as subprocesses, with fake CLIs first (and alone) on PATH."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hl-test-"))
        self.root = Path(os.path.realpath(str(self.tmp / "repo")))
        (self.root / "handoffs/briefs").mkdir(parents=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.fake = self.tmp / "fake"
        self.fake.mkdir()
        for a in hl.AGENTS:
            write_fake(self.bin, a)
        self.env = {"PATH": "%s:/usr/bin:/bin" % self.bin, "HOME": str(self.tmp), "LC_ALL": "C",
                    "HL_FAKE_DIR": str(self.fake), "JARVIS_HEADLESS_PREPARE_SEC": "3",
                    "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "lead", "TMUX": "/tmp/t,1,0", "TMUX_PANE": "%9",
                    "SUPERSET_TERMINAL_ID": "lead-term"}
        self.sentinels = []
        self.addCleanup(self.cleanup)

    # ---- helpers

    def cli(self, *args, code=0, mode="ok", env=None):
        e = dict(self.env, HL_FAKE_MODE=mode, **(env or {}))
        p = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT)] + list(args) + ["--root", str(self.root)],
                           env=e, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, code, "%s → %s\n%s" % (args, p.stdout, p.stderr))
        return json.loads(p.stdout) if p.stdout.startswith("{") else p.stdout

    def spawn(self, agent="claude", mode="ok", prompt="do the brief", **kw):
        args = ["prepare", "--agent", agent, "--brief", "handoffs/briefs/2026-11-30-task.md",
                "--model", kw.get("model", "m1"), "--prompt", prompt]
        if kw.get("effort"):
            args += ["--effort", kw["effort"]]
        for att in kw.get("attach", []):
            args += ["--attach", att]
        p = self.cli(*args, mode=mode)
        a = self.cli("activate", "--run", p["run"], "--generation", p["generation"], mode=mode)
        return p, a

    def describe(self, run):
        return self.cli("describe", "--run", run)

    def settled(self, run, sec=20):
        return wait_until(lambda: (lambda d: d if d["phase"] in ("exited", "interrupted", "closed")
                                   and not d["supervisor"]["alive"] else None)(self.describe(run)), sec,
                          "run %s to settle" % run)

    def calls(self):
        f = self.fake / "calls.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def rundir(self, run):
        return self.root / "handoffs/.jarvis/headless" / run

    def events(self):
        f = self.root / "handoffs/.jarvis/events/2026-11-30-task.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def children(self):
        return [int(p.name.split("-")[1]) for p in self.fake.glob("child-*")]

    def sentinel(self):
        p = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"])
        self.sentinels.append(p)
        wait_until(lambda: hl.lstart_of(p.pid), 5, "sentinel start")
        return p

    def cleanup(self):
        """Stop every process this test started, by PID and start time, then remove its folders."""
        procs = []
        for rd in (self.root / "handoffs/.jarvis/headless").glob("hl-*"):
            for inv in (rd / "invocations").glob("*"):
                for name in ("owner.json", "processes.json"):
                    try:
                        o = json.loads((inv / name).read_text())
                    except (OSError, ValueError):
                        continue
                    for pid, start in ((o.get("supervisor_pid"), o.get("supervisor_start")),
                                       (o.get("cli_pid"), o.get("cli_start"))):
                        if pid:
                            procs.append((pid, start))
                    procs += [(e["pid"], e["start"]) for e in o.get("procs", [])]
        for jd in (self.root / "handoffs/.jarvis/jobs").glob("jb-*"):
            try:
                o = json.loads((jd / "owner.json").read_text())
                procs.append((o["pid"], o["start"]))
            except (OSError, ValueError, KeyError):
                pass
        for pid in self.children():
            procs.append((pid, None))
        for pid, start in procs:
            if start is None or hl.lstart_of(pid) == start:
                if start is None and pid not in self.children():
                    continue
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        for p in self.sentinels:
            p.kill()
            p.wait()
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    # ---- tests

    def test_launch_each_agent(self):
        for agent in hl.AGENTS:
            with self.subTest(agent=agent):
                p, a = self.spawn(agent, effort="high", attach=["notes/a b.md"])
                d = self.settled(p["run"])
                self.assertEqual((d["phase"], d["exit_code"]), ("exited", 0))
                call = [c for c in self.calls() if c["agent"] == agent][-1]
                req = json.loads((self.rundir(p["run"]) / "invocations/1/request.json").read_text())
                self.assertEqual(call["argv"], req["argv"][1:])
                prompt = req["argv"][-1]
                self.assertTrue(prompt.startswith("do the brief Read this attached file first: notes/a b.md"))
                self.assertIn(p["scratch"], prompt)
                self.assertEqual(call["cwd"], str(self.root))
                self.assertTrue(call["stdin_null"])
                env = call["env"]
                for k in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "TMUX", "TMUX_PANE", "SUPERSET_TERMINAL_ID",
                          "JARVIS_HEADLESS_PREPARE_SEC"):
                    self.assertNotIn(k, env)
                self.assertEqual((env["JARVIS_ROLE"], env["JARVIS_RUN"], env["JARVIS_BRIEF"],
                                  env["JARVIS_HEADLESS_INVOCATION"], env["JARVIS_HEADLESS_GENERATION"],
                                  env["JARVIS_HEADLESS_EVENTS"], env["JARVIS_HEADLESS_SCRATCH"],
                                  env["FORCE_PROMPT_CACHING_5M"]),
                                 ("worker", p["run"], "handoffs/briefs/2026-11-30-task.md", "1", p["generation"], "1",
                                  p["scratch"], "1"))
                if agent == "opencode":
                    self.assertNotIn("--effort", call["argv"])
                rows = [e for e in self.events() if e["run"] == p["run"]]
                kinds = [e["kind"] for e in rows]
                self.assertEqual(kinds, ["working", "ended"] if agent == "opencode" else ["working", "stop", "ended"])
                self.assertTrue(all(e["invocation"] == 1 and e["generation"] == p["generation"] for e in rows))
                self.assertEqual(rows[-1]["detail"], "exit 0")
                log = self.cli("read", "--run", p["run"], "--lines", "100")
                self.assertIn("=== invocation 1 · %s/m1" % agent, log)
                self.assertIn("hello from %s" % agent, log)
                self.assertIn("[stderr] fake %s on stderr" % agent, log)
                self.assertIn("exited 0", log.splitlines()[-1])
                self.assertNotIn("subagent chatter", log)
                res = json.loads((self.rundir(p["run"]) / "invocations/1/result.json").read_text())
                self.assertEqual(res["result_recognized"], agent != "opencode")
                self.assertEqual(res["cache"], "FORCE_PROMPT_CACHING_5M=1")
                want = {"claude": p["session"], "codex": CODEX_ID, "opencode": OC_ID, "agy": AGY_ID}[agent]
                self.assertEqual((d["session"], res["session"]), (want, want))
                self.assertTrue(d["resume"]["available"], d["resume"])
                rd = self.rundir(p["run"])
                self.assertEqual(stat.S_IMODE(rd.stat().st_mode), 0o700)
                for f in ("current.json", "log.txt", "invocations/1/owner.json", "invocations/1/stdout.jsonl",
                          "invocations/1/result.json", "invocations/1/processes.json"):
                    self.assertEqual(stat.S_IMODE((rd / f).stat().st_mode), 0o600, f)
        self.assertEqual(stat.S_IMODE((self.root / "handoffs/.jarvis/headless").stat().st_mode), 0o700)

    def test_resume_same_conversation(self):
        for agent in ("claude", "codex", "opencode", "agy"):
            with self.subTest(agent=agent):
                p, _ = self.spawn(agent)
                d1 = self.settled(p["run"])
                follow = "-answer: yes\nsecond line $(nope)"
                r = self.cli("prepare", "--run", p["run"], "--prompt", follow)
                self.assertEqual((r["run"], r["invocation"]), (p["run"], 2))
                self.cli("activate", "--run", p["run"], "--generation", r["generation"])
                d2 = self.settled(p["run"])
                self.assertEqual((d2["invocation"], d2["phase"], d2["session"]), (2, "exited", d1["session"]))
                argv = [c for c in self.calls() if c["agent"] == agent][-1]["argv"]
                flag = {"claude": "--resume", "codex": "resume", "opencode": "--session", "agy": "--conversation"}
                self.assertIn(flag[agent], argv)
                self.assertIn(d1["session"], argv)
                self.assertTrue(argv[-1].startswith(follow))
                rows = [e for e in self.events() if e["run"] == p["run"] and e["invocation"] == 2]
                self.assertEqual(rows[0]["kind"], "working")
                self.assertEqual(rows[-1]["kind"], "ended")
                self.assertGreaterEqual(d2["active_sec_total"], d1["active_sec_total"])
                self.assertTrue((self.rundir(p["run"]) / "invocations/1/result.json").exists())
                log = self.cli("read", "--run", p["run"], "--lines", "200")
                self.assertIn("=== invocation 2 ·", log)

    def test_resume_refusals(self):
        p, _ = self.spawn("codex", mode="sleep")
        wait_until(lambda: self.describe(p["run"])["phase"] == "running", 10, "running")
        r = self.cli("prepare", "--run", p["run"], "--prompt", "x", code=3)
        self.assertEqual(r["error"], "busy")
        (self.fake / "release").write_text("")
        self.settled(p["run"])
        (self.fake / "release").unlink()
        self.cli("prepare", "--run", p["run"], "--prompt", "x", "--model", "other", code=2)
        self.cli("prepare", "--run", p["run"], "--prompt", "x", "--agent", "claude", code=2)
        r = self.cli("prepare", "--run", p["run"], "--prompt", "x")
        self.cli("prepare", "--run", p["run"], "--prompt", "y", code=3)          # one starting invocation at a time
        self.cli("abort", "--run", p["run"], "--generation", r["generation"])
        d = self.describe(p["run"])
        self.assertEqual((d["phase"], d["invocation"], d["resume"]["available"]), ("exited", 1, True))
        self.cli("activate", "--run", p["run"], "--generation", r["generation"], code=1)
        self.cli("close", "--run", p["run"])
        self.cli("prepare", "--run", p["run"], "--prompt", "x", code=4)
        for mode in ("nosession", "malformed", "conflict"):
            q, _ = self.spawn("codex", mode=mode)
            d = self.settled(q["run"])
            self.assertIsNone(d["session"], mode)
            self.assertFalse(d["resume"]["available"])
            self.cli("prepare", "--run", q["run"], "--prompt", "x", code=4)
            self.assertIn("resume unavailable", self.cli("read", "--run", q["run"], "--lines", "50"))

    def test_resume_refused_while_descendant_runs(self):
        p, _ = self.spawn("agy", mode="leave-child")
        d = self.settled(p["run"])
        self.assertEqual([x["pid"] for x in d["descendants"]], self.children())
        self.assertFalse(d["resume"]["available"])
        self.cli("prepare", "--run", p["run"], "--prompt", "x", code=4)

    def test_prepare_expires_and_abort(self):
        p = self.cli("prepare", "--agent", "claude", "--brief", "handoffs/briefs/2026-11-30-task.md", "--prompt", "x")
        self.assertTrue(hl.same_process(p["supervisor_pid"], p["supervisor_start"], os.getuid()))
        # both: one describe can read the phase just before the supervisor's last write and ps just after its exit
        d = wait_until(lambda: (lambda d: d if not d["supervisor"]["alive"] and d["phase"] == "closed" else None)(self.describe(p["run"])),
                       10, "prepared supervisor to expire")
        self.assertEqual((d["phase"], d["result"]["status"]), ("closed", "expired"))
        self.cli("activate", "--run", p["run"], "--generation", p["generation"], code=1)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.events(), [])
        q = self.cli("prepare", "--agent", "codex", "--brief", "handoffs/briefs/2026-11-30-task.md", "--prompt", "x")
        self.cli("abort", "--run", q["run"], "--generation", "0" * 16, code=1)
        self.cli("abort", "--run", q["run"], "--generation", q["generation"])
        self.assertFalse(hl.same_process(q["supervisor_pid"], q["supervisor_start"], os.getuid()))
        self.assertEqual(self.describe(q["run"])["phase"], "closed")
        self.cli("activate", "--run", q["run"], "--generation", q["generation"], code=1)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.cli("list")["runs"], [])

    def test_prepare_returns_promptly_and_ids_differ(self):
        t = time.monotonic()
        ids = set()
        for _ in range(3):
            p = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "prepare", "--root", str(self.root), "--agent",
                                "codex", "--brief", "handoffs/briefs/2026-11-30-task.md", "--prompt", "x"],
                               env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            ids.add(json.loads(p.stdout)["run"])
        self.assertEqual(len(ids), 3)
        self.assertLess(time.monotonic() - t, 15)
        for r in ids:
            self.assertTrue(hl.RUN_RE.match(r))
            g = json.loads((self.rundir(r) / "current.json").read_text())["generation"]
            self.cli("abort", "--run", r, "--generation", g)

    def test_launch_failure(self):
        write_fake(self.bin, "codex", shebang="/nonexistent/python")
        p = self.cli("prepare", "--agent", "codex", "--brief", "handoffs/briefs/2026-11-30-task.md", "--prompt", "x")
        r = self.cli("activate", "--run", p["run"], "--generation", p["generation"], code=1)
        self.assertIn("did not start", r["message"])
        d = self.settled(p["run"])
        self.assertEqual((d["phase"], d["exit_code"], d["result"]["status"]), ("exited", 127, "launch_failed"))
        self.assertEqual([e["kind"] for e in self.events()], ["ended"])
        self.cli("prepare", "--agent", "nope", "--brief", "handoffs/briefs/x.md", "--prompt", "x", code=2)
        (self.bin / "opencode").unlink()
        self.cli("prepare", "--agent", "opencode", "--brief", "handoffs/briefs/x.md", "--prompt", "x", code=2)
        self.cli("prepare", "--agent", "claude", "--brief", "handoffs/briefs/x.md", "--model", "claude-fable-5-1",
                 "--prompt", "x", code=2)

    def test_failures_and_diagnostics(self):
        for agent in ("claude", "codex", "agy"):
            p, _ = self.spawn(agent, mode="fail")
            d = self.settled(p["run"])
            self.assertEqual(d["exit_code"], 2)
            kinds = [x["kind"] for x in d["result"]["diagnostics"]]
            self.assertTrue(kinds and kinds[0] in ("quota", "error"), (agent, kinds))
            self.assertIn("fake %s on stderr" % agent, d["result"]["stderr_tail"][-1])
        self.assertEqual(d["result"]["native_status"], "error")

    def test_stream_resilience(self):
        p, _ = self.spawn("claude", mode="big")
        d = self.settled(p["run"])
        self.assertEqual(d["exit_code"], 0)
        self.assertTrue(d["result"]["result_recognized"])
        log = self.cli("read", "--run", p["run"], "--lines", "100")
        self.assertIn("over 1 MiB not parsed", log)
        self.assertIn("[stdout] ", log)
        self.assertIn("hello from claude", log)
        self.assertIn('[stdout] {"type": "partial', log)                    # the unterminated last line
        raw = (self.rundir(p["run"]) / "invocations/1/stdout.jsonl").read_bytes()
        self.assertGreater(len(raw), 1536 * 1024)
        self.assertIn(b"\xff\xfe not utf-8 \x80\n", raw)
        self.assertLess(max(len(l) for l in log.splitlines()), hl.RENDER_MAX + 50)

    def test_interrupt(self):
        p, _ = self.spawn("claude", mode="child")
        wait_until(lambda: self.describe(p["run"])["descendants"], 10, "child enrolled")
        child = self.children()[0]
        r = self.cli("interrupt", "--run", p["run"])
        self.assertEqual(r["result"], "paused")
        d = self.settled(p["run"])
        self.assertEqual((d["phase"], d["exit_code"]), ("interrupted", 130))
        self.assertIsNone(hl.proc_info(child))
        self.cli("interrupt", "--run", p["run"], code=5)
        self.assertTrue(d["resume"]["available"])

    def test_interrupt_waits_for_recorded_phase(self):
        p, _ = self.spawn("claude", mode="child")
        wait_until(lambda: self.describe(p["run"])["descendants"], 10, "child enrolled")
        self.assertEqual(self.cli("interrupt", "--run", p["run"])["result"], "paused")
        d = self.describe(p["run"])                      # no polling: interrupt already waited
        self.assertEqual(d["phase"], "interrupted")
        self.assertFalse(d["supervisor"]["alive"])
        self.cli("prepare", "--run", p["run"], "--prompt", "again")      # not busy (exit 3)

    def test_interrupt_ignored_is_pause_failed(self):
        p, _ = self.spawn("codex", mode="ignore-int")
        out = self.root / "handoffs/.jarvis/headless" / p["run"] / "invocations/1/stdout.jsonl"
        wait_until(lambda: out.exists() and "note" in out.read_text(), 10, "the fake CLI, which ignores SIGINT before it prints")
        cli = self.describe(p["run"])["cli"]
        r = self.cli("interrupt", "--run", p["run"], "--wait", "1", code=1)
        self.assertEqual((r["result"], r["remaining"][0]["pid"]), ("pause_failed", cli["pid"]))
        self.assertTrue(hl.same_process(cli["pid"], cli["start"], os.getuid()))     # no TERM/KILL escalation
        self.cli("close", "--run", p["run"], "--grace", "2")
        self.assertFalse(hl.same_process(cli["pid"], cli["start"], os.getuid()))

    def test_a_turn_that_outlives_its_interrupt_has_exited(self):
        (self.bin / "codex").write_text("#!/bin/bash\ntrap '' INT\nprintf '%s\\n' '{\"type\":\"thread.started\",\"thread_id\":\""
                                        + CODEX_ID + "\"}'\nsleep 3\nprintf '%s\\n' '{\"type\":\"turn.completed\",\"usage\":{}}'\n")
        p, _ = self.spawn("codex")
        wait_until(lambda: self.describe(p["run"])["phase"] == "running", 10, "running")
        self.assertEqual(self.cli("interrupt", "--run", p["run"], "--wait", "0.2", code=1)["result"], "pause_failed")
        d = self.settled(p["run"])
        self.assertEqual((d["phase"], d["exit_code"], d["result"]["status"]), ("exited", 0, "exited"))

    def test_interrupt_of_a_cli_that_just_exited(self):
        p, _ = self.spawn("claude", mode="child")
        wait_until(lambda: self.describe(p["run"])["descendants"], 10, "child enrolled")

        def exits_first(pid, start, uid, sig, protect):
            os.kill(pid, signal.SIGINT)
            wait_until(lambda: not hl.same_process(pid, start, uid), 10, "the CLI to exit")
            return "gone"
        with unittest.mock.patch.object(hl, "signal_verified", exits_first), self.assertRaises(hl.Fail) as e:
            hl.interrupt(types.SimpleNamespace(root=str(self.root), run=p["run"], wait=5))
        self.assertEqual(e.exception.code, hl.EX_NOTRUN)

    def test_nothing_is_closed_while_ps_fails(self):
        p, _ = self.spawn("codex", mode="ignore-int")
        wait_until(lambda: self.describe(p["run"])["phase"] == "running", 10, "running")
        cli = self.describe(p["run"])["cli"]
        a = types.SimpleNamespace(root=str(self.root), run=p["run"], grace=1, reap=1, keep=None, wait=1)
        for how in ({"side_effect": BlockingIOError(35, "no more processes")},
                    {"return_value": subprocess.CompletedProcess([], 1, b"", b"")}):
            for act in (hl.close_run, hl.interrupt):
                with unittest.mock.patch.object(hl.subprocess, "run", **how), self.assertRaises(hl.Fail):
                    act(a)
        self.assertTrue(hl.same_process(cli["pid"], cli["start"], os.getuid()))
        self.assertNotEqual(self.describe(p["run"])["phase"], "closed")
        self.cli("close", "--run", p["run"], "--grace", "2")
        self.assertFalse(hl.same_process(cli["pid"], cli["start"], os.getuid()))

    def test_abort_is_one_step(self):
        q = self.cli("prepare", "--agent", "codex", "--brief", "handoffs/briefs/2026-11-30-task.md", "--prompt", "x")
        real, held = hl.cancel_locked, []

        def cancel(run, *args):
            try:
                with hl.lifecycle_lock(run.dir, timeout=0):
                    held.append(False)
            except hl.Fail:
                held.append(True)
            return real(run, *args)
        with unittest.mock.patch.object(hl, "cancel_locked", cancel), contextlib.redirect_stdout(io.StringIO()):
            hl.abort(types.SimpleNamespace(root=str(self.root), run=q["run"], generation=q["generation"]))
        self.assertEqual(held, [True], "nothing can start between the check and the cancelling")
        self.assertEqual(self.describe(q["run"])["phase"], "closed")

    def test_interrupt_reaches_a_shell_cli(self):
        # a shell can't trap a signal ignored when it started: the supervisor's own SIGINT
        # ignore must not pass to the CLI
        (self.bin / "codex").write_text("#!/bin/bash\nprintf '%s\\n' '{\"type\":\"thread.started\",\"thread_id\":\""
                                        + CODEX_ID + "\"}'\ntrap 'kill $c; exit 130' INT\nsleep 30 & c=$!\nwait $c\n")
        p, _ = self.spawn("codex")
        wait_until(lambda: self.describe(p["run"])["descendants"], 10, "sleep enrolled")
        self.assertEqual(self.cli("interrupt", "--run", p["run"])["result"], "paused")
        d = self.settled(p["run"])
        self.assertEqual((d["phase"], d["exit_code"]), ("interrupted", 130))

    def test_close_reap_and_strangers(self):
        p, _ = self.spawn("codex", mode="leave-child-ignore-term")
        d = self.settled(p["run"])
        child = self.children()[0]
        self.assertEqual([x["pid"] for x in d["descendants"]], [child])
        mismatch, stranger = self.sentinel(), self.sentinel()
        f = self.rundir(p["run"]) / "invocations/1/processes.json"
        pr = json.loads(f.read_text())
        pr["procs"].append({"pid": mismatch.pid, "start": "Thu_Jan_01_00:00:00_1970", "uid": os.getuid(),
                            "ppid": 1, "depth": 1})
        f.write_text(json.dumps(pr))
        r = self.cli("close", "--run", p["run"], "--grace", "0.5", "--reap", "0", code=1)
        self.assertEqual([x["pid"] for x in r["remaining"]], [child])
        self.assertEqual(self.describe(p["run"])["phase"], "closing")
        self.assertTrue(hl.proc_info(child))
        self.cli("prepare", "--run", p["run"], "--prompt", "x", code=4)
        r = self.cli("close", "--run", p["run"], "--grace", "0.5", "--reap", "1")
        self.assertIsNone(hl.proc_info(child))
        for s in (mismatch, stranger):
            self.assertIsNone(s.poll(), "a process that isn't the run's was signaled")
        self.assertEqual(self.describe(p["run"])["phase"], "closed")
        self.assertEqual(self.cli("close", "--run", p["run"])["already"], True)
        self.assertTrue((self.rundir(p["run"]) / "invocations/1/stdout.jsonl").exists())
        self.assertIn("run closed", self.cli("read", "--run", p["run"], "--lines", "1"))
        self.assertEqual(self.cli("list")["runs"], [])

    def test_close_keep_declared(self):
        p, _ = self.spawn("codex", mode="children")
        d = wait_until(lambda: (lambda d: d if len(d["descendants"]) == 2 else None)(self.describe(p["run"])),
                       10, "both children enrolled")
        kept, other = d["descendants"]
        child = kept["pid"]
        stranger = self.sentinel()
        for bad in ("12", "x:Mon", "1:Mon", "%d:" % child, "%d:a b" % child):
            self.cli("close", "--run", p["run"], "--keep", bad, code=2)
        self.assertEqual(self.describe(p["run"])["phase"], "running")
        r = self.cli("close", "--run", p["run"], "--grace", "3", "--keep", "%d:%s" % (child, kept["start"]),
                     "--keep", "%d:%s" % (d["cli"]["pid"], d["cli"]["start"]))    # never spares the CLI
        self.assertEqual([x["pid"] for x in r["kept"]], [child])
        self.assertTrue(hl.same_process(child, kept["start"], os.getuid()))
        for x in (d["cli"], d["supervisor"]):
            self.assertFalse(hl.same_process(x["pid"], x["start"], os.getuid()))
        self.assertFalse(hl.same_process(other["pid"], other["start"], os.getuid()))   # not declared: stopped
        self.assertIsNone(stranger.poll())
        self.assertEqual(self.describe(p["run"])["phase"], "closed")
        self.assertIn("kept %d" % child, self.cli("read", "--run", p["run"], "--lines", "5"))

    def test_close_running_and_starting(self):
        p, _ = self.spawn("opencode", mode="child")
        wait_until(lambda: self.describe(p["run"])["descendants"], 10, "child enrolled")
        d = self.describe(p["run"])
        self.cli("close", "--run", p["run"], "--grace", "3")
        for x in [d["cli"], d["supervisor"]] + d["descendants"]:
            self.assertFalse(hl.same_process(x["pid"], x["start"], os.getuid()))
        d = self.describe(p["run"])
        self.assertEqual(d["phase"], "closed")
        self.assertEqual([e["kind"] for e in self.events()][-1], "ended")
        q = self.cli("prepare", "--agent", "claude", "--brief", "handoffs/briefs/2026-11-30-task.md", "--prompt", "x")
        self.cli("close", "--run", q["run"])
        self.assertFalse(hl.same_process(q["supervisor_pid"], q["supervisor_start"], os.getuid()))
        self.cli("activate", "--run", q["run"], "--generation", q["generation"], code=1)
        self.assertEqual([c["agent"] for c in self.calls()], ["opencode"])

    def test_active_time(self):
        p, _ = self.spawn("claude", mode="sleep")
        wait_until(lambda: (self.describe(p["run"])["active_sec"] or 0) >= 1, 10, "active time")
        t1 = self.describe(p["run"])["active_sec_total"]
        time.sleep(1.2)
        t2 = self.describe(p["run"])["active_sec_total"]
        self.assertGreater(t2, t1)
        (self.fake / "release").write_text("")
        d = self.settled(p["run"])
        t3 = d["active_sec_total"]
        time.sleep(1.2)
        self.assertEqual(self.describe(p["run"])["active_sec_total"], t3)        # exited time costs nothing
        self.assertGreaterEqual(t3, t2)
        res = json.loads((self.rundir(p["run"]) / "invocations/1/result.json").read_text())
        self.assertAlmostEqual(res["active_sec"], t3, places=2)

    def test_unsafe_state_refused(self):
        p, _ = self.spawn("codex")
        self.settled(p["run"])
        rd = self.rundir(p["run"])
        for args in (("describe", "--run", "hl-zz"), ("describe", "--run", "hl-0123456789abcdef"),
                     ("close", "--run", "../" + p["run"])):
            self.assertEqual(self.cli(*args, code=2)["error"], "invalid")
        cur = json.loads((rd / "current.json").read_text())
        (rd / "current.json").write_text(json.dumps(dict(cur, root="/elsewhere")))
        self.cli("close", "--run", p["run"], code=2)
        (rd / "current.json").write_text("{corrupt")
        self.cli("close", "--run", p["run"], code=2)
        (rd / "current.json").write_text(json.dumps(dict(cur, schema=2)))
        self.cli("describe", "--run", p["run"], code=2)
        (rd / "real.json").write_text(json.dumps(cur))
        (rd / "current.json").unlink()
        os.symlink(str(rd / "real.json"), str(rd / "current.json"))
        self.cli("close", "--run", p["run"], code=2)
        other = self.tmp / "elsewhere"
        shutil.copytree(str(rd), str(other))
        shutil.rmtree(str(rd))
        os.symlink(str(other), str(rd))
        self.cli("describe", "--run", p["run"], code=2)
        self.cli("read", "--run", p["run"], code=2)
        self.assertEqual(self.cli("list")["runs"], [])

    def test_list_and_read(self):
        p, _ = self.spawn("agy")
        self.settled(p["run"])
        runs = self.cli("list")["runs"]
        self.assertEqual([(r["run"], r["phase"]) for r in runs], [(p["run"], "exited")])
        lines = self.cli("read", "--run", p["run"], "--lines", "3").splitlines()
        self.assertEqual(len(lines), 3)
        self.assertIn("exited 0", lines[-1])

    def test_jobs(self):
        j = self.cli("job-start", "--name", "jarvis-watch", "--command", "echo started; sleep 30 & sleep 30; wait")
        self.assertTrue(hl.JOB_RE.match(j["job"]))
        self.assertEqual([x["job"] for x in self.cli("list")["jobs"]], [j["job"]])
        wait_until(lambda: "started" in Path(j["log"]).read_text(), 10, "job output")
        table = hl.ps_table()
        kids = [pid for pid, i in table.items() if i["ppid"] == j["pid"]]
        self.assertTrue(kids)
        sent = self.sentinel()
        r = self.cli("job-stop", "--job", j["job"], "--grace", "2")
        self.assertTrue(r["stopped"])
        self.assertFalse(hl.same_process(j["pid"], j["start"], os.getuid()))
        for k in kids:
            self.assertNotEqual(hl.lstart_of(k), table[k]["start"])
        self.assertIsNone(sent.poll())
        self.assertEqual(self.cli("list")["jobs"], [])
        self.cli("job-stop", "--job", "jb-nothere", code=2)
        self.cli("job-start", "--name", "../x", "--command", "true", code=2)
        self.assertEqual(stat.S_IMODE(Path(j["log"]).stat().st_mode), 0o600)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # -I left it off
    import partest
    partest.main()
