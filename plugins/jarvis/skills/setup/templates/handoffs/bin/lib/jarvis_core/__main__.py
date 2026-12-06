# The only file of the core run by path: python3 -I -B -X utf8 lib/jarvis_core/__main__.py <cmd>.
# Keep this file's syntax old (no f-strings, no annotations): an older python3 must
# still read it far enough to say why it stops.
import sys

sys.dont_write_bytecode = True  # belt and braces for anyone who drops -B: no __pycache__ in handoffs/bin
if sys.version_info < (3, 9):
    sys.stderr.write("jarvis: python3 is %d.%d; Jarvis needs 3.9 or newer\n" % tuple(sys.version_info[:2]))
    sys.exit(2)

import os
import signal
import time
import traceback

# lib/, trusted (it is our install): -I left the script's own folder off sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

ERRLOG = "handoffs/.jarvis/core-errors.log"


def on_term(signum, frame):
    sys.exit(143)


def log_error(argv):
    """The traceback into ERRLOG (0600) under the root bash resolved; else on stderr. Returns where it went."""
    root = os.environ.get("JARVIS_CORE_ROOT", "")
    text = "%s pid=%d argv=%r\n%s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), os.getpid(),
                                         argv, traceback.format_exc())
    if root:
        path = os.path.join(root, ERRLOG)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.write(fd, text.encode("utf-8", "surrogateescape"))
            finally:
                os.close(fd)
            return ERRLOG
        except OSError:
            pass
    sys.stderr.write(text)
    return "above"


def run(argv):
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # a closed pipe ends it quietly, as it does bash
    cmd = argv[0] if argv else "-"
    try:
        from jarvis_core.cli import main
        return main(argv)
    except KeyboardInterrupt:
        return 130
    except SystemExit:
        raise
    except BaseException as e:
        where = log_error(argv)
        msg = ("%s: %s" % (type(e).__name__, e)).splitlines()[0] if str(e) else type(e).__name__
        sys.stderr.write("jarvis: internal error in %s: %s (details: %s)\n" % (cmd, msg, where))
        return 70


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
