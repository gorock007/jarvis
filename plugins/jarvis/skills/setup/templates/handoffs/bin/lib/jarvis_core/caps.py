"""The machine-wide Claude caps, as lib/caps.sh counted them: every Claude session on this
machine, Jarvis's or not, from Claude Code's session records (sessions/<pid>.json under
CLAUDE_DIR, and ~/.claude's when they differ), each verified against one ps as claude_here
does, so a dead PID or one reused since never counts. Hooks and other print runs
(entrypoint sdk-*) don't count; a headless worker's Claude CLI does, from the headless
host's cap index ($JHOME/headless-active/), while its PID and start time match. Read only:
nothing here signals a session. The only files it removes are a dead index entry and an
expired pending spawn, as caps.sh did. `jarvis sessions`, `_claim` (spawn's cap check,
under the spawn lease) and `_core caps counts` (the globals lib/core.sh's cap_counts sets)."""
import json
import math
import os
import re
import shlex
import subprocess
import sys
import time

from jarvis_core import Die, bridge, context, fsutil, logs, openmd, procs, records, runs, textio

H = "handoffs"
STATE = H + "/.jarvis"  # as messages name it
LEADS = context.LEADS
_DIGITS = re.compile(r"[0-9]+")
_MODEL = re.compile(r"[a-z0-9._:-]+(\[[a-z0-9._:-]*\])?")
_PROJ = re.compile(r"[^A-Za-z0-9]")
_CLAUDE_M = re.compile(r".*· claude/([^ ]*)")  # sed's greedy s/.*· claude\/\([^ ]*\).*/\1/
UNLIMITED = "unlimited"  # CAP_G, CAP_P or CAP_O with no cap set
FIELDS = ("CAP_BAND", "CAP_G", "CAP_P", "CAP_O", "N_ALL", "N_HERE", "N_OPUS", "N_OPEN", "CAP_LINES", "CAP_IDLE", "CAP_JARVIS")


def now():
    return int(time.time())


def home():
    return os.environ.get("HOME", "")


# ---------------------------------------------------------------- small helpers (caps.sh, fable.sh, lead.sh)

def proj_root(path):
    """The nearest directory above path (or it) with a .git, else path; / itself is never one."""
    d = path
    while d and d != "/":
        if os.path.exists(d + "/.git"):
            return d
        d = d.rsplit("/", 1)[0] if "/" in d else ""  # bash's ${d%/*} never ends on a bare name: stop
    return path


def proj_of(ctx, cwd):
    """`cd "$cwd" && proj_root "$(pwd -P)"`, else cwd: a relative cwd is the checkout's, as bash ran there."""
    if not cwd:
        return cwd  # bash 5's cd "" fails (3.2's stayed put)
    p = cwd if cwd.startswith("/") else os.path.join(ctx.root, cwd)
    if not (os.path.isdir(p) and os.access(p, os.X_OK)):
        return cwd
    return proj_root(os.path.realpath(p))


def heavy(canon):
    """Counts toward the Opus cap."""
    return canon in ("opus", "fable", "unknown")


def model_canon(agent, model):
    """lib/fable.sh's model_canon: fable | opus | sonnet | haiku, other for another agent, None when it can't tell."""
    m = (model or "").lower()
    if "fable" in m.split("[", 1)[0]:
        return "fable"
    if agent != "claude":
        return "other"
    if not any(_MODEL.fullmatch(x) for x in m.split("\n")):  # grep -E: any one line of it
        return None
    if "fable" in m:
        return "fable"
    m = m.split("[", 1)[0]
    for c in ("opus", "sonnet", "haiku"):
        if m == c or m.startswith("claude-%s-" % c):
            return c
    return None  # best, default, opusplan, empty, unknown: any of them might resolve to Fable


def canon_or_unknown(model):
    return model_canon("claude", model) or "unknown"


def lead_agent(ctx):
    """The agent running Jarvis now. A managed lead's lead-owner.json rules when it has an
    owner: the active one; while a handover starts, its target (that CLI is starting);
    "none" after a failed one (no lead runs). Otherwise, an unreadable state file included,
    jarvis.conf's JARVIS_LEAD_AGENT (claude for unset, empty or unknown)."""
    eff = context.effective_lead(ctx)
    if eff["source"] == "runtime":
        return eff["agent"]
    if eff["source"] == "unavailable":
        return (eff.get("target") or "none") if eff["phase"] == "starting" else "none"
    return eff["primary"][0]


def lead_model(ctx):
    """The model running Jarvis now (as lead_agent): the owner's, the starting target's, else
    JARVIS_LEAD_MODEL ("" for the agent's default)."""
    eff = context.effective_lead(ctx)
    if eff["source"] == "runtime":
        return eff["model"]
    if eff["source"] == "unavailable":
        return ""
    return eff["primary"][1]


def lead_is_claude(ctx):
    return lead_agent(ctx) == "claude"


def lead_n(ctx):
    return 1 if lead_is_claude(ctx) else 0


def claude_sessions(ctx):
    """Jarvis (on Claude) plus every running Claude worker in OPEN.md."""
    return sum(1 for line in openmd.running_lines(ctx.open) if "· claude/" in line) + lead_n(ctx)


def lead_who(ctx):
    if lead_is_claude(ctx):
        return "Jarvis + %d running Claude worker(s)" % (claude_sessions(ctx) - 1)
    if lead_agent(ctx) == "none":
        return "%d running Claude worker(s) (no Jarvis runs: its handover failed)" % claude_sessions(ctx)
    return "%d running Claude worker(s) (Jarvis runs on %s)" % (claude_sessions(ctx), lead_agent(ctx))


def tilde(path):
    h = home()
    return "~/" + path[len(h) + 1:] if path.startswith(h + "/") else path


def dur(seconds):
    """2d03h, 5h10m, 7m"""
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        s = 0
    s = max(s, 0)
    if s >= 86400:
        return "%dd%02dh" % (s // 86400, s % 86400 // 3600)
    if s >= 3600:
        return "%dh%02dm" % (s // 3600, s % 3600 // 60)
    return "%dm" % (s // 60)


def _read_lines(path):
    try:
        return textio.read_lines(path)
    except OSError:
        return []


def rec_get(path, key):
    """fable.sh's rec_get: the first "key: " line's value, "" without one."""
    v = records.value_of(_read_lines(path), key)
    return "" if v is None else v


def _text(v):
    """A JSON value as jq -r prints it; null and false (jq's //) as ""."""
    return procs._text(v)


def _json_file(path):
    try:
        return json.loads(textio.read_text(path))
    except (OSError, ValueError):
        return None


def _session_id(path):
    """jq -r '.session_id // empty' of a session.json, as words."""
    d = _json_file(path)
    return textio.words(_text(d.get("session_id"))) if isinstance(d, dict) else []


def _files(d):
    return runs._files(d)


def _running(path):
    return "state: running" in _read_lines(path)


# ---------------------------------------------------------------- transcripts

def _tail(path, n):
    """tail -n n of a file, one decoded line at a time. The start is found by counting newlines
    back from the end, 64 KB at a time and keeping none of it, then the lines are read forward: a
    transcript's lines can be megabytes each (an image), and only one is held at once."""
    with open(path, "rb") as f:
        pos = end = f.seek(0, os.SEEK_END)
        start = left = 0
        if end:
            f.seek(end - 1)
            left = n + (f.read(1) == b"\n")  # the last line's own newline starts no line
        while pos > 0 and left:
            step = min(65536, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step)
            cut = len(buf)
            while left and cut >= 0:
                cut = buf.rfind(b"\n", 0, cut)
                if cut >= 0:
                    left -= 1
                    start = pos + cut + 1
        f.seek(0 if left else start)
        while f.tell() < end:
            line = f.readline(end - f.tell())  # what was there when it was measured: a live session appends
            if not line:
                return
            yield textio.decode(line[:-1] if line.endswith(b"\n") else line)


def sess_model(ctx, cwd, sid):
    """The last assistant model in the session's transcript (its last 200 lines), "" when there's none.
    As jq did: a line that doesn't parse ends the reading, one that isn't shaped right is skipped."""
    p = _PROJ.sub("-", cwd)
    for t in (os.path.join(ctx.claude_dir, "projects", p, sid + ".jsonl"),
              os.path.join(home(), ".claude", "projects", p, sid + ".jsonl")):
        if not os.path.isfile(t):
            continue
        m = ""
        try:
            for line in _tail(t, 200):
                if '"type":"assistant"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    break
                msg = d.get("message") if isinstance(d, dict) else None
                if not isinstance(msg, dict):
                    continue
                v = _text(msg.get("model"))
                if v and v != "<synthetic>":
                    m = v.split("\n")[-1]
        except OSError:
            return ""
        return m
    return ""


# ---------------------------------------------------------------- sessions that count

def _session_records(ctx):
    """[pid, session, cwd, procStart, status, updated ms, started ms] per record, sdk-* left out."""
    dirs = []
    for d in (os.path.join(ctx.claude_dir, "sessions"), os.path.join(home(), ".claude", "sessions")):
        if os.path.isdir(d) and os.path.realpath(d) not in dirs:
            dirs.append(os.path.realpath(d))
    out = []
    for d in dirs:
        for n in sorted(n for n in os.listdir(d) if n.endswith(".json") and not n.startswith(".")):
            rec = _json_file(os.path.join(d, n))
            if not isinstance(rec, dict) or rec.get("pid") is None or rec.get("sessionId") is None:
                continue
            if _text(rec.get("entrypoint")).startswith("sdk-"):
                continue
            pid = rec["pid"] if isinstance(rec["pid"], str) else json.dumps(rec["pid"])  # jq's tostring
            out.append((pid, _text(rec["sessionId"]), _text(rec.get("cwd")), _text(rec.get("procStart")),
                        _text(rec.get("status")), _ms(rec, "updatedAt", "statusUpdatedAt"), _ms(rec, "startedAt")))
    return out


def _ms(rec, *keys):
    """[.k…, 0] | map(numbers) | max | floor"""
    v = [rec.get(k) for k in keys]
    v = [x for x in v if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)]
    return int(math.floor(max(v + [0])))


def _jar(ctx):
    """(Jarvis's and its running workers' session ids, {worker session: its registry model})."""
    jar, regm = set(), {}
    if lead_is_claude(ctx):
        t = openmd.jarvis_terminal(ctx.open)
        if t:
            jar.update(_read_lines(os.path.join(ctx.state, "sessions", t)))
        jar.update(_session_id(os.path.join(ctx.state, "session.json")))
    st = runs.store(ctx)
    for r in _files(st.dir):
        f = st.path(r)
        if not (os.path.isfile(f) and _running(f)):
            continue
        m = (textio.words(st.get(r, "model")) or [""])[0]
        for sid in textio.words("\n".join(_read_lines(os.path.join(ctx.state, "sessions", r)))):
            jar.add(sid)
            regm.setdefault(sid, m)
    jar.discard("")
    return jar, regm


def headless_cap_entries(ctx):
    """The headless host's index of live Claude invocations, any checkout's:
    (cli pid, session, root, model, "busy", started ms, now ms, "hl:<run>:<invocation>").
    An entry whose CLI has gone, or whose PID was reused, is dropped from the index."""
    d = os.path.join(ctx.jhome, "headless-active")
    uid, out = str(os.getuid()), []
    for n in _files(d):
        f = os.path.join(d, n)
        if not os.path.isfile(f) or ".tmp." in n:
            continue
        if rec_get(f, "uid") != uid:
            continue
        pid, st = rec_get(f, "cli_pid"), rec_get(f, "cli_start")
        pid = int(pid) if _DIGITS.fullmatch(pid) else 0
        if pid <= 1 or not procs.same_proc(pid, st):
            try:
                os.unlink(f)
            except OSError:
                pass
            continue
        m, ep, run = rec_get(f, "model"), rec_get(f, "epoch"), rec_get(f, "run")
        if m not in ("fable", "opus", "sonnet", "haiku"):
            m = "unknown"
        if not _DIGITS.fullmatch(ep):
            ep = str(now())
        out.append((str(pid), rec_get(f, "session") or "hl:" + run, rec_get(f, "root"), m, "busy",
                    ep + "000", "%d000" % now(), "hl:%s:%s" % (run, rec_get(f, "invocation"))))
    return out


def claude_active(ctx, include_all=False):
    """(pid, session, project root or cwd, model, why, started ms, updated ms) per session that
    counts toward the caps. why: busy (its status), recent (updated in the last JARVIS_ACTIVE_MIN
    minutes), jarvis (this checkout's Jarvis or one of its running workers, whatever its status),
    pending (a spawn whose session hasn't appeared yet: pid -, its entry's name as the session).
    include_all lists the idle ones too, why idle, model -. model is fable | opus | sonnet | haiku
    | unknown: a worker of this checkout's from the run registry, else its transcript's."""
    recs = _session_records(ctx)
    sid, cwd, start, st, up, born = {}, {}, {}, {}, {}, {}
    for pid, s, c, ps, status, u, b in recs:
        ps = re.sub(r"[ \t]+", " ", ps)
        ps = ps[1:] if ps.startswith(" ") else ps
        sid[pid], cwd[pid], start[pid] = s, c, ps[:-1] if ps.endswith(" ") else ps
        st[pid], up[pid], born[pid] = status, u, b
    jar, regm = _jar(ctx)
    win = ctx.config.int("JARVIS_ACTIVE_MIN") * 60000
    t = now() * 1000
    rows = []
    if recs:
        uid = str(os.getuid())
        for line in procs._ps(["-axww", "-o", "pid=,uid=,stat=,lstart=,command="]):
            f = line.split()
            if len(f) < 8 or f[1] != uid or f[0] not in sid or f[2].startswith("Z"):
                continue
            p = f[0]
            if start[p]:
                if start[p] != " ".join(f[3:8]):
                    continue
            else:
                c = line
                for _ in range(8):
                    c = procs._FIELD.sub("", c, count=1)
                if not procs._CLAUDE.search(c):
                    continue
            why = ("busy" if st[p] == "busy" else "recent" if up[p] >= t - win
                   else "jarvis" if sid[p] in jar else "idle")
            if why == "idle" and not include_all:
                continue
            m = "-"
            if why != "idle":
                m = regm.get(sid[p], "") or sess_model(ctx, cwd[p], sid[p])
                m = canon_or_unknown(m) if m else "unknown"
            rows.append((p, sid[p], proj_of(ctx, cwd[p]) or cwd[p], m, why, str(born[p]), str(up[p])))
    # headless Claude invocations, once each: a session record naming the same process gives way
    # to the index entry, which knows the model the run was spawned on
    hl = headless_cap_entries(ctx)
    hp, hs = {r[0] for r in hl}, {r[1] for r in hl}
    rows = [r for r in rows if r[0] not in hp and r[1] not in hs]
    out = rows + [r[:7] for r in hl]
    # a spawn counts until a session that started after it shows up in its project, its run has
    # ended, or JARVIS_PENDING_SEC has passed; a headless one until its own invocation is in the index
    keys, used = {r[7] for r in hl}, set()
    ttl = ctx.config.int("JARVIS_PENDING_SEC")
    d = os.path.join(ctx.jhome, "spawning")
    for n in _files(d):
        f = os.path.join(d, n)
        if not os.path.isfile(f):
            continue
        ep, pr, pm, pn = rec_get(f, "epoch"), rec_get(f, "project"), rec_get(f, "model"), rec_get(f, "run")
        if not _DIGITS.fullmatch(ep) or now() - int(ep) >= ttl:
            continue
        rf = "%s/%s/runs/%s" % (pr, STATE, pn)
        if pn and records.run_ok(pn) and os.path.isfile(rf) and not _running(rf):
            continue
        pend = ("-", n, pr, pm or "unknown", "pending", ep + "000", ep + "000")
        if runs.hl_id(pn):
            if "hl:%s:%s" % (pn, rec_get(f, "invocation")) not in keys:
                out.append(pend)
            continue
        floor = (int(ep) - 5) * 1000
        s = next((r[1] for r in rows if r[4] != "idle" and r[2] == pr and int(r[5]) >= floor and r[1] not in used), None)
        if s is not None:
            used.add(s)
            continue
        out.append(pend)
    return out


def jarvis_sids(ctx, proj):
    """The session ids of a project's Jarvis coordinators (none without one)."""
    if proj == ctx.rootp and not lead_is_claude(ctx):
        return []  # this checkout's Jarvis runs on agy, codex or opencode: no Claude session
    hd = os.path.join(proj, H)
    try:
        files = sorted(os.path.join(hd, n) for n in os.listdir(hd) if n.startswith("OPEN") and n.endswith(".md"))
    except OSError:
        files = []
    # every notes file there (team mode: each person's Jarvis has its own), and this one's own,
    # wherever JARVIS_OPEN puts it
    rel = ctx.open[len(ctx.root) + 1:] if ctx.open.startswith(ctx.root + "/") else None
    if rel is not None and proj == ctx.rootp and not (rel.startswith(H + "/OPEN") and rel.endswith(".md")):
        files.append(proj + "/" + rel)
    out = []
    for f in files:
        if not os.path.isfile(f):
            continue
        w = openmd._session_word(f) or ""
        if not w or w.startswith("<") or "/" in w or w.startswith("."):
            continue
        out += textio.words("\n".join(_read_lines(os.path.join(proj, STATE, "sessions", w))))
    return out + _session_id(os.path.join(proj, STATE, "session.json"))


# ---------------------------------------------------------------- the counts

def band(br, timeout=None):
    """The band's first field through the bridge (band stays in bash); amber when the bridge fails
    or, given a timeout (the watcher's PR gate: 2 s), doesn't answer within it."""
    if timeout is None:
        rc, out, err = br.run("band")
    else:
        try:
            rc, out, err = br.run("band", timeout=timeout)
        except subprocess.TimeoutExpired:
            return "amber"
    b = (textio.split_lines(out) or [""])[0].split("\t")[0]
    return b if rc == 0 and b else "amber"


def cap_limit(cfg, name):
    """A cap setting: None when it is unlimited (unlimited, off or empty), else its whole number; 0 is a cap of 0."""
    v = cfg.raw(name, "").strip().lower()
    if v in ("unlimited", "off", ""):
        return None
    if not _DIGITS.fullmatch(v):
        raise Die("%s=%s: give a whole number or unlimited" % (name, v))
    return int(v)


def _min_cap(a, b):
    """The lower of two caps, None (unlimited) being the higher."""
    if a is None or b is None:
        return b if a is None else a
    return min(a, b)


def _open_model(line):
    m = _CLAUDE_M.match(line)
    return m.group(1) if m else None


def cap_counts(ctx, cont="", br=None):
    """CAP_BAND, the effective caps CAP_G (machine) CAP_P (this checkout) CAP_O (Opus), each a
    whole number or "unlimited" (the default), the counts
    N_ALL N_HERE N_OPUS, N_OPEN (OPEN.md's, Jarvis included on Claude), CAP_LINES (the sessions
    that count, as rows), CAP_IDLE (the idle ones) and CAP_JARVIS (" <sid> " for each Jarvis
    coordinator session, any repo's). This checkout counts as whichever is higher: OPEN.md's
    Jarvis + running Claude workers, or its active sessions; the machine-wide and Opus caps
    leave out every repo's Jarvis. cont = a continuation run (a headless resume): its own
    OPEN.md slot is left out, so its next invocation replaces it instead of adding one."""
    cfg = ctx.config
    c = {"CAP_BAND": band(br or bridge.Bridge(ctx))}
    k = {"red": "RED_", "amber": "AMBER_"}.get(c["CAP_BAND"])
    g, o = cap_limit(cfg, "JARVIS_MAX_CLAUDE_GLOBAL"), cap_limit(cfg, "JARVIS_MAX_OPUS")
    if k:  # a band never raises a cap set lower for green
        g, o = _min_cap(cap_limit(cfg, "JARVIS_%sGLOBAL" % k), g), _min_cap(cap_limit(cfg, "JARVIS_%sOPUS" % k), o)
    p = cap_limit(cfg, "JARVIS_MAX_CLAUDE")
    c["CAP_G"], c["CAP_O"], c["CAP_P"] = (UNLIMITED if v is None else v for v in (g, o, p))
    rows = claude_active(ctx, include_all=True)
    lines = [r for r in rows if r[4] != "idle"]
    c["CAP_LINES"], c["CAP_IDLE"] = lines, [r for r in rows if r[4] == "idle"]
    here = here_w = hh = oth = oh = open_h = 0
    jv, roots = " ", set()
    for pid, sid, proj, m, why in (r[:5] for r in lines):
        j = False
        if pid != "-":
            if proj not in roots:  # each root's Jarvis read once
                roots.add(proj)
                for s in jarvis_sids(ctx, proj):
                    jv += s + " "
            j = (" %s " % sid) in jv
        if proj == ctx.rootp:
            here += 1
            if not j:
                here_w += 1
                hh += heavy(m)
        elif not j:
            oth += 1
            oh += heavy(m)
    c["CAP_JARVIS"] = jv
    n_open = claude_sessions(ctx)
    running = openmd.running_lines(ctx.open)
    for line in running:
        m = _open_model(line)
        if m:
            open_h += heavy(canon_or_unknown(m))
    if cont:
        line = next((x for x in running if "· term %s ·" % cont in x), "")
        if "· claude/" in line:
            n_open -= 1
            if heavy(canon_or_unknown(_open_model(line) or "")) and open_h > 0:
                open_h -= 1
    c["N_OPEN"] = n_open
    c["N_HERE"] = max(here, n_open)
    hh = max(hh, open_h)
    here_w = max(here_w, n_open - lead_n(ctx))  # OPEN.md's workers, without Jarvis
    c["N_ALL"] = oth + here_w
    c["N_OPUS"] = oh + hh
    return c


def cap_summary(c):
    """As lib/core.sh's cap_summary: "n of lim" per capped slot, "n" per unlimited one."""
    def slot(n, lim):
        return str(n) if lim == UNLIMITED else "%s of %s" % (n, lim)
    g, p, o = (c[k] for k in ("CAP_G", "CAP_P", "CAP_O"))
    s = "%s machine-wide (%s here · opus %s)" % (slot(c["N_ALL"], g), slot(c["N_HERE"], p), slot(c["N_OPUS"], o))
    if (g, p, o) == (UNLIMITED,) * 3:
        return s + " — uncapped"
    banded = c["CAP_BAND"] != "green" and (g != UNLIMITED or o != UNLIMITED)
    return s + " — band %s caps" % c["CAP_BAND"] if banded else s


def cap_holders(rows):
    """"  pid 123 · ~/repo · opus · busy" per row; "  pending spawn <entry> · ~/repo · opus" for a pending one."""
    out = []
    for r in rows:
        if not r or not r[0]:
            continue
        if r[0] == "-":
            out.append("  pending spawn %s · %s · %s" % (r[1], tilde(r[2]), r[3]))
        else:
            out.append("  pid %s · %s · %s · %s" % (r[0], tilde(r[2]), r[3], r[4]))
    return out


def _lines(rows):
    return "\n".join("\t".join(r[:7]) for r in rows)


# ---------------------------------------------------------------- _claim

def cap_cont_ok(ctx, run):
    """A running headless Claude run of this checkout whose CLI and supervisor are gone."""
    st = runs.store(ctx)
    if not (runs.hl_id(run) and os.path.isfile(st.path(run)) and st.get(run, "host") == "headless"
            and st.get(run, "agent") == "claude" and st.get(run, "state") == "running"):
        return False
    rc, d = runs.hl(ctx, "describe", "--run=" + run)
    if rc != 0 or d is None:
        return False

    def alive(role):
        p = d.get(role)
        v = p.get("alive") if isinstance(p, dict) else None
        return v is True or v == "true"
    return not alive("cli") and not alive("supervisor") and d.get("phase") in ("exited", "interrupted")


def cmd_claim(ctx, args, br=None):
    """_claim <canonical model> <force 0|1> <brief> <entry> [run]: spawn's cap check, run under the
    machine-wide spawn lease (jarvis-lock.pl, class spawn, host 1): count, check the caps, record
    the spawn as pending in entry, so two Jarvis instances can't both take the last slot. run =
    a headless run resuming: its own slot is replaced, once cap_cont_ok has shown its last
    invocation is over. The caps themselves are checked as for any spawn."""
    if len(args) not in (4, 5):
        raise Die("usage: jarvis _claim <model> <force 0|1> <brief> <entry> [run] (spawn's own)", 2)
    canon, force, brief, entry = args[:4]
    cont = args[4] if len(args) > 4 else ""
    if cont and not cap_cont_ok(ctx, cont):
        sys.stderr.write("jarvis: %s can't take its own slot again: not a running headless Claude run of this checkout "
                         "whose last invocation has ended\n" % cont)
        return 1
    c = cap_counts(ctx, cont, br)
    lines, jv, base = c["CAP_LINES"], c["CAP_JARVIS"], os.path.basename(ctx.open)
    notj = [r for r in lines if (" %s " % r[1]) not in jv]
    def over(n, lim):  # an unlimited cap never refuses
        return isinstance(lim, int) and n >= lim
    cap = None
    if over(c["N_ALL"], c["CAP_G"]):
        cap, n, lim, who = "machine-wide", c["N_ALL"], c["CAP_G"], cap_holders(notj)
    elif over(c["N_HERE"], c["CAP_P"]):
        cap, n, lim = "this checkout", c["N_HERE"], c["CAP_P"]
        who = cap_holders([r for r in lines if r[2] == ctx.rootp]) + ["  %s: %s" % (base, lead_who(ctx))]
    elif heavy(canon) and over(c["N_OPUS"], c["CAP_O"]):
        cap, n, lim, who = "Opus", c["N_OPUS"], c["CAP_O"], cap_holders([r for r in notj if heavy(r[3])])
    if cap:
        b = c["CAP_BAND"]
        if force == "1":
            logs.audit(ctx.state, "cap-force", "-", brief, "cap=%s n=%s limit=%s band=%s" % (cap, n, lim, b), "passed")
            sys.stderr.write("jarvis: --force: past the %s Claude cap (%s of %s, band %s); logged in %s/audit.log\n"
                             % (cap, n, lim, b, STATE))
        else:
            msg = ["jarvis: Claude cap reached: %s, %s of %s%s" % (cap, n, lim, "" if b == "green" else " (band %s: caps lowered)" % b),
                   "held by:"]
            msg += [x for x in (who or ["  the count in %s" % base]) if x]
            msg.append("Options: queue it under To-do in %s; route it to Codex or OpenCode; or close one of your own idle "
                       "sessions (handoffs/bin/jarvis sessions lists them)%s. --force passes this cap (logged)."
                       % (base, "; or give it model: sonnet" if cap == "Opus" else ""))
            sys.stderr.write("\n".join(msg) + "\n")
            return 1
    d = os.path.join(ctx.jhome, "spawning")
    try:
        old = os.umask(0o077)
        try:
            os.makedirs(d, exist_ok=True)
        finally:
            os.umask(old)
        ttl = ctx.config.int("JARVIS_PENDING_SEC")
        for n in _files(d):  # expired entries go
            f = os.path.join(d, n)
            if not os.path.isfile(f):
                continue
            ep = rec_get(f, "epoch")
            if now() - (int(ep) if _DIGITS.fullmatch(ep) else 0) >= ttl:
                try:
                    os.unlink(f)
                except OSError:
                    pass
        fsutil.atomic_replace(entry, "epoch: %d\nproject: %s\nmodel: %s\nbrief: %s\n" % (now(), ctx.rootp, canon, brief),
                              0o600, tmp=entry + ".tmp")
    except OSError as e:
        raise Die("can't record the pending spawn in %s: %s" % (d, e.strerror or e))
    return 0


# ---------------------------------------------------------------- jarvis sessions, _core caps

def cmd_sessions(ctx, args, br=None):
    if args:
        raise Die("usage: jarvis sessions", 2)
    c = cap_counts(ctx, "", br)
    print("claude sessions: %s" % cap_summary(c))
    print("counting toward the caps (busy, active in the last %s min, Jarvis's, or being spawned):"
          % ctx.config.raw("JARVIS_ACTIVE_MIN"))
    if not c["CAP_LINES"]:
        print("  none")
    for pid, sid, proj, m, why in (r[:5] for r in c["CAP_LINES"]):
        print("  %-7s %-7s %-7s %s  %s" % (pid, why, m, tilde(proj), runs.short(sid)))
    if c["N_OPEN"] > lead_n(ctx):
        print("  (%s here: %s)" % (os.path.basename(ctx.open), lead_who(ctx)))
    # open for hours and idle: they cost nothing, but they're the user's to close
    t = now()
    old = [r for r in c["CAP_IDLE"] if int(r[5]) > 0 and t * 1000 - int(r[5]) > 8 * 3600000]
    if not old:
        return 0
    print("idle, open more than 8 h (they burn nothing; close the ones you're done with yourself — jarvis never stops them):")
    for r in old:
        print("  pid %s · %s · open %s · last active %s ago" % (r[0], tilde(r[2]), dur(t - int(r[5]) // 1000),
                                                               dur(t - int(r[6]) // 1000)))
    return 0


def shell_lines(c):
    """NAME=<quoted value> per field, for bash's eval (lib/core.sh's cap_counts)."""
    out = []
    for k in FIELDS:
        v = c[k]
        out.append("%s=%s" % (k, shlex.quote(_lines(v) if isinstance(v, list) else str(v))))
    return out


def cmd_caps(ctx, args, br=None):
    """_core caps counts [--shell] [run]: cap_counts' fields, as NAME=value lines bash can eval (--shell) or JSON."""
    if not args or args[0] != "counts":
        raise Die("_core caps: no op %s (counts)" % (args[0] if args else "given"), 2)
    a = args[1:]
    sh = bool(a) and a[0] == "--shell"
    a = a[1:] if sh else a
    if len(a) > 1:
        raise Die("usage: jarvis _core caps counts [--shell] [run]", 2)
    c = cap_counts(ctx, a[0] if a else "", br)
    if sh:
        print("\n".join(shell_lines(c)))
    else:
        print(json.dumps({k: ([list(r) for r in c[k]] if isinstance(c[k], list) else c[k]) for k in FIELDS}, indent=1))
    return 0
