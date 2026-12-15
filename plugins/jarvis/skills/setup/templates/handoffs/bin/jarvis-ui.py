#!/usr/bin/env python3
"""Jarvis local web chat UI.

Zero-dependency Python 3.9+ stdlib server that renders live structured
conversations from agy and Claude Code transcripts, displays live worker,
question, and handoff state from handoffs/OPEN.md, forwards replies to
the active Jarvis terminal via `jarvis send`, and exposes allowlisted Rex
and Jarvis actions.

Localhost-only (127.0.0.1) with token + HttpOnly cookie auth and CSRF checks.
Run with: python3 -I -B jarvis-ui.py [options]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html as html_mod
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qs, unquote, urlparse

sys.dont_write_bytecode = True

DEFAULT_PORT = 0
DEFAULT_MAX_MESSAGES = 150
MAX_SEND_BYTES = 16384
MAX_BODY_BYTES = 65536
SEND_TIMEOUT_SEC = 15
REX_TIMEOUT_SEC = 10
TERMINAL_CAPTURE_TIMEOUT_SEC = 5
TERMINAL_MAX_LINES = 250
ALLOWED_SEND_KEYS = frozenset({"enter", "esc", "ctrl+c", "up", "down", "tab", "shift+tab"})
_DROP_CONTENT_TAGS = frozenset({"script", "style"})
_ALLOWED_STYLE_PROPS = frozenset({
    "color",
    "background-color",
    "font-weight",
    "font-style",
    "text-decoration",
    "white-space",
    "font-family",
})
_UNSAFE_STYLE_TOKENS = (
    "url(",
    "expression(",
    "javascript:",
    "@import",
    ";",
    "<",
    ">",
    '"',
    "'",
    "\\",
    "/*",
    "*/",
)
SSE_POLL_SEC = 1.0
SSE_KEEPALIVE_SEC = 15.0
AGY_FRESH_MIN = 60
CLAUDE_FRESH_MIN = 30
AGY_QUOTA_REFRESH_DEFAULT_MIN = 15
AGY_QUOTA_REFRESH_RETRY_SEC = 60.0
AGY_QUOTA_REFRESH_TIMEOUT_SEC = 15
AGY_CONTEXT_LIMIT = 1_000_000
CLAUDE_CONTEXT_LIMIT = 200_000
COOKIE_NAME = "jarvis_ui_token"
CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "frame-ancestors 'none'"
)

_SESSION_RE = re.compile(r"Jarvis session:[ \t\n\r\v\f]*")
_JARVIS_LINE_RE = re.compile(r"^Jarvis:\s*([A-Za-z0-9_-]+)/([^\s()]+)")
_AGENT_MODEL_RE = re.compile(r"\b(agy|claude|codex|opencode)/([^\s·()]+)")
_BAND_RE = re.compile(r"^Usage band:\s*(.*)$")
_BAND_WORD_RE = re.compile(r"^(green|amber|red)\b", re.I)
_CONF_LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
_EXCLUDED_HANDOFFS = {"OPEN.md", "JARVIS.md", "LESSONS.md", "TEMPLATE.md"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_finite_number(val: Any) -> bool:
    return type(val) in (int, float) and math.isfinite(val)


def _stat_sig(path: Optional[Path]) -> Tuple[str, int, int]:
    if path is None:
        return ("", 0, 0)
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), 0, 0)


def _unquote_arg(val: Any) -> str:
    """Agy transcripts sometimes wrap string tool args in extra JSON quotes."""
    if val is None:
        return ""
    if not isinstance(val, str):
        return str(val)
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            decoded = json.loads(s)
            if isinstance(decoded, str):
                return decoded.strip()
        except ValueError:
            return s[1:-1].strip()
    return s


def _truncate(text: str, limit: int = 64) -> str:
    s = " ".join((text or "").split())
    if len(s) <= limit:
        return s
    return s[: limit - 1].rstrip() + "…"


# ---------------------------------------------------------------------------
# Config, OPEN.md, handoffs, and quota parsing
# ---------------------------------------------------------------------------

def _strip_shell_value(raw: str) -> str:
    s = raw.strip()
    if not s:
        return ""
    if s[0] in ("'", '"'):
        quote = s[0]
        end = s.find(quote, 1)
        if end != -1:
            return s[1:end]
        return s[1:]
    # Unquoted: strip trailing inline comment
    hash_idx = s.find(" #")
    if hash_idx != -1:
        s = s[:hash_idx]
    return s.strip()


def parse_conf(repo_dir: Path) -> Dict[str, str]:
    """Read plain shell assignments from handoffs/jarvis.conf and jarvis.local.conf."""
    conf: Dict[str, str] = {}
    for rel in ("handoffs/jarvis.conf", "handoffs/jarvis.local.conf"):
        path = repo_dir / rel
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            m = _CONF_LINE_RE.match(stripped)
            if m:
                conf[m.group(1)] = _strip_shell_value(m.group(2))
    return conf


def read_lead_owner(repo_dir: Path) -> Dict[str, Any]:
    path = repo_dir / "handoffs" / ".jarvis" / "lead-owner.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _parse_worker_line(raw: str) -> Dict[str, Any]:
    parts = [p.strip() for p in raw.split(" · ") if p.strip()]
    worker: Dict[str, Any] = {
        "raw": raw,
        "started": "",
        "agent": "",
        "model": "",
        "effort": "",
        "terminal": "",
        "brief": "",
        "slug": "",
    }
    if not parts:
        return worker
    if re.match(r"^\d{4}-\d{2}-\d{2}\b", parts[0]):
        worker["started"] = parts[0]
    for p in parts:
        if p.startswith("term "):
            worker["terminal"] = p[5:].strip()
        elif "handoffs/briefs/" in p or p.endswith(".md"):
            worker["brief"] = p
            worker["slug"] = Path(p).stem
        elif "/" in p and not worker["agent"]:
            toks = p.split()
            am = toks[0]
            if "/" in am:
                ag, mod = am.split("/", 1)
                worker["agent"] = ag
                worker["model"] = mod
                if len(toks) > 1:
                    worker["effort"] = " ".join(toks[1:])
    return worker


def _parse_question_line(raw: str) -> Dict[str, Any]:
    parts = [p.strip() for p in raw.split(" · ")]
    if len(parts) >= 3:
        return {
            "raw": raw,
            "date": parts[0],
            "slug": parts[1],
            "text": " · ".join(parts[2:]),
        }
    return {"raw": raw, "date": "", "slug": "", "text": raw}


def parse_open_md(path: Path) -> Dict[str, Any]:
    """Parse handoffs/OPEN.md into lead info, workers, questions, and waiting items."""
    out: Dict[str, Any] = {
        "exists": False,
        "terminal": "",
        "external": False,
        "session_line": "",
        "agent": "",
        "model": "",
        "usage_band": "",
        "usage_band_raw": "",
        "workers": [],
        "questions": [],
        "waiting": [],
        "todo": [],
    }
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out

    out["exists"] = True
    section = ""
    for line in lines:
        if not out["session_line"]:
            m = _SESSION_RE.match(line)
            if m:
                rest = line[m.end():].strip()
                out["session_line"] = rest
                words = rest.split()
                first = words[0] if words else ""
                if first == "external":
                    out["external"] = True
                    out["terminal"] = ""
                elif first.startswith("<") or not first:
                    out["terminal"] = ""
                else:
                    out["terminal"] = first
                am = _AGENT_MODEL_RE.search(rest)
                if am:
                    out["agent"] = am.group(1)
                    out["model"] = am.group(2)
                continue

        if not out["agent"]:
            jm = _JARVIS_LINE_RE.match(line)
            if jm:
                out["agent"] = jm.group(1)
                out["model"] = jm.group(2)
                continue

        if not out["usage_band_raw"]:
            bm = _BAND_RE.match(line)
            if bm:
                val = bm.group(1).strip()
                if val and not val.startswith("<"):
                    out["usage_band_raw"] = val
                    bw = _BAND_WORD_RE.match(val)
                    if bw:
                        out["usage_band"] = bw.group(1).lower()
                continue

        if line.startswith("## "):
            heading = line[3:].strip().lower()
            if heading.startswith("running workers"):
                section = "workers"
            elif heading.startswith("questions"):
                section = "questions"
            elif heading.startswith("waiting on jarvis"):
                section = "waiting"
            elif heading.startswith("to-do") or heading.startswith("todo"):
                section = "todo"
            else:
                section = ""
            continue

        stripped = line.strip()
        if not stripped or stripped.startswith("<!--"):
            continue
        if section and line.startswith("- "):
            item = line[2:].strip()
            if not item:
                continue
            if section == "workers":
                out["workers"].append(_parse_worker_line(item))
            elif section == "questions":
                out["questions"].append(_parse_question_line(item))
            elif section == "waiting":
                out["waiting"].append({"raw": item, "text": item})
            elif section == "todo":
                out["todo"].append({"raw": item, "text": item})
    return out


def scan_handoffs(handoffs_dir: Path) -> List[Dict[str, Any]]:
    """Scan unmerged handoffs/*.md excluding OPEN.md, JARVIS.md, LESSONS.md, TEMPLATE.md."""
    results: List[Dict[str, Any]] = []
    try:
        entries = sorted(handoffs_dir.iterdir(), key=lambda p: p.name, reverse=True)
    except OSError:
        return results

    for entry in entries:
        if not entry.name.endswith(".md") or entry.name in _EXCLUDED_HANDOFFS:
            continue
        if not entry.is_file():
            continue
        try:
            text = entry.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        title = entry.stem
        status = ""
        agent = ""
        brief = ""
        what_changed: List[str] = []
        questions: List[str] = []
        section = ""

        for line in text.splitlines():
            s = line.strip()
            if line.startswith("# ") and title == entry.stem:
                title = line[2:].strip() or entry.stem
                continue
            if line.startswith("## "):
                h = line[3:].strip().lower()
                if h.startswith("what changed"):
                    section = "what_changed"
                elif h.startswith("questions"):
                    section = "questions"
                else:
                    section = ""
                continue
            if not section:
                if s.startswith("status:") and not status:
                    status = s.split(":", 1)[1].strip()
                elif s.startswith("agent:") and not agent:
                    agent = s.split(":", 1)[1].strip()
                elif s.startswith("brief:") and not brief:
                    brief = s.split(":", 1)[1].strip()
                continue
            if not s or s.startswith("<!--"):
                continue
            if section == "what_changed" and len(what_changed) < 3:
                if s.startswith("- ") or s.startswith("* "):
                    what_changed.append(s[2:].strip())
                elif not what_changed:
                    what_changed.append(s)
            elif section == "questions" and len(questions) < 5:
                cleaned = re.sub(r"^(?:[-*]|\d+[.)])\s+", "", s)
                if cleaned:
                    questions.append(cleaned)

        results.append({
            "file": f"handoffs/{entry.name}",
            "name": entry.name,
            "title": title,
            "status": status or "unknown",
            "agent": agent,
            "brief": brief,
            "what_changed": what_changed,
            "questions": questions,
        })
    return results


def read_quota(jarvis_home: Path, state_dir: Path, now_s: Optional[float] = None) -> Dict[str, Any]:
    """Defensively read agy-quota.json and usage.json."""
    now_ms = int((time.time() if now_s is None else now_s) * 1000)
    agy_out: Optional[Dict[str, Any]] = None
    claude_out: Optional[Dict[str, Any]] = None

    # 1. agy-quota.json (matches jarvis-provider.py read_agy_quota schema)
    agy_path = jarvis_home / "agy-quota.json"
    try:
        raw = agy_path.read_bytes()[:65537]
        data = json.loads(raw.decode("utf-8"))
        g = data.get("gemini")
        ts = data.get("ts")
        if data.get("schema") == 1 and type(ts) is int and isinstance(g, dict):
            windows: Dict[str, Any] = {}
            valid = True
            for key in ("five_hour", "weekly"):
                w = g.get(key)
                if w is None:
                    windows[key] = None
                    continue
                if not isinstance(w, dict):
                    valid = False
                    break
                pct, resets = w.get("remaining_pct"), w.get("resets")
                if type(pct) is not int or not (0 <= pct <= 100) or not (resets is None or isinstance(resets, str)):
                    valid = False
                    break
                windows[key] = {"remaining_pct": pct, "resets": resets}
            if valid and any(windows.values()):
                age_ms = now_ms - ts * 1000
                age_min = age_ms // 60000
                stale = not (0 <= age_ms <= AGY_FRESH_MIN * 60000)
                fh = windows["five_hour"]["remaining_pct"] if windows["five_hour"] else None
                wk = windows["weekly"]["remaining_pct"] if windows["weekly"] else None
                band = None
                if not stale:
                    if (fh is not None and fh <= 20) or (wk is not None and wk <= 15):
                        band = "red"
                    elif (fh is not None and fh <= 50) or (wk is not None and wk <= 40):
                        band = "amber"
                    else:
                        band = "green"
                agy_out = {
                    "ts": ts,
                    "age_min": age_min,
                    "stale": stale,
                    "band": band,
                    "five_hour": windows["five_hour"],
                    "weekly": windows["weekly"],
                }
    except (OSError, ValueError, TypeError, AttributeError):
        agy_out = None

    # 2. usage.json (matches jarvis-provider.py selected_reading schema)
    usage_path = jarvis_home / "usage.json"
    try:
        if not usage_path.is_file() or usage_path.stat().st_size == 0:
            usage_path = state_dir / "usage.json"
    except OSError:
        usage_path = state_dir / "usage.json"
    try:
        raw = usage_path.read_bytes()[:65537]
        data = json.loads(raw.decode("utf-8"))
        w5 = data.get("five_hour")
        if (
            isinstance(data, dict)
            and isinstance(w5, dict)
            and _is_finite_number(data.get("ts"))
            and _is_finite_number(w5.get("used_percentage"))
            and _is_finite_number(w5.get("resets_at"))
        ):
            ts_val = float(data["ts"])
            age_ms = now_ms - int(ts_val * 1000)
            age_min = age_ms // 60000
            stale = not (0 <= age_ms <= CLAUDE_FRESH_MIN * 60000)
            used_5h = max(0, min(100, int(round(w5["used_percentage"]))))
            w7 = data.get("seven_day")
            used_7d = None
            if isinstance(w7, dict) and _is_finite_number(w7.get("used_percentage")):
                used_7d = max(0, min(100, int(round(w7["used_percentage"]))))
            claude_out = {
                "ts": int(ts_val),
                "age_min": age_min,
                "stale": stale,
                "five_hour_used_pct": used_5h,
                "five_hour_remaining_pct": 100 - used_5h,
                "seven_day_used_pct": used_7d,
                "seven_day_remaining_pct": (100 - used_7d) if used_7d is not None else None,
            }
    except (OSError, ValueError, TypeError, AttributeError):
        claude_out = None

    return {"agy": agy_out, "claude": claude_out}


# ---------------------------------------------------------------------------
# Transcript discovery & normalization
# ---------------------------------------------------------------------------

def summarize_tool(name: str, args: Any) -> Dict[str, str]:
    """Produce a compact human-readable label and category for a tool call."""
    tool_name = str(name or "tool")
    d = args if isinstance(args, dict) else {}
    low = tool_name.lower()

    if low in ("run_command", "bash", "execute_command", "shell"):
        summary = _unquote_arg(d.get("toolSummary") or d.get("description") or "")
        if not summary:
            cmd = _unquote_arg(d.get("CommandLine") or d.get("command") or "")
            first_line = cmd.splitlines()[0] if cmd else ""
            summary = _truncate(first_line, 56) if first_line else "Run command"
        return {"name": tool_name, "summary": _truncate(summary, 64), "category": "command"}

    if low in ("read_file", "read", "view_file", "view_file_outline", "view_code_item"):
        p = _unquote_arg(d.get("Path") or d.get("file_path") or d.get("AbsolutePath") or d.get("path") or "")
        base = os.path.basename(p.rstrip("/")) if p else ""
        label = f"Read {base}" if base else "Read file"
        return {"name": tool_name, "summary": label, "category": "file_read"}

    if low in ("edit_file", "edit", "multiedit", "replace_file_content", "multi_replace_file_content"):
        p = _unquote_arg(d.get("Path") or d.get("file_path") or d.get("TargetFile") or d.get("path") or "")
        base = os.path.basename(p.rstrip("/")) if p else ""
        label = f"Edit {base}" if base else "Edit file"
        return {"name": tool_name, "summary": label, "category": "file_edit"}

    if low in ("write_file", "write", "write_to_file", "notebookedit"):
        p = _unquote_arg(d.get("Path") or d.get("file_path") or d.get("TargetFile") or d.get("path") or "")
        base = os.path.basename(p.rstrip("/")) if p else ""
        label = f"Write {base}" if base else "Write file"
        return {"name": tool_name, "summary": label, "category": "file_edit"}

    if low in ("search_web", "websearch", "webfetch", "read_url_content"):
        q = _unquote_arg(d.get("query") or d.get("url") or d.get("Url") or "")
        label = f"Search: {_truncate(q, 48)}" if q else "Web search"
        return {"name": tool_name, "summary": label, "category": "search"}

    if low in ("grep", "glob", "grep_search", "find_by_name", "list_dir"):
        q = _unquote_arg(d.get("pattern") or d.get("Query") or d.get("Pattern") or d.get("path") or "")
        label = f"Search: {_truncate(q, 48)}" if q else tool_name
        return {"name": tool_name, "summary": label, "category": "search"}

    if low in ("invoke_subagent", "agent", "task", "send_message"):
        role = _unquote_arg(d.get("Role") or d.get("description") or d.get("subagent_type") or "")
        label = f"Agent: {_truncate(role, 48)}" if role else tool_name
        return {"name": tool_name, "summary": label, "category": "agent"}

    # Generic fallback: look for path or short description
    for key in ("Path", "file_path", "path"):
        val = _unquote_arg(d.get(key))
        if val:
            base = os.path.basename(val.rstrip("/"))
            if base:
                return {"name": tool_name, "summary": f"{tool_name} ({base})", "category": "other"}
    for key in ("toolSummary", "description", "query", "Action", "action"):
        val = _unquote_arg(d.get(key))
        if val:
            return {"name": tool_name, "summary": f"{tool_name}: {_truncate(val, 44)}", "category": "other"}
    return {"name": tool_name, "summary": tool_name, "category": "other"}


def summarize_tool_group(tools: List[Dict[str, str]]) -> str:
    """Turn a list of tool items into a calm single-line pill summary."""
    if not tools:
        return ""
    counts: Dict[str, int] = {}
    for t in tools:
        cat = t.get("category") or "other"
        counts[cat] = counts.get(cat, 0) + 1
    parts: List[str] = []
    if counts.get("file_read"):
        n = counts["file_read"]
        parts.append(f"Checked {n} {'file' if n == 1 else 'files'}")
    if counts.get("file_edit"):
        n = counts["file_edit"]
        parts.append(f"Edited {n} {'file' if n == 1 else 'files'}")
    if counts.get("command"):
        n = counts["command"]
        parts.append(f"Ran {n} {'command' if n == 1 else 'commands'}")
    if counts.get("search"):
        n = counts["search"]
        parts.append(f"{n} {'search' if n == 1 else 'searches'}")
    if counts.get("agent"):
        n = counts["agent"]
        parts.append(f"{n} {'subagent' if n == 1 else 'subagents'}")
    if counts.get("other"):
        n = counts["other"]
        parts.append(f"{n} {'step' if n == 1 else 'steps'}")
    return " · ".join(parts) if parts else f"{len(tools)} steps"


def _clean_agy_user_text(content: str) -> str:
    s = content or ""
    m = _USER_REQ_RE.search(s)
    if m:
        return m.group(1).strip()
    return s.strip()


def _detect_transcript_format(path: Path, hint: Optional[str] = None) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for _ in range(25):
                line = fh.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                t = obj.get("type")
                if t in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC", "SYSTEM_MESSAGE"):
                    return "agy"
                if t in ("user", "assistant", "system", "progress") or isinstance(obj.get("message"), dict):
                    return "claude"
    except OSError:
        pass
    return hint or "agy"


def _agy_candidate_head(path: Path, max_lines: int = 50, max_bytes: int = 131072) -> Tuple[str, str]:
    """Read up to max_lines / max_bytes from an agy transcript, returning (head_text, first_user_text)."""
    chunks: List[str] = []
    first_user = ""
    total = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for _ in range(max_lines):
                line = fh.readline()
                if not line:
                    break
                chunks.append(line)
                total += len(line)
                if not first_user and '"USER_INPUT"' in line:
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict) and obj.get("type") == "USER_INPUT":
                            first_user = _clean_agy_user_text(str(obj.get("content") or ""))
                    except ValueError:
                        pass
                if total >= max_bytes:
                    break
    except OSError:
        return ("", "")
    return ("".join(chunks), first_user)


def discover_transcript(
    repo_dir: Path,
    explicit_transcript: Optional[Path],
    agy_brain_dir: Path,
    open_info: Dict[str, Any],
    conf: Dict[str, str],
    lead_owner: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[Path], Optional[str]]:
    """Auto-discover the active transcript for agy or Claude Code."""
    # 1. Explicit override
    if explicit_transcript is not None:
        if explicit_transcript.is_file():
            return (explicit_transcript, _detect_transcript_format(explicit_transcript))
        return (None, None)

    owner_agent = str((lead_owner or {}).get("agent") or "").lower()
    open_agent = (open_info.get("agent") or "").lower()
    conf_agent = (conf.get("JARVIS_LEAD_AGENT") or "").lower()
    session_line = open_info.get("session_line") or ""

    is_agy = (
        owner_agent == "agy"
        or "agy/" in session_line
        or open_agent == "agy"
        or (not owner_agent and not open_agent and conf_agent == "agy")
    )

    # 2. Agy discovery under --agy-brain-dir
    if is_agy and agy_brain_dir.is_dir():
        candidates: List[Tuple[int, Path]] = []
        try:
            for sub in agy_brain_dir.iterdir():
                if not sub.is_dir():
                    continue
                logs_dir = sub / ".system_generated" / "logs"
                chosen = logs_dir / "transcript.jsonl"
                if not chosen.is_file():
                    chosen = logs_dir / "transcript_full.jsonl"
                if not chosen.is_file():
                    continue
                try:
                    mtime_ns = chosen.stat().st_mtime_ns
                except OSError:
                    continue
                candidates.append((mtime_ns, chosen))
        except OSError:
            candidates = []

        candidates.sort(key=lambda pair: pair[0], reverse=True)
        repo_name = repo_dir.name
        repo_str = str(repo_dir)
        repo_real = str(repo_dir.resolve())

        tier_lead_repo: Optional[Path] = None
        tier_lead_handoffs: Optional[Path] = None
        tier_any_match: Optional[Path] = None

        for _, cand in candidates[:40]:
            head, first_user = _agy_candidate_head(cand)
            if not head:
                continue
            mentions_repo = (
                (repo_str and repo_str in head)
                or (repo_real and repo_real in head)
                or (repo_name and (f"/{repo_name}" in head or f'"{repo_name}' in head or repo_name in head))
            )
            mentions_handoffs = "handoffs/" in head
            if not (mentions_repo or mentions_handoffs):
                continue
            is_worker = first_user.startswith("You are a Jarvis worker")
            if tier_any_match is None:
                tier_any_match = cand
            if not is_worker and mentions_repo and tier_lead_repo is None:
                tier_lead_repo = cand
                break
            if not is_worker and mentions_handoffs and tier_lead_handoffs is None:
                tier_lead_handoffs = cand

        chosen_agy = tier_lead_repo or tier_lead_handoffs or tier_any_match
        if chosen_agy is not None:
            return (chosen_agy, "agy")
        if len(candidates) == 1:
            return (candidates[0][1], "agy")
        if candidates:
            # Fallback if only one transcript was modified recently (last 60 min)
            now_ns = time.time_ns()
            recent = [c for m, c in candidates if now_ns - m <= 3600 * 1_000_000_000]
            if len(recent) == 1:
                return (recent[0], "agy")

    # 3. Claude Code fallback via handoffs/.jarvis/session.json
    session_json = repo_dir / "handoffs" / ".jarvis" / "session.json"
    try:
        data = json.loads(session_json.read_text(encoding="utf-8"))
        tp = data.get("transcript_path") if isinstance(data, dict) else None
        if isinstance(tp, str) and tp:
            p = Path(tp)
            if p.is_file():
                return (p, _detect_transcript_format(p, hint="claude"))
    except (OSError, ValueError):
        pass

    return (None, None)


def parse_agy_transcript(path: Path, max_messages: int = DEFAULT_MAX_MESSAGES) -> Dict[str, Any]:
    """Parse an agy JSONL transcript into normalized messages, stats, and working flag."""
    messages: List[Dict[str, Any]] = []
    pending_tools: List[Dict[str, str]] = []
    last_usage: Optional[Dict[str, Any]] = None
    last_model: Optional[str] = None
    last_meaningful: Optional[str] = None

    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue

                etype = obj.get("type")
                step_id = obj.get("step_index")
                msg_id = f"agy-{step_id}" if step_id is not None else f"agy-{idx}"
                ts = obj.get("created_at")

                if etype == "USER_INPUT":
                    raw = obj.get("content")
                    text = _clean_agy_user_text(raw if isinstance(raw, str) else "")
                    if not text:
                        continue
                    pending_tools = []
                    kind = "watcher" if text.startswith("[jarvis watch]") else "user"
                    messages.append({
                        "id": msg_id,
                        "kind": kind,
                        "text": text,
                        "ts": ts,
                        "tools": [],
                        "tools_summary": "",
                        "model": None,
                        "usage": None,
                    })
                    last_meaningful = "user"

                elif etype == "PLANNER_RESPONSE":
                    model = obj.get("model")
                    if isinstance(model, str) and model:
                        last_model = model

                    inp = obj.get("input_tokens")
                    cache_r = obj.get("cache_read_tokens")
                    out = obj.get("output_tokens")
                    usage: Optional[Dict[str, int]] = None
                    if any(type(v) is int for v in (inp, cache_r, out)):
                        inp_i = inp if type(inp) is int else 0
                        cache_i = cache_r if type(cache_r) is int else 0
                        out_i = out if type(out) is int else 0
                        usage = {
                            "input_tokens": inp_i,
                            "cache_read_tokens": cache_i,
                            "output_tokens": out_i,
                            "context_tokens": inp_i + cache_i,
                        }
                        last_usage = usage

                    tcs = obj.get("tool_calls")
                    has_tools = False
                    if isinstance(tcs, list) and tcs:
                        for tc in tcs:
                            if not isinstance(tc, dict):
                                continue
                            pending_tools.append(summarize_tool(tc.get("name", "tool"), tc.get("args")))
                            has_tools = True
                        if has_tools:
                            last_meaningful = "tool_call"

                    content = obj.get("content")
                    if isinstance(content, str) and content.strip():
                        attached = list(pending_tools)
                        pending_tools = []
                        messages.append({
                            "id": msg_id,
                            "kind": "assistant",
                            "text": content.strip(),
                            "ts": ts,
                            "tools": attached,
                            "tools_summary": summarize_tool_group(attached),
                            "model": last_model,
                            "usage": usage,
                        })
                        last_meaningful = "tool_call" if has_tools else "assistant"

                elif etype in ("GENERIC", "SYSTEM_MESSAGE"):
                    continue
    except OSError:
        pass

    if max_messages > 0 and len(messages) > max_messages:
        messages = messages[-max_messages:]

    working = last_meaningful in ("user", "tool_call")
    used_tokens = last_usage["context_tokens"] if last_usage else None
    return {
        "format": "agy",
        "messages": messages,
        "working": working,
        "active_tools": list(pending_tools) if working else [],
        "active_tools_summary": summarize_tool_group(pending_tools) if working else "",
        "model": last_model,
        "usage": last_usage,
        "context_used": used_tokens,
        "context_limit": AGY_CONTEXT_LIMIT,
    }


def parse_claude_transcript(path: Path, max_messages: int = DEFAULT_MAX_MESSAGES) -> Dict[str, Any]:
    """Parse a Claude Code JSONL transcript into normalized messages, stats, and working flag."""
    messages: List[Dict[str, Any]] = []
    pending_tools: List[Dict[str, str]] = []
    last_usage: Optional[Dict[str, Any]] = None
    last_model: Optional[str] = None
    last_meaningful: Optional[str] = None

    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue

                etype = obj.get("type")
                ts = obj.get("timestamp")
                msg_id = str(obj.get("uuid") or f"cc-{idx}")
                msg = obj.get("message")
                if not isinstance(msg, dict):
                    continue

                if etype == "user":
                    if obj.get("isMeta"):
                        continue
                    content = msg.get("content")
                    text_parts: List[str] = []
                    if isinstance(content, str):
                        if content.strip():
                            text_parts.append(content.strip())
                    elif isinstance(content, list):
                        for block in content:
                            if isinstance(block, dict) and block.get("type") == "text":
                                t = block.get("text")
                                if isinstance(t, str) and t.strip():
                                    text_parts.append(t.strip())
                    if not text_parts:
                        # Pure tool_result user turn: ignore without breaking assistant turn
                        continue
                    text = "\n\n".join(text_parts)
                    pending_tools = []
                    kind = "watcher" if text.startswith("[jarvis watch]") else "user"
                    messages.append({
                        "id": msg_id,
                        "kind": kind,
                        "text": text,
                        "ts": ts,
                        "tools": [],
                        "tools_summary": "",
                        "model": None,
                        "usage": None,
                    })
                    last_meaningful = "user"

                elif etype == "assistant":
                    model = msg.get("model")
                    if isinstance(model, str) and model:
                        last_model = model

                    raw_usage = msg.get("usage")
                    usage: Optional[Dict[str, int]] = None
                    if isinstance(raw_usage, dict):
                        inp = raw_usage.get("input_tokens")
                        cc_w = raw_usage.get("cache_creation_input_tokens")
                        cc_r = raw_usage.get("cache_read_input_tokens")
                        out = raw_usage.get("output_tokens")
                        inp_i = inp if type(inp) is int else 0
                        cc_wi = cc_w if type(cc_w) is int else 0
                        cc_ri = cc_r if type(cc_r) is int else 0
                        out_i = out if type(out) is int else 0
                        ctx = inp_i + cc_wi + cc_ri
                        if ctx > 0 or out_i > 0:
                            usage = {
                                "input_tokens": inp_i,
                                "cache_creation_input_tokens": cc_wi,
                                "cache_read_tokens": cc_ri,
                                "output_tokens": out_i,
                                "context_tokens": ctx,
                            }
                            last_usage = usage

                    content = msg.get("content")
                    text_parts = []
                    has_tools = False
                    if isinstance(content, str):
                        if content.strip():
                            text_parts.append(content.strip())
                    elif isinstance(content, list):
                        for block in content:
                            if not isinstance(block, dict):
                                continue
                            btype = block.get("type")
                            if btype == "tool_use":
                                pending_tools.append(
                                    summarize_tool(str(block.get("name") or "tool"), block.get("input"))
                                )
                                has_tools = True
                                last_meaningful = "tool_call"
                            elif btype == "text":
                                t = block.get("text")
                                if isinstance(t, str) and t.strip():
                                    text_parts.append(t.strip())

                    if text_parts:
                        attached = list(pending_tools)
                        pending_tools = []
                        messages.append({
                            "id": msg_id,
                            "kind": "assistant",
                            "text": "\n\n".join(text_parts),
                            "ts": ts,
                            "tools": attached,
                            "tools_summary": summarize_tool_group(attached),
                            "model": last_model,
                            "usage": usage,
                        })
                        last_meaningful = "tool_call" if has_tools else "assistant"
    except OSError:
        pass

    if max_messages > 0 and len(messages) > max_messages:
        messages = messages[-max_messages:]

    working = last_meaningful in ("user", "tool_call")
    used_tokens = last_usage["context_tokens"] if last_usage else None
    limit = AGY_CONTEXT_LIMIT if (last_model and "1m" in last_model.lower()) else CLAUDE_CONTEXT_LIMIT
    return {
        "format": "claude",
        "messages": messages,
        "working": working,
        "active_tools": list(pending_tools) if working else [],
        "active_tools_summary": summarize_tool_group(pending_tools) if working else "",
        "model": last_model,
        "usage": last_usage,
        "context_used": used_tokens,
        "context_limit": limit,
    }


def parse_transcript(
    path: Optional[Path],
    fmt: Optional[str] = None,
    max_messages: int = DEFAULT_MAX_MESSAGES,
) -> Dict[str, Any]:
    if path is None or not path.is_file():
        return {
            "format": fmt,
            "messages": [],
            "working": False,
            "active_tools": [],
            "active_tools_summary": "",
            "model": None,
            "usage": None,
            "context_used": None,
            "context_limit": CLAUDE_CONTEXT_LIMIT,
        }
    detected = fmt or _detect_transcript_format(path)
    if detected == "claude":
        return parse_claude_transcript(path, max_messages=max_messages)
    return parse_agy_transcript(path, max_messages=max_messages)


# ---------------------------------------------------------------------------
# XSS-safe markdown renderer (Python reference matching the embedded JS logic)
# ---------------------------------------------------------------------------

_SAFE_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")


def _render_inline_md(escaped_line: str) -> str:
    """Render inline markdown on ALREADY HTML-escaped text."""
    code_slots: List[str] = []

    def _stash_code(m: re.Match) -> str:
        idx = len(code_slots)
        code_slots.append(f"<code>{m.group(1)}</code>")
        return f"\x00CODE{idx}\x00"

    s = _INLINE_CODE_RE.sub(_stash_code, escaped_line)

    def _safe_link(m: re.Match) -> str:
        label, url = m.group(1), m.group(2)
        if re.match(r"^https?://", url, re.I):
            return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{label}</a>'
        return label

    s = _SAFE_LINK_RE.sub(_safe_link, s)
    s = _BOLD_RE.sub(r"<strong>\1</strong>", s)
    s = _ITALIC_RE.sub(r"<em>\1</em>", s)
    for idx, code_html in enumerate(code_slots):
        s = s.replace(f"\x00CODE{idx}\x00", code_html)
    return s


def render_markdown_safe(text: str) -> str:
    """Escape HTML first, then convert headings, code blocks, lists, and safe http(s) links."""
    escaped = html_mod.escape(text or "", quote=True)
    lines = escaped.split("\n")
    out: List[str] = []
    in_code = False
    code_buf: List[str] = []
    in_list = False

    def _close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for line in lines:
        if line.startswith("```"):
            _close_list()
            if in_code:
                out.append("<pre><code>" + "\n".join(code_buf) + "</code></pre>")
                code_buf = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue

        hm = re.match(r"^(#{1,4})\s+(.*)$", line)
        if hm:
            _close_list()
            lvl = min(4, len(hm.group(1)))
            out.append(f"<h{lvl}>{_render_inline_md(hm.group(2))}</h{lvl}>")
            continue

        lm = re.match(r"^\s*[-*]\s+(.*)$", line)
        if lm:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_render_inline_md(lm.group(1))}</li>")
            continue

        _close_list()
        if not line.strip():
            continue
        out.append(f"<p>{_render_inline_md(line)}</p>")

    if in_code:
        out.append("<pre><code>" + "\n".join(code_buf) + "</code></pre>")
    _close_list()
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Strict HTML sanitizer for `rex capture --format=html`
# ---------------------------------------------------------------------------

def _sanitize_style(raw_style: str) -> str:
    if not raw_style:
        return ""
    safe_parts: List[str] = []
    for decl in raw_style.split(";"):
        decl = decl.strip()
        if not decl or ":" not in decl:
            continue
        prop, val = decl.split(":", 1)
        prop_clean = prop.strip().lower()
        val_clean = val.strip()
        if prop_clean not in _ALLOWED_STYLE_PROPS or not val_clean:
            continue
        val_low = val_clean.lower()
        if any(tok in val_low for tok in _UNSAFE_STYLE_TOKENS):
            continue
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in val_clean):
            continue
        safe_parts.append(f"{prop_clean}: {val_clean}")
    return "; ".join(safe_parts)


class _TerminalHTMLSanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._drop_depth = 0
        self._open_stack: List[Tuple[str, str]] = []
        # Each line: [start_stack_copy, parts_list, sep_after, has_content]
        self._lines: List[List[Any]] = [[[], [], "", False]]
        self._pending_div_break = False

    def _flush_pending_break(self) -> None:
        if self._pending_div_break:
            self._pending_div_break = False
            self._lines.append([list(self._open_stack), [], "", False])

    def _emit_open(self, tag: str, rendered: str) -> None:
        self._flush_pending_break()
        self._lines[-1][1].append(rendered)
        self._lines[-1][3] = True
        self._open_stack.append((tag, rendered))

    def _emit_close_until(self, tag: str) -> None:
        idx = -1
        for i in range(len(self._open_stack) - 1, -1, -1):
            if self._open_stack[i][0] == tag:
                idx = i
                break
        if idx == -1:
            return
        while len(self._open_stack) > idx:
            popped_tag, _ = self._open_stack.pop()
            self._lines[-1][1].append(f"</{popped_tag}>")
        if tag == "div":
            self._pending_div_break = True

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth > 0:
            return
        if t == "br":
            self._flush_pending_break()
            self._lines[-1][2] = "<br>"
            self._lines.append([list(self._open_stack), [], "", False])
            return
        if t not in ("div", "span"):
            return
        clean_style = ""
        for k, v in attrs:
            if k.lower() == "style" and v is not None:
                clean_style = _sanitize_style(v)
                break
        if clean_style:
            rendered = f'<{t} style="{html_mod.escape(clean_style, quote=True)}">'
        else:
            rendered = f"<{t}>"
        self._emit_open(t, rendered)

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            return
        if self._drop_depth > 0:
            return
        if t == "br":
            self._flush_pending_break()
            self._lines[-1][2] = "<br>"
            self._lines.append([list(self._open_stack), [], "", False])
            return
        if t in ("div", "span"):
            self.handle_starttag(t, attrs)
            self.handle_endtag(t)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0:
            return
        if t in ("div", "span"):
            self._emit_close_until(t)

    def handle_data(self, data: str) -> None:
        if self._drop_depth > 0 or not data:
            return
        normalized = data.replace("\r\n", "\n").replace("\r", "\n")
        if self._pending_div_break:
            if normalized.startswith("\n"):
                self._pending_div_break = False
            else:
                self._flush_pending_break()
        chunks = normalized.split("\n")
        for i, chunk in enumerate(chunks):
            if i > 0:
                self._lines[-1][2] = "\n"
                self._lines.append([list(self._open_stack), [], "", False])
            if chunk:
                self._lines[-1][1].append(html_mod.escape(chunk, quote=True))
                self._lines[-1][3] = True

    def finish(self, max_lines: int) -> str:
        while self._open_stack:
            popped_tag, _ = self._open_stack.pop()
            self._lines[-1][1].append(f"</{popped_tag}>")

        lines = self._lines
        if len(lines) > 1 and not lines[-1][3]:
            tail_parts = lines[-1][1]
            lines.pop()
            lines[-1][1].extend(tail_parts)
            lines[-1][2] = ""

        if max_lines > 0 and len(lines) > max_lines:
            kept = lines[-max_lines:]
            prefix = "".join(rendered for _, rendered in kept[0][0])
        else:
            kept = lines
            prefix = ""

        out_chunks: List[str] = [prefix] if prefix else []
        for idx, entry in enumerate(kept):
            out_chunks.extend(entry[1])
            if idx < len(kept) - 1 and entry[2]:
                out_chunks.append(entry[2])
        return "".join(out_chunks)


def sanitize_terminal_html(raw: str, max_lines: int = TERMINAL_MAX_LINES) -> str:
    """Allow only div/span/br + safe inline style props, dropping scripts/events, capped to tail max_lines."""
    if not raw:
        return ""
    parser = _TerminalHTMLSanitizer()
    parser.feed(raw)
    parser.close()
    return parser.finish(max_lines=max_lines)


# ---------------------------------------------------------------------------
# State aggregation & change fingerprint
# ---------------------------------------------------------------------------

def is_rex_available(rex_bin: str) -> bool:
    """Return True if rex_bin resolves to an executable binary."""
    if not isinstance(rex_bin, str) or not rex_bin.strip():
        return False
    if "/" in rex_bin or (os.sep != "/" and os.sep in rex_bin):
        return os.path.isfile(rex_bin) and os.access(rex_bin, os.X_OK)
    return bool(shutil.which(rex_bin))


def _resolve_allowed_handoff(repo_dir: Path, file_name: Any) -> Tuple[Optional[Path], Optional[str]]:
    """Validate a handoff basename against current scan_handoffs and <repo>/handoffs/."""
    if not isinstance(file_name, str) or not file_name:
        return (None, "handoff file name is required")
    if (
        "/" in file_name
        or "\\" in file_name
        or ".." in file_name
        or "\x00" in file_name
        or Path(file_name).name != file_name
    ):
        return (None, "invalid handoff file name")

    handoffs_dir = repo_dir / "handoffs"
    allowed = {h["name"] for h in scan_handoffs(handoffs_dir)}
    if file_name not in allowed:
        return (None, "handoff not found")

    try:
        handoffs_real = handoffs_dir.resolve()
        target_real = (handoffs_dir / file_name).resolve()
        target_real.relative_to(handoffs_real)
    except (OSError, ValueError):
        return (None, "handoff path outside handoffs directory")

    if target_real == handoffs_real or not target_real.is_file():
        return (None, "handoff not found")

    return (target_real, None)


def _resolve_allowed_repo_file(repo_dir: Path, raw_path: Any) -> Tuple[Optional[Path], Optional[str]]:
    """Validate a repo-relative path or file:// URL to a regular file inside repo_dir (never .git/)."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        return (None, "file path is required")
    if "\x00" in raw_path:
        return (None, "invalid file path")
    path_str = raw_path.strip()
    if path_str.startswith("-"):
        return (None, "invalid file path")

    is_url = path_str.lower().startswith("file://")
    if is_url:
        path_str = path_str[len("file://"):]
        if path_str.lower().startswith("localhost/"):
            path_str = path_str[len("localhost"):]
    if "#" in path_str:
        path_str = path_str.split("#", 1)[0]
    if is_url:
        path_str = unquote(path_str)
    if not path_str or "\x00" in path_str or path_str.startswith("-"):
        return (None, "invalid file path")

    try:
        repo_real = repo_dir.resolve()
    except OSError:
        return (None, "repo not found")

    candidate = Path(path_str)
    if candidate.is_absolute():
        try:
            rel = candidate.relative_to(repo_real)
        except ValueError:
            try:
                rel = candidate.relative_to(repo_dir.absolute())
            except ValueError:
                return (None, "file is outside the repo")
    elif is_url:
        return (None, "invalid file URL")
    else:
        rel = candidate

    parts = rel.parts
    if not parts or ".." in parts or parts[0] == ".git":
        return (None, "invalid file path")

    try:
        target_real = (repo_real / rel).resolve()
        rel_real = target_real.relative_to(repo_real)
    except (OSError, ValueError):
        return (None, "file is outside the repo")
    if rel_real.parts and rel_real.parts[0] == ".git":
        return (None, "invalid file path")
    if not target_real.is_file():
        return (None, "file not found")
    return (target_real, None)


def _resolve_terminal_target(repo_dir: Path, target: Any) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Resolve 'lead' or a running worker terminal from handoffs/OPEN.md."""
    if target is None or target == "":
        norm = "lead"
    elif isinstance(target, str):
        norm = target.strip() or "lead"
    else:
        return (None, None, "invalid terminal target")

    open_info = parse_open_md(repo_dir / "handoffs" / "OPEN.md")
    if norm == "lead":
        terminal = open_info["terminal"]
        if not terminal:
            return (None, None, "no active Jarvis terminal in OPEN.md")
        return ("lead", terminal, None)

    running_terms = {w["terminal"] for w in open_info["workers"] if w.get("terminal")}
    if norm not in running_terms:
        return (None, None, "terminal not listed in OPEN.md")
    return (norm, norm, None)


class UIConfig:
    def __init__(
        self,
        repo_dir: Path,
        port: int = DEFAULT_PORT,
        transcript: Optional[Path] = None,
        agy_brain_dir: Optional[Path] = None,
        jarvis_home: Optional[Path] = None,
        jarvis_bin: Optional[Path] = None,
        rex_bin: Union[str, Path] = "rex",
        token: Optional[str] = None,
        open_rex: bool = False,
        max_messages: int = DEFAULT_MAX_MESSAGES,
        quota_refresh: bool = True,
        provider_bin: Optional[Path] = None,
    ) -> None:
        self.repo_dir = repo_dir.resolve()
        self.port = port
        self.transcript = transcript.resolve() if transcript is not None else None
        self.agy_brain_dir = (
            agy_brain_dir.resolve()
            if agy_brain_dir is not None
            else (Path.home() / ".gemini" / "antigravity-cli" / "brain")
        )
        env_home = os.environ.get("JARVIS_HOME")
        self.jarvis_home = (
            jarvis_home.resolve()
            if jarvis_home is not None
            else (Path(env_home).expanduser() if env_home else (Path.home() / ".jarvis"))
        )
        self.jarvis_bin = (
            jarvis_bin.resolve()
            if jarvis_bin is not None
            else (self.repo_dir / "handoffs" / "bin" / "jarvis")
        )
        self.rex_bin = str(rex_bin) if rex_bin else "rex"
        self.token = token if token is not None else secrets.token_urlsafe(32)
        self.open_rex = open_rex
        self.max_messages = max_messages
        self.quota_refresh = bool(quota_refresh)
        self.provider_bin = (
            provider_bin.resolve()
            if provider_bin is not None
            else (self.jarvis_bin.parent / "jarvis-provider.py")
        )


def resolve_agy_quota_refresh_min(
    conf: Dict[str, str],
    env: Optional[Dict[str, str]] = None,
) -> int:
    """Resolve JARVIS_AGY_QUOTA_REFRESH_MIN from jarvis.conf/local conf or env (0–1440, default 15)."""
    env_map = os.environ if env is None else env
    raw = conf.get("JARVIS_AGY_QUOTA_REFRESH_MIN")
    if raw is None or raw == "":
        raw = env_map.get("JARVIS_AGY_QUOTA_REFRESH_MIN")
    if raw is None or raw == "":
        return AGY_QUOTA_REFRESH_DEFAULT_MIN
    s = str(raw).strip()
    if re.fullmatch(r"[0-9]{1,4}", s) and int(s) <= 1440:
        return int(s)
    return AGY_QUOTA_REFRESH_DEFAULT_MIN


class AgyQuotaRefresher:
    """Thread-safe non-blocking background refresher for ~/.jarvis/agy-quota.json."""

    def __init__(
        self,
        cfg: UIConfig,
        retry_sec: float = AGY_QUOTA_REFRESH_RETRY_SEC,
        timeout_sec: int = AGY_QUOTA_REFRESH_TIMEOUT_SEC,
        clock=time.monotonic,
        wall_clock=time.time,
    ) -> None:
        self.cfg = cfg
        self.retry_sec = retry_sec
        self.timeout_sec = timeout_sec
        self.clock = clock
        self.wall_clock = wall_clock
        self._lock = threading.Lock()
        self._running = False
        self._last_attempt: Optional[float] = None
        self._thread: Optional[threading.Thread] = None

    def _tried_is_recent(self, refresh_min: int, now_s: int) -> bool:
        tried_path = self.cfg.jarvis_home / "agy-quota.tried"
        try:
            lines = tried_path.read_text(encoding="utf-8", errors="replace").splitlines()
            first = lines[0].strip() if lines else ""
        except OSError:
            return False
        if not re.fullmatch(r"[0-9]+", first):
            return False
        tried_ts = int(first)
        return tried_ts <= now_s and (now_s - tried_ts) < refresh_min * 60

    def maybe_trigger(
        self,
        lead_agent: str,
        conf: Optional[Dict[str, str]] = None,
    ) -> bool:
        """Spawn a background refresh when agy leads and a refresh is due. Never blocks."""
        if not self.cfg.quota_refresh:
            return False
        if (lead_agent or "").lower() != "agy":
            return False
        provider_bin = self.cfg.provider_bin
        if provider_bin is None or not provider_bin.is_file():
            return False

        conf_map = parse_conf(self.cfg.repo_dir) if conf is None else conf
        refresh_min = resolve_agy_quota_refresh_min(conf_map)
        if refresh_min <= 0:
            return False

        now_s = int(self.wall_clock())
        if self._tried_is_recent(refresh_min, now_s):
            return False

        with self._lock:
            if self._running:
                return False
            now_m = self.clock()
            if self._last_attempt is not None and (now_m - self._last_attempt) < self.retry_sec:
                return False
            self._running = True
            self._last_attempt = now_m
            cmd = [
                sys.executable,
                "-I",
                "-B",
                str(provider_bin),
                "--home",
                str(self.cfg.jarvis_home),
                "--refresh-agy-quota",
            ]
            t = threading.Thread(target=self._run, args=(cmd,), daemon=True)
            self._thread = t
            t.start()
            return True

    def _run(self, cmd: List[str]) -> None:
        try:
            subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=self.timeout_sec,
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        finally:
            with self._lock:
                self._running = False

    def wait(self, timeout: float = 5.0) -> None:
        """Wait for the most recently spawned refresh thread (for deterministic tests)."""
        with self._lock:
            t = self._thread
        if t is not None:
            t.join(timeout=timeout)


def build_state(cfg: UIConfig) -> Dict[str, Any]:
    handoffs_dir = cfg.repo_dir / "handoffs"
    state_dir = handoffs_dir / ".jarvis"
    open_path = handoffs_dir / "OPEN.md"

    conf = parse_conf(cfg.repo_dir)
    open_info = parse_open_md(open_path)
    lead_owner = read_lead_owner(cfg.repo_dir)
    handoffs = scan_handoffs(handoffs_dir)
    quota = read_quota(cfg.jarvis_home, state_dir)

    t_path, t_fmt = discover_transcript(
        cfg.repo_dir,
        cfg.transcript,
        cfg.agy_brain_dir,
        open_info,
        conf,
        lead_owner=lead_owner,
    )
    parsed = parse_transcript(t_path, fmt=t_fmt, max_messages=cfg.max_messages)

    lead_agent = (
        str(lead_owner.get("agent") or "")
        or open_info["agent"]
        or conf.get("JARVIS_LEAD_AGENT", "")
        or (parsed["format"] or "claude")
    )
    lead_model = (
        parsed["model"]
        or str(lead_owner.get("model") or "")
        or open_info["model"]
        or conf.get("JARVIS_LEAD_MODEL", "")
    )
    ctx_limit = parsed["context_limit"]
    if lead_agent == "agy" and parsed["format"] is None:
        ctx_limit = AGY_CONTEXT_LIMIT
    ctx_used = parsed["context_used"]
    ctx_pct = round((ctx_used / ctx_limit) * 100.0, 1) if (ctx_used is not None and ctx_limit > 0) else None

    return {
        "repo": {
            "name": cfg.repo_dir.name,
            "path": str(cfg.repo_dir.resolve()),
        },
        "lead": {
            "agent": lead_agent,
            "model": lead_model,
            "terminal": open_info["terminal"],
            "external": open_info["external"],
            "usage_band": open_info["usage_band"],
            "usage_band_raw": open_info["usage_band_raw"],
        },
        "context": {
            "used_tokens": ctx_used,
            "limit_tokens": ctx_limit,
            "percent": ctx_pct,
            "model": parsed["model"] or lead_model or None,
            "usage": parsed["usage"],
        },
        "quota": quota,
        "workers": open_info["workers"],
        "questions": open_info["questions"],
        "waiting": open_info["waiting"],
        "handoffs": handoffs,
        "working": parsed["working"],
        "active_tools": parsed["active_tools"],
        "active_tools_summary": parsed["active_tools_summary"],
        "messages": parsed["messages"],
        "transcript_source": {
            "format": parsed["format"],
            "available": t_path is not None and t_path.is_file(),
            "name": t_path.name if t_path is not None else None,
        },
        "rex_available": is_rex_available(cfg.rex_bin),
        "updated_at": _now_iso(),
    }


def state_fingerprint(cfg: UIConfig) -> Tuple[Any, ...]:
    """Cheap stat-based fingerprint for SSE change detection."""
    handoffs_dir = cfg.repo_dir / "handoffs"
    state_dir = handoffs_dir / ".jarvis"
    open_path = handoffs_dir / "OPEN.md"

    conf = parse_conf(cfg.repo_dir)
    open_info = parse_open_md(open_path)
    lead_owner = read_lead_owner(cfg.repo_dir)
    t_path, _ = discover_transcript(
        cfg.repo_dir,
        cfg.transcript,
        cfg.agy_brain_dir,
        open_info,
        conf,
        lead_owner=lead_owner,
    )

    handoff_sigs: List[Tuple[str, int, int]] = []
    try:
        for entry in sorted(handoffs_dir.iterdir(), key=lambda p: p.name):
            if entry.name.endswith(".md") and entry.name not in _EXCLUDED_HANDOFFS and entry.is_file():
                handoff_sigs.append(_stat_sig(entry))
    except OSError:
        pass

    return (
        _stat_sig(open_path),
        tuple(handoff_sigs),
        _stat_sig(t_path),
        _stat_sig(state_dir / "session.json"),
        _stat_sig(state_dir / "lead-owner.json"),
        _stat_sig(handoffs_dir / "jarvis.conf"),
        _stat_sig(handoffs_dir / "jarvis.local.conf"),
        _stat_sig(cfg.jarvis_home / "agy-quota.json"),
        _stat_sig(cfg.jarvis_home / "usage.json"),
        _stat_sig(state_dir / "usage.json"),
    )


# ---------------------------------------------------------------------------
# Embedded single-file web UI (warm editorial monochrome, T3-Code-inspired)
# ---------------------------------------------------------------------------

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Jarvis</title>
<style>
  :root {
    --bg: #faf9f6;
    --surface: #ffffff;
    --subtle: #f2efe9;
    --subtle-hover: #eae6dd;
    --border: #e6e2d8;
    --border-strong: #d4cfc3;
    --ink: #1c1b19;
    --ink-muted: #66625a;
    --ink-soft: #969187;
    --accent: #22201d;
    --accent-ink: #faf9f6;
    --user-bg: #efece4;
    --code-bg: #f3f0e8;
    --green: #2f724b;
    --green-bg: rgba(47, 114, 75, 0.10);
    --amber: #9e6412;
    --amber-bg: rgba(158, 100, 18, 0.11);
    --red: #a93b2d;
    --red-bg: rgba(169, 59, 45, 0.11);
    --shadow: 0 4px 16px rgba(28, 27, 25, 0.08);
    --radius: 10px;
    --font-sans: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", "Segoe UI", system-ui, sans-serif;
    --font-mono: "SF Mono", ui-monospace, Menlo, Consolas, monospace;
  }

  @media (prefers-color-scheme: dark) {
    :root:not([data-theme="light"]) {
      --bg: #141413;
      --surface: #1b1a18;
      --subtle: #232220;
      --subtle-hover: #2c2b28;
      --border: #2d2c29;
      --border-strong: #3e3c38;
      --ink: #eceae4;
      --ink-muted: #9e9a90;
      --ink-soft: #706c64;
      --accent: #eceae4;
      --accent-ink: #141413;
      --user-bg: #252420;
      --code-bg: #201f1c;
      --green: #61b581;
      --green-bg: rgba(97, 181, 129, 0.14);
      --amber: #e0a444;
      --amber-bg: rgba(224, 164, 68, 0.15);
      --red: #e06d5e;
      --red-bg: rgba(224, 109, 94, 0.16);
      --shadow: 0 6px 20px rgba(0, 0, 0, 0.35);
    }
  }

  :root[data-theme="dark"] {
    --bg: #141413;
    --surface: #1b1a18;
    --subtle: #232220;
    --subtle-hover: #2c2b28;
    --border: #2d2c29;
    --border-strong: #3e3c38;
    --ink: #eceae4;
    --ink-muted: #9e9a90;
    --ink-soft: #706c64;
    --accent: #eceae4;
    --accent-ink: #141413;
    --user-bg: #252420;
    --code-bg: #201f1c;
    --green: #61b581;
    --green-bg: rgba(97, 181, 129, 0.14);
    --amber: #e0a444;
    --amber-bg: rgba(224, 164, 68, 0.15);
    --red: #e06d5e;
    --red-bg: rgba(224, 109, 94, 0.16);
    --shadow: 0 6px 20px rgba(0, 0, 0, 0.35);
  }

  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    background: var(--bg);
    color: var(--ink);
    font-family: var(--font-sans);
    font-size: 14.5px;
    line-height: 1.6;
    -webkit-font-smoothing: antialiased;
  }

  .app {
    display: flex;
    flex-direction: column;
    height: 100dvh;
    overflow: hidden;
  }

  /* Top bar */
  .topbar {
    flex: 0 0 auto;
    height: 48px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 0 16px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
  }
  .top-left {
    display: flex;
    align-items: center;
    gap: 8px;
    flex: 1 1 auto;
    min-width: 0;
  }
  .top-right {
    display: flex;
    align-items: center;
    gap: 8px;
    flex: 0 0 auto;
    min-width: 0;
  }
  .repo-name {
    font-weight: 600;
    font-size: 14px;
    letter-spacing: -0.01em;
    white-space: nowrap;
    flex-shrink: 0;
  }
  #leadBadge {
    display: inline-block;
    min-width: 0;
    max-width: 220px;
    overflow: hidden;
    text-overflow: ellipsis;
    vertical-align: middle;
  }
  .pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 3px 9px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--subtle);
    color: var(--ink-muted);
    font-size: 12px;
    line-height: 1.3;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }
  .pill.mono { font-family: var(--font-mono); font-size: 11.5px; }
  .pill.green { color: var(--green); background: var(--green-bg); border-color: transparent; }
  .pill.amber { color: var(--amber); background: var(--amber-bg); border-color: transparent; }
  .pill.red { color: var(--red); background: var(--red-bg); border-color: transparent; }
  .pill.stale {
    color: var(--ink-soft);
    background: var(--subtle);
    border-color: var(--border);
    opacity: 0.78;
  }
  .ctx-bar, .q-bar {
    display: inline-flex;
    width: 34px;
    height: 5px;
    border-radius: 99px;
    background: rgba(127, 127, 127, 0.22);
    overflow: hidden;
    flex: 0 0 auto;
  }
  .q-bar { width: 28px; }
  .ctx-fill, .q-fill {
    display: block;
    height: 100%;
    background: var(--ink-muted);
    border-radius: 99px;
    transition: width 0.25s ease, background-color 0.2s ease;
  }
  .ctx-fill.green, .q-fill.green { background: var(--green); }
  .ctx-fill.amber, .q-fill.amber { background: var(--amber); }
  .ctx-fill.red, .q-fill.red { background: var(--red); }
  .q-item {
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }
  .q-item.green { color: var(--green); }
  .q-item.amber { color: var(--amber); }
  .q-item.red { color: var(--red); }
  .q-sep {
    color: var(--ink-soft);
    opacity: 0.65;
  }
  .q-stale {
    color: var(--ink-soft);
    font-size: 11px;
  }
  .pill.stale .q-item { color: var(--ink-soft); }
  .pill.stale .q-fill { background: var(--ink-soft); }

  .btn-icon {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 30px;
    padding: 0 10px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--ink);
    font-family: var(--font-sans);
    font-size: 12.5px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
  }
  .btn-icon:not(:disabled):hover { background: var(--subtle); }
  .btn-icon:disabled { opacity: 0.4; cursor: not-allowed; }
  .btn-icon.active {
    background: var(--accent);
    color: var(--accent-ink);
    border-color: var(--accent);
  }
  .btn-icon.active:not(:disabled):hover {
    background: var(--accent);
    opacity: 0.9;
  }

  .view-switch {
    display: inline-flex;
    align-items: center;
    padding: 2px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--subtle);
    gap: 2px;
  }
  .seg-btn {
    height: 24px;
    padding: 0 10px;
    border: 0;
    border-radius: 6px;
    background: transparent;
    color: var(--ink-muted);
    font-family: var(--font-sans);
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
  }
  .seg-btn:hover { color: var(--ink); }
  .seg-btn.active {
    background: var(--surface);
    color: var(--ink);
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
  }

  /* Terminal pane */
  .terminal-pane {
    flex: 1 1 auto;
    min-width: 0;
    display: flex;
    flex-direction: column;
    position: relative;
    background: #111110;
  }
  .term-subbar {
    flex: 0 0 auto;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 8px 14px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    flex-wrap: wrap;
  }
  .term-targets {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
    min-width: 0;
  }
  .term-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 26px;
    padding: 0 10px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--subtle);
    color: var(--ink-muted);
    font-family: var(--font-sans);
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
  }
  .term-pill:hover { color: var(--ink); background: var(--subtle-hover); }
  .term-pill.active {
    background: var(--accent);
    color: var(--accent-ink);
    border-color: var(--accent);
  }
  .term-subbar-right {
    display: flex;
    align-items: center;
    gap: 8px;
    flex: 0 0 auto;
  }
  .term-live-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--green);
    flex: 0 0 auto;
  }
  .term-live-dot.paused { background: var(--amber); }
  .term-screen-wrap {
    flex: 1 1 auto;
    min-height: 0;
    min-width: 0;
    position: relative;
    display: flex;
    flex-direction: column;
    background: #111110;
  }
  .term-screen {
    flex: 1 1 auto;
    min-height: 0;
    min-width: 0;
    overflow: auto;
    padding: 14px 16px;
    background: #111110;
    color: #eceae4;
    font-family: var(--font-mono);
    font-size: 12.5px;
    line-height: 1.4;
    white-space: pre;
    word-break: normal;
    overflow-wrap: normal;
    tab-size: 4;
    font-variant-ligatures: none;
  }
  .term-screen > div:not(.term-empty) {
    min-width: max-content;
  }
  .term-empty {
    color: #8f8b82;
    font-family: var(--font-sans);
    font-size: 13px;
    white-space: normal;
  }
  .term-jump-btn { bottom: 16px; }
  .term-controls {
    flex: 0 0 auto;
    border-top: 1px solid var(--border);
    background: var(--surface);
    padding: 10px 16px 12px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .term-keys {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }
  .term-key-btn {
    height: 28px;
    min-width: 34px;
    padding: 0 9px;
    border-radius: 7px;
    border: 1px solid var(--border-strong);
    background: var(--bg);
    color: var(--ink);
    font-family: var(--font-mono);
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
  }
  .term-key-btn:not(:disabled):hover { background: var(--subtle); }
  .term-key-btn:disabled { opacity: 0.4; cursor: not-allowed; }
  .term-input-row {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-top: 8px;
  }
  .term-input-row input {
    flex: 1 1 auto;
    height: 32px;
    padding: 0 11px;
    border-radius: 8px;
    border: 1px solid var(--border-strong);
    background: var(--bg);
    color: var(--ink);
    font-family: var(--font-mono);
    font-size: 13px;
    outline: none;
  }
  .term-input-row input:focus { border-color: var(--ink-muted); }
  .term-input-row input:disabled { opacity: 0.5; cursor: not-allowed; }
  .term-readonly {
    font-size: 12.5px;
    color: var(--ink-muted);
    padding: 2px 0;
  }
  .term-status {
    min-height: 16px;
    font-size: 11.5px;
    color: var(--ink-soft);
    display: flex;
    justify-content: space-between;
    gap: 10px;
    font-variant-numeric: tabular-nums;
  }
  .term-status .err { color: var(--red); }
  .term-status .ok { color: var(--green); }

  .conn-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--ink-soft);
    flex: 0 0 auto;
  }
  .conn-dot.live { background: var(--green); }
  .conn-dot.reconnecting { background: var(--amber); }
  .conn-dot.offline { background: var(--red); }

  /* Workspace body */
  .workspace {
    flex: 1 1 auto;
    min-height: 0;
    display: flex;
    position: relative;
  }
  .chat-pane {
    flex: 1 1 auto;
    min-width: 0;
    display: flex;
    flex-direction: column;
    position: relative;
  }
  .timeline-scroll {
    flex: 1 1 auto;
    overflow-y: auto;
    padding: 24px 20px 32px;
  }
  .timeline {
    max-width: 78ch;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
    gap: 18px;
  }

  .empty-state {
    margin: 56px auto 0;
    max-width: 46ch;
    text-align: center;
    color: var(--ink-muted);
  }
  .empty-state h2 {
    margin: 0 0 6px;
    font-size: 16px;
    font-weight: 600;
    color: var(--ink);
  }
  .empty-state p { margin: 0; font-size: 13.5px; }

  /* Messages */
  .msg-user {
    align-self: flex-end;
    max-width: min(86%, 60ch);
    background: var(--user-bg);
    border: 1px solid var(--border);
    border-radius: 14px 14px 4px 14px;
    padding: 10px 14px;
  }
  .msg-pending {
    opacity: 0.78;
    border-style: dashed;
    border-color: var(--border-strong);
  }
  .pending-pill {
    font-style: italic;
    color: var(--ink-muted);
  }
  .msg-assistant {
    align-self: stretch;
    padding: 2px 0;
  }
  .msg-assistant + .msg-assistant {
    border-top: 1px solid var(--border);
    padding-top: 16px;
  }
  .msg-assistant .prose { line-height: 1.65; }
  .msg-copy-btn {
    margin-left: auto;
    padding: 1px 8px;
    border: 0;
    border-radius: 6px;
    background: transparent;
    color: var(--ink-soft);
    font: inherit;
    font-size: 11px;
    cursor: pointer;
    opacity: 0;
    transition: opacity 0.12s ease, background 0.12s ease;
  }
  .msg-assistant:hover .msg-copy-btn,
  .msg-copy-btn:focus-visible,
  .msg-copy-btn.copied { opacity: 1; }
  .msg-copy-btn:hover { background: var(--subtle); color: var(--ink-muted); }
  @media (hover: none) { .msg-copy-btn { opacity: 1; } }
  .msg-meta {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 5px;
    font-size: 11.5px;
    color: var(--ink-soft);
    font-variant-numeric: tabular-nums;
  }
  .msg-meta .role {
    font-weight: 600;
    color: var(--ink-muted);
  }

  /* Watcher divider */
  .msg-watcher {
    align-self: stretch;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 6px;
    margin: 0;
  }
  .watcher-rule {
    align-self: stretch;
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .watcher-rule::before,
  .watcher-rule::after {
    content: "";
    flex: 1 1 auto;
    height: 1px;
    background: var(--border);
  }
  .watcher-btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 2px 9px;
    border-radius: 999px;
    border: 0;
    background: transparent;
    color: var(--ink-soft);
    font-size: 11px;
    cursor: pointer;
  }
  .watcher-btn:hover { background: var(--subtle); color: var(--ink-muted); }
  .watcher-group-list {
    width: 100%;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .watcher-item-time {
    display: block;
    margin-bottom: 4px;
    font-family: var(--font-sans);
    font-size: 11px;
    color: var(--ink-soft);
  }
  .watcher-body {
    width: 100%;
    padding: 10px 12px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--subtle);
    color: var(--ink-muted);
    font-family: var(--font-mono);
    font-size: 12px;
    white-space: pre-wrap;
    word-break: break-word;
  }

  /* Tool chip */
  .tool-block {
    margin: 4px 0 10px;
  }
  .tool-toggle {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 1px 6px 1px 2px;
    margin-left: -2px;
    border: 0;
    border-radius: 6px;
    background: transparent;
    color: var(--ink-soft);
    font: inherit;
    font-size: 12px;
    cursor: pointer;
  }
  .tool-toggle:hover { color: var(--ink-muted); background: var(--subtle); }
  .tool-toggle .chev {
    display: inline-block;
    width: 10px;
    font-size: 10px;
    transition: transform 0.15s ease;
  }
  .tool-toggle[aria-expanded="true"] .chev { transform: rotate(90deg); }
  .tool-list {
    margin: 6px 0 0 5px;
    padding: 2px 0 2px 12px;
    border-left: 1px solid var(--border-strong);
    display: flex;
    flex-direction: column;
    gap: 3px;
    max-height: 280px;
    overflow-y: auto;
    font-size: 12.5px;
    color: var(--ink-muted);
  }
  .tool-item {
    display: flex;
    align-items: baseline;
    gap: 8px;
    min-width: 0;
  }
  .tool-item .t-badge {
    flex: 0 0 auto;
    min-width: 46px;
    padding: 0 6px;
    border-radius: 4px;
    background: var(--subtle);
    color: var(--ink-soft);
    font-size: 10.5px;
    font-weight: 600;
    letter-spacing: 0.02em;
    text-align: center;
  }
  .tool-item .t-badge.b-edit,
  .tool-item .t-badge.b-write { color: var(--amber); background: var(--amber-bg); }
  .tool-item .t-badge.b-run { color: var(--green); background: var(--green-bg); }
  .tool-item .t-sum {
    min-width: 0;
    font-family: var(--font-mono);
    font-size: 11.5px;
    overflow-wrap: anywhere;
  }

  /* Markdown prose */
  .prose > *:first-child { margin-top: 0; }
  .prose > *:last-child { margin-bottom: 0; }
  .prose p { margin: 0 0 11px; }
  .prose h1, .prose h2, .prose h3, .prose h4 {
    margin: 14px 0 6px;
    font-weight: 600;
    line-height: 1.35;
    letter-spacing: -0.01em;
  }
  .prose h1 { font-size: 17px; }
  .prose h2 { font-size: 15.5px; }
  .prose h3 { font-size: 14.5px; }
  .prose ul, .prose ol { margin: 0 0 11px; padding-left: 22px; }
  .prose li { margin: 5px 0; }
  .prose li > ul, .prose li > ol { margin: 4px 0 0; }
  .prose li::marker { color: var(--ink-soft); }
  .prose ol > li::marker { font-variant-numeric: tabular-nums; font-size: 0.92em; }
  .prose .prose-section {
    margin: 14px 0 6px;
    font-size: 13px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ink);
  }
  .prose code {
    font-family: var(--font-mono);
    font-size: 0.86em;
    padding: 1px 5px;
    border-radius: 5px;
    border: 1px solid var(--border);
    background: var(--subtle);
    color: var(--ink);
  }
  .prose pre {
    margin: 0;
    padding: 10px 12px;
    background: var(--code-bg);
    overflow-x: auto;
  }
  .prose pre code {
    display: block;
    padding: 0;
    border: 0;
    background: transparent;
    font-size: 12.5px;
    line-height: 1.5;
    white-space: pre;
  }
  .prose .code-block {
    margin: 8px 0 12px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--code-bg);
    overflow: hidden;
  }
  .prose .code-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 3px 6px 3px 12px;
    border-bottom: 1px solid var(--border);
    background: var(--subtle);
    font-size: 11px;
    color: var(--ink-soft);
  }
  .prose .code-lang { font-family: var(--font-mono); text-transform: lowercase; }
  .code-copy-btn {
    padding: 1px 8px;
    border: 0;
    border-radius: 5px;
    background: transparent;
    color: var(--ink-soft);
    font: inherit;
    font-size: 11px;
    cursor: pointer;
  }
  .code-copy-btn:hover { background: var(--subtle-hover); color: var(--ink); }
  .prose .diff-add { display: inline-block; min-width: 100%; color: var(--green); background: var(--green-bg); }
  .prose .diff-del { display: inline-block; min-width: 100%; color: var(--red); background: var(--red-bg); }
  .prose .diff-hunk { color: var(--ink-soft); }
  .prose .md-table-wrap {
    margin: 8px 0 12px;
    overflow-x: auto;
    border: 1px solid var(--border);
    border-radius: 8px;
  }
  .prose .md-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12.5px;
    line-height: 1.45;
    font-variant-numeric: tabular-nums;
  }
  .prose .md-table th,
  .prose .md-table td {
    padding: 6px 10px;
    border-bottom: 1px solid var(--border);
    text-align: left;
    vertical-align: top;
  }
  .prose .md-table th {
    background: var(--subtle);
    font-weight: 600;
    color: var(--ink);
    white-space: nowrap;
  }
  .prose .md-table tbody tr:last-child td { border-bottom: 0; }
  .prose .md-table .al-c { text-align: center; }
  .prose .md-table .al-r { text-align: right; }
  .prose blockquote {
    margin: 8px 0 12px;
    padding: 6px 12px;
    border-left: 3px solid var(--border-strong);
    border-radius: 0 6px 6px 0;
    background: var(--subtle);
    color: var(--ink-muted);
  }
  .prose .md-hr {
    margin: 14px 0;
    border: 0;
    border-top: 1px solid var(--border);
  }
  .prose .file-chip {
    display: inline-flex;
    align-items: baseline;
    gap: 4px;
    max-width: 100%;
    padding: 0 6px;
    border: 1px solid var(--border);
    border-radius: 5px;
    background: var(--surface);
    color: var(--ink);
    font: inherit;
    font-family: var(--font-mono);
    font-size: 0.86em;
    line-height: 1.5;
    vertical-align: baseline;
    overflow-wrap: anywhere;
    text-align: left;
  }
  .prose button.file-chip { cursor: pointer; }
  .prose button.file-chip:hover { background: var(--subtle); border-color: var(--border-strong); }
  .prose .file-chip svg { flex: 0 0 auto; align-self: center; color: var(--ink-soft); }
  .prose .file-chip .fc-line { color: var(--ink-soft); }
  .prose .file-chip code { padding: 0; border: 0; background: transparent; font-size: 1em; }
  .prose a {
    color: var(--ink);
    text-decoration: underline;
    text-underline-offset: 2px;
  }

  /* Working indicator */
  .working-row {
    display: flex;
    align-items: center;
    gap: 9px;
    color: var(--ink-muted);
    font-size: 13px;
    padding: 4px 0;
  }
  .pulse {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--ink-muted);
    animation: pulse 1.4s ease-in-out infinite;
  }
  @keyframes pulse {
    0%, 100% { opacity: 0.25; transform: scale(0.85); }
    50% { opacity: 1; transform: scale(1.05); }
  }

  /* Jump button */
  .jump-btn {
    position: absolute;
    left: 50%;
    bottom: 92px;
    transform: translateX(-50%);
    padding: 6px 14px;
    border-radius: 999px;
    border: 1px solid var(--border-strong);
    background: var(--surface);
    color: var(--ink);
    font-size: 12.5px;
    font-weight: 500;
    box-shadow: var(--shadow);
    cursor: pointer;
    z-index: 10;
  }
  .jump-btn:hover { background: var(--subtle); }
  .hidden { display: none !important; }

  /* Composer */
  .composer-wrap {
    flex: 0 0 auto;
    border-top: 1px solid var(--border);
    background: var(--surface);
    padding: 12px 20px 14px;
  }
  .composer-inner {
    max-width: 74ch;
    margin: 0 auto;
  }
  .composer-box {
    display: flex;
    align-items: flex-end;
    gap: 8px;
    padding: 8px 10px 8px 12px;
    border-radius: 12px;
    border: 1px solid var(--border-strong);
    background: var(--bg);
  }
  .composer-box:focus-within {
    border-color: var(--ink-muted);
  }
  .composer-box textarea {
    flex: 1 1 auto;
    border: 0;
    outline: none;
    resize: none;
    background: transparent;
    color: var(--ink);
    font-family: var(--font-sans);
    font-size: 14px;
    line-height: 1.5;
    min-height: 24px;
    max-height: 180px;
    padding: 2px 0;
  }
  .composer-box textarea:disabled {
    color: var(--ink-soft);
    cursor: not-allowed;
  }
  .send-btn {
    flex: 0 0 auto;
    height: 32px;
    padding: 0 14px;
    border-radius: 8px;
    border: 0;
    background: var(--accent);
    color: var(--accent-ink);
    font-family: var(--font-sans);
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
  }
  .send-btn:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }
  .composer-status {
    margin-top: 6px;
    min-height: 18px;
    font-size: 12px;
    color: var(--ink-soft);
    display: flex;
    justify-content: space-between;
    gap: 12px;
  }
  .composer-status .err { color: var(--red); }
  .composer-status .ok { color: var(--green); }

  /* Click-outside scrim & side drawer */
  .drawer-scrim {
    position: absolute;
    inset: 0;
    z-index: 15;
    background: rgba(0, 0, 0, 0.28);
  }
  .side-panel {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: 20;
    width: min(340px, 88vw);
    border-left: 1px solid var(--border);
    background: var(--surface);
    box-shadow: var(--shadow);
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .side-panel.collapsed { display: none !important; }
  .side-panel-head {
    flex: 0 0 auto;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
    background: var(--surface);
    font-size: 13px;
    font-weight: 600;
    color: var(--ink);
  }
  .side-close-btn {
    width: 28px;
    height: 28px;
    padding: 0;
    justify-content: center;
    font-size: 13px;
    line-height: 1;
  }
  .side-panel-body {
    flex: 1 1 auto;
    min-height: 0;
    overflow-y: auto;
    padding: 14px 16px 18px;
    display: flex;
    flex-direction: column;
    gap: 18px;
  }
  .panel-section h3 {
    margin: 0 0 8px;
    font-size: 11.5px;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--ink-soft);
    display: flex;
    justify-content: space-between;
  }
  .card {
    padding: 10px 12px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--bg);
    margin-bottom: 8px;
    font-size: 13px;
  }
  .card:last-child { margin-bottom: 0; }
  .card-title {
    font-weight: 600;
    color: var(--ink);
    margin-bottom: 3px;
    word-break: break-word;
  }
  .card-sub {
    font-size: 12px;
    color: var(--ink-muted);
    word-break: break-word;
  }
  .card-meta {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 6px;
    font-size: 11.5px;
    color: var(--ink-soft);
    font-family: var(--font-mono);
  }
  .card-bullets {
    margin: 6px 0 0;
    padding-left: 16px;
    font-size: 12px;
    color: var(--ink-muted);
  }
  .card-bullets li { margin: 2px 0; }
  .card-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 8px;
  }
  .card-action {
    margin-top: 8px;
    padding: 4px 9px;
    border-radius: 6px;
    border: 1px solid var(--border-strong);
    background: var(--surface);
    color: var(--ink);
    font-family: var(--font-sans);
    font-size: 12px;
    cursor: pointer;
  }
  .card-actions .card-action { margin-top: 0; }
  .card-action:not(:disabled):hover { background: var(--subtle); }
  .card-action:disabled { opacity: 0.45; cursor: not-allowed; }
  .card-feedback {
    margin-top: 6px;
    font-size: 11.5px;
    color: var(--ink-muted);
    word-break: break-word;
  }
  .card-feedback.ok { color: var(--green); }
  .card-feedback.err { color: var(--red); }
  .muted-empty {
    font-size: 12.5px;
    color: var(--ink-soft);
    padding: 4px 0;
  }

  @media (max-width: 900px) {
    .topbar { padding: 0 10px; gap: 8px; }
    .top-left, .top-right { gap: 6px; }
    #leadBadge { max-width: 140px; }
    .pill { padding: 2px 7px; gap: 5px; }
  }
  @media (max-width: 760px) {
    .pill.hide-sm { display: none; }
  }
  @media (max-width: 640px) {
    #leadBadge { max-width: 96px; }
  }
</style>
</head>
<body>
<div class="app">
  <header class="topbar">
    <div class="top-left">
      <span class="repo-name" id="repoName">Jarvis</span>
      <span class="pill mono" id="leadBadge">connecting…</span>
      <span class="pill mono hide-sm hidden" id="ctxBadge">
        <span id="ctxText"></span>
        <span class="ctx-bar"><span class="ctx-fill" id="ctxFill"></span></span>
      </span>
      <span class="pill mono hide-sm hidden" id="quotaBadge"></span>
    </div>
    <div class="top-right">
      <div class="view-switch hidden" id="viewSwitch" role="tablist" aria-label="View mode">
        <button class="seg-btn active" id="chatBtn" type="button" role="tab" aria-selected="true">Chat</button>
        <button class="seg-btn" id="termBtn" type="button" role="tab" aria-selected="false">Terminal</button>
      </div>
      <button class="btn-icon hidden" id="diffBtn" type="button" title="Open branch diff in Rex">Diff</button>
      <button class="btn-icon" id="drawerBtn" type="button" aria-expanded="false" aria-controls="sidePanel">Status</button>
      <button class="btn-icon" id="themeBtn" type="button" title="Toggle light/dark theme">Theme</button>
      <span class="conn-dot" id="connDot" title="Disconnected"></span>
    </div>
  </header>

  <div class="workspace">
    <main class="chat-pane" id="chatPane">
      <div class="timeline-scroll" id="timelineScroll">
        <div class="timeline" id="timeline">
          <div class="empty-state">
            <h2>Connecting to Jarvis…</h2>
            <p>Loading live transcript and OPEN.md state.</p>
          </div>
        </div>
      </div>

      <button class="jump-btn hidden" id="jumpBtn" type="button">Jump to latest ↓</button>

      <div class="composer-wrap">
        <div class="composer-inner">
          <div class="composer-box">
            <textarea id="composer" rows="1" placeholder="Message Jarvis… (Enter to send, Shift+Enter for newline)"></textarea>
            <button class="send-btn" id="sendBtn" type="button">Send</button>
          </div>
          <div class="composer-status">
            <span id="statusMsg"></span>
            <span id="terminalHint"></span>
          </div>
        </div>
      </div>
    </main>

    <section class="terminal-pane hidden" id="terminalPane" aria-label="Live terminal">
      <div class="term-subbar">
        <div class="term-targets" id="termTargets"></div>
        <div class="term-subbar-right">
          <button class="btn-icon" id="termPauseBtn" type="button" title="Pause or resume live terminal polling">
            <span class="term-live-dot" id="termLiveDot"></span>
            <span id="termPauseText">Live</span>
          </button>
          <button class="btn-icon" id="nativeRexBtn" type="button" title="Pop out to native Rex terminal">Native Rex</button>
        </div>
      </div>

      <div class="term-screen-wrap">
        <div class="term-screen" id="term-screen">
          <div class="term-empty">Loading terminal…</div>
        </div>
        <button class="jump-btn term-jump-btn hidden" id="termJumpBtn" type="button">Jump to bottom ↓</button>
      </div>

      <div class="term-controls" id="termControls">
        <div id="termLeadControls">
          <div class="term-keys" id="termKeys">
            <button class="term-key-btn" type="button" data-send-key="enter">Enter</button>
            <button class="term-key-btn" type="button" data-send-key="esc">Esc</button>
            <button class="term-key-btn" type="button" data-send-key="ctrl+c">Ctrl-C</button>
            <button class="term-key-btn" type="button" data-send-key="up">↑</button>
            <button class="term-key-btn" type="button" data-send-key="down">↓</button>
            <button class="term-key-btn" type="button" data-send-key="tab">Tab</button>
          </div>
          <div class="term-input-row">
            <input type="text" id="termInput" placeholder="Send text to Jarvis… (Enter to send)" autocomplete="off">
            <button class="send-btn" id="termSendBtn" type="button">Send</button>
          </div>
        </div>
        <div class="term-readonly hidden" id="termReadonlyNote">
          Read-only worker view — use Native Rex above to interact directly.
        </div>
        <div class="term-status">
          <span id="termStatus"></span>
          <span id="termMeta"></span>
        </div>
      </div>
    </section>

    <div class="drawer-scrim hidden" id="drawerScrim"></div>

    <aside class="side-panel collapsed" id="sidePanel" aria-hidden="true" aria-label="Status">
      <div class="side-panel-head">
        <span>Status</span>
        <button class="btn-icon side-close-btn" id="drawerCloseBtn" type="button" aria-label="Close status panel" title="Close (Esc)">✕</button>
      </div>
      <div class="side-panel-body">
        <section class="panel-section">
          <h3><span>Open Questions</span><span id="qCount">0</span></h3>
          <div id="questionsList"></div>
        </section>
        <section class="panel-section">
          <h3><span>Running Workers</span><span id="wCount">0</span></h3>
          <div id="workersList"></div>
        </section>
        <section class="panel-section">
          <h3><span>Pending Handoffs</span><span id="hCount">0</span></h3>
          <div id="handoffsList"></div>
        </section>
        <section class="panel-section hidden" id="waitingSection">
          <h3><span>Waiting on Jarvis</span><span id="waitCount">0</span></h3>
          <div id="waitingList"></div>
        </section>
      </div>
    </aside>
  </div>
</div>

<script>
(function() {
  "use strict";

  const el = {
    repoName: document.getElementById("repoName"),
    leadBadge: document.getElementById("leadBadge"),
    ctxBadge: document.getElementById("ctxBadge"),
    ctxText: document.getElementById("ctxText"),
    ctxFill: document.getElementById("ctxFill"),
    quotaBadge: document.getElementById("quotaBadge"),
    viewSwitch: document.getElementById("viewSwitch"),
    chatBtn: document.getElementById("chatBtn"),
    termBtn: document.getElementById("termBtn"),
    diffBtn: document.getElementById("diffBtn"),
    drawerBtn: document.getElementById("drawerBtn"),
    themeBtn: document.getElementById("themeBtn"),
    connDot: document.getElementById("connDot"),
    chatPane: document.getElementById("chatPane"),
    terminalPane: document.getElementById("terminalPane"),
    termTargets: document.getElementById("termTargets"),
    termPauseBtn: document.getElementById("termPauseBtn"),
    termLiveDot: document.getElementById("termLiveDot"),
    termPauseText: document.getElementById("termPauseText"),
    nativeRexBtn: document.getElementById("nativeRexBtn"),
    termScreen: document.getElementById("term-screen"),
    termJumpBtn: document.getElementById("termJumpBtn"),
    termLeadControls: document.getElementById("termLeadControls"),
    termKeys: document.getElementById("termKeys"),
    termInput: document.getElementById("termInput"),
    termSendBtn: document.getElementById("termSendBtn"),
    termReadonlyNote: document.getElementById("termReadonlyNote"),
    termStatus: document.getElementById("termStatus"),
    termMeta: document.getElementById("termMeta"),
    timelineScroll: document.getElementById("timelineScroll"),
    timeline: document.getElementById("timeline"),
    jumpBtn: document.getElementById("jumpBtn"),
    composer: document.getElementById("composer"),
    sendBtn: document.getElementById("sendBtn"),
    statusMsg: document.getElementById("statusMsg"),
    terminalHint: document.getElementById("terminalHint"),
    sidePanel: document.getElementById("sidePanel"),
    drawerCloseBtn: document.getElementById("drawerCloseBtn"),
    drawerScrim: document.getElementById("drawerScrim"),
    qCount: document.getElementById("qCount"),
    questionsList: document.getElementById("questionsList"),
    wCount: document.getElementById("wCount"),
    workersList: document.getElementById("workersList"),
    hCount: document.getElementById("hCount"),
    handoffsList: document.getElementById("handoffsList"),
    waitingSection: document.getElementById("waitingSection"),
    waitCount: document.getElementById("waitCount"),
    waitingList: document.getElementById("waitingList"),
  };

  let currentState = null;
  let sending = false;
  let pendingSend = null;
  let followBottom = true;
  let statusTimer = null;
  let activeView = "chat";
  let termTarget = "lead";
  let termPaused = false;
  let termTimer = null;
  let termRefreshTimer = null;
  let termInFlight = false;
  let termKeyBusy = false;
  let termSendBusy = false;
  let lastTermHtml = null;
  let termFollowBottom = true;
  let termStatusTimer = null;
  const topActionBusy = { diff: false, nativeRex: false };
  const workerFocusBusy = new Set();
  const handoffActionState = new Map();
  const expandedTools = new Set();
  const expandedWatchers = new Set();

  // Theme handling (auto -> light -> dark)
  const THEMES = ["auto", "light", "dark"];
  let themeIdx = Math.max(0, THEMES.indexOf(localStorage.getItem("jarvis_ui_theme") || "auto"));
  function applyTheme() {
    const t = THEMES[themeIdx];
    if (t === "auto") {
      document.documentElement.removeAttribute("data-theme");
    } else {
      document.documentElement.setAttribute("data-theme", t);
    }
    el.themeBtn.textContent = t === "auto" ? "Auto" : (t === "dark" ? "Dark" : "Light");
    localStorage.setItem("jarvis_ui_theme", t);
  }
  applyTheme();
  el.themeBtn.addEventListener("click", function() {
    themeIdx = (themeIdx + 1) % THEMES.length;
    applyTheme();
  });

  // Side drawer: always starts collapsed; dismissible via X, outside scrim, Esc, or Status button
  function isDrawerOpen() {
    return !el.sidePanel.classList.contains("collapsed");
  }
  function setDrawerOpen(open, restoreFocus) {
    const shouldOpen = Boolean(open);
    el.sidePanel.classList.toggle("collapsed", !shouldOpen);
    el.sidePanel.setAttribute("aria-hidden", shouldOpen ? "false" : "true");
    el.drawerBtn.classList.toggle("active", shouldOpen);
    el.drawerBtn.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
    el.drawerScrim.classList.toggle("hidden", !shouldOpen);
    if (shouldOpen) {
      el.drawerCloseBtn.focus({ preventScroll: true });
    } else if (restoreFocus) {
      el.drawerBtn.focus({ preventScroll: true });
    }
  }
  el.drawerBtn.addEventListener("click", function() {
    setDrawerOpen(!isDrawerOpen());
  });
  el.drawerCloseBtn.addEventListener("click", function() {
    setDrawerOpen(false, true);
  });
  el.drawerScrim.addEventListener("click", function() {
    setDrawerOpen(false);
  });
  document.addEventListener("keydown", function(ev) {
    if (ev.key === "Escape" && isDrawerOpen()) {
      ev.preventDefault();
      setDrawerOpen(false, true);
    }
  });

  // Safe XSS-proof HTML escaping & markdown rendering
  function escapeHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function unescapeHtml(str) {
    return String(str)
      .replace(/&lt;/g, "<")
      .replace(/&gt;/g, ">")
      .replace(/&quot;/g, '"')
      .replace(/&#39;/g, "'")
      .replace(/&amp;/g, "&");
  }

  // Render context for links and copy buttons; renderTimeline refreshes it.
  const mdCtx = { repoPath: "", rexAvail: false };
  const copyStore = new Map();
  const copiedKeys = new Set();
  let mdCodeCounter = 0;
  const FILE_ICON_SVG =
    '<svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">' +
    '<path d="M4 1.75h5.25L12.5 5v9.25H4z"/><path d="M9 1.75V5.25h3.5"/></svg>';

  // Turn a markdown link target into a file chip, or null when it isn't a file link.
  function renderFileChip(labelHtml, escapedUrl) {
    let url = unescapeHtml(escapedUrl);
    if (/^[a-z][a-z0-9+.-]*:/i.test(url) && !/^file:\/\//i.test(url)) return null;
    if (url.charAt(0) === "#") return null;
    let isFileUrl = false;
    if (/^file:\/\//i.test(url)) {
      isFileUrl = true;
      url = url.replace(/^file:\/\/(localhost)?/i, "");
    }
    let frag = "";
    const hashAt = url.indexOf("#");
    if (hashAt >= 0) {
      frag = url.slice(hashAt + 1);
      url = url.slice(0, hashAt);
    }
    try { url = decodeURIComponent(url); } catch (_) { /* keep raw */ }
    if (!url || url.indexOf("\u0000") >= 0) return null;

    let suffix = "";
    const lm = /^L(\d+)(?:-L?(\d+))?$/.exec(frag);
    if (lm) suffix = ":" + lm[1] + (lm[2] ? "-" + lm[2] : "");

    const root = (mdCtx.repoPath || "").replace(/\/+$/, "");
    let rel = null;
    if (url.charAt(0) === "/") {
      if (root && url.indexOf(root + "/") === 0) rel = url.slice(root.length + 1);
    } else if (!isFileUrl) {
      rel = url.replace(/^\.\//, "");
    }
    if (rel !== null) {
      const parts = rel.split("/");
      if (!rel || parts.indexOf("..") >= 0 || parts[0] === ".git" || rel.charAt(0) === "-") rel = null;
    }

    const plainLabel = unescapeHtml(labelHtml.replace(/<[^>]*>/g, ""));
    const showSuffix = suffix && !plainLabel.endsWith(suffix) ? '<span class="fc-line">' + suffix + "</span>" : "";
    const inner = FILE_ICON_SVG + "<span>" + labelHtml + "</span>" + showSuffix;
    if (rel !== null && mdCtx.rexAvail) {
      const relEsc = escapeHtml(rel);
      return '<button type="button" class="file-chip" data-open-file="' + relEsc + '" title="Open ' + relEsc + ' in Rex">' + inner + "</button>";
    }
    return '<span class="file-chip" title="' + escapeHtml(rel !== null ? rel : url) + '">' + inner + "</span>";
  }

  function renderEmphasis(s) {
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>");
    return s;
  }

  function renderInline(escaped) {
    const slots = [];
    function slot(htmlStr) {
      slots.push(htmlStr);
      return "\u0000S" + (slots.length - 1) + "\u0000";
    }
    let s = escaped.replace(/`([^`]+)`/g, function(_, code) {
      return slot("<code>" + code + "</code>");
    });
    s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, function(_, label, url) {
      const labelHtml = renderEmphasis(label);
      if (/^https?:\/\//i.test(url)) {
        return slot('<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + labelHtml + "</a>");
      }
      const chip = renderFileChip(labelHtml, url);
      return chip ? slot(chip) : labelHtml;
    });
    s = renderEmphasis(s);
    // Slots may nest (code inside a link label), so expand until none remain.
    for (let pass = 0; pass < 3 && s.indexOf("\u0000S") >= 0; pass++) {
      s = s.replace(/\u0000S(\d+)\u0000/g, function(_, n) { return slots[Number(n)] || ""; });
    }
    return s;
  }

  function renderCodeBlock(lang, escapedLines, keyPrefix) {
    const key = keyPrefix + ":code" + (mdCodeCounter++);
    copyStore.set(key, unescapeHtml(escapedLines.join("\n")));
    let body;
    if (lang.toLowerCase() === "diff" || lang.toLowerCase() === "patch") {
      body = escapedLines.map(function(l) {
        if (l.indexOf("@@") === 0) return '<span class="diff-hunk">' + l + "</span>";
        if (l.charAt(0) === "+") return '<span class="diff-add">' + l + "</span>";
        if (l.charAt(0) === "-") return '<span class="diff-del">' + l + "</span>";
        return l;
      }).join("\n");
    } else {
      body = escapedLines.join("\n");
    }
    return (
      '<div class="code-block"><div class="code-head"><span class="code-lang">' + escapeHtml(lang || "text") + "</span>" +
      '<button class="code-copy-btn" type="button" data-copy-code="' + escapeHtml(key) + '">' +
      (copiedKeys.has(key) ? "Copied" : "Copy") + "</button></div>" +
      "<pre><code>" + body + "</code></pre></div>"
    );
  }

  function splitTableRow(line) {
    let t = line.trim();
    if (t.charAt(0) === "|") t = t.slice(1);
    if (t.endsWith("|") && !t.endsWith("\\|")) t = t.slice(0, -1);
    return t.replace(/\\\|/g, "\u0001").split("|").map(function(c) {
      return c.trim().replace(/\u0001/g, "|");
    });
  }

  const TABLE_SEP_RE = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/;
  const HR_RE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
  const FENCE_RE = /^\s*```\s*([A-Za-z0-9_+#.-]+)?/;
  const LIST_RE = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
  const QUOTE_RE = /^\s{0,3}&gt;\s?(.*)$/;
  const SECTION_RE = /^\*\*([^*]+)\*\*:?$/;

  function indentWidth(ws) {
    return ws.replace(/\t/g, "    ").length;
  }

  // Block renderer over already-escaped lines.
  function renderBlocks(lines, keyPrefix) {
    const out = [];
    const listStack = [];
    let para = [];

    function flushPara() {
      if (!para.length) return;
      if (para.length === 1) {
        const sm = SECTION_RE.exec(para[0].trim());
        if (sm) {
          out.push('<div class="prose-section">' + renderInline(sm[1]) + "</div>");
          para = [];
          return;
        }
      }
      out.push("<p>" + para.map(function(l) { return renderInline(l.trim()); }).join("<br>") + "</p>");
      para = [];
    }
    function closeLists(toDepth) {
      while (listStack.length > toDepth) {
        const top = listStack.pop();
        out.push("</li></" + top.type + ">");
      }
    }
    function nextNonBlank(from) {
      for (let k = from; k < lines.length; k++) if (lines[k].trim()) return lines[k];
      return null;
    }

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];

      const fm = FENCE_RE.exec(line);
      if (fm) {
        flushPara();
        const inList = listStack.length > 0 && indentWidth(/^\s*/.exec(line)[0]) > 0;
        if (!inList) closeLists(0);
        const buf = [];
        let j = i + 1;
        while (j < lines.length && !/^\s*```\s*$/.test(lines[j])) {
          buf.push(lines[j]);
          j++;
        }
        out.push(renderCodeBlock(fm[1] || "", buf, keyPrefix));
        i = j;
        continue;
      }

      if (!line.trim()) {
        flushPara();
        const nxt = nextNonBlank(i + 1);
        if (listStack.length && !(nxt !== null && (LIST_RE.test(nxt) || /^\s+\S/.test(nxt) || FENCE_RE.test(nxt)))) {
          closeLists(0);
        }
        continue;
      }

      if (HR_RE.test(line)) {
        flushPara();
        closeLists(0);
        out.push('<hr class="md-hr">');
        continue;
      }

      const hm = /^(#{1,6})\s+(.*)$/.exec(line);
      if (hm) {
        flushPara();
        closeLists(0);
        const lvl = Math.min(4, hm[1].length);
        out.push("<h" + lvl + ">" + renderInline(hm[2]) + "</h" + lvl + ">");
        continue;
      }

      if (line.indexOf("|") >= 0 && i + 1 < lines.length && TABLE_SEP_RE.test(lines[i + 1]) && lines[i + 1].indexOf("|") >= 0) {
        flushPara();
        closeLists(0);
        const head = splitTableRow(line);
        const aligns = splitTableRow(lines[i + 1]).map(function(c) {
          const l = c.charAt(0) === ":";
          const r = c.endsWith(":");
          return l && r ? "al-c" : r ? "al-r" : "";
        });
        function cell(tag, txt, idx) {
          const al = aligns[idx] ? ' class="' + aligns[idx] + '"' : "";
          return "<" + tag + al + ">" + renderInline(txt) + "</" + tag + ">";
        }
        const rows = [];
        let j = i + 2;
        while (j < lines.length && lines[j].trim() && lines[j].indexOf("|") >= 0) {
          rows.push(splitTableRow(lines[j]));
          j++;
        }
        const th = head.map(function(c, idx) { return cell("th", c, idx); }).join("");
        const tb = rows.map(function(r) {
          const cells = [];
          for (let c = 0; c < head.length; c++) cells.push(cell("td", r[c] || "", c));
          return "<tr>" + cells.join("") + "</tr>";
        }).join("");
        out.push(
          '<div class="md-table-wrap"><table class="md-table"><thead><tr>' + th +
          "</tr></thead><tbody>" + tb + "</tbody></table></div>"
        );
        i = j - 1;
        continue;
      }

      if (QUOTE_RE.test(line)) {
        flushPara();
        closeLists(0);
        const inner = [];
        let j = i;
        while (j < lines.length && QUOTE_RE.test(lines[j])) {
          inner.push(QUOTE_RE.exec(lines[j])[1]);
          j++;
        }
        out.push("<blockquote>" + renderBlocks(inner, keyPrefix) + "</blockquote>");
        i = j - 1;
        continue;
      }

      const lm = LIST_RE.exec(line);
      if (lm) {
        flushPara();
        const indent = indentWidth(lm[1]);
        const ordered = /\d/.test(lm[2]);
        const type = ordered ? "ol" : "ul";
        while (listStack.length && listStack[listStack.length - 1].indent > indent) {
          closeLists(listStack.length - 1);
        }
        let top = listStack[listStack.length - 1];
        if (top && top.indent === indent && top.type !== type) {
          closeLists(listStack.length - 1);
          top = listStack[listStack.length - 1];
        }
        if (!top || indent > top.indent) {
          const start = ordered ? parseInt(lm[2], 10) : 1;
          out.push(ordered ? (start !== 1 ? '<ol start="' + start + '"><li>' : "<ol><li>") : "<ul><li>");
          listStack.push({ type: type, indent: indent });
        } else {
          out.push("</li><li>");
        }
        out.push(renderInline(lm[3]));
        continue;
      }

      if (listStack.length && /^\s+\S/.test(line)) {
        out.push("<br>" + renderInline(line.trim()));
        continue;
      }

      closeLists(0);
      para.push(line);
    }
    flushPara();
    closeLists(0);
    return out.join("");
  }

  function renderMarkdown(raw, keyPrefix) {
    const escaped = escapeHtml(raw);
    mdCodeCounter = 0;
    return renderBlocks(escaped.split("\n"), keyPrefix || "md");
  }

  function fmtTokens(n) {
    if (n == null) return "";
    if (n >= 1000000) return (n / 1000000).toFixed(n % 1000000 === 0 ? 0 : 1) + "M";
    if (n >= 1000) return Math.round(n / 1000) + "k";
    return String(n);
  }

  function fmtTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function fmtElapsed(startedStr) {
    if (!startedStr) return "";
    const s = String(startedStr).trim();
    let d = null;
    const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?$/.exec(s);
    if (m) {
      d = new Date(
        parseInt(m[1], 10),
        parseInt(m[2], 10) - 1,
        parseInt(m[3], 10),
        parseInt(m[4], 10),
        parseInt(m[5], 10),
        m[6] ? parseInt(m[6], 10) : 0
      );
    } else if (s.indexOf("T") !== -1) {
      d = new Date(s);
    }
    if (!d || isNaN(d.getTime())) return "";
    const diffMs = Date.now() - d.getTime();
    if (diffMs < -60000) return "";
    const mins = Math.floor(Math.max(0, diffMs) / 60000);
    if (mins < 1) return "<1m";
    if (mins < 60) return mins + "m";
    if (mins < 1440) {
      const h = Math.floor(mins / 60);
      const rem = mins % 60;
      return rem ? (h + "h " + rem + "m") : (h + "h");
    }
    const days = Math.floor(mins / 1440);
    const hrs = Math.floor((mins % 1440) / 60);
    return hrs ? (days + "d " + hrs + "h") : (days + "d");
  }

  async function postAction(payload) {
    try {
      const res = await fetch("/api/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(function() { return {}; });
      if (!res.ok || data.ok === false) {
        return { ok: false, error: data.error || ("Action failed (" + res.status + ")"), data: data };
      }
      return { ok: true, data: data };
    } catch (_) {
      return { ok: false, error: "Network error while running action", data: {} };
    }
  }

  function isNearBottom() {
    const s = el.timelineScroll;
    return (s.scrollHeight - s.scrollTop - s.clientHeight) < 84;
  }

  function scrollToBottom() {
    el.timelineScroll.scrollTop = el.timelineScroll.scrollHeight;
    followBottom = true;
    el.jumpBtn.classList.add("hidden");
  }

  el.timelineScroll.addEventListener("scroll", function() {
    const near = isNearBottom();
    followBottom = near;
    el.jumpBtn.classList.toggle("hidden", near);
  });

  el.jumpBtn.addEventListener("click", scrollToBottom);

  function setStatus(msg, cls) {
    if (statusTimer) clearTimeout(statusTimer);
    el.statusMsg.textContent = msg || "";
    el.statusMsg.className = cls || "";
    if (msg && cls === "ok") {
      statusTimer = setTimeout(function() {
        el.statusMsg.textContent = "";
        el.statusMsg.className = "";
      }, 3500);
    }
  }

  function setConn(state) {
    el.connDot.className = "conn-dot " + state;
    el.connDot.title = state === "live" ? "Connected (live)" : (state === "reconnecting" ? "Reconnecting…" : "Disconnected");
  }

  function clampPct(n) {
    const v = Number(n);
    if (!isFinite(v)) return 0;
    return Math.max(0, Math.min(100, Math.round(v)));
  }

  function usedBarLevel(pct) {
    if (pct >= 75) return "red";
    if (pct >= 50) return "amber";
    return "green";
  }

  function agyRemainingLevel(pct, windowKind) {
    if (windowKind === "7d") {
      if (pct <= 15) return "red";
      if (pct <= 40) return "amber";
      return "green";
    }
    if (pct <= 20) return "red";
    if (pct <= 50) return "amber";
    return "green";
  }

  function worstLevel(levels) {
    const rank = { green: 1, amber: 2, red: 3 };
    let best = "";
    for (let i = 0; i < levels.length; i++) {
      const lv = levels[i];
      if (rank[lv] && (!best || rank[lv] > rank[best])) best = lv;
    }
    return best;
  }

  function fmtAgeMin(ageMin) {
    if (ageMin == null || !isFinite(Number(ageMin))) return "";
    const m = Math.max(0, Math.floor(Number(ageMin)));
    if (m < 1) return "<1m ago";
    if (m < 60) return m + "m ago";
    if (m < 1440) {
      const h = Math.floor(m / 60);
      const rem = m % 60;
      return rem ? (h + "h " + rem + "m ago") : (h + "h ago");
    }
    const d = Math.floor(m / 1440);
    const h = Math.floor((m % 1440) / 60);
    return h ? (d + "d " + h + "h ago") : (d + "d ago");
  }

  function renderQuotaBarItem(label, pct, suffix, level) {
    const p = clampPct(pct);
    const cls = (level === "green" || level === "amber" || level === "red") ? level : "";
    return (
      '<span class="q-item' + (cls ? " " + cls : "") + '">' +
        "<span>" + escapeHtml(label) + "</span>" +
        '<span class="q-bar"><span class="q-fill' + (cls ? " " + cls : "") + '" style="width:' + p + '%"></span></span>' +
        "<span>" + escapeHtml(String(p) + (suffix || "%")) + "</span>" +
      "</span>"
    );
  }

  function renderHeader(st) {
    const repo = (st.repo && st.repo.name) || "Jarvis";
    el.repoName.textContent = repo;
    el.repoName.title = repo;
    document.title = "Jarvis · " + repo;

    const lead = st.lead || {};
    const parts = [];
    if (lead.agent) parts.push(lead.agent);
    if (lead.model) parts.push(lead.model);
    const leadLabel = parts.length ? parts.join(" · ") : "no lead";
    el.leadBadge.textContent = leadLabel;
    el.leadBadge.title = leadLabel;

    const ctx = st.context || {};
    if (ctx.used_tokens != null && ctx.limit_tokens) {
      const pct = clampPct((ctx.used_tokens / ctx.limit_tokens) * 100);
      const ctxLevel = usedBarLevel(pct);
      el.ctxText.textContent = fmtTokens(ctx.used_tokens) + " / " + fmtTokens(ctx.limit_tokens) + " · " + pct + "%";
      el.ctxFill.style.width = pct + "%";
      el.ctxFill.className = "ctx-fill " + ctxLevel;
      el.ctxBadge.className = "pill mono hide-sm " + ctxLevel;
      el.ctxBadge.title =
        "Context: " + Number(ctx.used_tokens).toLocaleString() +
        " / " + Number(ctx.limit_tokens).toLocaleString() +
        " tokens (" + pct + "%)";
    } else {
      el.ctxBadge.className = "pill mono hide-sm hidden";
      el.ctxFill.className = "ctx-fill";
      el.ctxFill.style.width = "0%";
      el.ctxBadge.title = "";
    }

    // Quota badge
    const q = st.quota || {};
    el.quotaBadge.className = "pill mono hide-sm";
    el.quotaBadge.title = "";
    if (lead.agent === "agy" && q.agy) {
      const items = [];
      const levels = [];
      const tipParts = [];
      if (q.agy.five_hour) {
        const p5 = clampPct(q.agy.five_hour.remaining_pct);
        const l5 = agyRemainingLevel(p5, "5h");
        items.push(renderQuotaBarItem("5h", p5, "%", l5));
        levels.push(l5);
        tipParts.push("5h: " + p5 + "% left" + (q.agy.five_hour.resets ? " (resets " + q.agy.five_hour.resets + ")" : ""));
      }
      if (q.agy.weekly) {
        const p7 = clampPct(q.agy.weekly.remaining_pct);
        const l7 = agyRemainingLevel(p7, "7d");
        items.push(renderQuotaBarItem("7d", p7, "%", l7));
        levels.push(l7);
        tipParts.push("7d: " + p7 + "% left" + (q.agy.weekly.resets ? " (resets " + q.agy.weekly.resets + ")" : ""));
      }
      const staleSuffix = q.agy.stale ? '<span class="q-stale">(stale)</span>' : "";
      el.quotaBadge.innerHTML = items.join('<span class="q-sep">·</span>') + staleSuffix;
      if (q.agy.stale) {
        el.quotaBadge.classList.add("stale");
      } else {
        const badgeBand = (q.agy.band === "green" || q.agy.band === "amber" || q.agy.band === "red")
          ? q.agy.band
          : worstLevel(levels);
        if (badgeBand) el.quotaBadge.classList.add(badgeBand);
      }
      const ageStr = fmtAgeMin(q.agy.age_min);
      const head = "Agy quota" + (ageStr ? " (" + ageStr + (q.agy.stale ? ", stale" : "") + ")" : (q.agy.stale ? " (stale)" : ""));
      el.quotaBadge.title = tipParts.length ? (head + " — " + tipParts.join(" · ")) : head;
    } else if (q.claude) {
      const items = [];
      const levels = [];
      const tipParts = [];
      const p5 = clampPct(q.claude.five_hour_used_pct);
      const l5 = usedBarLevel(p5);
      items.push(renderQuotaBarItem("5h", p5, "% used", l5));
      levels.push(l5);
      tipParts.push("5h: " + p5 + "% used");
      if (q.claude.seven_day_used_pct != null) {
        const p7 = clampPct(q.claude.seven_day_used_pct);
        const l7 = usedBarLevel(p7);
        items.push(renderQuotaBarItem("7d", p7, "% used", l7));
        levels.push(l7);
        tipParts.push("7d: " + p7 + "% used");
      }
      const staleSuffix = q.claude.stale ? '<span class="q-stale">(stale)</span>' : "";
      el.quotaBadge.innerHTML = items.join('<span class="q-sep">·</span>') + staleSuffix;
      if (q.claude.stale) {
        el.quotaBadge.classList.add("stale");
      } else {
        const badgeBand = worstLevel(levels);
        if (badgeBand) el.quotaBadge.classList.add(badgeBand);
      }
      const ageStr = fmtAgeMin(q.claude.age_min);
      const head = "Claude usage" + (ageStr ? " (" + ageStr + (q.claude.stale ? ", stale" : "") + ")" : (q.claude.stale ? " (stale)" : ""));
      el.quotaBadge.title = head + " — " + tipParts.join(" · ");
    } else if (lead.usage_band) {
      el.quotaBadge.textContent = lead.usage_band;
      if (lead.usage_band === "green" || lead.usage_band === "amber" || lead.usage_band === "red") {
        el.quotaBadge.classList.add(lead.usage_band);
      }
      if (lead.usage_band_raw) el.quotaBadge.title = "Usage band: " + lead.usage_band_raw;
    } else {
      el.quotaBadge.textContent = "";
      el.quotaBadge.classList.add("hidden");
    }

    const wLen = (st.workers || []).length;
    const qLen = (st.questions || []).length;
    const hLen = (st.handoffs || []).length;
    const summaryBits = [];
    if (wLen) summaryBits.push(wLen + (wLen === 1 ? " worker" : " workers"));
    if (qLen) summaryBits.push(qLen + " Q");
    if (hLen) summaryBits.push(hLen + (hLen === 1 ? " handoff" : " handoffs"));
    el.drawerBtn.textContent = summaryBits.length ? "Status · " + summaryBits.join(" · ") : "Status";

    // Top bar Rex actions & Chat | Terminal switch
    const hasTerm = Boolean(lead.terminal);
    const rexAvail = Boolean(st.rex_available);
    el.viewSwitch.classList.toggle("hidden", !rexAvail);
    el.diffBtn.classList.toggle("hidden", !rexAvail);
    el.diffBtn.disabled = !rexAvail || topActionBusy.diff;
    el.chatBtn.classList.toggle("active", activeView === "chat");
    el.chatBtn.setAttribute("aria-selected", activeView === "chat" ? "true" : "false");
    el.termBtn.classList.toggle("active", activeView === "terminal");
    el.termBtn.setAttribute("aria-selected", activeView === "terminal" ? "true" : "false");

    // Composer enabled state
    el.composer.disabled = !hasTerm || sending;
    el.sendBtn.disabled = !hasTerm || sending;
    if (!hasTerm) {
      el.composer.placeholder = lead.external
        ? "Jarvis is running externally (no target terminal in OPEN.md)"
        : "No active Jarvis terminal recorded in handoffs/OPEN.md";
      el.terminalHint.textContent = "send disabled";
    } else {
      el.composer.placeholder = "Message Jarvis… (Enter to send, Shift+Enter for newline)";
      el.terminalHint.textContent = "term " + lead.terminal.slice(0, 12);
    }
  }

  // Step badge for the tool timeline; the verb moves from the summary into the badge.
  function toolBadge(t) {
    const cat = String(t.category || "");
    const low = String(t.name || "").toLowerCase();
    const sum = String(t.summary || t.name || "");
    let label = "Tool";
    if (cat === "command") label = "Run";
    else if (cat === "file_read") label = "Read";
    else if (cat === "file_edit") label = /^write/.test(low) || /^Write\b/.test(sum) || low === "notebookedit" ? "Write" : "Edit";
    else if (cat === "search") label = "Search";
    else if (cat === "agent") label = "Agent";
    let text = sum;
    const verb = new RegExp("^" + label + "(:\\s*|\\s+)");
    if (label !== "Tool" && label !== "Run" && verb.test(sum)) text = sum.replace(verb, "");
    return { label: label, cls: "b-" + label.toLowerCase(), text: text || sum };
  }

  function renderTimeline(st) {
    const msgs = st.messages || [];
    const html = [];
    mdCtx.repoPath = (st.repo && st.repo.path) || "";
    mdCtx.rexAvail = Boolean(st.rex_available);
    copyStore.clear();

    if (!msgs.length && !st.working && !pendingSend) {
      const src = st.transcript_source || {};
      const hint = src.available
        ? "Transcript is empty — waiting for the first message."
        : "No active transcript detected yet. Start a Jarvis session or pass --transcript.";
      html.push('<div class="empty-state"><h2>Ready</h2><p>' + escapeHtml(hint) + "</p></div>");
    } else {
      for (let i = 0; i < msgs.length; i++) {
        const m = msgs[i];

        if (m.kind === "watcher") {
          let j = i + 1;
          while (j < msgs.length && msgs[j].kind === "watcher") {
            j++;
          }
          const group = msgs.slice(i, j);
          i = j - 1;

          if (group.length === 1) {
            const wKey = String(m.id || ("m-" + i));
            const isOpen = expandedWatchers.has(wKey);
            const timeStr = fmtTime(m.ts);
            html.push('<div class="msg-watcher"><div class="watcher-rule">');
            html.push(
              '<button class="watcher-btn" type="button" data-watcher="' + escapeHtml(wKey) + '" aria-expanded="' + isOpen + '">' +
              "Watcher update" + (timeStr ? " · " + escapeHtml(timeStr) : "") +
              (isOpen ? " ▾" : " ▸") +
              "</button></div>"
            );
            if (isOpen) {
              html.push('<div class="watcher-body">' + escapeHtml(m.text) + "</div>");
            }
            html.push("</div>");
          } else {
            const gKey = "wg:" + String(group[0].id || i);
            const isOpen = expandedWatchers.has(gKey);
            html.push('<div class="msg-watcher"><div class="watcher-rule">');
            html.push(
              '<button class="watcher-btn" type="button" data-watcher="' + escapeHtml(gKey) + '" aria-expanded="' + isOpen + '">' +
              group.length + " watcher updates" + (isOpen ? " ▾" : " ▸") +
              "</button></div>"
            );
            if (isOpen) {
              html.push('<div class="watcher-group-list">');
              for (let k = 0; k < group.length; k++) {
                const wm = group[k];
                const wt = fmtTime(wm.ts);
                html.push(
                  '<div class="watcher-body">' +
                  (wt ? '<span class="watcher-item-time">' + escapeHtml(wt) + "</span>" : "") +
                  escapeHtml(wm.text) +
                  "</div>"
                );
              }
              html.push("</div>");
            }
            html.push("</div>");
          }
          continue;
        }

        const mid = escapeHtml(m.id || ("m-" + i));
        const timeStr = fmtTime(m.ts);

        if (m.kind === "user") {
          html.push('<div class="msg-user">');
          if (timeStr) {
            html.push('<div class="msg-meta"><span class="role">You</span><span>' + escapeHtml(timeStr) + "</span></div>");
          }
          html.push('<div class="prose">' + renderMarkdown(m.text, "u:" + mid) + "</div>");
          html.push("</div>");
          continue;
        }

        // Assistant turn
        html.push('<article class="msg-assistant">');
        html.push('<div class="msg-meta"><span class="role">Jarvis</span>');
        if (timeStr) html.push("<span>" + escapeHtml(timeStr) + "</span>");
        if (m.usage && m.usage.context_tokens) {
          html.push("<span>" + escapeHtml(fmtTokens(m.usage.context_tokens)) + " ctx</span>");
        }
        const msgKey = "msg:" + mid;
        copyStore.set(msgKey, String(m.text || ""));
        html.push(
          '<button class="msg-copy-btn' + (copiedKeys.has(msgKey) ? " copied" : "") +
          '" type="button" data-copy-msg="' + escapeHtml(msgKey) + '" title="Copy message as Markdown">' +
          (copiedKeys.has(msgKey) ? "Copied" : "Copy") + "</button>"
        );
        html.push("</div>");

        if (m.tools && m.tools.length) {
          const isOpen = expandedTools.has(m.id);
          const label = m.tools_summary || (m.tools.length + " steps");
          html.push('<div class="tool-block">');
          html.push(
            '<button class="tool-toggle" type="button" data-tools="' + mid + '" aria-expanded="' + isOpen + '">' +
            '<span class="chev">▸</span><span>' + escapeHtml(label) + "</span>" +
            "</button>"
          );
          if (isOpen) {
            html.push('<div class="tool-list">');
            for (let j = 0; j < m.tools.length; j++) {
              const t = m.tools[j];
              const b = toolBadge(t);
              html.push(
                '<div class="tool-item" title="' + escapeHtml(t.name) + '"><span class="t-badge ' + b.cls + '">' +
                escapeHtml(b.label) + '</span><span class="t-sum">' + escapeHtml(b.text) + "</span></div>"
              );
            }
            html.push("</div>");
          }
          html.push("</div>");
        }

        html.push('<div class="prose">' + renderMarkdown(m.text, "a:" + mid) + "</div>");
        html.push("</article>");
      }

      if (pendingSend) {
        const pendingLabel = pendingSend.status === "sending"
          ? "Sending…"
          : "Sent — waiting for Jarvis…";
        html.push('<div class="msg-user msg-pending">');
        html.push(
          '<div class="msg-meta"><span class="role">You</span>' +
          '<span class="pending-pill">' + escapeHtml(pendingLabel) + "</span></div>"
        );
        html.push('<div class="prose">' + renderMarkdown(pendingSend.text, "pending") + "</div>");
        html.push("</div>");
      }

      if (st.working) {
        const extra = st.active_tools_summary ? " · " + st.active_tools_summary : "";
        html.push(
          '<div class="working-row"><span class="pulse"></span><span>Jarvis is working' +
          escapeHtml(extra) + "…</span></div>"
        );
      }
    }

    el.timeline.innerHTML = html.join("");
    if (followBottom) {
      el.timelineScroll.scrollTop = el.timelineScroll.scrollHeight;
    }
  }

  function renderSidePanel(st) {
    const rexAvail = Boolean(st.rex_available);
    const hasLeadTerm = Boolean(st.lead && st.lead.terminal);

    // Questions
    const qs = st.questions || [];
    el.qCount.textContent = String(qs.length);
    if (!qs.length) {
      el.questionsList.innerHTML = '<div class="muted-empty">No open questions.</div>';
    } else {
      el.questionsList.innerHTML = qs.map(function(q, idx) {
        const title = q.slug ? (q.slug + (q.date ? " · " + q.date : "")) : "Question";
        return (
          '<div class="card">' +
            '<div class="card-title">' + escapeHtml(title) + "</div>" +
            '<div class="card-sub">' + escapeHtml(q.text || q.raw) + "</div>" +
            '<button class="card-action" type="button" data-answer-idx="' + idx + '">Answer in composer</button>' +
          "</div>"
        );
      }).join("");
    }

    // Workers
    const ws = st.workers || [];
    el.wCount.textContent = String(ws.length);
    if (!ws.length) {
      el.workersList.innerHTML = '<div class="muted-empty">No workers running.</div>';
    } else {
      el.workersList.innerHTML = ws.map(function(w) {
        const title = w.slug || w.brief || w.raw;
        const model = [w.agent, w.model].filter(Boolean).join("/") + (w.effort ? " " + w.effort : "");
        const metaParts = [];
        if (w.started) {
          const elapsed = fmtElapsed(w.started);
          metaParts.push(
            escapeHtml(w.started) +
            (elapsed ? ' (<span class="worker-elapsed" data-started="' + escapeHtml(w.started) + '">' + escapeHtml(elapsed) + "</span>)" : "")
          );
        }
        if (w.terminal) {
          metaParts.push(escapeHtml("term " + w.terminal.slice(0, 10)));
        }
        const focusBtn = (rexAvail && w.terminal)
          ? '<div class="card-actions"><button class="card-action" type="button" data-focus-worker="' +
            escapeHtml(w.terminal) + '"' + (workerFocusBusy.has(w.terminal) ? " disabled" : "") +
            ">Focus tab</button></div>"
          : "";
        return (
          '<div class="card">' +
            '<div class="card-title">' + escapeHtml(title) + "</div>" +
            (model ? '<div class="card-sub">' + escapeHtml(model) + "</div>" : "") +
            (metaParts.length ? '<div class="card-meta">' + metaParts.join(" · ") + "</div>" : "") +
            focusBtn +
          "</div>"
        );
      }).join("");
    }

    // Handoffs
    const hs = st.handoffs || [];
    el.hCount.textContent = String(hs.length);
    if (!hs.length) {
      el.handoffsList.innerHTML = '<div class="muted-empty">No unmerged handoffs.</div>';
    } else {
      el.handoffsList.innerHTML = hs.map(function(h) {
        const cls = h.status === "done" ? "green" : (h.status === "blocked" ? "red" : "amber");
        const bullets = (h.what_changed || []).map(function(b) {
          return "<li>" + escapeHtml(b) + "</li>";
        }).join("");
        const act = handoffActionState.get(h.name) || { readBusy: false, mergeBusy: false, msg: "", kind: "" };
        const readBtn = rexAvail
          ? '<button class="card-action" type="button" data-open-handoff="' + escapeHtml(h.name) + '"' +
            (act.readBusy ? " disabled" : "") + ">Read</button>"
          : "";
        const mergeDisabled = (!hasLeadTerm || act.mergeBusy) ? " disabled" : "";
        const mergeLabel = act.mergeBusy ? "Sending…" : "Ask Jarvis to merge";
        const mergeBtn =
          '<button class="card-action" type="button" data-ask-merge="' + escapeHtml(h.name) + '"' +
          mergeDisabled + ">" + mergeLabel + "</button>";
        const feedback = act.msg
          ? '<div class="card-feedback ' + escapeHtml(act.kind || "") + '">' + escapeHtml(act.msg) + "</div>"
          : "";
        return (
          '<div class="card">' +
            '<div class="card-title">' + escapeHtml(h.title) + "</div>" +
            '<div class="card-meta"><span class="pill ' + cls + '">' + escapeHtml(h.status) + "</span>" +
            (h.agent ? "<span>" + escapeHtml(h.agent) + "</span>" : "") + "</div>" +
            (bullets ? '<ul class="card-bullets">' + bullets + "</ul>" : "") +
            '<div class="card-actions">' + readBtn + mergeBtn + "</div>" +
            feedback +
          "</div>"
        );
      }).join("");
    }

    // Waiting on Jarvis
    const wait = st.waiting || [];
    el.waitCount.textContent = String(wait.length);
    el.waitingSection.classList.toggle("hidden", wait.length === 0);
    el.waitingList.innerHTML = wait.map(function(item) {
      return '<div class="card"><div class="card-sub">' + escapeHtml(item.text || item.raw) + "</div></div>";
    }).join("");
  }

  function applyState(st) {
    if (pendingSend) {
      const msgs = st.messages || [];
      const lastId = msgs.length ? (msgs[msgs.length - 1].id || null) : null;
      const hasNewer = msgs.length > pendingSend.baselineCount ||
        (lastId !== null && lastId !== pendingSend.baselineLastId);
      if (hasNewer || (pendingSend.status === "sent" && st.working)) {
        pendingSend = null;
      }
    }
    const activeNames = new Set((st.handoffs || []).map(function(h) { return h.name; }));
    handoffActionState.forEach(function(_, key) {
      if (!activeNames.has(key)) handoffActionState.delete(key);
    });
    currentState = st;
    if (!st.rex_available && activeView === "terminal") {
      setActiveView("chat");
    }
    renderHeader(st);
    renderTimeline(st);
    renderSidePanel(st);
    if (activeView === "terminal") {
      renderTerminalChrome();
    }
  }

  // On-demand Terminal view (zero timers when in Chat view or hidden)
  function setTermStatus(msg, cls) {
    if (termStatusTimer) clearTimeout(termStatusTimer);
    el.termStatus.textContent = msg || "";
    el.termStatus.className = cls || "";
    if (msg && cls === "ok") {
      termStatusTimer = setTimeout(function() {
        el.termStatus.textContent = "";
        el.termStatus.className = "";
      }, 3000);
    }
  }

  function isTermNearBottom() {
    const s = el.termScreen;
    return (s.scrollHeight - s.scrollTop - s.clientHeight) < 48;
  }

  function scrollTermToBottom() {
    el.termScreen.scrollTop = el.termScreen.scrollHeight;
    termFollowBottom = true;
    el.termJumpBtn.classList.add("hidden");
  }

  function stopTermPolling() {
    if (termTimer !== null) {
      clearInterval(termTimer);
      termTimer = null;
    }
    if (termRefreshTimer !== null) {
      clearTimeout(termRefreshTimer);
      termRefreshTimer = null;
    }
  }

  function shouldPollTerminal() {
    return (
      activeView === "terminal" &&
      !termPaused &&
      document.visibilityState === "visible" &&
      Boolean(currentState && currentState.rex_available)
    );
  }

  function scheduleTermRefresh(delayMs) {
    if (termRefreshTimer !== null) {
      clearTimeout(termRefreshTimer);
      termRefreshTimer = null;
    }
    if (!shouldPollTerminal()) return;
    termRefreshTimer = setTimeout(function() {
      termRefreshTimer = null;
      fetchTerminalOnce();
    }, delayMs);
  }

  function resolveSelectedTerminalId() {
    if (!currentState) return "";
    if (termTarget === "lead") {
      return (currentState.lead && currentState.lead.terminal) || "";
    }
    const ws = currentState.workers || [];
    for (let i = 0; i < ws.length; i++) {
      if (ws[i].terminal === termTarget) return termTarget;
    }
    return "";
  }

  function renderTerminalChrome() {
    const st = currentState || {};
    const rexAvail = Boolean(st.rex_available);
    const leadTerm = (st.lead && st.lead.terminal) || "";
    const workers = (st.workers || []).filter(function(w) { return Boolean(w && w.terminal); });

    if (termTarget !== "lead") {
      const stillRunning = workers.some(function(w) { return w.terminal === termTarget; });
      if (!stillRunning) {
        termTarget = "lead";
        lastTermHtml = null;
      }
    }

    const pills = [
      '<button class="term-pill' + (termTarget === "lead" ? " active" : "") +
      '" type="button" data-term-target="lead">Jarvis (lead)</button>'
    ];
    for (let i = 0; i < workers.length; i++) {
      const w = workers[i];
      const label = w.slug || w.terminal.slice(0, 10);
      pills.push(
        '<button class="term-pill' + (termTarget === w.terminal ? " active" : "") +
        '" type="button" data-term-target="' + escapeHtml(w.terminal) + '">' +
        escapeHtml(label) + "</button>"
      );
    }
    el.termTargets.innerHTML = pills.join("");

    el.termLiveDot.classList.toggle("paused", termPaused);
    el.termPauseText.textContent = termPaused ? "Paused" : "Live";
    el.termPauseBtn.classList.toggle("active", termPaused);

    const activeTermId = resolveSelectedTerminalId();
    el.nativeRexBtn.disabled = !rexAvail || !activeTermId || topActionBusy.nativeRex;

    const isLead = termTarget === "lead";
    el.termLeadControls.classList.toggle("hidden", !isLead);
    el.termReadonlyNote.classList.toggle("hidden", isLead);

    const keyButtons = el.termKeys.querySelectorAll("[data-send-key]");
    for (let i = 0; i < keyButtons.length; i++) {
      keyButtons[i].disabled = !isLead || !leadTerm || termKeyBusy;
    }
    el.termInput.disabled = !isLead || !leadTerm || termSendBusy;
    el.termSendBtn.disabled = !isLead || !leadTerm || termSendBusy;
    el.termMeta.textContent = activeTermId ? ("term " + activeTermId.slice(0, 12)) : "no active terminal";
  }

  async function fetchTerminalOnce() {
    if (!shouldPollTerminal() || termInFlight) return;
    const reqTarget = termTarget;
    const activeTermId = resolveSelectedTerminalId();
    if (!activeTermId) {
      const msg = reqTarget === "lead"
        ? "No active Jarvis terminal recorded in handoffs/OPEN.md."
        : "Selected worker terminal is no longer running.";
      el.termScreen.innerHTML = '<div class="term-empty">' + escapeHtml(msg) + "</div>";
      lastTermHtml = null;
      return;
    }
    termInFlight = true;
    try {
      const res = await fetch("/api/terminal?target=" + encodeURIComponent(reqTarget));
      const data = await res.json().catch(function() { return {}; });
      if (activeView !== "terminal" || reqTarget !== termTarget) return;
      if (!res.ok || data.ok === false) {
        setTermStatus(data.error || ("Capture failed (" + res.status + ")"), "err");
        return;
      }
      const nextHtml = typeof data.html === "string" ? data.html : "";
      if (nextHtml !== lastTermHtml) {
        lastTermHtml = nextHtml;
        el.termScreen.innerHTML = nextHtml || '<div class="term-empty">(empty terminal)</div>';
        if (termFollowBottom) {
          el.termScreen.scrollTop = el.termScreen.scrollHeight;
        }
      }
      const ts = fmtTime(data.captured_at);
      if (el.termStatus.className !== "ok") {
        el.termStatus.textContent = ts ? ("Live · updated " + ts) : "Live";
        el.termStatus.className = "";
      }
    } catch (_) {
      if (activeView === "terminal" && reqTarget === termTarget) {
        setTermStatus("Network error capturing terminal", "err");
      }
    } finally {
      termInFlight = false;
    }
  }

  function syncTermPolling(fetchNow) {
    stopTermPolling();
    if (!shouldPollTerminal()) return;
    if (fetchNow) {
      fetchTerminalOnce();
    }
    termTimer = setInterval(fetchTerminalOnce, 1000);
  }

  function setActiveView(view) {
    const canTerm = Boolean(currentState && currentState.rex_available);
    const next = (view === "terminal" && canTerm) ? "terminal" : "chat";
    activeView = next;
    el.chatPane.classList.toggle("hidden", activeView !== "chat");
    el.terminalPane.classList.toggle("hidden", activeView !== "terminal");
    if (currentState) {
      renderHeader(currentState);
    }
    if (activeView === "terminal") {
      lastTermHtml = null;
      termFollowBottom = true;
      el.termJumpBtn.classList.add("hidden");
      el.termScreen.innerHTML = '<div class="term-empty">Loading terminal…</div>';
      renderTerminalChrome();
      syncTermPolling(true);
    } else {
      stopTermPolling();
    }
  }

  document.addEventListener("visibilitychange", function() {
    if (document.visibilityState === "visible") {
      syncTermPolling(true);
    } else {
      stopTermPolling();
    }
  });

  el.chatBtn.addEventListener("click", function() {
    setActiveView("chat");
  });

  el.termBtn.addEventListener("click", function() {
    setActiveView("terminal");
  });

  el.termScreen.addEventListener("scroll", function() {
    const near = isTermNearBottom();
    termFollowBottom = near;
    el.termJumpBtn.classList.toggle("hidden", near);
  });

  el.termJumpBtn.addEventListener("click", scrollTermToBottom);

  el.termPauseBtn.addEventListener("click", function() {
    termPaused = !termPaused;
    renderTerminalChrome();
    if (termPaused) {
      stopTermPolling();
      setTermStatus("Paused", "");
    } else {
      syncTermPolling(true);
    }
  });

  el.termTargets.addEventListener("click", function(ev) {
    const btn = ev.target.closest("[data-term-target]");
    if (!btn) return;
    const nextTarget = btn.getAttribute("data-term-target") || "lead";
    if (nextTarget === termTarget) return;
    termTarget = nextTarget;
    lastTermHtml = null;
    termFollowBottom = true;
    el.termJumpBtn.classList.add("hidden");
    el.termScreen.innerHTML = '<div class="term-empty">Loading terminal…</div>';
    renderTerminalChrome();
    syncTermPolling(true);
  });

  el.nativeRexBtn.addEventListener("click", async function() {
    if (topActionBusy.nativeRex || el.nativeRexBtn.disabled) return;
    topActionBusy.nativeRex = true;
    renderTerminalChrome();
    const payload = termTarget === "lead"
      ? { action: "focus_lead" }
      : { action: "focus_worker", terminal: termTarget };
    const res = await postAction(payload);
    topActionBusy.nativeRex = false;
    renderTerminalChrome();
    setTermStatus(res.ok ? "Popped out to native Rex" : res.error, res.ok ? "ok" : "err");
  });

  el.termKeys.addEventListener("click", async function(ev) {
    const btn = ev.target.closest("[data-send-key]");
    if (!btn || btn.disabled || termTarget !== "lead" || termKeyBusy) return;
    const key = btn.getAttribute("data-send-key");
    if (!key) return;
    termKeyBusy = true;
    renderTerminalChrome();
    const res = await postAction({ action: "send_key", key: key, target: "lead" });
    termKeyBusy = false;
    renderTerminalChrome();
    setTermStatus(res.ok ? ("Sent key: " + key) : res.error, res.ok ? "ok" : "err");
    if (res.ok) {
      scheduleTermRefresh(200);
    }
  });

  async function sendTermInput() {
    if (termSendBusy || el.termInput.disabled || termTarget !== "lead") return;
    const text = el.termInput.value;
    if (!text.trim()) return;
    termSendBusy = true;
    renderTerminalChrome();
    setTermStatus("Sending…", "");
    try {
      const res = await fetch("/api/send", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: text }),
      });
      const data = await res.json().catch(function() { return {}; });
      if (!res.ok) {
        setTermStatus(data.error || ("Send failed (" + res.status + ")"), "err");
      } else {
        el.termInput.value = "";
        setTermStatus("Sent to Jarvis", "ok");
        scheduleTermRefresh(300);
      }
    } catch (_) {
      setTermStatus("Network error while sending", "err");
    } finally {
      termSendBusy = false;
      renderTerminalChrome();
      el.termInput.focus();
    }
  }

  el.termSendBtn.addEventListener("click", sendTermInput);
  el.termInput.addEventListener("keydown", function(ev) {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      sendTermInput();
    }
  });

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) { /* fall back below */ }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return ok;
    } catch (_) {
      return false;
    }
  }

  async function handleCopyClick(btn, key) {
    if (!copyStore.has(key)) return;
    const ok = await copyText(copyStore.get(key));
    if (!ok) {
      setStatus("Copy failed", "err");
      return;
    }
    copiedKeys.add(key);
    btn.textContent = "Copied";
    btn.classList.add("copied");
    setTimeout(function() {
      copiedKeys.delete(key);
      const live = el.timeline.querySelector('[data-copy-msg="' + CSS.escape(key) + '"], [data-copy-code="' + CSS.escape(key) + '"]');
      if (live) {
        live.textContent = "Copy";
        live.classList.remove("copied");
      }
    }, 1500);
  }

  // Delegate clicks on collapsible tool steps, watcher dividers, copy buttons & file chips
  el.timeline.addEventListener("click", async function(ev) {
    const copyBtn = ev.target.closest("[data-copy-msg], [data-copy-code]");
    if (copyBtn) {
      const key = copyBtn.getAttribute("data-copy-msg") || copyBtn.getAttribute("data-copy-code");
      if (key) await handleCopyClick(copyBtn, key);
      return;
    }
    const fileBtn = ev.target.closest("[data-open-file]");
    if (fileBtn) {
      const rel = fileBtn.getAttribute("data-open-file");
      if (!rel || fileBtn.disabled) return;
      fileBtn.disabled = true;
      const res = await postAction({ action: "open_file", path: rel });
      fileBtn.disabled = false;
      setStatus(res.ok ? ("Opened " + rel + " in Rex") : res.error, res.ok ? "ok" : "err");
      return;
    }
    const tBtn = ev.target.closest("[data-tools]");
    if (tBtn) {
      const id = tBtn.getAttribute("data-tools");
      if (expandedTools.has(id)) expandedTools.delete(id);
      else expandedTools.add(id);
      if (currentState) renderTimeline(currentState);
      return;
    }
    const wBtn = ev.target.closest("[data-watcher]");
    if (wBtn) {
      const id = wBtn.getAttribute("data-watcher");
      if (expandedWatchers.has(id)) expandedWatchers.delete(id);
      else expandedWatchers.add(id);
      if (currentState) renderTimeline(currentState);
    }
  });

  // Delegate "Answer in composer" button
  el.questionsList.addEventListener("click", function(ev) {
    const btn = ev.target.closest("[data-answer-idx]");
    if (!btn || !currentState) return;
    const idx = parseInt(btn.getAttribute("data-answer-idx"), 10);
    const q = (currentState.questions || [])[idx];
    if (!q) return;
    if (activeView !== "chat") setActiveView("chat");
    setDrawerOpen(false);
    const prefix = q.slug ? ("Re: " + q.slug + " — ") : "Re: question — ";
    el.composer.value = prefix + (el.composer.value || "");
    autoGrow();
    el.composer.focus();
  });

  // Top bar Rex actions
  el.diffBtn.addEventListener("click", async function() {
    if (topActionBusy.diff || el.diffBtn.disabled) return;
    topActionBusy.diff = true;
    renderHeader(currentState || {});
    const res = await postAction({ action: "open_diff" });
    topActionBusy.diff = false;
    renderHeader(currentState || {});
    setStatus(res.ok ? "Opened branch diff in Rex" : res.error, res.ok ? "ok" : "err");
  });

  // Delegate "Focus tab" on worker cards
  el.workersList.addEventListener("click", async function(ev) {
    const btn = ev.target.closest("[data-focus-worker]");
    if (!btn || btn.disabled) return;
    const term = btn.getAttribute("data-focus-worker");
    if (!term || workerFocusBusy.has(term)) return;
    workerFocusBusy.add(term);
    if (currentState) renderSidePanel(currentState);
    const res = await postAction({ action: "focus_worker", terminal: term });
    workerFocusBusy.delete(term);
    if (currentState) renderSidePanel(currentState);
    setStatus(res.ok ? ("Focused worker " + term.slice(0, 10)) : res.error, res.ok ? "ok" : "err");
  });

  // Delegate "Read" and "Ask Jarvis to merge" on handoff cards
  el.handoffsList.addEventListener("click", async function(ev) {
    const readBtn = ev.target.closest("[data-open-handoff]");
    if (readBtn && !readBtn.disabled) {
      const name = readBtn.getAttribute("data-open-handoff");
      if (!name) return;
      const cur = handoffActionState.get(name) || { readBusy: false, mergeBusy: false, msg: "", kind: "" };
      if (cur.readBusy) return;
      cur.readBusy = true;
      handoffActionState.set(name, cur);
      if (currentState) renderSidePanel(currentState);
      const res = await postAction({ action: "open_handoff", file: name });
      cur.readBusy = false;
      cur.msg = res.ok ? "Opened in Rex" : res.error;
      cur.kind = res.ok ? "ok" : "err";
      handoffActionState.set(name, cur);
      if (currentState) renderSidePanel(currentState);
      return;
    }

    const mergeBtn = ev.target.closest("[data-ask-merge]");
    if (mergeBtn && !mergeBtn.disabled) {
      const name = mergeBtn.getAttribute("data-ask-merge");
      if (!name) return;
      const cur = handoffActionState.get(name) || { readBusy: false, mergeBusy: false, msg: "", kind: "" };
      if (cur.mergeBusy) return;
      cur.mergeBusy = true;
      cur.msg = "";
      cur.kind = "";
      handoffActionState.set(name, cur);
      if (currentState) renderSidePanel(currentState);
      const res = await postAction({ action: "ask_merge", file: name });
      cur.mergeBusy = false;
      cur.msg = res.ok ? "Asked Jarvis to review and merge" : res.error;
      cur.kind = res.ok ? "ok" : "err";
      handoffActionState.set(name, cur);
      if (currentState) renderSidePanel(currentState);
      setStatus(res.ok ? ("Asked Jarvis to merge " + name) : res.error, res.ok ? "ok" : "err");
    }
  });

  // Keep worker elapsed times fresh without DOM churn
  setInterval(function() {
    const nodes = el.workersList.querySelectorAll(".worker-elapsed[data-started]");
    for (let i = 0; i < nodes.length; i++) {
      const elapsed = fmtElapsed(nodes[i].getAttribute("data-started"));
      if (elapsed) nodes[i].textContent = elapsed;
    }
  }, 30000);

  function autoGrow() {
    el.composer.style.height = "auto";
    el.composer.style.height = Math.min(180, Math.max(24, el.composer.scrollHeight)) + "px";
  }
  el.composer.addEventListener("input", autoGrow);

  async function sendMessage() {
    if (sending || el.composer.disabled) return;
    const text = el.composer.value;
    if (!text.trim()) return;
    sending = true;
    const msgs = (currentState && currentState.messages) || [];
    pendingSend = {
      text: text,
      status: "sending",
      baselineCount: msgs.length,
      baselineLastId: msgs.length ? (msgs[msgs.length - 1].id || null) : null,
    };
    followBottom = true;
    renderHeader(currentState || {});
    renderTimeline(currentState || { messages: [] });
    setStatus("Sending…", "");
    try {
      const res = await fetch("/api/send", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: text }),
      });
      const data = await res.json().catch(function() { return {}; });
      if (!res.ok) {
        pendingSend = null;
        renderTimeline(currentState || { messages: [] });
        setStatus(data.error || ("Send failed (" + res.status + ")"), "err");
      } else {
        el.composer.value = "";
        autoGrow();
        followBottom = true;
        if (pendingSend) {
          pendingSend.status = "sent";
          renderTimeline(currentState || { messages: [] });
        }
        setStatus("Sent to Jarvis", "ok");
      }
    } catch (err) {
      pendingSend = null;
      renderTimeline(currentState || { messages: [] });
      setStatus("Network error while sending", "err");
    } finally {
      sending = false;
      renderHeader(currentState || {});
      el.composer.focus();
    }
  }

  el.sendBtn.addEventListener("click", sendMessage);
  el.composer.addEventListener("keydown", function(ev) {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      sendMessage();
    }
  });

  // Initial fetch + SSE live stream
  async function loadOnce() {
    try {
      const res = await fetch("/api/state");
      if (res.ok) {
        applyState(await res.json());
      }
    } catch (_) {}
  }

  function connectSSE() {
    setConn("reconnecting");
    const es = new EventSource("/api/events");
    es.addEventListener("open", function() {
      setConn("live");
    });
    es.addEventListener("state", function(ev) {
      setConn("live");
      try {
        applyState(JSON.parse(ev.data));
      } catch (_) {}
    });
    es.addEventListener("error", function() {
      setConn("reconnecting");
    });
  }

  loadOnce();
  connectSSE();
})();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# HTTP + SSE server with strict localhost security
# ---------------------------------------------------------------------------

class JarvisUIServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, cfg: UIConfig, poll_interval: float = SSE_POLL_SEC) -> None:
        self.cfg = cfg
        self.poll_interval = poll_interval
        self.shutdown_event = threading.Event()
        self.quota_refresher = AgyQuotaRefresher(cfg)
        super().__init__(("127.0.0.1", cfg.port), JarvisUIHandler)
        self.bound_port = int(self.server_address[1])
        self.origin = f"http://127.0.0.1:{self.bound_port}"
        self.url = f"{self.origin}/?token={cfg.token}"

    def build_live_state(self) -> Dict[str, Any]:
        state = build_state(self.cfg)
        lead_agent = str((state.get("lead") or {}).get("agent") or "")
        self.quota_refresher.maybe_trigger(lead_agent=lead_agent)
        return state

    def maybe_refresh_quota(self) -> bool:
        if not self.cfg.quota_refresh:
            return False
        open_info = parse_open_md(self.cfg.repo_dir / "handoffs" / "OPEN.md")
        lead_owner = read_lead_owner(self.cfg.repo_dir)
        conf = parse_conf(self.cfg.repo_dir)
        lead_agent = (
            str(lead_owner.get("agent") or "")
            or open_info["agent"]
            or conf.get("JARVIS_LEAD_AGENT", "")
        )
        return self.quota_refresher.maybe_trigger(lead_agent=lead_agent, conf=conf)

    def stop(self) -> None:
        self.shutdown_event.set()
        self.shutdown()
        self.server_close()


class JarvisUIHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Quiet by default; keep stdout clean for the startup URL line.
        return

    def _send_security_headers(self) -> None:
        self.send_header("Content-Security-Policy", CSP_HEADER)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        self.send_response(status)
        self._send_security_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.close_connection = True
        if body:
            self.wfile.write(body)

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie")
        if not raw:
            return ""
        c = SimpleCookie()
        try:
            c.load(raw)
        except Exception:
            return ""
        morsel = c.get(COOKIE_NAME)
        return morsel.value if morsel is not None else ""

    def _is_authenticated(self) -> bool:
        expected = self.server.cfg.token  # type: ignore[attr-defined]
        header_tok = (self.headers.get("X-Jarvis-Token") or "").strip()
        if header_tok and secrets.compare_digest(header_tok, expected):
            return True
        cookie_tok = self._cookie_token()
        if cookie_tok and secrets.compare_digest(cookie_tok, expected):
            return True
        return False

    def _check_csrf(self) -> Optional[str]:
        origin = self.headers.get("Origin")
        if origin is not None and origin.strip() != self.server.origin:  # type: ignore[attr-defined]
            return "invalid origin"
        sfs = self.headers.get("Sec-Fetch-Site")
        if sfs is not None and sfs.strip().lower() not in ("same-origin", "none"):
            return "cross-site request blocked"
        return None

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        route = parsed.path

        if route == "/":
            qs = parse_qs(parsed.query, keep_blank_values=True)
            if "token" in qs:
                cand = qs["token"][0] if qs["token"] else ""
                expected = self.server.cfg.token  # type: ignore[attr-defined]
                if cand and secrets.compare_digest(cand, expected):
                    cookie = f"{COOKIE_NAME}={expected}; HttpOnly; SameSite=Strict; Path=/"
                    self._send_bytes(
                        302,
                        b"",
                        "text/plain; charset=utf-8",
                        extra_headers=[("Location", "/"), ("Set-Cookie", cookie)],
                    )
                    return
                self._send_bytes(403, b"Forbidden\n", "text/plain; charset=utf-8")
                return

            if not self._is_authenticated():
                self._send_bytes(403, b"Forbidden\n", "text/plain; charset=utf-8")
                return

            self._send_bytes(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return

        if route == "/api/state":
            if not self._is_authenticated():
                self._send_json(403, {"error": "forbidden"})
                return
            state = self.server.build_live_state()  # type: ignore[attr-defined]
            self._send_json(200, state)
            return

        if route == "/api/events":
            if not self._is_authenticated():
                self._send_json(403, {"error": "forbidden"})
                return
            self._handle_sse()
            return

        if route == "/api/terminal":
            if not self._is_authenticated():
                self._send_json(403, {"ok": False, "error": "forbidden"})
                return
            self._handle_terminal(parsed.query)
            return

        self._send_json(404, {"error": "not found"})

    def _read_post_json(self) -> Optional[Dict[str, Any]]:
        if not self._is_authenticated():
            self._send_json(403, {"error": "forbidden"})
            return None

        csrf_err = self._check_csrf()
        if csrf_err is not None:
            self._send_json(403, {"error": csrf_err})
            return None

        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, {"error": "invalid content-length"})
            return None
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(400, {"error": "invalid body size"})
            return None

        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send_json(400, {"error": "invalid json"})
            return None
        if not isinstance(payload, dict):
            self._send_json(400, {"error": "json object required"})
            return None
        return payload

    def _run_subprocess(
        self,
        cmd: List[str],
        timeout_sec: int,
        label: str,
        ok_extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
        except FileNotFoundError:
            self._send_json(500, {"ok": False, "error": f"binary not found: {cmd[0]}"})
            return
        except subprocess.TimeoutExpired:
            self._send_json(504, {"ok": False, "error": f"{label} timed out"})
            return
        except OSError as exc:
            self._send_json(500, {"ok": False, "error": f"{label} failed: {exc}"})
            return

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
            self._send_json(502, {"ok": False, "error": detail})
            return

        body: Dict[str, Any] = {"ok": True}
        if ok_extra:
            body.update(ok_extra)
        self._send_json(200, body)

    def _handle_send(self, payload: Dict[str, Any]) -> None:
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            self._send_json(400, {"error": "message text must be non-empty"})
            return
        if len(text.encode("utf-8")) > MAX_SEND_BYTES:
            self._send_json(400, {"error": f"message exceeds {MAX_SEND_BYTES} bytes"})
            return

        cfg: UIConfig = self.server.cfg  # type: ignore[attr-defined]
        open_info = parse_open_md(cfg.repo_dir / "handoffs" / "OPEN.md")
        terminal = open_info["terminal"]
        if not terminal:
            self._send_json(400, {"error": "no active Jarvis terminal in OPEN.md"})
            return

        cmd = [str(cfg.jarvis_bin), "send", terminal, text]
        self._run_subprocess(cmd, SEND_TIMEOUT_SEC, "jarvis send", {"terminal": terminal})

    def _handle_terminal(self, query: str) -> None:
        cfg: UIConfig = self.server.cfg  # type: ignore[attr-defined]
        qs = parse_qs(query, keep_blank_values=True)
        raw_target = qs["target"][0] if "target" in qs and qs["target"] else "lead"
        target, terminal, err = _resolve_terminal_target(cfg.repo_dir, raw_target)
        if terminal is None or target is None:
            self._send_json(400, {"ok": False, "error": err or "invalid terminal target"})
            return

        cmd = [cfg.rex_bin, "capture", "-b", terminal, "--format=html", "--trim"]
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=TERMINAL_CAPTURE_TIMEOUT_SEC,
            )
        except FileNotFoundError:
            self._send_json(500, {"ok": False, "error": f"binary not found: {cmd[0]}"})
            return
        except subprocess.TimeoutExpired:
            self._send_json(504, {"ok": False, "error": "terminal capture timed out"})
            return
        except OSError as exc:
            self._send_json(500, {"ok": False, "error": f"terminal capture failed: {exc}"})
            return

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
            self._send_json(502, {"ok": False, "error": detail})
            return

        clean_html = sanitize_terminal_html(proc.stdout or "", max_lines=TERMINAL_MAX_LINES)
        self._send_json(
            200,
            {
                "ok": True,
                "target": target,
                "terminal": terminal,
                "html": clean_html,
                "captured_at": _now_iso(),
            },
        )

    def _handle_action(self, payload: Dict[str, Any]) -> None:
        action = payload.get("action")
        if not isinstance(action, str) or not action:
            self._send_json(400, {"ok": False, "error": "action is required"})
            return

        cfg: UIConfig = self.server.cfg  # type: ignore[attr-defined]

        if action == "focus_lead":
            open_info = parse_open_md(cfg.repo_dir / "handoffs" / "OPEN.md")
            terminal = open_info["terminal"]
            if not terminal:
                self._send_json(400, {"ok": False, "error": "no active Jarvis terminal in OPEN.md"})
                return
            cmd = [cfg.rex_bin, "focus", terminal]
            try:
                proc = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=REX_TIMEOUT_SEC,
                )
            except FileNotFoundError:
                self._send_json(500, {"ok": False, "error": f"binary not found: {cmd[0]}"})
                return
            except subprocess.TimeoutExpired:
                self._send_json(504, {"ok": False, "error": "focus_lead timed out"})
                return
            except OSError as exc:
                self._send_json(500, {"ok": False, "error": f"focus_lead failed: {exc}"})
                return
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
                self._send_json(502, {"ok": False, "error": detail})
                return
            # Best-effort zoom so popping out from a zoomed browser pane lands full-screen on lead.
            try:
                subprocess.run(
                    [cfg.rex_bin, "zoom", terminal, "--on"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=REX_TIMEOUT_SEC,
                )
            except (subprocess.SubprocessError, OSError):
                pass
            self._send_json(200, {"ok": True, "action": action, "terminal": terminal})
            return

        if action == "send_key":
            key = payload.get("key")
            if not isinstance(key, str) or key not in ALLOWED_SEND_KEYS:
                self._send_json(400, {"ok": False, "error": "unsupported key"})
                return
            target, terminal, err = _resolve_terminal_target(cfg.repo_dir, payload.get("target"))
            if terminal is None or target is None:
                self._send_json(400, {"ok": False, "error": err or "invalid terminal target"})
                return
            self._run_subprocess(
                [cfg.rex_bin, "send-key", "-b", terminal, key],
                REX_TIMEOUT_SEC,
                "send_key",
                {"action": action, "target": target, "terminal": terminal, "key": key},
            )
            return

        if action == "focus_worker":
            terminal = payload.get("terminal")
            if not isinstance(terminal, str) or not terminal:
                self._send_json(400, {"ok": False, "error": "worker terminal is required"})
                return
            open_info = parse_open_md(cfg.repo_dir / "handoffs" / "OPEN.md")
            running_terms = {w["terminal"] for w in open_info["workers"] if w.get("terminal")}
            if terminal not in running_terms:
                self._send_json(400, {"ok": False, "error": "worker terminal not listed in OPEN.md"})
                return
            self._run_subprocess(
                [cfg.rex_bin, "focus", terminal],
                REX_TIMEOUT_SEC,
                "focus_worker",
                {"action": action, "terminal": terminal},
            )
            return

        if action == "open_diff":
            self._run_subprocess(
                [cfg.rex_bin, "do", "leaf_review_branch"],
                REX_TIMEOUT_SEC,
                "open_diff",
                {"action": action},
            )
            return

        if action == "open_handoff":
            file_arg = payload.get("file")
            target_real, err = _resolve_allowed_handoff(cfg.repo_dir, file_arg)
            if target_real is None:
                self._send_json(400, {"ok": False, "error": err or "invalid handoff"})
                return
            self._run_subprocess(
                [cfg.rex_bin, "do", "leaf_open", f"target={target_real}"],
                REX_TIMEOUT_SEC,
                "open_handoff",
                {"action": action, "file": file_arg},
            )
            return

        if action == "open_file":
            path_arg = payload.get("path")
            target_real, err = _resolve_allowed_repo_file(cfg.repo_dir, path_arg)
            if target_real is None:
                self._send_json(400, {"ok": False, "error": err or "invalid file"})
                return
            rel = str(target_real.relative_to(cfg.repo_dir.resolve()))
            self._run_subprocess(
                [cfg.rex_bin, "do", "leaf_open", f"target={target_real}"],
                REX_TIMEOUT_SEC,
                "open_file",
                {"action": action, "path": rel},
            )
            return

        if action == "ask_merge":
            file_arg = payload.get("file")
            target_real, err = _resolve_allowed_handoff(cfg.repo_dir, file_arg)
            if target_real is None:
                self._send_json(400, {"ok": False, "error": err or "invalid handoff"})
                return
            open_info = parse_open_md(cfg.repo_dir / "handoffs" / "OPEN.md")
            lead_terminal = open_info["terminal"]
            if not lead_terminal:
                self._send_json(400, {"ok": False, "error": "no active Jarvis terminal in OPEN.md"})
                return
            self._run_subprocess(
                [str(cfg.jarvis_bin), "send", lead_terminal, f"Please review and merge handoffs/{file_arg}"],
                SEND_TIMEOUT_SEC,
                "ask_merge",
                {"action": action, "file": file_arg, "terminal": lead_terminal},
            )
            return

        self._send_json(400, {"ok": False, "error": f"unsupported action: {action}"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path not in ("/api/send", "/api/action"):
            self._send_json(404, {"error": "not found"})
            return

        payload = self._read_post_json()
        if payload is None:
            return

        if parsed.path == "/api/send":
            self._handle_send(payload)
        else:
            self._handle_action(payload)

    def _handle_sse(self) -> None:
        srv: JarvisUIServer = self.server  # type: ignore[assignment]
        self.send_response(200)
        self._send_security_headers()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True

        try:
            last_fp = state_fingerprint(srv.cfg)
            data = json.dumps(srv.build_live_state(), ensure_ascii=False)
            self.wfile.write(f"event: state\ndata: {data}\n\n".encode("utf-8"))
            self.wfile.flush()
            last_sent = time.monotonic()

            while not srv.shutdown_event.wait(srv.poll_interval):
                fp = state_fingerprint(srv.cfg)
                now_m = time.monotonic()
                if fp != last_fp:
                    last_fp = fp
                    data = json.dumps(srv.build_live_state(), ensure_ascii=False)
                    self.wfile.write(f"event: state\ndata: {data}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    last_sent = now_m
                elif now_m - last_sent >= SSE_KEEPALIVE_SEC:
                    srv.maybe_refresh_quota()
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    last_sent = now_m
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


def _rex_list_browser_blocks(rex_bin: str) -> Optional[List[str]]:
    """Return current Rex browser block IDs, or None if `rex block ls --json` is unavailable."""
    try:
        proc = subprocess.run(
            [rex_bin, "block", "ls", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout or "")
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("blocks"), list):
        return None
    return [
        b["block_id"]
        for b in data["blocks"]
        if isinstance(b, dict)
        and b.get("label") == "browser"
        and isinstance(b.get("block_id"), str)
        and b["block_id"]
    ]


def open_in_rex(url: str, rex_bin: str = "rex") -> bool:
    """Open the UI URL inside Rex's built-in browser pane and best-effort zoom it."""
    before_browsers = _rex_list_browser_blocks(rex_bin)
    try:
        proc = subprocess.run(
            [rex_bin, "do", "leaf_browser", f"url={url}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=REX_TIMEOUT_SEC,
        )
    except FileNotFoundError:
        print(f"jarvis-ui: warning: {rex_bin} not found; keeping server running", file=sys.stderr, flush=True)
        return False
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"jarvis-ui: warning: rex launch failed ({exc}); keeping server running", file=sys.stderr, flush=True)
        return False
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
        print(
            f"jarvis-ui: warning: rex do leaf_browser failed ({detail}); keeping server running",
            file=sys.stderr,
            flush=True,
        )
        return False
    if before_browsers is not None:
        before_set = set(before_browsers)
        for attempt in range(15):
            after_browsers = _rex_list_browser_blocks(rex_bin)
            if after_browsers is None:
                break
            new_blk = next((bid for bid in reversed(after_browsers) if bid not in before_set), None)
            if new_blk:
                try:
                    subprocess.run(
                        [rex_bin, "zoom", new_blk, "--on"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=REX_TIMEOUT_SEC,
                    )
                except (subprocess.SubprocessError, OSError):
                    pass
                break
            if attempt < 14:
                time.sleep(0.1)
    return True


def create_server(cfg: UIConfig, poll_interval: float = SSE_POLL_SEC) -> JarvisUIServer:
    return JarvisUIServer(cfg, poll_interval=poll_interval)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Jarvis local web chat UI")
    p.add_argument("--repo", default=".", help="Repository root containing handoffs/ (default: .)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="Localhost port to bind (default: 0 = ephemeral)")
    p.add_argument("--transcript", default=None, help="Explicit transcript JSONL path override")
    p.add_argument("--agy-brain-dir", default=None, help="Override ~/.gemini/antigravity-cli/brain directory")
    p.add_argument("--jarvis-home", default=None, help="Override $JARVIS_HOME or ~/.jarvis directory")
    p.add_argument("--jarvis-bin", default=None, help="Override <repo>/handoffs/bin/jarvis path")
    p.add_argument("--rex-bin", default="rex", help="Override rex binary name or path (default: rex)")
    p.add_argument("--token", default=None, help="Optional fixed auth token (default: random)")
    p.add_argument("--open-rex", action="store_true", help="Open UI in Rex's WebKit browser pane after binding")
    p.add_argument("--once-state", action="store_true", help="Print JSON state snapshot once and exit")
    p.add_argument("--max-messages", type=int, default=DEFAULT_MAX_MESSAGES, help="Max chat messages returned")
    p.add_argument("--no-quota-refresh", action="store_true", help="Disable automatic background agy quota refresh")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    cfg = UIConfig(
        repo_dir=Path(args.repo),
        port=args.port,
        transcript=Path(args.transcript) if args.transcript else None,
        agy_brain_dir=Path(args.agy_brain_dir) if args.agy_brain_dir else None,
        jarvis_home=Path(args.jarvis_home) if args.jarvis_home else None,
        jarvis_bin=Path(args.jarvis_bin) if args.jarvis_bin else None,
        rex_bin=args.rex_bin,
        token=args.token,
        open_rex=args.open_rex,
        max_messages=args.max_messages,
        quota_refresh=not args.no_quota_refresh,
    )

    if args.once_state:
        print(json.dumps(build_state(cfg), ensure_ascii=False, indent=2), flush=True)
        return 0

    server = create_server(cfg)
    print(f"jarvis-ui: {server.url}", flush=True)

    stop_once = threading.Event()

    def _request_stop(_signum: int, _frame: Any) -> None:
        if stop_once.is_set():
            return
        stop_once.set()
        server.shutdown_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)

    if cfg.open_rex:
        threading.Thread(target=open_in_rex, args=(server.url, cfg.rex_bin), daemon=True).start()

    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.shutdown_event.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
