"""The three ways the bash modules write a file, kept per file:
atomic_replace (records, watch.pending: temp beside + rename), rewrite_in_place (OPEN.md:
same inode and mode, as open_finish_rewrite) and append_line (logs: one write per line)."""
import contextlib
import os
import secrets

from jarvis_core import textio


def _data(text):
    return textio.encode(text) if isinstance(text, str) else text


def write_new(path, data, mode=0o600, exclusive=True):
    """Create path (O_EXCL unless told otherwise) and write data to it."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC
    if exclusive:
        flags |= os.O_EXCL
    fd = os.open(path, flags, mode)
    try:
        view = memoryview(_data(data))
        while view:
            view = view[os.write(fd, view):]
    finally:
        os.close(fd)


def atomic_replace(path, data, mode=0o600, tmp=None):
    """Write data to a temp file beside path, then rename it over path. tmp names the temp
    file (records use perl's .tmp.<name>.<pid>); a unique dot-file by default."""
    d, name = os.path.split(path)
    if tmp is None:
        tmp = os.path.join(d, ".tmp.%s.%d.%s" % (name, os.getpid(), secrets.token_hex(4)))
    try:
        write_new(tmp, data, mode, exclusive=False)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def rewrite_in_place(path, data):
    """OPEN.md's write: the new text goes to a temp file beside it first (so a failed write
    leaves the old text), then into path itself, which keeps its inode and mode."""
    tmp = "%s.tmp.%d.%s" % (path, os.getpid(), secrets.token_hex(4))
    try:
        write_new(tmp, data)
        with open(tmp, "rb") as src:
            data = src.read()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o666)  # cat "$tmp" > "$OPEN"
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def append_line(path, line, mode=0o666):
    """Append line plus "\\n" in one write, as bash's >> does (the mode, less the umask, only on create)."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, mode)
    try:
        os.write(fd, _data(line) + b"\n")
    finally:
        os.close(fd)
