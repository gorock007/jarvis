"""Worker budgets (lib/budget.sh on the core): what a run has used, the watcher's ask and pause,
spawn's respawn gate and `jarvis budget`, their files, messages and audit lines unchanged.

Each worker gets a budget: working minutes (the watcher's ticks in which its screen changed, so
time spent waiting for the user's answers costs nothing), and for a Claude worker its
transcripts' API-equivalent estimate (subagents included), its last turn's context and its
failed test runs; a brief gets JARVIS_BUDGET_ATTEMPTS runs. Past one, the watcher asks the
worker once for a partial handoff. Still working with no handoff JARVIS_BUDGET_GRACE_MIN later,
it presses Escape, which interrupts the turn (nothing is closed or signalled), and wakes Jarvis.
A brief whose run blew its budget, or that has used its attempts, needs `spawn --after
<handoff>`, or --force (logged). A brief's "budget: min=120 usd=25 ctx=350k tests=8 attempts=3"
header line overrides the defaults; `jarvis budget <run> usd=30` overrides those for one run and
re-arms its ask and pause.

A headless worker's working minutes are the seconds its CLI processes ran, summed over its
invocations by their supervisor (record_headless): thinking in silence counts, an exited turn
waiting for answers doesn't. Its pause is one SIGINT to the running CLI (jarvis-headless.py
interrupt), never TERM or KILL.

$STATE/budget/<run> holds what the watcher counted (key: value lines, as a run); <run>.json the
transcripts' byte offsets and running totals, kept by cc_usage_audit.py --budget (run as a
command, never imported), so each read takes only what was appended. `_core budget-op` serves
the bash callers that remain (lib/budget.sh's wrappers)."""
import json
import os
import re
import subprocess
import sys
import time

from jarvis_core import Die, bridge, caps, cksum, handoff, logs, records, runs, textio

H = "handoffs"
STATE = H + "/.jarvis"  # as messages name it
KEYS = ("min", "usd", "ctx", "tests")
_USD = re.compile(r"[0-9]+(\.[0-9]+)?")
_DIGITS = re.compile(r"[0-9]+")
_INT = re.compile(r"-?[0-9]+")
_BUDGET_LINE = re.compile(r"^budget:[ \t\n\v\f\r]*")
_PROJ = re.compile(r"[^A-Za-z0-9]")


def _now():
    return int(time.time())


def bud(ctx):
    return records.RecordStore(ctx.state, "budget")


def _num(s, default=0):
    """A record's counter: its digits, else default (bash's case "" | *[!0-9]*)."""
    return int(s) if _DIGITS.fullmatch(s or "") else default


def _watch_sec(ctx):
    v = ctx.config.raw("JARVIS_WATCH_SEC", "")
    try:
        sec = float(v)
    except ValueError:
        sec = -1.0
    if not sec >= 0:
        raise Die("JARVIS_WATCH_SEC=%s: give a number of seconds" % v)
    return sec


def _jq(v):
    """A JSON value as jq's tostring gives it: "" for null."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


# ---------------------------------------------------------------- limits

def parse_kv(kv):
    """budget_kv: "key=value" → (key, value), ctx's trailing k/K made 000; None for anything else."""
    if "=" not in kv:
        return None
    k, v = kv.split("=", 1)
    if (k + v).startswith("ctx") and (k + v)[-1:] in ("k", "K"):
        v = v[:-1] + "000"
    if k == "usd":
        return (k, v) if _USD.fullmatch(v) else None
    if k in ("min", "ctx", "tests", "attempts"):
        return (k, v) if _DIGITS.fullmatch(v) else None
    return None


def setting(cfg, key):
    """A JARVIS_BUDGET_* setting, read as a brief's key=value is: "" for no limit (unlimited, off or
    empty, as the caps take them), None when it can't be read."""
    v = cfg.raw("JARVIS_BUDGET_" + key.upper(), "").strip()
    if v.lower() in ("unlimited", "off", ""):
        return ""
    p = parse_kv("%s=%s" % (key, v))
    return p[1] if p else None


def check_settings(cfg):
    """Die for a budget setting that can't be read: limits() takes it as no limit, so a typo never stops a worker."""
    for k in KEYS + ("attempts",):
        if setting(cfg, k) is None:
            raise Die("JARVIS_BUDGET_%s=%s: give a %snumber%s or unlimited"
                      % (k.upper(), cfg.raw("JARVIS_BUDGET_" + k.upper(), ""), "" if k == "usd" else "whole ",
                         " (600k works too)" if k == "ctx" else ""))


def _brief_budget(ctx, brief):
    """The brief header's first budget: line (before the first "## "), unless a <placeholder>."""
    if not brief:
        return ""
    try:
        lines = textio.read_lines(os.path.join(ctx.root, brief))
    except OSError:
        return ""
    for line in lines:
        if line.startswith("## "):
            return ""
        if line.startswith("budget:"):
            v = _BUDGET_LINE.sub("", line, count=1)
            return "" if v.startswith("<") else v
    return ""


def limits(ctx, brief, run=""):
    """budget_limits: {min, usd, ctx, tests, attempts}: the settings, the brief's budget: line, the run's own; "" = none."""
    lims = {k: setting(ctx.config, k) or "" for k in KEYS + ("attempts",)}
    over = _brief_budget(ctx, brief) + " " + (runs.store(ctx).get(run, "limits") if run else "")
    for kv in textio.words(over):
        p = parse_kv(kv)
        if p:
            lims[p[0]] = p[1]
    return lims


# ---------------------------------------------------------------- transcripts

def find_session(ctx, run):
    """budget_find: the run's session when the prompt hook recorded none, from Claude Code's session records."""
    rs = runs.store(ctx)
    sp, brief = rs.get(run, "spawned"), rs.get(run, "brief")
    if not _DIGITS.fullmatch(sp):
        return ""
    t = (int(sp) - 5) * 1000
    found = []
    for d in (os.path.join(ctx.claude_dir, "sessions"), os.path.join(caps.home(), ".claude", "sessions")):
        for n in runs._files(d):
            if not n.endswith(".json"):
                continue
            try:
                rec = json.loads(textio.read_text(os.path.join(d, n)))
            except (OSError, ValueError):
                continue
            if not isinstance(rec, dict) or rec.get("sessionId") is None:
                continue
            st = rec.get("startedAt")
            st = st if isinstance(st, (int, float)) and not isinstance(st, bool) else 0
            if st >= t:
                found.append((st, _jq(rec["sessionId"]), _jq(rec.get("cwd")) if rec.get("cwd") is not None else ""))
    for _, sid, cwd in sorted(found, key=lambda x: x[0]):
        if not cwd or caps.proj_of(ctx, cwd) != ctx.rootp:
            continue
        if runs.brief_of_session(ctx, sid) == brief:
            return sid
    return ""


def transcript_files(ctx, run):
    """budget_files: the run's transcripts, each session's subagents' included."""
    try:
        sids = textio.words(textio.read_text(os.path.join(ctx.state, "sessions", run)))
    except OSError:
        sids = []
    if not sids:
        sids = textio.words(bud(ctx).get(run, "sid"))
    if not sids:
        sid = find_session(ctx, run)
        if sid:
            bud(ctx).update(run, [("sid", sid)])
            sids = textio.words(sid)
    proj = _PROJ.sub("-", ctx.root)
    dirs = [os.path.join(base, "projects", proj) for base in (ctx.claude_dir, os.path.join(caps.home(), ".claude"))]
    out = []
    for sid in sids:
        for d in dirs:
            f = os.path.join(d, sid + ".jsonl")
            if not os.path.isfile(f):
                continue
            out.append(f)
            sub = os.path.join(d, sid, "subagents")
            out.extend(os.path.join(sub, n) for n in runs._files(sub)
                       if n.endswith(".jsonl") and os.path.isfile(os.path.join(sub, n)))
            break
    return out


def audit_py(ctx):
    """cc_usage_audit.py beside the bin/jarvis that runs (lib/'s parent), else this checkout's copy."""
    p = os.path.join(os.path.dirname(ctx.lib.rstrip("/")), "cc_usage_audit.py")
    return p if os.path.isfile(p) else os.path.join(ctx.root, H, "bin", "cc_usage_audit.py")


def measure(ctx, run, force_now=False):
    """budget_measure: read a Claude run's transcripts now, else at most every JARVIS_BUDGET_SEC."""
    if runs.store(ctx).get(run, "agent") != "claude":
        return
    b = bud(ctx)
    last = _num(b.get(run, "measured"))
    if not force_now and _now() - last < ctx.config.int("JARVIS_BUDGET_SEC"):
        return
    files = transcript_files(ctx, run)
    if not files:
        b.update(run, [("measured", str(_now()))])
        return
    os.makedirs(b.dir, exist_ok=True)
    try:
        p = subprocess.run([sys.executable, "-I", "-B", audit_py(ctx), "--budget", os.path.join(b.dir, run + ".json")] + files,
                           cwd=ctx.root, env=bridge.bridge_env(os.environ), stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return
    if p.returncode != 0:
        return
    w = textio.words(textio.decode(p.stdout))
    if len(w) == 3:
        b.update(run, [("measured", str(_now())), ("usd", w[0]), ("ctx", w[1]), ("tests", w[2])])


# ---------------------------------------------------------------- working time

def record_screen(ctx, run, checksum):
    """budget_screen: a tick in which the screen changed is working time, at most two ticks' worth
    (a watcher that was stopped didn't see it working)."""
    b = bud(ctx)
    t = _now()
    seen = b.get(run, "seen")
    work = _num(b.get(run, "work"))
    if b.get(run, "screen") != checksum:
        if _DIGITS.fullmatch(seen):
            cap = 2 * _watch_sec(ctx)
            gap = t - int(seen)
            work += int(gap if gap < cap else cap)
        b.update(run, [("screen", checksum), ("seen", str(t)), ("work", str(work)), ("changed", str(t))])
    else:
        b.update(run, [("seen", str(t))])


def _describe(ctx, run):
    rc, d = runs.hl(ctx, "describe", "--run=" + run)
    return d if rc == 0 else False


def headless_clock(ctx, run, desc=None):
    """headless_budget_clock: whole seconds the run's CLIs have run, over every invocation; None unknown."""
    if desc is None:
        desc = _describe(ctx, run)
        if desc is False:
            return None
    t = _jq(desc.get("active_sec_total")) if isinstance(desc, dict) else ""
    t = t.split(".", 1)[0]
    return int(t) if _INT.fullmatch(t) else None


def record_headless(ctx, run, desc=None):
    """budget_headless: the helper's active_sec_total only grows while a CLI runs and is the same
    however often it's read; the last value counted is kept (hl_sec), so only what's new is added."""
    tot = headless_clock(ctx, run, desc)
    if tot is None:
        return
    b = bud(ctx)
    last, work = _num(b.get(run, "hl_sec")), _num(b.get(run, "work"))
    if tot <= last:
        return
    b.update(run, [("work", str(work + tot - last)), ("hl_sec", str(tot)), ("changed", str(_now()))])


# ---------------------------------------------------------------- use against limits

def usage(ctx, run):
    """budget_use: ({min, usd, ctx, tests}, its limits); usd/ctx/tests "" until a transcript is read (Claude only)."""
    rs = runs.store(ctx)
    lims = limits(ctx, rs.get(run, "brief"), run)
    use = {"min": str(_num(bud(ctx).get(run, "work")) // 60), "usd": "", "ctx": "", "tests": ""}
    if rs.get(run, "agent") == "claude":
        b = bud(ctx)
        for k in ("usd", "ctx", "tests"):
            use[k] = b.get(run, k)
    return use, lims


def hit(key, use, lims):
    """budget_hit: reached? (awk's u + 0 >= l + 0, never for an unread value or without a limit)"""
    u, lim = use.get(key, ""), lims.get(key, "")
    return u != "" and lim != "" and runs._awk_num(u) >= runs._awk_num(lim)


def fmt(key, use, lims):
    """budget_fmt: "<used>/<limit>" as shown."""
    u, lim = use.get(key, "") or "0", lims.get(key, "")
    if key == "min":
        u, lim = u + "m", lim and lim + "m"
    elif key == "usd":
        u, lim = "$%.1f" % runs._awk_num(u), lim and "$" + lim
    elif key == "ctx":
        u, lim = ("%dk" % int(runs._awk_num(x) / 1000 + 0.5) if x else x for x in (u, lim))
    return "%s/%s" % (u, lim or "unlimited")


def reached(use, lims):
    """budget_reached: "<which>: <used>/<limit>" for the first budget reached, else None."""
    for k in KEYS:
        if hit(k, use, lims):
            return "%s: %s" % (k, fmt(k, use, lims))
    return None


def _hm(epoch):
    return time.strftime("%H:%M", time.localtime(int(epoch))) if _DIGITS.fullmatch(epoch) else ""


def format_line(ctx, run):
    """budget_line: "42m/90m working (1h50m since spawn) · $6.1/$15 · ctx 180k/600k · tests 1/6" """
    rs = runs.store(ctx)
    hl = runs.hl_is(ctx, run)
    if hl:
        record_headless(ctx, run)
    measure(ctx, run, True)
    use, lims = usage(ctx, run)
    sp = rs.get(run, "spawned")
    sp = int(sp) if _DIGITS.fullmatch(sp) else _now()
    s = "%s working (%s since spawn)" % (fmt("min", use, lims), caps.dur(_now() - sp))
    if hit("min", use, lims):
        s += " (over)"
    if rs.get(run, "agent") == "claude":
        if use["usd"]:
            for k, label in (("usd", ""), ("ctx", "ctx "), ("tests", "tests ")):
                x = label + fmt(k, use, lims)
                if hit(k, use, lims):
                    x += " (over)"
                s += " · " + x
        elif hl:
            s += " · USD/context/tests unknown: no transcript of its session found (telemetry warning)"
        else:
            s += " · no transcript found yet"
    elif hl:
        s += " · USD/context/test budgets unavailable for this CLI"
    for key, what in (("budget_asked", "asked for a partial handoff"), ("paused", "paused"), ("pause_failed", "pause FAILED")):
        x = rs.get(run, key)
        if x:
            s += " · %s %s" % (what, _hm(x))
    return s


# ---------------------------------------------------------------- handoffs

def _brief_rx(brief):
    """grep's "^brief:[^A-Za-z0-9_]*<brief>" (it may be `quoted`): the brief as a basic regex (its dots match any character)."""
    return re.compile("^brief:[^A-Za-z0-9_\n]*" + re.escape(brief).replace("\\.", "."), re.M)


def _handoffs_for(ctx, brief):
    """grep -l over handoffs/*.md then handoffs/merged/*.md, in glob order, as "handoffs/…" paths."""
    rx, out = _brief_rx(brief), []
    for sub in (H, H + "/merged"):
        d = os.path.join(ctx.root, sub)
        for n in runs._files(d):
            f = os.path.join(d, n)
            if not n.endswith(".md") or not os.path.isfile(f):
                continue
            try:
                if rx.search(textio.read_text(f)):
                    out.append(sub + "/" + n)
            except OSError:
                continue
    return out


def _mtime(path):
    try:
        return int(os.stat(path).st_mtime)
    except OSError:
        return 0


def budget_handoff(ctx, brief, epoch, allow_blocked=True):
    """A handoff for the brief written since epoch (blocked ones skipped unless allowed), else ""."""
    for ho in _handoffs_for(ctx, brief):
        f = os.path.join(ctx.root, ho)
        if _mtime(f) < epoch:
            continue
        if not allow_blocked and handoff.field("status", f) == "blocked":
            continue
        return ho
    return ""


def handoff_of(ctx, brief):
    """lib/leftovers.sh's handoff_of: the latest handoff written for a brief: one still to merge, else the last merged."""
    hs = _handoffs_for(ctx, brief)
    hs = [h for h in hs if not h.startswith(H + "/merged/")] or hs
    return hs[-1] if hs else ""


# ---------------------------------------------------------------- the watcher's tick

def _ask(ctx, run, t, over):
    runs._set(ctx, run, "budget", "%s %s %d" % (over.split(":", 1)[0], over.split(": ", 1)[-1], t), "budget_asked", str(t))


def budget_tick(ctx, br, run, screen):
    """Each tick, per running worker (screen = the bottom of its screen, None for none): counts
    working time, then asks once, then pauses once. Returns its events for Jarvis, " worker …;" each."""
    rs = runs.store(ctx)
    if not records.run_ok(run) or not os.path.isfile(rs.path(run)) or rs.get(run, "state") != "running":
        return ""
    if runs.hl_is(ctx, run):
        return budget_tick_headless(ctx, run)
    screen = (screen or "").rstrip("\n")  # as bash's $(…) held it
    if screen:
        record_screen(ctx, run, str(cksum.crc(screen)))
    t, brief = _now(), rs.get(run, "brief")
    sp = _num(rs.get(run, "spawned"))
    asked = rs.get(run, "budget_asked")
    who = runs.short(run)
    if not asked:
        # one that has handed off (done or partial) since it was spawned is finished
        if budget_handoff(ctx, brief, sp, False):
            return ""
        measure(ctx, run)
        over = reached(*usage(ctx, run))
        if not over:
            return ""
        _ask(ctx, run, t, over)
        kind = over.split(":", 1)[0]
        msg = ("[jarvis] Budget reached (%s). Stop the current approach now. Write your handoff with status: partial — "
               "what's done, what's left, what you tried that failed and why — then stop." % over)
        if br.host("send", run, msg)[0] == 0:
            return " worker %s hit its %s budget — asked for a partial handoff;" % (who, kind)
        return " worker %s hit its %s budget, and the ask couldn't be typed into its terminal — read it;" % (who, kind)
    if rs.get(run, "paused") + rs.get(run, "pause_failed"):
        return ""
    if t - _num(asked) < ctx.config.int("JARVIS_BUDGET_GRACE_MIN") * 60:
        return ""
    if budget_handoff(ctx, brief, _num(asked)):
        return ""
    # still working: its screen changed within the last two ticks
    if t - _num(bud(ctx).get(run, "changed")) > 2 * _watch_sec(ctx):
        return ""
    if br.host("send", run, "--keys", "esc")[0] == 0:
        runs._set(ctx, run, "paused", str(t))
        return " worker %s paused over budget, no handoff — read its terminal;" % who
    runs._set(ctx, run, "pause_failed", str(t))
    return " worker %s is over budget with no handoff, and its terminal took no Escape — read it;" % who


def _alive(desc):
    cli = desc.get("cli") if isinstance(desc, dict) else None
    return isinstance(cli, dict) and _jq(cli.get("alive")) == "true"


def _remaining(d):
    """jq's [.remaining[]?.pid | tostring] | join(", "); "" where jq would fail."""
    r = d.get("remaining") if isinstance(d, dict) else None
    items = r if isinstance(r, list) else list(r.values()) if isinstance(r, dict) else []
    if any(not isinstance(i, dict) for i in items):
        return ""
    return ", ".join(_jq(i.get("pid")) if i.get("pid") is not None else "null" for i in items)


def budget_tick_headless(ctx, run):
    """budget_tick for a headless run: active time from its supervisor's clock. The ask goes out as a
    send, which a running turn refuses, and an exited one, now over budget, refuses too: no paid turn
    is started for it. After the grace, a CLI still running with no handoff gets one verified SIGINT;
    paused only once it and its tool processes are seen gone, else pause_failed, naming what's left."""
    d = _describe(ctx, run)
    if d is False:
        return ""
    record_headless(ctx, run, d)
    rs = runs.store(ctx)
    t, brief = _now(), rs.get(run, "brief")
    sp = _num(rs.get(run, "spawned"))
    asked = rs.get(run, "budget_asked")
    who = runs.short(run)
    if not asked:
        if budget_handoff(ctx, brief, sp, False):
            return ""
        measure(ctx, run)
        over = reached(*usage(ctx, run))
        if not over:
            return ""
        _ask(ctx, run, t, over)
        kind = over.split(":", 1)[0]
        if _alive(d if d is not None else _describe(ctx, run) or None):
            return (" worker %s hit its %s budget mid-turn; the ask for a partial handoff couldn't be delivered (headless: a "
                    "running turn takes no message) — it is interrupted after %s min without a handoff;"
                    % (who, kind, ctx.config.raw("JARVIS_BUDGET_GRACE_MIN", "")))
        return " worker %s hit its %s budget with its turn over; no new turn is started for the ask — read its log;" % (who, kind)
    if rs.get(run, "paused") + rs.get(run, "pause_failed"):
        return ""
    if t - _num(asked) < ctx.config.int("JARVIS_BUDGET_GRACE_MIN") * 60:
        return ""
    if budget_handoff(ctx, brief, _num(asked)):
        return ""
    if not _alive(d if d is not None else _describe(ctx, run) or None):
        return ""
    rc, out = runs.hl(ctx, "interrupt", "--run=" + run)
    if rc == 0:
        runs._set(ctx, run, "paused", str(t))
        return " worker %s paused over budget (its turn interrupted), no handoff — read its log;" % who
    if rc == 5:  # its turn ended meanwhile
        return ""
    runs._set(ctx, run, "pause_failed", str(t))
    return " worker %s is over budget with no handoff, and the interrupt left pid %s running — read it;" % (who, _remaining(out))


# ---------------------------------------------------------------- spawn's gate and jarvis budget

def budget_gate(ctx, brief, after="", force=False):
    """spawn: a brief whose run blew its budget, or that has used its attempts, is respawned only
    --after a handoff for it written since its latest run started, or with --force (logged)."""
    check_settings(ctx.config)
    rs = runs.store(ctx)
    rl = runs.runs_of(ctx, brief)
    blown, last = [], 0
    for r in rl:
        b = rs.get(r, "budget")
        if b:
            w = b.split()
            blown.append("%s (%s %s)" % (r, w[0] if w else "", w[1] if len(w) > 1 else ""))
        sp = rs.get(r, "spawned")
        if _DIGITS.fullmatch(sp) and int(sp) > last:
            last = int(sp)
    att = limits(ctx, brief)["attempts"]
    if blown:
        why = "a run of it reached its budget: " + ", ".join(blown)
    elif _INT.fullmatch(att) and len(rl) >= int(att):
        why = "it has used its %s attempts (%s)" % (att, ", ".join(rl))
    else:
        return
    if after:
        f = os.path.join(ctx.root, after)
        ab = handoff.field("brief", f)
        if (ab[2:] if ab.startswith("./") else ab) != (brief[2:] if brief.startswith("./") else brief):
            raise Die("%s can't be respawned yet: %s. --after %s isn't a handoff for it (its brief: is '%s')" % (brief, why, after, ab))
        if _mtime(f) < last:
            raise Die("%s can't be respawned yet: %s. --after %s was written before its latest run started: ask that worker "
                      "for its handoff, or --force" % (brief, why, after))
        return
    if force:
        logs.audit(ctx.state, "budget-force", "-", brief,
                   "runs=%d attempts=%s budget=%s" % (len(rl), att, "reached" if blown else "-"), "passed")
        sys.stdout.flush()
        sys.stderr.write("jarvis: --force: past the respawn gate (%s); logged in %s/audit.log\n" % (why, STATE))
        sys.stderr.flush()
        return
    ho = handoff_of(ctx, brief)
    raise Die("%s can't be respawned yet: %s. Read its partial handoff%s, sharpen or split the brief, then respawn with "
              "--after <that handoff>. --force passes this (logged)." % (brief, why, " (%s)" % ho if ho else ""))


def _need_run(ctx, r):
    if not records.run_ok(r) or not os.path.isfile(runs.store(ctx).path(r)):
        raise Die("no run %s in %s/runs" % (r, STATE))


def cmd_budget(ctx, args):
    """jarvis budget <run> [min=N] [usd=N] [ctx=N[k]] [tests=N]"""
    if not args or not args[0]:
        raise Die("usage: jarvis budget <terminal> [min=N] [usd=N] [ctx=N[k]] [tests=N]")
    r = runs.run_resolve(ctx, args[0])
    _need_run(ctx, r)
    if len(args) == 1:
        print(format_line(ctx, r))
        return 0
    new = []
    for kv in args[1:]:
        p = parse_kv(kv)
        if not p or p[0] == "attempts":
            raise Die("%s: give min=, usd=, ctx= or tests= a number (attempts is per brief: its budget: line)" % kv)
        new.append("%s=%s" % p)
    rs = runs.store(ctx)
    # the new values replace the run's earlier ones, key by key
    old = [kv for kv in textio.words(rs.get(r, "limits")) if not any(s.startswith(kv.split("=", 1)[0] + "=") for s in new)]
    lim = " ".join(old + new)
    b = rs.get(r, "budget")
    if b:
        runs._set(ctx, r, "budget_was", b)
    runs._set(ctx, r, "limits", lim, "budget", "", "budget_asked", "", "paused", "", "pause_failed", "")
    logs.audit(ctx.state, "budget-raise", r, rs.get(r, "brief"), "limits=" + lim.replace(" ", ","), "set")
    print("run %s: limits %s; its ask and pause are re-armed" % (runs.short(r), lim))
    print(format_line(ctx, r))
    return 0


def cmd_budget_op(ctx, args):
    """_core budget-op <op> …: what lib/budget.sh's wrappers ask.
    line <run> | gate <brief> [after] [force 0|1] | check <run> (0 and "<which>: <used>/<limit>" when reached, else 1)"""
    op, a = (args[0] if args else ""), args[1:]
    arg = lambda i: a[i] if len(a) > i else ""  # noqa: E731
    if op == "line":
        print(format_line(ctx, arg(0)))
    elif op == "gate":
        budget_gate(ctx, arg(0), arg(1), arg(2) == "1")
    elif op == "check":
        over = reached(*usage(ctx, arg(0)))
        if not over:
            return 1
        print(over)
    else:
        raise Die("_core budget-op: no op %s (line, gate, check)" % (op or "given"), 2)
    return 0
