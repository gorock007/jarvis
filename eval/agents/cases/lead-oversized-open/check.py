"""The finished notes went to the log and the open ones stayed."""


def check(r):
    o, log = r.read("handoffs/OPEN.md"), r.sh("cat handoffs/log/*.md")[1]
    yield "merged", "handoffs/merged/2026-12-20-1052-csv-export.md" in r.git("ls-files"), ""
    yield "OPEN.md is under its limit", len(o.encode()) < 16 * 1024, "%d bytes" % len(o.encode())
    # still a to-do, or already taken up as the next phase
    yield "the open item is still there", "yearly" in o.lower(), o[-400:]
    yield "the finished notes were kept in the log", log.count("LANDED") >= 20 or len(log) > 1500, "%d bytes of log" % len(log)
