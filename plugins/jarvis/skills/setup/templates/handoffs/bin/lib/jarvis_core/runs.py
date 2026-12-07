"""The run registry (handoffs/.jarvis/runs/<run>, one record per spawn) and the commands that
end a run: lib/runs.sh's queries, stop_run, jarvis close (lib/merge.sh's cmd_close) and
_run-set, their output, audit lines and exit codes unchanged. A headless run (hl-…) is closed
by its helper, jarvis-headless.py, run as a command (never imported); a terminal through the
host, over the bridge. `_core runs <op>` serves the bash modules that still ask (runs.sh's
wrappers)."""
import json
import os
import re
import subprocess
import sys
import time

from jarvis_core import Die, bridge, cksum, logs, openmd, procs, records, textio

H = "handoffs"
_HL = re.compile(r"hl-[0-9a-f]{16}")
_DIGITS = re.compile(r"[0-9]+")
_NUM = re.compile(r"[ \t\n\r\f\v]*[-+]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?")  # awk's $x + 0
_SPACE = "[ \t\n\r\f\v]"  # [[:space:]]
_TERMINAL = re.compile(r".*terminal:%s*([^ ]*)" % _SPACE)
_SPAWN = re.compile(r"You are a Jarvis worker\. Read AGENTS\.md, then do the task in %s/briefs/[^ \"\\]*\.md" % H)
_DECLARED = re.compile(r"%s*[-*]%s+`?([Pp][Ii][Dd]%s*)?([0-9]+)" % (_SPACE, _SPACE, _SPACE))


def short(run):
    return run[:8]


def now():
    return str(int(time.time()))


def store(ctx):
    return records.RecordStore(ctx.state)


def _set(ctx, run, *kv):
    """run_set: quietly nothing for a name that can't be a record (bash's run_ok)."""
    if records.run_ok(run):
        store(ctx).update(run, list(zip(kv[0::2], kv[1::2])))
        if {"state", "spawned"} & set(kv[0::2]):
            run_telemetry(ctx, run)


# ---------------------------------------------------------------- telemetry (lib/runs.sh's run_telemetry)

_TOKEN = re.compile(r"[A-Za-z0-9_.:@%+/-]{1,256}")
_TELEMETRY = {}


def _tok(v):
    return v if isinstance(v, str) and _TOKEN.fullmatch(v) else None


def _rel(v):
    """A checkout-relative path the helper takes (a brief), else None."""
    v = _tok(v)
    return v if v and not any(p in ("", ".", "..") for p in v.split("/")) else None


def telemetry_module(ctx):
    """jarvis-telemetry.py, loaded once from beside bin/jarvis (no bytecode written); None when it can't be."""
    if "mod" not in _TELEMETRY:
        _TELEMETRY["mod"] = None
        try:
            import importlib.util
            sys.dont_write_bytecode = True
            spec = importlib.util.spec_from_file_location(
                "jarvis_telemetry", os.path.join(ctx.lib, os.pardir, "jarvis-telemetry.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _TELEMETRY["mod"] = mod
        except Exception:  # noqa: BLE001 (telemetry never fails a command)
            pass
    return _TELEMETRY["mod"]


def telemetry_emit(ctx, payload):
    """The helper's emit in this process: best effort, never the caller's error. Empty values are
    left out; the helper checks the rest."""
    try:
        mod = telemetry_module(ctx)
        if mod is not None:
            mod.Ledger(ctx.rootp, ctx.jhome or None, hook=True).emit({k: v for k, v in payload.items() if v not in (None, "")})
    except Exception:  # noqa: BLE001
        pass


def run_telemetry(ctx, run):
    """The record's lifecycle as telemetry, after its lock is let go: run.start once it says spawned,
    run.end once it says merged, closed or lost (a spawn that failed: failed). The same deterministic
    ids as bash's run_telemetry, so either side's repeat is one event."""
    lines = store(ctx).lines(run)
    rec = lambda k: records.value_of(lines, k) or ""  # noqa: E731
    sp = rec("spawned")
    if not _DIGITS.fullmatch(sp):
        return
    model = _tok(rec("model")) if rec("model") not in ("", "default") else None
    common = {"source": "registry", "role": "worker", "native_run": _tok(run), "agent": _tok(rec("agent")),
              "brief": _rel(rec("brief")), "binding": {"spawned_epoch": int(sp)}}
    telemetry_emit(ctx, dict(common, event="run.start", model=model, model_source="launch" if model else None,
                             invocation=1, observed_at_ms=int(sp) * 1000, source_key="registry-start:%s:%s" % (run, sp)))
    st = rec("state")
    if st not in ("merged", "closed", "lost"):
        return
    out = "failed" if st == "closed" and rec("reason").startswith("spawn failed:") else st
    en = rec("ended")
    en = int(en) if _DIGITS.fullmatch(en) else int(time.time())
    telemetry_emit(ctx, dict(common, event="run.end", outcome=out, observed_at_ms=en * 1000, ended_at_ms=en * 1000,
                             source_key="registry-end:%s:%s:%s" % (run, sp, st)))


def _files(d):
    """The names a bash glob d/* gives: no dotfiles, sorted."""
    try:
        return sorted(n for n in os.listdir(d) if not n.startswith("."))
    except OSError:
        return []


# ---------------------------------------------------------------- headless runs (host-headless.sh's twins)

def hl_id(run):
    return bool(_HL.fullmatch(run or ""))


def hl_is(ctx, run):
    """A headless run of this checkout: its record says so, or its helper state is here."""
    return hl_id(run) and (store(ctx).get(run, "host") == "headless"
                           or os.path.isfile(os.path.join(ctx.state, "headless", run, "current.json")))


def hl_py(ctx):
    """The helper beside the bin/jarvis that runs (lib/'s parent), else this checkout's copy."""
    p = os.path.join(os.path.dirname(ctx.lib.rstrip("/")), "jarvis-headless.py")
    return p if os.path.isfile(p) else os.path.join(ctx.root, H, "bin", "jarvis-headless.py")


def hl(ctx, sub, *flags):
    """(exit code, its JSON or None) from jarvis-headless.py <sub> on this checkout; its stderr dropped."""
    try:
        p = subprocess.run([sys.executable, "-I", "-B", hl_py(ctx), sub, "--root", ctx.rootp] + list(flags), cwd=ctx.root,
                           env=bridge.bridge_env(os.environ), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL)
    except OSError:
        return 127, None
    try:
        d = json.loads(textio.decode(p.stdout))
    except ValueError:
        d = None
    return p.returncode, (d if isinstance(d, dict) else None)


def headless_procs(ctx, run):
    """(pid, start, role) for each live owned process of the run: its CLI, supervisor, recorded descendants."""
    rc, d = hl(ctx, "describe", "--run=" + run)
    if rc != 0 or d is None:
        return []
    out = []
    for role in ("cli", "supervisor"):
        p = d.get(role)
        if isinstance(p, dict) and p.get("alive") is True:
            out.append((_jq(p.get("pid")), _jq(p.get("start")), role))
    for p in d.get("descendants") or []:
        if isinstance(p, dict):
            out.append((_jq(p.get("pid")), _jq(p.get("start")), "descendant"))
    return out


def _jq(v):
    """A value as jq's string interpolation prints it."""
    return v if isinstance(v, str) else json.dumps(v)


def declared_pids(path):
    """The PIDs a handoff lists under "## Processes left running"."""
    try:
        lines = textio.read_lines(path)
    except OSError:
        return []
    out, on = [], False
    for line in lines:
        if line.startswith("## "):
            on = line.startswith("## Processes left running")
            continue
        m = _DECLARED.match(line) if on else None
        if m:
            out.append(m.group(2))
    return out


def _pgid(pid):
    for line in procs._ps(["-o", "pgid=", "-p", str(pid)]):
        if line.strip():
            return line.strip()
    return ""


def headless_declared(ctx, run, handoff):
    """["<pid>:<start>"] of each live recorded descendant in the process group of a declared PID
    (one of those descendants): what a merge leaves running."""
    keep = declared_pids(os.path.join(ctx.root, handoff))
    if not keep:
        return []
    anc = procs.ancestors()
    desc = []
    for pid, st, role in headless_procs(ctx, run):
        if role != "descendant" or not _DIGITS.fullmatch(pid) or int(pid) in anc or not procs.same_proc(pid, st):
            continue
        g = _pgid(pid)
        if g:
            desc.append((pid, st, g))
    groups = {g for pid, st, g in desc if pid in keep}
    return ["%s:%s" % (pid, st) for pid, st, g in desc if g in groups]


def headless_cap_drop(ctx, run):
    """Its cap index entries ($JHOME/headless-active/<checkout>.<run>.*), once it's closed."""
    d = os.path.join(ctx.jhome, "headless-active")
    pre = "%d.%s." % (cksum.crc(ctx.rootp), run)
    for n in _files(d):
        if n.startswith(pre):
            try:
                os.unlink(os.path.join(d, n))
            except OSError:
                pass


def headless_close(ctx, run, keep=()):
    """Closing first, then TERM, the grace, KILL (JARVIS_REAP=1) of what it owns; logs stay.
    (True, "") or (False, the reason in one line)."""
    if not hl_is(ctx, run):
        return False, "%s is not a headless run of this checkout" % run
    cfg = ctx.config
    reap = cfg.raw("JARVIS_REAP", "")
    rc, d = hl(ctx, "close", "--run=" + run, "--grace=" + cfg.raw("JARVIS_STOP_GRACE", ""), "--reap=" + reap,
               *["--keep=" + k for k in keep])
    if rc == 0:
        headless_cap_drop(ctx, run)
        return True, ""
    d = d or {}
    if rc == 1:
        left = ", ".join(_jq(p.get("pid")) if isinstance(p, dict) else "null" for p in (d.get("remaining") or []))
        return False, "pid %s still running after close%s; the run stays closing: close it again" % (
            left, "" if reap == "1" else " (JARVIS_REAP=0)")
    m = d.get("message")
    return False, (_jq(m) if m not in (None, "") else "") or "the headless helper gave no reason"


# ---------------------------------------------------------------- worker worktrees (jarvis-worktree.py, run as a command)

def wt_py(ctx):
    """The helper beside the bin/jarvis that runs (lib/'s parent), else this checkout's copy."""
    p = os.path.join(os.path.dirname(ctx.lib.rstrip("/")), "jarvis-worktree.py")
    return p if os.path.isfile(p) else os.path.join(ctx.root, H, "bin", "jarvis-worktree.py")


def wt(ctx, op, *flags):
    """(exit code, its JSON or {}) from jarvis-worktree.py <op> on this checkout; its stderr dropped."""
    argv = [sys.executable, "-I", "-B", wt_py(ctx), op, "--root", ctx.rootp] + list(flags)
    if ctx.config.raw("JARVIS_WORKTREE_DIR"):
        argv += ["--dir", ctx.config.raw("JARVIS_WORKTREE_DIR")]
    try:
        p = subprocess.run(argv, cwd=ctx.root, env=bridge.bridge_env(os.environ), stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        return 127, {"ok": False, "error": "can't run %s: %s" % (wt_py(ctx), e.strerror or e)}
    try:
        d = json.loads(textio.decode(p.stdout))
    except ValueError:
        d = None
    if not isinstance(d, dict):
        err = textio.decode(p.stderr).strip().splitlines()
        d = {"ok": False, "error": (err[-1] if err else "") or "jarvis-worktree.py %s gave no answer (exit %d)" % (op, p.returncode)}
    return p.returncode, d


def tree_runs(ctx, brief):
    """The brief's runs that have a worker worktree still there (worktree_state active or kept), oldest first."""
    st = store(ctx)
    return [r for r in runs_of(ctx, brief)
            if st.get(r, "worktree") and st.get(r, "worktree_id") and st.get(r, "worktree_state") in ("active", "kept")]


def tree_handoffs(tree, brief):
    """Handoffs written inside a worker's tree by mistake: its untracked handoffs/*.md whose brief: is brief."""
    d = os.path.join(tree, H)
    found = []
    for n in _files(d):
        p = os.path.join(d, n)
        if not n.endswith(".md") or not os.path.isfile(p):
            continue
        b = textio.words(_field(p, "brief"))
        if b and b[0].strip("`") == brief and subprocess.run(
                ["git", "-C", tree, "ls-files", "--error-unmatch", "--", "%s/%s" % (H, n)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=bridge.bridge_env(os.environ)).returncode:
            found.append("%s/%s" % (H, n))
    return found


def _field(path, key):
    for line in _head(path, 40):
        if line.startswith(key + ":"):
            return line[len(key) + 1:]
    return ""


def wt_finish(ctx, run, how, exclude=()):
    """After merge (merged), close (closed) or close --drop-worktree (drop): jarvis-worktree.py finish on the run's
    tree. (ok, one fragment for the caller's line)."""
    st = store(ctx)
    wid, tree = st.get(run, "worktree_id"), st.get(run, "worktree")
    if not wid:
        return True, ""
    flags = ["--id", wid, "--how", how, "--run", run]
    for p in exclude:
        flags += ["--exclude", p]
    rc, d = wt(ctx, "finish", *flags)
    patch, n = d.get("patch") or "", d.get("files") or 0
    if rc == 0 and d.get("state") == "removed":
        return True, "worktree removed" + (" (its %s kept in %s)" % (
            "unlisted changes" if how == "merged" else "changes", patch) if patch else "")
    if rc == 0 and d.get("state") == "kept":
        return True, "kept %s (%s; patch at %s): spawn --after to continue there, or jarvis close %s --drop-worktree" % (
            tree, "%d changed file%s" % (n, "" if n == 1 else "s"), patch, run)
    why = d.get("error") or "jarvis-worktree.py finish failed"
    if how == "drop":
        return False, "worktree NOT dropped: %s%s" % (why, "; its changes are in %s" % patch if patch else "")
    return False, "worktree left at %s (%s): jarvis doctor --apply removes it once nothing runs there" % (tree, why)


# ---------------------------------------------------------------- the registry

def run_resolve(ctx, prefix):
    """A terminal id, maybe cut short as status prints it: the run whose id it is or starts, else
    the id unchanged (the host may know it); dies naming the runs when it starts several."""
    st = store(ctx)
    if not records.run_ok(prefix) or os.path.isfile(st.path(prefix)):
        return prefix
    m = [n for n in _files(st.dir) if n.startswith(prefix) and os.path.isfile(st.path(n))]
    if len(m) > 1:
        raise Die("%s starts %d runs: %s; give more of the id" % (prefix, len(m), " ".join(m)))
    return m[0] if m else prefix


def _awk_num(s):
    m = _NUM.match(s)
    return float(m.group(0)) if m else 0.0


def runs_of(ctx, brief, state=""):
    """The runs spawned from brief (in state, if given), oldest first. As runs_of's awk reads a
    record, its last brief:, state: and spawned: lines count, and an empty file isn't one."""
    st, found = store(ctx), []
    for n in _files(st.dir):
        try:
            lines = textio.read_lines(st.path(n))
        except OSError:
            continue
        if not lines:
            continue
        b = s = ""
        sp = 0.0
        for line in lines:
            if line.startswith("brief: "):
                b = line[7:]
            elif line.startswith("state: "):
                s = line[7:]
            elif line.startswith("spawned: "):
                sp = _awk_num(line[9:])
        if b == brief and (not state or s == state):
            found.append((sp, n))
    return [n for sp, n in sorted(found)]


def brief_terminal(path):
    """A brief's started: line's terminal, unless still a <placeholder>."""
    try:
        lines = textio.read_lines(path)
    except OSError:
        return ""
    for line in lines:
        m = _TERMINAL.match(line)
        if m:
            return "" if m.group(1).startswith("<") else m.group(1)
    return ""


def _head(path, n):
    out = []
    try:
        with open(path, "rb") as f:
            for raw in f:
                out.append(textio.decode(raw).rstrip("\n"))
                if len(out) >= n:
                    break
    except OSError:
        pass
    return out


def _sessions_naming(ctx, sid):
    """grep -lxF sid handoffs/.jarvis/sessions/*: the terminals whose prompt hook saw that session."""
    d = os.path.join(ctx.state, "sessions")
    out = []
    for n in _files(d):
        try:
            if sid in textio.read_lines(os.path.join(d, n)):
                out.append(n)
        except OSError:
            continue
    return out


def brief_of_session(ctx, sid):
    """The brief a session of this checkout worked from, if it was a worker: the spawn prompt
    opening its transcript, else (after /clear) the brief started in the terminal it was seen in.
    A worker in its own worktree has its transcript under the tree's project."""
    b = ""
    for path in [ctx.root] + procs.live_worktrees(ctx):
        f = os.path.join(ctx.claude_dir, "projects", re.sub(r"[^A-Za-z0-9]", "-", path), sid + ".jsonl")
        if os.path.isfile(f):
            break
    if os.path.isfile(f):
        for line in _head(f, 30):
            m = _SPAWN.search(line)
            if m:
                b = m.group(0).rsplit(" do the task in ", 1)[1]
                break
    if not b:
        t = _sessions_naming(ctx, sid)
        if t:
            pat = re.compile(r"^started:.*terminal:%s*%s" % (_SPACE, re.escape(t[0])), re.M)
            for n in _files(os.path.join(ctx.handoffs, "briefs")):
                if not n.endswith(".md"):
                    continue
                try:
                    if pat.search(textio.read_text(os.path.join(ctx.handoffs, "briefs", n))):
                        b = "%s/briefs/%s" % (H, n)
                        break
                except OSError:
                    continue
    return b if b and os.path.isfile(os.path.join(ctx.root, b)) else ""


def brief_runs(ctx, brief):
    """Every worker terminal of a brief that may still be open: its running runs, then, for briefs
    spawned before the registry, the started: terminal and the Running workers line, unless the
    registry says it has ended."""
    cand = list(runs_of(ctx, brief, "running"))
    cand.append(brief_terminal(os.path.join(ctx.root, brief)))
    for line in openmd.running_lines(ctx.open):
        if brief in line.split(" · "):
            m = re.match(r".*· term ([^ ]*) ·", line)
            if m:
                cand.append(m.group(1))
    out, seen, st = [], set(), store(ctx)
    for r in cand:
        if not r.split() or r in seen:  # awk 'NF && !seen[$0]++'
            continue
        seen.add(r)
        r = r.strip()
        if st.get(r, "state") in ("", "running"):
            out.append(r)
    return out


def run_by_start(ctx, brief, start):
    """The run of brief spawned last before a process that started at start."""
    t = procs.start_epoch(start)
    if t is None:
        return ""
    best, bs, st = "", -1, store(ctx)
    for r in runs_of(ctx, brief):
        s = st.get(r, "spawned")
        s = int(s) if _DIGITS.fullmatch(s) else 0
        if s <= t + 1 and s > bs:
            best, bs = r, s
    return best


def agent_procs(ctx, run):
    """The agent processes of a run, as (pid, start, session|run, status|role) rows. Headless: the
    helper's verified inventory. Claude: a session is the run's when the prompt hook saw it in the
    run's terminal, or, when no terminal's record names it, when its transcript opens with the
    spawn prompt for the run's brief (and, if the brief was spawned more than once, the run is the
    last one spawned before the process started). Never this command or anything above it, nor a
    process that started after the run ended."""
    anc = procs.ancestors()
    if hl_is(ctx, run):
        return [(pid, ps, run, role) for pid, ps, role in headless_procs(ctx, run)
                if pid and not (_DIGITS.fullmatch(pid) and int(pid) in anc)]
    st = store(ctx)
    brief, end = st.get(run, "brief"), st.get(run, "ended")
    n = len(runs_of(ctx, brief)) if brief else 0
    out = []
    for pid, ps, sid, status in procs.claude_here(ctx):
        if (_DIGITS.fullmatch(pid) and int(pid) in anc) or procs.after_end(ps, end):
            continue
        own = _sessions_naming(ctx, sid)
        if own:
            if run not in own:
                continue
        else:
            if not brief or brief_of_session(ctx, sid) != brief:
                continue
            if n > 1 and run_by_start(ctx, brief, ps) != run:
                continue
        out.append((pid, ps, sid, status))
    return out


def _term_listed(br, run):
    """Is the terminal in the host's list? Unknown (the host can't be asked) = not listed."""
    rc, out, err = br.host("list")
    return run in textio.split_lines(out)


def _first_line(err, strip_jarvis=False):
    for line in textio.split_lines(err):
        if strip_jarvis and line.startswith("jarvis: "):
            line = line[8:]
        if line.strip(" \t\n\r\f\v"):
            return line
    return ""


def stop_run(ctx, run, new_state, why, handoff="", br=None):
    """Close a run's terminal and make sure its agent went: note the run's agent processes first,
    close (its error kept), then wait up to JARVIS_STOP_GRACE s for the terminal to leave the
    host's list and each process to exit. One still there is stopped, TERM then KILL after 10 s
    (JARVIS_REAP=1), or named (0). Returns (ok, what happened as one fragment of the caller's line)."""
    st, cfg = store(ctx), ctx.config
    brief = st.get(run, "brief")
    if hl_is(ctx, run):  # the helper closes it: closing first, TERM, the grace, KILL with JARVIS_REAP=1, each PID verified
        # a merge keeps what the handoff declared under Processes left running; jarvis close cancels it all
        keep = headless_declared(ctx, run, handoff) if new_state == "merged" and handoff else []
        ok, err = headless_close(ctx, run, keep)
        if ok:
            out = "closed " + short(run)
            if keep:
                out += " · kept pid %s (declared under Processes left running)" % " ".join(k.split(":")[0] for k in keep)
            logs.audit(ctx.state, "close", run, brief, "run=" + run, "ok")
            _set(ctx, run, "state", new_state, "ended", now(), "reason", why, "outcome", out, "headless_phase", "closed")
            return True, out
        err = _first_line(err)
        out = "close FAILED for %s: %s" % (short(run), err or "the helper gave no reason")
        logs.audit(ctx.state, "close", run, brief, "run=" + run, "FAILED: " + (err or "no reason given"))
        _set(ctx, run, "headless_phase", "closing", "outcome", out)  # still running: a later close tries again
        return False, out
    br = br or bridge.Bridge(ctx)
    noted = agent_procs(ctx, run)
    rc, _, err = br.host("close", run)
    ok = rc == 0
    if ok:
        out = "closed " + short(run)
        logs.audit(ctx.state, "close", run, brief, "terminal=" + run, "ok")
    else:
        err = _first_line(err, strip_jarvis=True)
        out = "close FAILED for %s: %s" % (short(run), err or "the host gave no reason")
        logs.audit(ctx.state, "close", run, brief, "terminal=" + run, "FAILED: " + (err or "no reason given"))
    grace_s = cfg.raw("JARVIS_STOP_GRACE", "")
    grace = int(grace_s) if re.fullmatch(r"-?[0-9]+", grace_s) else 0
    if ok:
        i = 0
        while i < grace and (_term_listed(br, run) or procs.alive_of(noted)):
            time.sleep(1)
            i += 1
        if _term_listed(br, run):
            out += " · terminal %s still listed after %s s" % (short(run), grace_s)
    left = procs.alive_of(noted)
    if left and cfg.raw("JARVIS_REAP", "") == "1":
        for pid, what in procs.reap_left(ctx.state, left, run, brief):
            out += " · worker pid %s didn't exit on close: %s" % (pid, what)
    elif left:
        for r in left:
            out += " · worker pid %s didn't exit on close: still running (JARVIS_REAP=0; stop it: kill %s)" % (r[0], r[0])
            logs.audit(ctx.state, "list", run, brief, "pid=%s procstart=%s" % (r[0], procs.lstart_of(r[0])),
                       "left running (JARVIS_REAP=0)")
    _set(ctx, run, "state", new_state, "ended", now(), "reason", why, "outcome", out)
    if records.run_ok(run):
        try:
            os.unlink(os.path.join(ctx.state, "screen-" + run))  # the watcher's frozen-screen record; the run is over
        except OSError:
            pass
    return ok, out


# ---------------------------------------------------------------- commands

def need_host(ctx):
    if not ctx.host:
        raise Die("no host: run Jarvis in a Superset terminal, an Ultron session, a Rex tab or inside tmux, "
                  "or set JARVIS_HOST in %s/jarvis.conf" % H)


def cmd_close(ctx, args):
    """jarvis close <terminal> [--drop-worktree]: a worker given up on; a merged one is closed by merge. A run with
    its own worktree: a tree with no changes is removed, one with changes kept (archived) for spawn --after;
    --drop-worktree archives and removes it, on an already-closed run too."""
    drop = "--drop-worktree" in args
    rest = [a for a in args if a != "--drop-worktree"]
    run = rest[0] if rest else ""
    if not run or len(rest) > 1:
        raise Die("usage: jarvis close <terminal> [--drop-worktree]")
    run = run_resolve(ctx, run)
    st = store(ctx)
    tree_live = bool(st.get(run, "worktree_id")) and st.get(run, "worktree_state") in ("active", "kept")
    if drop:
        if not st.get(run, "worktree_id"):
            raise Die("%s has no worker worktree (nothing dropped)" % run)
        if not tree_live:
            print("%s's worktree is already removed" % short(run))
            return 0
        if st.get(run, "state") not in ("", "running"):   # closed already: nothing to stop
            ok, msg = wt_finish(ctx, run, "drop")
            print(msg)
            return 0 if ok else 1
    if not hl_is(ctx, run):
        need_host(ctx)
    if run == openmd.jarvis_terminal(ctx.open):
        raise Die("%s is Jarvis's own terminal" % run)
    # a headless id is closed only when this checkout's helper state is its: no record is made up for it
    if hl_id(run) and not hl_is(ctx, run):
        raise Die("%s: no headless run of this checkout (nothing closed)" % run)
    st = store(ctx)
    if hl_is(ctx, run) and not os.path.isfile(st.path(run)):
        try:
            cur = json.loads(textio.read_text(os.path.join(ctx.state, "headless", run, "current.json")))
        except (OSError, ValueError):
            cur = {}
        b = cur.get("brief") if isinstance(cur, dict) else None
        _set(ctx, run, "run", run, "brief", "" if b in (None, False) else _jq(b), "host", "headless", "state", "running")
    elif not os.path.isfile(st.path(run)):
        # a terminal from before the registry: its brief from Running workers or a started: line
        brief = ""
        for line in openmd.running_lines(ctx.open):
            if "· term %s ·" % run in line:
                m = re.search(r"%s/briefs/[^ ]*\.md" % H, line)
                if m:
                    brief = m.group(0)
                    break
        if not brief:
            for n in _files(os.path.join(ctx.handoffs, "briefs")):
                if n.endswith(".md") and brief_terminal(os.path.join(ctx.handoffs, "briefs", n)) == run:
                    brief = "%s/briefs/%s" % (H, n)
                    break
        _set(ctx, run, "run", run, "brief", brief, "host", ctx.host, "state", "running")
    ok, out = stop_run(ctx, run, "closed", "jarvis close")
    if not ok:
        print(out)
        return 1
    openmd.drop(ctx.open, "term %s " % run)
    out += " · dropped it from Running workers"
    if tree_live:
        ok, msg = wt_finish(ctx, run, "drop" if drop else "closed")
        out += " · " + msg
        if not ok and drop:
            print(out)
            return 1
    print(out)
    return 0


def cmd_run_set(ctx, args):
    """_run-set [--if <key> <value>] <run> <key> <value>…: merge --verify's record writes, under the
    record's lock; never creates a record. 2 = bad arguments, 3 = --if no longer holds, 4 = no record."""
    ck = cv = ""
    if args[:1] == ["--if"]:
        if len(args) < 3:
            sys.stderr.write("jarvis _run-set: usage: _run-set [--if <key> <value>] <run> <key> <value>...\n")
            return 2
        ck, cv, args = args[1], args[2], args[3:]
    run, kv = (args[0] if args else ""), args[1:]
    if not records.run_ok(run):
        return 4
    if len(kv) % 2:
        sys.stderr.write("jarvis _run-set: %s has no value (nothing written)\n" % kv[-1])
        return 2
    rc = store(ctx).update(run, list(zip(kv[0::2], kv[1::2])), need=True, if_key=ck, if_value=cv)
    if rc == records.OK and {"state", "spawned"} & set(kv[0::2]):
        run_telemetry(ctx, run)
    return rc


def _lines(rows):
    for r in rows:
        print(" ".join(r) if isinstance(r, (list, tuple)) else r)


def cmd_runs(ctx, args):
    """_core runs <op> …: the queries the bash modules still ask, one result per line (runs.sh's wrappers)."""
    op, a = (args[0] if args else ""), args[1:]
    arg = lambda i: a[i] if len(a) > i else ""  # noqa: E731
    if op == "resolve":
        print(run_resolve(ctx, arg(0)))
    elif op == "of":
        _lines(runs_of(ctx, arg(0), arg(1)))
    elif op == "brief-runs":
        _lines(brief_runs(ctx, arg(0)))
    elif op == "claude-here":
        _lines(procs.claude_here(ctx))
    elif op == "run-by-start":
        print(run_by_start(ctx, arg(0), arg(1)))
    elif op == "after-end":
        return 0 if procs.after_end(arg(0), arg(1)) else 1
    elif op == "agent-procs":
        _lines(agent_procs(ctx, arg(0)))
    elif op == "reap-left":  # <run> <brief> [lines]: the lines from stdin when not given
        lines = a[2] if len(a) > 2 else textio.decode(sys.stdin.buffer.read())
        _lines(procs.reap_left(ctx.state, lines, arg(0), arg(1)))
    elif op == "stop-run":  # <run> <merged|closed|…> <why> [handoff]
        ok, out = stop_run(ctx, arg(0), arg(1), arg(2), arg(3))
        print(out)
        return 0 if ok else 1
    else:
        raise Die("_core runs: no op %s (resolve, of, brief-runs, claude-here, run-by-start, after-end, agent-procs, "
                  "reap-left, stop-run)" % (op or "given"), 2)
    return 0
