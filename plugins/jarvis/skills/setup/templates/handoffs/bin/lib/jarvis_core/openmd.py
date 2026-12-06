"""OPEN.md, read as lib/core.sh reads it (jarvis_terminal, jarvis_external, running_lines),
and open_drop, merge's writer. open_add_running and open_set come with the command that needs them."""
import re

from jarvis_core import fsutil, textio

_SESSION = re.compile(r"Jarvis session:[ \t\n\r\v\f]*")  # sed's [[:space:]]*


def _lines(path):
    try:
        return textio.read_lines(path)
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return []


def _session_word(path):
    """awk '{print $1}' of the first "Jarvis session:" line, after the label; None when there's no such line."""
    for line in _lines(path):
        m = _SESSION.match(line)
        if m:
            w = textio.words(line[m.end():])
            return w[0] if w else ""
    return None


def jarvis_terminal(path):
    """Jarvis's terminal id; "" for none, a <placeholder> or external."""
    w = _session_word(path) or ""
    if w.startswith("<") or w == "external":
        return ""
    return w


def jarvis_external(path):
    """A lead in the user's own terminal or ADE (the headless host): "Jarvis session: external · …"."""
    return _session_word(path) == "external"


def running_lines(path):
    """The "- " items under "## Running workers"."""
    out, on = [], False
    for line in _lines(path):
        if line.startswith("## "):
            on = line.startswith("## Running workers")
            continue
        if on and line.startswith("- "):
            out.append(line)
    return out


def drop(path, needle):
    """open_drop: the "- " items that mention needle go; the file keeps its inode and mode.
    False when there is no file to rewrite (nothing changed), as open_drop's failed awk."""
    try:
        lines = textio.read_lines(path)
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return False
    keep = [line for line in lines if not (needle and line.startswith("- ") and needle in line)]
    fsutil.rewrite_in_place(path, textio.join_lines(keep))
    return True
