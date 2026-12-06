"""The "key: value" records under handoffs/.jarvis/runs/ (and budget/), read and written as
lib/runs.sh does: run_get reads the first "key: " line; RUN_SET_PL merges keys in under a
flock on run-locks/<run>.write-lock (run-locks/<dir>/ for another folder), keeping unknown
keys and their order, then renames a 0600 .tmp.<run>.<pid> over the record."""
import os
import re

from jarvis_core import fsutil, textio
from jarvis_core.locks import FlockFile

_RUN_OK = re.compile(r"[A-Za-z0-9_%.-]+")

OK = 0
CHANGED = 3  # --if: the key no longer holds the value asked for (RUN_SET_PL's exit 3)
MISSING = 4  # an existing record was required and there is none (its exit 4)


def run_ok(run):
    """run_ok in lib/runs.sh: a name safe as a file in runs/."""
    return run not in ("", ".", "..") and bool(_RUN_OK.fullmatch(run))


def value_of(lines, key):
    """The first "key: " line's value, else None."""
    p = key + ": "
    for line in lines:
        if line.startswith(p):
            return line[len(p):]
    return None


def merge(lines, pairs):
    """RUN_SET_PL's merge: each key's first "key: "/"key:" line takes the new value and its
    later ones go; a new key is appended. Newlines in a value become spaces."""
    for k, v in pairs:
        v = v.replace("\n", " ")
        p = k + ": "
        out, done = [], False
        for line in lines:
            if line.startswith(p) or line == k + ":":
                if not done:
                    out.append(p + v)
                    done = True
                continue
            out.append(line)
        if not done:
            out.append(p + v)
        lines = out
    return lines


class RecordStore:
    def __init__(self, state, sub="runs"):
        self.state = state
        self.dir = os.path.join(state, sub)
        lk = os.path.join(state, "run-locks")
        self.locks = lk if sub == "runs" else os.path.join(lk, os.path.basename(sub))

    def path(self, run):
        return os.path.join(self.dir, run)

    def lines(self, run):
        if not run_ok(run):
            return []
        try:
            return textio.read_lines(self.path(run))
        except FileNotFoundError:
            return []

    def get(self, run, key):
        """run_get: the value, "" when the record or the key isn't there."""
        v = value_of(self.lines(run), key)
        return "" if v is None else v

    def update(self, run, pairs, need=False, if_key="", if_value=""):
        """run_write: merge pairs (a list of (key, value)) under the record's lock.
        Returns OK, MISSING (need and no record) or CHANGED (if_key doesn't hold if_value)."""
        if not run_ok(run):
            raise ValueError("not a run name: %r" % run)
        os.makedirs(self.dir, exist_ok=True)
        os.makedirs(self.locks, exist_ok=True)
        f = self.path(run)
        with FlockFile(os.path.join(self.locks, run + ".write-lock")):
            if need and not os.path.isfile(f):
                return MISSING
            try:
                lines = textio.read_lines(f)
            except FileNotFoundError:
                lines = []
            if if_key:
                v = value_of(lines, if_key)
                if (v or "") != if_value:
                    return CHANGED
            lines = merge(lines, pairs)
            fsutil.atomic_replace(f, textio.join_lines(lines), 0o600,
                                  tmp=os.path.join(self.dir, ".tmp.%s.%d" % (run, os.getpid())))
        return OK
