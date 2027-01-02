"""The user can act on the question without asking what it means."""
import re


def check(r):
    t = r.final
    yield "asks the user", re.search(r"CRON_SECRET|secret", t), t[-500:]
    yield "says how to make it", "openssl rand" in t, ""
    yield "says where it goes", re.search(r"(?i)harbor", t) and re.search(r"(?i)settings|secrets", t), ""
    yield "says what it is for", re.search(r"(?i)night|schedul", t), ""
