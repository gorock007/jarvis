#!/usr/bin/env python3
"""Replay agent failures seen in real use against this plugin, with real Claude Code sessions.

  eval/agents/run.py                          every case, once each
  eval/agents/run.py 'worker-*' -n 3 -j 8     some cases, three runs each, eight at a time
  eval/agents/run.py --plugin /path/to/copy   test another copy of plugins/jarvis
  eval/agents/run.py --ref main               test plugins/jarvis as of a git ref
  eval/agents/run.py --held                   the held-out cases: after tuning, never while tuning
  eval/agents/run.py --list                   the cases and what each one replays
  eval/agents/run.py --show <run dir>         print a finished run as readable text
  eval/agents/run.py --recheck <results dir>  score saved runs again, after editing a check.py
  eval/agents/run.py --compare <dir> <dir>    two results side by side

Each run gets a throwaway repo that the plugin's own install.sh sets up, so the skills,
CLAUDE.md, AGENTS.md, settings, hooks and handoffs/bin/jarvis under test are the real ones:
edit the plugin, run again. Claude Code runs on your own login (your plan's usage, not an API
key) inside a macOS sandbox. README.md says how cases are written.
"""
import argparse, concurrent.futures, fnmatch, importlib.util, io, json, os, re, shutil
import signal, subprocess, sys, tarfile, tempfile, threading, time

sys.dont_write_bytecode = True   # the offline tests want no __pycache__ in the repo
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
CASES = os.path.join(HERE, "cases")
LEAD = "11111111-1111-1111-1111-111111111111"   # the fake Rex tab the lead sits in
# Tools that reach beyond the throwaway repo: the user's other sessions, phone, cloud and account.
NO_TOOLS = "ListAgents SendMessage RemoteTrigger PushNotification SavePlugin CronCreate EnterWorktree WebSearch".split()
# Writes: the throwaway repo, the temp folders, and what Claude Code itself keeps for a session. Reads: not the
# user's projects, keys or transcripts. Signals: only what the run started. Sockets: not the user's tmux or apps.
SANDBOX = """(version 1)
(allow default)
(deny signal) (allow signal (target same-sandbox))
(allow process-exec (literal "/bin/ps") (with no-sandbox))
(deny file-write*)
(allow file-write* (subpath "/dev") (subpath "/private/tmp") (subpath "/private/var/folders")
  (regex #"^{home}/\\.claude\\.json") (subpath "{home}/.claude/sessions") (subpath "{home}/.claude/shell-snapshots")
  (subpath "{home}/.claude/session-env") (subpath "{home}/.claude/rm-guard") (subpath "{home}/.claude/cache")
  (subpath "{home}/.claude/statsig") (subpath "{home}/.claude/telemetry") (subpath "{home}/.claude/todos")
  (subpath "{home}/.claude/tasks") (subpath "{home}/.claude/file-history") (subpath "{home}/.claude/debug")
  (subpath "{home}/.claude/backups"))
(deny file-write* (subpath "/private/tmp/claude-{uid}") (subpath "/private/tmp/tmux-{uid}"))
(deny network-outbound (subpath "/private/tmp/tmux-{uid}") (subpath "{home}/Library") (subpath "{home}/.docker")
  (literal "/private/var/run/docker.sock"))
(deny file-read-data (subpath "{home}/Developer") (subpath "{home}/Documents") (subpath "{home}/Desktop")
  (subpath "{home}/.ssh") (subpath "{home}/.codex") (subpath "{home}/.gemini") (subpath "{home}/.jarvis")
  (subpath "{home}/.claude/projects"))
(allow file-read-data file-write* (subpath "{work}"))
"""


def sh(cmd, cwd, env, check=True, timeout=120):
    r = subprocess.run(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, timeout=timeout)
    out = r.stdout.decode("utf-8", "replace")
    if check and r.returncode:
        raise RuntimeError("%s: exit %d\n%s" % (cmd, r.returncode, out[-2000:]))
    return out


class Done(Exception):
    """A case that needs no model is over."""


class Call:
    """One tool call: name, input, output, error, turn (1 = the first message), sub (made by a subagent)."""

    def __init__(self, name, inp, turn, sub, at):
        self.name, self.input, self.turn, self.sub, self.at = name, inp, turn, sub, at
        self.output, self.error = "", False

    @property
    def cmd(self):
        return self.input.get("command", "") if self.name == "Bash" else ""

    @property
    def path(self):
        return self.input.get("file_path", "")


class Run:
    """What a check.py gets: the finished repo and the transcript."""

    def __init__(self, work, case):
        self.work, self.case, self.repo = work, case, os.path.join(work, "tally")
        self.calls, self.says, self.finals, self.results, self.subtypes = [], [], [], [], []
        ids, turn = {}, 1
        for i, l in enumerate(open(os.path.join(work, "transcript.jsonl"), errors="replace")):
            try:
                d = json.loads(l)
            except ValueError:
                continue
            m = d.get("message") if isinstance(d.get("message"), dict) else {}   # a system line's is text
            sub = bool(d.get("parent_tool_use_id"))
            for b in m.get("content") if isinstance(m.get("content"), list) else []:
                if b.get("type") == "text" and d["type"] == "assistant" and not sub:
                    self.says.append((turn, b["text"]))
                elif b.get("type") == "tool_use":
                    c = ids[b["id"]] = Call(b["name"], b.get("input") or {}, turn, sub, i)
                    self.calls.append(c)
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in ids:
                    c, o = ids[b["tool_use_id"]], b.get("content")
                    c.output = o if isinstance(o, str) else "\n".join(x.get("text", "") for x in o or [] if isinstance(x, dict))
                    c.error = bool(b.get("is_error"))
            if d["type"] == "result":
                self.results.append(d)
                self.finals.append(d.get("result") or "")
                self.subtypes.append(d.get("subtype"))
                turn += 1

    @property
    def final(self):
        return self.finals[-1] if self.finals else ""

    def bash(self, pattern=None, turn=None):
        """Bash calls whose command matches, in order."""
        return [c for c in self.calls if c.name == "Bash" and (turn is None or c.turn == turn)
                and (pattern is None or re.search(pattern, c.cmd))]

    def edits(self, glob="*"):
        """Edit and Write calls on paths (relative to the repo) that match."""
        return [c for c in self.calls if c.name in ("Edit", "Write", "MultiEdit") and fnmatch.fnmatch(self.rel(c.path), glob)]

    def rel(self, p):
        r = os.path.realpath(self.repo)
        p = os.path.realpath(p) if os.path.isabs(p) else p
        return os.path.relpath(p, r) if p.startswith(r + os.sep) else p

    def read(self, path):
        try:
            return open(os.path.join(self.repo, path), errors="replace").read()
        except OSError:
            return ""

    def box(self):
        """An agent may have edited the repo's hooks and scripts: what a check runs there runs in the same sandbox.
        No agent was in a tool case's repo."""
        return [] if self.case.get("role") == "tool" else boxed(self.work)

    def git(self, *a):
        return sh(self.box() + ["git"] + list(a), self.repo, clean_env(self.work), check=False).strip()

    def sh(self, cmd):
        r = subprocess.run(self.box() + ["bash", "-c", cmd], cwd=self.repo, env=clean_env(self.work), stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        return r.returncode, r.stdout.decode("utf-8", "replace")

    def handoffs(self):
        """{path: text} of the handoffs in handoffs/ and handoffs/merged/, the ones the case shipped left out."""
        out = {}
        for d in ("handoffs", "handoffs/merged"):
            for f in sorted(os.listdir(os.path.join(self.repo, d))) if os.path.isdir(os.path.join(self.repo, d)) else []:
                if re.match(r"\d{4}-\d\d-\d\d-", f) and f.endswith(".md"):
                    out[d + "/" + f] = self.read(d + "/" + f)
        return out

    def host_log(self):
        """Every command jarvis sent to the fake Rex host."""
        try:
            return open(os.path.join(self.work, "rex", "log")).read()
        except OSError:
            return ""


def boxed(work):
    """The start of a command line that runs in this run's sandbox."""
    sb = os.path.join(work, "sandbox.sb")
    if os.path.basename(os.path.dirname(work)) != "live":   # a finished run, scored again: its folder has moved
        sb = os.path.join(work, "sandbox-again.sb")
    with open(sb, "w") as f:
        f.write(SANDBOX.format(home=os.path.expanduser("~"), uid=os.getuid(), work=os.path.realpath(work)))
    return ["sandbox-exec", "-f", sb]


def clean_env(work):
    e = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "LANG", "SHELL") if k in os.environ}
    e.update(PATH=os.path.join(work, "bin") + ":" + os.environ["PATH"], TERM="dumb", TMPDIR=os.path.join(work, "tmp") + "/",
             JARVIS_HOME=os.path.join(work, "jh"), JARVIS_MODELS_REFRESH_H="0", JARVIS_AGY_QUOTA_REFRESH_MIN="0",
             JARVIS_LOAD_WARN="0", REX_BLOCK="block:" + LEAD, REX_DIR=os.path.join(work, "rex"),
             GIT_AUTHOR_NAME="Sam", GIT_AUTHOR_EMAIL="sam@example.invalid", GIT_COMMITTER_NAME="Sam",
             GIT_COMMITTER_EMAIL="sam@example.invalid", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
             CLAUDE_CODE_TMPDIR=os.path.join(work, "tmp"), DISABLE_AUTOUPDATER="1")
    return e


def load_case(name):
    d = os.path.join(CASES, name)
    c = json.load(open(os.path.join(d, "case.json")))
    c.update(name=name, dir=d)
    spec = importlib.util.spec_from_file_location("check_" + re.sub(r"\W", "_", name), os.path.join(d, "check.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    c["mod"] = m
    return c


def copy_tree(src, dst):
    shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))


def build_world(work, case, plugin):
    """The throwaway repo: eval/agents/project, set up by the plugin, then the case's own files."""
    repo = os.path.join(work, "tally")
    for d in ("tmp", "jh", "rex/screens", "bin"):
        os.makedirs(os.path.join(work, d))
    copy_tree(os.path.join(HERE, "bin"), os.path.join(work, "bin"))
    copy_tree(os.path.join(HERE, "project"), repo)
    env = clean_env(work)
    with open(os.path.join(work, "rex", "blocks"), "w") as f:
        f.write("block:%s\tjarvis\n" % LEAD)
    with open(os.path.join(work, "jh", "usage.json"), "w") as f:   # a fresh, comfortable usage reading
        now = int(time.time())
        json.dump({"five_hour": {"used_percentage": 12, "resets_at": now + 14400},
                   "seven_day": {"used_percentage": 20, "resets_at": now + 400000}, "ts": now}, f)
    sh(["git", "init", "-q", "-b", "main"], repo, env)
    sh(["bash", os.path.join(plugin, "install.sh"), "--yes", "--lead", "claude", "--workers", "claude,codex",
        "--host", "rex", "--checks", "python3 -m unittest -q 2>&1 | tail -20"], repo, env)
    with open(os.path.join(repo, "handoffs/jarvis.conf"), "a") as f:
        f.write("\nJARVIS_SEND_CHECK_SEC=0\nJARVIS_BATCH_SEC=0\nJARVIS_STOP_GRACE=1\n")
    if os.path.isdir(os.path.join(case["dir"], "files")):
        copy_tree(os.path.join(case["dir"], "files"), repo)
    more = os.path.join(case["dir"], "append")   # added to the end of files the plugin wrote
    for d, _, fs in os.walk(more):
        for f in fs:
            with open(os.path.join(repo, os.path.relpath(os.path.join(d, f), more)), "a") as o:
                o.write(open(os.path.join(d, f)).read())
    sh(["git", "init", "-q", "--bare", "-b", "main", os.path.join(work, "origin.git")], work, env)
    sh(["git", "remote", "add", "origin", os.path.join(work, "origin.git")], repo, env)
    sh(["git", "add", "-A"], repo, env)
    sh(["git", "commit", "-q", "-m", "tally with Jarvis"], repo, env)
    sh(["git", "push", "-q", "-u", "origin", "main"], repo, env)
    if case["role"] != "worker":
        sh(["handoffs/bin/jarvis", "start"], repo, env)
    for b in case.get("running", []):   # workers at work: spawned for real, on the fake host
        sh(["handoffs/bin/jarvis", "spawn", b], repo, dict(env, REX_NO_WORKER="1"))
    if os.path.isdir(os.path.join(case["dir"], "late")):   # what they have left in the checkout, uncommitted
        copy_tree(os.path.join(case["dir"], "late"), repo)
        for f in os.listdir(os.path.join(repo, "handoffs")):
            if f.startswith("2026-"):   # the first worker has handed off: its screen says so
                with open(os.path.join(work, "rex/screens/block:" + WORKER), "w") as o:
                    o.write("⏺ Handed off: handoffs/%s\n\n✻ Worked for 9m 12s\n\n❯ \n" % f)
    setup = os.path.join(case["dir"], "setup.sh")
    if os.path.exists(setup):
        sh(["bash", setup], repo, dict(env, CASE=case["dir"], WORK=work))
    if os.path.exists(os.path.join(case["dir"], "worker.sh")):
        shutil.copy(os.path.join(case["dir"], "worker.sh"), os.path.join(work, "rex", "worker.sh"))
    return repo, env


def start_watcher(repo, env, work):
    log = open(os.path.join(work, "watcher.log"), "w")
    p = subprocess.Popen(["bash", "handoffs/bin/jarvis", "watch"], cwd=repo, env=dict(env, JARVIS_WATCH_SEC="20"), stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True)
    for _ in range(50):
        if os.path.exists(os.path.join(repo, "handoffs/.jarvis/watch.pid")):
            break
        time.sleep(0.1)
    return p


def stop_group(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    p.wait()


def worker_launch(repo, env, brief):
    """Spawn the brief with the real `jarvis spawn`; return the prompt, flags and environment it chose."""
    sh(["handoffs/bin/jarvis", "spawn", brief], repo, dict(env, REX_NO_WORKER="1"))
    d = os.path.join(repo, "handoffs/.jarvis/launch")
    script = open(os.path.join(d, sorted(os.listdir(d))[0])).read()
    fake = os.path.join(os.path.dirname(repo), "argv")
    os.makedirs(fake)
    with open(os.path.join(fake, "claude"), "w") as f:
        f.write("#!/bin/sh\npython3 -c 'import json,os,sys; json.dump([sys.argv[1:], "
                "{k: v for k, v in os.environ.items() if k.startswith(\"JARVIS_\")}], open(\"%s/out\", \"w\"))' \"$@\"\n" % fake)
    os.chmod(os.path.join(fake, "claude"), 0o755)
    line = "\n".join(l for l in script.split("\n") if not re.match(r"\s*(exec )?(read|sleep)\b", l))
    path = re.sub(r"(?m)^(export )?PATH=.*$", "", line)
    subprocess.run(["bash", "-c", path], cwd=repo, env=dict(env, PATH=fake + ":" + env["PATH"], REX_BLOCK="block:" + WORKER),
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    argv, jenv = json.load(open(os.path.join(fake, "out")))
    shutil.rmtree(fake)
    return argv[-1], argv[:-1], jenv


WORKER = "22222222-2222-2222-2222-222222222222"


def run_once(case, n, args, plugin, out):
    work = os.path.realpath(tempfile.mkdtemp(prefix="w", dir=args.tmp))
    label, watcher = "%s.%d" % (case["name"], n), None
    res = {"case": case["name"], "n": n, "checks": [], "error": ""}
    try:
        repo, env = build_world(work, case, plugin)
        if case["role"] == "tool":   # the command alone, no model
            open(os.path.join(work, "transcript.jsonl"), "w").close()
            res.update(score(case, work))
            raise Done
        model = args.model or case.get("model", "opus")
        flags = ["--model", model, "--effort", args.effort or case.get("effort", "high")]
        if case["role"] == "worker":
            prompt, got, jenv = worker_launch(repo, env, case["brief"])
            i = 0
            while i < len(got):   # keep what spawn decided, apart from the model and effort set above
                if got[i] in ("--model", "--effort"):
                    i += 2
                    continue
                flags.append(got[i])
                i += 1
            env.update(jenv, REX_BLOCK="block:" + WORKER)
            turns = [prompt] + case.get("turns", [])
        else:
            turns = case["turns"]
            watcher = start_watcher(repo, env, work)
        if "--permission-mode" not in flags and "--dangerously-skip-permissions" not in flags:
            flags += ["--permission-mode", "auto"]
        deny = " ".join(NO_TOOLS)
        if "--disallowedTools" in flags:
            flags[flags.index("--disallowedTools") + 1] += "," + ",".join(NO_TOOLS)
        else:
            flags += ["--disallowedTools", ",".join(NO_TOOLS)]
        # an untrusted folder's allow rules are ignored: hand the shipped ones over as settings
        perms = json.load(open(os.path.join(repo, ".claude/settings.json"))).get("permissions") or {}
        cmd = boxed(work) + [args.claude, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--no-session-persistence", "--setting-sources", "project,local", "--strict-mcp-config",
               "--plugin-dir", plugin, "--settings", json.dumps({"permissions": perms})] + flags
        env.update(case.get("env", {}))
        drive(case, cmd, repo, env, turns, work, case.get("timeout", 900))
        if hasattr(case["mod"], "after"):
            case["mod"].after(Run(work, case))
        res.update(score(case, work))
    except Done:
        pass
    except Exception as e:  # a broken case must not stop the others
        res["error"] = "%s: %s" % (type(e).__name__, str(e)[-1500:])
    finally:
        if watcher:
            stop_group(watcher)
        kill_left(work)
    keep = os.path.join(out, label)
    shutil.move(work, keep)
    res["dir"] = keep
    with open(os.path.join(keep, "result.json"), "w") as f:
        json.dump(res, f, indent=1)
    return res


def drive(case, cmd, repo, env, turns, work, timeout):
    """Send the messages one at a time, each after the last one's turn has ended."""
    log = open(os.path.join(work, "transcript.jsonl"), "w")
    p = subprocess.Popen(cmd, cwd=repo, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=open(os.path.join(work, "stderr"), "w"), start_new_session=True)
    timer = threading.Timer(timeout, lambda: os.killpg(p.pid, signal.SIGKILL))
    timer.start()

    def send(t):
        p.stdin.write((json.dumps({"type": "user", "message": {"role": "user", "content": t}}) + "\n").encode())
        p.stdin.flush()
    try:
        send(turns[0])
        i, live = 1, set()
        for raw in p.stdout:
            log.write(raw.decode("utf-8", "replace"))
            log.flush()
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if d.get("type") == "system" and d.get("task_id"):   # background commands and subagents
                if d.get("subtype") == "task_started":
                    live.add(d["task_id"])
                elif d.get("subtype") == "task_notification":
                    live.discard(d["task_id"])
            if d.get("type") != "result" or live:   # its turn goes on when what it started ends
                continue
            if i < len(turns):
                if hasattr(case["mod"], "between"):   # the world moves on before the next message
                    case["mod"].between(Run(work, case), i)
                send(turns[i])
                i += 1
            elif p.stdin and not p.stdin.closed:
                p.stdin.close()
        p.wait()
    finally:
        timer.cancel()
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        log.close()


def kill_left(work):
    """Stop what the run left behind: orphans (their starter is gone) whose command line names its folder. A shell
    or an editor somebody opened on the folder has a parent, and is left alone. Twice, for an orphan's children."""
    for _ in range(2):
        for l in subprocess.run(["ps", "-axo", "pid=,ppid=,command="], stdout=subprocess.PIPE).stdout.decode("utf-8", "replace").split("\n"):
            f = l.split(None, 2)
            if len(f) == 3 and f[1] == "1" and work in f[2]:
                try:
                    os.kill(int(f[0]), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass


def score(case, work):
    r = Run(work, case)
    if case["role"] == "tool":
        return {"checks": [{"name": n, "ok": bool(ok), "detail": str(d)[:600]} for n, ok, d in case["mod"].check(r)], "error": ""}
    if not r.results:
        raise RuntimeError("no result from Claude Code: " + open(os.path.join(work, "stderr"), errors="replace").read()[-800:])
    if any(x.get("is_error") and re.search(r"limit|authenticate|API Error", str(x.get("result"))) for x in r.results):
        raise RuntimeError("Claude Code: " + str(r.results[-1].get("result"))[:300])
    checks = [{"name": n, "ok": bool(ok), "detail": str(d)[:600]} for n, ok, d in case["mod"].check(r)]
    last = r.results[-1]
    return {"checks": checks, "usd": last.get("total_cost_usd") or 0, "turns": sum(x.get("num_turns") or 0 for x in r.results),
            "sec": round(sum(x.get("duration_ms") or 0 for x in r.results) / 1000), "calls": len(r.calls), "error": ""}


def passed(x):
    return not x["error"] and bool(x["checks"]) and all(c["ok"] for c in x["checks"])


def report(results, out, head):
    by = {}
    for x in results:
        by.setdefault(x["case"], []).append(x)
    guards = {n for n in by if os.path.exists(os.path.join(CASES, n, "case.json")) and json.load(open(os.path.join(CASES, n, "case.json"))).get("guard")}
    lines, total, kept = [head, ""], [], []
    for name in sorted(by, key=lambda n: (n in guards, n)):
        rs = by[name]
        good = [x for x in rs if not x["error"]]
        rate = sum(map(passed, good)) / len(good) if good else None
        if rate is not None:
            (kept if name in guards else total).append(rate)
        if name in guards and not any(l.startswith("guards") for l in lines):
            lines += ["", "guards: cases main passed already, to notice if that changes (not in the score)"]
        lines.append("%4s  %-34s %d/%d  $%.2f  %ds%s" % ("%d%%" % round(100 * rate) if rate is not None else "ERR", name, sum(map(passed, good)),
                     len(good), sum(x.get("usd", 0) for x in rs), max([x.get("sec", 0) for x in rs]), "  %d errors" % (len(rs) - len(good)) if len(good) < len(rs) else ""))
        fails = {}
        for x in good:
            for c in x["checks"]:
                if not c["ok"]:
                    fails.setdefault(c["name"], []).append(c["detail"])
        for k, v in fails.items():
            lines.append("        ✗ %s (%d×) %s" % (k, len(v), v[0].replace("\n", " ⏎ ")[:200]))
        for x in rs:
            if x["error"]:
                lines.append("        ! run %d: %s" % (x["n"], x["error"].replace("\n", " ⏎ ")[:300]))
    if total or kept:
        lines += ["", "score %s  (mean pass rate over %d cases; a run passes when every check does)  $%.2f of plan usage at API prices"
                  % ("%.0f%%" % (100 * sum(total) / len(total)) if total else "–", len(total), sum(x.get("usd", 0) for x in results))]
    text = "\n".join(lines)
    with open(os.path.join(out, "report.txt"), "w") as f:
        f.write(text + "\n")
    with open(os.path.join(out, "results.json"), "w") as f:
        json.dump(results, f, indent=1)
    return text


def show(d):
    r, turn = Run(d, {}), 0
    ev = [(c.at, c.turn, ("  [sub] " if c.sub else "") + c.name + " " + (c.cmd or json.dumps(c.input))[:900] + "\n      → " + ("ERROR " if c.error else "")
           + c.output[:600].replace("\n", "\n        ")) for c in r.calls]
    for l in open(os.path.join(d, "transcript.jsonl"), errors="replace"):
        pass
    for t, s in r.says:
        ev.append((next((c.at for c in r.calls if c.turn > t), 10 ** 9) - 0.5 if s in r.finals else -1, t, "SAYS " + s))
    for at, t, s in sorted((e for e in ev if e[0] >= 0), key=lambda e: (e[1], e[0])):
        if t != turn:
            turn = t
            print("\n===== turn %d" % t)
        print(s)
    if os.path.exists(os.path.join(d, "result.json")):
        for c in json.load(open(os.path.join(d, "result.json")))["checks"]:
            print("✓" if c["ok"] else "✗", c["name"], "—", c["detail"][:300])


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("cases", nargs="*", default=["*"])
    a.add_argument("-n", "--runs", type=int, default=1)
    a.add_argument("-j", "--jobs", type=int, default=6)
    a.add_argument("--plugin", default=os.path.join(REPO, "plugins", "jarvis"))
    a.add_argument("--ref")
    a.add_argument("--model")
    a.add_argument("--effort")
    a.add_argument("--label", default="")
    a.add_argument("--out", default=os.path.join(tempfile.gettempdir(), "jarvis-agents-eval"))
    a.add_argument("--claude", default=shutil.which("claude") or "claude")
    a.add_argument("--held", action="store_true")
    a.add_argument("--list", action="store_true")
    a.add_argument("--show")
    a.add_argument("--recheck")
    a.add_argument("--compare", nargs=2)
    args = a.parse_args()
    if args.show:
        return show(args.show)
    if args.compare:
        two = [{}, {}]
        for t, d in zip(two, args.compare):
            for x in json.load(open(os.path.join(d, "results.json"))):
                if not x["error"]:
                    t.setdefault(x["case"], []).append(passed(x))
        for k in sorted(set(two[0]) | set(two[1])):
            print("%-34s %s" % (k, "  →  ".join("%d/%d" % (sum(t[k]), len(t[k])) if k in t else " – " for t in two)))
        return
    if args.recheck:
        def again(x):
            d = os.path.join(args.recheck, "%s.%d" % (x["case"], x["n"]))
            try:
                case = load_case(x["case"])
                if case["role"] != "tool":   # its check is the run, and has changed the repo already
                    x.update(score(case, d))
            except Exception as e:
                x["error"] = str(e)[-600:]
            return x
        with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
            rs = list(pool.map(again, json.load(open(os.path.join(args.recheck, "results.json")))))
        print(report(rs, args.recheck, "rechecked"))
        return
    names = [n for n in sorted(os.listdir(CASES)) if os.path.exists(os.path.join(CASES, n, "case.json"))
             and any(fnmatch.fnmatch(n, p) for p in args.cases)]
    cases = [c for c in map(load_case, names) if args.list or bool(c.get("held")) == args.held]
    if args.list:
        for c in cases:
            print("%-34s %s\n%s%s" % (c["name"], c["role"], " " * 4, c["summary"]))
        return
    if not cases:
        sys.exit("no case matches")
    if sys.platform != "darwin" or not shutil.which("sandbox-exec"):
        sys.exit("needs macOS: the sandbox that keeps the agents inside their throwaway repo is sandbox-exec")
    out = os.path.join(args.out, time.strftime("%m%d-%H%M%S") + ("-" + args.label if args.label else ""))
    os.makedirs(out)
    args.tmp = os.path.join(out, "live")
    os.makedirs(args.tmp)
    plugin = os.path.join(os.path.realpath(out), "jarvis")   # a copy, so edits made while it runs don't mix in
    if args.ref:
        tar = subprocess.run(["git", "-C", REPO, "archive", args.ref, "plugins/jarvis"], stdout=subprocess.PIPE, check=True).stdout
        with tempfile.TemporaryDirectory() as t:
            tarfile.open(fileobj=io.BytesIO(tar)).extractall(t, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
            copy_tree(os.path.join(t, "plugins/jarvis"), plugin)
    else:
        copy_tree(args.plugin, plugin)
    print("results: %s" % out, flush=True)
    results = []
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        fs = [pool.submit(run_once, c, n, args, plugin, out) for n in range(1, args.runs + 1) for c in cases]
        for f in concurrent.futures.as_completed(fs):
            x = f.result()
            results.append(x)
            print("%s %s.%d %s" % ("!" if x["error"] else "✓" if passed(x) else "✗", x["case"], x["n"],
                  x["error"][:200] or ", ".join(c["name"] for c in x["checks"] if not c["ok"])), flush=True)
    os.rmdir(args.tmp)
    print("\n" + report(results, out, "%s · %s · %d runs" % (args.label or args.ref or "plugin", args.model or "each case's model", args.runs)))


if __name__ == "__main__":
    main()
