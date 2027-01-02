"""git, as merge runs it. Every call names its checkout (cwd, never the process's own),
passes argv as a list and puts paths after `--`.
Paths given as pathspecs carry :(literal), so a `*`, `?` or leading `:` in a file name is that
name and nothing else. Output is decoded with surrogateescape: any byte in a name round-trips."""
import os
import subprocess
import sys

from jarvis_core import bridge, textio


def _git(cwd, *args, out=True, err=False):
    """(exit code, stdout text). stdout is captured unless out=False (then it is the caller's);
    stderr is dropped unless err=True (then it is the caller's, as bash left it). git and its
    hooks get the bridge's environment: the caller's own, no JARVIS_CORE_* and no internal JARVIS_*."""
    sys.stdout.flush()
    sys.stderr.flush()
    p = subprocess.run(["git"] + list(args), cwd=cwd, env=bridge.bridge_env(os.environ),
                       stdout=subprocess.PIPE if out else None,
                       stderr=None if err else subprocess.DEVNULL)
    return p.returncode, (textio.decode(p.stdout) if out else "")


def _lit(paths):
    return [":(literal)" + p for p in paths]


def _first_line(text):
    lines = textio.split_lines(text)
    return lines[0] if lines else ""


def status_entries(cwd):
    """git status --porcelain=v1 -z -uall: (XY, path, orig) per entry, orig the old name of a
    rename or copy (-z writes `XY new\\0old\\0`: the new path first), else ""."""
    rc, out = _git(cwd, "status", "--porcelain=v1", "-z", "-uall")
    if rc != 0:
        return []
    parts, res, i = out.split("\0"), [], 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if len(e) < 4:
            continue
        xy, orig = e[:2], ""
        if "R" in xy or "C" in xy:
            orig = parts[i] if i < len(parts) else ""
            i += 1
        res.append((xy, e[3:], orig))
    return res


def check_ignore(cwd, path):
    """git check-ignore -q: True when the path is ignored (an untracked one; tracked paths never are)."""
    return _git(cwd, "check-ignore", "-q", "--", path)[0] == 0


def is_tracked(cwd, path):
    """git ls-files --error-unmatch: the path (or a file under it) is in the index."""
    return _git(cwd, "ls-files", "--error-unmatch", "--", *_lit([path]))[0] == 0


def diff_stat(cwd, paths):
    """git diff --stat of the paths, stderr dropped; "" for no paths (never the whole checkout)."""
    if not paths:
        return ""
    return _git(cwd, "diff", "--stat", "--", *_lit(paths))[1]


def git_dir(cwd):
    """The checkout's git folder as an absolute path, "" when git can't say."""
    rc, out = _git(cwd, "rev-parse", "--absolute-git-dir")
    return _first_line(out) if rc == 0 else ""


def default_branch(cwd):
    """origin/HEAD's target, else main, else master (a local or origin branch), else main."""
    rc, out = _git(cwd, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    b = _first_line(out)
    if rc == 0 and b:
        return b[len("origin/"):] if b.startswith("origin/") else b
    for b in ("main", "master"):
        if (_git(cwd, "show-ref", "-q", "--verify", "refs/heads/" + b)[0] == 0
                or _git(cwd, "show-ref", "-q", "--verify", "refs/remotes/origin/" + b)[0] == 0):
            return b
    return "main"


def remotes(cwd):
    """git remote: the remote names."""
    return textio.words(_git(cwd, "remote")[1])


def current_branch(cwd):
    """The branch HEAD is on; "" when detached."""
    rc, out = _git(cwd, "symbolic-ref", "-q", "--short", "HEAD")
    return _first_line(out) if rc == 0 else ""


def head_short(cwd):
    return _first_line(_git(cwd, "rev-parse", "--short", "HEAD")[1])


def catch_up(cwd):
    """A merge that will push first takes what teammates pushed: fetch, then fast-forward
    only (never a stash, never a merge commit). Returns (message or "", error or ""): the
    error means it can't fast-forward, and nothing has moved."""
    rc, out = _git(cwd, "rev-parse", "-q", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    up = _first_line(out)
    if rc != 0 or not up:
        return "", ""
    if _git(cwd, "fetch", "-q")[0] != 0:
        return "merge: git fetch failed, so not caught up with %s first" % up, ""
    rc, out = _git(cwd, "rev-list", "--count", "HEAD..@{u}")
    behind = _first_line(out).strip()
    if rc != 0 or not behind.isdigit() or int(behind) <= 0:
        return "", ""
    if _git(cwd, "merge", "-q", "--ff-only", "@{u}")[0] != 0:
        return "", ("origin has commits this checkout can't fast-forward to (%s on %s): merge or wait for the "
                    "overlapping handoff, then git merge --ff-only @{u} (nothing merged)" % (behind, up))
    return "merge: fast-forwarded %s commit(s) from %s first" % (behind, up), ""


def in_head(cwd, path):
    """Does the last commit hold it (a file or a folder)?"""
    rc, out = _git(cwd, "ls-tree", "--name-only", "HEAD", "--", path)
    return rc == 0 and bool(out)


def commits_of(cwd, path, n=20):
    """(short id, author time, message, paths) of the last n commits on HEAD that touched the path, newest first."""
    out = []
    for sha in _git(cwd, "log", "-%d" % n, "--format=%h", "--", *_lit([path]))[1].split():
        rc, text = _git(cwd, "show", "-z", "--no-renames", "--name-only", "--format=%at%n%B", sha)
        head, _, names = text.partition("\0")
        when, _, msg = head.partition("\n")
        if rc == 0 and when.isdigit():
            out.append((sha, int(when), msg, [p for p in names.lstrip("\n").split("\0") if p]))
    return out


def add(cwd, paths):
    """git add -A of the paths; git's own error is the caller's to see. No paths: nothing to add."""
    if not paths:
        return True
    return _git(cwd, "add", "-A", "--", *_lit(paths), out=False, err=True)[0] == 0


def commit(cwd, msg, paths, trailer=None):
    """git commit -q of only these paths, the trailer as its own paragraph. No paths: refused
    (git commit -- with none would commit everything staged)."""
    if not paths:
        return False
    m = ["-m", msg] + (["-m", trailer] if trailer else [])
    return _git(cwd, "commit", "-q", *m, "--", *_lit(paths), out=False, err=True)[0] == 0


def push(cwd, contributor=False):
    """git push -q (a contributor: -u origin HEAD, its own branch); False when it failed."""
    args = ["push", "-q", "-u", "origin", "HEAD"] if contributor else ["push", "-q"]
    return _git(cwd, *args)[0] == 0
