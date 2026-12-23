"""jarvis merge: lib/merge.sh's cmd_merge, its output and exit codes unchanged, with the
listed files a list end to end (a name with spaces, quotes, a leading - or any byte is one
path). Its brief's runs are closed by runs.py; what the worker left running is still bash's,
over the bridge (_bridge merge-leftovers).

A brief whose run has its own worktree (worktree_state active or kept; --run <id> picks one of
several) merges from that tree: jarvis-worktree.py stages the listed files onto HEAD (as they
are, or through a 3-way merge when HEAD changed them since the tree's base), and the merge
writes them into this checkout only when nothing stands in the way: no conflict, no commit in
the tree, no listed path with uncommitted changes here (--force never passes those). Then the
usual commit, close and leftovers, and the tree is archived and removed."""
import hashlib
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
         "[--reason checks|scope|logic|other]] [--no-push] [--keep-open] [--run <id>]")
OUTCOMES = ("clean", "corrected", "escalated", "respawned")
REASONS = ("checks", "scope", "logic", "other")
TRAILERS = (("claude", "Claude Code"), ("codex", "Codex"), ("opencode", "OpenCode"), ("agy", "Antigravity"))
PR_FIX_REFUSAL = ("pr-fix worktrees never merge into the shared checkout: review the handoff/tree diff against "
                  "its pinned base, export/archive the patch, and let the lead apply/publish it in a separate "
                  "lead-owned checkout of the verified PR branch")


def log_file(ctx, ym):
    """jarvis log's month file; team mode's owner gets one of their own."""
    owner = ctx.config.raw("JARVIS_OWNER") or ""
    return "%s/log/%s%s.md" % (H, ym, "." + owner if owner else "")


def verify_die(msg):
    sys.stdout.flush()
    sys.stderr.write("jarvis merge: %s\n" % msg)
    sys.stderr.flush()
    raise SystemExit(2)


def verify_exec(ctx, ho, reuse, source="", tree=""):
    """--check --verify: its brief's verify blocks on HEAD + its listed changes, in a worktree
    of their own (jarvis-verify.py, which replaces this process). A worker worktree's run: the
    listed files as staged (source), the tree for what isn't listed."""
    cfg = ctx.config
    age = cfg.raw("JARVIS_REUSE_MAX_AGE") or "7200"
    if not age.isdigit() or not age.isascii():
        verify_die("JARVIS_REUSE_MAX_AGE takes whole seconds (0 = never reuse), not '%s'" % age)
    d = os.path.dirname(ctx.runner)
    py = os.path.join(d, "jarvis-verify.py")
    if not os.path.isfile(py):
        verify_die("no %s — re-run jarvis:setup (nothing run)" % py)
    argv = [sys.executable, "-I", py, "run", "--root", ctx.root, "--handoff", ho, "--runner", ctx.runner,
            "--bash", ctx.bash, "--max-sec", cfg.raw("JARVIS_VERIFY_MAX_SEC") or "7200",
            "--lock-wait", cfg.raw("JARVIS_LOCK_WAIT") or "3600", "--grace", cfg.raw("JARVIS_STOP_GRACE", ""),
            "--reuse=%d" % reuse, "--max-age", age, "--reuse-env", cfg.raw("JARVIS_REUSE_ENV") or "",
            "--lock-dir", cfg.raw("JARVIS_LOCK_DIR") or os.path.join(os.environ.get("HOME", ""), ".jarvis/locks")]
    if source:
        argv += ["--source", source] + (["--worktree", tree] if tree else [])
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(sys.executable, argv, bridge.bridge_env(os.environ))


def _args(args):
    o = {"ho": "", "check": 0, "verify": 0, "reuse": 0, "msg": "", "outcome": "", "reason": "",
         "push": None, "keep": 0, "force": 0, "copt": "", "run": ""}
    i = 0
    while i < len(args):
        a = args[i]
        val = args[i + 1] if i + 1 < len(args) else ""
        if a in ("-m", "--outcome", "--reason"):
            o[{"-m": "msg", "--outcome": "outcome", "--reason": "reason"}[a]] = val
            o["copt"] = o["copt"] or a
            i += 2
            continue
        if a == "--run":
            if not val:
                raise Die("--run takes a run id")
            o["run"] = val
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


def _plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def _tree_run(ctx, brief, want):
    """The run whose worktree this merge takes, or "": none of the brief's runs has one (the shared checkout)."""
    cand = runreg.tree_runs(ctx, brief) if brief else []
    if want:
        r = runreg.run_resolve(ctx, want)
        if r not in cand:
            raise Die("--run %s: not a run of %s with a worktree%s" % (
                want, brief or "this handoff's brief", " (those: %s)" % " ".join(cand) if cand else ""))
        return r
    if len(cand) > 1:
        raise Die("%s has %d runs with a worktree: %s; say which: --run <id> (nothing merged)" % (
            brief, len(cand), " ".join(cand)))
    return cand[0] if cand else ""


def _stage(ctx, run, files, head=""):
    """jarvis-worktree.py stage of the run's tree: (exit code, its JSON). 0 staged, 3 conflict, else refused."""
    wid = runreg.store(ctx).get(run, "worktree_id")
    flags = ["--id", wid] + (["--head", head] if head else [])
    for f in files:
        flags += ["--path", f]
    return runreg.wt(ctx, "stage", *flags)


def _slug(p):
    """A handoff's or brief's name less its .md and leading YYYY-MM-DD-HHMM- stamp."""
    return re.sub(r"^\d{4}-\d{2}-\d{2}-\d{4}-", "", os.path.basename(p)[:-3] if p.endswith(".md") else os.path.basename(p))


def _pr_fix(ctx, ho, brief, run):
    """A pr-fix handoff, which merge never takes. Any of: the brief's worktree-purpose: header says so; a pr-fix
    run of any state (its tree since removed or adopted too, so it can't fall through to the shared checkout) whose
    brief is this handoff's brief or the handoff itself, however spelt (./x, /checkout/x, `x`), or, for a handoff
    naming no brief, has its slug; the tree run's own manifest says so (an older or incomplete record). Dies, nothing
    merged, when that manifest can't be read: it can't be ruled out."""
    at = lambda p: os.path.normpath(os.path.join(ctx.root, p.strip("`")))  # noqa: E731
    if brief and _first_word(handoff.field("worktree-purpose", at(brief))) == "pr-fix":
        return True
    st = runreg.store(ctx)
    mine = {at(p) for p in (ho, brief) if p}
    for r in runreg._files(st.dir):
        rb = textio.words(st.get(r, "brief"))
        if st.get(r, "worktree_purpose") == "pr-fix" and rb and (
                at(rb[0]) in mine or (not brief and _slug(rb[0]) == _slug(ho))):
            return True
    wid = st.get(run, "worktree_id") if run else ""
    if not wid:
        return False
    rc, d = runreg.wt(ctx, "describe", "--id", wid)
    if rc != 0:
        raise Die("worktree %s of run %s: its manifest can't be read (%s), so it can't be ruled out as a pr-fix "
                  "tree: jarvis doctor shows it (nothing merged)" % (wid, run, d.get("error") or "describe failed"))
    return (d.get("manifest") or {}).get("purpose") == "pr-fix"


def _dirty_here(root, files):
    """The listed paths with uncommitted changes in this checkout (another worker's)."""
    seen = {p for _, p, _ in gitio.status_entries(root)}
    return [f for f in files if f in seen]


def _stage_lines(ctx, brief, ho, rc, d):
    """The stage's verdict as summary lines; (lines, hard): hard is a conflict or a refusal, never --force-able."""
    base = (d.get("base") or "")[:7]
    if rc not in (0, 3):
        return ["  ✗ " + (d.get("error") or "the worktree couldn't be staged")], True
    up = d.get("upstream") or []
    moved = "HEAD moved %s since base %s" % (_plural(d.get("behind") or 0, "commit"), base)
    if rc == 3:
        return ["  ✗ %s; listed files changed upstream: %s → CONFLICT in %s" % (
                    moved, ", ".join(up) or "none", ", ".join(d.get("conflicts") or [])),
                "    nothing can merge from this tree; redo the work on a fresh one: handoffs/bin/jarvis spawn %s "
                "--after %s --attach %s" % (brief, ho, d.get("patch") or "?")], True
    if not d.get("behind"):
        return [], False
    return ["  %s; listed files changed upstream: %s" % (moved, (", ".join(up) + " → 3-way: clean") if up else "none")], False


def _tree_check(ctx, ho, brief, files, run, verify):
    """merge's summary for a worktree run, against the tree instead of this checkout. (bad, hard, stage rc, stage JSON):
    bad = a listed-vs-changed mismatch (--force passes it), hard = a conflict, a refusal or a listed path dirty here."""
    root, st = ctx.root, runreg.store(ctx)
    tree, wid = st.get(run, "worktree"), st.get(run, "worktree_id")
    at = lambda p: os.path.join(tree, p)  # noqa: E731
    _say("  worktree %s · run %s · %s" % (wid, runreg.short(run), tree))
    use = [f for f in files if f != ho]
    bad = hard = 0
    if not os.path.isdir(tree):
        _say("  ✗ its tree is gone: %s" % tree)
        return 1, 1, 1, {}
    rc_d = runreg.wt(ctx, "describe", "--id", wid)[1]
    seeded = [x for x in ((rc_d.get("manifest") or {}).get("seeded") or "").split("\t") if x]
    skip = lambda p: any(p == x or p.startswith(x + "/") for x in seeded)  # noqa: E731
    entries = [(xy, p, orig) for xy, p, orig in gitio.status_entries(tree) if not skip(p)]
    seen = {p for _, p, _ in entries} | {orig for _, _, orig in entries if orig}
    for f in use:
        if verify:
            break  # the verifier's strict reading of ## Files gives the verdict
        if f in seen:
            pass
        elif os.path.exists(at(f)) and gitio.check_ignore(tree, f):
            _say("  · git-ignored, won't be committed: %s" % f)
        else:
            _say("  ✗ listed but not changed: %s" % f)
            bad = 1
    other = [p for _, p, _ in entries if p not in set(files)]
    if other:
        _say("  other changes in the worktree (archived at merge, not merged):")
        for p in other[:12]:
            _say("    " + p)
    for p in runreg.tree_handoffs(tree, brief):
        _say("  ✗ handoff written inside worktree %s: move it to handoffs/ (%s)" % (wid, p))
        bad = 1
    rc, d = _stage(ctx, run, use)
    lines, hard = _stage_lines(ctx, brief, ho, rc, d)
    for line in lines:
        _say(line)
    for f in _dirty_here(root, use):
        _say("  ✗ %s has uncommitted changes in the main checkout (another worker's?)" % f)
        hard = 1
    if rc == 0:
        for line in textio.split_lines(d.get("stat") or ""):
            _say("  " + line)
        files_dir = d.get("files") or ""
        for f in use:
            p = os.path.join(files_dir, f)
            if not gitio.is_tracked(root, f) and os.path.isfile(p) and not os.path.islink(p):
                _say("   new: %s (%d lines)" % (f, _new_lines(p)))
    return bad, int(bool(hard)), rc, d


def cmd_merge(ctx, args):
    o = _args(args)
    ho, check, verify, reuse = o["ho"], o["check"], o["verify"], o["reuse"]
    outcome, reason, keep, force = o["outcome"], o["reason"], o["keep"], o["force"]
    push = o["push"] if o["push"] is not None else ctx.config.raw("JARVIS_PUSH", "")
    root, cfg = ctx.root, ctx.config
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
        raise Die("--outcome corrected needs --reason checks|scope|logic|other")
    if reason and outcome != "corrected":
        raise Die("--reason goes only with --outcome corrected")
    status = _first_word(handoff.field("status", at(ho)))
    brief = _first_word(handoff.field("brief", at(ho)))
    agent = handoff.field("agent", at(ho))
    files = handoff.listed_files(at(ho))
    if not files:
        raise Die("%s lists no files under ## Files" % ho)
    for f in files:
        if "\n" in f:
            raise Die("%s lists a path with a newline in it under ## Files (%r): fix the list (nothing merged)" % (ho, f))

    _say("%s · status: %s · brief: %s" % (ho, status, brief or "none"))
    tr = _tree_run(ctx, brief, o["run"])
    if _pr_fix(ctx, ho, brief, tr):
        raise Die(PR_FIX_REFUSAL + " (nothing merged)")
    if tr:
        return _merge_tree(ctx, o, ho, status, brief, agent, files, tr, push)
    entries = gitio.status_entries(root)
    changed = [p for _, p, _ in entries]
    # a staged rename (git mv) shows only its new path; its old one is a change all the same
    # (unless a new file now stands at the old path: then it is an ordinary change, added as one)
    gone = {orig for xy, _, orig in entries if orig and xy[0] == "R"} - set(changed)
    seen = set(changed) | gone
    bad = 0
    for f in files:
        if verify:
            break  # the verifier's strict reading of ## Files gives the verdict
        if f in seen:
            pass
        elif os.path.exists(at(f)) and gitio.check_ignore(root, f):
            _say("  · git-ignored, won't be committed: %s" % f)  # merge skips it, as git add would refuse it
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
    return _commit(ctx, o, ho, status, brief, agent, files, bad, gone, push)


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
    b = cfg.raw("JARVIS_VISION_BIN", "") or os.environ.get("JARVIS_VISION_BIN", "")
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
    """JARVIS_VISION=1: one best-effort `vision emit merge` for a committed merge (design.md, Capture step 3),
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


def _merge_tree(ctx, o, ho, status, brief, agent, files, run, push):
    """merge, a worktree run: the summary against its tree and its stage; --check --verify verifies the staged
    bytes; a merge stages again after catching up, writes the stage into this checkout (apply), commits as usual,
    then archives and removes the tree. cmd_merge has already refused a pr-fix run."""
    check, verify = o["check"], o["verify"]
    bad, hard, rc, d = _tree_check(ctx, ho, brief, files, run, verify)
    if verify:
        if rc != 0:
            sys.stdout.flush()
            _say("verify: not run: %s" % ("the listed changes conflict with HEAD" if rc == 3 else
                                          "the worktree can't be staged"))
            return 1
        verify_exec(ctx, ho, o["reuse"], d.get("files") or "", runreg.store(ctx).get(run, "worktree"))
    if check:
        return 1 if bad or hard else 0
    return _commit(ctx, o, ho, status, brief, agent, files, bad, set(), push, tree=(run, hard))


def _apply_tree(ctx, ho, brief, files, run):
    """After catching up: stage again on the new HEAD and write it into this checkout, or die with nothing merged."""
    use = [f for f in files if f != ho]
    rc, d = _stage(ctx, run, use)
    if rc != 0:
        lines, _ = _stage_lines(ctx, brief, ho, rc, d)
        for line in lines:
            _say(line)
        raise Die("%s (nothing merged)" % ("the listed changes conflict with HEAD" if rc == 3 else
                                           d.get("error") or "the worktree can't be staged"))
    dirty = _dirty_here(ctx.root, use)
    if dirty:
        raise Die("%s %s uncommitted changes in the main checkout (another worker's?) (nothing merged)" % (
            ", ".join(dirty), "has" if len(dirty) == 1 else "have"))
    rc, a = runreg.wt(ctx, "apply", "--id", runreg.store(ctx).get(run, "worktree_id"), "--head", d.get("head") or "")
    if rc != 0:
        if a.get("restored") is False:
            raise Die("%s: nothing merged (look before anything else)" % a.get("error"))
        raise Die("%s: nothing merged; main checkout restored" % (a.get("error") or "apply failed"))
    if d.get("behind"):
        _say("merge: worktree %s staged onto HEAD %s (%s)" % (
            runreg.store(ctx).get(run, "worktree_id"), (d.get("head") or "")[:7],
            "3-way merge" if d.get("mode") == "merged" else "listed files unchanged upstream"))
    return use


def _commit(ctx, o, ho, status, brief, agent, files, bad, gone, push, tree=None):
    """The merge itself: commit, push, close the brief's runs, outcome, leftovers. tree = (run, hard) for a worktree
    run: its stage is written here after catching up, and its tree finished after the close."""
    root, cfg = ctx.root, ctx.config
    at = lambda p: os.path.join(root, p)  # noqa: E731 (bash ran in the checkout: paths as given)
    outcome, reason, keep, force = o["outcome"], o["reason"], o["keep"], o["force"]
    if status == "blocked":
        raise Die("status is blocked — answer its questions first")
    if tree and tree[1]:
        raise Die("the worktree's changes can't merge as they are (the ✗ above; --force doesn't pass these) "
                  "(nothing merged)")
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
    applied = _apply_tree(ctx, ho, brief, files, tree[0]) if tree else []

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
    paths = [p for p in paths if p not in skipped]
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

    sha = title = ""
    if paths:
        if skipped:
            _say("merge: not committed (git-ignored):" + skipped_s)
        # git mv's old path is in neither the tree nor the index: git add would refuse it, commit takes it
        if not gitio.add(root, [p for p in paths if p not in gone]):
            raise Die("git add failed")
        title = ""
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
            raise Die("commit failed")
        sha = gitio.head_short(root)
        line = "merged %s · %d files" % (sha, len(files))
        stop_detail = "merged " + sha
        if push == "1":
            if not has_remote:
                line += " · not pushed (no remote)"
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

    closed, note, stopped = 0, "", {}
    open_list = "".join(r + " " for r in runs)
    store = records.RecordStore(ctx.state)
    if not runs:
        note = ("no worker terminal recorded for %s: nothing closed. If one is open: handoffs/bin/jarvis close <terminal>"
                % (brief or "this handoff (it names no brief)"))
    elif keep:
        note = "--keep-open: nothing closed; still open: %s. Later: handoffs/bin/jarvis close <terminal>" % open_list
    elif not ctx.host:
        note = "no host here, so nothing closed: " + open_list
    else:
        closed = 1
        for r in runs:
            # a terminal from before the registry gets a record, so the close is verified and kept
            if records.run_ok(r) and not os.path.isfile(store.path(r)):
                store.update(r, [("run", r), ("brief", brief), ("host", ctx.host), ("state", "running")])
            ok, out = runreg.stop_run(ctx, r, "merged", stop_detail, dest, br=br)
            stopped[r] = ok
            if not ok:
                closed = 0
            line += " · " + out
    wt_note = ""
    if tree:
        run, wtree = tree[0], runreg.store(ctx).get(tree[0], "worktree")
        if keep:
            wt_note = "--keep-open: worktree %s stays (merge again from it, or jarvis close %s)" % (wtree, run)
        elif run in runs and not stopped.get(run):
            wt_note = "worktree left at %s: its run isn't closed; jarvis close %s removes it" % (wtree, run)
        else:
            ok, out = runreg.wt_finish(ctx, run, "merged", applied)
            if ok:
                line += " · " + out
            else:
                wt_note = out
    if outcome:
        rec = []
        for r in runs:
            if not records.run_ok(r) or not os.path.isfile(store.path(r)):
                continue
            store.update(r, [("merge_outcome", outcome)] + ([("merge_reason", reason)] if reason else []))
            rec.append(r)
        logs.audit(ctx.state, "merge-outcome", ",".join(rec) or "-", brief,
                   "outcome=%s reason=%s" % (outcome, reason or "-"), sha or "-")
        jev = os.path.join(os.path.dirname(ctx.runner), "jev.sh")  # $BIN/jev.sh, beside the runner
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
    if wt_note:
        _say(wt_note)
    if brief and os.path.isfile(at(brief)):
        sys.stdout.flush()
        sys.stderr.flush()
        subprocess.run(br.argv("merge-leftovers", brief, dest, str(closed)), cwd=root, env=br.env,
                       stdin=subprocess.DEVNULL)
    return 0
