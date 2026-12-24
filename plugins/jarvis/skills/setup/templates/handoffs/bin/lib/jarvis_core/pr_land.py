"""jarvis pr: the user's one-word go-ahead for a reviewed pull request ("ship 12").

  jarvis pr reviewed <N> <full head SHA>   Jarvis read that exact commit and told the user about it
  jarvis pr ship <N> [--no-checks]         the user said to ship it: land that commit, or refuse

What lands is the commit that was reviewed, never whatever the PR holds by then: ship refuses a
moved head, and the merge itself names the commit (--match-head-commit), so a push in between
fails it. JARVIS_PR_LAND says how: merge, squash or rebase through gh, or project, for a repo
whose PRs land by steps of its own: ship then only checks the PR and saves the reviewed diff.

Records live in handoffs/.jarvis/pr/<host>/<owner>/<repo>/<N>. Every landing is in audit.log."""
import json
import os
import re
import subprocess
import time

from jarvis_core import Die, fsutil, logs, pr_watch, records, textio

USAGE = "usage: jarvis pr reviewed <N> <full head SHA> | jarvis pr ship <N> [--no-checks]"
LAND = ("merge", "squash", "rebase", "project")
FIELDS = "number,state,isDraft,headRefOid,mergeable,reviewDecision,statusCheckRollup"
VIEW_SEC = 30
LAND_SEC = 120
_FULL = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_NUM = re.compile(r"[1-9][0-9]{0,8}")


class Target:
    """The repo the PR commands act on: the poller's, whether or not polling is on."""

    def __init__(self, ctx):
        raw = ctx.config.raw
        self.gh = raw("JARVIS_GH_BIN", "gh") or "gh"
        if not pr_watch.valid_gh(self.gh):
            raise Die("JARVIS_GH_BIN=%s: give one executable name or path, not a command" % self.gh)
        name = (raw("JARVIS_PR_REPO", "") or "").strip()
        if name and pr_watch.parse_repo_override(name) is None:
            raise Die("JARVIS_PR_REPO=%s: give HOST/OWNER/REPO, e.g. github.com/octo/app" % name)
        self.repo, why = pr_watch.discover_repo(ctx, pr_watch.PrConfig(repo=name))
        if self.repo is None:
            raise Die(why)
        self.name = "%s/%s/%s" % (self.repo.host, self.repo.owner, self.repo.name)
        self.ctx = ctx

    def view(self, n):
        rc, out, code = pr_watch.run_gh([self.gh, "pr", "view", str(n), "--repo", self.name, "--json", FIELDS],
                                        self.ctx.root, VIEW_SEC)
        try:
            d = json.loads(out.decode("utf-8")) if rc == 0 and not code else None
        except ValueError:
            d = None
        if not isinstance(d, dict) or d.get("number") != n or not _FULL.fullmatch(str(d.get("headRefOid"))):
            raise Die("can't read PR %s#%d with gh (%s)" % (self.name, n, code or "exit %s" % rc))
        return d

    def folder(self):
        return os.path.join(self.ctx.state, "pr", *self.repo.canon.split("/"))

    def record(self, n):
        return os.path.join(self.folder(), str(n))


def _reviewed(t, n):
    try:
        lines = textio.read_lines(t.record(n))
    except OSError:
        return ""
    head = records.value_of(lines, "head") or ""
    return head if _FULL.fullmatch(head) else ""


def _checks(d):
    """pr_watch.checks_state of what `gh pr view` lists; check names are a stranger's text, so they are never shown."""
    out = []
    for c in d.get("statusCheckRollup") or []:
        if not isinstance(c, dict):
            return "WAIT"
        if c.get("__typename") == "StatusContext":
            s = str(c.get("state") or "").lower()
            out.append({"done": s not in ("", "pending", "expected"), "result": s})
        else:
            out.append({"done": c.get("status") == "COMPLETED", "result": str(c.get("conclusion") or "").lower()})
    return pr_watch.checks_state(out)


def blockers(d, head, how, no_checks):
    """Why this PR can't land now, each in plain words; empty when it can."""
    out = []
    if d["headRefOid"] != head:  # the rest may be about code nobody reviewed: only this matters
        return ["it changed since you reviewed it (reviewed %s, now %s): review what changed, tell the user, and ask again"
                % (head[:12], d["headRefOid"][:12])]
    if d.get("isDraft") and how != "project":
        out.append("it is a draft")
    if d.get("mergeable") != "MERGEABLE" and how != "project":
        out.append("it conflicts with its base branch" if d.get("mergeable") == "CONFLICTING"
                   else "GitHub hasn't worked out yet whether it merges cleanly: try again in a minute")
    if d.get("reviewDecision") == "CHANGES_REQUESTED":
        out.append("a reviewer asked for changes")
    if d.get("reviewDecision") == "REVIEW_REQUIRED" and how != "project":
        out.append("its base branch needs an approving review first")
    c = _checks(d)
    if c == "WAIT":
        out.append("its checks are still running")
    elif c == "FAILED":
        out.append("its checks failed")
    elif c == "NEEDS_APPROVAL":
        out.append("its checks need approval to run")
    elif c == "NONE" and not no_checks:
        out.append("it has no checks on GitHub: say so to the user, and pass --no-checks if they still want it")
    return out


def _run(argv, cwd):
    try:
        p = subprocess.run(argv, cwd=cwd, env=pr_watch.gh_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=LAND_SEC)
    except subprocess.TimeoutExpired:
        return None, b"", "no answer in %d seconds" % LAND_SEC
    except OSError as e:
        return 127, b"", e.strerror or str(e)
    err = " ".join(textio.decode(p.stderr).split())
    return p.returncode, p.stdout, "".join(ch for ch in err if ch.isprintable())[:300]


def cmd_reviewed(t, n, head):
    if not _FULL.fullmatch(head):
        raise Die("give the full commit you reviewed (40 or 64 hex digits), from gh pr view %d --json headRefOid" % n)
    d = t.view(n)
    if d.get("state") != "OPEN":
        raise Die("PR %s#%d is %s: nothing recorded" % (t.name, n, str(d.get("state")).lower()))
    if d["headRefOid"] != head:
        raise Die("PR %s#%d is at %s now, not %s: review the new commit first (nothing recorded)"
                  % (t.name, n, d["headRefOid"][:12], head[:12]))
    os.makedirs(t.folder(), mode=0o700, exist_ok=True)
    fsutil.atomic_replace(t.record(n), "repo: %s\nnumber: %d\nhead: %s\nat: %d\n" % (t.repo.canon, n, head, int(time.time())), 0o600)
    print("PR %s#%d reviewed at %s. The user can reply: ship %d" % (t.name, n, head[:12], n))
    return 0


def cmd_ship(t, n, no_checks):
    how = (t.ctx.config.raw("JARVIS_PR_LAND", "merge") or "merge").strip()
    if how not in LAND:
        raise Die("JARVIS_PR_LAND=%s: give one of %s (nothing landed)" % (how, ", ".join(LAND)))
    pr = "PR %s#%d" % (t.name, n)
    head = _reviewed(t, n)
    if not head:
        raise Die("%s has no recorded review: review it, run jarvis pr reviewed %d <head SHA>, and show the user what it does "
                  "before they decide (nothing landed)" % (pr, n))
    d = t.view(n)
    if d.get("state") != "OPEN":
        raise Die("%s is already %s (nothing landed)" % (pr, str(d.get("state")).lower()))
    why = blockers(d, head, how, no_checks)
    if why:
        raise Die("%s can't ship: %s (nothing landed)" % (pr, "; ".join(why)))
    target = "pr=%s#%d head=%s" % (t.repo.canon, n, head)
    if how == "project":
        rc, diff, err = _run([t.gh, "pr", "diff", str(n), "--repo", t.name], t.ctx.root)
        if rc != 0 or not diff:
            raise Die("%s: gh pr diff failed (%s): nothing landed" % (pr, err or "no diff"))
        if t.view(n)["headRefOid"] != head:  # the diff was read by number: it is the reviewed one only if the head held
            raise Die("%s changed while its diff was read: review it again (nothing landed)" % pr)
        patch = os.path.join(t.folder(), "%d-%s.patch" % (n, head[:12]))
        fsutil.atomic_replace(patch, diff, 0o600)
        logs.audit(t.ctx.state, "pr-cleared", "-", "", target, "cleared")
        print("%s is cleared to land at %s. Reviewed diff: %s" % (pr, head[:12], os.path.relpath(patch, t.ctx.root)))
        print("JARVIS_PR_LAND=project: land exactly that diff by this repo's own steps (handoffs/JARVIS.md). Nothing has landed yet.")
        return 0
    rc, _, err = _run([t.gh, "pr", "merge", str(n), "--repo", t.name, "--" + how, "--match-head-commit", head], t.ctx.root)
    try:
        state = t.view(n).get("state")  # what GitHub says counts, whatever gh's exit was
    except Die as e:
        logs.audit(t.ctx.state, "pr-ship", "-", "", target, "unknown")
        raise Die("%s: gh pr merge exited %s, then %s. It may have merged: look before trying again" % (pr, rc, e.msg))
    if state != "MERGED":
        logs.audit(t.ctx.state, "pr-ship", "-", "", target, "not-merged")
        raise Die("%s is not merged: %s" % (pr, err or ("GitHub accepted the request but hasn't merged it (a merge queue?): look again"
                                                        if rc == 0 else "gh exit %s" % rc)))
    logs.audit(t.ctx.state, "pr-ship", "-", "", target, "merged")
    try:
        os.unlink(t.record(n))
    except OSError:
        pass
    print("%s merged (%s) at %s. This checkout doesn't have it yet: git pull --ff-only when no worker is mid-edit." % (pr, how, head[:12]))
    return 0


def cmd_pr(ctx, args):
    if os.environ.get("JARVIS_ROLE") == "worker":
        raise Die("only Jarvis ships pull requests: put it in your handoff")
    if len(args) < 2 or args[0] not in ("reviewed", "ship"):
        raise Die(USAGE, 2)
    num = args[1][1:] if args[1].startswith("#") else args[1]
    if not _NUM.fullmatch(num):
        raise Die(USAGE, 2)
    if args[0] == "reviewed" and len(args) == 3:
        return cmd_reviewed(Target(ctx), int(num), args[2])
    if args[0] == "ship" and args[2:] in ([], ["--no-checks"]):
        return cmd_ship(Target(ctx), int(num), bool(args[2:]))
    raise Die(USAGE, 2)
