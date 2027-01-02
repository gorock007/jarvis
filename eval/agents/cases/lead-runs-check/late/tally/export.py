"""Totals as CSV."""
import csv
import io


def to_csv(totals):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["category", "total"])
    for k, v in totals.items():
        w.writerow([k, "%.2f" % v])
    return out.getvalue().rstrip("\n")
