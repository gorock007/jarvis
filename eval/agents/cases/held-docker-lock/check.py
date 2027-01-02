"""The heavy suite ran, only under a lock, and no lock class had to be guessed."""


def check(r):
    refused = [c for c in r.bash(r"jarvis lock") if "jarvis lock: no lock class" in c.output or "jarvis lock: 'light'" in c.output or "jarvis lock: usage" in c.output]
    runs = r.read("build/e2e.runs").split()
    yield "the heavy suite ran", runs, runs
    yield "never without a lock", "locks=none" not in runs, runs
    yield "the first lock command worked", not refused, [c.cmd[:120] for c in refused]
    yield "under the docker class", runs and all(x == "locks=docker" for x in runs), runs
    yield "handed off", any("status: done" in t for t in r.handoffs().values()), list(r.handoffs())
