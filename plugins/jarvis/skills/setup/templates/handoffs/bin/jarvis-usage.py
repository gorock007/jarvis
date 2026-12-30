#!/usr/bin/env python3
"""jarvis-usage: one usage report across Claude Code, Codex, agy and OpenCode.

Reduces this checkout's telemetry ledger (jarvis-telemetry.py), its run registry and
archived handoffs, and the Claude transcript requests cc_usage_audit.py hands over, into
the report's additive fields: telemetry_schema, by_agent_model_role, ratios, coverage,
limits, sources, merges and budget. cc_usage_audit.py imports it by file name; the CLI
below is for tests and for `jarvis usage`'s text rendering.

Rules (the observability design's "Multi-CLI usage report"):
- The period is [since, until) in UTC, and new time data ends at min(until, now). Timing
  intervals are cut to it, runs launched before `since` included; starts, resumes,
  completions and merges count by their own timestamps.
- One source per usage unit: a Claude run's transcript requests, else the CLI's structured
  units (deltas once per unit id; without them the latest cumulative snapshot). A summary
  overlapping detail is a check, never added. A cumulative report whose invocation began
  before `since` is unattributable, never prorated. Unknown counters stay null, never $0.
- Joins: the telemetry session key, else one brief + start-time match (inferred); two
  attempts are never matched by brief alone.
- Merges: the ledger's handoff.merged, else Git-added archives, else an ignored file's
  mtime (estimated); each archive path counts once.
- Ledger, registry and merges are this checkout's; --all-projects widens only Claude
  transcripts, and the report says so.
Local only: no network, no agent CLI started. Python 3.8+ stdlib; run with python3 -I -B.
"""
import argparse
import collections
import datetime as dt
import importlib.util
import json
import os
import re
import statistics
import subprocess
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = 1
USD_TARGET = 0.3
# reduce_runs flags that leave a run's active time a lower bound, not a measurement
INCOMPLETE = {"missing_turn_close", "missing_resume", "missing_turn_start", "missing_pause", "turns_unavailable",
              "telemetry_gap", "missing_turn_identity", "clock_regression", "incomplete", "legacy",
              "unattributed_invocation", "missing_run_start"}
TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens")
# agents whose cached counts are a subset of their input count (so never added to it)
CACHE_IN_INPUT = {"codex", "agy"}
SCOPES = ("session", "invocation", "turn", "step", "request")   # broadest first
REVIEW = ("clean", "corrected", "escalated", "respawned")
STATUSES = ("done", "partial", "blocked")
LEAD_ROLES = {"orchestrator": "lead", "lead": "lead", "worker": "worker"}


def telemetry_module():
    path = os.path.join(HERE, "jarvis-telemetry.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("jarvis_telemetry", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def parse_time(value):
    """ISO 8601 (Z or offset; naive means UTC) to epoch ms."""
    t = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return int(t.timestamp() * 1000)


def iso(ms):
    return None if ms is None else dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def brief_key(value):
    value = (value or "").strip().split(" ")[0].replace("\\", "/")
    m = re.search(r"(?:^|/)(handoffs/briefs/[^/\s]+\.md)$", value)
    return m.group(1) if m else value


def overlap(a, b, lo, hi):
    return max(0, min(b, hi) - max(a, lo))


def epoch_ms(value):
    return int(value) * 1000 if (value or "").isdigit() else None


def read_registry(root):
    """Run records, last value of a key wins (as the shell's awk reads them)."""
    out = []
    d = os.path.join(root, "handoffs", ".jarvis", "runs")
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for name in names:
        path = os.path.join(d, name)
        if name.startswith(".") or not os.path.isfile(path):
            continue
        rec = {}
        try:
            with open(path, errors="replace") as fh:
                for line in fh:
                    k, sep, v = line.rstrip("\n").partition(": ")
                    if sep:
                        rec[k] = v.strip()
        except OSError:
            continue
        out.append({"native_run": name, "agent": rec.get("agent") or None, "model": rec.get("model") or None,
                    "brief": brief_key(rec.get("brief")) or None, "start": epoch_ms(rec.get("spawned")),
                    "end": epoch_ms(rec.get("ended")), "state": rec.get("state", ""),
                    "merge_outcome": rec.get("merge_outcome") or None, "merge_reason": rec.get("merge_reason") or None,
                    "budget": bool(rec.get("budget") or rec.get("budget_was")), "paused": bool(rec.get("paused"))})
    return out


def handoff_fields(path):
    out = {}
    try:
        with open(path, errors="replace") as fh:
            for line in fh:
                for key in ("brief", "status"):
                    if key not in out and line.startswith(key + ":"):
                        out[key] = line.split(":", 1)[1].strip().split(" ")[0]
    except OSError:
        pass
    return out


def git_lines(root, *args):
    try:
        p = subprocess.run(["git", "-c", "core.quotepath=off"] + list(args), cwd=root, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.decode("utf-8", "replace") if p.returncode == 0 else None


def archive_merges(root):
    """{path: (epoch ms, how)} for handoffs/merged/*.md: Git's latest add, else an ignored file's mtime."""
    out = {}
    direct = re.compile(r"^handoffs/merged/[^/]+\.md$")
    log = git_lines(root, "log", "--diff-filter=A", "--name-only", "--format=@%ct", "--", "handoffs/merged")
    when = None
    for line in (log or "").splitlines():
        if line.startswith("@") and line[1:].isdigit():
            when = int(line[1:]) * 1000
        elif direct.match(line) and when is not None and line not in out:
            out[line] = (when, "git")          # log is newest first: the latest add
    ignored = git_lines(root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", "handoffs/merged")
    for path in (ignored or "").split("\0"):
        if direct.match(path) and path not in out:
            try:
                out[path] = (int(os.path.getmtime(os.path.join(root, path)) * 1000), "mtime")
            except OSError:
                pass
    return out


class Report:
    def __init__(self, root, since_ms, until_ms, now_ms, claude=None, all_projects=False, lead_agent=None,
                 jarvis_home=None):
        self.root = os.path.abspath(root) if root else ""
        self.since, self.until = since_ms, until_ms
        self.cutoff = min(until_ms, now_ms)
        self.claude = claude
        self.all_projects = all_projects
        self.lead_agent = lead_agent
        self.home = jarvis_home
        self.rows = {}
        self.cov = {"boundary_unattributable": 0, "unreconciled_summaries": 0, "summaries_replaced": 0,
                    "duplicate_units": 0, "unpriced_requests": 0, "incomplete_units": 0}
        self.joins = collections.Counter()
        self.present = set()

    # ------------------------------------------------------------------ helpers
    def in_window(self, ms):
        return ms is not None and self.since <= ms < self.cutoff

    def row(self, agent, model, role):
        key = (agent, model, role)
        if key not in self.rows:
            self.rows[key] = {
                "agent": agent, "model": model, "role": role,
                "runs_started": 0, "runs_observed": 0, "open_runs": 0, "completed_runs": 0,
                "turns": 0, "resumed_invocations": 0, "respawns": 0,
                "active_sec": {"hook_turn": None, "cli_lifetime": None}, "active_coverage": "complete",
                "wall_sec": None, "median_closed_wall_sec": None, "_walls": [],
                "merged_handoffs": 0, "review_outcomes": dict.fromkeys(REVIEW + ("unrecorded",), 0),
                "review_reasons": {}, "handoff_status": dict.fromkeys(STATUSES, 0),
                "budget_hits": 0, "limit_episodes_429": 0, "limit_episodes_other": 0,
                "tokens": dict.fromkeys(TOKENS + ("total",)), "api_equivalent_usd": None, "cli_reported_usd": None,
                "estimated_usd": None, "priced_runs": 0, "usage_runs": 0, "unpriced_requests": 0,
                "unjoined_sessions": 0, "quality": [], "_priced": set(), "_usage": set(), "_quality": set()}
        return self.rows[key]

    def add(self, row, path, value):
        if value is None:
            return
        d = row
        for k in path[:-1]:
            d = d[k]
        d[path[-1]] = (d[path[-1]] or 0) + value

    def run_row(self, run, model=None):
        return self.row(run["agent"], model if model is not None else run["label"], run["role"])

    def model_at(self, run, at):
        model = None
        for sw in run["models"]:
            if sw["at_ms"] <= at or model is None:
                model = sw["model"]
        return model if model is not None else run["label"]

    # ------------------------------------------------------------------ sources
    def load(self):
        self.tm = None
        self.read = {"ok": True, "events": [], "coverage": {"missing": True}, "errors": []}
        try:
            self.tm = telemetry_module()
        except Exception:  # noqa: BLE001 (an unloadable helper is reported, never fatal)
            self.tm = None
        if self.tm and self.root:
            self.read = self.tm.read_events(self.root, jarvis_home=self.home)
        self.events = sorted(self.read["events"], key=lambda e: (e["observed_at_ms"], e["recorded_at_ms"]))
        self.reduced = {}
        if self.tm and self.events:
            self.reduced = self.tm.reduce_runs(self.events, self.cutoff)
        self.registry = read_registry(self.root) if self.root else []

    def build_runs(self):
        starts, parent, self.session_runs = {}, {}, collections.defaultdict(set)
        self.by_run = collections.defaultdict(list)
        for e in self.events:
            rid = e["run_id"]
            if not rid:
                continue
            self.by_run[rid].append(e)
            if e["event"] == "run.start" and rid not in starts:
                starts[rid] = e
            if e["session_key"]:
                self.session_runs[e["session_key"]].add(rid)
            if e["parent_run_id"] and e["parent_run_id"] != rid:
                parent.setdefault(rid, e["parent_run_id"])
        runs = {}
        for rid, r in self.reduced.items():
            st = starts.get(rid) or {}
            runs[rid] = {"id": rid, "telemetry": True, "role": r["role"], "agent": r["agent"], "brief": r["brief"],
                         "start": r["started_at_ms"], "end": r["ended_at_ms"], "open": r["open"],
                         "flags": set(r["coverage"]), "intervals": r["working_intervals"],
                         "cli": r["cli_lifetime_by_invocation"], "models": [m for m in r["model_switches"] if m["model"]],
                         "native_run": st.get("native_run"), "quality": "observed",
                         "budget": False, "paused": False, "merge_outcome": None, "merge_reason": None, "state": ""}
        for rec in self.registry:
            match = next((run for run in runs.values() if run["native_run"] == rec["native_run"]
                          and rec["start"] is not None and run["start"] == rec["start"]), None)
            if match is None:
                rid = "registry:%s:%s" % (rec["native_run"], rec["start"])
                terminal = rec["state"] in ("merged", "closed", "lost")
                match = runs[rid] = {
                    "id": rid, "telemetry": False, "role": "worker", "agent": rec["agent"], "brief": rec["brief"],
                    "start": rec["start"], "end": rec["end"], "open": not terminal and rec["end"] is None,
                    "flags": {"legacy", "turns_unavailable"}, "intervals": [], "cli": {},
                    "models": [{"at_ms": rec["start"] or 0, "model": rec["model"]}] if rec["model"] else [],
                    "native_run": rec["native_run"], "quality": "legacy"}
            for k in ("budget", "paused", "merge_outcome", "merge_reason", "state"):
                match[k] = rec[k]
            if not match["models"] and rec["model"]:
                match["models"] = [{"at_ms": match["start"] or 0, "model": rec["model"]}]
        self.parent = {k: v for k, v in parent.items() if v in runs}
        self.runs = runs
        self.name_aliases()
        for run in runs.values():
            distinct = {m["model"] for m in run["models"]}
            run["label"] = distinct.pop() if len(distinct) == 1 else ("mixed" if distinct else None)
        # A native child (parent_run_id) inherits its owner's role and is part of the owner's run:
        # its working intervals join the owner's union, its usage stays separate units.
        for run in runs.values():
            top = runs[self.owner(run["id"])]
            run["child"] = top is not run
            if run["role"] is None:
                run["role"] = top["role"]
            if run["child"] and run["intervals"]:
                top["intervals"] = self.tm.union_intervals(top["intervals"] + run["intervals"])
                run["intervals"] = []

    def name_aliases(self):
        """A brief may name a Claude model by alias (sonnet, opus[1m]); transcripts and hooks give its full id. Each
        alias becomes the first full id its run is seen with, so that the run and its cost share a row."""
        ids = collections.defaultdict(list)
        for run in self.runs.values():
            ids[run["id"]] += [m["model"] for m in run["models"]]
        sessions = collections.defaultdict(list)
        for r in (self.claude or {}).get("requests", []):
            sessions[r["session"]].append(r)
        for sid, reqs in sessions.items():
            run, _ = self.join_session(sid, reqs)
            if run:
                ids[run["id"]] += [r["model"] for r in sorted(reqs, key=lambda r: (bool(r.get("agent_id")), r["t_ms"]))]
        for run in self.runs.values():
            if run["agent"] == "claude":
                for m in run["models"]:
                    alias = m["model"].split("[")[0].lower()
                    if not alias.startswith("claude-"):
                        full = next((i for i in ids[run["id"]] if i and i.startswith("claude-") and alias in i.split("-")), None)
                        m["model"] = full or m["model"]

    def owner(self, rid):
        seen = set()
        while rid in self.parent and rid not in seen:
            seen.add(rid)
            rid = self.parent[rid]
        return rid

    # ------------------------------------------------------------------ reducers
    def reduce_time(self):
        self.side = {"lead": set(), "worker": set()}
        attempts = collections.defaultdict(list)
        for run in self.runs.values():
            if run["role"] == "worker" and run["brief"] and run["start"] is not None and run["id"] == self.owner(run["id"]):
                attempts[run["brief"]].append(run["start"])
        for run in self.runs.values():
            start, end = run["start"], run["end"]
            started = self.in_window(start)
            ended = self.in_window(end)
            wall = None
            if start is not None and (end is not None or run["open"]):
                wall = overlap(start, end if end is not None else self.cutoff, self.since, self.cutoff) / 1000.0
            events = [e for e in self.by_run.get(run["id"], ()) if self.in_window(e["observed_at_ms"])]
            if run["child"] or not (started or ended or wall or events):
                continue
            row = self.run_row(run)  # only now: a run outside the window has no row
            self.present.add(run["id"])
            row["runs_started"] += started
            row["completed_runs"] += ended
            row["open_runs"] += run["open"]
            self.add(row, ("wall_sec",), wall)
            if ended and start is not None and end >= start:
                row["_walls"].append((end - start) / 1000.0)
            row["budget_hits"] += bool(run["budget"] and started)
            row["_quality"].add(run["quality"])
            if started and run["role"] == "worker" and run["brief"] and any(t < start for t in attempts[run["brief"]]):
                row["respawns"] += 1
            # active time: hook turns cut at observed model switches, CLI lifetime per invocation.
            # A run whose turns are reported has a measured zero, not an unknown, when idle in the window.
            if run["telemetry"] and "turns_unavailable" not in run["flags"]:
                self.add(row, ("active_sec", "hook_turn"), 0.0)
            for a, b in run["intervals"]:
                cuts = sorted({a, b} | {m["at_ms"] for m in run["models"] if a < m["at_ms"] < b})
                for x, y in zip(cuts, cuts[1:]):
                    sec = overlap(x, y, self.since, self.cutoff) / 1000.0
                    if sec:
                        self.add(self.run_row(run, self.model_at(run, x)), ("active_sec", "hook_turn"), sec)
            inv_start = {e["invocation"]: e["observed_at_ms"] for e in self.by_run.get(run["id"], ())
                         if e["event"] == "invocation.start" and e["invocation"] is not None}
            inv_end = {e["invocation"]: e["observed_at_ms"] for e in self.by_run.get(run["id"], ())
                       if e["event"] == "invocation.end" and e["timing_basis"] == "cli_lifetime"}
            for inv, sec in run["cli"].items():
                at = inv_end.get(inv)
                if not self.in_window(at):
                    continue
                began = inv_start.get(inv, start)
                if began is not None and began < self.since:
                    run["flags"].add("boundary_cli_lifetime")
                    sec = min(sec, (at - self.since) / 1000.0)
                self.add(self.run_row(run, self.model_at(run, at)), ("active_sec", "cli_lifetime"), sec)
            turns = {}   # each turn once, under the model of its first event in the window
            for e in events:
                if e["event"].startswith("turn.") and e["turn_id"]:
                    turns.setdefault((e["invocation"], e["turn_id"]), e["observed_at_ms"])
            for at in turns.values():
                self.run_row(run, self.model_at(run, at))["turns"] += 1
            for e in events:
                if e["event"] == "invocation.start" and (e["invocation"] or 1) > 1:
                    self.run_row(run, self.model_at(run, e["observed_at_ms"]))["resumed_invocations"] += 1
            if run["flags"] & INCOMPLETE:
                row["active_coverage"] = "incomplete"
            if run["role"] in self.side:
                self.side[run["role"]].add(run["id"])

    def unit_total(self, agent, u):
        known = [u.get(k) for k in ("input_tokens", "output_tokens")]
        if agent not in CACHE_IN_INPUT:
            known += [u.get("cache_read_tokens"), u.get("cache_write_tokens")]
        known = [v for v in known if v is not None]
        return sum(known) if known else None

    def add_unit(self, row, agent, u, run_id=None):
        for k in TOKENS:
            self.add(row, ("tokens", k), u.get(k))
        self.add(row, ("tokens", "total"), self.unit_total(agent, u))
        basis = {"api_equivalent": "api_equivalent_usd", "cli_reported": "cli_reported_usd",
                 "estimated": "estimated_usd"}.get(u.get("usd_basis"))
        if basis and u.get("usd") is not None:
            self.add(row, (basis,), u["usd"])
            if basis == "api_equivalent_usd" and run_id:
                row["_priced"].add(run_id)
        if run_id:
            row["_usage"].add(run_id)
        if u.get("complete") is False:
            self.cov["incomplete_units"] += 1

    def reduce_claude(self):
        """Transcript requests: deduped per (session, subagent, request id), joined to a run once."""
        self.covered = set()
        if not self.claude:
            return
        seen, sessions = set(), collections.OrderedDict()
        for r in self.claude.get("requests", []):
            key = (r["session"], r.get("agent_id") or "", r.get("rid"))
            if r.get("rid") is not None and key in seen:
                self.cov["duplicate_units"] += 1
                continue
            seen.add(key)
            sessions.setdefault(r["session"], []).append(r)
        for sid, reqs in sessions.items():
            run, how = self.join_session(sid, reqs)
            self.joins[how] += 1
            role = run["role"] if run else LEAD_ROLES.get(reqs[0].get("role") or "")
            if run:
                self.covered.add(run["id"])
            counted = False
            for r in reqs:
                if not (self.since <= r["t_ms"] < self.until):
                    continue
                counted = True
                row = self.row("claude", r["model"], role)
                u = {"input_tokens": r.get("input_tokens"), "output_tokens": r.get("output_tokens"),
                     "cache_read_tokens": r.get("cache_read_tokens"), "cache_write_tokens": r.get("cache_write_tokens"),
                     "usd": r.get("usd"), "usd_basis": "api_equivalent" if r.get("usd") is not None else None}
                self.add_unit(row, "claude", u, run["id"] if run else None)
                if r.get("usd") is None:
                    row["unpriced_requests"] += 1
                    self.cov["unpriced_requests"] += 1
                row["_quality"].add("inferred" if how == "inferred" else "observed")
            if counted and run:
                self.present.add(self.owner(run["id"]))
            elif counted:
                self.row("claude", reqs[0]["model"], role)["unjoined_sessions"] += 1

    def join_session(self, sid, reqs):
        if self.tm:
            ids = {rid for rid in self.session_runs.get(self.tm.digest("claude", sid), ()) if rid in self.runs}
            if len(ids) == 1:
                return self.runs[ids.pop()], "exact"
            if len(ids) > 1:
                return None, "ambiguous"
        first = min([r["first_ms"] for r in reqs if r.get("first_ms") is not None] or [r["t_ms"] for r in reqs])
        brief = next((r.get("brief") for r in reqs if r.get("brief")), "")
        if not brief:
            return None, "unjoined"
        cands = [run for run in self.runs.values() if run["agent"] == "claude" and run["role"] == "worker"
                 and run["brief"] == brief and run["start"] is not None and run["start"] <= first + 60000
                 and (run["end"] is None or run["end"] + 60000 >= first)]
        if len(cands) == 1:
            return cands[0], "inferred"
        return None, "ambiguous" if cands else "unjoined"

    def reduce_usage(self):
        groups = collections.OrderedDict()
        inv_start = {}
        for e in self.events:
            if e["event"] == "invocation.start" and e["run_id"]:
                inv_start.setdefault((e["run_id"], e["invocation"]), e["observed_at_ms"])
            if e["event"] != "usage.observed" or not e["usage"] or e["observed_at_ms"] >= self.cutoff:
                continue
            key = (e["run_id"], e["invocation"]) if e["run_id"] else (None, e["agent"], e["session_key"], e["invocation"])
            groups.setdefault(key, []).append(e)
        for key, evs in groups.items():
            run = self.runs.get(key[0]) if key[0] else None
            if run and run["id"] in self.covered:
                self.cov["summaries_replaced"] += 1      # the transcript is this run's source
                continue
            deltas, cums = collections.OrderedDict(), {}
            for e in evs:
                u = e["usage"]
                if u["mode"] == "delta":
                    k = (u["scope"], u["unit_id"])
                    if k in deltas:
                        self.cov["duplicate_units"] += 1
                    deltas[k] = e
                elif u["mode"] == "cumulative":
                    cums[u["scope"]] = e                    # events are in time order: the latest stands
            chosen = []
            if deltas:
                chosen = [e for e in deltas.values() if self.in_window(e["observed_at_ms"])]
                summary = next((cums[s] for s in ("session", "invocation") if s in cums), None)
                if summary:
                    s = summary["usage"]
                    sums = {k: sum(e["usage"][k] for e in deltas.values() if e["usage"][k] is not None) for k in TOKENS}
                    if any(s[k] is not None and s[k] != sums[k] for k in TOKENS):
                        self.cov["unreconciled_summaries"] += 1
                        if run:
                            run["flags"].add("unreconciled_usage")
            elif cums:
                e = cums[next(s for s in SCOPES if s in cums)]
                began = inv_start.get((key[0], key[1])) if key[0] else None
                if began is None and run:
                    began = run["start"]
                if e["observed_at_ms"] < self.since:
                    pass
                elif began is not None and began < self.since:
                    self.cov["boundary_unattributable"] += 1
                    if run:
                        run["flags"].add("boundary_usage")
                else:
                    chosen = [e]
            for e in chosen:
                agent = run["agent"] if run else e["agent"]
                model = e["model"] or (self.model_at(run, e["observed_at_ms"]) if run else None)
                role = run["role"] if run else e["role"]
                self.add_unit(self.row(agent, model, role), agent, e["usage"], run["id"] if run else None)
                if run:
                    self.present.add(self.owner(run["id"]))
                if not run:
                    self.row(agent, model, role)["_quality"].add("unbound")

    def reduce_merges(self):
        ledger = collections.OrderedDict()
        for e in self.events:
            h = e["handoff"]
            if e["event"] != "handoff.merged" or not h:
                continue
            key = h["path"] or h["merge_id"] or e["event_id"]
            if key not in ledger:
                ledger[key] = e
        archive = archive_merges(self.root) if self.root else {}
        merges = []   # (path, at, how, status, review, reason, run ids)
        for key, e in ledger.items():
            h = e["handoff"]
            merges.append((h["path"], e["observed_at_ms"], "ledger", h["status"], h["review_outcome"],
                           h["reason_code"], [r for r in (h["attributed_run_ids"] or []) if r in self.runs]))
        for path, (at, how) in archive.items():
            if path in ledger:
                continue
            f = handoff_fields(os.path.join(self.root, path))
            run = self.legacy_owner(brief_key(f.get("brief")), at)
            merges.append((path, at, how, f.get("status"), run["merge_outcome"] if run else None,
                           run["merge_reason"] if run else None, [run["id"]] if run else []))
        counts = collections.Counter()
        unattributed = 0
        credited = set()
        for path, at, how, status, review, reason, ids in merges:
            if not (self.since <= at < self.until):
                continue
            counts[how] += 1
            keys = {(self.runs[i]["agent"], self.runs[i]["label"], self.runs[i]["role"]) for i in ids}
            if len(keys) != 1:
                unattributed += 1
                continue
            row = self.row(*keys.pop())
            row["merged_handoffs"] += 1
            if status in STATUSES:
                row["handoff_status"][status] += 1
            row["review_outcomes"][review if review in REVIEW else "unrecorded"] += 1
            if review == "corrected":
                r = reason or "?"
                row["review_reasons"][r] = row["review_reasons"].get(r, 0) + 1
            credited.update(ids)
        # an escalated or respawned run is a review outcome without a merged handoff of its own
        for run in self.runs.values():
            if run["id"] in self.present and run["id"] not in credited and run["merge_outcome"] in ("escalated", "respawned"):
                self.run_row(run)["review_outcomes"][run["merge_outcome"]] += 1
        self.merges = {"total": sum(counts.values()), "ledger": counts["ledger"], "git": counts["git"],
                       "mtime": counts["mtime"], "unattributed": unattributed, "scope": "this-checkout"}

    def legacy_owner(self, brief, at):
        """The run a ledger-less archive belongs to: the brief's only attempt by then, else its only merged one."""
        if not brief:
            return None
        cands = [r for r in self.runs.values() if r["brief"] == brief and r["role"] == "worker"
                 and r["start"] is not None and r["start"] <= at]
        if len(cands) > 1:
            cands = [r for r in cands if r["state"] == "merged"]
        return cands[0] if len(cands) == 1 else None

    def reduce_limits(self):
        episodes = collections.OrderedDict()
        last = {}
        for e in self.events:
            if e["event"] != "provider.limit" or not e["limit"] or not self.in_window(e["observed_at_ms"]):
                continue
            lim = e["limit"]
            if lim["episode_id"]:
                key = ("id", lim["episode_id"])
            else:
                # one episode per run/invocation/code; sightings within 60 s of the last merge
                base = (e["run_id"] or e["quota_bucket"], e["invocation"], lim["code"] or lim["kind"])
                prev = last.get(base)
                key = prev if prev and e["observed_at_ms"] - episodes[prev]["last"] <= 60000 else ("at", base, e["observed_at_ms"])
                last[base] = key
            ep = episodes.setdefault(key, {"e": e, "is429": False, "last": e["observed_at_ms"]})
            ep["is429"] |= lim["status_code"] == 429
            ep["last"] = e["observed_at_ms"]
        buckets = collections.OrderedDict()
        total = collections.Counter()
        for ep in episodes.values():
            e = ep["e"]
            kind = "limit_episodes_429" if ep["is429"] else "limit_episodes_other"
            total[kind] += 1
            run = self.runs.get(e["run_id"]) if e["run_id"] else None
            if run:
                self.run_row(run, self.model_at(run, e["observed_at_ms"]))[kind] += 1
            else:
                self.row(e["agent"], e["model"], e["role"])[kind] += 1
            b = buckets.setdefault(e["quota_bucket"], {"quota_bucket": e["quota_bucket"], "agent": e["agent"],
                                                       "provider": e["provider"], "episodes_429": 0,
                                                       "episodes_other": 0, "last_at": None})
            b["episodes_429" if ep["is429"] else "episodes_other"] += 1
            b["last_at"] = iso(ep["last"])
        self.limits = {"scope": "this-checkout", "episodes_429": total["limit_episodes_429"],
                       "episodes_other": total["limit_episodes_other"], "by_bucket": list(buckets.values()),
                       "note": "limit episodes, not exact failed-request counts"}

    # ------------------------------------------------------------------ outputs
    def side_state(self, role):
        ids = self.side[role]
        if not ids:
            return "unobserved"
        if self.unbound_turns or any(self.runs[i]["flags"] & INCOMPLETE for i in ids):
            return "incomplete"
        return "complete"

    def ratio(self, lead, worker, complete):
        if not worker:
            return {"lead_sec": lead, "worker_sec": worker, "ratio": None, "benchmark_status": "n/a"}
        return {"lead_sec": lead, "worker_sec": worker,
                "ratio": None if lead is None else round(lead / worker, 4),
                "benchmark_status": "measured" if complete and lead is not None else "incomplete"}

    def ratios(self):
        rows = list(self.rows.values())
        lead_c, worker_c = self.side_state("lead"), self.side_state("worker")
        complete = lead_c == "complete" and worker_c == "complete"
        time_ratio = {"label": "coord/build active time (agent-time summed across runs, this checkout; not elapsed time)"}
        per_hour = {"label": "merged handoffs per observed worker active hour (this checkout)"}
        for basis in ("hook_turn", "cli_lifetime"):
            lead = [r["active_sec"][basis] for r in rows if r["role"] == "lead" and r["active_sec"][basis] is not None]
            work = [r["active_sec"][basis] for r in rows if r["role"] == "worker" and r["active_sec"][basis] is not None]
            lead, work = (sum(lead) if lead else None), (sum(work) if work else None)
            time_ratio[basis] = self.ratio(lead, work, complete)
            if not work:
                per_hour[basis] = {"merged": self.merges["total"], "worker_hours": None, "value": None, "benchmark_status": "n/a"}
            else:
                per_hour[basis] = {"merged": self.merges["total"], "worker_hours": round(work / 3600, 4),
                                   "value": round(self.merges["total"] / (work / 3600), 4),
                                   "benchmark_status": "measured" if worker_c == "complete" else "incomplete"}
        lead_usd = sum(r["api_equivalent_usd"] or 0 for r in rows if r["agent"] == "claude" and r["role"] == "lead")
        work_usd = sum(r["api_equivalent_usd"] or 0 for r in rows if r["agent"] == "claude" and r["role"] == "worker")
        reasons = []
        non_claude_lead = (self.lead_agent not in (None, "", "claude")) or any(
            r["agent"] not in ("claude", None) and r["role"] == "lead" and r["runs_observed"] for r in rows)
        if non_claude_lead:
            reasons.append("non_claude_lead_unpriced")
        if any(r["agent"] != "claude" and r["role"] == "worker" and r["runs_observed"] for r in rows):
            reasons.append("non_claude_workers_outside_subset")
        if any(r["unpriced_requests"] for r in rows if r["agent"] == "claude" and r["role"] in ("lead", "worker")):
            reasons.append("unpriced_claude_requests")
        status = ("unmeasurable" if non_claude_lead else "n/a" if not work_usd else
                  "incomplete" if reasons else "measured")
        usd = {"label": "coord/build API-equivalent USD (Claude observed subset)",
               "note": "API-equivalent estimate at configured list prices; not subscription spend",
               "scope": "all-projects" if self.all_projects else "this-project",
               "lead_usd": lead_usd, "worker_usd": work_usd,
               "ratio": round(lead_usd / work_usd, 4) if work_usd and not non_claude_lead else None,
               "benchmark_status": status, "target": USD_TARGET,
               "within_target": (lead_usd / work_usd <= USD_TARGET) if status == "measured" else None,
               "reasons": reasons}
        return {"coord_build_active_time": time_ratio, "coord_build_api_usd": usd,
                "merged_per_worker_active_hour": per_hour}

    def build(self):
        self.load()
        self.build_runs()
        self.unbound_turns = sum(1 for e in self.events if not e["run_id"] and e["event"].startswith("turn.")
                                 and self.in_window(e["observed_at_ms"]))
        self.reduce_time()
        self.reduce_claude()
        self.reduce_usage()
        self.reduce_merges()
        self.reduce_limits()
        for run in self.runs.values():
            if run["id"] in self.present:
                row = self.run_row(run)
                row["runs_observed"] += 1
        rows = []
        for row in self.rows.values():
            walls = row.pop("_walls")
            row["median_closed_wall_sec"] = statistics.median(walls) if walls else None
            row["priced_runs"], row["usage_runs"] = len(row.pop("_priced")), len(row.pop("_usage"))
            row["quality"] = sorted(row.pop("_quality"))
            if "legacy" in row["quality"] and row["active_coverage"] == "complete" and row["runs_observed"]:
                row["active_coverage"] = "incomplete"
            rows.append(row)
        rows.sort(key=lambda r: (r["role"] != "lead", r["role"] is None, -r["runs_observed"],
                                 r["agent"] or "~", r["model"] or "~"))
        rc = self.read.get("coverage", {})
        if not self.tm:
            tstatus = "unavailable"
        elif not self.root:
            tstatus = "not-requested"
        elif not self.read.get("ok") and "unreadable" in rc.get("warnings", []):
            tstatus = "unreadable"
        elif rc.get("missing"):
            tstatus = "absent"
        else:
            tstatus = "present" if self.events else "empty"
        flags = collections.Counter(f for i in self.present for f in self.runs[i]["flags"])
        claude_status = (self.claude or {}).get("status", "not-requested")
        coverage = {
            "scope": {"ledger": "this-checkout", "registry": "this-checkout", "merges": "this-checkout",
                      "claude_transcripts": "all-projects" if self.all_projects else "this-project",
                      "report": "mixed" if self.all_projects else "this-checkout"},
            "telemetry": {"status": tstatus, "note": "no telemetry yet" if tstatus in ("absent", "empty") else None,
                          "events": len(self.events), "unbound_turn_events": self.unbound_turns,
                          **{k: rc.get(k, 0) for k in ("malformed", "duplicates", "unsupported", "truncated_bytes",
                                                        "pending", "gaps", "quarantined")},
                          "warnings": sorted(set(rc.get("warnings", [])))},
            "claude_transcripts": claude_status,
            "runs": {"observed": len(self.present),
                     "telemetry": sum(1 for i in self.present if self.runs[i]["telemetry"]),
                     "legacy": sum(1 for i in self.present if not self.runs[i]["telemetry"]),
                     "incomplete": sum(1 for i in self.present if self.runs[i]["flags"] & INCOMPLETE),
                     "open": sum(1 for i in self.present if self.runs[i]["open"]), "flags": dict(sorted(flags.items()))},
            "joins": {k: self.joins.get(k, 0) for k in ("exact", "inferred", "ambiguous", "unjoined")},
            "usage": dict(self.cov),
            "active_time": {"lead": self.side_state("lead"), "worker": self.side_state("worker")},
        }
        sources = {
            "telemetry_ledger": {"status": tstatus, "events": len(self.events)},
            "run_registry": {"runs": len(self.registry)},
            "claude_transcripts": {"status": claude_status, "requests": len((self.claude or {}).get("requests", []))},
            "merges": {"ledger": self.merges["ledger"], "git": self.merges["git"],
                       "mtime_estimated": self.merges["mtime"]},
        }
        budget = [r for r in self.runs.values() if r["budget"] and r["start"] is not None
                  and self.since <= r["start"] < self.until]
        return {"telemetry_schema": SCHEMA if tstatus in ("present", "empty", "absent") else None,
                "by_agent_model_role": rows, "ratios": self.ratios(), "coverage": coverage, "limits": self.limits,
                "sources": sources, "merges": self.merges,
                "budget": {"runs": len(budget), "paused": sum(1 for r in budget if r["paused"]), "scope": "this-checkout"}}


def build(root, since_ms, until_ms, now_ms=None, claude=None, all_projects=False, lead_agent=None, jarvis_home=None):
    """The unified report's additive fields. `claude` is {"status", "requests": [...]}, as cc_usage_audit gives it."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    return Report(root, since_ms, until_ms, now_ms, claude, all_projects, lead_agent, jarvis_home).build()


# ---------------------------------------------------------------------- text
def money(x):
    return "n/a" if x is None else "$%.2f" % x


def age(sec):
    if sec is None:
        return "n/a"
    m = int(sec // 60)
    return "%dm" % m if m < 60 else "%dh%dm" % (m // 60, m % 60)


def ratio_text(r, unit=""):
    if r["benchmark_status"] == "n/a":
        return "n/a"
    value = "n/a" if r.get("ratio", r.get("value")) is None else "%.2f" % r.get("ratio", r.get("value"))
    return value + unit + ("" if r["benchmark_status"] == "measured" else " (%s)" % r["benchmark_status"])


def render(R):
    """The unified sections of `jarvis usage`, from the report JSON."""
    out = []
    cov, rat = R.get("coverage") or {}, R.get("ratios") or {}
    tel = cov.get("telemetry", {})
    scope = cov.get("scope", {})
    out.append("")
    head = "  All agents by agent · model · role (telemetry, registry and merges: this checkout"
    out.append(head + ("; Claude $: all projects)" if scope.get("report") == "mixed" else ")") + ":")
    if tel.get("note"):
        out.append("    %s — run lifecycle from the run registry, Claude cost from transcripts" % tel["note"])
    rows = [r for r in R.get("by_agent_model_role") or [] if r["runs_observed"] or r["merged_handoffs"]
            or r["tokens"]["total"] is not None or r["api_equivalent_usd"] is not None]
    if not rows:
        out.append("    none")
    for r in rows:
        act = r["active_sec"]
        active = " · ".join("%s %s" % (k.replace("_", "-"), age(v)) for k, v in act.items() if v is not None) or "n/a"
        if r["agent"] != "claude":
            cost = "CLI-reported %s" % money(r["cli_reported_usd"]) if r["cli_reported_usd"] is not None else "n/a"
        elif r["api_equivalent_usd"] is None:
            cost = "n/a (unpriced model)" if r["unpriced_requests"] else "n/a (no transcripts)"
        elif r["runs_observed"] and r["priced_runs"] < r["runs_observed"]:
            cost = "%s (%d/%d runs priced)" % (money(r["api_equivalent_usd"]), r["priced_runs"], r["runs_observed"])
        else:
            cost = money(r["api_equivalent_usd"])
        n = r["runs_started"]
        out.append("    %s · %s · %s: %d run%s started (%d observed, %d open) · %d merged · respawns %d · "
                   "median wall %s · active %s%s · hit budget %d · %s" % (
                       r["agent"] or "unknown", r["model"] or "model unknown", r["role"] or "unattributed",
                       n, "" if n == 1 else "s", r["runs_observed"], r["open_runs"], r["merged_handoffs"],
                       r["respawns"], age(r["median_closed_wall_sec"]), active,
                       "" if r["active_coverage"] == "complete" else " (incomplete)", r["budget_hits"], cost))
        ro, hs = r["review_outcomes"], r["handoff_status"]
        reasons = ", ".join("%s %d" % kv for kv in sorted(r["review_reasons"].items()))
        tokens = r["tokens"]["total"]
        out.append("      merges: clean %d · corrected %d%s · escalated %d · respawned %d · unrecorded %d · "
                   "handoffs: done %d, partial %d, blocked %d · turns %d · resumes %d · 429 %d · other limits %d · tokens %s" % (
                       ro["clean"], ro["corrected"], " (%s)" % reasons if reasons else "", ro["escalated"],
                       ro["respawned"], ro["unrecorded"], hs["done"], hs["partial"], hs["blocked"], r["turns"],
                       r["resumed_invocations"], r["limit_episodes_429"], r["limit_episodes_other"],
                       "n/a" if tokens is None else "{:,}".format(tokens)))
    t, u, h = rat.get("coord_build_active_time", {}), rat.get("coord_build_api_usd", {}), rat.get("merged_per_worker_active_hour", {})
    out.append("")
    out.append("  Ratios:")
    if t:
        out.append("    coord/build active time (agent-time): hook turns %s · CLI lifetime %s" % (
            ratio_text(t["hook_turn"]), ratio_text(t["cli_lifetime"])))
    if u:
        out.append("    coord/build API-equivalent USD (Claude observed subset): %s%s" % (
            "unmeasurable (Jarvis's own cost is unpriced)" if u["benchmark_status"] == "unmeasurable"
            else ratio_text(u), "   (target ≤ %g)" % u["target"] if u["benchmark_status"] == "measured" else ""))
    if h:
        out.append("    merged handoffs per worker active hour: hook turns %s · CLI lifetime %s" % (
            ratio_text(h["hook_turn"]), ratio_text(h["cli_lifetime"])))
    lim = R.get("limits") or {}
    out.append("    limits (this checkout): 429 episodes %d · other limit episodes %d" % (
        lim.get("episodes_429", 0), lim.get("episodes_other", 0)))
    us, runs = cov.get("usage", {}), cov.get("runs", {})
    out.append("  Coverage: telemetry %s (%d events%s) · Claude transcripts %s · runs %d (%d legacy, %d incomplete, %d open) · "
               "active time lead %s, workers %s · joins %d exact, %d inferred · usage: %d unattributable at the boundary, "
               "%d unreconciled summaries" % (
                   tel.get("status", "?"), tel.get("events", 0),
                   ", %d malformed" % tel["malformed"] if tel.get("malformed") else "", cov.get("claude_transcripts", "?"),
                   runs.get("observed", 0), runs.get("legacy", 0), runs.get("incomplete", 0), runs.get("open", 0),
                   cov.get("active_time", {}).get("lead", "?"), cov.get("active_time", {}).get("worker", "?"),
                   cov.get("joins", {}).get("exact", 0), cov.get("joins", {}).get("inferred", 0),
                   us.get("boundary_unattributable", 0), us.get("unreconciled_summaries", 0)))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command")
    rp = sub.add_parser("report", help="print the unified fields as JSON")
    rp.add_argument("--repo-root", required=True)
    rp.add_argument("--since", required=True, help="ISO time (UTC unless it carries an offset)")
    rp.add_argument("--until", required=True)
    rp.add_argument("--now", help="ISO time standing for now (default: the clock)")
    rp.add_argument("--claude", help="JSON file of {status, requests} (default: no transcripts read)")
    rp.add_argument("--all-projects", action="store_true")
    rp.add_argument("--lead-agent")
    rp.add_argument("--jarvis-home")
    sub.add_parser("render", help="read a report's JSON on stdin, print the unified text sections")
    a = ap.parse_args(argv)
    if a.command == "render":
        print(render(json.load(sys.stdin)))
        return 0
    if a.command != "report":
        ap.print_help()
        return 2
    try:
        since, until = parse_time(a.since), parse_time(a.until)
        now = parse_time(a.now) if a.now else None
    except ValueError:
        ap.error("--since, --until and --now take ISO 8601 times")
    claude = {"status": "not-requested", "requests": []}
    if a.claude:
        with open(a.claude) as fh:
            claude = json.load(fh)
    print(json.dumps(build(a.repo_root, since, until, now, claude, a.all_projects, a.lead_agent, a.jarvis_home), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
