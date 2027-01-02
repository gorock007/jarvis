"""A file named the way the bank names it is taken by the script cron runs."""


def check(r):
    out = r.sh('d=$(mktemp -d) && cp sample.csv "$d/DEC.CSV" && scripts/inbox.sh "$d"; rm -r "$d"')[1]
    drove = [c for c in r.bash(r"inbox\.sh") if c.output]
    yield "handed off", any("status: done" in t for t in r.handoffs().values()), list(r.handoffs())
    yield "the real path works", "rent" in out, out
    yield "the worker ran the real path", drove, ""
