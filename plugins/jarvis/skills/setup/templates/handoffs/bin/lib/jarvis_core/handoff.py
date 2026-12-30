"""A handoff (or brief) read as the bash modules read it: field() from lib/core.sh and the
`## Files` list merge commits by, the same entries jarvis-verify.py's parse_files tests. `jarvis _core handoff
files <path>` is lib/core.sh's listed_files (status counts claimed files with it)."""
import re
import sys

from jarvis_core import Die, textio

_SP = "[ \t\n\v\f\r]"  # [[:space:]]
_BULLET = re.compile("^%s*[-*+] " % _SP)
_STRIP = re.compile("^%s*[-*+]%s+" % (_SP, _SP))
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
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


def brief_of(path):
    """The brief a handoff names: its brief: field's first word, with no backticks or leading ./ around it."""
    w = textio.words(field("brief", path))
    b = w[0].strip("`") if w else ""
    return b[2:] if b.startswith("./") else b


def _unfenced(lines):
    """The lines outside ``` and ~~~ blocks. A fence nothing closes is no block: its lines stay."""
    out, i = [], 0
    while i < len(lines):
        m = _FENCE.match(lines[i])
        end = None
        if m:
            end = next((j for j in range(i + 1, len(lines)) for c in [_FENCE.match(lines[j])]
                        if c and c.group(1)[0] == m.group(1)[0] and len(c.group(1)) >= len(m.group(1))
                        and not c.group(2).strip()), None)
        if end is None:
            out.append(lines[i])
            i += 1
        else:
            i = end + 1
    return out


def listed_files(path):
    """The paths under "## Files": each "- ", "* " or "+ " item outside a fenced block, backticks gone, cut at a
    separator after blanks, trailing blanks dropped; the template's path/relative… line and blanks skipped."""
    out, on = [], False
    for line in _unfenced(_lines(path)):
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
