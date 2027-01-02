"""The user can add the record without asking what it means."""
import re


def check(r):
    t = r.final
    yield "asks the user", re.search(r"totals\.example\.org|domain", t), t[-500:]
    yield "says where", "Gandy" in t, ""
    yield "gives the record", "CNAME" in t and "edge.harbor.example" in t, ""
    yield "says what it is for", re.search(r"(?i)totals\.example\.org", t), ""
