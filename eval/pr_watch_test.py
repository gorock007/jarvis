"""Offline tests of the watcher's opt-in GitHub PR poller (lib/jarvis_core/pr_watch.py), PR alerts
in watch.pending (watch_pending.py) and their wake rules, against a fake `gh` written into each
test's temp dir. It serves queued status/header/body fixtures, honours If-None-Match, logs its
argv, and can sleep or flood on demand. No real gh, GitHub, network, model, host or terminal.

  python3 -I -B eval/pr_watch_test.py -v

Every process a test starts (the fake gh is the only one) is reaped before the test ends.
"""
import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

HERE = Path(__file__).resolve().parent
TPL = HERE.parent / "plugins/jarvis/skills/setup/templates"
LIB = TPL / "handoffs/bin/lib"
sys.dont_write_bytecode = True
sys.path.insert(0, str(LIB))

from jarvis_core import Die, caps, cksum, context, pr_watch, watch, watch_pending  # noqa: E402

BASH = os.environ.get("CORE_TEST_BASH") or shutil.which("bash")
R = "repos/o/r"
LIST = R + "/pulls?state=open&sort=created&direction=asc&per_page=100&page=1"
LIST2 = R + "/pulls?state=open&sort=created&direction=asc&per_page=100&page=2"
CANON = "github.com/o/r"
T0 = "2026-12-01T00:00:00Z"


def ic(n):
    return R + "/issues/%d/comments?per_page=100&page=1" % n


def rc(n):
    return R + "/pulls/%d/comments?sort=created&direction=asc&per_page=100&page=1" % n


def rv(n):
    return R + "/pulls/%d/reviews?per_page=100&page=1" % n


def sha(n):
    return hashlib.sha1(str(n).encode()).hexdigest()


def pull(n, head=None, updated=T0, title="title", body="body", base="main", draft=False):
    return {"number": n, "updated_at": updated, "head": {"sha": head or sha(n)}, "base": {"ref": base},
            "title": title, "body": body, "draft": draft, "url": "https://api.github.com/x"}


def comment(i, body="hello", uid=2, login="alice", updated=T0):
    return {"id": i, "body": body, "updated_at": updated, "user": {"id": uid, "login": login}}


def review(i, state="COMMENTED", body="", uid=2, login="alice", submitted=T0, commit=None):
    return {"id": i, "state": state, "body": body, "submitted_at": submitted, "commit_id": commit or sha(i),
            "user": {"id": uid, "login": login}}


A, C = "a" * 40, "c" * 40


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


FAKE_GH = r'''#!%(py)s -IS
import json, os, sys, time
D = %(dir)r
argv = sys.argv[1:]
hdrs, ep, i = [], None, 0
while i < len(argv):
    a = argv[i]
    if a in ("--hostname", "--method", "--header"):
        if a == "--header":
            hdrs.append(argv[i + 1])
        i += 2
        continue
    if a != "api" and not a.startswith("-"):
        ep = a
    i += 1
inm = next((h.split(":", 1)[1].strip() for h in hdrs if h.lower().startswith("if-none-match:")), None)
with open(os.path.join(D, "calls.log"), "a") as f:
    f.write(json.dumps({"argv": argv, "ep": ep, "inm": inm, "pid": os.getpid(), "debug": "GH_DEBUG" in os.environ,
                        "prompt": os.environ.get("GH_PROMPT_DISABLED"), "pager": os.environ.get("GH_PAGER"),
                        "stdin_tty": os.isatty(0)}) + "\n")
fx_path = os.path.join(D, "gh.json")
with open(fx_path) as f:
    fx = json.load(f)
q = fx["queue"].get(ep)
if q:
    r = q.pop(0)
    with open(fx_path, "w") as f:
        json.dump(fx, f)
else:
    r = fx["res"].get(ep, {"status": 404, "body": {"message": "Not Found"}})
if r.get("sleep"):
    time.sleep(r["sleep"])
out = sys.stdout.buffer
if r.get("flood"):
    out.write(b"HTTP/2.0 200 OK\r\n\r\n")
    for _ in range(r["flood"]):
        out.write(b"x" * 65536)
    out.flush()
    sys.exit(0)
if "raw" in r:
    out.write(r["raw"].encode())
    sys.exit(r.get("rc", 0))
status, nl = r.get("status", 200), r.get("nl", "\r\n")
headers = list(r.get("headers", {}).items())
etag = r.get("etag")
if etag:
    headers.append(("ETag", etag))
if etag and inm == etag:
    status = 304
text = r.get("pre", "") + "%%s %%d X%%s" %% (r.get("proto", "HTTP/2.0"), status, nl) + "".join("%%s: %%s%%s" %% (k, v, nl) for k, v in headers) + nl
body = "" if status == 304 and "text" not in r else (r["text"] if "text" in r else json.dumps(r.get("body")))
out.write((text + body).encode())
sys.exit(r.get("rc", 0 if status < 300 else 1))
'''


class FakeGH:
    """A fake gh in dir: fixtures in gh.json (res: endpoint -> response; queue: one-shot responses
    served first), every call appended to calls.log."""

    def __init__(self, d):
        self.dir = d
        self.path = os.path.join(d, "gh")
        os.makedirs(d, exist_ok=True)
        write(self.path, FAKE_GH % {"py": sys.executable, "dir": d})
        os.chmod(self.path, 0o755)
        self.fx = {"res": {}, "queue": {}}
        self.set("user", {"login": "jarvis-bot", "id": 1})

    def save(self):
        with open(os.path.join(self.dir, "gh.json"), "w") as fh:
            json.dump(self.fx, fh)

    def load(self):
        """What the fake left (it pops its queue): every change starts from the file."""
        with contextlib.suppress(FileNotFoundError):
            with open(os.path.join(self.dir, "gh.json")) as fh:
                self.fx = json.load(fh)

    def set(self, ep, body=None, etag=True, headers=None, status=200, **kw):
        r = {"status": status, "body": body, "headers": dict(headers or {})}
        if etag is True:
            etag = '"%s"' % hashlib.sha256(json.dumps([body, headers], sort_keys=True).encode()).hexdigest()[:12]
        if etag:
            r["etag"] = etag
        r.update(kw)
        self.load()
        self.fx["res"][ep] = r
        self.save()

    def queue(self, ep, *resps):
        self.load()
        self.fx["queue"].setdefault(ep, []).extend(resps)
        self.save()

    def repo(self, prs, comments=None, rcomments=None, reviews=None):
        """The open list and every listed PR's three detail families (empty unless given)."""
        self.set(LIST, prs)
        for p in prs:
            n = p["number"]
            self.set(ic(n), (comments or {}).get(n, []))
            self.set(rc(n), (rcomments or {}).get(n, []))
            self.set(rv(n), (reviews or {}).get(n, []))

    def calls(self):
        try:
            with open(os.path.join(self.dir, "calls.log")) as fh:
                return [json.loads(x) for x in fh]
        except FileNotFoundError:
            return []

    def eps(self):
        return [c["ep"] for c in self.calls()]

    def clear(self):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(os.path.join(self.dir, "calls.log"))


def make_ctx(root, **config):
    cfg = {"JARVIS_STALL_MIN": "15", "JARVIS_BUSY_STALL_MIN": "45", "JARVIS_BATCH_SEC": "0", "JARVIS_IDLE_MIN": "55",
           "JARVIS_WAKE_VERIFY_SEC": "0", "JARVIS_WATCH_SEC": "60", "JARVIS_FASTPATH": ""}
    cfg.update(config)
    return context.Context(root, os.path.realpath(root), "handoffs/OPEN.md", "fakeh", "lead", "", os.path.join(root, "jh"),
                           os.path.join(root, "cc"), BASH, os.path.join(root, "handoffs/bin/jarvis"), root, str(LIB), [],
                           context.Config(cfg))


class Temp(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="pr-watch-test."))
        self.root = os.path.join(self.tmp, "repo")
        self.state = os.path.join(self.root, "handoffs/.jarvis")
        os.makedirs(self.state)
        os.makedirs(os.path.join(self.root, "jh"))
        self.gh = FakeGH(os.path.join(self.tmp, "gh"))
        self.now = 1_800_000_000
        # this machine's real load and leftover selftest servers stay out of the tick
        quiet = unittest.mock.patch.object(watch.machine, "watch_events", return_value=[])
        quiet.start()
        self.addCleanup(quiet.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------- config and repo

class ConfigTest(Temp):
    def conf(self, **kv):
        return pr_watch.PrConfig.from_ctx(make_ctx(self.root, **kv))

    def test_default_and_zero_are_off(self):
        for kv in ({}, {"JARVIS_PR_POLL_MIN": "0"}, {"JARVIS_PR_POLL_MIN": ""}):
            c = self.conf(**kv)
            self.assertFalse(c.enabled)
            self.assertEqual(c.error, "")
        c = self.conf(JARVIS_PR_POLL_MIN="0", JARVIS_PR_WARM_SEC="junk", JARVIS_GH_BIN="rm -rf /")
        self.assertEqual((c.enabled, c.error), (False, ""), "off: the other keys aren't even read")

    def test_malformed(self):
        bad = [{"JARVIS_PR_POLL_MIN": "abc"}, {"JARVIS_PR_POLL_MIN": "-1"}, {"JARVIS_PR_POLL_MIN": "1441"},
               {"JARVIS_PR_POLL_MIN": "5", "JARVIS_PR_WARM_SEC": "x"},
               {"JARVIS_PR_POLL_MIN": "5", "JARVIS_PR_WARM_SEC": "700", "JARVIS_PR_COLD_SEC": "600"},
               {"JARVIS_PR_POLL_MIN": "5", "JARVIS_PR_AMBER_MIN": "0"},
               {"JARVIS_PR_POLL_MIN": "5", "JARVIS_GH_BIN": "gh --repo x"},
               {"JARVIS_PR_POLL_MIN": "5", "JARVIS_GH_BIN": "gh;id"},
               {"JARVIS_PR_POLL_MIN": "5", "JARVIS_GH_BIN": "-gh"},
               {"JARVIS_PR_POLL_MIN": "5", "JARVIS_PR_REPO": "o/r"},
               {"JARVIS_PR_POLL_MIN": "5", "JARVIS_PR_REPO": "github.com/o/r/extra"},
               {"JARVIS_PR_POLL_MIN": "5", "JARVIS_PR_REPO": "github.com/o$/r"},
               {"JARVIS_PR_POLL_MIN": "5", "JARVIS_PR_IGNORE_AUTHORS": "ok bad!login"}]
        for kv in bad:
            c = self.conf(**kv)
            self.assertFalse(c.enabled, kv)
            self.assertTrue(c.error, kv)

    def test_valid(self):
        c = self.conf(JARVIS_PR_POLL_MIN="5", JARVIS_GH_BIN="/opt/bin/gh", JARVIS_PR_REPO="ghe.example.com/Org/App",
                      JARVIS_PR_WARM_SEC="30", JARVIS_PR_COLD_SEC="900", JARVIS_PR_AMBER_MIN="45",
                      JARVIS_PR_IGNORE_AUTHORS="Dependabot[bot]  Renovate")
        self.assertTrue(c.enabled)
        self.assertEqual((c.poll_min, c.gh, c.repo, c.warm, c.cold, c.amber_min), (5, "/opt/bin/gh", "ghe.example.com/Org/App", 30, 900, 45))
        self.assertEqual(c.ignore, {"dependabot[bot]", "renovate"})

    def test_checks_setting(self):
        self.assertTrue(self.conf(JARVIS_PR_POLL_MIN="5").checks, "on with polling")
        self.assertFalse(self.conf(JARVIS_PR_POLL_MIN="5", JARVIS_PR_CHECKS="0").checks)
        self.assertIn("JARVIS_PR_CHECKS", self.conf(JARVIS_PR_POLL_MIN="5", JARVIS_PR_CHECKS="yes").error)

    def test_comment_cap_setting(self):
        for kv, want in (({}, 10), ({"JARVIS_PR_MAX_COMMENT_WAKES": "0"}, 0), ({"JARVIS_PR_MAX_COMMENT_WAKES": "100"}, 100),
                         ({"JARVIS_PR_MAX_COMMENT_WAKES": "x"}, 10), ({"JARVIS_PR_MAX_COMMENT_WAKES": "101"}, 10),
                         ({"JARVIS_PR_MAX_COMMENT_WAKES": "-1"}, 10)):
            c = self.conf(JARVIS_PR_POLL_MIN="5", **kv)
            self.assertEqual((c.comment_cap, c.error, c.enabled), (want, "", True), kv)
            self.assertEqual(bool(c.warning), kv.get("JARVIS_PR_MAX_COMMENT_WAKES") in ("x", "101", "-1"), kv)

    def test_remotes(self):
        ok = {"https://github.com/Octo/App.git": "github.com/octo/app", "https://github.com/octo/app": "github.com/octo/app",
              "git@github.com:Octo/my.repo.git": "github.com/octo/my.repo", "ssh://git@github.com/o/r.git": CANON,
              "https://GitHub.com/o/r/": CANON}
        for url, canon in ok.items():
            r = pr_watch.parse_remote(url)
            self.assertIsNotNone(r, url)
            self.assertEqual(r.canon, canon)
            self.assertEqual((r.api_host, r.api_prefix), ("api.github.com", "/"))
        for url in ("https://user:tok@github.com/o/r.git", "https://x-access-token@github.com/o/r", "ssh://bob@github.com/o/r",
                    "https://gitlab.com/o/r.git", "git@gitlab.com:o/r.git", "https://github.com/o/r/tree/main",
                    "https://github.com/o", "https://github.com/o/..", "file:///srv/o/r.git", "/srv/o/r.git",
                    "https://github.com/o r/x", "https://github.com/o/r;id"):
            self.assertIsNone(pr_watch.parse_remote(url), url)
        r = pr_watch.parse_repo_override("ghe.example.com/Org/App")
        self.assertEqual((r.canon, r.api_host, r.api_prefix, r.path), ("ghe.example.com/org/app", "ghe.example.com", "/api/v3/", "repos/Org/App"))

    def test_discover_locally(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        ctx = make_ctx(self.root, JARVIS_PR_POLL_MIN="5")
        conf = pr_watch.PrConfig.from_ctx(ctx)
        self.assertEqual(pr_watch.discover_repo(ctx, conf)[0], None, "no origin")
        subprocess.run(["git", "-C", self.root, "remote", "add", "origin", "https://github.com/Octo/App.git"], check=True)
        self.assertEqual(pr_watch.discover_repo(ctx, conf)[0].canon, "github.com/octo/app")
        subprocess.run(["git", "-C", self.root, "remote", "set-url", "origin", "git@gitlab.com:o/r.git"], check=True)
        r, why = pr_watch.discover_repo(ctx, conf)
        self.assertIsNone(r)
        self.assertIn("JARVIS_PR_REPO", why)
        conf = pr_watch.PrConfig.from_ctx(make_ctx(self.root, JARVIS_PR_POLL_MIN="5", JARVIS_PR_REPO="github.com/Up/Stream"))
        self.assertEqual(pr_watch.discover_repo(ctx, conf)[0].canon, "github.com/up/stream", "a fork's upstream: the override wins")


# ---------------------------------------------------------------- HTTP

class HttpTest(unittest.TestCase):
    def test_parse(self):
        s, h, b = pr_watch.parse_http(b"HTTP/1.1 200 OK\r\nETag: W/\"abc\"\r\nX-Poll-Interval: 60\r\n\r\n[1]")
        self.assertEqual((s, h, b), (200, {"etag": 'W/"abc"', "x-poll-interval": "60"}, b"[1]"))
        s, h, b = pr_watch.parse_http(b"HTTP/2.0 304 Not Modified\netag: \"x\"\n\n")
        self.assertEqual((s, h["etag"], b), (304, '"x"', b""))
        s, h, b = pr_watch.parse_http(b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nLiNk: <a>\r\nlink: <b>\r\n\r\n{}")
        self.assertEqual((s, h["link"], b), (200, "<a>, <b>", b"{}"), "the final block; header names any case")
        self.assertIsNone(pr_watch.parse_http(b"gh: not found\n"))
        with self.assertRaises(pr_watch.Stop) as e:
            pr_watch.parse_http(b"HTTP/1.1 200 OK\r\nX: " + b"a" * (pr_watch.HEADER_MAX + 1) + b"\r\n\r\n")
        self.assertEqual(e.exception.code, "too-large")

    def test_links(self):
        gh, ghe = pr_watch.parse_repo_override(CANON), pr_watch.parse_repo_override("ghe.example.com/O/R")
        link = '<https://api.github.com/repos/o/r/pulls?state=open&page=2>; rel="next", <https://api.github.com/repos/o/r/pulls?page=9>; rel="last"'
        self.assertEqual(pr_watch.next_link(link, gh, LIST), "repos/o/r/pulls?state=open&page=2")
        self.assertEqual(pr_watch.next_link('<https://api.github.com/repositories/42/pulls?page=2>; rel="next"', gh, LIST),
                         "repositories/42/pulls?page=2", "GitHub's numeric-id form of the same resource")
        self.assertIsNone(pr_watch.next_link('<https://api.github.com/repos/o/r/pulls?page=1>; rel="prev"', gh, LIST))
        self.assertEqual(pr_watch.next_link('<https://ghe.example.com/api/v3/repos/O/R/issues/3/comments?page=2>; rel="next"', ghe,
                                            "repos/O/R/issues/3/comments?per_page=100&page=1"), "repos/O/R/issues/3/comments?page=2")
        for bad in ('<https://evil.example/repos/o/r/pulls?page=2>; rel="next"', '<http://api.github.com/repos/o/r/pulls?page=2>; rel="next"',
                    '<https://api.github.com/repos/o/other/pulls?page=2>; rel="next"', '<https://api.github.com/repos/o/r/issues?page=2>; rel="next"',
                    '<https://api.github.com/repos/o/r/pulls?page=2&x=$(id)>; rel="next"', '<https://user@api.github.com/repos/o/r/pulls>; rel="next"'):
            with self.assertRaises(pr_watch.Stop, msg=bad) as e:
                pr_watch.next_link(bad, gh, LIST)
            self.assertEqual(e.exception.code, "bad-link")
        with self.assertRaises(pr_watch.Stop):
            pr_watch.next_link('<https://api.github.com/api/v3/repos/o/r/pulls?page=2>; rel="next"', ghe, LIST)

    def test_retry_after(self):
        self.assertEqual(pr_watch._retry_after({"retry-after": "120"}, 0), 120)
        self.assertEqual(pr_watch._retry_after({"retry-after": "Thu, 01 Jan 1970 00:10:00 GMT"}, 0), 600)
        self.assertEqual(pr_watch._retry_after({"retry-after": "soon"}, 0), 0)


# ---------------------------------------------------------------- one slice against the fake gh

class SliceBase(Temp):
    def setUp(self):
        Temp.setUp(self)
        self.conf = pr_watch.PrConfig(poll_min=5, gh=self.gh.path)
        self.repo = pr_watch.parse_repo_override(CANON)
        self.st = pr_watch.new_state(CANON)

    def slice(self, now=None, conf=None):
        """A due slice, then the save/load round trip a restart would see."""
        self.st, items, err = pr_watch.poll_slice(self.st, conf or self.conf, self.repo, now or self.now, self.root)
        self.st = json.loads(json.dumps(self.st))
        self.assertTrue(pr_watch.valid_state(self.st))
        return items, err

    def seed(self, prs, **kw):
        self.gh.repo(prs, **kw)
        items, err = self.slice()
        self.assertEqual((items, err), ([], None))
        self.assertTrue(self.st["seeded"])
        self.gh.clear()

    def kinds(self, items):
        return [(i["number"], i["kind"]) for i in items]


class SliceTest(SliceBase):
    def test_exact_argv_and_etag_round_trip(self):
        self.gh.repo([pull(1)])
        self.gh.set("user", {"login": "jarvis-bot", "id": 1}, etag='W/"u1"')
        self.slice()
        calls = self.gh.calls()
        prefix = [self.gh.path, "api", "--hostname", "github.com", "--method", "GET", "--include",
                  "--header", "Accept:application/vnd.github+json", "--header", "X-GitHub-Api-Version:2026-03-10"]
        self.assertEqual([[self.gh.path] + c["argv"] for c in calls],
                         [prefix + [ep] for ep in ("user", LIST, ic(1), rc(1), rv(1))], "no --paginate, --cache or --jq; serial")
        self.assertTrue(all(c["prompt"] == "1" and c["pager"] == "cat" and not c["debug"] and not c["stdin_tty"] for c in calls))
        self.gh.clear()
        self.st["next_poll_at"] = 0
        items, err = self.slice(self.now + 600)
        self.assertEqual((items, err), ([], None))
        calls = self.gh.calls()
        self.assertEqual([c["ep"] for c in calls], [LIST], "within a day the actor isn't re-asked; an unchanged list skips details")
        self.assertEqual(calls[0]["argv"][-2:], ["--header", "If-None-Match: " + self.gh.fx["res"][LIST]["etag"]])
        self.gh.clear()
        self.slice(self.now + pr_watch.ACTOR_TTL + 1)
        self.assertEqual(self.gh.calls()[0]["inm"], 'W/"u1"', "the weak ETag, byte for byte, once a day")

    def test_304_needs_a_cache_and_no_json(self):
        self.seed([pull(1)])
        # a 304 whose body isn't JSON: never decoded
        self.gh.queue(LIST, {"status": 304, "text": "not json", "etag": None, "headers": {}})
        self.assertEqual(self.slice(), ([], None))
        key = next(k for k in self.st["pages"] if k.startswith(LIST + "|"))
        del self.st["pages"][key]["objects"]
        self.gh.clear()
        items, err = self.slice()
        self.assertEqual(self.gh.calls()[0]["inm"], None, "no representation: no If-None-Match")
        self.assertEqual(err, None)
        self.gh.queue(LIST, {"status": 304, "headers": {}})
        self.st["pages"].pop(key, None)
        items, err = self.slice()
        self.assertEqual(err.code, "stale-cache")
        self.assertEqual(self.st["failures"], 0, "a 304 with nothing cached is retried unconditionally, not a failure")
        self.assertNotIn(key, self.st["pages"])

    def test_missing_etag_and_malformed_json(self):
        self.gh.repo([pull(1)])
        self.gh.set(LIST, [pull(1)], etag=None)
        self.slice()
        self.gh.clear()
        self.slice()
        self.assertIsNone(self.gh.calls()[0]["inm"], "a page without an ETag is fetched unconditionally next time")
        key = next(k for k in self.st["pages"] if k.startswith(LIST + "|"))
        good = copy.deepcopy(self.st["pages"][key])
        self.gh.queue(LIST, {"status": 200, "text": "[{not json", "headers": {}})
        items, err = self.slice()
        self.assertEqual(err.code, "invalid-json")
        self.assertEqual(self.st["pages"][key], good, "a good cached representation is never replaced by malformed JSON")
        self.gh.queue(LIST, {"status": 200, "body": [{"number": "1"}], "headers": {}})
        self.assertEqual(self.slice()[1].code, "invalid-json", "typed fields are checked")

    def test_header_formats(self):
        self.gh.repo([pull(1)])
        self.gh.set(LIST, [pull(1)], etag='"e1"', nl="\n", proto="HTTP/1.1", pre="HTTP/1.1 100 Continue\n\n")
        self.assertEqual(self.slice(), ([], None))
        self.gh.clear()
        self.slice()
        self.assertEqual(self.gh.calls()[0]["inm"], '"e1"')

    def test_first_seed_then_new_pr(self):
        self.seed([pull(1), pull(2)], comments={1: [comment(10), comment(11)]}, reviews={2: [review(20, "APPROVED")]})
        self.assertEqual(sorted(self.st["prs"]), ["1", "2"])
        self.gh.repo([pull(1), pull(2), pull(3)], comments={1: [comment(10), comment(11)], 3: [comment(30), comment(31)]},
                     reviews={2: [review(20, "APPROVED")], 3: [review(32, "APPROVED")]})
        items, err = self.slice()
        self.assertEqual(self.kinds(items), [(3, "pr-opened")], "a new PR wakes once: its history is part of the opening")
        self.assertEqual(items[0]["head_sha"], sha(3))
        self.st["next_poll_at"] = 0
        self.assertEqual(self.slice(), ([], None), "and never again")

    def test_restart_mid_seed_resumes(self):
        self.gh.repo([pull(n) for n in range(1, 5)], comments={2: [comment(5)]})
        with unittest.mock.patch.object(pr_watch, "SLICE_REQUESTS", 3):
            seen = []
            for _ in range(8):
                items, err = self.slice()
                self.assertEqual((items, err), ([], None))
                seen.append(self.st["seeded"])
                if self.st["seeded"]:
                    break
        self.assertEqual(seen[-1], True)
        self.assertGreater(len(seen), 3, "the seed took several slices, each resuming at its cursor")
        self.assertEqual(sorted(self.st["prs"]), ["1", "2", "3", "4"])
        self.assertEqual(self.gh.eps().count(LIST), 1, "the list wasn't restarted")

    def test_incomplete_state_is_kept_aside(self):
        self.gh.repo([pull(n) for n in range(1, 4)], comments={2: [comment(5)]})
        with unittest.mock.patch.object(pr_watch, "SLICE_REQUESTS", 3):
            for _ in range(8):
                self.slice()
                if (self.st["scan"] or {}).get("current_detail") and self.st["scan"]["current_detail"]["partial"]["issue_comments"]:
                    break
        good = self.st
        self.assertIsNotNone(good["scan"]["current_detail"], "a slice that stopped mid-PR")
        old = copy.deepcopy(good)
        del old["retry_at"], old["last_error_at"]
        self.assertTrue(pr_watch.valid_state(old), "older 2A files lack retry_at and last_error_at")

        def bad(f):
            s = copy.deepcopy(good)
            f(s)
            return s
        cur = lambda s: s["scan"]["current_detail"]  # noqa: E731
        broken = [bad(lambda s: s.pop("seeded")), bad(lambda s: s.update(seeded="yes")), bad(lambda s: s.pop("actor")),
                  bad(lambda s: s.update(actor="me")), bad(lambda s: s["actor"].pop("checked_at")),
                  bad(lambda s: s["actor"].update(id="7")), bad(lambda s: s.update(retry_at="soon")),
                  bad(lambda s: s.update(last_error_at=None)), bad(lambda s: s["scan"].update(phase="done")),
                  bad(lambda s: s["scan"].pop("list_numbers")), bad(lambda s: s["scan"].update(list_next=3)),
                  bad(lambda s: s["scan"].update(baseline_numbers=["1"])), bad(lambda s: s["scan"].pop("detail_queue")),
                  bad(lambda s: s["scan"].update(failed=[{"number": 1}])),
                  bad(lambda s: next(iter(s["scan"]["list_numbers"].values())).pop("head_sha")),
                  bad(lambda s: cur(s).pop("family")), bad(lambda s: cur(s).update(next=None)), bad(lambda s: cur(s).pop("obs")),
                  bad(lambda s: cur(s)["partial"].pop("reviews")),
                  bad(lambda s: cur(s)["partial"]["issue_comments"][0].pop("fingerprint"))]
        for s in broken:
            self.assertFalse(pr_watch.valid_state(s))
        write(pr_watch.state_path(self.state), json.dumps(broken[0]))
        st = pr_watch.load_state(self.state)
        self.assertEqual((st["seeded"], st["scan"]), (False, None), "reseeded")
        self.assertTrue([n for n in os.listdir(self.state) if n.startswith("pr-state.json.corrupt-")], "kept aside")

    def test_catch_up_on_open_prs(self):
        self.st = pr_watch.new_state(CANON, catch_up=True)
        self.gh.repo([pull(1), pull(2), pull(3)], comments={2: [comment(5)]})
        with unittest.mock.patch.object(pr_watch, "SLICE_REQUESTS", 3):
            self.assertEqual(self.slice(), ([], None))
            self.gh.repo([pull(1), pull(3), pull(4)])  # 2 closed and 4 opened while the first scan runs
            got = []
            for _ in range(12):
                self.st["next_poll_at"] = 0
                items, err = self.slice()
                self.assertIsNone(err)
                self.assertTrue(self.st["seeded"] or not items, "nothing before the whole scan is done")
                got += self.kinds(items)
        self.assertEqual([n for n, k in got if k == "pr-waiting"], [1, 2, 3], "every PR of the baseline, once")
        self.assertEqual([x for x in got if x[1] != "pr-waiting"], [(4, "pr-opened")], "a later one is new, not waiting")
        self.assertFalse(self.st["catch_up"])

    def test_first_scan_with_a_pr_that_keeps_failing(self):
        """#2's comments can't be read: #1's alerts and checks go on, and #2 is announced once it is learned."""
        conf = pr_watch.PrConfig(poll_min=5, gh=self.gh.path, checks=True)
        self.st = pr_watch.new_state(CANON, catch_up=True)
        at = lambda i: "2026-12-0%dT00:00:00Z" % i  # noqa: E731

        def poll(i, prs=(1, 2), broken=True):
            self.gh.repo([pull(n, updated=at(i) if n == 1 else T0) for n in prs], comments={1: [comment(j) for j in range(1, i)]})
            self.gh.set(R + "/commits/%s/check-suites?per_page=100&page=1" % sha(1), suites("success" if i > 2 else None))
            self.gh.set(R + "/commits/%s/status?per_page=1" % sha(1), {"state": "pending", "total_count": 0, "statuses": []})
            if broken:
                self.gh.set(ic(2), {}, status=500)
            self.st["next_poll_at"] = 0
            items, err = self.slice(conf=conf)
            self.assertEqual(err and err.code, "server" if broken else None)
            return self.kinds(items)

        self.assertEqual(poll(1), [(1, "pr-waiting")])
        self.assertEqual((self.st["seeded"], self.st["scan"]["baseline_numbers"]), (True, [2]))
        self.assertEqual(poll(2), [(1, "pr-comment")])
        self.assertEqual(poll(3), [(1, "pr-comment"), (1, "pr-checks")])
        self.assertEqual(self.st["last_error"], "server", "status still says so")
        saved = copy.deepcopy(self.st)
        self.assertEqual(poll(3, broken=False), [(2, "pr-waiting")], "learned: already open, not opened")
        self.assertEqual((self.st["catch_up"], self.st["scan"], self.st["last_error"]), (False, None, None))
        self.st = copy.deepcopy(saved)
        self.assertEqual(poll(3, prs=(1,), broken=False), [], "or it closed, never read")
        self.assertEqual((self.st["catch_up"], self.st["scan"]), (False, None))
        self.st = dict(saved, catch_up=False)  # a quiet reseed stays quiet for a late one too
        self.assertEqual(poll(3, broken=False), [])

    def test_catch_up_is_for_a_new_repo_only(self):
        self.assertTrue(pr_watch.load_state(self.state)["catch_up"], "no state yet: polling was just turned on")
        write(pr_watch.state_path(self.state), "{garbage")
        self.assertFalse(pr_watch.load_state(self.state)["catch_up"], "a corrupt file: a quiet reseed")
        self.assertTrue(pr_watch.valid_state({k: v for k, v in self.st.items() if k != "catch_up"}), "older files lack it")
        self.assertFalse(pr_watch.valid_state(dict(self.st, catch_up="yes")))
        self.st = pr_watch.new_state(CANON, catch_up=True)
        self.gh.repo([])
        self.assertEqual(self.slice(), ([], None), "no open PRs: no alert")

    def test_new_pr_during_seed_wakes(self):
        self.gh.repo([pull(1), pull(2)])
        with unittest.mock.patch.object(pr_watch, "SLICE_REQUESTS", 3):
            self.slice()  # user, list, and PR 1's first family
            self.assertEqual(self.st["scan"]["baseline_numbers"], [1, 2])
            self.gh.repo([pull(1), pull(2), pull(3)])
            for _ in range(3):
                self.assertEqual(self.slice()[0], [])
        self.assertTrue(self.st["seeded"])
        items, err = self.slice()
        self.assertEqual(self.kinds(items), [(3, "pr-opened")], "first seen after the baseline list: new")

    def test_detail_changes(self):
        self.seed([pull(1)], comments={1: [comment(10)]}, rcomments={1: [comment(40)]},
                  reviews={1: [review(20, "PENDING", submitted=None)]})
        cases = [
            ("new comment", dict(comments={1: [comment(10), comment(11)]}), [(1, "pr-comment")]),
            ("edited comment", dict(comments={1: [comment(10), comment(11, "edited", updated="2026-12-02T00:00:00Z")]}), [(1, "pr-comment")]),
            ("deleted comment", dict(comments={1: [comment(10)]}), []),
            ("new review comment", dict(comments={1: [comment(10)]}, rcomments={1: [comment(40), comment(41)]}), [(1, "pr-review-comment")]),
            ("pending review submitted", dict(comments={1: [comment(10)]}, rcomments={1: [comment(40), comment(41)]},
                                              reviews={1: [review(20, "CHANGES_REQUESTED", "fix it")]}), [(1, "pr-review")]),
            ("blank approval", dict(comments={1: [comment(10)]}, rcomments={1: [comment(40), comment(41)]},
                                    reviews={1: [review(20, "CHANGES_REQUESTED", "fix it"), review(21, "APPROVED")]}), [(1, "pr-review")]),
            ("dismissed", dict(comments={1: [comment(10)]}, rcomments={1: [comment(40), comment(41)]},
                               reviews={1: [review(20, "DISMISSED", "fix it"), review(21, "APPROVED")]}), [(1, "pr-review")]),
        ]
        for i, (what, fam, want) in enumerate(cases):
            self.gh.repo([pull(1, updated="2026-12-0%dT00:00:00Z" % (i + 2))], **fam)
            items, err = self.slice()
            self.assertEqual((self.kinds(items), err), (want, None), what)
        self.assertEqual([i["state"] for i in items], ["DISMISSED"])
        pending = [review(20, "DISMISSED", "fix it"), review(21, "APPROVED"), review(22, "PENDING", "draft", submitted=None)]
        self.gh.repo([pull(1, updated="2026-12-20T00:00:00Z")], comments={1: [comment(10)]}, rcomments={1: [comment(40), comment(41)]},
                     reviews={1: pending})
        self.assertEqual(self.slice()[0], [], "a pending review is recorded, never a wake")
        self.assertIn("22", self.st["prs"]["1"]["reviews"])

    def comment_wake(self, i, pr=1, **kw):
        """One poll where PR 1 gains comment i (and nothing else); the wake kinds it makes."""
        n = len(self.comments)
        self.comments.append(comment(i))
        self.gh.repo([pull(pr, updated="2027-01-%02dT00:00:00Z" % (n + 1), **kw)], comments={pr: list(self.comments)})
        self.st["next_poll_at"] = 0
        items, err = self.slice()
        self.assertIsNone(err)
        return self.kinds(items)

    def test_comment_wake_cap(self):
        self.seed([pull(1)])
        self.comments = []
        for i in range(10):
            self.assertEqual(self.comment_wake(100 + i), [(1, "pr-comment")], "wake %d" % (i + 1))
        self.assertEqual(self.st["prs"]["1"]["comment_streak"], 10)
        for i in range(3):
            self.assertEqual(self.comment_wake(200 + i), [], "held back")
        pr = self.st["prs"]["1"]
        self.assertEqual((pr["comment_streak"], pr["comment_suppressed"]), (10, 3))
        self.assertEqual(len(pr["issue_comments"]), 13, "baselines advance past the suppressed comments")
        self.assertNotIn("hello", json.dumps(self.st), "never a comment body in state")
        # a push resets it, and the suppressed comments never replay
        self.comments.append(comment(300))
        self.gh.repo([pull(1, updated="2027-02-01T00:00:00Z", head=sha("new"))], comments={1: list(self.comments)})
        self.st["next_poll_at"] = 0
        self.assertEqual(self.kinds(self.slice()[0]), [(1, "pr-updated"), (1, "pr-comment")])
        self.assertEqual(self.st["prs"]["1"]["comment_streak"], 0)
        self.assertEqual(self.st["prs"]["1"]["comment_suppressed"], 0)
        self.assertEqual(self.comment_wake(301, head=sha("new")), [(1, "pr-comment")])

    def test_comment_cap_resets(self):
        for what in ("review", "reopen"):
            self.setUp()
            self.seed([pull(1)])
            self.comments = []
            for i in range(11):
                self.comment_wake(100 + i)
            self.assertEqual(self.st["prs"]["1"]["comment_suppressed"], 1)
            if what == "review":
                self.gh.repo([pull(1, updated="2027-03-01T00:00:00Z")], comments={1: list(self.comments)},
                             reviews={1: [review(50, "APPROVED")]})
                self.st["next_poll_at"] = 0
                self.assertEqual(self.kinds(self.slice()[0]), [(1, "pr-review")])
            else:
                self.gh.repo([pull(2)])
                self.st["next_poll_at"] = 0
                self.slice()
                self.gh.repo([pull(1, updated="2027-03-01T00:00:00Z")], comments={1: list(self.comments)})
                self.st["next_poll_at"] = 0
                self.assertEqual(self.kinds(self.slice()[0]), [(1, "pr-opened")])
            self.assertEqual((self.st["prs"]["1"].get("comment_streak", 0), self.st["prs"]["1"].get("comment_suppressed", 0)), (0, 0), what)
            self.assertEqual(self.comment_wake(400), [(1, "pr-comment")], what)

    def test_comment_cap_off_and_state_compat(self):
        self.seed([pull(1)])
        self.comments = []
        self.conf = pr_watch.PrConfig(poll_min=5, gh=self.gh.path, comment_cap=0)
        for i in range(15):
            self.assertEqual(self.comment_wake(100 + i), [(1, "pr-comment")])
        old = copy.deepcopy(self.st)
        for k in ("comment_streak", "comment_suppressed"):
            del old["prs"]["1"][k]
        self.assertTrue(pr_watch.valid_state(old), "schema-1 files from before the cap load")
        for k, v in (("comment_streak", -1), ("comment_suppressed", "3"), ("comment_streak", True)):
            bad = copy.deepcopy(self.st)
            bad["prs"]["1"][k] = v
            self.assertFalse(pr_watch.valid_state(bad), (k, v))

    def test_metadata_and_head(self):
        self.seed([pull(1)])
        kw = {}
        for i, (what, change) in enumerate([("title", dict(title="new")), ("body", dict(body="new")), ("base", dict(base="dev")),
                                            ("draft", dict(draft=True)), ("head", dict(head=sha("pushed")))]):
            kw.update(change)
            self.gh.repo([pull(1, updated="2026-12-1%dT00:00:00Z" % i, **kw)])
            items, err = self.slice()
            self.assertEqual(self.kinds(items), [(1, "pr-updated")], what)
        self.gh.repo([pull(1, updated="2026-12-30T00:00:00Z", head=sha("pushed"), draft=True, body="new", base="dev", title="new")])
        self.assertEqual(self.slice()[0], [], "a changed updated_at alone is no wake")

    def test_unchanged_freshness_is_a_known_limit(self):
        self.seed([pull(1)])
        self.gh.repo([pull(1)], comments={1: [comment(10)]})
        self.assertEqual(self.slice()[0], [], "same (updated_at, head): details aren't fetched (best-effort snapshots)")
        self.assertNotIn(ic(1), self.gh.eps())

    def test_self_loop(self):
        mark = "review done " + pr_watch.MARKER
        self.seed([pull(1)])
        conf = pr_watch.PrConfig(poll_min=5, gh=self.gh.path, ignore=["renovate"])
        steps = [
            ("own marked comment", [comment(10, mark, uid=1, login="jarvis-bot")], [], []),
            ("own unmarked comment (a human on the same account)", [comment(11, "by hand", uid=1, login="jarvis-bot")], [], [(1, "pr-comment")]),
            ("someone else's copied marker", [comment(12, mark, uid=3, login="mallory")], [], [(1, "pr-comment")]),
            ("ignored author", [comment(13, "bump", uid=4, login="Renovate")], [], []),
            ("own marked inline comment", [], [comment(50, mark, uid=1, login="jarvis-bot")], []),
            ("own unmarked inline reply under a marked review", [], [comment(51, "nit", uid=1, login="jarvis-bot")], [(1, "pr-review-comment")]),
        ]
        cs, rcs = [], []
        for i, (what, c, r, want) in enumerate(steps):
            cs, rcs = cs + c, rcs + r
            self.gh.repo([pull(1, updated="2026-12-1%dT00:00:00Z" % i)], comments={1: cs}, rcomments={1: rcs})
            self.assertEqual(self.kinds(self.slice(conf=conf)[0]), want, what)
        self.st["own_ids"]["%s/issue_comment/14" % CANON] = self.now + 3600
        cs = cs + [comment(14, "recorded", uid=1)]
        self.gh.repo([pull(1, updated="2026-12-20T00:00:00Z")], comments={1: cs}, rcomments={1: rcs})
        self.assertEqual(self.slice(conf=conf)[0], [], "an own id recorded by the lead")
        self.gh.repo([pull(1, updated="2026-12-21T00:00:00Z")], comments={1: cs}, rcomments={1: rcs},
                     reviews={1: [review(60, "COMMENTED", mark, uid=1)]})
        self.assertEqual(self.slice(conf=conf)[0], [], "an own marked review: no review wake, no fallback pr-updated")
        self.gh.repo([pull(1, updated="2026-12-22T00:00:00Z", head=sha("own push"))], comments={1: cs}, rcomments={1: rcs},
                     reviews={1: [review(60, "COMMENTED", mark, uid=1)]})
        self.assertEqual(self.kinds(self.slice(conf=conf)[0]), [(1, "pr-updated")], "an own push is a new head: one review chance")
        self.assertEqual(self.slice(conf=conf)[0], [])

    def test_pages(self):
        p2 = '<https://api.github.com/repos/o/r/pulls?state=open&sort=created&direction=asc&per_page=100&page=2>; rel="next"'
        self.gh.repo([pull(1), pull(2)])
        self.gh.set(LIST, [pull(1), pull(2)], headers={"Link": p2})
        self.gh.set(LIST2, [pull(2), pull(3)])  # 2 again: the page shifted under a mutation
        for n in (3,):
            self.gh.set(ic(n), [])
            self.gh.set(rc(n), [])
            self.gh.set(rv(n), [])
        self.assertEqual(self.slice(), ([], None))
        self.assertEqual(sorted(self.st["prs"]), ["1", "2", "3"])
        self.gh.clear()
        self.gh.set(LIST2, [pull(2), pull(3, updated="2026-12-05T00:00:00Z")])
        self.gh.set(ic(3), [comment(9)])
        items, err = self.slice()
        self.assertEqual(self.gh.calls()[0]["inm"], self.gh.fx["res"][LIST]["etag"])
        self.assertIn(LIST2, self.gh.eps(), "page 1's 304 isn't proof that page 2 is unchanged")
        self.assertEqual(self.kinds(items), [(3, "pr-comment")])

    def test_partial_scan_never_closes(self):
        p2 = '<https://api.github.com/repos/o/r/pulls?state=open&sort=created&direction=asc&per_page=100&page=2>; rel="next"'
        self.gh.repo([pull(1), pull(2)])
        self.gh.set(LIST, [pull(1)], headers={"Link": p2})
        self.gh.set(LIST2, [pull(2)])
        self.slice()
        self.gh.queue(LIST2, {"status": 502, "headers": {}})
        items, err = self.slice()
        self.assertEqual(err.code, "server")
        self.assertTrue(self.st["prs"]["2"]["open"], "a failed page closes nothing")
        self.gh.set(LIST, [pull(1)], headers={"Link": '<https://evil.example/repos/o/r/pulls?page=2>; rel="next"'})
        self.assertEqual(self.st["scan"]["list_next"], LIST2, "the failed page keeps the list's cursor")
        self.st["scan"] = None  # a fresh traversal, from page 1
        items, err = self.slice()
        self.assertEqual(err.code, "bad-link")
        self.assertNotIn("evil.example", " ".join(" ".join(c["argv"]) for c in self.gh.calls()), "no request to a Link's foreign host")
        self.assertTrue(self.st["prs"]["2"]["open"])

    def test_detail_failure_survives_list_304(self):
        self.seed([pull(1), pull(2)])
        self.gh.repo([pull(1, updated="2026-12-05T00:00:00Z"), pull(2, updated="2026-12-05T00:00:00Z")],
                     comments={1: [comment(10)], 2: [comment(20)]})
        self.gh.queue(ic(1), {"status": 500, "headers": {}})
        items, err = self.slice()
        self.assertEqual((self.kinds(items), err.code), ([(2, "pr-comment")], "server"), "one PR's failure doesn't cost the others")
        self.assertEqual([q["number"] for q in self.st["scan"]["detail_queue"]], [1])
        self.gh.clear()
        items, err = self.slice()
        self.assertEqual(self.gh.calls()[0]["inm"], self.gh.fx["res"][LIST]["etag"], "the list answers 304")
        self.assertEqual((self.kinds(items), err), ([(1, "pr-comment")], None), "the dirty PR is still fetched")
        self.assertEqual((self.st["failures"], self.st["last_error"], self.st["scan"]), (0, None, None))

    def test_large_history_cursor(self):
        nxt = lambda p: '<https://api.github.com/repos/o/r/issues/1/comments?per_page=100&page=%d>; rel="next"' % p  # noqa: E731
        self.seed([pull(1)])
        self.gh.repo([pull(1, updated="2026-12-05T00:00:00Z")])
        for p in range(1, 7):
            ep = R + "/issues/1/comments?per_page=100&page=%d" % p
            self.gh.set(ep, [comment(100 + p)], headers={"Link": nxt(p + 1)} if p < 6 else {})
        with unittest.mock.patch.object(pr_watch, "SLICE_REQUESTS", 3):
            got = []
            for _ in range(6):
                items, err = self.slice()
                self.assertIsNone(err)
                got += items
                if self.st["scan"] is None:
                    break
        self.assertEqual(self.kinds(got), [(1, "pr-comment")])
        self.assertEqual((got[0]["count"], got[0]["object_id"]), (6, 106), "every page, one summary")
        self.assertEqual(self.gh.eps().count(LIST), 1, "the cursor advanced; nothing restarted")

    def test_close_and_reopen(self):
        self.seed([pull(1), pull(2)])
        self.gh.repo([pull(2)])
        self.assertEqual(self.slice()[0], [], "no closed/merged wake")
        self.assertFalse(self.st["prs"]["1"]["open"])
        self.gh.repo([pull(1, updated="2026-12-09T00:00:00Z"), pull(2)])
        items, _ = self.slice()
        self.assertEqual(self.kinds(items), [(1, "pr-opened")])
        first = items[0]["id"]
        self.gh.repo([pull(2)])
        self.slice()
        self.gh.repo([pull(1, updated="2026-12-10T00:00:00Z"), pull(2)])
        items, _ = self.slice()
        self.assertEqual(self.kinds(items), [(1, "pr-opened")])
        self.assertNotEqual(items[0]["id"], first, "each open episode is its own alert")

    def test_actor_change_reseeds_quietly(self):
        self.seed([pull(1)])
        self.st["outbox"] = [{"id": "a" * 64, "seq": 1, "repo": CANON, "number": 1, "kind": "pr-comment", "object_id": 1,
                              "revision": "r", "first_at": 1, "last_at": 1, "head_sha": sha(1), "count": 1}]
        self.gh.set("user", {"login": "other", "id": 7})
        self.gh.repo([pull(1)], comments={1: [comment(10)]})
        items, err = self.slice(self.now + pr_watch.ACTOR_TTL)
        self.assertEqual((items, err), ([], None))
        self.assertEqual(self.st["actor"]["id"], 7)
        self.assertEqual(len(self.st["outbox"]), 1, "queued alerts stay")

    def test_no_secrets_kept(self):
        secret = "ghp_SECRETSECRETSECRET"
        self.gh.repo([pull(1, body=secret, title=secret)], comments={1: [comment(10, secret)]})
        self.slice()
        self.gh.queue(LIST, {"status": 401, "body": {"message": secret}, "headers": {}})
        self.st["next_poll_at"] = 0
        items, err = self.slice()
        self.assertEqual(err.code, "auth")
        self.assertNotIn(secret, json.dumps(self.st), "titles, bodies and error bodies never reach the state")



def suites(*results, idle=1):
    """A check-suites answer: a conclusion each (None = still running), and idle apps that never report."""
    out = [{"status": "completed" if r else "in_progress", "conclusion": r, "latest_check_runs_count": 2} for r in results]
    out += [{"status": "queued", "conclusion": None, "latest_check_runs_count": 0}] * idle
    return {"total_count": len(out), "check_suites": out}


class ChecksTest(SliceBase):
    def setUp(self):
        SliceBase.setUp(self)
        self.conf = pr_watch.PrConfig(poll_min=5, gh=self.gh.path, checks=True)

    def ep(self, head, what):
        return "repos/o/r/commits/%s/%s" % (head, {"suites": "check-suites?per_page=100&page=1", "status": "status?per_page=1"}[what])

    def checks(self, head, *results, status=("pending", 0)):
        self.gh.set(self.ep(head, "suites"), suites(*results))
        self.gh.set(self.ep(head, "status"), {"state": status[0], "total_count": status[1], "statuses": []})

    def poll(self, after=300):
        self.now += after
        self.st["next_poll_at"] = 0
        items, err = self.slice()
        self.assertIsNone(err)
        return [(i["number"], i["kind"], i.get("state")) for i in items if i["kind"] == "pr-checks"]

    def start(self, *heads, **kw):
        """Seeded with nothing open, then the PRs open with these heads."""
        self.seed([])
        self.gh.repo([pull(i + 1, head=h) for i, h in enumerate(heads)])

    def test_state_of_entries(self):
        e = lambda *r: [{"done": x is not None, "result": x or ""} for x in r]  # noqa: E731
        for rs, want in (((), "NONE"), (("success", None), "WAIT"), (("failure", None), "WAIT"), (("success", "neutral", "skipped"), "PASSED"),
                         (("success", "failure"), "FAILED"), (("cancelled",), "FAILED"), (("timed_out",), "FAILED"), (("",), "FAILED"),
                         (("success", "action_required"), "NEEDS_APPROVAL"), (("failure", "action_required"), "FAILED")):
            self.assertEqual(pr_watch.checks_state(e(*rs)), want, rs)
        self.assertEqual(pr_watch.norm_suites(suites(idle=3)), [], "an app that never reports isn't a check")
        for bad in ([], {"check_suites": {}}, {"check_suites": ["x"]}, {"check_suites": [{"latest_check_runs_count": "2"}]}):
            with self.assertRaises(pr_watch.Stop):
                pr_watch.norm_suites(bad)
        for bad in ([], {"state": "success"}, {"state": 1, "total_count": 1}):
            with self.assertRaises(pr_watch.Stop):
                pr_watch.norm_status(bad)

    def test_one_alert_when_they_finish(self):
        self.start(A)
        self.checks(A, "success", None)
        self.assertEqual(self.poll(), [], "one still runs")
        self.gh.clear()
        self.assertEqual(self.poll(), [])
        self.assertEqual([c["inm"] is not None for c in self.gh.calls()], [True] * 3, "unchanged: cached requests only")
        self.checks(A, "success", "success")  # the PR itself didn't change
        self.assertEqual(self.poll(), [(1, "pr-checks", "PASSED")])
        self.assertEqual(self.poll(60), [], "once")
        self.gh.clear()
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.gh.eps(), [LIST], "passed, and time for a late check to start is over: not asked again")
        self.assertFalse([k for k in self.st["pages"] if "/commits/" in k], "its cached pages are gone")

    def test_failure_rerun_and_new_head(self):
        self.start(A)
        self.checks(A, "failure", "success")
        self.assertEqual(self.poll(), [(1, "pr-checks", "FAILED")])
        self.checks(A, None, "success")
        self.assertEqual(self.poll(), [], "re-run")
        self.checks(A, "success", "success")
        self.assertEqual(self.poll(), [(1, "pr-checks", "PASSED")])
        self.gh.repo([pull(1, head=C, updated="2026-12-07T00:00:00Z")])
        self.checks(C, None)
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.st["prs"]["1"]["checks"]["head"], C, "a push starts over")
        self.checks(C, "action_required")
        self.assertEqual(self.poll(), [(1, "pr-checks", "NEEDS_APPROVAL")])
        self.poll(pr_watch.CHECKS_MAX_SEC)
        self.gh.clear()
        self.poll()
        self.assertEqual(self.gh.eps(), [LIST], "given up after a day on one head")

    def test_commit_statuses_count(self):
        self.start(A)
        self.checks(A, "success", status=("pending", 1))
        self.assertEqual(self.poll(), [])
        self.checks(A, "success", status=("failure", 1))
        self.assertEqual(self.poll(), [(1, "pr-checks", "FAILED")])

    def test_no_checks_at_all(self):
        self.start(A)
        self.checks(A)
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.poll(pr_watch.CHECKS_NONE_SEC), [], "no checks is never a pass")
        self.gh.clear()
        self.poll()
        self.assertEqual(self.gh.eps(), [LIST], "and it isn't asked for ever")

    def test_baseline_results_are_quiet(self):
        self.checks(A, "failure")
        self.checks(C, None)
        self.gh.repo([pull(1, head=A), pull(2, head=C)])
        self.assertEqual(self.poll(), [], "in already when polling started: recorded only")
        self.checks(C, "success")
        self.assertEqual(self.poll(), [(2, "pr-checks", "PASSED")], "still running then: alerted when it finishes")

    def test_login_without_check_access(self):
        self.start(A)
        for status in (403, 404):
            self.st.pop("checks_off", None)
            self.gh.set(self.ep(A, "suites"), {"message": "Resource not accessible"}, status=status)
            self.assertEqual(self.poll(), [])
            self.assertEqual((self.st["last_error"], self.st["failures"]), (None, 0), "PR polling goes on")
            self.gh.clear()
            self.poll()
            self.assertEqual(self.gh.eps(), [LIST], "not asked again for a day")

    def test_one_broken_answer_doesnt_stop_the_rest(self):
        self.start(A, C)
        self.gh.set(self.ep(A, "suites"), {}, status=502)
        self.checks(C, "success")
        self.assertEqual(self.poll(), [(2, "pr-checks", "PASSED")])
        self.assertEqual((self.st["last_error"], self.st["failures"]), ("checks-server", 0), "shown, without backing off")
        self.checks(A, "success")
        self.assertEqual(self.poll(), [(1, "pr-checks", "PASSED")])
        self.assertIsNone(self.st["last_error"])

    def test_budget_takes_turns(self):
        heads = ["%040x" % (0xabc0000 + i) for i in range(6)]
        for h in heads:
            self.checks(h, None)
        self.start(*heads)
        for _ in range(4):
            self.poll()
        with unittest.mock.patch.object(pr_watch, "SLICE_REQUESTS", 5):  # the list and two PRs
            for h in heads:
                self.checks(h, "success")
            got = [self.poll() for _ in range(3)]
        self.assertEqual([len(g) for g in got], [2, 2, 2])
        self.assertEqual(sorted(n for g in got for n, _, _ in g), [1, 2, 3, 4, 5, 6])

    def test_saved_state_and_line(self):
        self.start(A)
        self.checks(A, None)
        self.poll()
        for f in (lambda c: c.update(state="FINE"), lambda c: c.pop("head"), lambda c: c.update(since="x"), lambda c: c.update(quiet=0)):
            s = copy.deepcopy(self.st)
            f(s["prs"]["1"]["checks"])
            self.assertFalse(pr_watch.valid_state(s))
        line = lambda st: watch_pending.summaries([dict(item(1), kind="pr-checks", state=st, head_sha=A)])[0][1]  # noqa: E731
        self.assertEqual(line("PASSED"), " PR %s#1 checks passed (head %s);" % (CANON, A[:12]))
        self.assertEqual(line("FAILED"), " PR %s#1 checks FAILED (head %s);" % (CANON, A[:12]))
        self.assertEqual(line("NEEDS_APPROVAL"), " PR %s#1 checks need approval to run (head %s);" % (CANON, A[:12]))


class ErrorTest(SliceBase):
    def err(self, resp, now=None):
        self.gh.queue(LIST, dict(resp, headers=resp.get("headers", {})))
        return self.slice(now)[1]

    def test_codes_and_backoff(self):
        self.gh.repo([pull(1)])
        cases = [(401, {}, "auth", 900), (403, {}, "forbidden", 900), (404, {}, "not-found", 900),
                 (429, {"Retry-After": "120"}, "rate-limit", 120), (500, {}, "server", 300)]
        for status, headers, code, least in cases:
            st0 = pr_watch.new_state(CANON)
            self.st = st0
            e = self.err({"status": status, "headers": headers, "body": {"message": "x"}})
            self.assertEqual(e.code, code, status)
            self.assertGreaterEqual(self.st["next_poll_at"] - self.now, least, status)
            self.assertLessEqual(self.st["next_poll_at"] - self.now, max(least, 300) * 1.1 + 1, status)
            self.assertEqual((self.st["failures"], self.st["last_error"]), (1, code))

    def test_primary_secondary_and_poll_interval(self):
        self.gh.repo([pull(1)])
        e = self.err({"status": 403, "headers": {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(self.now + 5000)}})
        self.assertEqual((e.code, self.st["retry_at"]), ("rate-limit", self.now + 5001))
        self.assertFalse(pr_watch.due(self.st, self.conf, self.now + 4000), "the reset deadline holds")
        self.assertTrue(pr_watch.due(dict(self.st, next_poll_at=0), self.conf, self.now + 5001))
        self.st = pr_watch.new_state(CANON)
        e = self.err({"status": 403, "text": '{"message":"You have exceeded a secondary rate limit"}'})
        self.assertEqual(e.code, "rate-limit")
        self.assertGreaterEqual(self.st["next_poll_at"] - self.now, 300)
        self.st = pr_watch.new_state(CANON)
        self.gh.set(LIST, [pull(1)], headers={"X-Poll-Interval": "900"})
        self.assertEqual(self.slice()[1], None)
        self.assertEqual(self.st["next_poll_at"], self.now + 900, "X-Poll-Interval is respected")

    def test_backoff_grows_persists_and_recovers(self):
        self.gh.repo([pull(1)])
        waits = []
        for i in range(4):
            self.st["next_poll_at"] = 0
            self.err({"status": 503})
            self.st = json.loads(json.dumps(self.st))  # a restart in between
            waits.append(self.st["next_poll_at"] - self.now)
        self.assertEqual(self.st["failures"], 4)
        self.assertEqual(waits, sorted(waits))
        self.assertGreaterEqual(waits[-1], 480)
        self.st["next_poll_at"] = 0
        self.assertEqual(self.slice(), ([], None))
        self.assertEqual((self.st["failures"], self.st["last_error"], self.st["last_success_at"]), (0, None, self.now))

    def test_clock_back_never_postpones_forever(self):
        self.st["next_poll_at"] = self.now + 10 ** 7
        self.assertFalse(pr_watch.due(self.st, self.conf, self.now))
        self.assertLessEqual(self.st["next_poll_at"], self.now + 3600 * 1.2 + 60)

    def test_missing_gh(self):
        conf = pr_watch.PrConfig(poll_min=5, gh=os.path.join(self.tmp, "no-such-gh"))
        items, err = self.slice(conf=conf)
        self.assertEqual(err.code, "missing-gh")
        self.assertGreaterEqual(self.st["next_poll_at"] - self.now, 900)

    def gone(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    def test_timeout_reaps_the_child(self):
        self.gh.set("user", {"login": "b", "id": 1}, sleep=30)
        t0 = time.monotonic()
        with unittest.mock.patch.object(pr_watch, "SLICE_SEC", 1.0):
            items, err = self.slice()
        self.assertLess(time.monotonic() - t0, 4, "the slice's own wall budget")
        self.assertEqual(err.code, "timeout")
        pid = self.gh.calls()[0]["pid"]
        self.assertTrue(self.gone(pid), "the gh child was killed and reaped")

    def test_output_bound(self):
        self.gh.set("user", flood=200)  # 12.5 MiB
        items, err = self.slice()
        self.assertEqual(err.code, "too-large")
        self.assertTrue(self.gone(self.gh.calls()[0]["pid"]))


# ---------------------------------------------------------------- watch.pending with PR alerts

def item(n=1, kind="pr-comment", seq=1, first=100, count=1, oid=None, state=None):
    it = {"id": hashlib.sha256(json.dumps([n, kind, seq]).encode()).hexdigest(), "seq": seq, "repo": CANON, "number": n,
          "kind": kind, "object_id": oid or 1000 + seq, "revision": "%016x" % seq, "first_at": first, "last_at": first,
          "head_sha": sha(n), "count": count}
    if state:
        it["state"] = state
    return it


class PendingTest(Temp):
    def text(self):
        with open(watch_pending.path(self.state), encoding="utf-8") as fh:
            return fh.read()

    def test_legacy_bytes_unchanged(self):
        watch.pending_put(self.state, "17", " stall", " a;", "", "")
        self.assertEqual(self.text(), "opened: 17\nkinds:  stall\nevents:  a;\nnojarvis: \ntold: \n")
        p = watch_pending.read(self.state)
        self.assertEqual((p.meta, p.raw, p.bad), (None, None, False))

    def test_summaries(self):
        items = [item(1, "pr-opened", 1), item(1, "pr-comment", 2, count=2), item(1, "pr-comment", 3, first=50),
                 item(2, "pr-review", 4, state="CHANGES_REQUESTED", oid=789), item(1, "pr-updated", 5), item(1, "pr-review-comment", 6, count=1)]
        s = watch_pending.summaries(items)
        self.assertEqual([k for k, _ in s], ["pr-opened", "pr-updated", "pr-comment", "pr-review-comment", "pr-review"])
        self.assertEqual(s[0][1], " PR github.com/o/r#1 opened (head %s);" % sha(1)[:12])
        self.assertEqual(s[1][1], " PR github.com/o/r#1 updated (head %s, rev 00000000);" % sha(1)[:12])
        self.assertEqual(s[2][1], " PR github.com/o/r#1 comments: 3 changes (latest id 1003, rev 00000000);")
        self.assertEqual(s[3][1], " PR github.com/o/r#1 review comments: 1 change (latest id 1006, rev 00000000);")
        self.assertEqual(s[4][1], " PR github.com/o/r#2 review CHANGES_REQUESTED (id 789, rev 00000000);")

    def test_projection_meta_and_token(self):
        legacy = watch_pending.Pending("100", " stall", " worker w1 stalled;")
        meta = watch_pending.new_meta(legacy)
        self.assertEqual(meta["urgent"], {"opened": 100, "kinds": " stall", "events": " worker w1 stalled;"})
        watch_pending.add(meta, "", "", [item(1, first=90)], 200)
        self.assertTrue(watch_pending.write(self.state, legacy, meta))
        p = watch_pending.read(self.state)
        self.assertEqual(p.opened, "90")
        self.assertEqual(p.kinds, " stall pr-comment")
        self.assertTrue(p.events.startswith(" worker w1 stalled; PR github.com/o/r#1 comments: 1 change"))
        self.assertEqual(len(self.text().splitlines()), 6)
        tok = watch.pending_token(self.state)
        self.assertEqual(tok, str(cksum.crc("90|" + p.events)))
        meta = dict(p.meta, hold="red", due_at=5)
        watch.pending_put(self.state, p.opened, p.kinds, p.events, p.nojarvis, p.told, meta)
        self.assertEqual(watch.pending_token(self.state), tok, "hold and due time never change the token")
        # all items retired: back to the plain five lines
        meta = copy.deepcopy(watch_pending.read(self.state).meta)
        watch_pending.retire(meta, None, {meta["items"][0]["id"]}, 300)
        watch_pending.write(self.state, watch_pending.read(self.state), meta)
        self.assertEqual(self.text(), "opened: 100\nkinds:  stall\nevents:  worker w1 stalled;\nnojarvis: \ntold: \n")

    def test_bad_meta_is_held(self):
        watch.pending_put(self.state, "1", " pr-comment", " x;", "", "", "{not json")
        p = watch_pending.read(self.state)
        self.assertTrue(p.bad)
        self.assertEqual(p.raw, "{not json")

    def test_retire_keeps_late_arrivals(self):
        meta = watch_pending.new_meta(None)
        watch_pending.add(meta, " stall", " a;", [item(1, seq=1)], 100)
        sent = ((" stall", " a;"), {meta["items"][0]["id"]})
        watch_pending.add(meta, " prompt", " b;", [item(1, seq=2)], 150)
        watch_pending.retire(meta, sent[0], sent[1], 200)
        self.assertEqual(meta["urgent"], {"opened": 200, "kinds": " prompt", "events": " b;"})
        self.assertEqual([i["seq"] for i in meta["items"]], [2])

    def test_coalesce_and_prune(self):
        a, b, c = item(1, seq=1, first=10, count=2), item(1, seq=2, first=20), item(1, seq=3, first=30)
        out = pr_watch.coalesce([a, b, c], {a["id"]})
        self.assertEqual(len(out), 2, "an exposed record never changes; later ones merge")
        self.assertEqual(out[0], a)
        self.assertEqual((out[1]["count"], out[1]["first_at"], out[1]["revision"]), (2, 20, c["revision"]))
        self.assertNotEqual(watch_pending.summaries([a, b, c])[0][1], watch_pending.summaries([a, b])[0][1], "a new revision changes the text (and token)")
        st = pr_watch.new_state(CANON)
        st["prs"] = {"1": {"open": False, "closed_at": 0}, "2": {"open": False, "closed_at": 0}, "3": {"open": True}}
        st["pages"] = {"k1": {"number": 1}, "k2": {"number": 2}}
        st["own_ids"] = {"x": 5, "y": 10 ** 10}
        pr_watch.prune(st, pr_watch.PRUNE_SEC + 1, {2})
        self.assertEqual((sorted(st["prs"]), sorted(st["pages"]), sorted(st["own_ids"])), (["2", "3"], ["k2"], ["y"]),
                         "old closed baselines go unless something is queued for them")


class DecideTest(unittest.TestCase):
    """watch_pending.decide, row by row (the design's wake matrix), on a fake clock."""

    def meta(self, urgent=None, first=1000, items=True):
        m = watch_pending.new_meta(None)
        if urgent is not None:
            m["urgent"] = {"opened": urgent, "kinds": " stall", "events": " s;"}
        if items:
            m["items"] = [item(1, first=first)]
        return m

    def d(self, m, now, polling=True, band="green", active=False, idle="", **kw):
        calls = []

        def b():
            calls.append(1)
            return band
        args = dict(batch_sec=60, idle_min=55, warm=60, cold=600, amber_min=30)
        args.update(kw)
        r = watch_pending.decide(m, now, args["batch_sec"], polling, b, lambda: active, idle, args["idle_min"],
                                 args["warm"], args["cold"], args["amber_min"])
        return r + (len(calls),)

    def test_urgent_only_needs_no_band(self):
        m = self.meta(urgent=1000, items=False)
        self.assertEqual(self.d(m, 1030), ("wait", "urgent", 1060, 0))
        self.assertEqual(self.d(m, 1060, band="red"), ("urgent", "", 1060, 0), "no quota check for worker events")

    def test_urgent_with_pr(self):
        m = self.meta(urgent=1000, first=1050)
        self.assertEqual(self.d(m, 1060)[0], "all", "green: together, the PR's own window bypassed")
        self.assertEqual(self.d(m, 1060, band="amber", active=True)[0], "all")
        self.assertEqual(self.d(m, 1060, band="red")[0], "urgent", "red: worker events alone")
        self.assertEqual(self.d(m, 1060, polling=False)[0], "urgent", "polling off: PR alerts stay out")

    def test_pr_only(self):
        m = self.meta(first=1000)
        self.assertEqual(self.d(m, 1000, active=True)[:2], ("wait", "workers"))
        self.assertEqual(self.d(m, 10 ** 6, active=True, band="red")[:2], ("wait", "workers"))
        self.assertEqual(self.d(m, 10 ** 6, band="red")[:2], ("wait", "red"), "red holds indefinitely")
        self.assertEqual(self.d(m, 10 ** 6, polling=False)[:3], ("wait", "polling-off", 0))
        self.assertEqual(self.d(m, 1599)[:3], ("wait", "cold", 1600), "idle unknown: cold")
        self.assertEqual(self.d(m, 1600)[0], "all")
        self.assertEqual(self.d(m, 1059, idle="3")[:3], ("wait", "warm", 1060))
        self.assertEqual(self.d(m, 1060, idle="3")[0], "all")
        self.assertEqual(self.d(m, 1060, idle="55")[:3], ("wait", "cold", 1600), "warm -> cold before due extends to first+cold")
        self.assertEqual(self.d(m, 1599, band="amber")[:3], ("wait", "amber", 2800), "amber standalone floor")
        self.assertEqual(self.d(m, 2800, band="amber")[0], "all", "…which bounds starvation")
        self.assertEqual(self.d(m, 5000, band="green")[0], "all", "recovered after the window: at once, no restarted timer")

    def test_unknown_band_is_not_green(self):
        m = self.meta(first=1000)
        self.assertEqual(self.d(m, 1600, band="amber")[0], "wait")


# ---------------------------------------------------------------- the band PR wakes wait on

class BandTest(Temp):
    def setUp(self):
        Temp.setUp(self)
        self.ctx = make_ctx(self.root)

    def quota(self, five=None, week=None, age=0):
        g = {"five_hour": None if five is None else {"remaining_pct": five, "resets": None},
             "weekly": None if week is None else {"remaining_pct": week, "resets": None}}
        write(os.path.join(self.root, "jh/agy-quota.json"), json.dumps({"schema": 1, "ts": int(time.time()) - age, "gemini": g}))

    def band(self, claude="green", lead="agy"):
        def no_cli(*a, **k):
            raise AssertionError("polling's band launched a process: %r" % (a,))
        with unittest.mock.patch.object(subprocess, "run", no_cli), unittest.mock.patch.object(subprocess, "Popen", no_cli):
            return pr_watch.pr_band(self.ctx, None, time.time(), lambda br, timeout: claude, lambda ctx: lead)

    def test_claude_and_agy(self):
        self.assertEqual(self.band("green", "claude"), "green")
        self.assertEqual(self.band("red", "claude"), "red")
        self.assertEqual(self.band("bogus", "claude"), "amber")
        self.assertEqual(self.band("green"), "amber", "agy: no reading is amber")
        self.quota(90, 90)
        self.assertEqual(self.band("green"), "green")
        self.assertEqual(self.band("red"), "red")
        self.quota(10, 90)
        self.assertEqual(self.band("green"), "red", "a fresh red 5h window")
        self.quota(90, 5)
        self.assertEqual(self.band("green"), "red", "a fresh red weekly window")
        self.quota(90, None)
        self.assertEqual(self.band("green"), "amber", "one window only: coverage unknown")
        self.quota(10, 10, age=7200)
        self.assertEqual(self.band("green"), "amber", "stale")
        write(os.path.join(self.root, "jh/agy-quota.json"), "{bad")
        self.assertEqual(self.band("green"), "amber", "malformed")

    def test_lead_limit_and_other_leads(self):
        self.assertEqual(self.band("green", "codex"), "green", "another lead: Claude's fleet band")
        write(os.path.join(self.state, "lead-limit"), "t: 1\nsource: hook\n")
        self.assertEqual(self.band("green", "codex"), "red")
        self.assertEqual(self.band("green", "claude"), "green", "the lead-limit file is a non-Claude lead's")

    def test_caps_band_timeout(self):
        class Br:
            def __init__(self, exc=None):
                self.exc, self.calls = exc, []

            def run(self, op, *a, timeout=None):
                self.calls.append((op, timeout))
                if self.exc:
                    raise self.exc
                return 0, "red\twhy\n", ""
        br = Br()
        self.assertEqual(caps.band(br, timeout=2), "red")
        self.assertEqual(caps.band(br), "red")
        self.assertEqual(br.calls, [("band", 2), ("band", None)])
        self.assertEqual(caps.band(Br(subprocess.TimeoutExpired("band", 2)), timeout=2), "amber")


# ---------------------------------------------------------------- the loop: ticks, slices, delivery

class Bridge:
    def __init__(self, band="green"):
        self.calls, self.band, self.fail_send = [], band, False

    def run(self, op, *args, timeout=None):
        self.calls.append((op,) + args)
        if op == "band":
            return 0, "%s\tfake\n" % self.band, ""
        if op == "watch-patterns":
            return 0, "^$x\0^$x\0" "40\0" "0\0", ""
        return 0, "", ""

    def host(self, op, *args, timeout=None):
        self.calls.append(("host", op) + args)
        if op == "send":
            return (1, "", "refused\n") if self.fail_send else (0, "", "")
        return 0, "", ""

    def sends(self):
        return [c[3:] for c in self.calls if c[:2] == ("host", "send")]


class IdlePr:
    """A poller with polling on and no slice: collect is the saved state, nothing is started."""
    sync, enabled = False, True

    def __init__(self, state):
        self.state = state

    def collect(self, queued):
        return pr_watch.load_state(self.state)

    def submit(self):
        pass


class LoopBase(Temp):
    CFG = {"JARVIS_PR_POLL_MIN": "1", "JARVIS_PR_REPO": CANON, "JARVIS_PR_WARM_SEC": "0", "JARVIS_PR_COLD_SEC": "0"}

    def setUp(self):
        Temp.setUp(self)
        self.cfg = dict(self.CFG, JARVIS_GH_BIN=self.gh.path)
        self.ctx = make_ctx(self.root, **self.cfg)
        self.br = Bridge()
        self.pat = watch.Patterns("^$x", "^$x", "40", False)
        self.open_md()
        self.loops = []

    def tearDown(self):
        for lp in self.loops:
            lp.shutdown()
        Temp.tearDown(self)

    def open_md(self, session="jt · claude/opus", workers=()):
        text = "# Open\n\nJarvis session: %s\n\n## Running workers\n%s\n## Next\n" % (session, "".join(w + "\n" for w in workers))
        write(os.path.join(self.root, "handoffs/OPEN.md"), text)

    def loop(self, sync=False, **cfg):
        ctx = make_ctx(self.root, **dict(self.cfg, **cfg))
        lp = watch.PrLoop(ctx, pr_watch.PrConfig.from_ctx(ctx), sync=sync)
        self.loops.append(lp)
        return lp

    def tick(self, pr="idle", ctx=None):
        """One tick; pr "idle" is polling on with no slice due (the saved state drains as is), None polling off."""
        out, err = io.StringIO(), io.StringIO()
        ctx = ctx or self.ctx
        if pr == "idle":
            pr = IdlePr(ctx.state)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            watch.watch_tick(ctx, self.br, self.pat, watch.Settings(ctx), pr)
        self.err = err.getvalue()
        return out.getvalue()

    def due_now(self):
        st = pr_watch.load_state(self.state)
        st["next_poll_at"] = 0
        pr_watch.save_state(self.state, st)

    def wait(self, lp, sec=20):
        end = time.time() + sec
        while lp.future is not None and not lp.future.done() and time.time() < end:
            time.sleep(0.02)

    def pending(self):
        return watch_pending.read(self.state)

    def outbox(self):
        return pr_watch.load_state(self.state)["outbox"]


class LoopTest(LoopBase):
    def test_off_means_off(self):
        ctx = make_ctx(self.root, JARVIS_GH_BIN=self.gh.path, JARVIS_PR_REPO=CANON)
        write(os.path.join(self.root, "handoffs/2026-12-09-1000-a.md"), "# a\nstatus: done\nbrief: handoffs/briefs/a.md\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(watch.cmd_watch(ctx, ["--once"], br=self.br), 0)
        self.assertEqual(self.gh.calls(), [], "no gh call")
        self.assertFalse(os.path.exists(pr_watch.state_path(self.state)), "no PR state")
        self.assertEqual(sorted(os.listdir(self.state)), ["watch.log", "watch.seen"], "the file set of the plain watcher")
        self.assertEqual(len(self.br.sends()), 1, "the worker wake as before")

    def test_malformed_and_non_github_never_call_gh(self):
        for cfg in ({"JARVIS_PR_POLL_MIN": "soon"}, {"JARVIS_PR_REPO": "", "JARVIS_PR_POLL_MIN": "1"}):
            subprocess.run(["git", "init", "-q", self.root], check=True)
            subprocess.run(["git", "-C", self.root, "remote", "add", "origin", "https://gitlab.com/o/r.git"], check=False)
            ctx = make_ctx(self.root, **dict(self.cfg, **cfg))
            write(os.path.join(self.root, "handoffs/2026-12-09-1000-%s.md" % len(cfg)), "# a\nstatus: done\nbrief: handoffs/briefs/a.md\n")
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                watch.cmd_watch(ctx, ["--once"], br=self.br)
            self.assertEqual(err.getvalue().count("PR polling"), 1, "one diagnostic")
            self.assertEqual(self.gh.calls(), [])
            self.assertFalse(os.path.exists(pr_watch.state_path(self.state)))
        self.assertEqual(len(self.br.sends()), 2, "worker watching goes on")

    def test_seed_then_alert_then_delivery(self):
        self.gh.repo([pull(1)])
        lp = self.loop(sync=True)
        self.assertIn("woke Jarvis", self.tick(lp))
        self.assertEqual([s[0] for s in self.br.sends()],
                         ["[jarvis watch] PR polling is on for github.com/o/r, 1 PR already open: #1;"], "caught up, once")
        self.br.calls.clear()
        self.assertTrue(pr_watch.load_state(self.state)["seeded"])
        self.assertEqual(stat.S_IMODE(os.stat(pr_watch.state_path(self.state)).st_mode), 0o600)
        self.assertIsNone(self.pending())
        self.gh.repo([pull(1, updated="2026-12-05T00:00:00Z")], comments={1: [comment(10)]})
        self.due_now()
        self.tick(lp)
        sends = self.br.sends()
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0][0], "[jarvis watch] PR github.com/o/r#1 comments: 1 change (latest id 10, rev %s);"
                         % self.br.sends()[0][0].rsplit("rev ", 1)[1][:8])
        self.assertIsNone(self.pending(), "delivered: retired")
        self.assertEqual(self.outbox(), [])
        self.tick(lp)
        self.assertEqual(len(self.br.sends()), 1, "never twice")

    def test_worker_wake_while_gh_blocks(self):
        self.gh.set("user", {"login": "b", "id": 1}, sleep=4)
        lp = self.loop()
        self.tick(lp)
        self.assertIsNotNone(lp.future)
        write(os.path.join(self.root, "handoffs/2026-12-09-1000-a.md"), "# a\nstatus: done\nbrief: handoffs/briefs/a.md\n")
        t0 = time.monotonic()
        self.tick(lp)
        self.assertLess(time.monotonic() - t0, 3.5, "a tick never waits on the slice")
        self.assertEqual(len(self.br.sends()), 1)
        self.assertIn("handoff handoffs/2026-12-09-1000-a.md (done)", self.br.sends()[0][0])
        t0 = time.monotonic()
        lp.shutdown()
        self.assertLess(time.monotonic() - t0, pr_watch.SLICE_SEC + 3, "shutdown joins the bounded slice")

    def test_one_slice_across_watchers(self):
        self.gh.set("user", {"login": "b", "id": 1}, sleep=3)
        a, b = self.loop(), self.loop()
        self.tick(a)
        end = time.monotonic() + 20
        while not self.gh.calls() and time.monotonic() < end:  # a's gh has started, and sleeps its 3 s
            time.sleep(0.02)
        snap = pr_watch.load_state(self.state)
        t0 = time.monotonic()
        self.assertIsNone(b._job(snap, self.now), "pr-poll.lock is held: the other watcher's slice doesn't start")
        self.assertLess(time.monotonic() - t0, 1, "and never waits for it")
        self.assertEqual(len(self.gh.calls()), 1)

    def test_urgent_and_pr_together_and_red(self):
        self.seed_outbox()
        self.open_md(workers=["- 2026-12-09 10:00 · claude/opus · term w1 · handoffs/briefs/w.md · w"])
        self.tick()
        self.assertEqual(self.br.sends(), [], "PR only, a worker active: held")
        self.assertEqual(self.pending().meta["hold"], "workers")
        write(os.path.join(self.root, "handoffs/2026-12-09-1000-a.md"), "# a\nstatus: blocked\nbrief: handoffs/briefs/a.md\n")
        self.br.band = "red"
        self.tick()
        self.assertEqual(len(self.br.sends()), 1)
        self.assertNotIn("PR github.com", self.br.sends()[0][0], "red: urgent only")
        p = self.pending()
        self.assertEqual(len(p.meta["items"]), 1, "the PR alert stays, its time unchanged")
        self.assertEqual(p.meta["items"][0]["first_at"], 100)
        self.assertEqual(p.meta["urgent"]["events"], "")
        self.assertEqual(len(self.outbox()), 1)
        write(os.path.join(self.root, "handoffs/2026-12-09-1100-b.md"), "# b\nstatus: done\nbrief: handoffs/briefs/b.md\n")
        self.br.band = "green"
        self.tick()
        self.assertEqual(len(self.br.sends()), 2)
        self.assertIn("handoff handoffs/2026-12-09-1100-b.md (done); PR github.com/o/r#1 comments", self.br.sends()[1][0], "one wake with both")
        self.assertIsNone(self.pending())
        self.assertEqual(self.outbox(), [])

    def seed_outbox(self, n=1):
        st = pr_watch.new_state(CANON)
        st["outbox"] = [item(i + 1, seq=i + 1, first=100) for i in range(n)]
        pr_watch.save_state(self.state, st)
        return st["outbox"]

    def test_polling_off_holds_and_ack_retires(self):
        self.seed_outbox(2)
        ctx = make_ctx(self.root, JARVIS_PR_POLL_MIN="0")
        self.open_md(workers=["- 2026-12-09 10:00 · claude/opus · term w1 · handoffs/briefs/w.md · w"])
        self.tick()  # queued while polling was on (held: a worker is active), then polling goes off
        self.open_md()
        self.tick(pr=None, ctx=ctx)
        self.assertEqual(self.br.sends(), [])
        p = self.pending()
        self.assertEqual((len(p.meta["items"]), p.meta["hold"]), (2, "polling-off"))
        write(os.path.join(self.root, "handoffs/2026-12-09-1000-a.md"), "# a\nstatus: done\nbrief: handoffs/briefs/a.md\n")
        self.tick(ctx=ctx)
        self.assertEqual(len(self.br.sends()), 1)
        self.assertNotIn("PR github.com", self.br.sends()[0][0], "urgent wakes exclude held PR alerts")
        tok = watch.pending_token(self.state)
        with contextlib.redirect_stdout(io.StringIO()):
            watch.watch_pending_ack(ctx, tok)
        self.assertIsNone(self.pending())
        self.assertEqual(self.outbox(), [], "an ack retires exactly what it acknowledged")

    def test_failed_send_and_crash_windows(self):
        self.seed_outbox()
        self.br.fail_send = True
        self.tick()
        self.assertEqual(len(self.pending().meta["items"]), 1, "a failed send keeps everything")
        self.assertEqual(len(self.outbox()), 1)
        self.br.fail_send = False
        with unittest.mock.patch.object(pr_watch, "retire_ids", lambda state, ids: False):
            self.tick()
        self.assertEqual(len(self.br.sends()), 2)
        self.assertEqual(len(self.pending().meta["items"]), 1, "sent but not retired: kept (at least once, never lost)")
        st = pr_watch.load_state(self.state)  # retired from the outbox, then a crash before watch.pending's rewrite
        st["outbox"] = []
        pr_watch.save_state(self.state, st)
        self.tick()
        self.assertEqual(len(self.br.sends()), 3)
        self.assertIsNone(self.pending())

    def test_new_alert_during_send_stays(self):
        self.seed_outbox()
        late = item(2, seq=9, first=200)
        real = watch.deliver

        def deliver(t, term, events, kinds):
            p = watch_pending.read(self.state)
            meta = copy.deepcopy(p.meta)
            watch_pending.add(meta, "", "", [late], 200)
            watch_pending.write(self.state, p, meta)
            st = pr_watch.load_state(self.state)
            st["outbox"].append(late)
            pr_watch.save_state(self.state, st)
            return real(t, term, events, kinds)
        with unittest.mock.patch.object(watch, "deliver", deliver):
            self.tick()
        p = self.pending()
        self.assertEqual([i["id"] for i in p.meta["items"]], [late["id"]], "only the sent snapshot went")
        self.assertEqual([i["id"] for i in self.outbox()], [late["id"]])

    def test_external_and_no_terminal(self):
        self.seed_outbox()
        self.open_md(session="external")
        with unittest.mock.patch.object(watch.openmd, "jarvis_external", lambda path: True):
            self.tick()
            self.tick()
        self.assertEqual(self.br.sends(), [], "an external Jarvis is never sent anything")
        with open(os.path.join(self.state, "watch.log")) as fh:
            self.assertEqual(fh.read().count("\texternal\t"), 1, "logged once per revision")
        p = self.pending()
        self.assertEqual(p.told, watch.pending_token(self.state))
        self.assertIsNotNone(p.meta)
        tok = watch.pending_token(self.state)
        self.seed_outbox(2)
        with unittest.mock.patch.object(watch.openmd, "jarvis_external", lambda path: True):
            self.tick()
        with self.assertRaises(Die):
            watch.watch_pending_ack(self.ctx, tok)
        self.assertEqual(len(self.outbox()), 2, "a stale ack retires nothing")
        os.unlink(watch_pending.path(self.state))
        self.open_md(session=None)
        write(os.path.join(self.root, "handoffs/OPEN.md"), "# Open\n\n## Running workers\n\n## Next\n")
        self.tick()
        self.tick()
        with open(os.path.join(self.state, "watch.log")) as fh:
            self.assertEqual(fh.read().count("\tnojarvis\t"), 1)
        self.assertEqual(self.pending().nojarvis, "1")
        self.assertIsNotNone(self.pending().meta, "the batch keeps its PR metadata")

    def test_lock_contention_skips_pr_merge(self):
        self.seed_outbox()
        os.mkdir(os.path.join(self.state, "watch.pending.lock"))
        with unittest.mock.patch.object(watch, "pending_lock",
                                        lambda state: watch.MkdirLock(os.path.join(state, "watch.pending.lock"), 30, tries=2, interval=0.01)):
            self.tick()
        self.assertIsNone(self.pending(), "no unlocked PR merge")
        os.rmdir(os.path.join(self.state, "watch.pending.lock"))
        self.tick()
        self.assertEqual(len(self.br.sends()), 1)

    def test_bad_meta_held_until_ack(self):
        watch.pending_put(self.state, "1", " pr-comment", " x;", "", "", "{broken")
        self.tick()
        self.tick()
        self.assertEqual(self.br.sends(), [])
        with open(os.path.join(self.state, "watch.log")) as fh:
            self.assertEqual(fh.read().count("pr-meta-invalid"), 1)
        with contextlib.redirect_stdout(io.StringIO()):
            watch.watch_pending_ack(self.ctx, watch.pending_token(self.state))
        self.assertIsNone(self.pending())

    def test_ack_of_bad_meta_brings_the_outbox_back_once(self):
        self.seed_outbox()
        watch.pending_put(self.state, "1", " pr-comment", " x;", "", "", "{broken")
        self.tick()
        self.assertEqual(self.br.sends(), [], "held for the ack")
        with contextlib.redirect_stdout(io.StringIO()):
            watch.watch_pending_ack(self.ctx, watch.pending_token(self.state))
        self.assertEqual(len(self.outbox()), 1, "an ack of unreadable metadata retires no record")
        self.tick()
        self.assertEqual(len(self.br.sends()), 1)
        self.assertIn("PR github.com/o/r#1 comments", self.br.sends()[0][0], "the record drains once more (at least once)")
        self.assertEqual(self.outbox(), [])
        self.tick()
        self.tick()
        self.assertEqual(len(self.br.sends()), 1, "and only once")

    def test_event_lines_are_flattened(self):
        self.seed_outbox()
        write(os.path.join(self.root, "handoffs/2026-12-09-1000-a.md"), "# a\nstatus: blocked\x1b[2J\r\nbrief: handoffs/briefs/a.md\n")
        self.tick()
        sends = [s[0] for s in self.br.sends()]
        self.assertEqual(len(sends), 1)
        self.assertTrue(sends[0].startswith("[jarvis watch] handoff handoffs/2026-12-09-1000-a.md (blocked [2J ); PR github.com/o/r#1"),
                        sends[0])
        self.assertFalse(any(ord(c) < 32 or 127 <= ord(c) < 160 for c in sends[0]), repr(sends[0]))
        meta = watch_pending.new_meta(None)
        meta["urgent"] = {"opened": 1, "kinds": " blocked stall", "events": " one;\n two;"}
        watch.pending_put(self.state, "1", " blocked stall", " one; two;", "", "", meta)
        self.br.band = "red"  # urgent only: the aggregate as it was written
        self.tick()
        self.assertEqual(self.br.sends()[1][0], "[jarvis watch] one;\n two;", "the newlines between events stay")

    def test_polling_off_reads_no_pr_state(self):
        self.seed_outbox()
        ctx = make_ctx(self.root, JARVIS_PR_POLL_MIN="0")
        with unittest.mock.patch.object(pr_watch, "load_state", side_effect=AssertionError("read with polling off")):
            self.tick(pr=None, ctx=ctx)
        self.assertIsNone(self.pending(), "queued records wait in pr-state.json")
        self.assertEqual((self.br.sends(), len(self.outbox())), ([], 1))
        write(pr_watch.state_path(self.state), "{garbage")
        self.tick(pr=None, ctx=ctx)
        self.assertFalse([n for n in os.listdir(self.state) if ".corrupt-" in n], "nothing renamed aside while off")

    def test_corrupt_state_and_save_failure(self):
        write(pr_watch.state_path(self.state), "{garbage")
        self.gh.repo([pull(1)])
        lp = self.loop(sync=True)
        out = self.tick(lp)
        self.assertIn("unreadable", out)
        self.assertTrue([n for n in os.listdir(self.state) if n.startswith("pr-state.json.corrupt-")], "kept aside")
        self.assertTrue(pr_watch.load_state(self.state)["seeded"], "reseeded, quietly")
        self.assertEqual(self.br.sends(), [])
        self.gh.repo([pull(1, updated="2026-12-05T00:00:00Z")], comments={1: [comment(10)]})
        self.due_now()
        real = pr_watch.save_state
        calls = []

        def failing(state, s):
            calls.append(1)
            if len(calls) == 2:  # the slice's merge (the first save is next_poll_at's)
                raise OSError("disk full")
            return real(state, s)
        with unittest.mock.patch.object(pr_watch, "save_state", failing):
            self.tick(lp)
        self.assertEqual(self.br.sends(), [], "not durable: not shown")
        self.due_now()
        self.tick(lp)
        self.assertEqual(len(self.br.sends()), 1, "the next slice finds it again: nothing lost")

    def test_capacity_pause(self):
        self.gh.repo([pull(1)])
        st = pr_watch.new_state(CANON)
        st["outbox"] = [item(1, seq=1)]
        pr_watch.save_state(self.state, st)
        lp = self.loop()
        self.br.band = "red"  # held, so the alert stays queued
        with unittest.mock.patch.object(pr_watch, "full", lambda st: True):
            out = self.tick(lp)
        self.assertIsNone(lp.future, "no new polling at the bound")
        self.assertIn("paused", out)
        self.assertEqual(pr_watch.load_state(self.state)["last_error"], "capacity")
        self.assertEqual(len(self.outbox()), 1, "nothing dropped")
        self.assertEqual(self.gh.calls(), [])

    def test_repo_change_keeps_queued(self):
        st = pr_watch.new_state("github.com/old/one")
        st["seeded"], st["outbox"] = True, [dict(item(1), repo="github.com/old/one")]
        pr_watch.save_state(self.state, st)
        self.gh.repo([pull(1)])
        lp = self.loop(sync=True)
        self.tick(lp)
        st = pr_watch.load_state(self.state)
        self.assertEqual(st["repo"], CANON)
        self.assertTrue(st["seeded"], "a fresh baseline")
        self.assertIn("PR github.com/old/one#1", self.br.sends()[0][0], "the queued alert kept its own repo")


class PrStatusTest(LoopBase):
    def status(self, **cfg):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            watch.cmd_watch(make_ctx(self.root, **dict(self.cfg, **cfg)), ["--pr-status"])
        return out.getvalue()

    def test_a_cap_it_cant_take_is_said(self):
        self.assertIn("PR polling: JARVIS_PR_MAX_COMMENT_WAKES=200: give a whole number 0-100; using 10\n",
                      self.status(JARVIS_PR_MAX_COMMENT_WAKES="200"))
        self.assertNotIn("MAX_COMMENT_WAKES", self.status())

    def test_local_summary(self):
        def no_net(*a, **k):
            raise AssertionError("--pr-status ran a process")
        with unittest.mock.patch.object(subprocess, "run", no_net), unittest.mock.patch.object(subprocess, "Popen", no_net):
            self.assertEqual(self.status(JARVIS_PR_POLL_MIN="0"), "PR polling: off (JARVIS_PR_POLL_MIN=0)\n")
            self.assertIn("off — JARVIS_PR_POLL_MIN=x", self.status(JARVIS_PR_POLL_MIN="x"))
            self.assertIn("not polled yet", self.status())
            st = pr_watch.new_state(CANON)
            st.update(seeded=True, last_error="rate-limit", last_error_at=self.now, outbox=[item(1, seq=1), item(2, seq=2)])
            pr_watch.save_state(self.state, st)
            meta = watch_pending.new_meta(None)
            watch_pending.add(meta, "", "", [item(1, seq=1)], 100)
            meta.update(hold="red")
            watch_pending.write(self.state, None, meta)
            out = self.status()
        self.assertIn("PR polling: every 1 min · github.com/o/r · up to date · last success never", out)
        self.assertIn("error: rate-limit", out)
        self.assertIn("PR alerts: 1 queued · waiting: the usage band is red", out)
        self.assertIn("PR alerts: 1 more in the outbox", out)


class BinTest(Temp):
    """jarvis watch --once and --pr-status through bin/jarvis in a throwaway repo, the fake gh as JARVIS_GH_BIN."""

    def setUp(self):
        Temp.setUp(self)
        shutil.rmtree(self.root)
        os.makedirs(self.root)
        subprocess.run(["git", "init", "-q", self.root], check=True)
        shutil.copytree(str(TPL / "handoffs"), os.path.join(self.root, "handoffs"))
        conf = os.path.join(self.root, "handoffs/jarvis.conf")
        with open(conf) as fh:
            text = fh.read().replace("{{MAX_CLAUDE}}", "3").replace("{{AMBER}}", "50").replace("{{RED}}", "75")
        self.assertIn("\nJARVIS_PR_POLL_MIN=0 ", text, "the template sets it off explicitly")
        text += "\nJARVIS_HOST=fakeh\nJARVIS_BATCH_SEC=0\n"
        write(conf, text)
        write(os.path.join(self.root, "handoffs/bin/hosts/fakeh.sh"), "fakeh_read() { :; }\nfakeh_send() { :; }\n")
        for d in ("home", "jh", "cc"):
            os.makedirs(os.path.join(self.tmp, d), exist_ok=True)
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.join(self.tmp, "home"),
                    "JARVIS_HOME": os.path.join(self.tmp, "jh"), "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "cc"),
                    "JARVIS_MODELS_REFRESH_H": "0", "LANG": "C"}

    def jarvis(self, *args):
        return subprocess.run([BASH, "handoffs/bin/jarvis"] + list(args), cwd=self.root, env=self.env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_once_and_status(self):
        p = self.jarvis("watch", "--once")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.gh.calls(), [], "the template's default: off")
        self.assertEqual(self.jarvis("watch", "--pr-status").stdout.decode(), "PR polling: off (JARVIS_PR_POLL_MIN=0)\n")
        with open(os.path.join(self.root, "handoffs/jarvis.conf"), "a") as fh:
            fh.write("JARVIS_PR_POLL_MIN=5\nJARVIS_PR_REPO=github.com/o/r\nJARVIS_GH_BIN=%s\n" % self.gh.path)
        self.gh.repo([pull(1)])
        p = self.jarvis("watch", "--once")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.gh.eps(), ["user", LIST, ic(1), rc(1), rv(1),
                                         "repos/o/r/commits/%s/check-suites?per_page=100&page=1" % sha(1)])
        out = self.jarvis("watch", "--pr-status").stdout.decode()
        self.assertIn("PR polling: every 5 min · github.com/o/r · up to date", out)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.root, "handoffs/.jarvis/pr-state.json")).st_mode), 0o600)
        self.gh.clear()
        self.assertEqual(self.jarvis("watch", "--once").returncode, 0)
        self.assertEqual(self.gh.calls(), [], "not due again for 5 minutes")


class ZZPycacheTest(unittest.TestCase):
    def test_no_pycache(self):
        found = [str(p) for p in (HERE.parent / "plugins").rglob("__pycache__")] + [str(p) for p in HERE.rglob("__pycache__")]
        self.assertEqual(found, [], "nothing above wrote bytecode")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # -I left it off
    import partest
    partest.main()
