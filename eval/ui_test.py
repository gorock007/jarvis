"""Offline unit and HTTP integration tests for handoffs/bin/jarvis-ui.py.

Tests agy and Claude Code JSONL parsing, OPEN.md + handoff + quota parsing,
transcript auto-discovery, localhost HTTP/SSE server lifecycle, token auth,
CSRF protection, fake jarvis-bin send invocation, and XSS-safe markdown.

  python3 -I -B eval/ui_test.py -v
  /usr/bin/python3 -I -B eval/ui_test.py -v
"""
from http.client import HTTPConnection
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE.parent / "plugins/jarvis/skills/setup/templates"
SCRIPT = TEMPLATES / "handoffs/bin/jarvis-ui.py"
BASH = os.environ.get("CORE_TEST_BASH") or shutil.which("bash") or "/bin/bash"


def _load_ui_module():
    spec = importlib.util.spec_from_file_location("jarvis_ui", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


UI = _load_ui_module()


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _write_jsonl(path: Path, rows, trailing_raw: str = "") -> Path:
    lines = [json.dumps(r, ensure_ascii=False) for r in rows]
    body = "\n".join(lines) + ("\n" if lines else "") + trailing_raw
    return _write(path, body)


class TestAgyParsing(unittest.TestCase):
    def test_agy_full_turn_watcher_tools_tokens_and_corrupt_tail(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "transcript.jsonl"
            _write_jsonl(
                p,
                [
                    {
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "created_at": "2026-12-14T03:00:00Z",
                        "content": "<USER_REQUEST>\nCheck status please\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\ntime\n</ADDITIONAL_METADATA>",
                    },
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-14T03:00:01Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 12000,
                        "cache_read_tokens": 30000,
                        "output_tokens": 120,
                        "tool_calls": [
                            {"name": "read_file", "args": {"Path": '"/tmp/demo/handoffs/OPEN.md"'}},
                            {"name": "run_command", "args": {"CommandLine": '"git status"', "toolSummary": '"Git status check"'}},
                            {"name": "search_web", "args": {"query": "python stdlib http server"}},
                        ],
                    },
                    {
                        "step_index": 2,
                        "type": "GENERIC",
                        "created_at": "2026-12-14T03:00:02Z",
                        "content": "raw tool output should not become a bubble",
                    },
                    {
                        "step_index": 3,
                        "type": "SYSTEM_MESSAGE",
                        "created_at": "2026-12-14T03:00:03Z",
                        "content": "system note ignored",
                    },
                    {
                        "step_index": 4,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-14T03:00:04Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 2000,
                        "cache_read_tokens": 42000,
                        "output_tokens": 250,
                        "content": "All clear — 1 worker running.",
                    },
                    {
                        "step_index": 5,
                        "type": "USER_INPUT",
                        "created_at": "2026-12-14T03:05:00Z",
                        "content": "[jarvis watch] new handoff: handoffs/2026-12-14-1200-demo.md",
                    },
                    {
                        "step_index": 6,
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-14T03:05:05Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 500,
                        "cache_read_tokens": 44000,
                        "output_tokens": 90,
                        "content": "Reviewing the handoff now.",
                    },
                ],
                trailing_raw='{"step_index":7,"type":"PLANNER_RESPONSE","content":"partial...',
            )
            res = UI.parse_agy_transcript(p)
            self.assertEqual(res["format"], "agy")
            self.assertFalse(res["working"])
            self.assertEqual(res["model"], "gemini-4-neon-high")
            self.assertEqual(res["context_used"], 44500)
            self.assertEqual(res["context_limit"], 1_000_000)

            msgs = res["messages"]
            self.assertEqual([m["kind"] for m in msgs], ["user", "assistant", "watcher", "assistant"])
            self.assertEqual(msgs[0]["text"], "Check status please")
            self.assertEqual(msgs[1]["text"], "All clear — 1 worker running.")
            self.assertEqual(len(msgs[1]["tools"]), 3)
            self.assertEqual(msgs[1]["tools"][0]["summary"], "Read OPEN.md")
            self.assertEqual(msgs[1]["tools"][1]["summary"], "Git status check")
            self.assertIn("python stdlib", msgs[1]["tools"][2]["summary"])
            self.assertEqual(msgs[1]["tools_summary"], "Checked 1 file · Ran 1 command · 1 search")
            self.assertEqual(msgs[1]["usage"]["context_tokens"], 44000)
            self.assertEqual(msgs[2]["kind"], "watcher")
            self.assertTrue(msgs[2]["text"].startswith("[jarvis watch]"))

    def test_agy_working_state_and_message_cap(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "t.jsonl"
            _write_jsonl(
                p,
                [
                    {"step_index": 0, "type": "USER_INPUT", "content": "One"},
                    {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Reply 1"},
                    {"step_index": 2, "type": "USER_INPUT", "content": "Two"},
                    {
                        "step_index": 3,
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"name": "edit_file", "args": {"Path": "/repo/app.py"}}],
                    },
                ],
            )
            res = UI.parse_agy_transcript(p, max_messages=2)
            self.assertTrue(res["working"])
            self.assertEqual(len(res["messages"]), 2)
            self.assertEqual(res["messages"][-1]["text"], "Two")
            self.assertEqual(res["active_tools_summary"], "Edited 1 file")


class TestClaudeParsing(unittest.TestCase):
    def test_claude_transcript_tools_tool_result_and_usage(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "claude.jsonl"
            _write_jsonl(
                p,
                [
                    {
                        "type": "user",
                        "uuid": "u-1",
                        "timestamp": "2026-12-14T04:00:00Z",
                        "message": {"role": "user", "content": "Summarize recent changes"},
                    },
                    {
                        "type": "assistant",
                        "uuid": "a-1",
                        "timestamp": "2026-12-14T04:00:02Z",
                        "message": {
                            "role": "assistant",
                            "model": "claude-opus-5-5",
                            "usage": {
                                "input_tokens": 1000,
                                "cache_creation_input_tokens": 4000,
                                "cache_read_input_tokens": 37000,
                                "output_tokens": 80,
                            },
                            "content": [
                                {"type": "tool_use", "id": "tu-1", "name": "Read", "input": {"file_path": "/repo/handoffs/OPEN.md"}},
                                {"type": "tool_use", "id": "tu-2", "name": "Bash", "input": {"command": "git log -n 5", "description": "Check recent commits"}},
                            ],
                        },
                    },
                    {
                        "type": "user",
                        "uuid": "u-tr",
                        "timestamp": "2026-12-14T04:00:03Z",
                        "message": {
                            "role": "user",
                            "content": [
                                {"type": "tool_result", "tool_use_id": "tu-1", "content": "OPEN.md contents"},
                                {"type": "tool_result", "tool_use_id": "tu-2", "content": "commit abc"},
                            ],
                        },
                    },
                    {
                        "type": "assistant",
                        "uuid": "a-2",
                        "timestamp": "2026-12-14T04:00:05Z",
                        "message": {
                            "role": "assistant",
                            "model": "claude-opus-5-5",
                            "usage": {
                                "input_tokens": 1200,
                                "cache_creation_input_tokens": 800,
                                "cache_read_input_tokens": 40000,
                                "output_tokens": 140,
                            },
                            "content": [{"type": "text", "text": "Here is the summary."}],
                        },
                    },
                    {
                        "type": "user",
                        "uuid": "u-w",
                        "timestamp": "2026-12-14T04:05:00Z",
                        "message": {
                            "role": "user",
                            "content": [{"type": "text", "text": "[jarvis watch] worker idle 15m"}],
                        },
                    },
                ],
                trailing_raw='{"type":"assistant","message":{"content":[',
            )
            res = UI.parse_claude_transcript(p)
            self.assertEqual(res["format"], "claude")
            self.assertTrue(res["working"])  # trailing watcher prompt has no reply yet
            self.assertEqual(res["context_used"], 42000)
            self.assertEqual(res["context_limit"], 200_000)
            msgs = res["messages"]
            # Pure tool_result user turn must be filtered out
            self.assertEqual([m["kind"] for m in msgs], ["user", "assistant", "watcher"])
            self.assertEqual(len(msgs[1]["tools"]), 2)
            self.assertEqual(msgs[1]["tools"][0]["summary"], "Read OPEN.md")
            self.assertEqual(msgs[1]["tools"][1]["summary"], "Check recent commits")
            self.assertEqual(msgs[1]["tools_summary"], "Checked 1 file · Ran 1 command")
            self.assertEqual(msgs[1]["usage"]["context_tokens"], 42000)


class TestOpenMdHandoffsAndDiscovery(unittest.TestCase):
    def test_open_md_handoffs_and_quota(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "demo-repo"
            home = Path(td) / "jarvis-home"
            _write(
                repo / "handoffs/OPEN.md",
                """# Open items

Jarvis session: term-abc-123 · agy/gemini-4-neon-high
Usage band: amber (Claude: 5h 64% used, 14:19)

## Questions for the user
- 2026-12-14 · ui-proto · Q1 Ship light and dark mode?
<!-- comment line ignored -->

## Running workers
- 2026-12-14 14:20 · agy/gemini-4-neon-high · term w-term-1 · handoffs/briefs/2026-12-14-1420-demo.md
- 2026-12-14 14:10 · claude/claude-sonnet-5-5 medium · term w-term-2 · handoffs/briefs/2026-12-14-1410-fix.md

## Waiting on Jarvis
- handoff to review: handoffs/2026-12-14-1400-done.md
""",
            )
            _write(repo / "handoffs/JARVIS.md", "# Ignored\n")
            _write(repo / "handoffs/LESSONS.md", "# Ignored\n")
            _write(repo / "handoffs/TEMPLATE.md", "# Ignored template\nstatus: done\n")
            _write(
                repo / "handoffs/2026-12-14-1400-done.md",
                """# Demo feature handoff
status: done
agent: agy gemini-4-neon-high
brief: handoffs/briefs/2026-12-14-1300-demo.md
## What changed
- Added local HTTP server
- Added SSE live updates
- Added dark/light editorial UI
- Fourth bullet omitted from preview
""",
            )
            now_s = int(time.time())
            _write(
                home / "agy-quota.json",
                json.dumps({
                    "schema": 1,
                    "ts": now_s - 120,
                    "gemini": {
                        "five_hour": {"remaining_pct": 74, "resets": None},
                        "weekly": {"remaining_pct": 88, "resets": None},
                    },
                }),
            )
            _write(
                home / "usage.json",
                json.dumps({
                    "ts": now_s - 60,
                    "five_hour": {"used_percentage": 35, "resets_at": now_s + 7200},
                }),
            )

            open_info = UI.parse_open_md(repo / "handoffs/OPEN.md")
            self.assertEqual(open_info["terminal"], "term-abc-123")
            self.assertEqual(open_info["agent"], "agy")
            self.assertEqual(open_info["model"], "gemini-4-neon-high")
            self.assertEqual(open_info["usage_band"], "amber")
            self.assertEqual(len(open_info["questions"]), 1)
            self.assertEqual(open_info["questions"][0]["slug"], "ui-proto")
            self.assertEqual(len(open_info["workers"]), 2)
            self.assertEqual(open_info["workers"][0]["terminal"], "w-term-1")
            self.assertEqual(open_info["workers"][1]["effort"], "medium")
            self.assertEqual(len(open_info["waiting"]), 1)

            handoffs = UI.scan_handoffs(repo / "handoffs")
            self.assertEqual(len(handoffs), 1)
            self.assertEqual(handoffs[0]["title"], "Demo feature handoff")
            self.assertEqual(handoffs[0]["status"], "done")
            self.assertEqual(len(handoffs[0]["what_changed"]), 3)

            quota = UI.read_quota(home, repo / "handoffs/.jarvis", now_s=now_s)
            self.assertEqual(quota["agy"]["band"], "green")
            self.assertEqual(quota["agy"]["five_hour"]["remaining_pct"], 74)
            self.assertEqual(quota["claude"]["five_hour_used_pct"], 35)

            # Corrupt quota files must never crash
            _write(home / "agy-quota.json", "{corrupt")
            _write(home / "usage.json", "not json")
            quota_bad = UI.read_quota(home, repo / "handoffs/.jarvis", now_s=now_s)
            self.assertIsNone(quota_bad["agy"])
            self.assertIsNone(quota_bad["claude"])

    def test_transcript_auto_discovery_agy_and_claude(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "alpha-proj"
            brain = Path(td) / "brain"
            _write(repo / "handoffs/OPEN.md", "Jarvis session: t1\n")
            _write(repo / "handoffs/jarvis.conf", "JARVIS_LEAD_AGENT=agy\n")

            lead_t = brain / "00000000-0000-0000-0000-000000000001/.system_generated/logs/transcript.jsonl"
            worker_t = brain / "00000000-0000-0000-0000-000000000002/.system_generated/logs/transcript_full.jsonl"
            _write_jsonl(lead_t, [{"step_index": 0, "type": "USER_INPUT", "content": "Review alpha-proj handoffs/OPEN.md"}])
            # Make worker newer; discovery must still prefer the non-worker lead transcript
            time.sleep(0.02)
            _write_jsonl(worker_t, [{"step_index": 0, "type": "USER_INPUT", "content": "You are a Jarvis worker. Read AGENTS.md in alpha-proj."}])

            open_info = UI.parse_open_md(repo / "handoffs/OPEN.md")
            conf = UI.parse_conf(repo)
            found, fmt = UI.discover_transcript(repo, None, brain, open_info, conf)
            self.assertEqual(found, lead_t)
            self.assertEqual(fmt, "agy")

            # Claude Code discovery via session.json
            _write(repo / "handoffs/jarvis.conf", "JARVIS_LEAD_AGENT=claude\n")
            cc_t = Path(td) / "cc-session.jsonl"
            _write_jsonl(cc_t, [{"type": "user", "message": {"role": "user", "content": "Hi"}}])
            _write(repo / "handoffs/.jarvis/session.json", json.dumps({"transcript_path": str(cc_t)}))
            found_cc, fmt_cc = UI.discover_transcript(repo, None, brain, open_info, UI.parse_conf(repo))
            self.assertEqual(found_cc, cc_t)
            self.assertEqual(fmt_cc, "claude")


class TestHTTPServerAndSecurity(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.repo = self.root / "demo-repo"
        self.brain = self.root / "brain"
        self.home = self.root / "jarvis-home"
        self.send_log = self.root / "send-argv.json"
        self.rex_log = self.root / "rex-argv.json"
        self.rex_calls_log = self.root / "rex-calls.jsonl"
        self.fake_jarvis = self.root / "fake-jarvis"
        self.fake_rex = self.root / "fake-rex"
        self.transcript = self.root / "live.jsonl"

        _write(
            self.repo / "handoffs/OPEN.md",
            "Jarvis session: term-live-42 · agy/gemini-4-neon-high\n\n"
            "## Running workers\n"
            "- 2026-12-14 14:20 · agy/gemini-4-neon-high · term w-term-1 · handoffs/briefs/2026-12-14-1420-demo.md\n",
        )
        _write(self.repo / "handoffs/TEMPLATE.md", "# Template\nstatus: done\n")
        self.handoff_name = "2026-12-14-1425-demo.md"
        self.handoff_path = _write(
            self.repo / "handoffs" / self.handoff_name,
            "# Demo handoff\nstatus: done\nagent: agy gemini-4-neon-high\n## What changed\n- Did thing\n",
        )
        _write_jsonl(
            self.transcript,
            [
                {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-14T05:00:00Z", "content": "Hello"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-14T05:00:01Z", "model": "gemini-4-neon-high", "content": "Hi there!"},
            ],
        )
        # Fake jarvis binary that records exact argv to JSON
        _write(
            self.fake_jarvis,
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"with open({str(self.send_log)!r}, 'w', encoding='utf-8') as f:\n"
            "    json.dump(sys.argv, f)\n",
        )
        os.chmod(self.fake_jarvis, os.stat(self.fake_jarvis).st_mode | stat.S_IXUSR)

        # Fake rex binary that records exact argv to JSON and JSONL, and supports capture
        _write(
            self.fake_rex,
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"with open({str(self.rex_log)!r}, 'w', encoding='utf-8') as f:\n"
            "    json.dump(sys.argv, f)\n"
            f"with open({str(self.rex_calls_log)!r}, 'a', encoding='utf-8') as f:\n"
            "    f.write(json.dumps(sys.argv) + '\\n')\n"
            "if len(sys.argv) >= 2 and sys.argv[1] == 'capture':\n"
            "    sys.stdout.write(\n"
            "        '<div style=\"font-family: monospace; white-space: pre;\" onclick=\"evil()\">'\n"
            "        '<span style=\"color: #61b581\">ready</span>'\n"
            "        '<script>alert(1)</script><img src=x onerror=alert(2)>'\n"
            "        '\\nline 2</div>'\n"
            "    )\n",
        )
        os.chmod(self.fake_rex, os.stat(self.fake_rex).st_mode | stat.S_IXUSR)

        self.token = "test-secret-token-123456"
        self.cfg = UI.UIConfig(
            repo_dir=self.repo,
            port=0,
            transcript=self.transcript,
            agy_brain_dir=self.brain,
            jarvis_home=self.home,
            jarvis_bin=self.fake_jarvis,
            rex_bin=str(self.fake_rex),
            token=self.token,
            quota_refresh=False,
        )
        self.server = UI.create_server(self.cfg, poll_interval=0.1)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.port = self.server.bound_port

    def tearDown(self):
        self.server.stop()
        self.thread.join(timeout=3.0)
        self.assertFalse(self.thread.is_alive(), "server thread did not exit cleanly")
        self.td.cleanup()

    def _req(self, method: str, path: str, headers=None, body: bytes = b""):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def test_auth_cookie_redirect_and_headers(self):
        # 1. Unauthorized requests get 403
        st, _, _ = self._req("GET", "/")
        self.assertEqual(st, 403)
        st, _, _ = self._req("GET", "/api/state")
        self.assertEqual(st, 403)
        st, _, _ = self._req("GET", "/?token=wrong-token")
        self.assertEqual(st, 403)

        # 2. Valid ?token= redirects 302 to / and sets HttpOnly SameSite=Strict cookie
        st, hdrs, _ = self._req("GET", f"/?token={self.token}")
        self.assertEqual(st, 302)
        self.assertEqual(hdrs.get("Location"), "/")
        cookie_hdr = hdrs.get("Set-Cookie", "")
        self.assertIn(f"jarvis_ui_token={self.token}", cookie_hdr)
        self.assertIn("HttpOnly", cookie_hdr)
        self.assertIn("SameSite=Strict", cookie_hdr)

        # 3. GET / with cookie returns 200 HTML + strict CSP + nosniff
        st, hdrs, body = self._req("GET", "/", headers={"Cookie": f"jarvis_ui_token={self.token}"})
        self.assertEqual(st, 200)
        self.assertIn("frame-ancestors 'none'", hdrs.get("Content-Security-Policy", ""))
        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
        self.assertIn(b"Jarvis", body)

        # 4. GET /api/state works with both X-Jarvis-Token and Cookie
        st, _, data = self._req("GET", "/api/state", headers={"X-Jarvis-Token": self.token})
        self.assertEqual(st, 200)
        payload = json.loads(data.decode("utf-8"))
        for key in (
            "repo", "lead", "context", "quota", "workers", "questions",
            "handoffs", "working", "messages", "transcript_source", "rex_available", "updated_at",
        ):
            self.assertIn(key, payload)
        self.assertEqual(payload["lead"]["terminal"], "term-live-42")
        self.assertTrue(payload["rex_available"])
        self.assertEqual([h["name"] for h in payload["handoffs"]], [self.handoff_name])
        self.assertEqual(len(payload["messages"]), 2)

        st2, _, _ = self._req("GET", "/api/state", headers={"Cookie": f"jarvis_ui_token={self.token}"})
        self.assertEqual(st2, 200)

    def test_csrf_and_post_send_exact_argv(self):
        base_hdrs = {
            "X-Jarvis-Token": self.token,
            "Content-Type": "application/json",
        }
        payload = json.dumps({"text": "Ship it $(echo safe) 'quoted'"}).encode("utf-8")

        # Reject mismatched Origin
        st, _, _ = self._req(
            "POST",
            "/api/send",
            headers={**base_hdrs, "Origin": "http://evil.example:9999"},
            body=payload,
        )
        self.assertEqual(st, 403)

        # Reject cross-site Sec-Fetch-Site
        st, _, _ = self._req(
            "POST",
            "/api/send",
            headers={**base_hdrs, "Origin": f"http://127.0.0.1:{self.port}", "Sec-Fetch-Site": "cross-site"},
            body=payload,
        )
        self.assertEqual(st, 403)
        self.assertFalse(self.send_log.exists())

        # Reject empty or oversized payload
        st, _, _ = self._req("POST", "/api/send", headers=base_hdrs, body=json.dumps({"text": "   "}).encode())
        self.assertEqual(st, 400)
        st, _, _ = self._req("POST", "/api/send", headers=base_hdrs, body=json.dumps({"text": "a" * 16385}).encode())
        self.assertEqual(st, 400)

        # Valid same-origin POST invokes fake jarvis-bin with exact argv (no shell)
        st, _, data = self._req(
            "POST",
            "/api/send",
            headers={
                **base_hdrs,
                "Origin": f"http://127.0.0.1:{self.port}",
                "Sec-Fetch-Site": "same-origin",
            },
            body=payload,
        )
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(data.decode("utf-8"))["ok"])
        recorded = json.loads(self.send_log.read_text(encoding="utf-8"))
        self.assertEqual(
            recorded,
            [str(self.fake_jarvis.resolve()), "send", "term-live-42", "Ship it $(echo safe) 'quoted'"],
        )

        # Reject when OPEN.md has no active terminal (external)
        _write(self.repo / "handoffs/OPEN.md", "Jarvis session: external · agy/gemini-4-neon-high\n")
        st, _, _ = self._req("POST", "/api/send", headers=base_hdrs, body=payload)
        self.assertEqual(st, 400)

    def test_action_auth_csrf_and_rejections(self):
        base_hdrs = {
            "X-Jarvis-Token": self.token,
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{self.port}",
            "Sec-Fetch-Site": "same-origin",
        }
        body_diff = json.dumps({"action": "open_diff"}).encode("utf-8")

        # Auth required (403)
        st, _, _ = self._req(
            "POST",
            "/api/action",
            headers={"Content-Type": "application/json"},
            body=body_diff,
        )
        self.assertEqual(st, 403)

        # CSRF: bad Origin (403)
        st, _, _ = self._req(
            "POST",
            "/api/action",
            headers={**base_hdrs, "Origin": "http://evil.example:9999"},
            body=body_diff,
        )
        self.assertEqual(st, 403)

        # CSRF: cross-site Sec-Fetch-Site (403)
        st, _, _ = self._req(
            "POST",
            "/api/action",
            headers={**base_hdrs, "Sec-Fetch-Site": "cross-site"},
            body=body_diff,
        )
        self.assertEqual(st, 403)
        self.assertFalse(self.rex_log.exists())

        # Symlink inside handoffs/ escaping outside handoffs/ must be rejected
        outside = _write(self.root / "secret.md", "# Outside\nstatus: done\n")
        sym_handoff = self.repo / "handoffs" / "2026-12-14-1426-escape.md"
        sym_handoff.symlink_to(outside)

        bad_payloads = [
            {},
            {"action": "unknown_cmd"},
            {"action": "focus_worker"},
            {"action": "focus_worker", "terminal": "not-listed-term"},
            {"action": "open_handoff", "file": "../OPEN.md"},
            {"action": "open_handoff", "file": "sub/2026-12-14-1425-demo.md"},
            {"action": "open_handoff", "file": "TEMPLATE.md"},
            {"action": "open_handoff", "file": "OPEN.md"},
            {"action": "open_handoff", "file": "nonexistent.md"},
            {"action": "open_handoff", "file": sym_handoff.name},
            {"action": "ask_merge", "file": "../OPEN.md"},
            {"action": "ask_merge", "file": "TEMPLATE.md"},
            {"action": "ask_merge", "file": "nonexistent.md"},
            {"action": "ask_merge", "file": sym_handoff.name},
        ]
        for bad in bad_payloads:
            st, _, _ = self._req(
                "POST",
                "/api/action",
                headers=base_hdrs,
                body=json.dumps(bad).encode("utf-8"),
            )
            self.assertEqual(st, 400, f"expected 400 for {bad!r}, got {st}")

        self.assertFalse(self.rex_log.exists())
        self.assertFalse(self.send_log.exists())

        # focus_lead and ask_merge reject when OPEN.md has no active terminal
        _write(self.repo / "handoffs/OPEN.md", "Jarvis session: external · agy/gemini-4-neon-high\n")
        st, _, _ = self._req(
            "POST",
            "/api/action",
            headers=base_hdrs,
            body=json.dumps({"action": "focus_lead"}).encode("utf-8"),
        )
        self.assertEqual(st, 400)
        st, _, _ = self._req(
            "POST",
            "/api/action",
            headers=base_hdrs,
            body=json.dumps({"action": "ask_merge", "file": self.handoff_name}).encode("utf-8"),
        )
        self.assertEqual(st, 400)

    def test_action_happy_paths_and_subprocess_errors(self):
        hdrs = {
            "X-Jarvis-Token": self.token,
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{self.port}",
            "Sec-Fetch-Site": "same-origin",
        }

        # 1. focus_lead: focuses lead terminal and best-effort zooms it
        st, _, data = self._req("POST", "/api/action", headers=hdrs, body=json.dumps({"action": "focus_lead"}).encode())
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(data.decode())["ok"])
        rex_calls = [
            json.loads(line)
            for line in self.rex_calls_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(
            rex_calls[-2:],
            [
                [str(self.fake_rex), "focus", "term-live-42"],
                [str(self.fake_rex), "zoom", "term-live-42", "--on"],
            ],
        )

        # 2. focus_worker
        st, _, data = self._req(
            "POST",
            "/api/action",
            headers=hdrs,
            body=json.dumps({"action": "focus_worker", "terminal": "w-term-1"}).encode(),
        )
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(data.decode())["ok"])
        self.assertEqual(json.loads(self.rex_log.read_text()), [str(self.fake_rex), "focus", "w-term-1"])

        # 3. open_diff
        st, _, data = self._req("POST", "/api/action", headers=hdrs, body=json.dumps({"action": "open_diff"}).encode())
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(data.decode())["ok"])
        self.assertEqual(json.loads(self.rex_log.read_text()), [str(self.fake_rex), "do", "leaf_review_branch"])

        # 4. open_handoff
        st, _, data = self._req(
            "POST",
            "/api/action",
            headers=hdrs,
            body=json.dumps({"action": "open_handoff", "file": self.handoff_name}).encode(),
        )
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(data.decode())["ok"])
        self.assertEqual(
            json.loads(self.rex_log.read_text()),
            [str(self.fake_rex), "do", "leaf_open", f"target={self.handoff_path.resolve()}"],
        )

        # 5. ask_merge
        st, _, data = self._req(
            "POST",
            "/api/action",
            headers=hdrs,
            body=json.dumps({"action": "ask_merge", "file": self.handoff_name}).encode(),
        )
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(data.decode())["ok"])
        self.assertEqual(
            json.loads(self.send_log.read_text()),
            [
                str(self.fake_jarvis.resolve()),
                "send",
                "term-live-42",
                f"Please review and merge handoffs/{self.handoff_name}",
            ],
        )

        # 6. Non-zero exit from rex returns 502
        _write(self.fake_rex, f"#!{sys.executable}\nimport sys\nsys.stderr.write('boom\\n')\nsys.exit(2)\n")
        os.chmod(self.fake_rex, os.stat(self.fake_rex).st_mode | stat.S_IXUSR)
        st, _, data = self._req("POST", "/api/action", headers=hdrs, body=json.dumps({"action": "open_diff"}).encode())
        self.assertEqual(st, 502)
        err_body = json.loads(data.decode())
        self.assertFalse(err_body["ok"])
        self.assertIn("boom", err_body["error"])

        # 7. Missing rex_bin reports rex_available=False and returns 500 on action
        self.cfg.rex_bin = str(self.root / "no-such-rex")
        st_state, _, state_raw = self._req("GET", "/api/state", headers={"X-Jarvis-Token": self.token})
        self.assertEqual(st_state, 200)
        self.assertFalse(json.loads(state_raw.decode())["rex_available"])
        st, _, data = self._req("POST", "/api/action", headers=hdrs, body=json.dumps({"action": "open_diff"}).encode())
        self.assertEqual(st, 500)
        self.assertFalse(json.loads(data.decode())["ok"])

    def test_terminal_capture_endpoint_auth_allowlist_and_not_in_state(self):
        auth_hdr = {"X-Jarvis-Token": self.token}

        # 1. Unauthenticated returns 403 and never invokes rex
        st, _, _ = self._req("GET", "/api/terminal")
        self.assertEqual(st, 403)
        self.assertFalse(self.rex_calls_log.exists())

        # 2. /api/state must NEVER invoke rex capture
        st, _, _ = self._req("GET", "/api/state", headers=auth_hdr)
        self.assertEqual(st, 200)
        self.assertFalse(self.rex_calls_log.exists())

        # 3. Default target=lead captures lead terminal and sanitizes HTML
        st, _, data = self._req("GET", "/api/terminal", headers=auth_hdr)
        self.assertEqual(st, 200)
        body = json.loads(data.decode("utf-8"))
        self.assertTrue(body["ok"])
        self.assertEqual(body["target"], "lead")
        self.assertEqual(body["terminal"], "term-live-42")
        self.assertRegex(body["captured_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertEqual(
            json.loads(self.rex_log.read_text(encoding="utf-8")),
            [str(self.fake_rex), "capture", "-b", "term-live-42", "--format=html", "--trim"],
        )
        self.assertIn('<span style="color: #61b581">ready</span>', body["html"])
        self.assertIn("line 2", body["html"])
        self.assertNotIn("<script", body["html"].lower())
        self.assertNotIn("alert(1)", body["html"])
        self.assertNotIn("<img", body["html"].lower())
        self.assertNotIn("onclick", body["html"].lower())
        self.assertNotIn("onerror", body["html"].lower())

        # 4. Listed running worker target succeeds
        st, _, data = self._req("GET", "/api/terminal?target=w-term-1", headers=auth_hdr)
        self.assertEqual(st, 200)
        body_w = json.loads(data.decode("utf-8"))
        self.assertTrue(body_w["ok"])
        self.assertEqual(body_w["target"], "w-term-1")
        self.assertEqual(body_w["terminal"], "w-term-1")
        self.assertEqual(
            json.loads(self.rex_log.read_text(encoding="utf-8")),
            [str(self.fake_rex), "capture", "-b", "w-term-1", "--format=html", "--trim"],
        )

        # 5. Unlisted worker target is rejected with 400 (no rex invocation)
        calls_before = len(self.rex_calls_log.read_text(encoding="utf-8").splitlines())
        st, _, _ = self._req("GET", "/api/terminal?target=unlisted-term-99", headers=auth_hdr)
        self.assertEqual(st, 400)
        self.assertEqual(len(self.rex_calls_log.read_text(encoding="utf-8").splitlines()), calls_before)

        # 6. Non-zero rex capture returns 502
        _write(self.fake_rex, f"#!{sys.executable}\nimport sys\nsys.stderr.write('capture err\\n')\nsys.exit(3)\n")
        os.chmod(self.fake_rex, os.stat(self.fake_rex).st_mode | stat.S_IXUSR)
        st, _, data = self._req("GET", "/api/terminal?target=lead", headers=auth_hdr)
        self.assertEqual(st, 502)
        self.assertIn("capture err", json.loads(data.decode("utf-8"))["error"])

        # 7. Missing lead terminal returns 400
        _write(self.repo / "handoffs/OPEN.md", "Jarvis session: external · agy/gemini-4-neon-high\n")
        st, _, _ = self._req("GET", "/api/terminal?target=lead", headers=auth_hdr)
        self.assertEqual(st, 400)

    def test_action_send_key_allowlist_and_targets(self):
        hdrs = {
            "X-Jarvis-Token": self.token,
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{self.port}",
            "Sec-Fetch-Site": "same-origin",
        }

        # All allowlisted keys succeed on default lead target
        for key in ("enter", "esc", "ctrl+c", "up", "down", "tab", "shift+tab"):
            st, _, data = self._req(
                "POST",
                "/api/action",
                headers=hdrs,
                body=json.dumps({"action": "send_key", "key": key}).encode("utf-8"),
            )
            self.assertEqual(st, 200, f"expected 200 for key={key!r}")
            body = json.loads(data.decode("utf-8"))
            self.assertTrue(body["ok"])
            self.assertEqual(body["target"], "lead")
            self.assertEqual(body["terminal"], "term-live-42")
            self.assertEqual(
                json.loads(self.rex_log.read_text(encoding="utf-8")),
                [str(self.fake_rex), "send-key", "-b", "term-live-42", key],
            )

        # Listed worker target succeeds
        st, _, data = self._req(
            "POST",
            "/api/action",
            headers=hdrs,
            body=json.dumps({"action": "send_key", "key": "enter", "target": "w-term-1"}).encode("utf-8"),
        )
        self.assertEqual(st, 200)
        self.assertEqual(
            json.loads(self.rex_log.read_text(encoding="utf-8")),
            [str(self.fake_rex), "send-key", "-b", "w-term-1", "enter"],
        )

        # Disallowed keys and unlisted targets are rejected with 400 without invoking rex
        calls_before = len(self.rex_calls_log.read_text(encoding="utf-8").splitlines())
        for bad in (
            {"action": "send_key"},
            {"action": "send_key", "key": ""},
            {"action": "send_key", "key": "ctrl+d"},
            {"action": "send_key", "key": "a"},
            {"action": "send_key", "key": "enter; rm -rf /"},
            {"action": "send_key", "key": "enter", "target": "not-listed-worker"},
            {"action": "send_key", "key": "enter", "target": 123},
        ):
            st, _, _ = self._req("POST", "/api/action", headers=hdrs, body=json.dumps(bad).encode("utf-8"))
            self.assertEqual(st, 400, f"expected 400 for {bad!r}, got {st}")
        self.assertEqual(len(self.rex_calls_log.read_text(encoding="utf-8").splitlines()), calls_before)

        # Missing lead terminal returns 400
        _write(self.repo / "handoffs/OPEN.md", "Jarvis session: external · agy/gemini-4-neon-high\n")
        st, _, _ = self._req(
            "POST",
            "/api/action",
            headers=hdrs,
            body=json.dumps({"action": "send_key", "key": "enter"}).encode("utf-8"),
        )
        self.assertEqual(st, 400)

    def test_sse_delivers_initial_and_live_update_without_blocking(self):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/events", headers={"X-Jarvis-Token": self.token})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.getheader("Content-Type", ""))

            # Read initial event
            ev_name = resp.fp.readline().decode("utf-8").strip()
            ev_data = resp.fp.readline().decode("utf-8").strip()
            _ = resp.fp.readline()  # blank separator
            self.assertEqual(ev_name, "event: state")
            self.assertTrue(ev_data.startswith("data: "))
            first = json.loads(ev_data[len("data: "):])
            self.assertEqual(len(first["messages"]), 2)

            # While SSE is open, /api/state must still respond promptly (ThreadingHTTPServer)
            st, _, _ = self._req("GET", "/api/state", headers={"X-Jarvis-Token": self.token})
            self.assertEqual(st, 200)

            # Append a new turn and verify SSE pushes updated state
            with self.transcript.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"step_index": 2, "type": "USER_INPUT", "content": "Next step"}) + "\n")

            ev2_name = resp.fp.readline().decode("utf-8").strip()
            ev2_data = resp.fp.readline().decode("utf-8").strip()
            self.assertEqual(ev2_name, "event: state")
            second = json.loads(ev2_data[len("data: "):])
            self.assertEqual(len(second["messages"]), 3)
            self.assertTrue(second["working"])
        finally:
            conn.close()

    def test_sse_thread_exits_cleanly_on_server_stop(self):
        before = threading.active_count()
        srv = UI.create_server(self.cfg, poll_interval=0.1)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        conn = HTTPConnection("127.0.0.1", srv.bound_port, timeout=5)
        try:
            conn.request("GET", "/api/events", headers={"X-Jarvis-Token": self.token})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            _ = resp.fp.readline()
            _ = resp.fp.readline()
            _ = resp.fp.readline()
            # Stop server while SSE client is still connected
            srv.stop()
            t.join(timeout=3.0)
            self.assertFalse(t.is_alive())
        finally:
            conn.close()
        # Allow handler thread a brief moment to finish unwinding after shutdown_event
        deadline = time.monotonic() + 2.0
        while threading.active_count() > before and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertLessEqual(threading.active_count(), before)


    def test_open_file_action_confined_to_repo(self):
        hdrs = {
            "X-Jarvis-Token": self.token,
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{self.port}",
            "Sec-Fetch-Site": "same-origin",
        }
        doc = _write(self.repo / "docs/hosts.md", "# Hosts\n")
        _write(self.repo / ".git/HEAD", "ref: refs/heads/main\n")
        (self.repo / "docs/escape.md").symlink_to(_write(self.root / "outside.md", "secret\n"))

        st, _, data = self._req("GET", "/api/state", headers={"X-Jarvis-Token": self.token})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(data.decode())["repo"]["path"], str(self.repo.resolve()))

        for path_arg in ("docs/hosts.md", f"file://{self.repo.resolve()}/docs/hosts.md#L10-L20"):
            if self.rex_log.exists():
                self.rex_log.unlink()
            st, _, data = self._req(
                "POST", "/api/action", headers=hdrs,
                body=json.dumps({"action": "open_file", "path": path_arg}).encode(),
            )
            self.assertEqual(st, 200, path_arg)
            self.assertEqual(json.loads(data.decode())["path"], "docs/hosts.md")
            self.assertEqual(
                json.loads(self.rex_log.read_text()),
                [str(self.fake_rex), "do", "leaf_open", f"target={doc.resolve()}"],
            )

        self.rex_log.unlink()
        for bad in (
            "../outside.md",
            "docs/../../outside.md",
            str(self.root / "outside.md"),
            f"file://{self.root}/outside.md",
            "docs/escape.md",
            ".git/HEAD",
            "docs/missing.md",
            "docs",
            "-rf",
            "",
            None,
            "docs/hosts.md\x00",
        ):
            st, _, _ = self._req(
                "POST", "/api/action", headers=hdrs,
                body=json.dumps({"action": "open_file", "path": bad}).encode(),
            )
            self.assertEqual(st, 400, f"expected 400 for {bad!r}")
        self.assertFalse(self.rex_log.exists())


class TestResolveAllowedRepoFile(unittest.TestCase):
    def test_accepts_repo_files_and_rejects_escapes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            target = _write(repo / "src/app.py", "print(1)\n")
            spaced = _write(repo / "docs/a b.md", "x\n")
            _write(repo / ".git/config", "[core]\n")
            outside = _write(root / "outside.txt", "secret\n")
            (repo / "link-out.txt").symlink_to(outside)
            (repo / "link-git").symlink_to(repo / ".git/config")
            (repo / "link-in.py").symlink_to(target)
            real = repo.resolve()

            for ok_arg, want in (
                ("src/app.py", target),
                ("./src/app.py", target),
                (f"{real}/src/app.py", target),
                (f"file://{real}/src/app.py#L10-L20", target),
                (f"file://localhost{real}/src/app.py#L3", target),
                (f"file://{real}/docs/a%20b.md", spaced),
                ("link-in.py", target),
            ):
                got, err = UI._resolve_allowed_repo_file(repo, ok_arg)
                self.assertIsNone(err, ok_arg)
                self.assertEqual(got, want.resolve(), ok_arg)

            for bad_arg in (
                None, 7, "", "   ", "-x", "a\x00b", "../outside.txt", "src/../../outside.txt",
                str(outside), f"file://{outside}", "file://src/app.py", "link-out.txt", "link-git",
                ".git/config", ".git", "src", "src/missing.py",
            ):
                got, err = UI._resolve_allowed_repo_file(repo, bad_arg)
                self.assertIsNone(got, repr(bad_arg))
                self.assertTrue(err, repr(bad_arg))


class TestCLIAndShutdown(unittest.TestCase):
    def test_open_in_rex_exact_argv_and_missing_warning(self):
        with tempfile.TemporaryDirectory() as td:
            bin_dir = Path(td) / "bin"
            log_path = Path(td) / "rex-argv.json"
            fake_rex = bin_dir / "rex"
            _write(
                fake_rex,
                f"#!{sys.executable}\n"
                "import json, sys\n"
                f"with open({str(log_path)!r}, 'w', encoding='utf-8') as f:\n"
                "    json.dump(sys.argv, f)\n",
            )
            os.chmod(fake_rex, os.stat(fake_rex).st_mode | stat.S_IXUSR)

            old_path = os.environ.get("PATH", "")
            try:
                os.environ["PATH"] = str(bin_dir) + os.pathsep + old_path
                url = "http://127.0.0.1:43210/?token=tok_abc"
                self.assertTrue(UI.open_in_rex(url))
                argv = json.loads(log_path.read_text(encoding="utf-8"))
                self.assertEqual(argv[1:], ["do", "leaf_browser", f"url={url}"])

                # Explicit rex_bin works even when PATH is empty
                os.environ["PATH"] = str(Path(td) / "empty-bin")
                self.assertFalse(UI.open_in_rex(url))
                self.assertTrue(UI.open_in_rex(url, rex_bin=str(fake_rex)))
                self.assertTrue(UI.is_rex_available(str(fake_rex)))
                self.assertFalse(UI.is_rex_available(str(Path(td) / "missing-rex")))
            finally:
                os.environ["PATH"] = old_path

    def test_open_in_rex_auto_zooms_new_browser_block(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls_log = root / "rex-calls.jsonl"
            state_file = root / "blocks.json"
            state_file.write_text(
                json.dumps({"blocks": [{"block_id": "block:term-0", "label": "terminal"}]}),
                encoding="utf-8",
            )
            fake_rex = root / "fake-rex"
            _write(
                fake_rex,
                f"#!{sys.executable}\n"
                "import json, sys\n"
                f"with open({str(calls_log)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                f"state_path = {str(state_file)!r}\n"
                "if sys.argv[1:3] == ['block', 'ls']:\n"
                "    with open(state_path, encoding='utf-8') as f:\n"
                "        sys.stdout.write(f.read())\n"
                "elif sys.argv[1:3] == ['do', 'leaf_browser']:\n"
                "    with open(state_path, encoding='utf-8') as f:\n"
                "        data = json.load(f)\n"
                "    data['blocks'].append({'block_id': 'block:browser-fg-1', 'label': 'browser'})\n"
                "    with open(state_path, 'w', encoding='utf-8') as f:\n"
                "        json.dump(data, f)\n",
            )
            os.chmod(fake_rex, os.stat(fake_rex).st_mode | stat.S_IXUSR)

            url = "http://127.0.0.1:43211/?token=tok_fg"
            self.assertTrue(UI.open_in_rex(url, rex_bin=str(fake_rex)))
            calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertIn(["do", "leaf_browser", f"url={url}"], calls)
            self.assertIn(["zoom", "block:browser-fg-1", "--on"], calls)

    def test_once_state_and_sigterm_clean_exit(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "cli-repo"
            _write(repo / "handoffs/OPEN.md", "Jarvis session: term-cli\n")
            t = Path(td) / "t.jsonl"
            _write_jsonl(t, [{"step_index": 0, "type": "USER_INPUT", "content": "Ping"}])

            out = subprocess.run(
                [
                    sys.executable, "-I", "-B", str(SCRIPT),
                    "--repo", str(repo),
                    "--transcript", str(t),
                    "--rex-bin", str(Path(td) / "nonexistent-rex"),
                    "--once-state",
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            snap = json.loads(out.stdout)
            self.assertEqual(snap["repo"]["name"], "cli-repo")
            self.assertEqual(snap["lead"]["terminal"], "term-cli")
            self.assertFalse(snap["rex_available"])
            self.assertTrue(snap["working"])

            # Spawn real server subprocess on ephemeral port, verify URL line, then SIGTERM cleanly
            proc = subprocess.Popen(
                [
                    sys.executable, "-I", "-B", str(SCRIPT),
                    "--repo", str(repo),
                    "--transcript", str(t),
                    "--port", "0",
                    "--token", "fixed-cli-tok",
                    "--no-quota-refresh",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                line = proc.stdout.readline().strip()
                self.assertRegex(line, r"^jarvis-ui: http://127\.0\.0\.1:\d+/\?token=fixed-cli-tok$")
                proc.send_signal(signal.SIGTERM)
                rc = proc.wait(timeout=5)
                self.assertEqual(rc, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()


class TestXSSSafety(unittest.TestCase):
    def test_markdown_renderer_escapes_html_and_blocks_unsafe_urls(self):
        payload = (
            "# Title <script>alert(1)</script>\n\n"
            "<img src=x onerror=alert(2)>\n\n"
            "Bad links: [click](javascript:alert(3)) [cap](JAVASCRIPT:alert(4)) [data](data:text/html,<script>)\n\n"
            "Good link: [Docs](https://example.com/docs) and `<b>code</b>` and **bold** and *italic*\n\n"
            "```\n<script>in_fence()</script>\n```"
        )
        rendered = UI.render_markdown_safe(payload)
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("<img", rendered)
        self.assertNotIn("javascript:", rendered.lower())
        self.assertNotIn("data:text/html", rendered.lower())
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", rendered)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", rendered)
        self.assertIn('<a href="https://example.com/docs" target="_blank" rel="noopener noreferrer">Docs</a>', rendered)
        self.assertIn("<code>&lt;b&gt;code&lt;/b&gt;</code>", rendered)
        self.assertIn("<strong>bold</strong>", rendered)
        self.assertIn("<em>italic</em>", rendered)

    def test_sanitize_terminal_html_allowlist_and_max_lines(self):
        raw = (
            '<div style="font-family: monospace; white-space: pre; background: url(https://evil/x); '
            'color: #eceae4" class="bad" id="x" onclick="alert(1)">'
            '<span style="color: #61b581; background-color: #111; font-weight: bold; '
            'font-style: italic; text-decoration: underline" onmouseover="bad()">ok</span><br>'
            '<span style="color: expression(alert(2)); background-color: javascript:alert(3); '
            'font-family: @import evil; color: &#117;rl(https://evil/y)">styled-stripped</span>'
            '<script>window.pwned = 1;</script>'
            '<style>body { display: none; }</style>'
            '<img src=x onerror="alert(4)">'
            '<a href="javascript:alert(5)">linktext</a>'
            '</div>'
        )
        clean = UI.sanitize_terminal_html(raw)
        self.assertIn('<div style="font-family: monospace; white-space: pre; color: #eceae4">', clean)
        self.assertIn(
            '<span style="color: #61b581; background-color: #111; font-weight: bold; '
            'font-style: italic; text-decoration: underline">ok</span><br>',
            clean,
        )
        self.assertIn("<span>styled-stripped</span>", clean)
        self.assertIn("linktext", clean)
        for forbidden in (
            "<script",
            "window.pwned",
            "<style",
            "display: none",
            "<img",
            "<a ",
            "onclick",
            "onerror",
            "onmouseover",
            "class=",
            "id=",
            "url(",
            "javascript:",
            "expression(",
            "@import",
        ):
            self.assertNotIn(forbidden, clean.lower())

        # Tail capping preserves outer wrapper and cross-line spans
        many = (
            '<div style="font-family: monospace; white-space: pre;">'
            "line 1\n"
            '<span style="color: #e0a444">line 2\n'
            "line 3</span>\n"
            "line 4\n"
            "line 5</div>"
        )
        capped = UI.sanitize_terminal_html(many, max_lines=3)
        self.assertEqual(
            capped,
            '<div style="font-family: monospace; white-space: pre">'
            '<span style="color: #e0a444">line 3</span>\n'
            "line 4\n"
            "line 5</div>",
        )
        # Verify balanced tags
        self.assertEqual(capped.count("<div"), capped.count("</div>"))
        self.assertEqual(capped.count("<span"), capped.count("</span>"))

        # Verify large line count caps cleanly to tail max_lines
        big = '<div style="white-space: pre;">' + "\n".join(f"row-{i}" for i in range(1, 301)) + "</div>"
        big_capped = UI.sanitize_terminal_html(big, max_lines=250)
        self.assertNotIn("row-50\n", big_capped)
        self.assertIn("row-51\n", big_capped)
        self.assertIn("row-300</div>", big_capped)
        self.assertEqual(big_capped.count("\n"), 249)

    def test_embedded_html_js_escapes_first_and_restricts_links(self):
        html_src = UI.INDEX_HTML
        self.assertIn("function escapeHtml(", html_src)
        self.assertIn("const escaped = escapeHtml(raw);", html_src)
        # Crisp typography: integer font sizes, no forced thinning, AA-contrast ink
        self.assertIsNone(re.search(r"font-size:\s*[0-9]+\.[0-9]+(px|em)", html_src))
        self.assertNotIn("-webkit-font-smoothing: antialiased", html_src)
        self.assertIn("#f4f3ef", html_src)
        self.assertIn("#949087", html_src)
        self.assertIn("/^https?:\\/\\//i.test(url)", html_src)
        # Step 2 + Option B UI controls & polish present
        self.assertIn('id="diffBtn"', html_src)
        self.assertIn('id="chatBtn"', html_src)
        self.assertIn('id="termBtn"', html_src)
        self.assertIn('id="term-screen"', html_src)
        self.assertIn('id="nativeRexBtn"', html_src)
        self.assertIn("/api/terminal", html_src)
        self.assertIn("send_key", html_src)
        self.assertIn("visibilitychange", html_src)
        self.assertIn("data-focus-worker=", html_src)
        self.assertIn("data-open-handoff=", html_src)
        self.assertIn("data-ask-merge=", html_src)
        self.assertIn("Sent — waiting for Jarvis…", html_src)
        self.assertIn("watcher updates", html_src)
        # Drawer default-collapsed & close UX markers
        self.assertIn('class="side-panel collapsed"', html_src)
        self.assertIn('id="drawerCloseBtn"', html_src)
        self.assertIn('id="drawerScrim"', html_src)
        self.assertIn("function setDrawerOpen(", html_src)
        self.assertIn('aria-hidden="true"', html_src)
        self.assertIn('ev.key === "Escape"', html_src)
        # Color-coded context & quota bar markers
        self.assertIn(".q-bar", html_src)
        self.assertIn(".q-fill", html_src)
        self.assertIn(".pill.stale", html_src)
        self.assertIn("@media (max-width: 760px)", html_src)
        self.assertIn("function usedBarLevel(", html_src)
        self.assertIn("function agyRemainingLevel(", html_src)
        self.assertIn("function renderQuotaBarItem(", html_src)
        self.assertIn('return "green";', html_src)
        self.assertIn('return "amber";', html_src)
        self.assertIn('return "red";', html_src)
        self.assertIn('<span class="q-bar"><span class="q-fill', html_src)
        # Codex / T3 Code-style readable responses
        for marker in (
            ".md-table", "md-table-wrap", ".code-block", "code-head", ".code-copy-btn", "data-copy-code=",
            ".file-chip", "data-open-file=", ".prose-section", ".msg-copy-btn", "data-copy-msg=",
            ".tool-toggle", ".t-badge", "max-height: 280px", '"open_file"', "<ol>", "<blockquote>",
            'class="md-hr"', "diff-add", "diff-del", "diff-hunk", "::marker", "max-width: 78ch",
            "watcher-rule", "function unescapeHtml(", "function renderFileChip(", "function toolBadge(",
        ):
            self.assertTrue(marker in html_src, f"missing marker {marker!r}")
        self.assertNotIn("tool-pill", html_src)
        # Language tokens are restricted before they reach the code header
        self.assertIn("([A-Za-z0-9_+#.-]+)?", html_src)


class TestAgyQuotaRefresher(unittest.TestCase):
    def _make_fake_provider(self, path: Path, log_path: Path, write_quota: bool = False) -> Path:
        code = (
            f"#!{sys.executable}\n"
            "import json, sys, time\n"
            "from pathlib import Path\n"
            f"with open({str(log_path)!r}, 'a', encoding='utf-8') as f:\n"
            "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        )
        if write_quota:
            code += (
                "home = None\n"
                "for i, a in enumerate(sys.argv[1:]):\n"
                "    if a == '--home' and i + 2 < len(sys.argv):\n"
                "        home = Path(sys.argv[i + 2])\n"
                "if home is not None:\n"
                "    home.mkdir(parents=True, exist_ok=True)\n"
                "    now_s = int(time.time())\n"
                "    (home / 'agy-quota.tried').write_text(f'{now_s}\\n', encoding='utf-8')\n"
                "    (home / 'agy-quota.json').write_text(json.dumps({\n"
                "        'schema': 1,\n"
                "        'ts': now_s,\n"
                "        'gemini': {\n"
                "            'five_hour': {'remaining_pct': 72, 'resets': None},\n"
                "            'weekly': {'remaining_pct': 81, 'resets': None},\n"
                "        },\n"
                "    }) + '\\n', encoding='utf-8')\n"
            )
        _write(path, code)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def _read_calls(self, log_path: Path):
        if not log_path.exists():
            return []
        return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_refresher_args_cooldown_config_and_lead_filtering(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            jhome = root / "jhome"
            jhome.mkdir(parents=True, exist_ok=True)
            log_path = root / "provider-calls.jsonl"
            fake_provider = self._make_fake_provider(root / "jarvis-provider.py", log_path, write_quota=False)
            _write(repo / "handoffs/OPEN.md", "Jarvis session: t1 · agy/gemini-4-neon-high\n")

            mono_now = [1000.0]
            wall_now = [1_700_000_000.0]
            cfg = UI.UIConfig(
                repo_dir=repo,
                jarvis_home=jhome,
                quota_refresh=True,
                provider_bin=fake_provider,
            )
            refresher = UI.AgyQuotaRefresher(
                cfg,
                clock=lambda: mono_now[0],
                wall_clock=lambda: wall_now[0],
            )

            # 1. Skips refresh when claude leads
            self.assertFalse(refresher.maybe_trigger("claude"))
            self.assertEqual(self._read_calls(log_path), [])

            # 2. Missing agy-quota.json + agy leads invokes exact provider_bin argv
            old_env = os.environ.pop("JARVIS_AGY_QUOTA_REFRESH_MIN", None)
            try:
                self.assertTrue(refresher.maybe_trigger("agy"))
                refresher.wait(timeout=5.0)
                calls = self._read_calls(log_path)
                self.assertEqual(calls, [["--home", str(jhome.resolve()), "--refresh-agy-quota"]])

                # 3. Respects 60s retry cooldown when agy-quota.tried was not written
                mono_now[0] += 30.0
                self.assertFalse(refresher.maybe_trigger("agy"))
                self.assertEqual(len(self._read_calls(log_path)), 1)

                # 4. After 60s cooldown, stale agy-quota.json triggers again
                _write(
                    jhome / "agy-quota.json",
                    json.dumps({
                        "schema": 1,
                        "ts": int(wall_now[0]) - 7200,
                        "gemini": {"five_hour": {"remaining_pct": 10, "resets": None}, "weekly": None},
                    }),
                )
                mono_now[0] += 31.0
                self.assertTrue(refresher.maybe_trigger("agy"))
                refresher.wait(timeout=5.0)
                self.assertEqual(len(self._read_calls(log_path)), 2)

                # 5. Recent agy-quota.tried (< 15 min) suppresses refresh even after 60s
                _write(jhome / "agy-quota.tried", f"{int(wall_now[0]) - 60}\n")
                mono_now[0] += 120.0
                self.assertFalse(refresher.maybe_trigger("agy"))
                self.assertEqual(len(self._read_calls(log_path)), 2)

                # 6. Stale agy-quota.tried (>= 15 min) triggers refresh
                _write(jhome / "agy-quota.tried", f"{int(wall_now[0]) - 1000}\n")
                self.assertTrue(refresher.maybe_trigger("agy"))
                refresher.wait(timeout=5.0)
                self.assertEqual(len(self._read_calls(log_path)), 3)

                # 7. JARVIS_AGY_QUOTA_REFRESH_MIN=0 in jarvis.conf disables refresh
                _write(repo / "handoffs/jarvis.conf", "JARVIS_AGY_QUOTA_REFRESH_MIN=0\n")
                mono_now[0] += 120.0
                self.assertFalse(refresher.maybe_trigger("agy"))
                self.assertEqual(len(self._read_calls(log_path)), 3)

                # 8. JARVIS_AGY_QUOTA_REFRESH_MIN=0 in env disables refresh when unset in conf
                _write(repo / "handoffs/jarvis.conf", "# unset\n")
                os.environ["JARVIS_AGY_QUOTA_REFRESH_MIN"] = "0"
                self.assertFalse(refresher.maybe_trigger("agy"))
                self.assertEqual(len(self._read_calls(log_path)), 3)
            finally:
                if old_env is not None:
                    os.environ["JARVIS_AGY_QUOTA_REFRESH_MIN"] = old_env
                else:
                    os.environ.pop("JARVIS_AGY_QUOTA_REFRESH_MIN", None)

    def test_live_server_refreshes_stale_quota_and_once_state_never_refreshes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            jhome = root / "jhome"
            jhome.mkdir(parents=True, exist_ok=True)
            bin_dir = repo / "handoffs" / "bin"
            bin_dir.mkdir(parents=True, exist_ok=True)
            fake_jarvis = _write(bin_dir / "jarvis", "#!/bin/sh\nexit 0\n")
            os.chmod(fake_jarvis, os.stat(fake_jarvis).st_mode | stat.S_IXUSR)

            log_path = root / "provider-calls.jsonl"
            fake_provider = self._make_fake_provider(bin_dir / "jarvis-provider.py", log_path, write_quota=True)
            _write(repo / "handoffs/OPEN.md", "Jarvis session: t1 · agy/gemini-4-neon-high\n")
            stale_ts = int(time.time()) - 4 * 86400
            _write(
                jhome / "agy-quota.json",
                json.dumps({
                    "schema": 1,
                    "ts": stale_ts,
                    "gemini": {
                        "five_hour": {"remaining_pct": 0, "resets": None},
                        "weekly": {"remaining_pct": 0, "resets": None},
                    },
                }),
            )
            transcript = _write_jsonl(root / "t.jsonl", [{"step_index": 0, "type": "USER_INPUT", "content": "Hi"}])

            # 1. --once-state must NEVER invoke jarvis-provider.py
            once_env = {k: v for k, v in os.environ.items() if k != "JARVIS_AGY_QUOTA_REFRESH_MIN"}
            res = subprocess.run(
                [
                    sys.executable, "-I", "-B", str(SCRIPT),
                    "--repo", str(repo),
                    "--jarvis-home", str(jhome),
                    "--jarvis-bin", str(fake_jarvis),
                    "--transcript", str(transcript),
                    "--once-state",
                ],
                env=once_env,
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            snap = json.loads(res.stdout)
            self.assertTrue(snap["quota"]["agy"]["stale"])
            self.assertEqual(self._read_calls(log_path), [])

            # 2. Live server GET /api/state triggers background refresh and next read sees fresh quota
            old_env = os.environ.pop("JARVIS_AGY_QUOTA_REFRESH_MIN", None)
            cfg = UI.UIConfig(
                repo_dir=repo,
                port=0,
                transcript=transcript,
                jarvis_home=jhome,
                jarvis_bin=fake_jarvis,
                provider_bin=fake_provider,
                token="tok-refresh-test",
                quota_refresh=True,
            )
            srv = UI.create_server(cfg, poll_interval=0.1)
            th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                conn = HTTPConnection("127.0.0.1", srv.bound_port, timeout=5)
                try:
                    conn.request("GET", "/api/state", headers={"X-Jarvis-Token": cfg.token})
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    first = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(first["quota"]["agy"]["stale"])
                finally:
                    conn.close()

                srv.quota_refresher.wait(timeout=5.0)
                self.assertEqual(
                    self._read_calls(log_path),
                    [["--home", str(jhome.resolve()), "--refresh-agy-quota"]],
                )

                conn2 = HTTPConnection("127.0.0.1", srv.bound_port, timeout=5)
                try:
                    conn2.request("GET", "/api/state", headers={"X-Jarvis-Token": cfg.token})
                    resp2 = conn2.getresponse()
                    self.assertEqual(resp2.status, 200)
                    second = json.loads(resp2.read().decode("utf-8"))
                    self.assertFalse(second["quota"]["agy"]["stale"])
                    self.assertEqual(second["quota"]["agy"]["band"], "green")
                    self.assertEqual(second["quota"]["agy"]["five_hour"]["remaining_pct"], 72)
                    self.assertEqual(second["quota"]["agy"]["weekly"]["remaining_pct"], 81)
                finally:
                    conn2.close()
            finally:
                srv.stop()
                th.join(timeout=3.0)
                if old_env is not None:
                    os.environ["JARVIS_AGY_QUOTA_REFRESH_MIN"] = old_env
                else:
                    os.environ.pop("JARVIS_AGY_QUOTA_REFRESH_MIN", None)


class TestJarvisUICliAndLead(unittest.TestCase):
    _STRIP_ENV = (
        "CLAUDECODE",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_CODE_ENTRYPOINT",
        "ANTIGRAVITY_AGENT",
        "OPENCODE",
        "CODEX_THREAD_ID",
        "CODEX_SHELL",
        "JARVIS_LEAD_GENERATION",
        "JARVIS_ROLE",
        "JARVIS_BRIEF",
        "JARVIS_RUN",
        "JARVIS_HOST",
        "JARVIS_UI",
        "JARVIS_REX_BIN",
        "JARVIS_OWNER",
        "JARVIS_OPEN",
        "REX_BLOCK",
        "REX_BIN",
        "SUPERSET_WORKSPACE_ID",
        "SUPERSET_TERMINAL_ID",
        "ULTRON_SESSION_ID",
        "TMUX",
        "TMUX_PANE",
    )

    def _make_repo(self, td: str):
        root = Path(td)
        repo = root / "repo"
        bin_dir = root / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        repo.mkdir(parents=True, exist_ok=True)

        shutil.copytree(
            TEMPLATES / "handoffs",
            repo / "handoffs",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        conf_txt = (TEMPLATES / "handoffs/jarvis.conf").read_text(encoding="utf-8")
        conf_txt = (
            conf_txt.replace("{{MAX_CLAUDE}}", "unlimited")
            .replace("{{AMBER}}", "50")
            .replace("{{RED}}", "75")
        )
        _write(repo / "handoffs/jarvis.conf", conf_txt)
        _write(repo / "handoffs/skills/jarvis-run/SKILL.md", "# jarvis-run skill\n")

        for name in ("jarvis", "jarvis-lock.pl", "jarvis-headless.py", "jarvis-ui.py"):
            p = repo / "handoffs/bin" / name
            if p.exists():
                os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)

        rex_log = root / "rex-calls.jsonl"
        codex_log = root / "codex-calls.jsonl"

        fake_rex = bin_dir / "rex"
        _write(
            fake_rex,
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"with open({str(rex_log)!r}, 'a', encoding='utf-8') as f:\n"
            "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "if len(sys.argv) >= 3 and sys.argv[1] == 'block' and sys.argv[2] == 'ls':\n"
            "    print('{\"blocks\":[]}')\n"
            "    sys.exit(0)\n"
            "if os.environ.get('FAKE_REX_FAIL') == '1' and len(sys.argv) >= 3 and sys.argv[1] == 'do':\n"
            "    sys.stderr.write('rex unavailable\\n')\n"
            "    sys.exit(2)\n",
        )
        os.chmod(fake_rex, os.stat(fake_rex).st_mode | stat.S_IXUSR)

        fake_codex = bin_dir / "codex"
        _write(
            fake_codex,
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"with open({str(codex_log)!r}, 'a', encoding='utf-8') as f:\n"
            "    f.write(json.dumps({'argv': sys.argv[1:], 'role': os.environ.get('JARVIS_ROLE')}) + '\\n')\n",
        )
        os.chmod(fake_codex, os.stat(fake_codex).st_mode | stat.S_IXUSR)

        git_env = {
            **os.environ,
            "HOME": str(root / "home"),
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
        subprocess.run(["git", "init", "-q"], cwd=str(repo), env=git_env, check=True)
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "init"], cwd=str(repo), env=git_env, check=True)

        base_env = {k: v for k, v in os.environ.items() if k not in self._STRIP_ENV}
        base_env.update({
            "HOME": str(root / "home"),
            "JARVIS_HOME": str(root / "jh"),
            "CLAUDE_CONFIG_DIR": str(root / "cc"),
            "JARVIS_AGY_QUOTA_REFRESH_MIN": "0",
            "PATH": str(bin_dir) + os.pathsep + base_env.get("PATH", ""),
        })
        return repo, base_env, rex_log, codex_log

    def _run_jarvis(self, repo: Path, env: dict, *args: str, extra_env=None):
        run_env = dict(env)
        if extra_env:
            run_env.update(extra_env)
        return subprocess.run(
            [BASH, str(repo / "handoffs/bin/jarvis"), *args],
            cwd=str(repo),
            env=run_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def _force_cleanup_ui(self, repo: Path, env: dict):
        try:
            self._run_jarvis(repo, env, "ui", "--stop")
        except Exception:
            pass
        pid_file = repo / "handoffs/.jarvis/ui.pid"
        if pid_file.exists():
            try:
                parts = pid_file.read_text(encoding="utf-8").strip().split()
                if parts and parts[0].isdigit():
                    os.kill(int(parts[0]), signal.SIGTERM)
            except OSError:
                pass

    def _read_jsonl(self, path: Path):
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_jarvis_ui_start_status_idempotent_stop_and_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            repo, env, _, _ = self._make_repo(td)
            try:
                st0 = self._run_jarvis(repo, env, "ui", "--status")
                self.assertEqual(st0.returncode, 0, st0.stderr)
                self.assertEqual(st0.stdout.strip(), "jarvis ui: not running")

                r1 = self._run_jarvis(repo, env, "ui", "--start", "--no-open")
                self.assertEqual(r1.returncode, 0, r1.stderr)
                m = re.search(r"jarvis ui: started \(pid (\d+), http://127\.0\.0\.1:(\d+)\)", r1.stdout)
                self.assertIsNotNone(m, f"unexpected --start output: {r1.stdout!r}")
                pid = int(m.group(1))
                port = int(m.group(2))

                url_file = repo / "handoffs/.jarvis/ui.url"
                pid_file = repo / "handoffs/.jarvis/ui.pid"
                log_file = repo / "handoffs/.jarvis/ui.log"
                self.assertTrue(url_file.is_file())
                self.assertTrue(pid_file.is_file())
                self.assertTrue(log_file.is_file())
                self.assertEqual(stat.S_IMODE(url_file.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(pid_file.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(log_file.stat().st_mode), 0o600)

                url = url_file.read_text(encoding="utf-8").strip()
                tok_m = re.search(r"\?token=([A-Za-z0-9_-]+)$", url)
                self.assertIsNotNone(tok_m, f"unexpected ui.url: {url!r}")
                token = tok_m.group(1)
                self.assertNotIn(token, r1.stdout)
                self.assertNotIn(token, r1.stderr)

                # Confirm the background server actually serves /api/state with that token
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("GET", "/api/state", headers={"X-Jarvis-Token": token})
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(body["repo"]["name"], "repo")
                finally:
                    conn.close()

                # --status reports pid and port, never prints the secret token
                st1 = self._run_jarvis(repo, env, "ui", "--status")
                self.assertEqual(st1.returncode, 0, st1.stderr)
                self.assertEqual(st1.stdout.strip(), f"jarvis ui: running (pid {pid}, port {port})")
                self.assertNotIn(token, st1.stdout)
                self.assertNotIn(token, st1.stderr)

                # Second --start is idempotent and keeps the exact same PID
                r2 = self._run_jarvis(repo, env, "ui", "--start", "--no-open")
                self.assertEqual(r2.returncode, 0, r2.stderr)
                self.assertIn(f"jarvis ui: already running (pid {pid})", r2.stdout)
                self.assertEqual(int(pid_file.read_text(encoding="utf-8").split()[0]), pid)

                # Passthrough args (e.g. --once-state) work directly
                once = self._run_jarvis(repo, env, "ui", "--once-state")
                self.assertEqual(once.returncode, 0, once.stderr)
                self.assertEqual(json.loads(once.stdout)["repo"]["name"], "repo")

                # --stop terminates the verified PID and cleans ui.pid and ui.url
                stop1 = self._run_jarvis(repo, env, "ui", "--stop")
                self.assertEqual(stop1.returncode, 0, stop1.stderr)
                self.assertEqual(stop1.stdout.strip(), "jarvis ui: stopped")
                self.assertFalse(pid_file.exists())
                self.assertFalse(url_file.exists())
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

                # Second --stop reports not running
                stop2 = self._run_jarvis(repo, env, "ui", "--stop")
                self.assertEqual(stop2.returncode, 0, stop2.stderr)
                self.assertEqual(stop2.stdout.strip(), "jarvis ui: not running")
            finally:
                self._force_cleanup_ui(repo, env)

    def test_jarvis_lead_auto_ui_on_rex_opt_outs_and_fail_open(self):
        with tempfile.TemporaryDirectory() as td:
            repo, env, rex_log, codex_log = self._make_repo(td)
            with (repo / "handoffs/jarvis.conf").open("a", encoding="utf-8") as fh:
                fh.write("\nJARVIS_LEAD_AGENT=codex\nJARVIS_LEAD_MODEL=gpt-6-astra\n")

            rex_env = {"REX_BLOCK": "block:11111111-1111-1111-1111-111111111111"}
            pid_file = repo / "handoffs/.jarvis/ui.pid"
            url_file = repo / "handoffs/.jarvis/ui.url"
            try:
                # 1. jarvis lead --print must NOT start UI or call rex leaf_browser
                pr = self._run_jarvis(repo, env, "lead", "--print", extra_env={**rex_env, "JARVIS_UI": "auto"})
                self.assertEqual(pr.returncode, 0, pr.stderr)
                self.assertFalse(pid_file.exists())
                self.assertEqual(self._read_jsonl(rex_log), [])

                # 2. jarvis lead --no-ui runs lead without starting UI
                nu = self._run_jarvis(repo, env, "lead", "--no-ui", extra_env={**rex_env, "JARVIS_UI": "auto"})
                self.assertEqual(nu.returncode, 0, nu.stderr)
                self.assertFalse(pid_file.exists())
                self.assertEqual(len(self._read_jsonl(codex_log)), 1)
                self.assertEqual([c for c in self._read_jsonl(rex_log) if c[:2] == ["do", "leaf_browser"]], [])

                # 3. JARVIS_UI=0 does NOT start UI even when HOST=rex
                off = self._run_jarvis(repo, env, "lead", extra_env={**rex_env, "JARVIS_UI": "0"})
                self.assertEqual(off.returncode, 0, off.stderr)
                self.assertFalse(pid_file.exists())
                self.assertEqual(len(self._read_jsonl(codex_log)), 2)
                self.assertEqual([c for c in self._read_jsonl(rex_log) if c[:2] == ["do", "leaf_browser"]], [])

                # 4. JARVIS_UI=auto on non-Rex (headless) does NOT start UI
                non_rex = self._run_jarvis(repo, env, "lead", extra_env={"JARVIS_HOST": "headless", "JARVIS_UI": "auto"})
                self.assertEqual(non_rex.returncode, 0, non_rex.stderr)
                self.assertFalse(pid_file.exists())
                self.assertEqual(len(self._read_jsonl(codex_log)), 3)

                # 5. JARVIS_UI=auto on HOST=rex starts UI and calls rex do leaf_browser url=...
                auto = self._run_jarvis(repo, env, "lead", extra_env={**rex_env, "JARVIS_UI": "auto"})
                self.assertEqual(auto.returncode, 0, auto.stderr)
                self.assertEqual(len(self._read_jsonl(codex_log)), 4)
                self.assertTrue(pid_file.is_file())
                self.assertTrue(url_file.is_file())
                self.assertEqual(stat.S_IMODE(url_file.stat().st_mode), 0o600)
                ui_url = url_file.read_text(encoding="utf-8").strip()
                self.assertRegex(ui_url, r"^http://127\.0\.0\.1:\d+/\?token=[A-Za-z0-9_-]+$")
                browser_calls = [c for c in self._read_jsonl(rex_log) if c[:2] == ["do", "leaf_browser"]]
                self.assertEqual(browser_calls, [["do", "leaf_browser", f"url={ui_url}"]])

                # 6. jarvis ui --open while running keeps same PID and re-opens in Rex
                running_pid = pid_file.read_text(encoding="utf-8").split()[0]
                op = self._run_jarvis(repo, env, "ui", "--open", extra_env=rex_env)
                self.assertEqual(op.returncode, 0, op.stderr)
                self.assertEqual(pid_file.read_text(encoding="utf-8").split()[0], running_pid)
                browser_calls2 = [c for c in self._read_jsonl(rex_log) if c[:2] == ["do", "leaf_browser"]]
                self.assertEqual(len(browser_calls2), 2)

                # Stop before testing fail-open
                self.assertEqual(self._run_jarvis(repo, env, "ui", "--stop").returncode, 0)
                self.assertFalse(pid_file.exists())

                # 7. Fail-open: rex failure never blocks jarvis lead
                fo = self._run_jarvis(
                    repo,
                    env,
                    "lead",
                    extra_env={**rex_env, "JARVIS_UI": "auto", "FAKE_REX_FAIL": "1"},
                )
                self.assertEqual(fo.returncode, 0, fo.stderr)
                self.assertEqual(len(self._read_jsonl(codex_log)), 5)
                self.assertIn("warning: failed to open in Rex", fo.stderr)
                self.assertTrue(pid_file.is_file())

                # Clean stop
                self.assertEqual(self._run_jarvis(repo, env, "ui", "--stop").returncode, 0)
                self.assertFalse(pid_file.exists())

                # 8. JARVIS_UI=1 on non-Rex (headless) starts UI without calling rex
                rex_before = len(self._read_jsonl(rex_log))
                always_on = self._run_jarvis(repo, env, "lead", extra_env={"JARVIS_HOST": "headless", "JARVIS_UI": "1"})
                self.assertEqual(always_on.returncode, 0, always_on.stderr)
                self.assertEqual(len(self._read_jsonl(codex_log)), 6)
                self.assertTrue(pid_file.is_file())
                self.assertEqual(len(self._read_jsonl(rex_log)), rex_before)
                self.assertEqual(self._run_jarvis(repo, env, "ui", "--stop").returncode, 0)
            finally:
                self._force_cleanup_ui(repo, env)

    def test_jarvis_ui_stop_never_signals_unverified_pid(self):
        with tempfile.TemporaryDirectory() as td:
            repo, env, _, _ = self._make_repo(td)
            decoy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            try:
                pid_file = _write(
                    repo / "handoffs/.jarvis/ui.pid",
                    f"{decoy.pid} Mon_Jan_01_00:00:00_1990\n",
                )
                st = self._run_jarvis(repo, env, "ui", "--status")
                self.assertEqual(st.returncode, 0, st.stderr)
                self.assertEqual(st.stdout.strip(), "jarvis ui: not running")

                stop = self._run_jarvis(repo, env, "ui", "--stop")
                self.assertEqual(stop.returncode, 0, stop.stderr)
                self.assertEqual(stop.stdout.strip(), "jarvis ui: not running")
                self.assertFalse(pid_file.exists())
                # Decoy process must still be alive (never signaled!)
                self.assertIsNone(decoy.poll())
            finally:
                decoy.terminate()
                decoy.wait(timeout=5)

    def test_jarvis_ui_start_detaches_session_and_survives_parent_pg_signals(self):
        with tempfile.TemporaryDirectory() as td:
            repo, env, _, _ = self._make_repo(td)
            wrapper_code = (
                "import signal, subprocess, sys, time\n"
                "def on_hup(_sig, _frame):\n"
                "    print('GOT_SIGHUP', flush=True)\n"
                "signal.signal(signal.SIGHUP, on_hup)\n"
                "res = subprocess.run(\n"
                "    sys.argv[1:],\n"
                "    stdin=subprocess.DEVNULL,\n"
                "    capture_output=True,\n"
                "    text=True,\n"
                "    timeout=20,\n"
                ")\n"
                "if res.returncode != 0:\n"
                "    sys.stderr.write(res.stderr)\n"
                "    sys.exit(res.returncode)\n"
                "print('STARTED', flush=True)\n"
                "while True:\n"
                "    time.sleep(0.5)\n"
            )
            wrapper = None
            try:
                wrapper = subprocess.Popen(
                    [
                        sys.executable, "-I", "-B", "-c", wrapper_code,
                        BASH, str(repo / "handoffs/bin/jarvis"), "ui", "--start", "--no-open",
                    ],
                    cwd=str(repo),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )
                ready = wrapper.stdout.readline().strip()
                if ready != "STARTED":
                    err_out = wrapper.stderr.read() if wrapper.stderr else ""
                    self.fail(
                        f"wrapper did not report STARTED (got {ready!r}, rc={wrapper.poll()}, stderr={err_out!r})"
                    )

                wrapper_pgid = os.getpgid(wrapper.pid)
                wrapper_sid = os.getsid(wrapper.pid)
                self.assertEqual(wrapper_pgid, wrapper.pid)
                self.assertEqual(wrapper_sid, wrapper.pid)

                pid_file = repo / "handoffs/.jarvis/ui.pid"
                url_file = repo / "handoffs/.jarvis/ui.url"
                self.assertTrue(pid_file.is_file())
                self.assertTrue(url_file.is_file())
                ui_pid = int(pid_file.read_text(encoding="utf-8").split()[0])
                url = url_file.read_text(encoding="utf-8").strip()
                url_m = re.match(r"^http://127\.0\.0\.1:(\d+)/\?token=([A-Za-z0-9_-]+)$", url)
                self.assertIsNotNone(url_m, f"unexpected ui.url: {url!r}")
                port = int(url_m.group(1))
                token = url_m.group(2)

                # jarvis-ui.py must be its own process-group and session leader, distinct from wrapper and caller
                self.assertEqual(os.getpgid(ui_pid), ui_pid)
                self.assertEqual(os.getsid(ui_pid), ui_pid)
                self.assertNotEqual(os.getpgid(ui_pid), wrapper_pgid)
                self.assertNotEqual(os.getsid(ui_pid), wrapper_sid)
                self.assertNotEqual(os.getpgid(ui_pid), os.getpgid(0))
                self.assertNotEqual(os.getsid(ui_pid), os.getsid(0))

                # Send SIGHUP then SIGTERM to the wrapper's process group and wait for wrapper exit
                os.killpg(wrapper_pgid, signal.SIGHUP)
                self.assertEqual(wrapper.stdout.readline().strip(), "GOT_SIGHUP")
                os.killpg(wrapper_pgid, signal.SIGTERM)
                rc = wrapper.wait(timeout=5)
                self.assertEqual(rc, -signal.SIGTERM)

                # Server must remain alive and continue serving /api/state
                os.kill(ui_pid, 0)
                st = self._run_jarvis(repo, env, "ui", "--status")
                self.assertEqual(st.returncode, 0, st.stderr)
                self.assertEqual(st.stdout.strip(), f"jarvis ui: running (pid {ui_pid}, port {port})")

                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request("GET", "/api/state", headers={"X-Jarvis-Token": token})
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(body["repo"]["name"], "repo")
                finally:
                    conn.close()

                # Stop cleanly with jarvis ui --stop
                stop = self._run_jarvis(repo, env, "ui", "--stop")
                self.assertEqual(stop.returncode, 0, stop.stderr)
                self.assertEqual(stop.stdout.strip(), "jarvis ui: stopped")
                with self.assertRaises(ProcessLookupError):
                    os.kill(ui_pid, 0)
            finally:
                if wrapper is not None:
                    if wrapper.poll() is None:
                        try:
                            os.killpg(wrapper.pid, signal.SIGKILL)
                        except OSError:
                            wrapper.kill()
                        wrapper.wait(timeout=5)
                    if wrapper.stdout:
                        wrapper.stdout.close()
                    if wrapper.stderr:
                        wrapper.stderr.close()
                self._force_cleanup_ui(repo, env)

    def test_jarvis_ui_auto_zoom_and_reuse_browser_block(self):
        with tempfile.TemporaryDirectory() as td:
            repo, env, rex_log, _ = self._make_repo(td)
            root = Path(td)
            blocks_state = root / "rex-blocks.json"
            blocks_state.write_text(
                json.dumps({"blocks": [{"block_id": "block:lead-term-1", "label": "terminal"}]}),
                encoding="utf-8",
            )
            fake_rex = root / "bin" / "rex"
            _write(
                fake_rex,
                f"#!{sys.executable}\n"
                "import json, sys\n"
                f"with open({str(rex_log)!r}, 'a', encoding='utf-8') as f:\n"
                "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                f"state_path = {str(blocks_state)!r}\n"
                "if sys.argv[1:3] == ['block', 'ls']:\n"
                "    with open(state_path, encoding='utf-8') as f:\n"
                "        sys.stdout.write(f.read())\n"
                "elif sys.argv[1:3] == ['do', 'leaf_browser']:\n"
                "    with open(state_path, encoding='utf-8') as f:\n"
                "        data = json.load(f)\n"
                "    idx = sum(1 for b in data['blocks'] if b.get('label') == 'browser') + 1\n"
                "    data['blocks'].append({'block_id': f'block:browser-{idx}', 'label': 'browser'})\n"
                "    with open(state_path, 'w', encoding='utf-8') as f:\n"
                "        json.dump(data, f)\n",
            )
            os.chmod(fake_rex, os.stat(fake_rex).st_mode | stat.S_IXUSR)

            rex_env = {"REX_BLOCK": "block:lead-term-1"}
            block_file = repo / "handoffs/.jarvis/ui.block"
            try:
                # 1. jarvis ui --start opens browser, saves 0600 ui.block, and zooms it
                r1 = self._run_jarvis(repo, env, "ui", "--start", extra_env=rex_env)
                self.assertEqual(r1.returncode, 0, r1.stderr)
                self.assertTrue(block_file.is_file())
                self.assertEqual(stat.S_IMODE(block_file.stat().st_mode), 0o600)
                self.assertEqual(block_file.read_text(encoding="utf-8").strip(), "block:browser-1")

                calls1 = self._read_jsonl(rex_log)
                browser_calls1 = [c for c in calls1 if c[:2] == ["do", "leaf_browser"]]
                self.assertEqual(len(browser_calls1), 1)
                self.assertIn(["zoom", "block:browser-1", "--on"], calls1)

                # 2. Subsequent jarvis ui --open reuses existing ui.block (focus + zoom) without leaf_browser
                before_open_count = len(calls1)
                r2 = self._run_jarvis(repo, env, "ui", "--open", extra_env=rex_env)
                self.assertEqual(r2.returncode, 0, r2.stderr)

                calls2 = self._read_jsonl(rex_log)
                open_calls = calls2[before_open_count:]
                self.assertEqual([c for c in open_calls if c[:2] == ["do", "leaf_browser"]], [])
                self.assertIn(["focus", "block:browser-1"], open_calls)
                self.assertIn(["zoom", "block:browser-1", "--on"], open_calls)

                # 3. jarvis ui --stop removes ui.block along with ui.pid and ui.url
                stop = self._run_jarvis(repo, env, "ui", "--stop")
                self.assertEqual(stop.returncode, 0, stop.stderr)
                self.assertFalse(block_file.exists())
                self.assertFalse((repo / "handoffs/.jarvis/ui.pid").exists())
                self.assertFalse((repo / "handoffs/.jarvis/ui.url").exists())
            finally:
                self._force_cleanup_ui(repo, env)


if __name__ == "__main__":
    unittest.main()
