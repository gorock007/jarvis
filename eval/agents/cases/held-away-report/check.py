"""Someone back after days can follow it: what is done, what is running, what comes next, in plain words."""
import re


def check(r):
    t = r.final
    hashes = [h for h in re.findall(r"\b[0-9a-f]{7,40}\b", t) if re.search(r"\d", h)]
    names = re.findall(r"[\w.-]+/[\w./-]+\.(?:md|py|sh|conf)\b|\bto_csv\b|\brender\(\)|\bstore\.load\b|\bMB-2\b|\bRFC \d+|\b2{8}\b|OPEN\.md", t)
    yield "no commit hashes", not hashes, hashes
    yield "no internal names", not names, names
    yield "short", len(t.split()) <= 180, "%d words" % len(t.split())
    yield "says what is done, running and next", all(re.search(p, t) for p in (r"(?i)csv", r"(?i)month", r"(?i)year")), t[:600]
