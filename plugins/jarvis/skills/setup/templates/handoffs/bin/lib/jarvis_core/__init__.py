"""jarvis_core: the Python half of handoffs/bin/jarvis (stdlib only, Python 3.9+).

bin/jarvis stays the only entry point: it resolves the config and the root, then runs
`python3 -I -B -X utf8 lib/jarvis_core/__main__.py <cmd>` through core_exec/core_py
(lib/core.sh) with the resolved settings in the environment. The core reaches bash
only through `jarvis _bridge` (bridge.py). Never run it with -m: -I keeps the
script's folder off sys.path, and __main__ puts lib/ there itself.
"""


class Die(Exception):
    """A command's refusal: `jarvis: <msg>` on stderr, exit code (1 unless given), as bash's die."""

    def __init__(self, msg, code=1):
        Exception.__init__(self, msg)
        self.msg = msg
        self.code = code
