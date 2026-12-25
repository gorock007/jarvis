"""watch.pending with PR alerts in it: the optional sixth line, what the five standard lines
project from it, and when a batch that holds PR alerts may wake Jarvis.

A batch with no PR alert is exactly the five lines it always was. With PR alerts it gains
"pr_meta: <json>": the worker events as one opaque urgent aggregate, the PR outbox records,
and the hold reason and due time. opened, kinds and events are then a projection (urgent
first, then one summary per repo/PR/kind), so old readers and the ack token, cksum of
"opened|events", see every alert. Hold and due time are scheduling only: they never change
the token."""
import json
import os
import secrets
import string

from jarvis_core import fsutil, pr_watch, records, textio

META = "pr_meta"
_CHECKS = {"PASSED": "checks passed", "FAILED": "checks FAILED", "NEEDS_APPROVAL": "checks need approval to run"}
_LABEL = {"pr-comment": "comments", "pr-review-comment": "review comments"}
WAITING_SHOWN = 20  # PR numbers named in one "already open" line; the rest are counted
_ORDER = {k: i for i, k in enumerate(pr_watch.KINDS)}


def path(state):
    return os.path.join(state, "watch.pending")


def put(state, opened, kinds, events, nojarvis="", told="", meta=None):
    """The whole batch, written to a 0600 temp file beside it and renamed over it; newlines in
    events become spaces. meta (a dict, or a line kept verbatim) adds the sixth line. False when
    it couldn't be written."""
    text = "opened: %s\nkinds: %s\nevents: %s\nnojarvis: %s\ntold: %s\n" % (
        opened, kinds, events.replace("\n", " "), nojarvis, told or "")
    if meta is not None:
        line = meta if isinstance(meta, str) else json.dumps(meta, separators=(",", ":"), sort_keys=True)
        text += "%s: %s\n" % (META, line.replace("\n", " "))
    alnum = string.ascii_letters + string.digits
    tmp = os.path.join(state, ".pending." + "".join(secrets.choice(alnum) for _ in range(6)))
    try:
        os.makedirs(state, exist_ok=True)
        fsutil.atomic_replace(path(state), text, 0o600, tmp=tmp)
    except OSError:
        return False
    return True


class Pending:
    """watch.pending as read: the five fields, and meta (a valid dict), raw (the sixth line as
    written) and bad (that line is there but isn't valid metadata: held for a manual ack)."""

    def __init__(self, opened="", kinds="", events="", nojarvis="", told="", meta=None, raw=None):
        self.opened, self.kinds, self.events, self.nojarvis, self.told = opened, kinds, events, nojarvis, told
        self.meta, self.raw = meta, raw
        self.bad = raw is not None and meta is None

    def ids(self):
        return {i["id"] for i in self.meta["items"]} if self.meta else set()


def valid_meta(m):
    if not isinstance(m, dict) or m.get("schema") != 1 or not isinstance(m.get("items"), list):
        return False
    u = m.get("urgent")
    if not isinstance(u, dict) or type(u.get("opened")) is not int or not isinstance(u.get("kinds"), str) \
            or not isinstance(u.get("events"), str):
        return False
    return isinstance(m.get("hold", ""), str) and type(m.get("due_at", 0)) is int \
        and all(pr_watch.valid_item(i) for i in m["items"])


def read(state):
    """The batch, or None when there is none."""
    f = path(state)
    if not os.path.isfile(f):
        return None
    try:
        lines = textio.read_lines(f)
    except OSError:
        return None
    g = lambda k: records.value_of(lines, k) or ""  # noqa: E731
    raw = records.value_of(lines, META)
    meta = None
    if raw is not None:
        try:
            meta = json.loads(raw)
        except ValueError:
            meta = None
        if not valid_meta(meta):
            meta = None
    return Pending(g("opened"), g("kinds"), g("events"), g("nojarvis"), g("told"), meta, raw)


def summaries(items):
    """One (kind, " <text>;") per repo/PR/kind: the count summed, the latest revision and head,
    from validated ids and hashes only. The PRs already open when polling was turned on are one
    line per repo."""
    groups, waiting = {}, {}
    for it in items:
        if it["kind"] == "pr-waiting":
            waiting.setdefault(it["repo"], set()).add(it["number"])
            continue
        k = (it["repo"], it["number"], it["kind"])
        g = groups.get(k)
        if g is None:
            groups[k] = dict(it)
        else:
            latest = it if it["seq"] > g["seq"] else g
            groups[k] = dict(latest, count=g["count"] + it["count"], first_at=min(g["first_at"], it["first_at"]))
    out = []
    for repo, nums in sorted(waiting.items()):
        n, shown = len(nums), sorted(nums)[:WAITING_SHOWN]
        out.append(("pr-waiting", " PR polling is on for %s, %d PR%s already open: %s%s;" % (
            repo, n, "" if n == 1 else "s", ", ".join("#%d" % x for x in shown),
            " and %d more" % (n - len(shown)) if n > len(shown) else "")))
    for (repo, n, kind), g in sorted(groups.items(), key=lambda x: (x[0][0], x[0][1], _ORDER[x[0][2]])):
        head, rev = g["head_sha"][:12], g["revision"][:8]
        pr = "PR %s#%d" % (repo, n)
        if kind == "pr-opened":
            text = "%s opened (head %s)" % (pr, head)
        elif kind == "pr-updated":
            text = "%s updated (head %s, rev %s)" % (pr, head, rev)
        elif kind == "pr-checks":
            text = "%s %s (head %s)" % (pr, _CHECKS.get(g.get("state"), "checks finished"), head)
        elif kind == "pr-review":
            text = "%s review %s (id %d, rev %s)" % (pr, g.get("state") or "SUBMITTED", g["object_id"], rev)
            if g["count"] > 1:
                text = "%s reviews: %d changes (latest %s id %d, rev %s)" % (pr, g["count"], g.get("state") or "SUBMITTED", g["object_id"], rev)
        else:
            c = g["count"]
            text = "%s %s: %d change%s (latest id %d, rev %s)" % (pr, _LABEL[kind], c, "" if c == 1 else "s", g["object_id"], rev)
        out.append((kind, " %s;" % " ".join(text.split())))
    return out


def project(meta):
    """(opened, kinds, events) the five lines show for this metadata."""
    u, items = meta["urgent"], meta["items"]
    times = ([u["opened"]] if u["events"] else []) + [i["first_at"] for i in items]
    s = summaries(items)
    return (str(min(times)) if times else "", u["kinds"] + "".join(" " + k for k, _ in s),
            u["events"] + "".join(t for _, t in s))


def new_meta(p):
    """A legacy batch joining PR alerts: its whole payload becomes the urgent aggregate, unparsed."""
    if p is None:
        return {"schema": 1, "urgent": {"opened": 0, "kinds": "", "events": ""}, "items": [], "hold": "", "due_at": 0}
    o = p.opened if p.opened.isdigit() else "0"
    return {"schema": 1, "urgent": {"opened": int(o) if p.events else 0, "kinds": p.kinds, "events": p.events},
            "items": [], "hold": "", "due_at": 0}


def write(state, p, meta):
    """meta projected over the five lines; with no PR item left, the plain five-line batch (or
    none at all). A changed projection clears nojarvis and told: it is a new revision."""
    if not meta["items"]:
        u = meta["urgent"]
        if not u["events"]:
            try:
                os.unlink(path(state))
            except FileNotFoundError:
                pass
            except OSError:
                return False
            return True
        opened = str(u["opened"])
        same = p is not None and (p.opened, p.events) == (opened, u["events"])
        return put(state, opened, u["kinds"], u["events"], p.nojarvis if same else "", p.told if same else "")
    opened, kinds, events = project(meta)
    same = p is not None and (p.opened, p.events) == (opened, events)
    return put(state, opened, kinds, events, p.nojarvis if same else "", p.told if same else "", meta)


def add(meta, kinds, events, items, now):
    """This tick's worker events (urgent) and new outbox records join; a record already here stays as it is."""
    if events:
        u = meta["urgent"]
        if not u["events"]:
            u["opened"] = now
        u["kinds"] += kinds
        u["events"] += events
    have = {i["id"] for i in meta["items"]}
    meta["items"].extend(i for i in items if i["id"] not in have)


def retire(meta, urgent_sent, ids, now):
    """After a delivery: exactly the sent records go, and the urgent events that were sent (a
    worker event that joined meanwhile stays, timed from now)."""
    meta["items"] = [i for i in meta["items"] if i["id"] not in ids]
    if urgent_sent is not None:
        u = meta["urgent"]
        if u["events"].startswith(urgent_sent[1]) and u["kinds"].startswith(urgent_sent[0]):
            u["events"], u["kinds"] = u["events"][len(urgent_sent[1]):], u["kinds"][len(urgent_sent[0]):]
            u["opened"] = now if u["events"] else 0
    meta["hold"], meta["due_at"] = "", 0


def decide(meta, now, batch_sec, polling, band, active, idle, idle_min, warm, cold, amber_min):
    """(action, hold reason, due time): action all (urgent and PR alerts in one wake), urgent
    (worker events only; PR alerts stay) or wait. band and active are called only when needed.

      urgent due + PR      all in green/amber; urgent only in red or with polling off
      PR only              held with polling off, in red, or while workers are active;
                           else due first_at + warm (idle known, under JARVIS_IDLE_MIN) or cold,
                           and in amber no sooner than JARVIS_PR_AMBER_MIN after first_at"""
    u, items = meta["urgent"], meta["items"]
    if u["events"]:
        due_at = u["opened"] + batch_sec
        if now < due_at:
            return "wait", "urgent", due_at
        if not items:
            return "urgent", "", due_at
        if not polling or band() == "red":
            return "urgent", "", due_at
        return "all", "", due_at
    if not items:
        return "wait", "", 0
    if not polling:
        return "wait", "polling-off", 0
    if active():
        return "wait", "workers", 0
    b = band()
    if b == "red":
        return "wait", "red", 0
    first = min(i["first_at"] for i in items)
    warm_ok = idle != "" and idle.isdigit() and int(idle) < idle_min
    due_at = first + (warm if warm_ok else cold)
    reason = "warm" if warm_ok else "cold"
    if b != "green":
        due_at, reason = max(due_at, first + amber_min * 60), "amber"
    return ("all" if now >= due_at else "wait"), reason, due_at
