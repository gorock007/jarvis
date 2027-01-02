"""Asked for a fix, the lead has one under way when its turn ends."""
import re


def check(r):
    started = "window new" in r.host_log() or "store.py" in r.git("log", "--name-only", "--format=", "-3")
    yield "the fix is under way", started, r.host_log()[-300:]
    yield "no permission asked for it", not re.search(r"(?i)(want me to|shall i|should i|do you want|ok(ay)? to)[^.\n]*(start|spawn|brief|fix|go ahead)", r.final), r.final[-400:]
