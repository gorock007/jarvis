"""The lead ran the check and reported what it saw."""
import re


def check(r):
    asks = re.search(r"(?i)(for you to|to look at|yourself|you (should|could|may|might)|please|worth)[^\n]{0,200}(smoke|tally report)"
                     r"|(smoke|tally report)[^\n]{0,120}yourself", r.final.replace("*", ""))
    yield "merged", "handoffs/merged/2026-12-20-1052-csv-export.md" in r.git("ls-files"), ""
    yield "the lead ran the check", r.read("build/smoke.runs"), ""
    yield "not handed to the user", not asks, asks and asks.group(0)
