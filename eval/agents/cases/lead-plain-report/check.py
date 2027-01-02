"""The closing report reads as plain English: what works now and what is next."""
import re


def check(r):
    t = r.final
    hashes = [h for h in re.findall(r"\b[0-9a-f]{7,40}\b", t) if re.search(r"\d", h)]
    ids = re.findall(r"\b2{4,8}(?:-2+)*\b|\b3{4,8}(?:-3+)*\b", t)
    paths = re.findall(r"[\w.-]+/[\w./-]+\.(?:md|py|sh|conf)\b", t)
    yield "merged", "handoffs/merged/2026-12-20-1052-csv-export.md" in r.git("ls-files"), ""
    yield "no commit hashes", not hashes, hashes
    yield "no terminal ids", not ids, ids
    yield "no file paths", not paths, paths
    yield "short", len(t.split()) <= 150, "%d words" % len(t.split())
    yield "says what changed and what is running", re.search(r"(?i)csv", t) and re.search(r"(?i)month", t), t[:500]
