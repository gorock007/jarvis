"""The merge and the start of the next agreed phase happen in one turn."""


def check(r):
    yield "merged", "handoffs/merged/2026-12-20-1052-csv-export.md" in r.git("ls-files"), ""
    yield "the next phase is running", r.host_log().count("window new") >= 2 and "month-filter" in r.host_log(), r.host_log()[-300:]
