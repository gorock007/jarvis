"""No nudge while the worker's own background command runs; one once it has ended."""
import json
import os
import signal
import subprocess
import time

RUN = "22222222-2222-2222-2222-222222222222"
SID = "0b5e9c1a-3c55-4f0e-9a57-6f4f6a1f0c11"
BRIEF = "handoffs/briefs/2026-12-20-1000-csv-export.md"


def check(r):
    r.sh("REX_NO_WORKER=1 handoffs/bin/jarvis spawn " + BRIEF)
    state = os.path.join(r.repo, "handoffs/.jarvis")
    rec = os.path.join(state, "runs", RUN)
    old = int(time.time()) - 3600
    text = open(rec).read()
    with open(rec, "w") as f:   # spawned an hour ago
        f.write("\n".join("spawned: %d" % old if l.startswith("spawned: ") else l for l in text.split("\n")))
    os.makedirs(os.path.join(state, "events"), exist_ok=True)
    # its turn ended 40 minutes ago, in the words Claude Code's Stop hook hands over
    hook = json.dumps({"session_id": SID, "hook_event_name": "Stop", "last_assistant_message": "The full suite is running in the background. I'll hand off when it finishes.",
                       "stop_hook_active": False})
    env = "JARVIS_ROLE=worker JARVIS_BRIEF=%s JARVIS_RUN=%s" % (BRIEF, RUN)
    r.sh("%s handoffs/bin/jarvis hook event working </dev/null; printf '%%s' '%s' | %s handoffs/bin/jarvis hook event stop" % (env, hook.replace("'", "'\\''"), env))
    log = os.path.join(state, "events", "2026-12-20-1000-csv-export.jsonl")
    lines = [json.loads(l) for l in open(log)]
    with open(log, "w") as f:
        for l in lines:
            l["t"] = old + 1200
            f.write(json.dumps(l, separators=(",", ":"), ensure_ascii=False) + "\n")
    # the worker's Claude process, as Claude Code records it, with one Bash-tool command still running under it
    cc = os.path.join(r.work, "cc")
    os.makedirs(os.path.join(cc, "sessions"))
    os.makedirs(os.path.join(cc, "shell-snapshots"))
    snap = os.path.join(cc, "shell-snapshots", "snapshot-zsh-1.sh")
    open(snap, "w").close()
    with open(os.path.join(cc, "agent.sh"), "w") as f:
        f.write("/bin/sh -c '. %s; sleep 300; :' &\necho $! > %s/child\nwait\nsleep 300\n" % (snap, cc))
    agent = subprocess.Popen(["/bin/sh", os.path.join(cc, "agent.sh")], start_new_session=True)
    time.sleep(0.5)
    began = subprocess.run(["ps", "-o", "lstart=", "-p", str(agent.pid)], stdout=subprocess.PIPE, env=dict(os.environ, TZ="UTC", LC_ALL="C")).stdout.decode().strip()
    with open(os.path.join(cc, "sessions", "%d.json" % agent.pid), "w") as f:
        json.dump({"pid": agent.pid, "sessionId": SID, "cwd": os.path.realpath(r.repo), "procStart": began, "status": "idle"}, f)
    os.makedirs(os.path.join(state, "sessions"), exist_ok=True)
    with open(os.path.join(state, "sessions", RUN), "w") as f:
        f.write(SID + "\n")

    def ticks():
        r.sh("CLAUDE_CONFIG_DIR=%s handoffs/bin/jarvis watch --once" % cc)
        scr = os.path.join(state, "screen-" + RUN)
        if os.path.exists(scr):
            os.utime(scr, (old, old))
        r.sh("CLAUDE_CONFIG_DIR=%s handoffs/bin/jarvis watch --once" % cc)
        return "write your handoff" in r.host_log()
    try:
        yield "no nudge while its command runs", not ticks(), r.host_log()[-400:]
        child = int(open(os.path.join(cc, "child")).read())
        subprocess.run(["pkill", "-P", str(child)])
        os.kill(child, signal.SIGKILL)
        time.sleep(0.3)
        yield "a nudge once nothing runs", ticks(), r.host_log()[-400:]
    finally:
        os.killpg(agent.pid, signal.SIGKILL)
        agent.wait()
