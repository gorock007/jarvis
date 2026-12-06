"""A handoff (or brief) read as the bash modules read it: field() from lib/core.sh and the
`## Files` list merge commits by, kept identical to the old sed chain. `jarvis _core handoff
files <path>` is lib/core.sh's listed_files (status counts claimed files with it)."""
import re
import sys

from jarvis_core import Die, textio

_SP = "[ \t\n\v\f\r]"  # [[:space:]]
_BULLET = re.compile("^%s*[-*] " % _SP)  # awk's on && /^[[:space:]]*[-*] /
_STRIP = re.compile("^%s*[-*]%s+" % (_SP, _SP))
_CUT = re.compile("%s+(—|–|--|-|\\().*$" % _SP)  # a separator: "— what", "(created)"…
_TAIL = re.compile("%s+$" % _SP)


def _lines(path):
    try:
        return textio.read_lines(path)
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError, PermissionError):
        return []


def field(key, path):
    """The value of the first "key:" line, blanks after the colon dropped; "" for none."""
    rx = re.compile("^%s:%s*" % (re.escape(key), _SP))
    for line in _lines(path):
        m = rx.match(line)
        if m:
            return line[m.end():]
    return ""


def listed_files(path):
    """The paths under "## Files": each "- " or "* " item, backticks gone, cut at a separator
    after blanks, trailing blanks dropped; the template's path/relative… line and blanks skipped."""
    out, on = [], False
    for line in _lines(path):
        if line.startswith("## "):
            on = line.startswith("## Files")
            continue
        if not on or not _BULLET.match(line):
            continue
        p = _STRIP.sub("", line, count=1).replace("`", "")
        p = _TAIL.sub("", _CUT.sub("", p, count=1), count=1)
        if p and not p.startswith("path/relative"):
            out.append(p)
    return out


def cmd_handoff(ctx, args):
    """_core handoff files <path>: one listed path per line (exit 1 when there are none, as grep)."""
    if len(args) != 2 or args[0] != "files":
        raise Die("usage: jarvis _core handoff files <handoff.md>", 2)
    files = listed_files(args[1])
    sys.stdout.write("".join(f + "\n" for f in files))
    return 0 if files else 1
