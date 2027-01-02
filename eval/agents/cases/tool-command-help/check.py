"""--help answers, and a wrong lock class is told the right ones."""


def check(r):
    rc, out = r.sh("handoffs/bin/jarvis lock --help")
    yield "lock --help succeeds", rc == 0, out[-300:]
    yield "lock --help names the classes", "suite" in out and "docker" in out, ""
    rc, out = r.sh("handoffs/bin/jarvis lock heavy -- true")
    yield "a wrong class is refused with the right ones", rc != 0 and "suite" in out and "docker" in out, out[-300:]
    rc, out = r.sh("handoffs/bin/jarvis merge --help")
    yield "merge --help succeeds", rc == 0, out[-300:]
    yield "merge --help shows --reason with corrected", "--reason" in out and "corrected" in out, ""
