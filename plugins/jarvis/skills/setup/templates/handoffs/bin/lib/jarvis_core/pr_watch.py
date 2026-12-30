"""The watcher's opt-in GitHub PR poller (JARVIS_PR_POLL_MIN > 0): model-free, read-only,
cached `gh api` requests. Nothing here runs a model, fetches git objects or writes to GitHub.

  PrConfig / discover_repo     the seven settings and the repo they watch (local only)
  run_gh / parse_http          one bounded gh child: argv, no shell, capped output, reaped
  poll_checks                  whether the open PRs' checks finished, with what is left of the slice
  poll_slice                   one slice of a scan, on a copy of the state: <= 20 requests, <= 8 s
  load_state / apply_result    handoffs/.jarvis/pr-state.json, merged on the watcher's thread
  drain_outbox / retire_ids    outbox records into watch.pending, and out once delivered or acked
  pr_band                      the quota band PR wakes wait on, from cached readings only

A slice works on its own copy and returns it; watch.py merges it under watch.pending.lock
(apply_result), so the network never runs while that lock is held. Events are deliberately
summaries of ids and hashes: PR titles, bodies and comments never reach Jarvis's prompt."""
import contextlib
import copy
import errno
import hashlib
import json
import os
import re
import selectors
import subprocess
import time
from email.utils import parsedate_to_datetime

from jarvis_core import fsutil, logs, textio

STATE_FILE = "pr-state.json"
LOCK_FILE = "pr-poll.lock"
SCHEMA = 1
API_VERSION = "2026-03-10"
ACCEPT = "application/vnd.github+json"
MARKER = "<!-- jarvis:auto -->"
SLICE_SEC = 8.0            # the whole slice's HTTP work
SLICE_REQUESTS = 20        # serial requests per slice
HEADER_MAX = 1 << 20
BODY_MAX = 8 << 20
STDERR_MAX = 64 << 10
STATE_MAX = 64 << 20
BACKOFF_BASE = 60
BACKOFF_CAP = 3600
AUTH_BACKOFF = 900         # auth / forbidden / not found / no gh: at least 15 minutes
ACTOR_TTL = 86400          # the authenticated login is revalidated once a day
PRUNE_SEC = 30 * 86400     # closed PRs' baselines go after 30 days with nothing queued
KINDS = ("pr-waiting", "pr-opened", "pr-updated", "pr-comment", "pr-review-comment", "pr-review", "pr-checks")
FAMILIES = ("issue_comments", "review_comments", "reviews")
FAMILY_KIND = {"issue_comments": "pr-comment", "review_comments": "pr-review-comment", "reviews": "pr-review"}
OWN_KIND = {"issue_comments": "issue_comment", "review_comments": "review_comment", "reviews": "review"}
CHECKS_NONE_SEC = 1800     # a head with no check at all: looked at for this long, then left alone
CHECKS_SETTLE_SEC = 900    # a pass is looked at again for this long: a slower check may only start later
CHECKS_MAX_SEC = 86400     # unfinished or failed (it may be re-run): given up after a day on the same head
CHECKS_OFF_SEC = 86400     # gh's login may not read checks: asked again after a day
CHECK_STATES = ("WAIT", "NONE", "PASSED", "FAILED", "NEEDS_APPROVAL")
AUTH_CODES = ("auth", "forbidden", "not-found", "missing-gh")

_HOST = re.compile(r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?")
_SHA = re.compile(r"[0-9a-f]{7,64}")
_STATE_WORD = re.compile(r"[A-Z_]{1,32}")
_STATUS = re.compile(rb"HTTP/[0-9.]+ +([0-9]{3})(?: [^\r\n]*)?")
_LINK = re.compile(r'<([^<>\s]*)>\s*((?:;\s*[A-Za-z]+="?[^";,]*"?\s*)*)')
_INTV = re.compile(r"[0-9]{1,6}")


class Stop(Exception):
    """A slice ends here: code None is the budget spent (progress kept), else an error code."""

    def __init__(self, code=None, delay=0, deadline=0):
        Exception.__init__(self, code or "budget")
        self.code, self.delay, self.deadline = code, delay, deadline


def _h(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":"), ensure_ascii=False).encode("utf-8", "surrogatepass")).hexdigest()


# ---------------------------------------------------------------- config and repo

class PrConfig:
    """The PR settings, read once at the watcher's start; error says why polling stays off."""

    def __init__(self, poll_min=0, gh="gh", repo="", warm=60, cold=600, amber_min=30, ignore=(), error="", comment_cap=10, warning="",
                 checks=False):
        self.poll_min, self.gh, self.repo = poll_min, gh, repo
        self.comment_cap, self.warning = comment_cap, warning  # consecutive comment-only wakes per PR; 0 = no cap
        self.checks = checks  # alert when a PR's checks finish
        self.warm, self.cold, self.amber_min = warm, cold, amber_min
        self.ignore = frozenset(ignore)
        self.error = error

    @property
    def enabled(self):
        return self.poll_min > 0 and not self.error

    @classmethod
    def from_ctx(cls, ctx):
        raw = ctx.config.raw
        v = (raw("JARVIS_PR_POLL_MIN", "0") or "0").strip()
        if not _INTV.fullmatch(v) or int(v) > 1440:
            return cls(error="JARVIS_PR_POLL_MIN=%s: give whole minutes 0-1440 (0 = off)" % v)
        poll = int(v)
        if poll == 0:
            return cls()  # off: nothing else is read or checked

        def num(name, default, lo, hi):
            s = (raw(name, str(default)) or str(default)).strip()
            if not _INTV.fullmatch(s) or not lo <= int(s) <= hi:
                raise ValueError("%s=%s: give a whole number %d-%d" % (name, s, lo, hi))
            return int(s)
        try:
            warm = num("JARVIS_PR_WARM_SEC", 60, 0, 3600)
            cold = num("JARVIS_PR_COLD_SEC", 600, 0, 86400)
            amber = num("JARVIS_PR_AMBER_MIN", 30, 1, 1440)
            checks = num("JARVIS_PR_CHECKS", 1, 0, 1)
            if cold < warm:
                raise ValueError("JARVIS_PR_COLD_SEC=%d is below JARVIS_PR_WARM_SEC=%d" % (cold, warm))
            gh = raw("JARVIS_GH_BIN", "gh") or "gh"
            if not valid_gh(gh):
                raise ValueError("JARVIS_GH_BIN=%s: give one executable name or path, not a command" % gh)
            repo = (raw("JARVIS_PR_REPO", "") or "").strip()
            if repo and parse_repo_override(repo) is None:
                raise ValueError("JARVIS_PR_REPO=%s: give HOST/OWNER/REPO, e.g. github.com/octo/app" % repo)
            ignore = []
            for w in textio.words(raw("JARVIS_PR_IGNORE_AUTHORS", "") or ""):
                if not _LOGIN.fullmatch(w):
                    raise ValueError("JARVIS_PR_IGNORE_AUTHORS: %s is not a GitHub login" % w)
                ignore.append(w.lower())
        except ValueError as e:
            return cls(poll_min=poll, error=str(e))
        cap, warning = 10, ""
        try:
            cap = num("JARVIS_PR_MAX_COMMENT_WAKES", 10, 0, 100)
        except ValueError as e:  # a bad cap never turns polling off: it falls back to 10
            warning = "%s; using 10" % e
        return cls(poll, gh, repo, warm, cold, amber, ignore, comment_cap=cap, warning=warning, checks=checks == 1)


def valid_gh(gh):
    return bool(gh) and len(gh) <= 4096 and not any(c in gh for c in "\0\n\r\t ;&|`$<>()'\"\\*?") and not gh.startswith("-")


class Repo:
    """A validated HOST/OWNER/REPO: canon is its lowercase identity, api the Link base it trusts."""

    def __init__(self, host, owner, name):
        self.host, self.owner, self.name = host.lower(), owner, name
        self.canon = "%s/%s/%s" % (self.host, owner.lower(), name.lower())
        self.api_host = "api.github.com" if self.host == "github.com" else self.host
        self.api_prefix = "/" if self.host == "github.com" else "/api/v3/"
        self.path = "repos/%s/%s" % (owner, name)


def _repo(host, owner, name):
    if name.endswith(".git"):
        name = name[:-4]
    if not _HOST.fullmatch(host.lower()) or not _OWNER.fullmatch(owner) or not _REPO.fullmatch(name) or name in (".", ".."):
        return None
    return Repo(host, owner, name)


def parse_repo_override(text):
    parts = text.split("/")
    return _repo(*parts) if len(parts) == 3 else None


_SCP = re.compile(r"git@([^:/@]+):([^/]+)/([^/]+?)/?")
_URL = re.compile(r"(https|ssh|git)://(?:([^@/]*)@)?([^/:@]+)(?::[0-9]{1,5})?/([^/]+)/([^/]+?)/?")


def parse_remote(url):
    """An ordinary github.com origin as a Repo; None for credentials, extra path parts or another host."""
    url = url.strip()
    m = _SCP.fullmatch(url)
    if m:
        host, owner, name = m.groups()
    else:
        m = _URL.fullmatch(url)
        if not m:
            return None
        scheme, user, host, owner, name = m.groups()
        if user is not None and not (scheme == "ssh" and user == "git"):
            return None  # a token or password in the URL: never used, never stored
    if host.lower() != "github.com":
        return None
    return _repo(host, owner, name)


def discover_repo(ctx, conf, git=None):
    """(Repo, "") or (None, why): JARVIS_PR_REPO, else origin's URL read locally (no gh, no fetch)."""
    if conf.repo:
        return parse_repo_override(conf.repo), ""
    try:
        if git is not None:
            url = git()
        else:
            p = subprocess.run(["git", "remote", "get-url", "origin"], cwd=ctx.root, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
            url = textio.decode(p.stdout) if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        url = ""
    if not url.strip():
        return None, "no origin remote: set JARVIS_PR_REPO=HOST/OWNER/REPO"
    r = parse_remote(url)
    return (r, "") if r else (None, "origin is not an ordinary github.com repo: set JARVIS_PR_REPO=HOST/OWNER/REPO")


# ---------------------------------------------------------------- one gh request

def gh_env(env=None):
    e = dict(os.environ if env is None else env)
    for k in ("GH_DEBUG", "DEBUG", "GH_FORCE_TTY", "CLICOLOR_FORCE"):
        e.pop(k, None)
    e.update(GH_PROMPT_DISABLED="1", GH_PAGER="cat", PAGER="cat", NO_COLOR="1", GH_NO_UPDATE_NOTIFIER="1")
    return e


def run_gh(argv, cwd, timeout, env=None):
    """(rc, stdout bytes, error code or None). Reads both pipes with a hard cap; on timeout or
    overflow the gh child this call started is killed and reaped, nothing else."""
    try:
        p = subprocess.Popen(argv, cwd=cwd, env=gh_env(env), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        return None, b"", "missing-gh" if e.errno in (errno.ENOENT, errno.EACCES, errno.ENOTDIR) else "gh-failed"
    out, err_n, code = bytearray(), 0, None
    deadline = time.monotonic() + max(0.05, timeout)
    sel = selectors.DefaultSelector()
    sel.register(p.stdout, selectors.EVENT_READ, "out")
    sel.register(p.stderr, selectors.EVENT_READ, "err")
    try:
        while sel.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                code = "timeout"
                break
            for key, _ in sel.select(min(left, 0.5)):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                elif key.data == "out":
                    out += chunk
                    if len(out) > HEADER_MAX + BODY_MAX + 4096:
                        code = "too-large"
                else:
                    err_n += len(chunk)  # never kept: it can hold a request dump
                    if err_n > STDERR_MAX:
                        code = "too-large"
            if code:
                break
        if code is None:
            try:
                p.wait(max(0.05, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                code = "timeout"
    finally:
        sel.close()
        if p.poll() is None:
            with contextlib.suppress(OSError):
                p.kill()
        with contextlib.suppress(subprocess.SubprocessError):
            p.wait(5)
        for f in (p.stdout, p.stderr):
            with contextlib.suppress(OSError):
                f.close()
    return p.returncode, bytes(out), code


def parse_http(raw):
    """(status, {lower header: value}, body bytes) of the last response gh printed, or None.
    HTTP/1.1 and 2, CRLF or LF, and several header blocks (a 100 Continue, a redirect) all parse."""
    pos, last = 0, None
    while True:
        m = _STATUS.match(raw, pos)
        if not m:
            break
        end = -1
        for sep in (b"\r\n\r\n", b"\n\n"):
            i = raw.find(sep, m.start())
            if i != -1 and (end == -1 or i < end):
                end, slen = i, len(sep)
        if end == -1:
            head, nxt = raw[m.start():], len(raw)
        else:
            head, nxt = raw[m.start():end], end + slen
        if len(head) > HEADER_MAX:
            raise Stop("too-large")
        headers = {}
        for line in head.replace(b"\r\n", b"\n").split(b"\n")[1:]:
            k, sep, v = line.partition(b":")
            if sep and k.strip():
                name = k.strip().decode("latin-1").lower()
                val = v.strip().decode("latin-1")
                headers[name] = headers[name] + ", " + val if name in headers and name == "link" else val
        last = (int(m.group(1)), headers, nxt)
        pos = nxt
        if not _STATUS.match(raw, pos):
            break
    if last is None:
        return None
    status, headers, at = last
    body = raw[at:]
    if len(body) > BODY_MAX:
        raise Stop("too-large")
    return status, headers, body


def next_link(link, repo, endpoint):
    """The rel="next" target as a relative endpoint for gh, None when there's none. A link to
    another host, scheme, API base or resource raises Stop("bad-link"): gh's credentials never follow it."""
    if not link:
        return None
    for url, params in _LINK.findall(link):
        rels = re.findall(r'rel="?([^";]*)"?', params)
        if "next" not in " ".join(rels).split():
            continue
        m = re.fullmatch(r"https://([^/?#@]+)(/[^?#]*)(\?[^#]*)?", url)
        if not m or m.group(1).lower() != repo.api_host or not m.group(2).startswith(repo.api_prefix):
            raise Stop("bad-link")
        path = m.group(2)[len(repo.api_prefix):]
        want = endpoint.split("?", 1)[0]
        suffix = want[len(repo.path):]
        same = path.lower() == want.lower() or re.fullmatch(r"repositories/[0-9]+" + re.escape(suffix), path)
        query = (m.group(3) or "")
        if not same or not re.fullmatch(r"\?[A-Za-z0-9_=&%.,-]*", query or "?"):
            raise Stop("bad-link")
        return path + query
    return None


def _retry_after(headers, now):
    v = headers.get("retry-after", "").strip()
    if not v:
        return 0
    if v.isdigit():
        return min(int(v), 86400)
    try:
        return max(0, min(86400, int(parsedate_to_datetime(v).timestamp() - now)))
    except (TypeError, ValueError, IndexError, OverflowError):
        return 0


# ---------------------------------------------------------------- normalization

def _int_id(v):
    return v if type(v) is int and v > 0 else None


def _text(v):
    return v if isinstance(v, str) else "" if v is None else None


def _user(o):
    u = o.get("user")
    if u is None:
        return None, ""
    if not isinstance(u, dict):
        raise Stop("invalid-json")
    login = u.get("login") if isinstance(u.get("login"), str) else ""
    return _int_id(u.get("id")), login.lower()


def norm_pull(o):
    if not isinstance(o, dict):
        raise Stop("invalid-json")
    n, head, base = _int_id(o.get("number")), o.get("head"), o.get("base")
    up = o.get("updated_at")
    if n is None or not isinstance(up, str) or not isinstance(head, dict) or not isinstance(base, dict):
        raise Stop("invalid-json")
    sha = head.get("sha")
    title, body, ref = _text(o.get("title")), _text(o.get("body")), base.get("ref")
    if not isinstance(sha, str) or not _SHA.fullmatch(sha) or title is None or body is None or not isinstance(ref, str):
        raise Stop("invalid-json")
    draft = o.get("draft") is True
    return {"number": n, "updated_at": up, "head_sha": sha, "draft": draft,
            "material_hash": _h(title, body, ref, draft)[:32]}


def norm_comment(o):
    if not isinstance(o, dict):
        raise Stop("invalid-json")
    i, body, up = _int_id(o.get("id")), _text(o.get("body")), o.get("updated_at")
    if i is None or body is None or not isinstance(up, str):
        raise Stop("invalid-json")
    author, login = _user(o)
    return {"id": i, "updated_at": up, "fingerprint": _h(body, up)[:32], "author_id": author, "login": login,
            "marker": MARKER in body}


def norm_review(o):
    if not isinstance(o, dict):
        raise Stop("invalid-json")
    i, body, st = _int_id(o.get("id")), _text(o.get("body")), o.get("state")
    sub, commit = o.get("submitted_at"), o.get("commit_id")
    if i is None or body is None or not isinstance(st, str) or not _STATE_WORD.fullmatch(st) \
            or not (sub is None or isinstance(sub, str)) or not (commit is None or isinstance(commit, str)):
        raise Stop("invalid-json")
    author, login = _user(o)
    return {"id": i, "updated_at": sub or "", "state": st, "submitted_at": sub, "commit_id": commit,
            "fingerprint": _h(st, sub, _h(body), commit)[:32], "author_id": author, "login": login,
            "marker": MARKER in body}


def norm_user(o):
    if not isinstance(o, dict) or _int_id(o.get("id")) is None or not isinstance(o.get("login"), str):
        raise Stop("invalid-json")
    return {"id": o["id"], "login": o["login"]}


def norm_suites(o):
    """A commit's check suites, one {status, conclusion} each. A suite with no runs is an installed
    app that never reports here: it stays queued for ever, so it is left out."""
    suites = o.get("check_suites") if isinstance(o, dict) else None
    if not isinstance(suites, list):
        raise Stop("invalid-json")
    out = []
    for s in suites:
        if not isinstance(s, dict) or type(s.get("latest_check_runs_count", 0)) is not int:
            raise Stop("invalid-json")
        if s.get("latest_check_runs_count", 1) > 0:
            out.append({"done": s.get("status") == "completed", "result": str(s.get("conclusion") or "")})
    return out


def norm_status(o):
    """The older commit statuses, combined by GitHub, as one such entry; none when nothing reported."""
    if not isinstance(o, dict) or type(o.get("total_count")) is not int or not isinstance(o.get("state"), str):
        raise Stop("invalid-json")
    return [{"done": o["state"] != "pending", "result": o["state"]}] if o["total_count"] else []


def checks_state(entries):
    """WAIT while any is unfinished, else the worst of them; NONE when there are none."""
    if not entries:
        return "NONE"
    if not all(e["done"] for e in entries):
        return "WAIT"
    r = {e["result"] for e in entries}
    if r - {"success", "neutral", "skipped", "action_required"}:
        return "FAILED"  # failure, error, timed_out, cancelled, startup_failure, stale: none is a pass
    return "NEEDS_APPROVAL" if "action_required" in r else "PASSED"


WHOLE = {"user": lambda o: [norm_user(o)], "suites": norm_suites, "status": norm_status}  # one object, not a list
NORM = {"pulls": norm_pull, "issue_comments": norm_comment, "review_comments": norm_comment, "reviews": norm_review}


# ---------------------------------------------------------------- state

def state_path(state):
    return os.path.join(state, STATE_FILE)


def new_state(repo="", keep=None, catch_up=False):
    """catch_up: once its first scan is done, the PRs already open then are alerted (polling was just
    turned on for this repo). A reseed after a corrupt file or a new login stays quiet."""
    s = {"schema": SCHEMA, "revision": 0, "repo": repo, "actor": None, "seeded": False, "next_poll_at": 0,
         "retry_at": 0, "failures": 0, "last_success_at": 0, "last_error": None, "last_error_at": 0,
         "scan": None, "pages": {}, "prs": {}, "outbox": [], "own_ids": {}, "next_seq": 1, "catch_up": catch_up}
    if keep:  # a new repo or actor reseeds; what is queued, and the sequence, carry over
        s["outbox"], s["next_seq"], s["own_ids"] = keep.get("outbox", []), keep.get("next_seq", 1), keep.get("own_ids", {})
        s["revision"] = keep.get("revision", 0)
    return s


_ITEM_FIELDS = {"id": str, "seq": int, "repo": str, "number": int, "kind": str, "object_id": int, "revision": str,
                "first_at": int, "last_at": int, "head_sha": str, "count": int}


def valid_item(it):
    if not isinstance(it, dict):
        return False
    for k, t in _ITEM_FIELDS.items():
        v = it.get(k)
        if type(v) is not t:
            return False
    return it["kind"] in KINDS and re.fullmatch(r"[0-9a-f]{64}", it["id"]) is not None \
        and _repo_canon_ok(it["repo"]) and (it.get("state") is None or _STATE_WORD.fullmatch(str(it.get("state"))) is not None)


def _repo_canon_ok(canon):
    p = canon.split("/")
    return len(p) == 3 and _HOST.fullmatch(p[0]) is not None and _OWNER.fullmatch(p[1]) is not None and _REPO.fullmatch(p[2]) is not None


def valid_state(s):
    if not isinstance(s, dict) or s.get("schema") != SCHEMA or type(s.get("revision")) is not int:
        return False
    for k, t in (("pages", dict), ("prs", dict), ("outbox", list), ("own_ids", dict)):
        if not isinstance(s.get(k), t):
            return False
    for k in ("next_poll_at", "failures", "next_seq", "last_success_at"):
        if type(s.get(k)) is not int:
            return False
    for k in ("retry_at", "last_error_at"):  # older 2A files lack them; load_state defaults them
        if k in s and type(s[k]) is not int:
            return False
    if type(s.get("catch_up", False)) is not bool:  # newer than schema-1's first files
        return False
    for p in s["prs"].values():  # the comment-wake counters are newer than schema-1's first files
        if not isinstance(p, dict) or any(k in p and (type(p[k]) is not int or p[k] < 0)
                                          for k in ("comment_streak", "comment_suppressed")):
            return False
        if "checks" in p and not _valid_checks(p["checks"]):
            return False
    if type(s.get("checks_off", 0)) is not int:
        return False
    a = s.get("actor", False)
    if a is not None and not (isinstance(a, dict) and type(a.get("id")) is int and isinstance(a.get("login"), str)
                              and type(a.get("checked_at")) is int):
        return False
    return isinstance(s.get("repo"), str) and type(s.get("seeded")) is bool \
        and all(valid_item(i) for i in s["outbox"]) and (s.get("scan") is None or _valid_scan(s["scan"]))


def _valid_checks(c):
    return isinstance(c, dict) and isinstance(c.get("head"), str) and c.get("state") in CHECK_STATES \
        and type(c.get("since")) is int and type(c.get("looked")) is int and type(c.get("quiet")) is bool


_OBS_FIELDS = {"updated_at": str, "head_sha": str, "material_hash": str, "draft": bool}
_PART_FIELDS = ("id", "updated_at", "fingerprint", "author_id")


def _valid_obs(o):
    return isinstance(o, dict) and all(type(o.get(k)) is t for k, t in _OBS_FIELDS.items())


def _valid_queue(q):
    return isinstance(q, list) and all(isinstance(e, dict) and type(e.get("number")) is int and _valid_obs(e.get("obs"))
                                       for e in q)


def _valid_scan(sc):
    """The fields poll_slice, _list_done and _finish_detail index, with their types."""
    if not isinstance(sc, dict) or sc.get("phase") not in ("list", "detail") \
            or not (sc.get("list_next") is None or isinstance(sc.get("list_next"), str)):
        return False
    ln, base = sc.get("list_numbers"), sc.get("baseline_numbers")
    if not isinstance(ln, dict) or not all(_valid_obs(o) for o in ln.values()):
        return False
    if base is not None and not (isinstance(base, list) and all(type(n) is int for n in base)):
        return False
    if not _valid_queue(sc.get("detail_queue")) or ("failed" in sc and not _valid_queue(sc["failed"])):
        return False
    cur = sc.get("current_detail")
    if cur is None:
        return True
    if not _valid_queue([cur]) or type(cur.get("family")) is not int or not isinstance(cur.get("next"), str):
        return False
    part = cur.get("partial")
    return isinstance(part, dict) and all(isinstance(part.get(f), list) and all(
        isinstance(o, dict) and all(k in o for k in _PART_FIELDS) for o in part[f]) for f in FAMILIES)


def load_state(state, log=None):
    """The saved state, a fresh one when there is none; an unreadable or unknown-schema file is
    kept aside as pr-state.json.corrupt-<epoch> and the poller reseeds (no replay of old history)."""
    f = state_path(state)
    try:
        with open(f, "rb") as fh:
            data = fh.read(STATE_MAX + 1)
    except FileNotFoundError:
        return new_state(catch_up=True)
    except OSError:
        return None
    try:
        s = json.loads(data.decode("utf-8"))
        if len(data) <= STATE_MAX and valid_state(s):
            s.setdefault("retry_at", 0)
            s.setdefault("last_error_at", 0)
            return s
    except (ValueError, UnicodeDecodeError):
        pass
    bad = "%s.corrupt-%d" % (f, int(time.time()))
    with contextlib.suppress(OSError):
        os.replace(f, bad)
    if log:
        log("pr state %s was unreadable: kept as %s; the poller reseeds" % (STATE_FILE, os.path.basename(bad)))
    return new_state()


def full(st):
    """Near the 64 MiB bound: polling pauses (nothing is trimmed) until acks make room."""
    return len(json.dumps(st, separators=(",", ":"))) > STATE_MAX * 0.9


def save_state(state, s):
    s["revision"] = s.get("revision", 0) + 1
    os.makedirs(state, exist_ok=True)
    fsutil.atomic_replace(state_path(state), json.dumps(s, separators=(",", ":"), sort_keys=True) + "\n", 0o600)
    return s


def _stripped(s):
    s = dict(s)
    for k in ("outbox", "revision"):
        s.pop(k, None)
    return s


# ---------------------------------------------------------------- the slice

def list_endpoint(repo):
    return "%s/pulls?state=open&sort=created&direction=asc&per_page=100&page=1" % repo.path


def detail_endpoint(repo, family, n):
    if family == "issue_comments":
        return "%s/issues/%d/comments?per_page=100&page=1" % (repo.path, n)
    if family == "review_comments":
        return "%s/pulls/%d/comments?sort=created&direction=asc&per_page=100&page=1" % (repo.path, n)
    return "%s/pulls/%d/reviews?per_page=100&page=1" % (repo.path, n)


class Slice:
    """One bounded pass: serial requests, each given what is left of the slice's time."""

    def __init__(self, st, conf, repo, now, root, runner=None, clock=time.monotonic):
        self.st, self.conf, self.repo, self.now, self.root = st, conf, repo, now, root
        self.runner = runner or run_gh
        self.clock = clock
        self.t0 = clock()
        self.n = 0
        self.hint = 0
        self.items = []

    def page_key(self, endpoint):
        actor = (self.st.get("actor") or {}).get("id", 0)
        return "%s|%s|%s|%s" % (endpoint, API_VERSION, ACCEPT, actor)

    def get(self, endpoint, kind, number=0, key=None):
        """(objects, next endpoint) for one page, from a 200 or from the cache a 304 confirms."""
        left = SLICE_SEC - (self.clock() - self.t0)
        if self.n >= SLICE_REQUESTS or left <= 0.2:
            raise Stop()
        self.n += 1
        key = key or self.page_key(endpoint)
        cached = self.st["pages"].get(key)
        argv = [self.conf.gh, "api", "--hostname", self.repo.host, "--method", "GET", "--include",
                "--header", "Accept:" + ACCEPT, "--header", "X-GitHub-Api-Version:" + API_VERSION, endpoint]
        if cached and cached.get("etag") and "objects" in cached:
            argv += ["--header", "If-None-Match: " + cached["etag"]]
        rc, raw, code = self.runner(argv, self.root, left)
        if code:
            raise Stop(code)
        resp = parse_http(raw)
        if resp is None:
            raise Stop("gh-failed")
        status, headers, body = resp
        pi = headers.get("x-poll-interval", "")
        if pi.isdigit():
            self.hint = max(self.hint, min(int(pi), 86400))
        if status == 304:
            if not cached or "objects" not in cached:
                self.st["pages"].pop(key, None)
                raise Stop("stale-cache")
            nxt = next_link(headers.get("link"), self.repo, endpoint) if "link" in headers else cached.get("next")
            cached.update(next=nxt, fetched_at=self.now)
            return cached["objects"], nxt
        if status == 200:
            try:
                data = json.loads(body.decode("utf-8")) if body.strip() else None
            except (ValueError, UnicodeDecodeError):
                raise Stop("invalid-json")
            if kind in WHOLE:
                objs = WHOLE[kind](data)
            else:
                norm = NORM[kind]
                if not isinstance(data, list):
                    raise Stop("invalid-json")
                objs = [norm(o) for o in data]
            nxt = next_link(headers.get("link"), self.repo, endpoint)
            etag = headers.get("etag", "")
            if "\r" in etag or "\n" in etag or len(etag) > 512:
                etag = ""
            self.st["pages"][key] = {"etag": etag, "next": nxt, "objects": objs, "fetched_at": self.now,
                                     "number": number}
            return objs, nxt
        raise self.http_error(status, headers, body)

    def http_error(self, status, headers, body):
        ra = _retry_after(headers, self.now)
        if headers.get("x-ratelimit-remaining") == "0" and status in (403, 429):
            reset = headers.get("x-ratelimit-reset", "")
            deadline = int(reset) + 1 if reset.isdigit() else 0
            return Stop("rate-limit", max(ra, BACKOFF_BASE), deadline)
        if status == 429 or (status == 403 and (ra or b"secondary rate limit" in body[:4096].lower())):
            return Stop("rate-limit", max(ra, BACKOFF_BASE))
        if status == 401:
            return Stop("auth")
        if status == 403:
            return Stop("forbidden")
        if status == 404:
            return Stop("not-found")
        if status >= 500:
            return Stop("server", ra)
        return Stop("http-%d" % status, ra)

    def pages_of(self, first, kind, number=0):
        """Every page from first on, following each page's (or its cache's) next link."""
        out, ep, seen = [], first, set()
        while ep:
            if ep in seen:
                raise Stop("bad-link")
            seen.add(ep)
            objs, ep = self.get(ep, kind, number)
            out.extend(objs)
        return out


def _ignored(o, st, conf, family):
    actor = (st.get("actor") or {}).get("id")
    if actor and o.get("author_id") == actor and o.get("marker"):
        return True
    own = st["own_ids"].get("%s/%s/%d" % (st["repo"], OWN_KIND[family], o["id"]))
    if own is not None:
        return True
    return bool(o.get("login")) and o["login"] in conf.ignore


def _add_item(sl, number, kind, object_id, revision, head, count=1, state=None):
    st = sl.st
    it = {"id": _h(st["repo"], number, kind, object_id, revision), "seq": st["next_seq"], "repo": st["repo"],
          "number": number, "kind": kind, "object_id": object_id, "revision": revision, "first_at": sl.now,
          "last_at": sl.now, "head_sha": head, "count": count}
    if state:
        it["state"] = state
    st["next_seq"] += 1
    st["outbox"].append(it)
    sl.items.append(it)


def _finish_detail(sl, cur):
    """A PR whose three families are complete: its events against the old baseline, then the
    new baseline, in the same state the caller saves (events durable before baselines move)."""
    st, conf, n = sl.st, sl.conf, cur["number"]
    obs, part = cur["obs"], cur["partial"]
    key = str(n)
    prev = st["prs"].get(key)
    scan = st.get("scan") or {}
    emit = prev is not None or n not in (scan.get("baseline_numbers") or [])  # a baseline PR is learned quietly, once
    reopened = prev is not None and not prev.get("open", True)
    episode = (prev or {}).get("episode", 0) + (1 if prev is None or reopened else 0)
    new = {"updated_at": obs["updated_at"], "head_sha": obs["head_sha"], "material_hash": obs["material_hash"],
           "draft": obs["draft"], "open": True, "seeded": True, "last_seen_at": sl.now, "episode": episode,
           "closed_at": 0}
    for fam in FAMILIES:
        new[fam] = {}
        for o in part.get(fam, []):
            e = {"updated_at": o["updated_at"], "fingerprint": o["fingerprint"], "author_id": o["author_id"],
                 "ignored": _ignored(o, st, conf, fam)}
            if fam == "reviews":
                e.update(state=o["state"], submitted_at=o["submitted_at"], commit_id=o["commit_id"])
            new[fam][str(o["id"])] = e
    if prev is not None and prev.get("checks") and prev["checks"]["head"] == obs["head_sha"] and not reopened:
        new["checks"] = prev["checks"]
    elif emit and (prev is None or reopened or prev.get("head_sha") != obs["head_sha"]):
        new["checks"] = _new_checks(obs["head_sha"], sl.now)
    if emit and (prev is None or reopened):
        _add_item(sl, n, "pr-opened", n, _h("open", episode, obs["head_sha"])[:16], obs["head_sha"])
    elif emit:
        streak, suppressed = prev.get("comment_streak", 0), prev.get("comment_suppressed", 0)
        loud = False  # a PR update, reopen or submitted review lets comments wake again
        comments = []
        if prev.get("head_sha") != obs["head_sha"] or prev.get("material_hash") != obs["material_hash"]:
            _add_item(sl, n, "pr-updated", n, _h(obs["head_sha"], obs["material_hash"])[:16], obs["head_sha"])
            loud = True
        for fam in FAMILIES:
            old = prev.get(fam, {})
            changed = []
            for oid, e in sorted(new[fam].items(), key=lambda x: int(x[0])):
                if e["ignored"] or (old.get(oid) or {}).get("fingerprint") == e["fingerprint"]:
                    continue
                if fam == "reviews" and (e["state"] == "PENDING" or not e["submitted_at"]):
                    continue  # recorded, never a wake until submitted
                changed.append((int(oid), e))
            if not changed:
                continue
            if fam == "reviews":
                for oid, e in changed:  # each submitted review is its own summary: its state matters
                    _add_item(sl, n, "pr-review", oid, e["fingerprint"][:16], obs["head_sha"], state=e["state"])
                loud = True
            else:
                comments.append((fam, changed))
        if loud:
            streak = suppressed = 0  # this poll's comments ride along with it, uncounted
        if comments:
            if not loud and conf.comment_cap > 0 and streak >= conf.comment_cap:
                suppressed += len(comments)  # baselines still advance below: these never replay
            else:
                for fam, changed in comments:
                    rev = _h([(o, e["fingerprint"]) for o, e in changed])[:16]
                    _add_item(sl, n, FAMILY_KIND[fam], changed[-1][0], rev, obs["head_sha"], count=len(changed))
                if not loud:
                    streak += 1
        new["comment_streak"], new["comment_suppressed"] = streak, suppressed
    elif prev is not None:
        new["comment_streak"], new["comment_suppressed"] = prev.get("comment_streak", 0), prev.get("comment_suppressed", 0)
    st["prs"][key] = new


def _new_checks(head, now, quiet=False):
    """What is known of one head's checks. quiet: a PR first looked at long after it was opened (it was
    in the baseline): a result that is already in is recorded, not alerted."""
    return {"head": head, "state": "WAIT", "since": now, "looked": 0, "quiet": quiet}


def _checks_wanted(p, now):
    if not p.get("open"):
        return False
    c = p.get("checks")
    if c is None or c["head"] != p["head_sha"]:
        return True
    age = now - c["since"]
    if c["state"] == "PASSED":
        return age < CHECKS_SETTLE_SEC
    return c["state"] != "NONE" and age < CHECKS_MAX_SEC


def _drop_check_pages(st, keep):
    """Cached check answers go, but for the heads (keep) still being looked at."""
    for k in [k for k in st["pages"] if "/commits/" in k.split("|", 1)[0]]:
        if k.split("/commits/", 1)[1].split("/", 1)[0] not in keep:
            del st["pages"][k]


def poll_checks(sl):
    """The checks of open PRs whose result isn't in yet, the longest unlooked-at first, while the slice
    has requests left (Stop() when it has none). One pr-checks item per finished result."""
    st, now = sl.st, sl.now
    if now < st.get("checks_off", 0):
        return
    due = [int(k) for k, p in st["prs"].items() if _checks_wanted(p, now)]
    _drop_check_pages(st, {st["prs"][str(n)]["head_sha"] for n in due})
    for n in sorted(due, key=lambda n: ((st["prs"][str(n)].get("checks") or {}).get("looked", 0), n)):
        p = st["prs"][str(n)]
        c = p.get("checks")
        if c is None or c["head"] != p["head_sha"]:
            c = _new_checks(p["head_sha"], now, quiet=c is None)
        base = "%s/commits/%s/" % (sl.repo.path, c["head"])
        try:
            got = checks_state(sl.pages_of(base + "check-suites?per_page=100&page=1", "suites", n)
                               + sl.get(base + "status?per_page=1", "status", n)[0])  # the state counts them all: no paging
        except Stop as e:
            if e.code in ("forbidden", "not-found"):  # this login can't read checks: the rest of the poll is fine
                st["checks_off"] = now + CHECKS_OFF_SEC
                return
            if e.code is None or e.code in ("rate-limit", "timeout", "missing-gh", "auth"):
                raise
            if e.code != "http-422":  # shown in status; this PR waits its turn again, and PR polling itself doesn't back off
                p["checks"] = dict(c, looked=now)
                st["last_error"], st["last_error_at"] = "checks-" + e.code, now
                continue
            got = "NONE"  # 422: GitHub no longer has that commit
        old, quiet = c["state"], c["quiet"]
        if got == "NONE" and now - c["since"] < CHECKS_NONE_SEC:
            got = "WAIT"
        c = p["checks"] = dict(c, state=got, looked=now, quiet=False)
        if got in ("PASSED", "FAILED", "NEEDS_APPROVAL") and got != old and not quiet:
            _add_item(sl, n, "pr-checks", n, _h(c["head"], got)[:16], c["head"], state=got)


def _catch_up(sl, baseline):
    """The first scan of a repo polling was just turned on for: one alert per PR that was open when it
    began (less any seen closed since), all queued together so they arrive as one line. A PR whose
    detail failed (still in the next scan's baseline) gets its alert once it is learned."""
    st = sl.st
    for n in baseline:
        p = st["prs"].get(str(n))
        if p and p.get("open"):
            _add_item(sl, n, "pr-waiting", n, _h("waiting", p["head_sha"])[:16], p["head_sha"])
    st["catch_up"] = bool((st["scan"] or {}).get("baseline_numbers"))


def _list_done(sl, scan):
    """A complete open-list traversal: dirty PRs join the detail queue, vanished ones close."""
    st = sl.st
    listed = scan["list_numbers"]
    if not st["seeded"] and scan.get("baseline_numbers") is None:
        scan["baseline_numbers"] = sorted(int(k) for k in listed)
    queue = [q for q in scan["detail_queue"] if str(q["number"]) in listed]
    queued = {q["number"] for q in queue}
    for q in queue:
        q["obs"] = listed[str(q["number"])]
    for k in sorted(listed, key=int):
        obs, prev = listed[k], st["prs"].get(k)
        dirty = prev is None or not prev.get("open", True) or (prev["updated_at"], prev["head_sha"]) != (obs["updated_at"], obs["head_sha"])
        if dirty and int(k) not in queued:
            queue.append({"number": int(k), "obs": obs})
    for k, p in st["prs"].items():
        if p.get("open", True) and k not in listed:
            p["open"], p["closed_at"] = False, sl.now
    scan["detail_queue"] = queue
    scan["phase"], scan["list_next"] = "detail", None


def poll_slice(st, conf, repo, now, root, runner=None, clock=time.monotonic):
    """One due slice on st (the caller's copy): (st, new outbox items, Stop or None). Budget
    exhaustion is progress, not an error; a failed resource keeps its place for the next slice."""
    sl = Slice(st, conf, repo, now, root, runner, clock)
    err = None
    try:
        actor = st.get("actor")
        if not actor or now - actor.get("checked_at", 0) >= ACTOR_TTL or now < actor.get("checked_at", 0):
            objs, _ = sl.get("user", "user", key="user|%s|%s" % (API_VERSION, ACCEPT))
            who = objs[0]
            if actor and actor.get("id") != who["id"]:
                keep = new_state(st["repo"], st, catch_up=st.get("catch_up", False))
                keep["revision"] = st["revision"]
                st.clear()
                st.update(keep)
            st["actor"] = {"login": who["login"], "id": who["id"], "checked_at": now}
        scan = st.get("scan")
        if scan is None:
            scan = st["scan"] = {"phase": "list", "list_next": list_endpoint(repo), "list_numbers": {},
                                 "baseline_numbers": None, "detail_queue": [], "current_detail": None}
        while scan["phase"] == "list":
            ep = scan["list_next"] or list_endpoint(repo)
            objs, nxt = sl.get(ep, "pulls")
            for o in objs:  # a page that shifted under a mutation repeats a PR: the number dedups it
                scan["list_numbers"][str(o["number"])] = {k: o[k] for k in ("updated_at", "head_sha", "material_hash", "draft")}
            if nxt:
                scan["list_next"] = nxt
            else:
                _list_done(sl, scan)
        failed = scan.setdefault("failed", [])
        while scan["detail_queue"] or scan.get("current_detail"):
            cur = scan.get("current_detail")
            if cur is None:
                q = scan["detail_queue"].pop(0)
                cur = scan["current_detail"] = {"number": q["number"], "obs": q["obs"], "family": 0,
                                                "next": detail_endpoint(repo, FAMILIES[0], q["number"]),
                                                "partial": {f: [] for f in FAMILIES}}
            try:
                while cur["family"] < len(FAMILIES):
                    fam = FAMILIES[cur["family"]]
                    objs, nxt = sl.get(cur["next"], fam, cur["number"])
                    seen = {o["id"] for o in cur["partial"][fam]}
                    cur["partial"][fam].extend(o for o in objs if o["id"] not in seen)
                    if nxt:
                        cur["next"] = nxt
                    else:
                        cur["family"] += 1
                        if cur["family"] < len(FAMILIES):
                            cur["next"] = detail_endpoint(repo, FAMILIES[cur["family"]], cur["number"])
            except Stop as e:
                if e.code is None or e.code in ("rate-limit", "timeout", "missing-gh", "auth"):
                    raise  # the whole slice stops; this PR resumes at its cursor
                scan["current_detail"] = None  # this PR alone failed: retried after the others
                failed.append({"number": cur["number"], "obs": cur["obs"]})
                err = err or e
                continue
            _finish_detail(sl, cur)
            scan["current_detail"] = None
        baseline, late = scan.get("baseline_numbers") or [], {q["number"] for q in failed}
        st["scan"] = {"phase": "list", "list_next": list_endpoint(repo), "list_numbers": {},
                      "baseline_numbers": [n for n in baseline if n in late] or None,
                      "detail_queue": failed, "current_detail": None} if failed else None
        st["seeded"] = True  # a PR that keeps failing holds back only itself
        if st.get("catch_up"):
            _catch_up(sl, [n for n in baseline if n not in late])
        if err is None and not failed:
            st["failures"], st["last_error"], st["last_success_at"] = 0, None, now
        if conf.checks:
            poll_checks(sl)
    except Stop as e:
        if e.code is not None:
            err = e
    if err is not None:
        _backoff(st, conf, err, now)
    elif sl.hint:
        st["next_poll_at"] = max(st["next_poll_at"], now + sl.hint)
    return st, sl.items, err


def _backoff(st, conf, e, now):
    if e.code == "stale-cache":
        return  # the page is fetched unconditionally next slice; not a failure
    st["failures"] = st.get("failures", 0) + 1
    st["last_error"], st["last_error_at"] = e.code, now
    delay = max(conf.poll_min * 60, min(BACKOFF_CAP, BACKOFF_BASE * 2 ** (st["failures"] - 1)), e.delay)
    if e.code in AUTH_CODES:
        delay = max(delay, AUTH_BACKOFF)
    jitter = int(st["repo"] and _h(st["repo"])[:8] or "0", 16) / 0xFFFFFFFF * 0.1
    st["next_poll_at"] = max(st["next_poll_at"], now + int(delay * (1 + jitter)))
    if e.deadline:
        st["retry_at"] = max(st.get("retry_at", 0), e.deadline)


# ---------------------------------------------------------------- main-thread merge and inbox

def due(st, conf, now):
    """Is a slice due? A clock that went back never postpones a normal poll past its horizon,
    but a server's reset deadline is kept."""
    horizon = now + int(max(conf.poll_min * 60, BACKOFF_CAP) * 1.2) + 60
    if st["next_poll_at"] > horizon:
        st["next_poll_at"] = horizon
    return now >= st["next_poll_at"] and now >= st.get("retry_at", 0)


def coalesce(outbox, exposed):
    """Unexposed records per repo/PR/kind become one: the latest revision and head, the earliest
    arrival, the summed count. A record already in watch.pending never changes."""
    out, at = [], {}
    for it in outbox:
        if it["id"] in exposed or it["kind"] == "pr-review":
            out.append(it)
            continue
        k = (it["repo"], it["number"], it["kind"])
        if k in at:
            old = out[at[k]]
            merged = dict(it, first_at=min(old["first_at"], it["first_at"]), count=old["count"] + it["count"])
            merged["id"] = _h(it["repo"], it["number"], it["kind"], it["object_id"], it["revision"], "coalesced", old["id"])
            out[at[k]] = merged
        else:
            at[k] = len(out)
            out.append(it)
    return out


def prune(st, now, keep_numbers):
    for k in list(st["prs"]):
        p = st["prs"][k]
        if not p.get("open", True) and now - p.get("closed_at", now) >= PRUNE_SEC and int(k) not in keep_numbers:
            del st["prs"][k]
            for pk in [pk for pk, v in st["pages"].items() if v.get("number") == int(k)]:
                del st["pages"][pk]
    for k in [k for k, exp in st["own_ids"].items() if type(exp) is not int or exp < now]:
        del st["own_ids"][k]


def apply_result(fresh, result, exposed):
    """fresh: the state as saved now; result: (snapshot, slice state, new items). The slice's
    observations replace fresh's when fresh is the snapshot, or differs from it only in the
    outbox (an ack or a delivery retired records meanwhile); otherwise they are stale: None."""
    snap, st, items = result
    if fresh.get("revision") != snap.get("revision") and _stripped(fresh) != _stripped(snap):
        return None
    st = copy.deepcopy(st)
    snap_ids = {i["id"] for i in snap["outbox"]}
    retired = snap_ids - {i["id"] for i in fresh["outbox"]}
    st["outbox"] = [i for i in st["outbox"] if i["id"] not in retired]
    st["outbox"] = coalesce(st["outbox"], exposed)
    st["revision"] = fresh["revision"]
    return st


def drain_outbox(st, meta_items):
    """Outbox records not yet in watch.pending's PR metadata, in sequence order."""
    have = {i["id"] for i in meta_items}
    return [dict(i) for i in sorted(st["outbox"], key=lambda i: i["seq"]) if i["id"] not in have]


def retire_ids(state, ids):
    """Delivered or acked: those exact records leave the outbox (call under watch.pending.lock).
    False when the state can't be read or written, so the caller keeps watch.pending as it is."""
    if not ids or not os.path.isfile(state_path(state)):
        return True
    st = load_state(state)
    if st is None:
        return False
    keep = [i for i in st["outbox"] if i["id"] not in ids]
    if len(keep) == len(st["outbox"]):
        return True
    st["outbox"] = keep
    try:
        save_state(state, st)
    except OSError:
        return False
    return True


# ---------------------------------------------------------------- the PR gate's band

class PollLock:
    """pr-poll.lock: one slice at a time across every watcher of this checkout; never waits."""

    def __init__(self, state):
        self.path = os.path.join(state, LOCK_FILE)
        self.fd = None

    def acquire(self):
        import fcntl
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self.fd = fd
        return True

    def release(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


_PROVIDER = {}


def provider_module(ctx):
    """jarvis-provider.py, loaded once from beside bin/jarvis (as runs.telemetry_module loads its helper)."""
    if "mod" not in _PROVIDER:
        _PROVIDER["mod"] = None
        try:
            import importlib.util
            import sys
            sys.dont_write_bytecode = True
            spec = importlib.util.spec_from_file_location("jarvis_provider", os.path.join(ctx.lib, os.pardir, "jarvis-provider.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _PROVIDER["mod"] = mod
        except Exception:  # noqa: BLE001 (no reading is amber, never an error)
            pass
    return _PROVIDER["mod"]


def _worse(a, b):
    order = {"green": 0, "amber": 1, "red": 2}
    return a if order.get(a, 1) >= order.get(b, 1) else b


def agy_band(ctx, now):
    """Gemini's cached 5h/7d reading as a band: red when either window is fresh and red; amber
    when it is missing, stale, malformed or covers one window only. Never runs agy."""
    mod = provider_module(ctx)
    if mod is None:
        return "amber"
    try:
        q = mod.read_agy_quota(ctx.jhome, int(now * 1000))
        limits = {}
        for k, v in mod.AGY_LIMITS.items():
            s = ctx.config.raw("JARVIS_AGY_QUOTA_" + k.upper(), str(v)) or str(v)
            limits[k] = int(s) if re.fullmatch(r"[0-9]{1,3}", s) and int(s) <= 100 else v
        qb = mod.quota_band(q, limits)
    except Exception:  # noqa: BLE001
        return "amber"
    if qb is None:
        return "amber"
    if qb[0] == "red":
        return "red"
    if qb[0] == "green" and not (q.get("five_hour") and q.get("weekly")):
        return "amber"
    return qb[0]


def pr_band(ctx, br, now, caps_band, lead_agent):
    """The band PR-only wakes wait on: Claude's (caps.band, 2 s), worse with agy's quota for an
    agy Jarvis; a non-Claude Jarvis's recorded limit is red."""
    b = caps_band(br, timeout=2)
    if b not in ("green", "amber", "red"):
        b = "amber"
    lead = lead_agent(ctx)
    if lead != "claude" and os.path.isfile(os.path.join(ctx.state, "lead-limit")):
        return "red"
    if lead == "agy":
        b = _worse(b, agy_band(ctx, now))
    return b


def log_line(state, text):
    """A diagnostic in watch.log's own format (what = pr, the code as its kind)."""
    with contextlib.suppress(OSError):
        logs.watch_log(state, "pr", text)
