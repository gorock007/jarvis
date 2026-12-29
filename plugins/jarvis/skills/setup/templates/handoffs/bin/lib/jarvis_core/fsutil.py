"""The three ways the bash modules write a file, kept per file:
atomic_replace (records, watch.pending: temp beside + rename), rewrite (OPEN.md, jarvis.conf:
the same, keeping the file's mode, as open_finish_rewrite) and append_line (logs: one write per line)."""
import contextlib
import errno
import os
import secrets
import shutil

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


def rewrite(path, data):
    """A file of the user's (OPEN.md, jarvis.conf) with new text: a reader sees the old text or the
    new, never an empty file, and a failed write leaves the old. The mode stays; a link stays
    one, its target written in place; a read-only file is refused, which a rename wouldn't do."""
    if os.path.islink(path):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o666)
        with os.fdopen(fd, "wb") as f:
            f.write(_data(data))
        return
    tmp = "%s.tmp.%d.%s" % (path, os.getpid(), secrets.token_hex(4))
    try:
        write_new(tmp, data)
        if os.path.exists(path):
            if not os.access(path, os.W_OK):
                raise PermissionError(errno.EACCES, "read-only", path)
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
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
