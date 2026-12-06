#!/usr/bin/env python3
"""jarvis-worktree.py: a worker's own git worktree, for a brief spawned with `worktree: yes`.
bin/jarvis and its libs run it with `python3 -I -B`; nothing else should call it.

  jarvis-worktree.py create   --root <checkout> --brief <brief.md> [--dir DIR] [--base REV]
                              [--spawner PID] [--seed PATH]...
  jarvis-worktree.py adopt    --root <checkout> --id ID [--spawner PID]
  jarvis-worktree.py bind     --root <checkout> --id ID --run RUN
  jarvis-worktree.py describe --root <checkout> --id ID
  jarvis-worktree.py archive  --root <checkout> --id ID [--out FILE] [--exclude PATH]...
  jarvis-worktree.py remove   --root <checkout> --id ID [--archived] [--skip-cwd-check]
  jarvis-worktree.py doctor   --root <checkout> [--dir DIR] [--keep-days N] [--apply | --quiet] [--json]
  jarvis-worktree.py stage | apply                      not yet: exit 2

Each tree is a detached `git worktree add` of the checkout's HEAD, locked against a stray
`git worktree prune`, outside the checkout (so the checkout's test runners and tsc never
crawl it):

  ${JARVIS_WORKTREE_DIR:-$JARVIS_HOME/worktrees}/<repo>-<cksum of the checkout>/<id>/
  <checkout>/handoffs/.jarvis/worktrees/<id>/             0700, kept after the tree goes
      owner           the ownership manifest (0600), written before `git worktree add`
      unmerged.patch  what archive kept of the tree's changes

<id> is <brief slug>-<UTC yyyymmddTHHMMSS>-<6 hex>, the name of both folders. The manifest
is a key: value file: schema jarvis-worktree-1, id, root, common, tree, admin, base, brief,
run (- until bound), spawner and spawner_start (the PID and start time of the spawn that made
or adopted it), created (epoch), phase (creating | ready | bound | removing | removed) and
seeded (tab-separated paths copied in, never the worker's changes). It is trusted only as a
regular file of this user naming this checkout, its git common dir and a tree whose git
admin entry points back at it; the same user wrote it, so it carries no HMAC.

Every subcommand but doctor prints one JSON object: {"ok": true, …} with exit 0, or
{"ok": false, "error": "…"} with exit 1 (2: bad arguments, or stage/apply). Nothing here
runs a global `git worktree prune`, and nothing removes a tree something still has its cwd
in (lsof; without lsof, only the callers that know nothing ran there pass --skip-cwd-check).
Python 3.9+, standard library only.
"""
import argparse, fcntl, json, os, re, secrets, shutil, stat, subprocess, sys, time

sys.dont_write_bytecode = True

SCHEMA = "jarvis-worktree-1"
STATE_DIR = "handoffs/.jarvis"
PHASES = ("creating", "ready", "bound", "removing", "removed")
SEED_ALWAYS = (".claude/settings.local.json", "CLAUDE.local.md")
DAY = 86400


class Fail(Exception):
    def __init__(self, msg, code=1):
        Exception.__init__(self, msg)
        self.msg, self.code = msg, code


# ---------------------------------------------------------------- primitives (as jarvis-verify.py's)

def git_env(extra=None):
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("GIT_") and k not in ("GIT_CONFIG_NOSYSTEM",):
            del env[k]
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    env.update(extra or {})
    return env


def git(root, *args, ok=(0,), env=None):
    p = subprocess.run(["git", "-C", root, "--literal-pathspecs", "-c", "core.hooksPath=/dev/null"] + list(args),
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env or git_env())
    if p.returncode not in ok:
        raise Fail("git %s failed: %s" % (args[0], p.stderr.decode("utf-8", "replace").strip()[:400]))
    return p


def out(p):
    return p.stdout.decode("utf-8", "surrogateescape").strip()


def lstart_of(pid):
    """A process's start time as bin/jarvis's lstart_of prints it; empty if gone or a zombie."""
    try:
        o = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, env=dict(os.environ, TZ="UTC", LC_ALL="C")).stdout.decode()
    except OSError:
        return ""
    f = o.split()
    if len(f) < 6 or f[0].startswith("Z"):
        return ""
    return "_".join(f[1:6])


def same_proc(pid, start):
    return bool(pid) and str(pid).isdigit() and bool(start) and lstart_of(int(pid)) == start


def backlink_ok(admin, tree):
    """Whether a git worktree admin entry still points back at this tree."""
    try:
        back = open(os.path.join(admin, "gitdir")).read().strip()
    except OSError:
        return False
    return os.path.realpath(back) == os.path.realpath(os.path.join(tree, ".git")) or back == os.path.join(tree, ".git")


def write_atomic(path, text, mode=0o600):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def rec_text(d):
    return "".join("%s: %s\n" % (k, str(v).replace("\n", " ")) for k, v in d.items())


def read_rec(path):
    d = {}
    try:
        with open(path) as f:
            for line in f:
                m = re.match(r"^(\w+): ?(.*)$", line.rstrip("\n"))
                if m and m.group(1) not in d:
                    d[m.group(1)] = m.group(2)
    except OSError:
        pass
    return d


def crc(data):
    """POSIX cksum's first field: `printf '%s' "$x" | cksum | cut -d' ' -f1`, as headless_cap_put keys a checkout."""
    data = data.encode("utf-8", "surrogateescape")
    c = 0
    for b in list(data) + _len_bytes(len(data)):
        c ^= b << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) if c & 0x80000000 else (c << 1)
        c &= 0xFFFFFFFF
    return (~c) & 0xFFFFFFFF


def _len_bytes(n):
    out = []
    while n:
        out.append(n & 0xFF)
        n >>= 8
    return out


def plural(n, word, many=None):
    return "%d %s" % (n, word if n == 1 else many or word + "s")


def audit(state, action, run, brief, target, result):
    """One audit.log line, as lib/runs.sh's audit writes it."""
    try:
        os.makedirs(state, exist_ok=True)
        with open(os.path.join(state, "audit.log"), "a") as f:
            f.write("%s %s run=%s brief=%s %s result=%s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                             action, run or "-", brief or "-", target, result))
    except OSError:
        pass


def run_set(state, run, pairs):
    """Merge keys into a run record under its write lock (RUN_SET_PL's flock and its merge); a missing record stays missing."""
    if not re.fullmatch(r"[A-Za-z0-9_%.-]+", run or "") or run in (".", ".."):
        return False
    f = os.path.join(state, "runs", run)
    lk = os.path.join(state, "run-locks")
    os.makedirs(lk, exist_ok=True)
    fd = os.open(os.path.join(lk, run + ".write-lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if not os.path.isfile(f):
            return False
        with open(f) as h:
            lines = h.read().splitlines()
        for k, v in pairs:
            o, done = [], False
            for line in lines:
                if line.startswith(k + ": ") or line == k + ":":
                    if not done:
                        o.append("%s: %s" % (k, v))
                        done = True
                    continue
                o.append(line)
            if not done:
                o.append("%s: %s" % (k, v))
            lines = o
        tmp = os.path.join(state, "runs", ".tmp.%s.%d" % (run, os.getpid()))
        write_atomic(tmp, "".join(x + "\n" for x in lines))
        os.replace(tmp, f)
        return True
    finally:
        os.close(fd)


def cwd_users(tree):
    """[(pid, cwd)] of this user's processes whose cwd is in tree (lsof); None when lsof isn't there."""
    lsof = shutil.which("lsof")
    if not lsof:
        return None
    try:
        p = subprocess.run([lsof, "-a", "-u", str(os.getuid()), "-d", "cwd", "-Fn"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=dict(os.environ, LC_ALL="C"))
    except OSError:
        return None
    roots = {tree, os.path.realpath(tree)}
    found, pid = [], ""
    for line in p.stdout.decode("utf-8", "surrogateescape").splitlines():
        if line.startswith("p"):
            pid = line[1:]
        elif line.startswith("n") and pid and pid != str(os.getpid()):
            c = line[1:]
            if any(c == r or c.startswith(r + "/") for r in roots):
                found.append((pid, c))
    return found


def rel_ok(p):
    """A seed path: relative, inside the checkout, no control characters."""
    return bool(p) and not p.startswith(("/", "~")) and ".." not in p.split("/") and \
        not any(ord(c) < 32 or ord(c) == 127 for c in p) and p not in (".", "./")


def clone_dir(src, dst):
    """A directory copied copy-on-write where the filesystem can (APFS clonefile, reflink), never symlinked."""
    tries = (["cp", "-cR", src, dst], ["cp", "-R", src, dst]) if sys.platform == "darwin" else \
        (["cp", "-a", "--reflink=auto", src, dst], ["cp", "-a", src, dst])
    for argv in tries:
        if subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            return True
        shutil.rmtree(dst, ignore_errors=True)
    return False


# ---------------------------------------------------------------- the checkout

class Checkout:
    def __init__(self, root, wdir=None):
        r = os.path.realpath(root or "")
        if not os.path.isdir(r):
            raise Fail("--root %s isn't a directory" % root, 2)
        p = git(r, "rev-parse", "--show-toplevel", "--git-dir", "--git-common-dir", ok=(0, 128))
        if p.returncode:
            raise Fail("%s isn't a git checkout" % root, 2)
        top, gd, cd = (out(p).split("\n") + ["", "", ""])[:3]
        if os.path.realpath(top) != r:
            raise Fail("--root %s isn't the top of its checkout" % root, 2)
        self.root = r
        self.common = os.path.realpath(os.path.join(r, cd))
        if os.path.realpath(os.path.join(r, gd)) != self.common:
            raise Fail("%s is itself a linked worktree: give its main checkout" % root, 2)
        self.state = os.path.join(r, STATE_DIR)
        self.wroot = os.path.join(self.state, "worktrees")
        base = wdir or os.environ.get("JARVIS_WORKTREE_DIR") or os.path.join(
            os.environ.get("JARVIS_HOME") or os.path.join(os.path.expanduser("~"), ".jarvis"), "worktrees")
        name = re.sub(r"[^A-Za-z0-9._-]", "-", os.path.basename(r)) or "repo"
        self.keydir = os.path.join(os.path.abspath(base), "%s-%d" % (name, crc(r)))

    def sdir(self, wid):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", wid or ""):
            raise Fail("--id %r isn't a worktree id" % wid, 2)
        return os.path.join(self.wroot, wid)

    def distrust(self, wid, m=None):
        """Why this worktree's manifest can't be trusted, or None. Fills m with the manifest."""
        d = self.sdir(wid)
        m = {} if m is None else m
        if os.path.realpath(d) != d:
            return "its state folder isn't a plain directory here"
        mf = os.path.join(d, "owner")
        try:
            st = os.lstat(mf)
        except OSError:
            return "no ownership manifest"
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return "its manifest isn't a file of yours"
        m.update(read_rec(mf))
        if m.get("schema") != SCHEMA:
            return "its manifest isn't a %s one" % SCHEMA
        if m.get("root") != self.root:
            return "its manifest names another checkout"
        if m.get("common") != self.common:
            return "its manifest names another git repository"
        tree = m.get("tree", "")
        if m.get("id") != wid or not tree.startswith("/") or os.path.basename(tree) != wid:
            return "its manifest names another worktree"
        if m.get("phase") not in PHASES:
            return "its manifest's phase is unknown"
        if os.path.lexists(tree) and (os.path.islink(tree) or not os.path.isdir(tree)):
            return "its tree isn't a directory"
        admin = m.get("admin", "")
        if not admin:   # killed between `worktree add` and recording it: the tree's .git file names it
            admin = self.admin_of(tree)
        if admin and os.path.isdir(admin):
            if os.path.dirname(admin) != os.path.join(self.common, "worktrees") or not backlink_ok(admin, tree):
                return "its git worktree entry doesn't point back at its tree"
            m["admin"] = admin
        return None

    def admin_of(self, tree):
        g = os.path.join(tree, ".git")
        if not os.path.isfile(g) or os.path.islink(g):
            return ""
        try:
            with open(g) as f:
                mm = re.match(r"^gitdir: (.*)$", f.read().strip())
        except OSError:
            return ""
        return os.path.realpath(os.path.join(tree, mm.group(1))) if mm else ""

    def load(self, wid):
        m = {}
        why = self.distrust(wid, m)
        if why:
            raise Fail("worktree %s: %s (left alone)" % (wid, why))
        return m

    def save(self, wid, m):
        write_atomic(os.path.join(self.sdir(wid), "owner"), rec_text(m))

    def registered(self):
        p = git(self.root, "worktree", "list", "--porcelain")
        return {os.path.realpath(x[9:]) for x in out(p).split("\n") if x.startswith("worktree ")}

    def run_rec(self, run):
        if run in ("", "-") or not re.fullmatch(r"[A-Za-z0-9_%.-]+", run) or run in (".", ".."):
            return {}
        return read_rec(os.path.join(self.state, "runs", run))

    def changes(self, m, exclude=()):
        """The tree's changed paths (untracked included), less its seeded paths and exclude."""
        p = git(m["tree"], "status", "--porcelain", "-uall", "-z", "--no-renames")
        skip = [s.rstrip("/") for s in list(seeded(m)) + list(exclude) if s.rstrip("/")]
        paths = []
        for e in p.stdout.decode("utf-8", "surrogateescape").split("\0"):
            # -uall lists a seeded or excluded folder's files one by one
            if len(e) > 3 and not any(e[3:] == s or e[3:].startswith(s + "/") for s in skip):
                paths.append(e[3:])
        return paths


def seeded(m):
    return [s for s in m.get("seeded", "").split("\t") if s]


# ---------------------------------------------------------------- subcommands

def op_create(co, a):
    if not a.brief:
        raise Fail("create needs --brief", 2)
    base = out(git(co.root, "rev-parse", "--verify", "--quiet", (a.base or "HEAD") + "^{commit}", ok=(0, 1, 128)))
    if not re.fullmatch(r"[0-9a-f]{40,64}", base):
        raise Fail("no commit %s to start the worktree from" % (a.base or "HEAD"))
    for s in a.seed:
        if not rel_ok(s):
            raise Fail("--seed %r: give a path relative to the checkout" % s, 2)
    # deps/ is deps: with the slash, dirname(dst) is dst itself, and the copy lands in deps/deps
    a.seed = [s.rstrip("/") for s in a.seed]
    slug = re.sub(r"[^A-Za-z0-9._-]", "-", os.path.basename(a.brief))
    slug = re.sub(r"\.md$", "", slug).lstrip(".-")[:60] or "brief"
    wid = "%s-%s-%s" % (slug, time.strftime("%Y%m%dT%H%M%S", time.gmtime()), secrets.token_hex(3))
    d = co.sdir(wid)
    os.makedirs(co.wroot, 0o700, exist_ok=True)
    os.mkdir(d, 0o700)
    os.makedirs(co.keydir, 0o700, exist_ok=True)
    tree = os.path.join(os.path.realpath(co.keydir), wid)
    spawner = str(a.spawner or os.getppid())
    m = {"schema": SCHEMA, "id": wid, "root": co.root, "common": co.common, "tree": tree, "admin": "",
         "base": base, "brief": a.brief, "run": "-", "spawner": spawner, "spawner_start": lstart_of(spawner),
         "created": int(time.time()), "phase": "creating", "seeded": ""}
    co.save(wid, m)
    try:
        git(co.root, "worktree", "add", "--detach", tree, base)
        admin = co.admin_of(tree)
        if not admin or os.path.dirname(admin) != os.path.join(co.common, "worktrees") or not backlink_ok(admin, tree):
            raise Fail("git made a worktree whose admin entry doesn't point back at %s" % tree)
        m["admin"] = admin
        co.save(wid, m)
        git(co.root, "worktree", "lock", "--reason", "jarvis " + wid, tree)
        done, skipped = [], []
        for s in list(SEED_ALWAYS) + [x for x in a.seed if x not in SEED_ALWAYS]:
            src, dst = os.path.join(co.root, s), os.path.join(tree, s)
            if not os.path.lexists(src):
                if s not in SEED_ALWAYS:
                    raise Fail("--seed %s: no such path in the checkout" % s)
                continue
            if os.path.lexists(dst):
                skipped.append(s)   # tracked at the base: the worker's to change, never seeded
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.islink(src) or not os.path.isdir(src):
                shutil.copy2(src, dst, follow_symlinks=False)
            elif not clone_dir(src, dst):
                raise Fail("--seed %s: couldn't copy it into the worktree" % s)
            done.append(s)
        m["seeded"] = "\t".join(done)
        m["phase"] = "ready"
        co.save(wid, m)
    except BaseException as e:
        undo_create(co, wid, m)
        if isinstance(e, (Fail, KeyboardInterrupt, SystemExit)):
            raise
        raise Fail("create failed: %s" % e)
    return {"ok": True, "id": wid, "tree": tree, "base": base, "admin": m["admin"], "state": d,
            "seeded": done, "skipped": skipped}


def undo_create(co, wid, m):
    tree = m["tree"]
    git(co.root, "worktree", "unlock", tree, ok=(0, 1, 128))
    git(co.root, "worktree", "remove", "--force", "--force", tree, ok=(0, 1, 128))
    if os.path.lexists(tree):
        shutil.rmtree(tree, ignore_errors=True)
    admin = m.get("admin") or ""
    if admin and os.path.isdir(admin) and backlink_ok(admin, tree):
        shutil.rmtree(admin, ignore_errors=True)
    shutil.rmtree(co.sdir(wid), ignore_errors=True)


def op_adopt(co, a):
    m = co.load(a.id)
    if not os.path.isdir(m["tree"]) or m["phase"] in ("creating", "removing", "removed"):
        raise Fail("worktree %s can't be adopted: its phase is %s%s" % (
            a.id, m["phase"], "" if os.path.isdir(m["tree"]) else " and its tree is gone"))
    if m["run"] != "-" and co.run_rec(m["run"]).get("state") == "running":
        raise Fail("worktree %s belongs to run %s, which is still running" % (a.id, m["run"]))
    if m["phase"] == "ready" and same_proc(m.get("spawner"), m.get("spawner_start")):
        raise Fail("worktree %s is being set up by spawn pid %s" % (a.id, m["spawner"]))
    spawner = str(a.spawner or os.getppid())
    m.update(spawner=spawner, spawner_start=lstart_of(spawner), phase="ready")  # run stays the last one until bind
    co.save(a.id, m)
    return {"ok": True, "id": a.id, "tree": m["tree"], "base": m["base"], "run": m["run"]}


def op_bind(co, a):
    if not a.run or not re.fullmatch(r"[A-Za-z0-9_%.-]+", a.run) or a.run in (".", ".."):
        raise Fail("--run %r isn't a run id" % a.run, 2)
    m = co.load(a.id)
    if m["phase"] not in ("ready", "bound") or not os.path.isdir(m["tree"]):
        raise Fail("worktree %s can't be bound: its phase is %s" % (a.id, m["phase"]))
    m.update(run=a.run, phase="bound")
    co.save(a.id, m)
    return {"ok": True, "id": a.id, "run": a.run, "tree": m["tree"]}


def op_describe(co, a):
    m = co.load(a.id)
    live = {"exists": os.path.isdir(m["tree"]), "head": "", "changed": 0, "registered": m["tree"] in co.registered()}
    if live["exists"]:
        live["head"] = out(git(m["tree"], "rev-parse", "HEAD", ok=(0, 128)))
        live["changed"] = len(co.changes(m))
    return dict({"ok": True, "manifest": m}, **live)


def archive(co, wid, m, dest="", exclude=()):
    """The tree's changes less seeded and exclude, untracked included, as a binary patch against its HEAD,
    built in a private index (the tree's own index is never touched). (patch path or "", file count)."""
    paths = co.changes(m, exclude)
    if not paths:
        return "", 0
    idx = os.path.join(co.sdir(wid), "archive.index.%d" % os.getpid())
    env = git_env({"GIT_INDEX_FILE": idx})
    try:
        git(m["tree"], "read-tree", "HEAD", env=env)
        git(m["tree"], "add", "-A", "--", ".", env=env)
        drop = seeded(m) + list(exclude)
        if drop:
            # back to HEAD's entry, not out of the index: an excluded tracked file isn't a deletion
            git(m["tree"], "reset", "-q", "HEAD", "--", *drop, env=env)
        patch = git(m["tree"], "diff", "--cached", "--binary", "--no-color", "--no-ext-diff", "HEAD", env=env).stdout
    finally:
        for f in (idx, idx + ".lock"):
            try:
                os.unlink(f)
            except OSError:
                pass
    if not patch:
        return "", 0
    dest = os.path.abspath(dest) if dest else os.path.join(co.sdir(wid), "unmerged.patch")
    tmp = "%s.tmp.%d" % (dest, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(patch)
    os.replace(tmp, dest)
    return dest, len(paths)


def op_archive(co, a):
    m = co.load(a.id)
    if not os.path.isdir(m["tree"]):
        raise Fail("worktree %s: its tree is gone" % a.id)
    p, n = archive(co, a.id, m, a.out, a.exclude)
    return {"ok": True, "id": a.id, "patch": p, "files": n}


def remove(co, wid, m, archived=False, skip_cwd=False):
    """Archive (unless the caller did), then remove the tree, its lock and its admin entry (only while it points
    back); the state folder stays, marked removed. Returns the patch kept, if any."""
    tree, patch = m["tree"], ""
    if os.path.isdir(tree):
        if not skip_cwd:
            users = cwd_users(tree)
            if users is None:
                raise Fail("worktree %s: no lsof here, so whether anything runs in %s can't be told (left alone)" % (wid, tree))
            if users:
                raise Fail("worktree %s: pid %s still %s its cwd there (left alone)" % (
                    wid, " ".join(sorted({u[0] for u in users})), "has" if len(users) == 1 else "have"))
        if not archived:
            patch, _ = archive(co, wid, m)
    m["phase"] = "removing"
    co.save(wid, m)
    if os.path.lexists(tree):
        git(co.root, "worktree", "unlock", tree, ok=(0, 1, 128))
        git(co.root, "worktree", "remove", "--force", "--force", tree, ok=(0, 1, 128))
    if os.path.lexists(tree):
        shutil.rmtree(tree, ignore_errors=True)
    admin = m.get("admin") or ""
    if admin and os.path.isdir(admin) and backlink_ok(admin, tree):
        shutil.rmtree(admin, ignore_errors=True)
    if os.path.lexists(tree) or (admin and os.path.isdir(admin) and backlink_ok(admin, tree)):
        raise Fail("worktree %s: couldn't remove %s" % (wid, tree))
    m["phase"] = "removed"
    m["removed"] = int(time.time())
    co.save(wid, m)
    try:
        os.rmdir(os.path.dirname(tree))   # the checkout's key folder, once empty
    except OSError:
        pass
    return patch


def op_remove(co, a):
    m = co.load(a.id)
    if m["phase"] == "removed" and not os.path.lexists(m["tree"]):
        return {"ok": True, "id": a.id, "removed": True, "patch": "", "already": True}
    patch = remove(co, a.id, m, a.archived, a.skip_cwd_check)
    audit(co.state, "worktree-remove", m["run"], m["brief"], "tree=" + m["tree"], "ok")
    return {"ok": True, "id": a.id, "removed": True, "patch": patch}


def op_later(co, a):
    raise Fail("%s: not yet" % a.op, 2)


# ---------------------------------------------------------------- doctor

class Doctor:
    """`jarvis doctor`'s worker worktrees: every manifest of this checkout and every registered worktree under
    its key folder, each sorted into one class:
      active    its run is running, or a spawn is making or adopting it              left alone
      kept      its run closed or was lost, the tree kept                           --apply: archived and removed
                                                                                    past --keep-days
      finished  its run merged, the tree still there (a removal failed)             --apply: archived, removed
      orphan    no run bound and its spawn is gone (spawn crashed)                  --apply: archived, removed
      missing   the tree is gone; its admin entry may linger                        --apply: the entry removed only
                                                                                    when it points back; marked removed
      stray     a worktree under our folder with no manifest, or one not trusted    reported, never touched
    A removal needs lsof to show nothing has its cwd in the tree; without lsof it's reported, never done."""

    def __init__(self, co, a):
        self.co, self.a = co, a
        self.now = int(time.time())
        self.keep = int(a.keep_days * DAY)

    def survey(self):
        co, items = self.co, []
        reg = co.registered()
        trees = set()
        ids = []
        if os.path.isdir(co.wroot) and not os.path.islink(co.wroot):
            ids = sorted(n for n in os.listdir(co.wroot) if not n.startswith("."))
        for wid in ids:
            t = {"id": wid, "tree": "", "run": "", "brief": "", "class": "", "why": "", "age": None}
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", wid) or not os.path.isdir(os.path.join(co.wroot, wid)):
                continue
            m = {}
            why = co.distrust(wid, m)
            t["m"] = m
            t["tree"], t["run"], t["brief"] = m.get("tree", ""), m.get("run", ""), m.get("brief", "")
            if why:
                if m.get("phase") == "removed" and not os.path.lexists(m.get("tree", "") or "/nonexistent-tree"):
                    continue
                t["class"], t["why"] = "stray", why
                items.append(t)
                continue
            trees.add(t["tree"])
            self.classify(t, m)
            if t["class"]:
                items.append(t)
        if os.path.isdir(co.keydir):
            kd = os.path.realpath(co.keydir)
            for p in sorted(reg):
                if p.startswith(kd + "/") and p not in trees:
                    items.append({"id": os.path.basename(p), "tree": p, "run": "", "brief": "", "class": "stray",
                                  "why": "a registered worktree under %s with no manifest of this checkout" % kd, "age": None})
            for n in sorted(os.listdir(kd)):
                p = os.path.join(kd, n)
                if p not in trees and p not in reg:
                    items.append({"id": n, "tree": p, "run": "", "brief": "", "class": "stray",
                                  "why": "not a worktree of this checkout", "age": None})
        return items

    def classify(self, t, m):
        tree, run = m["tree"], m["run"]
        if not os.path.lexists(tree):
            admin = m.get("admin") or ""
            if m["phase"] == "removed" and not (admin and os.path.isdir(admin)):
                return
            t["class"], t["why"] = "missing", "its tree is gone"
            return
        if m["phase"] in ("creating", "ready") and same_proc(m.get("spawner"), m.get("spawner_start")):
            t["class"], t["why"] = "active", "spawn pid %s is setting it up" % m["spawner"]
            return
        if run == "-":
            t["class"], t["why"] = "orphan", "no run bound, and the spawn that made it (pid %s) is gone" % m.get("spawner")
            t["age"] = self.now - int(m["created"]) if str(m.get("created", "")).isdigit() else None
            return
        r = self.co.run_rec(run)
        st, ws = r.get("state", ""), r.get("worktree_state", "")
        if st == "running":
            t["class"], t["why"] = "active", "run %s is running" % run
        elif st == "merged" or ws == "removed":
            t["class"], t["why"] = "finished", "run %s %s, the tree still there" % (run, st or "ended")
        else:
            since = r.get("ended", "") if r.get("ended", "").isdigit() else str(m.get("created", ""))
            t["age"] = self.now - int(since) if since.isdigit() else None
            t["class"] = "kept"
            t["why"] = "run %s %s" % (run, ("is " + st) if st else "has no record")

    def due(self, t):
        if t["class"] in ("finished", "orphan", "missing"):
            return True
        return t["class"] == "kept" and t["age"] is not None and t["age"] >= self.keep

    def line(self, t):
        age = ""
        if t["age"] is not None:
            age = " · %dd%02dh old" % (t["age"] // DAY, t["age"] % DAY // 3600)
        what = {"active": "left alone", "stray": "left alone — look, then remove it yourself",
                "missing": "its admin entry is cleaned up by doctor --apply",
                "finished": "removed by doctor --apply once nothing runs there",
                "orphan": "removed by doctor --apply once nothing runs there (needs lsof)"}.get(t["class"], "")
        if t["class"] == "kept":
            what = ("removed (after its patch is kept) by doctor --apply" if self.due(t)
                    else "kept for %s days" % ("%g" % self.a.keep_days))
        return "  %s · %s · %s%s · %s" % (t["id"], t["class"], t["why"], age, what)

    def report(self):
        items = self.survey()
        due = [t for t in items if self.due(t)]
        if self.a.json:
            print(json.dumps({"ok": True, "worktrees": [{k: v for k, v in t.items() if k != "m"} for t in items],
                              "due": len(due)}, sort_keys=True))
            return 3 if due else 0
        if self.a.quiet:
            n = len(due) + len([t for t in items if t["class"] == "stray"])
            if n:
                print("%s to look at" % plural(n, "worker worktree"))
            return 3 if due else 0
        for t in items:
            print(self.line(t))
        return 3 if due else 0

    def apply(self):
        co, n = self.co, 0
        for t in self.survey():
            if not self.due(t):
                if t["class"] != "active":
                    print(self.line(t))
                continue
            m, wid = t["m"], t["id"]
            if t["class"] == "missing":
                admin = m.get("admin") or ""
                res = "nothing to clean"
                if admin and os.path.isdir(admin):
                    if backlink_ok(admin, m["tree"]):
                        shutil.rmtree(admin, ignore_errors=True)
                        res = "admin entry removed" if not os.path.isdir(admin) else "admin entry NOT removed"
                    else:
                        res = "admin entry left: it points elsewhere"
                if m["run"] != "-" and co.run_rec(m["run"]).get("worktree_state", "") not in ("", "removed"):
                    run_set(co.state, m["run"], [("worktree_state", "removed")])
                m["phase"] = "removed"
                co.save(wid, m)
                audit(co.state, "worktree-missing", m["run"], m["brief"], "tree=" + m["tree"], res)
                print("  %s · missing · %s" % (wid, res))
                n += 1
                continue
            try:
                patch = remove(co, wid, m)
            except Fail as e:
                audit(co.state, "worktree-remove", m["run"], m["brief"], "tree=" + m["tree"], "refused: " + e.msg)
                print("  %s · %s · not removed: %s" % (wid, t["class"], e.msg))
                continue
            if m["run"] != "-" and co.run_rec(m["run"]):
                run_set(co.state, m["run"], [("worktree_state", "removed")] + ([("worktree_patch", patch)] if patch else []))
            audit(co.state, "worktree-remove", m["run"], m["brief"], "tree=" + m["tree"], "ok (%s)" % t["class"])
            print("  %s · %s · removed%s" % (wid, t["class"], " · its changes kept in " + patch if patch else ""))
            n += 1
        if not n:
            print("  nothing to do")
        return 0


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(prog="jarvis-worktree.py")
    ap.add_argument("op", choices=["create", "adopt", "bind", "describe", "archive", "remove", "doctor", "stage", "apply"])
    ap.add_argument("--root", required=True)
    ap.add_argument("--id")
    ap.add_argument("--brief")
    ap.add_argument("--base")
    ap.add_argument("--dir")
    ap.add_argument("--spawner")
    ap.add_argument("--seed", action="append", default=[])
    ap.add_argument("--run")
    ap.add_argument("--out", default="")
    ap.add_argument("--exclude", action="append", default=[])
    ap.add_argument("--archived", action="store_true")
    ap.add_argument("--skip-cwd-check", action="store_true")
    ap.add_argument("--keep-days", type=float, default=None)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        if a.op in ("stage", "apply"):
            op_later(None, a)
        if a.spawner is not None and not a.spawner.isdigit():
            raise Fail("--spawner %r isn't a PID" % a.spawner, 2)
        co = Checkout(a.root, a.dir)
        if a.op == "doctor":
            if a.keep_days is None:
                k = os.environ.get("JARVIS_WORKTREE_KEEP_DAYS", "7")
                try:
                    a.keep_days = float(k)
                except ValueError:
                    raise Fail("JARVIS_WORKTREE_KEEP_DAYS=%s: give a number of days" % k, 2)
            if a.keep_days < 0:
                raise Fail("--keep-days must not be negative", 2)
            d = Doctor(co, a)
            return d.apply() if a.apply else d.report()
        if a.op != "create" and not a.id:
            raise Fail("%s needs --id" % a.op, 2)
        res = {"create": op_create, "adopt": op_adopt, "bind": op_bind, "describe": op_describe,
               "archive": op_archive, "remove": op_remove}[a.op](co, a)
        print(json.dumps(res, sort_keys=True))
        return 0
    except Fail as e:
        if a.op == "doctor" and not a.json:
            print("jarvis doctor: %s" % e.msg, file=sys.stderr)
        else:
            print(json.dumps({"ok": False, "error": e.msg}, sort_keys=True))
        return e.code


if __name__ == "__main__":
    sys.exit(main())
