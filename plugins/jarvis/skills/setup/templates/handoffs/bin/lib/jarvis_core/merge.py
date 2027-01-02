"""jarvis merge, with the listed files a list end to end (a name with spaces, quotes, a leading - or any byte is one
path). Its brief's runs are closed by runs.py; what the worker left running is still bash's,
over the bridge (_bridge merge-leftovers)."""
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

from jarvis_core import Die, bridge, gitio, handoff, logs, openmd, records, runs as runreg, textio

H = "handoffs"
USAGE = ("usage: jarvis merge <handoffs/file.md> [--check] [-m msg] [--outcome clean|corrected|escalated|respawned "
         "[--reason checks|scope|logic|other]] [--no-push] [--keep-open]")
HELP = """%s
Commits exactly the handoff's listed files, with the handoff, its brief and OPEN.md, then pushes and closes the worker.
  --check [--verify [--reuse]]  commit nothing: compare the file list with git status (and run the brief's verify blocks)
  -m msg                        the commit message (otherwise the handoff's title)
  --outcome clean               how the review went; also escalated, respawned
  --outcome corrected --reason checks|scope|logic|other
                                the worker had to fix something: corrected always takes a reason
  --no-push                     commit only
  --keep-open                   leave the worker's terminal open
Several commits for one handoff: commit the first pieces yourself (git commit), then merge. It takes the files still
changed, and accepts those you committed since the worker started. That needs no --force, which drops the file-list check.
Run --check --verify before the first of those commits: it tests the handoff's changes as one.
""" % USAGE
OUTCOMES = ("clean", "corrected", "escalated", "respawned")
REASONS = ("checks", "scope", "logic", "other")
_WORKER = re.compile(r"(?m)^Co-Authored-By: .*> worker$")  # the trailer merge ends its commits with
TRAILERS = (("claude", "Claude Code"), ("codex", "Codex"), ("opencode", "OpenCode"), ("agy", "Antigravity"))


def log_file(ctx, ym):
    """jarvis log's month file; team mode's owner gets one of their own."""
    owner = ctx.config.raw("JARVIS_OWNER") or ""
    return "%s/log/%s%s.md" % (H, ym, "." + owner if owner else "")


def verify_die(msg):
    sys.stdout.flush()
    sys.stderr.write("jarvis merge: %s\n" % msg)
    sys.stderr.flush()
    raise SystemExit(2)


def verify_exec(ctx, ho, reuse):
    """--check --verify: its brief's verify blocks on HEAD + its listed changes, in a worktree
    of their own (jarvis-verify.py, which replaces this process)."""
    cfg = ctx.config
    age = cfg.raw("JARVIS_REUSE_MAX_AGE") or "7200"
    if not age.isdigit() or not age.isascii():
        verify_die("JARVIS_REUSE_MAX_AGE takes whole seconds (0 = never reuse), not '%s'" % age)
    d = os.path.dirname(ctx.lib.rstrip("/"))  # beside lib/, through any symlink to bin/jarvis
    py = os.path.join(d, "jarvis-verify.py")
    if not os.path.isfile(py):
        verify_die("no %s — re-run jarvis:setup (nothing run)" % py)
    argv = [sys.executable, "-I", py, "run", "--root", ctx.root, "--handoff", ho, "--runner", ctx.runner,
            "--bash", ctx.bash, "--max-sec", cfg.raw("JARVIS_VERIFY_MAX_SEC") or "7200",
            "--lock-wait", cfg.raw("JARVIS_LOCK_WAIT") or "3600", "--grace", cfg.raw("JARVIS_STOP_GRACE", ""),
            "--reuse=%d" % reuse, "--max-age", age, "--reuse-env", cfg.raw("JARVIS_REUSE_ENV") or "",
            "--lock-dir", cfg.raw("JARVIS_LOCK_DIR") or os.path.join(ctx.jhome, "locks")]
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(sys.executable, argv, bridge.bridge_env(os.environ))


def _args(args):
    o = {"ho": "", "check": 0, "verify": 0, "reuse": 0, "msg": "", "outcome": "", "reason": "",
         "push": None, "keep": 0, "force": 0, "copt": ""}
    i = 0
    while i < len(args):
        a = args[i]
        val = args[i + 1] if i + 1 < len(args) else ""
        if a in ("-m", "--outcome", "--reason"):
            o[{"-m": "msg", "--outcome": "outcome", "--reason": "reason"}[a]] = val
            o["copt"] = o["copt"] or a
            i += 2
            continue
        if a in ("--no-push", "--keep-open"):
            o["copt"] = o["copt"] or a
        if a == "--check":
            o["check"] = 1
        elif a == "--verify":
            o["verify"] = 1
        elif a == "--reuse":
            o["reuse"] = 1
        elif a == "--no-push":
            o["push"] = "0"
        elif a == "--keep-open":
            o["keep"] = 1
        elif a == "--force":
            o["force"] = 1
        else:
            o["ho"] = a
        i += 1
    return o


def _first_word(s):
    w = textio.words(s)
    return w[0] if w else ""


def _new_lines(path):
    with open(path, "rb") as f:
        return f.read().count(b"\n")


def _say(s):
    sys.stdout.write(s + "\n")


def _committed_since(ctx, brief, files):
    """{file: short commit} for the listed files that Jarvis has committed itself since the brief's worker was
    last spawned, when it splits one handoff into several commits. A commit `jarvis merge` made is another
    handoff's and doesn't count: that this worker's edit to a shared file is in it is nobody's claim. Empty
    without a run on record, as nothing says since when."""
    st = records.RecordStore(ctx.state)
    began = [int(s) for s in (st.get(r, "spawned") for r in (runreg.runs_of(ctx, brief) if brief else [])) if s.isdigit()]
    out = {}
    for f in files if began else []:
        for sha, when, msg, paths in gitio.commits_of(ctx.root, f):
            # the author's time: a rebase onto the remote's new commits keeps it
            if when >= max(began) and not _WORKER.search(msg) and not any(p.startswith(H + "/merged/") for p in paths):
                out[f] = sha
                break
    return out


def cmd_merge(ctx, args):
    if args and args[0] in ("-h", "--help", "help"):
        sys.stdout.write(HELP)
        return 0
    o = _args(args)
    ho, check, verify, reuse = o["ho"], o["check"], o["verify"], o["reuse"]
    outcome, reason = o["outcome"], o["reason"]
    push = o["push"] if o["push"] is not None else ctx.config.raw("JARVIS_PUSH", "")
    root = ctx.root
    at = lambda p: os.path.join(root, p)  # noqa: E731 (bash ran in the checkout: paths as given)
    if verify or reuse:
        if not check:
            verify_die("--verify goes with --check: jarvis merge <handoff> --check --verify")
        if not verify:
            verify_die("--reuse goes with --check --verify: jarvis merge <handoff> --check --verify --reuse")
        if o["copt"]:
            verify_die("%s is for a merge; --check --verify commits nothing" % o["copt"])
        if not os.path.isfile(at(ho)):
            verify_die("usage: jarvis merge <handoffs/file.md> --check --verify")
    if not ho or not os.path.isfile(at(ho)):
        raise Die(USAGE)
    if outcome not in ("",) + OUTCOMES:
        raise Die("--outcome %s: give clean, corrected, escalated or respawned" % outcome)
    if reason not in ("",) + REASONS:
        raise Die("--reason %s: give checks, scope, logic or other" % reason)
    if outcome == "corrected" and not reason:
        raise Die("--outcome corrected needs --reason checks|scope|logic|other (nothing merged)")
    if reason and outcome != "corrected":
        raise Die("--reason goes only with --outcome corrected")
    status = _first_word(handoff.field("status", at(ho)))
    brief = handoff.brief_of(at(ho))
    agent = handoff.field("agent", at(ho))
    files = handoff.listed_files(at(ho))
    if not files:
        raise Die("%s lists no files under ## Files" % ho)
    for f in files:
        if "\n" in f:
            raise Die("%s lists a path with a newline in it under ## Files (%r): fix the list (nothing merged)" % (ho, f))

    _say("%s · status: %s · brief: %s" % (ho, status, brief or "none"))
    entries = gitio.status_entries(root)
    changed = [p for _, p, _ in entries]
    # a staged rename (git mv) shows only its new path; its old one is a change all the same
    gone = {orig for xy, _, orig in entries if orig and "R" in xy}
    seen = set(changed) | gone
    bad = 0
    early = _committed_since(ctx, brief, [f for f in files if f not in seen])
    for f in files:
        if verify:
            break  # the verifier's strict reading of ## Files gives the verdict
        if f in seen:
            pass
        elif os.path.exists(at(f)) and gitio.check_ignore(root, f):
            _say("  · git-ignored, won't be committed: %s" % f)  # merge skips it, as git add would refuse it
        elif f in early:
            _say("  · already committed in %s: %s" % (early[f], f))
        else:
            _say("  ✗ listed but not changed: %s" % f)
            bad = 1
    listed = set(files)
    other = [p for p in changed if not p.startswith(H + "/") and p not in listed]
    if other:
        _say("  other changes in the checkout (another worker's, or missing from this list):")
        for p in other[:12]:
            _say("    " + p)
    for line in textio.split_lines(gitio.diff_stat(root, files)):
        _say("  " + line)
    for f in files:
        if not gitio.is_tracked(root, f) and os.path.isfile(at(f)):
            _say("   new: %s (%d lines)" % (f, _new_lines(at(f))))
    if verify:
        verify_exec(ctx, ho, reuse)
    if check:
        return bad
    return _commit(ctx, o, ho, status, brief, agent, files, bad, push)


def _telemetry(ctx, dest, sha, status, brief, outcome, reason, runs):
    """One handoff.merged once the handoff is archived, closed or not, committed or not. Its merge_id is
    the archived path and the commit, so a repeat is the same event. It is attributed to the telemetry runs
    of this brief's registry runs that the merge found (their recorded spawns), else to none: never one per
    closed terminal, never a guess. review_outcome is --outcome's, None when none was given."""
    try:
        merge_id = hashlib.sha256(("%s\0%s" % (dest, sha)).encode("utf-8")).hexdigest()[:32]
        spawns = set()
        st = records.RecordStore(ctx.state)
        for r in runs:
            sp = st.get(r, "spawned")
            if sp.isdigit():
                spawns.add((r, int(sp) * 1000))
        ids = []
        if spawns:
            mod = runreg.telemetry_module(ctx)
            if mod is not None:
                for e in mod.read_events(ctx.rootp, jarvis_home=ctx.jhome or None)["events"]:
                    if (e["event"] == "run.start" and e["role"] == "worker" and e["run_id"] not in ids
                            and (e["native_run"], e["started_at_ms"]) in spawns):
                        ids.append(e["run_id"])
        runreg.telemetry_emit(ctx, {
            "event": "handoff.merged", "source": "merge", "brief": runreg._rel(brief), "source_key": "merge:" + merge_id,
            "handoff": {"path": runreg._rel(dest), "merge_id": merge_id,
                        "status": status if status in ("done", "partial", "blocked") else None,
                        "review_outcome": outcome or None, "reason_code": reason or None, "attributed_run_ids": ids}})
    except Exception:  # noqa: BLE001 (telemetry never fails a merge)
        pass


VISION_TIMEOUT = 5            # seconds `vision emit merge` may take before it is killed
VISION_MAX_LIST = 20          # vision keeps at most 20 cited ids and 20 files
VISION_ID = re.compile(r"\bm-[0-9a-f]{12}\b")


def _vision_bin(cfg):
    """hooks.sh's vision_bin: JARVIS_VISION_BIN alone when set (no fallback), else vision on PATH, else
    ~/.local/bin/vision; an executable regular file, or "" (none)."""
    b = cfg.raw("JARVIS_VISION_BIN", "")
    if not b:
        b = shutil.which("vision") or os.path.join(os.environ.get("HOME", ""), ".local/bin/vision")
    if "/" not in b:
        b = shutil.which(b) or ""
    return b if b and os.path.isfile(b) and os.access(b, os.X_OK) else ""


def _repo_rel(root, p):
    """p as a repo-relative path (backticks dropped, an absolute one inside the checkout made relative), or ""
    when it isn't one: vision refuses an absolute or escaping path, and none leaves the checkout's own names."""
    p = (p or "").strip("`")
    if not p:
        return ""
    if os.path.isabs(p):
        r = root.rstrip("/") + "/"
        if not p.startswith(r):
            return ""
        p = p[len(r):]
    p = os.path.normpath(p)
    return "" if p in (".", "") or p == ".." or p.startswith("../") or p.startswith("/") else p


def _cited(path):
    """The brief's `- Vision:` ids, as vision's own backfill reads them: unique, in order, at most 20."""
    try:
        with open(path, "rb") as f:
            text = f.read(262144).decode("utf-8", "replace")
    except OSError:
        return []
    ids = []
    for line in text.splitlines():
        if line.lstrip().startswith("- Vision:"):
            ids.extend(i for i in VISION_ID.findall(line) if i not in ids)
    return ids[:VISION_MAX_LIST]


def _read_rec(path):
    d = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"^(\w+): ?(.*)$", line.rstrip("\n"))
                if m:
                    d[m.group(1)] = m.group(2)
    except OSError:
        pass
    return d


def _verified(ctx, ho, sha, compare):
    """Whether a --check --verify pass covers exactly what this commit merged. The attempts considered are
    this handoff's (its result's handoff: is ho's repo-relative path) at the commit's parent (head: is
    sha^, so the verified HEAD is the one merged onto, no catch-up or other commit in between) whose tree
    holds the same bytes as the commit at every listed path it committed (`git diff-tree --quiet`, the
    handoff itself left out). The newest of those (by ended_ns, else its start) must have passed: status
    passed or reused, exit 0, cleanup ok. Anything unreadable or missing (no parent, a tree object gone) is
    False, never a guess."""
    base = os.path.join(ctx.state, "verify-results")
    want = _repo_rel(ctx.root, ho)
    rc, out = gitio._git(ctx.root, "rev-parse", "-q", "--verify", sha + "^")
    parent = gitio._first_line(out).strip() if rc == 0 else ""
    if not want or not parent or not os.path.isdir(base):
        return False
    newest = None
    for n in sorted(os.listdir(base)):
        r = _read_rec(os.path.join(base, n, "result"))
        if r.get("handoff") != want or r.get("head") != parent or not re.fullmatch(r"[0-9a-f]{40,64}", r.get("tree", "")):
            continue
        if compare and gitio._git(ctx.root, "diff-tree", "--quiet", "-r", r["tree"], sha, "--",
                                  *gitio._lit(compare), out=False)[0] != 0:
            continue
        ens, start = r.get("ended_ns", ""), r.get("started", "")
        order = (int(ens) if ens.isdigit() else int(start) * 10 ** 9 if start.isdigit() else 0, n)
        if newest is None or order > newest[0]:
            newest = (order, r)
    if newest is None:
        return False
    r = newest[1]
    return r.get("status") in ("passed", "reused") and r.get("exit") == "0" and r.get("cleanup") == "ok"


def _vision_warn(why):
    sys.stdout.flush()
    sys.stderr.write("jarvis: warning: vision emit merge failed (%s); the merge itself is done\n" % why)
    sys.stderr.flush()


def _vision_emit(ctx, ho, dest, status, outcome, reason, title, brief, files, committed):
    """JARVIS_VISION=1: one best-effort `vision emit merge` for a committed merge,
    its arguments an allowlist: the full SHA, the merged handoff's path, outcome, status, reason, title,
    brief, --verified, the brief's `- Vision:` ids and at most 20 listed files; never a diff, OPEN.md or the
    handoff's body. Bounded at VISION_TIMEOUT s (its process group killed past it). No binary, a timeout,
    a failure: one warning line on stderr, and the merge's outcome and exit code are untouched."""
    root = ctx.root
    try:
        b = _vision_bin(ctx.config)
        if not b:
            _vision_warn("no vision CLI: JARVIS_VISION_BIN, vision on PATH or ~/.local/bin/vision")
            return
        rc, out = gitio._git(root, "rev-parse", "HEAD")
        sha = gitio._first_line(out).strip() if rc == 0 else ""
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            _vision_warn("no full commit id for HEAD")
            return
        argv = [b, "--repo-root", root, "emit", "merge", "--sha", sha, "--handoff=" + dest,
                "--outcome", outcome, "--status", status]
        if reason:
            argv.append("--reason=" + reason)
        if title:
            argv.append("--title=" + title[:200])
        br = _repo_rel(root, brief)
        if br:
            argv.append("--brief=" + br)
        compare = [f for f in files if f != ho and f in committed]
        if _verified(ctx, ho, sha, compare):
            argv.append("--verified")
        if br:
            argv += ["--cited=" + i for i in _cited(os.path.join(root, br))]
        kept = []
        for f in files:
            r = _repo_rel(root, f)
            if r and f != ho and r not in kept:
                kept.append(r)
        argv += ["--file=" + f for f in kept[:VISION_MAX_LIST]]
        sys.stdout.flush()
        sys.stderr.flush()
        p = subprocess.Popen(argv, cwd=root, env=bridge.bridge_env(os.environ), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
        try:
            _, err = p.communicate(timeout=VISION_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)  # its own session: whatever it started goes with it
            except OSError:
                pass
            p.wait()
            p.stderr.close()
            _vision_warn("timed out after %d s, stopped" % VISION_TIMEOUT)
            return
        if p.returncode != 0:
            first = textio.split_lines(textio.decode(err or b""))[:1]
            line = re.sub(r"[\x00-\x1f\x7f]", " ", first[0]).strip()[:160] if first else ""
            _vision_warn("exit %d%s" % (p.returncode, ": " + line if line else ""))
    except Exception as e:  # noqa: BLE001 (merge evidence never fails a merge)
        _vision_warn(e.strerror if isinstance(e, OSError) and e.strerror else type(e).__name__)


def _lead_pushes(ctx):
    """Whether the push is left to the Claude Code session that runs this merge. Its security-guidance plugin
    reviews what a `git push` command of the session's own sends, and never sees one jarvis runs: the merge's
    commit would reach the remote with no review. So: inside Claude Code, with that plugin on (the last of
    the user's, the project's and the local settings that names it wins) and its review not switched off."""
    env = os.environ
    if not env.get("CLAUDECODE"):
        return False
    if (env.get("SECURITY_GUIDANCE_DISABLE") == "1" or env.get("SG_PUSH_SWEEP", "").strip().lower() in ("0", "off")
            or "0" in [env.get(k) for k in ("ENABLE_SECURITY_REMINDER", "ENABLE_CODE_SECURITY_REVIEW", "ENABLE_COMMIT_REVIEW")]):
        return False
    on = {}
    for p in (os.path.join(ctx.claude_dir, "settings.json"), os.path.join(ctx.root, ".claude/settings.json"),
              os.path.join(ctx.root, ".claude/settings.local.json")):
        try:
            with open(p, encoding="utf-8") as f:
                plugins = json.load(f).get("enabledPlugins")
            on.update((k, v) for k, v in plugins.items() if k.startswith("security-guidance@"))
        except (OSError, ValueError, AttributeError):  # missing, not JSON, or not the shape Claude Code writes
            continue
    return any(v is True for v in on.values())


def _commit(ctx, o, ho, status, brief, agent, files, bad, push):
    """The merge itself: commit, push, close the brief's runs, outcome, leftovers."""
    root, cfg = ctx.root, ctx.config
    at = lambda p: os.path.join(root, p)  # noqa: E731 (bash ran in the checkout: paths as given)
    outcome, reason, keep, force = o["outcome"], o["reason"], o["keep"], o["force"]
    if status == "blocked":
        raise Die("status is blocked — answer its questions first")
    if bad and not force:
        raise Die("file list doesn't match git status — send it back, or --force")
    owner = cfg.raw("JARVIS_OWNER") or "<name>"
    if ctx.team_role == "contributor":
        b, cur = gitio.default_branch(root), gitio.current_branch(root)
        if not cur:
            raise Die("contributor Jarvis: HEAD is detached. Start a branch first: git switch -c %s/<topic> origin/%s" % (owner, b))
        if cur == b:
            raise Die("contributor Jarvis: never commit on %s. Start a branch first: git switch -c %s/<topic> origin/%s" % (b, owner, b))
    elif ctx.team_role != "lead":
        raise Die("JARVIS_ROLE=%s in %s: give lead or contributor" % (ctx.team_role, ctx.team_conf))
    has_remote = bool(gitio.remotes(root))
    if push == "1" and has_remote:
        msg, err = gitio.catch_up(root)
        if err:
            raise Die(err)
        if msg:
            _say(msg)

    gd = gitio.git_dir(root)
    if gd and not os.access(gd, os.W_OK):   # before anything moves
        raise Die("can't write %s, so there is no committing from here (nothing merged). If your agent runs commands in a "
                  "sandbox, run this one outside it" % gd)
    os.makedirs(at(H + "/merged"), exist_ok=True)
    dest = "%s/merged/%s" % (H, os.path.basename(ho))
    old_tracked = gitio.is_tracked(root, ho)
    openp = os.environ.get("JARVIS_CORE_OPEN") or ctx.open  # as bash names it, in what it prints
    # a handoff that lists itself would be staged at the path it just left
    paths = [f for f in files if f != ho] + [dest]
    if old_tracked:
        paths.append(ho)
    if brief and os.path.isfile(at(brief)):
        paths.append(brief)
    if os.path.isfile(at(openp)):
        # an absolute OPEN inside the checkout goes to git relative, as a :(literal) pathspec needs
        inside = os.path.isabs(openp) and (openp + "/").startswith(root.rstrip("/") + "/")
        paths.append(os.path.relpath(openp, root) if inside else openp)
    lf = log_file(ctx, time.strftime("%Y-%m"))
    if os.path.isfile(at(lf)):
        paths.append(lf)  # jarvis log's month file (an owner's own in team mode)
    # git add refuses an ignored, untracked path (a repo keeping handoffs/ local):
    # leave those out, before anything moves; check-ignore skips tracked ones
    skipped = [p for p in paths if gitio.check_ignore(root, p)]
    # it refuses one neither on disk nor in the index too. What git rm or git mv took is still in HEAD, so
    # commit takes it; any other is a name --force let through, and there is nothing to commit
    off = [f for f in files if f in paths and not os.path.lexists(at(f)) and not gitio.is_tracked(root, f)]
    nofile = [f for f in off if not gitio.in_head(root, f)]
    paths = [p for p in paths if p not in skipped and p not in nofile]
    skipped_s = "".join(" " + p for p in skipped)
    br = bridge.Bridge(ctx)
    runs = runreg.brief_runs(ctx, brief) if brief else []
    if brief:
        openmd.drop(ctx.open, brief)
    openmd.drop(ctx.open, os.path.basename(ho))
    try:
        os.replace(at(ho), at(dest))
    except OSError as e:
        sys.stderr.write("mv: %s → %s: %s\n" % (ho, dest, e.strerror or e))

    again = ". The handoff has moved to %s: once that is fixed, merge it from there: %s/bin/jarvis merge %s" % (dest, H, dest)
    sha = title = by_hand = ""
    if paths:
        if skipped:
            _say("merge: not committed (git-ignored):" + skipped_s)
        if nofile:
            _say("merge: not committed (no such file): " + " ".join(nofile))
        if not gitio.add(root, [p for p in paths if p not in off]):
            raise Die("git add failed" + again)
        try:
            first = textio.read_lines(at(dest))[:1]
        except OSError:
            first = []
        if first and first[0].startswith("#"):
            title = first[0][1:].lstrip(" \t\n\v\f\r")
        msg = o["msg"] or title
        trailer = None
        for prefix, name in TRAILERS:
            if agent.startswith(prefix):
                w = textio.words(agent)
                trailer = "Co-Authored-By: %s <%s> worker" % (name, w[1] if len(w) > 1 else "")
                break
        if not gitio.commit(root, msg, paths, trailer):
            raise Die("commit failed" + again)
        sha = gitio.head_short(root)
        line = "merged %s · %d files" % (sha, len(files))
        stop_detail = "merged " + sha
        if push == "1":
            if not has_remote:
                line += " · not pushed (no remote)"
            elif _lead_pushes(ctx):
                by_hand = "git push -u origin HEAD" if ctx.team_role == "contributor" else "git push"
                line += " · NOT PUSHED YET"
            elif ctx.team_role == "contributor":
                if gitio.push(root, contributor=True):
                    line += " · pushed " + gitio.current_branch(root)
                else:
                    line += " · push FAILED (run git push -u origin HEAD)"
            elif gitio.push(root):
                line += " · pushed"
            else:
                line += " · push FAILED (run git push)"
        else:
            line += " · not pushed"
    else:
        line = "merge: filed %s with no commit (every path is git-ignored):%s" % (dest, skipped_s)
        stop_detail = "filed with no commit"

    closed, note = 0, ""
    open_list = "".join(r + " " for r in runs)
    store = records.RecordStore(ctx.state)
    if not runs:
        note = ("no worker terminal recorded for %s: nothing closed. If one is open: handoffs/bin/jarvis close <terminal>"
                % (brief or "this handoff (it names no brief)"))
    elif keep:
        note = "--keep-open: nothing closed; still open: %s. Later: handoffs/bin/jarvis close <terminal>" % open_list
    else:
        closed = 1
        for r in runs:
            # a terminal from before the registry gets a record, so the close is verified and kept
            if records.run_ok(r) and not os.path.isfile(store.path(r)):
                store.update(r, [("run", r), ("brief", brief), ("host", ctx.host), ("state", "running")])
            ok, out = runreg.stop_run(ctx, r, "merged", stop_detail, dest, br=br)
            if not ok:
                closed = 0
            line += " · " + out
    if outcome:
        rec = []
        for r in runs:
            if not records.run_ok(r) or not os.path.isfile(store.path(r)):
                continue
            store.update(r, [("merge_outcome", outcome)] + ([("merge_reason", reason)] if reason else []))
            rec.append(r)
        logs.audit(ctx.state, "merge-outcome", ",".join(rec) or "-", brief,
                   "outcome=%s reason=%s" % (outcome, reason or "-"), sha or "-")
        jev = os.path.join(os.path.dirname(ctx.lib.rstrip("/")), "jev.sh")
        if brief and os.access(jev, os.X_OK):
            sys.stdout.flush()
            subprocess.run([jev, "outcome", brief, outcome] + ([reason] if reason else []), cwd=root,
                           env=bridge.bridge_env(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # merge evidence: only a real commit (sha), never a no-commit filing; a failed push still counts
        if sha and status in ("done", "partial") and cfg.raw("JARVIS_VISION", "") == "1":
            _vision_emit(ctx, ho, dest, status, outcome, reason, title, brief, files, set(paths))
    if os.path.isfile(at(dest)):
        _telemetry(ctx, dest, sha, status, brief, outcome, reason, runs)
    name = os.path.basename(openp)
    _say("%s · %s updated %s" % (line, name, "in the same commit" if paths else "without a commit"))
    if note:
        _say(note)
    if by_hand:
        _say("→ now run this yourself, as a command of its own: %s\n  (the security review covers what your own push "
             "sends, and can't see one jarvis makes; after a batch of merges, one push is enough)" % by_hand)
    if brief and os.path.isfile(at(brief)):
        sys.stdout.flush()
        sys.stderr.flush()
        subprocess.run(br.argv("merge-leftovers", brief, dest, str(closed)), cwd=root, env=br.env,
                       stdin=subprocess.DEVNULL)
    return 0
