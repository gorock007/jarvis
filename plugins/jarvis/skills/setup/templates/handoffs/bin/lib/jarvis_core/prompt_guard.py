"""The watcher's auto-approval guard: lib/watch.sh's watch_prompt_action heredoc, verbatim.

evaluate() returns ("trust", "enter", "trust") or ("edit", "enter", <path relative to root>)
only for a fully recognized, allowlisted prompt, and None (deny) for everything else: an
unknown UI shape, wording or width, a control character, a malformed scope, a path outside
the checkout (through any symlink), an exclusion in any letter case, a protected file, or an
error of any kind. The bash heredoc exited 1 to deny; here the same checks raise _Deny.

tail_matches() is the re-read check before it (L000003): the 80-line screen the edit is
judged on must end with the very rows detection saw, else the screen moved and it fails closed.
"""
import os
import re
from pathlib import Path

_SPACE_END = re.compile(r"[ \t\n\v\f\r]+$", re.M)


class _Deny(Exception):
    pass


def deny():
    raise _Deny()


def screen_text(raw):
    """A host read as bash held it: `sed -e 's/[[:space:]]*$//'` on each row, then $(…) drops the trailing newlines."""
    return "\n".join(_SPACE_END.sub("", s) for s in raw.split("\n")).rstrip("\n")


def tail_matches(screen_80, detected_tail):
    """[ -n "$2" ] && [ "$(printf '%s\\n' "$screen" | tail -n <rows of $2>)" = "$2" ]"""
    if not detected_tail:
        return False
    n = detected_tail.count("\n") + 1
    rows = (screen_80 + "\n").split("\n")[:-1]
    return "\n".join(rows[-n:]).rstrip("\n") == detected_tail


def evaluate(root, brief, agent, spawned, screen):
    """root: the checkout as pwd -P names it; brief, agent, spawned: the run's record values;
    screen: the rows to judge (Claude's: the 80-line re-read, already checked by tail_matches)."""
    if agent not in ("claude", "codex"):  # watch_prompt_action's own case: no other agent's prompt is answered
        return None
    try:
        return _evaluate(root, brief, agent, spawned, screen)
    except Exception:  # _Deny, or anything the heredoc would have died of: fail closed
        return None


def _evaluate(root, brief, agent, spawned, screen):
    # bash ran the heredoc in $ROOT, so a relative brief is read there
    brief_file = brief if os.path.isabs(brief) else os.path.join(root, brief)

    # Do not interpret terminal escape/control sequences as a path or an approval.
    if any(ord(c) < 32 and c not in "\n\t" for c in screen):
        deny()
    raw_lines = [s.rstrip() for s in screen.splitlines()]
    # Both layouts below are copied from live screens (Claude Code 2.1.311, Codex
    # 0.157.1; eval/terminals/41-48). Any other shape, wording or width fails closed.
    if agent == "codex":
        # The trust prompt is a full screen of its own: blank rows, then exactly
        #   Folder access / <checkout path, maybe wrapped> / blank / the paragraph /
        #   blank / › 1. Trust and continue / 2. Quit / blank / enter continue · esc quit
        rows = raw_lines
        while rows and not rows[0]:
            rows = rows[1:]
        gaps = [i for i, s in enumerate(rows) if not s]
        if len(gaps) != 3 or rows[0] != "  Folder access" or gaps[0] < 2:
            deny()
        folder, para, menu, foot = rows[1:gaps[0]], rows[gaps[0] + 1:gaps[1]], rows[gaps[1] + 1:gaps[2]], rows[gaps[2] + 1:]
        text = "Trust this folder? Codex can read, edit, and run files here, subject to your permission settings. " \
            "Folder settings can run code automatically, even without a model request. " \
            "Continue only if you trust these files. Your trust decision will be saved."
        if any(not s.startswith("  ") or s[2:3] == " " for s in folder + para) or " ".join(s[2:] for s in para) != text \
                or menu != ["› 1. Trust and continue", "  2. Quit"] or foot != ["  enter continue · esc quit"]:
            deny()
        # A wrapped path is split mid-word, so its rows join with nothing between them.
        shown = "".join(s[2:] for s in folder)
        try:
            if not os.path.isabs(shown) or not os.path.samefile(shown, root):
                deny()
        except OSError:
            deny()
        # Trust highlighted: Enter confirms it. A digit only moves the highlight in
        # this menu, so with Quit highlighted nothing is sent (the menu check above).
        return ("trust", "enter", "trust")

    # Claude's edit dialog ends the screen, nothing in a box or gutter:
    #   ⏺ Update|Write(<path>)        the tool header, if it hasn't scrolled off
    #   ──────────                    full-width rule
    #    Edit file | Create file | Overwrite file
    #    <path>                       one row; a long one is shortened to …<tail>
    #   ╌╌╌╌╌╌╌╌╌╌                    then diff rows, then ╌╌╌╌╌╌╌╌╌╌ again
    #    Do you want to make this edit to <name>? | create <name>? | overwrite <name>?
    #    ❯ 1. Yes / 2. Yes, and switch to accept edits (…) / 3. No / blank / footer
    # The path comes only from the row under the title. Diff rows are untrusted text,
    # but each starts with its line number or, wrapped, with 3+ spaces, so none can
    # pass for a rule or title row (column 0 or 1).
    kinds = {"Edit file": ("Update", r"make this edit to"), "Create file": ("Write", r"create"),
             "Overwrite file": ("Write", r"overwrite")}
    tail = raw_lines
    while tail and not tail[-1]:
        tail = tail[:-1]
    if len(tail) < 12 or tail[-1] != " Esc to cancel · Tab to amend" or tail[-2] != "":
        deny()
    end = len(tail) - 2
    opts = [i for i in range(end) if tail[i].startswith(" ❯ 1. ")]
    if len(opts) != 1 or tail[end - 1] != "   3. No":
        deny()
    idx = opts[0] - 1   # the question, and the only prompt-like row on the screen
    if any(re.search(r"(?i)would you like|do you want|bash command|allow once", s) for i, s in enumerate(tail) if i != idx):
        deny()
    option2 = " ".join(s.strip() for s in tail[opts[0] + 1:end - 1])
    if tail[opts[0]] != " ❯ 1. Yes" or not tail[opts[0] + 1].startswith("   2. ") \
            or any(not s.startswith("      ") for s in tail[opts[0] + 2:end - 1]) \
            or option2 != "2. Yes, and switch to accept edits (auto-approve file edits and common file commands) for this session (shift+tab)":
        deny()
    low = idx - 1
    if low < 5 or not re.fullmatch(r"╌{20,}", tail[low]):
        deny()
    high = low - 1
    while high >= 0 and re.match(r" {0,6}\d+(?: |$)| {3,}\S", tail[high]):
        # A row that echoes a tool header or dialog title is not trusted as plain diff.
        if re.search(r"⏺|(?:Edit|Create|Overwrite) file", tail[high]):
            deny()
        high -= 1
    if high < 3 or tail[high] != tail[low] or len(tail[high - 3]) != len(tail[low]) \
            or not re.fullmatch(r"─+", tail[high - 3]) or high == low - 1:
        deny()
    title, path = tail[high - 2][1:], tail[high - 1][1:]
    if tail[high - 2][:1] != " " or tail[high - 1][:1] != " " or title not in kinds:
        deny()
    tool, ask = kinds[title]
    prompt = re.fullmatch(r" Do you want to " + ask + r" ([^/?]+)\?", tail[idx])
    if not prompt or not path or path != path.strip() or os.path.basename(path) != prompt[1]:
        deny()
    # Above the dialog: no rule or title row (dialog chrome there means this
    # "dialog" sits inside another one), and the nearest line, if any is visible, is
    # the matching tool header, not itself under another pending edit header.
    if any(re.fullmatch(r"─{20,}|╌{20,}| (?:Edit|Create|Overwrite) file", s) for s in tail[:high - 3]):
        deny()
    above = [s.strip() for s in tail[:high - 3] if s.strip()]
    if above:
        head = re.fullmatch(r"⏺ (Update|Write)\(([^()]+)\)", above[-1])
        if not head or head[1] != tool or head[2] != path or (len(above) > 1 and re.match(r"⏺ (?:Update|Write)\(", above[-2])):
            deny()

    def resolve(p):
        if not re.fullmatch(r"[A-Za-z0-9_./@+ -]+", p) or ".." in p.split("/"):
            deny()
        lexical = os.path.abspath(os.path.join(root, p))
        try:
            real = str(Path(lexical).resolve())
            # Even an intermediate symlink outside followed by one back inside is
            # outside this allowlist. Check each prefix, including missing parents.
            prefix = lexical
            while prefix != root and os.path.commonpath([root, prefix]) == root:
                if os.path.commonpath([root, str(Path(prefix).resolve())]) != root:
                    deny()
                prefix = os.path.dirname(prefix)
        except (OSError, RuntimeError):
            deny()
        if any(os.path.commonpath([root, x]) != root for x in (lexical, real)):
            deny()
        return lexical, real

    lexical, real = resolve(path)
    try:
        content = Path(brief_file).read_text()
        scopes = re.findall(r"(?ms)^## Scope\s*\n(.*?)(?=^## |\Z)", content)
        if len(scopes) != 1:
            deny()

        def entries(label):
            rows = re.findall(r"(?m)^- " + label + r":(.*)$", scopes[0])
            if len(rows) > 1 or (label == "May touch" and not rows):
                deny()
            if not rows or rows[0].strip().lower() in ("", "none"):
                return []
            result = []
            for entry in rows[0].split(","):
                entry = entry.strip()
                spans = re.findall(r"`([^`]*)`", entry)
                if re.fullmatch(r"`[^`]*`", entry):
                    entry = spans[0]
                elif len(spans) == 1 and entry.count("`") == 2:
                    # Prose around one backticked path ("root `handoffs/`", "new files in `x/`").
                    # As an exclusion it names the whole path, which only widens it; as a
                    # grant the prose may narrow it, so the entry grants nothing.
                    if label == "May touch":
                        continue
                    entry = spans[0]
                elif "`" in entry or re.search(r"\s", entry):
                    deny()
                a, b = resolve(entry)
                result.append((a, b, entry.endswith("/") or os.path.isdir(a)))
            return result
        allow, block = entries("May touch"), entries("Must not touch")

        def matches(entry, folded=False):
            a, b, directory = entry
            xs, ys = (lexical, real), (a, b)
            if folded:
                xs, ys = [x.casefold() for x in xs], [y.casefold() for y in ys]
            return any(x == y or (directory and x.startswith(y.rstrip("/") + "/"))
                       for x in xs for y in ys)

        def same(entry):  # the file, or a folder above it, is an existing exclusion
            a, b, directory = entry
            p = real
            while os.path.commonpath([root, p]) == root:
                if os.path.exists(p) and os.path.exists(b) and os.path.samefile(p, b):
                    return True
                if not directory or p == root:
                    return False
                p = os.path.dirname(p)
            return False
        # Be conservative on every filesystem: case variants of an exclusion stay
        # excluded, and an allow entry with different casing never grants access.
        if (not any(map(matches, allow)) or any(matches(e, True) for e in block)
                or any(map(same, block)) or any(matches(e, True) and not matches(e) for e in allow)):
            deny()
        for candidate in (lexical, real):
            rel = os.path.relpath(candidate, root)
            parts = rel.lower().split("/")
            name = parts[-1]
            if any(p in (".claude", ".git") for p in parts) or name.startswith(("settings", ".env")) or name.endswith((".pem", ".key")) or name == "jarvis.conf":
                deny()
            if parts[0] == "handoffs":
                # Only an identifiable handoff from this run, explicitly listed as a
                # file, can bypass the root handoffs exclusion. New/unknown ones wake.
                if len(parts) != 2 or not name.endswith(".md") or not any(a == lexical and not d for a, b, d in allow):
                    deny()
                handoff = Path(candidate)
                owners = re.findall(r"(?m)^brief:\s*(\S+)\s*$", handoff.read_text())
                if owners != [brief] or handoff.stat().st_mtime < int(spawned):
                    deny()
        return ("edit", "enter", os.path.relpath(lexical, root))
    except (OSError, ValueError):
        deny()
