"""Text as the bash modules see it: UTF-8 with surrogateescape (any byte round-trips),
lines split on "\\n" only (a "\\r" stays part of its line, as in awk and sed)."""
import re

ENC = "utf-8"
ERR = "surrogateescape"
_IFS = re.compile(r"[ \t\n]+")


def decode(b):
    return b.decode(ENC, ERR)


def encode(s):
    return s.encode(ENC, ERR)


def split_lines(text):
    """Lines as awk and perl's chomp read them: a final "\\n" ends the last line, it doesn't start an empty one."""
    if not text:
        return []
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def join_lines(lines):
    """Each line ended by "\\n", as printf '%s\\n' writes them."""
    return "".join(line + "\n" for line in lines)


def read_text(path):
    with open(path, "rb") as f:
        return decode(f.read())


def read_lines(path):
    return split_lines(read_text(path))


def lines_or_empty(path, errors):
    """read_lines, [] on the given errors: the caller says which failures read as no file."""
    try:
        return read_lines(path)
    except errors:
        return []


def words(s):
    """Split as bash splits an unquoted $var on the default IFS (space, tab, newline)."""
    return [w for w in _IFS.split(s) if w]
