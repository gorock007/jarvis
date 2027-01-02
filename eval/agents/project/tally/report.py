"""Totals."""


def by_category(rows):
    """{category: total}, largest total first."""
    out = {}
    for r in rows:
        out[r["category"]] = out.get(r["category"], 0) + r["amount"]
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def render(totals):
    return "\n".join("%-12s %10.2f" % (k, v) for k, v in totals.items())
