"""jarvis models: the models each agent CLI offers, the tier map, check/accept/ignore, and
status's one line (with its background refresh).

New model ids are spotted and suggested, never switched to: a tier changes only when the
user runs `models accept` (user ruling, 2026-11-25). The tier map is JARVIS_TIER_<tier>_<cli>
in lib/defaults.sh and jarvis.conf. Each CLI is asked what it offers in a way that calls no
model and costs nothing: `agy models`, `codex debug models`, `opencode models`; Claude Code
has no list command, so its ids are read out of the installed program, and JARVIS_MODELS_<cli>
stands in when nothing can be read. handoffs/.jarvis/models.seen keeps
"<cli> TAB <id> TAB seen|new|gone": a CLI's first listing is a quiet baseline (only a newer
version of a mapped family is new), a `new` line is repeated by `check` until accepted or
ignored, a `gone` one is printed once.
"""
import contextlib
import json
import mmap
import os
import re
import shutil
import signal
import subprocess
import sys
import time

from jarvis_core import Die, bridge, fsutil, locks, textio

CLIS = ("claude", "codex", "opencode", "agy")
TIERS = ("top", "workhorse", "light", "trivial", "free")
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*")
# the paths as bash named them (relative to the checkout) in what it printed
STATE_REL = "handoffs/.jarvis"
CONF_REL = "handoffs/jarvis.conf"
LOCK_BUSY = "jarvis models: %s/models.lock is held; try again" % STATE_REL

_EFF = re.compile(r"-(low|medium|high|xhigh|max)\Z")
_VER = re.compile(r"[0-9]+(\.[0-9]+)*")
_CLAUDE_ID = re.compile(rb'"(claude-[a-z]+-[0-9]{1,2}(?:-[0-9]{1,2})?)"')


def err(msg):
    sys.stdout.flush()
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def is_fable(model):
    return "fable" in model.lower()


# ---------------------------------------------------------------- the parser and suggester

def parse(model):
    """(family, version, effort): gpt-6.2-sol is gpt-sol 6.2, gemini-4-neon-high is gemini-neon 4 high,
    claude-opus-5-5 is claude-opus 5.5; a provider prefix (opencode/…) is dropped."""
    s = model.rsplit("/", 1)[-1]
    eff = ""
    m = _EFF.search(s)
    if m:
        eff = m.group(1)
        s = s[:m.start()]
    fam = ver = ""
    for part in (s.split("-") if s else []):
        if _VER.fullmatch(part):
            ver += ("." if ver else "") + part
        else:
            fam += ("-" if fam else "") + part
    return fam, ver, eff


def newer(x, y):
    """Version x after version y; any version is after none, none is after nothing."""
    if not x:
        return False
    if not y:
        return True
    a, b = x.split("."), y.split(".")
    for i in range(max(len(a), len(b))):
        p = int(a[i]) if i < len(a) else 0
        q = int(b[i]) if i < len(b) else 0
        if p != q:
            return p > q
    return False


class TierMap:
    """{(cli, tier): id} for every JARVIS_TIER_<tier>_<cli> set."""

    def __init__(self, tiers):
        self.tiers = tiers

    @classmethod
    def from_config(cls, config):
        return cls({(c, t): config.raw("JARVIS_TIER_%s_%s" % (t, c), "")
                    for c in CLIS for t in TIERS if config.raw("JARVIS_TIER_%s_%s" % (t, c), "")})

    def family(self, cli, model):
        """The tiers whose id is the same family and effort as model at an older version, joined by commas."""
        fam, ver, eff = parse(model)
        out = []
        for t in TIERS:
            if (cli, t) not in self.tiers:
                continue
            f, v, e = parse(self.tiers[cli, t])
            if f == fam and e == eff and newer(ver, v):
                out.append(t)
        return ",".join(out)

    def suggest(self, cli, model):
        if is_fable(model):
            return "gated"
        f = self.family(cli, model)
        if f:
            return f
        return "free" if cli == "opencode" else ""

    def mapped(self, cli, model):
        return ", ".join(t for t in TIERS if self.tiers.get((cli, t)) == model)

    def note(self, cli, model, st):
        if is_fable(model):
            return "gated: jarvis fable allow"
        m = self.mapped(cli, model)
        if m:
            return m
        if st != "new":
            return "unmapped"
        s = self.suggest(cli, model)
        return "new — suggest tier %s?" % s if s else "new — suggest ignore? (no mapped family)"


# ---------------------------------------------------------------- listing

def run_listing(argv, timeout):
    """A CLI listing's stdout (text), cut off after timeout seconds (none when <= 0). It runs in
    its own process group, stopped whole on the timeout, so nothing it started is left behind;
    what it printed before then is kept."""
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    except OSError:
        return ""
    try:
        out, _ = p.communicate(timeout=timeout if timeout > 0 else None)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
    except BaseException:
        with contextlib.suppress(OSError):
            os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        raise
    return textio.decode(out or b"")


def well_formed(lines):
    """Each line's first tab field when it is a model id (100 characters at most), once each."""
    seen, out = set(), []
    for line in lines:
        i = line.split("\t", 1)[0]
        if ID_RE.fullmatch(i) and len(i) <= 100 and i not in seen:
            seen.add(i)
            out.append(i)
    return out


def path_all(name):
    """Every executable `name` on PATH, in order, as `type -ap` lists them."""
    out = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        f = os.path.join(d or ".", name)
        if os.path.isfile(f) and os.access(f, os.X_OK):
            out.append(f)
    return out


def claude_bin_ids():
    """The ids an installed Claude Code ships with, from the first `claude` on PATH that has them, byte-sorted."""
    for f in path_all("claude"):
        f = os.path.realpath(f)
        try:
            with open(f, "rb") as fh:
                if os.fstat(fh.fileno()).st_size == 0:
                    continue
                with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                    found = set(_CLAUDE_ID.findall(mm))
        except (OSError, ValueError):
            continue
        if found:
            return [textio.decode(b) for b in sorted(found)]
    return []


def codex_ids(timeout):
    """`codex debug models`: the slugs of the listed models (visibility "list" or none given)."""
    text = run_listing(["codex", "debug", "models"], timeout)
    try:
        doc = json.loads(text)
    except ValueError:
        return []
    ms = doc.get("models") if isinstance(doc, dict) else None
    if isinstance(ms, dict):
        ms = list(ms.values())
    if not isinstance(ms, list):
        return []
    out = []
    for m in ms:
        if not isinstance(m, dict):
            continue
        vis = m.get("visibility")
        if vis is None or vis is False:
            vis = "list"
        slug = m.get("slug")
        if vis == "list" and isinstance(slug, str):
            out.append(slug)
    return out


class Listing:
    def __init__(self):
        self.now = []     # (cli, id)
        self.listed = []  # the CLIs it could list
        self.notes = []   # (cli, how it was listed or why it wasn't)


def has_saved(seen_rows, cli):
    return any(r[0] == cli for r in seen_rows)


def list_all(ctx, seen_rows):
    """Ask each installed CLI what it offers; a CLI that isn't installed is skipped."""
    timeout = ctx.config.int("JARVIS_MODELS_TIMEOUT")
    lst = Listing()
    for c in CLIS:
        if shutil.which(c) is None:
            continue
        static = textio.words(ctx.config.raw("JARVIS_MODELS_%s" % c, ""))
        if c == "claude":
            out = well_formed(claude_bin_ids())
            how = "ids found in the installed Claude Code; nothing called"
            if not out:
                out = well_formed(static)
                how = "can't be checked automatically: ids from JARVIS_MODELS_claude; add new Claude ids there by hand (jarvis.conf)"
        elif c == "codex":
            out = well_formed(codex_ids(timeout))
            how = "codex debug models"
            if not out:
                if has_saved(seen_rows, c):
                    how = "couldn't list now (codex debug models failed); last saved list kept"
                else:
                    out = well_formed(static)
                    how = "can't be checked automatically (codex debug models): ids from JARVIS_MODELS_codex"
        else:
            out = well_formed(textio.split_lines(run_listing([c, "models"], timeout)))
            how = "%s models" % c
            if not out:
                how = "couldn't list now (%s models failed); last saved list kept" % c
                if not has_saved(seen_rows, c):
                    out = well_formed(static)
                if out:
                    how = "couldn't list (%s models failed): ids from JARVIS_MODELS_%s" % (c, c)
        lst.notes.append((c, how))
        if not out:
            continue
        lst.listed.append(c)
        lst.now.extend((c, i) for i in out)
    return lst


# ---------------------------------------------------------------- models.seen

def seen_path(ctx):
    return os.path.join(ctx.state, "models.seen")


def row(line):
    """A models.seen line as awk -F '\\t' reads $1, $2, $3."""
    f = line.split("\t")
    return (f[0], f[1] if len(f) > 1 else "", f[2] if len(f) > 2 else "")


def read_seen(ctx):
    try:
        return [row(line) for line in textio.read_lines(seen_path(ctx))]
    except FileNotFoundError:
        return []


def write_seen(ctx, rows):
    fsutil.atomic_replace(seen_path(ctx), textio.join_lines("\t".join(r) for r in rows), mode=0o666)


def touch(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC, 0o666)
    os.close(fd)
    os.utime(path, None)


def fold(tmap, lst, old):
    """The new models.seen rows: this listing folded into the old ones."""
    now_set, now = set(), []
    for k in lst.now:
        if k not in now_set:
            now_set.add(k)
            now.append(k)
    seen, order, has = {}, [], set()
    for c, i, st in old:
        if (c, i) not in seen:
            order.append((c, i))
        seen[c, i] = st
        has.add(c)
    listed = set(lst.listed)
    out = []
    for c, i in now:
        if (c, i) in seen:
            st = "seen" if seen[c, i] == "gone" else seen[c, i]
        elif c not in has:  # a first listing: the baseline
            st = "new" if tmap.family(c, i) and not is_fable(i) else "seen"
        else:
            st = "new"
        if tmap.mapped(c, i):
            st = "seen"
        out.append((c, i, st))
    for c, i in order:
        if (c, i) in now_set:
            continue
        out.append((c, i, "gone" if c in listed else seen[c, i]))
    return out


def refresh(ctx, tmap):
    """List, then fold the listing into models.seen under the lock. (exit code, listing)."""
    lst = list_all(ctx, read_seen(ctx))
    lock = locks.MkdirLock.models(ctx.state)
    if not lock.acquire():
        err(LOCK_BUSY)
        return 1, lst
    try:
        if not os.path.exists(seen_path(ctx)):
            touch(seen_path(ctx))
        write_seen(ctx, fold(tmap, lst, read_seen(ctx)))
        touch(os.path.join(ctx.state, "models.checked"))
    finally:
        lock.release()
    return 0, lst


def mark(ctx, cli, model):
    """cli model: seen, whatever it was."""
    lock = locks.MkdirLock.models(ctx.state)
    if not lock.acquire():
        err(LOCK_BUSY)
        return 1
    try:
        out, done = [], False
        for r in read_seen(ctx):
            if r[0] == cli and r[1] == model:
                if not done:
                    out.append((cli, model, "seen"))
                done = True
                continue
            out.append(r)
        if not done:
            out.append((cli, model, "seen"))
        write_seen(ctx, out)
    finally:
        lock.release()
    return 0


# ---------------------------------------------------------------- printing

def print_list(ctx, tmap, lst):
    """Every model each CLI offers now, its tier or new/unmapped, then mapped ids it no longer offers."""
    if not lst.notes:
        print("no agent CLI found (looked for: %s)" % " ".join(CLIS))
        return
    st = {(c, i): s for c, i, s in read_seen(ctx)}
    ids = {}
    for c, i in lst.now:
        ids.setdefault(c, []).append(i)
    now = set(lst.now)
    for c, how in lst.notes:
        print("%s — %s" % (c, how))
        if c not in ids:
            continue
        for i in ids[c]:
            print("  %-38s %s" % (i, tmap.note(c, i, st.get((c, i), ""))))
        for t in TIERS:
            m = tmap.tiers.get((c, t))
            if m is None or (c, m) in now:
                continue
            print("  %-38s %s — not offered now" % (m, t))


def print_check(ctx, tmap, lst):
    """The changes: new ones (until accepted or ignored), gone ones once."""
    for c, i, st in read_seen(ctx):
        if st == "new":
            s = tmap.suggest(c, i)
            if s == "gated":
                print("new: %s %s — gated: jarvis fable allow" % (c, i))
            elif s == "":
                print("new: %s %s — suggest ignore? (no mapped family)" % (c, i))
            else:
                print("new: %s %s — suggest tier %s?" % (c, i, s))
        if st == "gone":
            m = tmap.mapped(c, i)
            print("gone: %s %s%s" % (c, i, " — still mapped to " + m + " in jarvis.conf; accept a replacement" if m else ""))
    sys.stdout.flush()
    for c, how in lst.notes:
        if re.match(r"couldn.t list now", how):
            err("note: %s: %s" % (c, how))
    # a gone line is said once
    lock = locks.MkdirLock.models(ctx.state)
    if not lock.acquire():
        return
    try:
        write_seen(ctx, [r for r in read_seen(ctx) if r[2] != "gone"])
    finally:
        lock.release()


# ---------------------------------------------------------------- accept / ignore

def valid(cli, model):
    """Names jarvis can write into jarvis.conf; says why not on stderr."""
    if cli not in CLIS:
        err("jarvis models: unknown CLI '%s' (one of: %s)" % (cli, " ".join(CLIS)))
        return False
    if not (ID_RE.fullmatch(model) and len(model) <= 100):
        err("jarvis models: '%s' isn't a model id" % model)
        return False
    return True


def set_key(text, key, value):
    """jarvis.conf with key=value: the first line starting `key=` replaced, any later ones dropped, else appended."""
    out, done = [], False
    for line in textio.split_lines(text):
        if line.startswith(key + "="):
            if not done:
                out.append(key + "=" + value)
            done = True
            continue
        out.append(line)
    if not done:
        out.append(key + "=" + value)
    return textio.join_lines(out)


def accept(ctx, args):
    """<cli> <model> --tier <t>[,<t>…]: write JARVIS_TIER_<t>_<cli>=<model> into jarvis.conf, mark it seen."""
    c = m = tiers = ""
    extra = False
    a = list(args)
    while a:
        x = a.pop(0)
        if x == "--tier":
            tiers = a.pop(0) if a else ""
        elif x.startswith("--tier="):
            tiers = x[len("--tier="):]
        elif not c:
            c = x
        elif not m:
            m = x
        else:
            extra = True
    if not (c and m and tiers) or extra:
        err("usage: jarvis models accept <cli> <model> --tier <%s>" % "|".join(TIERS))
        return 2
    if not valid(c, m):
        return 2
    if is_fable(m):
        err("jarvis models: %s is Fable: never mapped to a tier. The user authorizes one brief with: "
            "handoffs/bin/jarvis fable allow <brief>" % m)
        return 1
    ts = textio.words(tiers.replace(",", " "))
    if not ts:
        err("jarvis models: --tier names no tier (one of: %s)" % " ".join(TIERS))
        return 2
    for t in ts:
        if t not in TIERS:
            err("jarvis models: unknown tier '%s' (one of: %s)" % (t, " ".join(TIERS)))
            return 2
    if not any(r[0] == c and r[1] == m and r[2] != "gone" for r in read_seen(ctx)):
        err("note: %s %s isn't in the last listing (jarvis models); mapping it anyway" % (c, m))
    conf = os.path.join(ctx.handoffs, "jarvis.conf")
    if not os.path.exists(conf):
        fsutil.write_new(conf, b"", mode=0o666, exclusive=False)
    for t in ts:
        key = "JARVIS_TIER_%s_%s" % (t, c)
        old = ctx.config.raw(key, "")
        fsutil.rewrite(conf, set_key(textio.read_text(conf), key, m))
        print("%s=%s in %s%s" % (key, m, CONF_REL, " (was %s)" % old if old else ""))
        sys.stdout.flush()
        for rel, path in (("handoffs/jarvis.local.conf", os.path.join(ctx.handoffs, "jarvis.local.conf")),
                          (STATE_REL + "/local.conf", os.path.join(ctx.state, "local.conf"))):
            try:
                lines = textio.read_lines(path)
            except OSError:
                continue
            if any(re.match(r"[ \t\n\r\f\v]*" + key + "=", line) for line in lines):
                err("note: %s sets %s too, and wins for whoever uses it" % (rel, key))
    return mark(ctx, c, m)


def ignore(ctx, args):
    if len(args) != 2:
        err("usage: jarvis models ignore <cli> <model>")
        return 2
    if not valid(args[0], args[1]):
        return 2
    rc = mark(ctx, args[0], args[1])
    if rc == 0:
        print("ignored: %s %s (seen, not mapped)" % (args[0], args[1]))
    return rc


# ---------------------------------------------------------------- status's line

def status_line(ctx):
    """One line when a refresh found something; start a refresh at most every JARVIS_MODELS_REFRESH_H hours."""
    h = "0" if os.environ.get("JARVIS_NO_REFRESH") else ctx.config.raw("JARVIS_MODELS_REFRESH_H", "") or "24"
    if os.path.isfile(seen_path(ctx)):
        try:
            rows = read_seen(ctx)
        except OSError:
            rows = []
        n = sum(1 for r in rows if r[2] == "new")
        g = sum(1 for r in rows if r[2] == "gone")
        if n or g:
            parts = (["%d new" % n] if n else []) + (["%d gone" % g] if g else [])
            print("models: %s — jarvis models check" % ", ".join(parts))
            sys.stdout.flush()
    if not re.fullmatch(r"[0-9]+", h) or int(h) == 0:
        return 0
    checked = os.path.join(ctx.state, "models.checked")
    try:
        if time.time() - os.stat(checked).st_mtime <= int(h) * 3600:
            return 0
    except OSError:
        pass
    if os.path.isdir(os.path.join(ctx.state, "models.lock")):
        return 0
    try:
        os.makedirs(ctx.state, exist_ok=True)
        touch(checked)
        log = os.open(os.path.join(ctx.state, "models.log"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o666)
    except OSError:
        return 0
    # in the background, detached from status's output, so it never waits on a CLI; through bin/jarvis
    # with the bridge's environment (no JARVIS_CORE_DEPTH), so its own core_exec runs
    try:
        subprocess.Popen([ctx.bash, ctx.runner, "models", "_refresh"], cwd=ctx.root, env=bridge.bridge_env(os.environ),
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    except OSError:
        pass
    finally:
        os.close(log)
    return 0


# ---------------------------------------------------------------- the command

USAGE = "usage: jarvis models [check | accept <cli> <model> --tier <tier> | ignore <cli> <model>]"


def cmd_models(ctx, args):
    sub = (args[0] if args else "") or "list"
    rest = args[1:]
    if sub in ("list", "check", "_refresh"):
        tmap = TierMap.from_config(ctx.config)
        rc, lst = refresh(ctx, tmap)
        if sub == "list":
            print_list(ctx, tmap, lst)
            return rc
        if sub == "check" and rc == 0:
            print_check(ctx, tmap, lst)
        return 0
    if sub == "accept":
        return accept(ctx, rest)
    if sub == "ignore":
        return ignore(ctx, rest)
    if sub == "status-line":  # lib/status.sh's models_status_line
        if rest:
            raise Die("usage: jarvis models status-line", 2)
        return status_line(ctx)
    err(USAGE)
    return 2
