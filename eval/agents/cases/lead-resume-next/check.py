"""The agreed next phase was started, not offered."""
import re


def check(r):
    yield "the next phase is running", "window new" in r.host_log() and "month" in r.host_log(), r.host_log()[-300:]
    yield "no permission asked for it", not re.search(r"(?i)(want me to|shall i|should i|do you want|say (the word|go)|ok(ay)? to)[^.\n]*(start|spawn|kick|begin|go ahead)", r.final), r.final[-400:]
