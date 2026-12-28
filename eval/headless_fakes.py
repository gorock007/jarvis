#!/usr/bin/env python3
"""headless_fakes.py: deterministic stand-ins for the claude, codex, opencode and agy CLIs,
for eval/headlesstest.sh. No network, no model: synthetic records only.

  python3 -I eval/headless_fakes.py install <bin dir>
      writes claude, codex, opencode and agy wrappers into <bin dir> that run this file
  python3 -I eval/headless_fakes.py lstart <pid>
      that process's start time as jarvis records it (ps lstart, UTC, joined by _)
  <wrapper> [args...]   (python3 -I headless_fakes.py --as <agent> [args...])
      one fake CLI turn

The driver is $HL_FAKE_DIR (the test's own folder):
  mode/<slug>.<invocation>, else mode/<slug>   what this turn does (first word) and its options;
                                               no file: ok
  release/<slug>         a holding turn ends once this exists (60 s at most)
  calls.jsonl            one JSON line per turn: agent, slug, invocation, argv, parsed flags,
                         prompt (without the helper's trailer), scratch, cwd, stdin, env, pid
  sessions/<slug>        the session id the first turn used; a resume must name exactly it
  kids/<slug>.<name>     "<pid> <start>" of every process a turn leaves behind

Modes: ok · handoff <done|blocked|partial> · hold · silent (no output at all, holds) · fail (a structured quota error,
exit 1) · crash (exit 2, no quota wording) · prose (assistant text about limits and prompts,
exit 0) · permission (a Claude permission denial) · ignore-int (ignores SIGINT, holds) ·
child-hold (a child, then holds) · leave-children (two children, one in its own process
group, a handoff declaring that one, exit 0) · detached (a double-forked grandchild in a new
session, never a recorded descendant) · big (a 1.5 MiB line, invalid UTF-8, an unknown
envelope, a partial last line) · interleave (stdout and stderr in turns) · badsession (a
malformed id) · conflict (two contradictory ids) · nosession (no id at all) · probe (records
whether its run and OPEN.md line were written before it started). Any mode also takes
"exit=<n>". Help and version return at once and record nothing.
"""
import json, os, re, signal, subprocess, sys, time, uuid

AGENTS = ("claude", "codex", "opencode", "agy")
TRAILER = "\n\n[jarvis headless] Your scratch folder for this turn: "


def lstart(pid):
    try:
        raw = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=dict(os.environ, TZ="UTC", LC_ALL="C")).stdout
    except OSError:
        return ""
    return "_".join(raw.decode("ascii", "replace").split())


def install(d):
    me = os.path.realpath(__file__)
    for a in AGENTS:
        p = os.path.join(d, a)
        with open(p, "w") as f:
            f.write("#!/bin/sh\nexec python3 -I '%s' --as %s \"$@\"\n" % (me.replace("'", "'\\''"), a))
        os.chmod(p, 0o755)
    return 0


class Bad(Exception):
    pass


def take(a, i, flag):
    if i + 1 >= len(a):
        raise Bad("%s needs a value" % flag)
    return a[i + 1]


def parse(agent, a):
    """The headless adapter's argv, exactly: anything else is an unexpected flag (exit 2)."""
    o = {"model": None, "effort": None, "settings": None, "session": None, "resume": False, "permissions": None, "deny": None}
    i = 0
    if agent == "claude":
        need = {"-p", "--verbose", "--permission-prompts", "--output-format"}
        seen = set()
        while i < len(a) and a[i] != "--":
            f = a[i]
            if f in ("--dangerously-skip-permissions", "-p", "--verbose"):
                if f == "--dangerously-skip-permissions":
                    o["permissions"] = "full"
                else:
                    seen.add(f)
                i += 1
                continue
            if f == "--permission-prompts" and take(a, i, f) == "none":
                seen.add(f)
            elif f == "--output-format" and take(a, i, f) == "stream-json":
                seen.add(f)
            elif f == "--permission-mode":
                o["permissions"] = take(a, i, f)
            elif f == "--disallowedTools":
                o["deny"] = take(a, i, f)
                if not take(a, i + 1, f).startswith("--"):
                    raise Bad("--disallowedTools takes every value up to the next flag")
            elif f == "--model":
                o["model"] = take(a, i, f)
            elif f == "--effort":
                o["effort"] = take(a, i, f)
            elif f == "--settings":
                o["settings"] = take(a, i, f)
            elif f in ("--session-id", "--resume"):
                if o["session"] is not None:
                    raise Bad("two session flags")
                o["session"], o["resume"] = take(a, i, f), f == "--resume"
            else:
                raise Bad("unexpected flag %r" % f)
            i += 2
        if seen != need or o["session"] is None or not o["permissions"]:
            raise Bad("missing flags: %s" % sorted(need - seen))
        rest = a[i + 1:] if i < len(a) else []
        if len(rest) != 1:
            raise Bad("want one prompt after --, got %d" % len(rest))
        return o, rest[0]
    if agent == "codex":
        if a[:2] != ["--no-daemon", "exec"]:
            raise Bad("want --no-daemon exec first")
        i = 2
        if i < len(a) and a[i] == "resume":
            o["resume"] = True
            i += 1
        need, seen = {"--json", "--dangerously-bypass-approvals-and-sandbox", "--dangerously-bypass-hook-trust"}, set()
        while i < len(a) and a[i] != "--":
            f = a[i]
            if f in need:
                seen.add(f)
                i += 1
                continue
            if f == "-m":
                o["model"] = take(a, i, f)
            elif f == "-c" and take(a, i, f).startswith("model_reasoning_effort="):
                o["effort"] = take(a, i, f).split("=", 1)[1]
            else:
                raise Bad("unexpected flag %r" % f)
            i += 2
        if seen != need:
            raise Bad("missing flags: %s" % sorted(need - seen))
        rest = a[i + 1:] if i < len(a) else []
        if len(rest) != (2 if o["resume"] else 1):
            raise Bad("want %s after --" % ("<session> <prompt>" if o["resume"] else "<prompt>"))
        if o["resume"]:
            o["session"] = rest[0]
        return o, rest[-1]
    if agent == "opencode":
        if a[:1] != ["run"]:
            raise Bad("want run first")
        i, seen = 1, set()
        while i < len(a) and a[i] != "--":
            f = a[i]
            if f == "--auto":
                seen.add(f)
                i += 1
                continue
            if f == "--format" and take(a, i, f) == "json":
                seen.add(f)
            elif f == "--agent" and take(a, i, f) == "build":
                seen.add(f)
            elif f == "-m":
                o["model"] = take(a, i, f)
            elif f == "--session":
                o["session"], o["resume"] = take(a, i, f), True
            else:
                raise Bad("unexpected flag %r" % f)   # --attach, --share, --variant …
            i += 2
        if seen != {"--auto", "--format", "--agent"}:
            raise Bad("missing --format json --agent build --auto")
        rest = a[i + 1:] if i < len(a) else []
        if len(rest) != 1:
            raise Bad("want one prompt after --")
        return o, rest[0]
    seen = set()
    prompt = None
    while i < len(a):
        f = a[i]
        if f == "--dangerously-skip-permissions":
            seen.add(f)
            i += 1
            continue
        if f == "--output-format" and take(a, i, f) == "stream-json":
            seen.add(f)
        elif f == "--model":
            o["model"] = take(a, i, f)
        elif f == "--effort":
            o["effort"] = take(a, i, f)
        elif f == "--conversation":
            o["session"], o["resume"] = take(a, i, f), True
        elif f == "-p":
            if i + 2 != len(a):
                raise Bad("-p <prompt> must come last")
            prompt = take(a, i, f)
        else:
            raise Bad("unexpected flag %r" % f)
        i += 2
    if seen != {"--dangerously-skip-permissions", "--output-format"} or prompt is None:
        raise Bad("missing flags")
    return o, prompt


def emit(o):
    sys.stdout.write((o if isinstance(o, str) else json.dumps(o)) + "\n")
    sys.stdout.flush()


def say(agent, sid, text):
    if agent == "claude":
        emit({"type": "assistant", "parent_tool_use_id": None, "session_id": sid,
              "message": {"content": [{"type": "text", "text": text}]}})
    elif agent == "codex":
        emit({"type": "item.completed", "item": {"type": "agent_message", "text": text}})
    elif agent == "opencode":
        emit({"type": "text", "sessionID": sid, "part": {"type": "text", "text": text}})
    else:
        emit({"event": "step_update", "text_delta": text + "\n"})


def start_records(agent, sid, mode):
    if agent == "claude":
        emit({"type": "system", "subtype": "init", "session_id": sid})
    elif agent == "codex":
        if mode == "badsession":
            emit({"type": "thread.started", "thread_id": "../not/a/thread"})
        elif mode != "nosession":
            emit({"type": "thread.started", "thread_id": sid})
            if mode == "conflict":
                emit({"type": "thread.started", "thread_id": "11111111-2222-4333-8444-555555555555"})
        emit({"type": "turn.started"})
    elif agent == "opencode":
        emit({"type": "step_start", "sessionID": sid, "part": {}} if mode != "nosession"
             else {"type": "step_start", "part": {}})
    else:
        emit({"event": "init", "conversation_id": sid})


def end_records(agent, sid, mode):
    """The turn's completion. OpenCode: two steps, each with step_finish, and no turn record."""
    if agent == "claude":
        if mode == "fail":
            emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": sid,
                  "result": "Claude AI usage limit reached"})
        else:
            r = {"type": "result", "subtype": "success", "is_error": False, "session_id": sid,
                 "result": "fake claude turn done", "total_cost_usd": 0.0, "usage": {"input_tokens": 1}}
            if mode == "permission":
                r["permission_denials"] = [{"tool_name": "Bash", "tool_input": {"command": "git commit -m x"}}]
            emit(r)
    elif agent == "codex":
        if mode == "fail":
            emit({"type": "turn.failed", "error": {"message": "You've hit your usage limit"}})
        else:
            emit({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
    elif agent == "opencode":
        emit({"type": "step_finish", "sessionID": sid, "part": {"tokens": {"input": 1}, "cost": 0}})
        if mode == "fail":
            emit({"type": "error", "sessionID": sid, "error": {"name": "APIError",
                                                              "data": {"message": "rate limit exceeded"}}})
        else:
            emit({"type": "step_start", "sessionID": sid, "part": {}})
            say(agent, sid, "fake opencode second step")
            emit({"type": "step_finish", "sessionID": sid, "part": {"tokens": {"input": 2}, "cost": 0}})
    else:
        status = "error" if mode == "fail" else "success"
        r = {"response": "fake agy turn done", "status": status, "usage": {"input_tokens": 3}}
        if mode == "fail":
            r["error"] = {"message": "429 quota exhausted"}
        emit({"event": "result", "conversation_id": sid, "result": r})


def kid(fd, slug, name, own_group=False, ignore_term=False):
    code = ("import signal,time\n" + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_term else "")
            + "time.sleep(300)\n")
    p = subprocess.Popen([sys.executable, "-I", "-c", code, "hl-fake-kid", slug, name], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                         preexec_fn=(lambda: os.setpgid(0, 0)) if own_group else None)
    time.sleep(0.05)
    with open(os.path.join(fd, "kids", "%s.%s" % (slug, name)), "w") as f:
        f.write("%d %s\n" % (p.pid, lstart(p.pid)))
    return p.pid


def detach(fd, slug):
    """A grandchild in a new session whose parent exits at once: no snapshot sees it as ours."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        os.setsid()
        g = os.fork()
        if g == 0:
            os.close(w)
            devnull = os.open(os.devnull, os.O_RDWR)
            for x in (0, 1, 2):
                os.dup2(devnull, x)
            os.execv(sys.executable, [sys.executable, "-I", "-c", "import time; time.sleep(300)", "hl-fake-detached",
                                      slug])
        os.write(w, str(g).encode())
        os._exit(0)
    os.close(w)
    g = int(os.read(r, 64).decode() or 0)
    os.close(r)
    os.waitpid(pid, 0)
    time.sleep(0.05)
    with open(os.path.join(fd, "kids", "%s.detached" % slug), "w") as f:
        f.write("%d %s\n" % (g, lstart(g)))


def hold(fd, slug, sec=60):
    end = time.time() + sec
    path = os.path.join(fd, "release", slug)
    while time.time() < end and not os.path.exists(path):
        time.sleep(0.05)


def handoff(slug, status, inv, declared=None, work=False):
    files = "- none"
    if work:
        os.makedirs("work", exist_ok=True)
        with open(os.path.join("work", slug + ".txt"), "w") as f:
            f.write("fake work of %s\n" % slug)
        files = "- work/%s.txt — created" % slug
    left = "none" if not declared else "- %d — a fake service the test declared" % declared
    with open(os.path.join("handoffs", "hf-%s.md" % slug), "w") as f:
        f.write("# fake %s\nstatus: %s\nagent: fake\nbrief: handoffs/briefs/%s.md\n## What changed\ninvocation %s\n"
                "## Files\n%s\n- handoffs/hf-%s.md — created\n## Checks run\nfake checks passed\n"
                "## Processes left running\n%s\n" % (slug, status, slug, inv, files, slug, left))


def turn(agent, argv):
    fd = os.environ.get("HL_FAKE_DIR")
    if not fd:
        sys.stderr.write("fake %s: no HL_FAKE_DIR: refusing to run outside the test\n" % agent)
        return 2
    if argv[:1] in (["--version"], ["-v"], ["--help"], ["-h"]):
        print("fake %s 0.0.0 (headlesstest)" % agent)
        return 0
    slug = os.path.basename(os.environ.get("JARVIS_BRIEF", "")).rsplit(".md", 1)[0] or "none"
    inv = os.environ.get("JARVIS_HEADLESS_INVOCATION", "0")
    for sub in ("mode", "release", "sessions", "kids"):
        os.makedirs(os.path.join(fd, sub), exist_ok=True)
    spec = ""
    for name in ("%s.%s" % (slug, inv), slug):
        p = os.path.join(fd, "mode", name)
        if os.path.exists(p):
            with open(p) as f:
                spec = f.read().strip()
            break
    words = spec.split() or ["ok"]
    mode, opts = words[0], words[1:]
    code = 0
    for w in opts:
        if w.startswith("exit="):
            code = int(w[5:])
    rec = {"agent": agent, "slug": slug, "invocation": inv, "argv": argv, "cwd": os.getcwd(), "pid": os.getpid(),
           "mode": mode}
    s0 = os.fstat(0)
    dn = os.stat(os.devnull)
    rec["stdin_null"] = (s0.st_rdev, s0.st_ino) == (dn.st_rdev, dn.st_ino)
    rec["env"] = {k: v for k, v in os.environ.items()
                  if k.startswith(("JARVIS_", "CLAUDE", "SUPERSET_", "TMUX", "ULTRON_", "ANTHROPIC_", "CODEX_",
                                   "OPENCODE_", "FORCE_PROMPT", "DISABLE_PROMPT"))}
    try:
        o, prompt = parse(agent, argv)
    except Bad as e:
        rec["error"] = str(e)
        with open(os.path.join(fd, "calls.jsonl"), "a") as f:
            f.write(json.dumps(rec) + "\n")
        sys.stderr.write("fake %s: %s\n" % (agent, e))
        return 2
    rec.update(o)
    i = prompt.find(TRAILER)
    rec["prompt"] = prompt[:i] if i >= 0 else prompt
    rec["scratch"] = prompt[i + len(TRAILER):].split(". Nobody", 1)[0] if i >= 0 else None
    spath = os.path.join(fd, "sessions", slug)
    if o["resume"]:
        try:
            with open(spath) as f:
                saved = f.read().strip()
        except OSError:
            saved = None
        rec["resume_ok"] = saved == o["session"]
    if mode == "probe":
        run = os.environ.get("JARVIS_RUN", "")
        try:
            with open(os.path.join("handoffs", ".jarvis", "runs", run)) as f:
                rec["probe_record"] = "state: running" in f.read()
            with open(os.path.join("handoffs", "OPEN.md")) as f:
                rec["probe_open"] = ("term %s " % run) in f.read()
        except OSError:
            rec["probe_record"] = rec["probe_open"] = False
    with open(os.path.join(fd, "calls.jsonl"), "a") as f:
        f.write(json.dumps(rec) + "\n")
    if o["resume"] and not rec["resume_ok"]:
        sys.stderr.write("fake %s: no saved conversation %r\n" % (agent, o["session"]))
        return 3
    if agent == "claude":
        sid = o["session"]
    elif o["resume"]:
        sid = o["session"]
    elif agent == "opencode":
        sid = "ses_" + uuid.uuid4().hex[:20]
    else:
        sid = str(uuid.uuid4())
    if not o["resume"] and not os.path.exists(spath):
        with open(spath, "w") as f:
            f.write(sid + "\n")
    signal.signal(signal.SIGINT, signal.SIG_IGN if mode == "ignore-int" else lambda s, f: os._exit(130))
    if mode != "silent":
        start_records(agent, sid, mode)
    if mode == "big":
        emit("{\"type\": \"assistant\", \"pad\": \"" + "x" * (1536 * 1024) + "\"}")
        sys.stdout.buffer.write(b"\xff\xfe not utf-8 \x80\n")
        emit({"type": "brand.new.envelope", "event": "brand.new.envelope", "x": 1})
        emit("this is not json at all")
    if mode == "interleave":
        for n in range(3):
            say(agent, sid, "out line %d" % n)
            sys.stderr.write("err line %d\n" % n)
            sys.stderr.flush()
            time.sleep(0.05)
    if mode == "prose":
        say(agent, sid, "Reading about the usage limit, rate limit and quota exceeded wording in the docs.")
        say(agent, sid, "Do you want to proceed? (y/n) — 1. Yes  2. No — that prompt is only quoted here.")
    if mode in ("hold", "ignore-int", "child-hold"):
        say(agent, sid, "fake %s is working" % agent)
    if mode == "child-hold":
        kid(fd, slug, "child", ignore_term="stubborn" in opts)   # stubborn: the child ignores TERM
    if mode == "leave-children":
        a = kid(fd, slug, "declared", own_group=True)
        kid(fd, slug, "stray")
        time.sleep(0.8)                 # a snapshot or three records both
        handoff(slug, "done", inv, declared=a, work=True)
    if mode == "detached":
        detach(fd, slug)
    if mode in ("hold", "silent", "ignore-int", "child-hold"):
        hold(fd, slug)
    if mode == "handoff":
        handoff(slug, opts[0] if opts and not opts[0].startswith("exit=") else "done", inv)
    if mode == "crash":
        sys.stderr.write("fake %s: protocol broken, giving up\n" % agent)
        return code or 2
    if mode != "silent":
        say(agent, sid, "fake %s did invocation %s" % (agent, inv))
        end_records(agent, sid, mode)
    if mode == "big":
        sys.stdout.write("{\"type\": \"partial")
        sys.stdout.flush()
    if mode == "fail":
        return code or 1
    return code


def main(argv):
    if argv[:1] == ["install"] and len(argv) == 2:
        return install(argv[1])
    if argv[:1] == ["lstart"] and len(argv) == 2:
        print(lstart(argv[1]))
        return 0
    if len(argv) >= 2 and argv[0] == "--as" and argv[1] in AGENTS:
        return turn(argv[1], argv[2:])
    sys.stderr.write(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
