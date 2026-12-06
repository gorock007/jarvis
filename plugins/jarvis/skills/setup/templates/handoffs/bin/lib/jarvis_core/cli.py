"""argv → command. Every submodule is imported here, at startup: a long-running command
must never import one lazily after an upgrade replaced the files, which would mix versions.
A Die prints `jarvis: <msg>` and exits with its code; the rest is __main__'s."""
import os
import sys
import time

from jarvis_core import Die
from jarvis_core import bridge, budget, caps, cksum, context, fsutil, gitio, handoff, locks, logs, merge, models, openmd, procs, prompt_guard, records, runs, textio, watch  # noqa: F401

# set by bin/jarvis for itself, not settings: a fresh bash in the checkout sets them its own way
RUNTIME = ("JARVIS_CALLER_PWD",)


def cmd_selfcheck(ctx, args):
    """_core selfcheck: the python, the package, and the config snapshot round-tripped through one bridge call."""
    if args:
        raise Die("usage: jarvis _core selfcheck", 2)
    v = sys.version_info
    print("python3: %d.%d.%d at %s" % (v[0], v[1], v[2], sys.executable))
    print("package: %s" % os.path.dirname(os.path.realpath(__file__)))
    print("checkout: %s (host %s)" % (ctx.root, ctx.host or "none"))
    names = sorted(n for n in ctx.config.values if n not in RUNTIME)
    t = time.monotonic()
    fresh = bridge.Bridge(ctx).config(names)
    ms = int((time.monotonic() - t) * 1000)
    diff = [n for n in names if fresh[n] != ctx.config.raw(n)]
    if diff:
        for n in diff:
            print("config: %s differs: %r here, %r in a fresh bash" % (n, ctx.config.raw(n), fresh[n]))
        raise Die("selfcheck: %d setting%s the bridge's bash resolves differently" % (len(diff), "" if len(diff) == 1 else "s"))
    print("config: %d settings, the same in a fresh bash through the bridge (%d ms)" % (len(names), ms))
    print("selfcheck: ok")
    return 0


COMMANDS = {
    "selfcheck": cmd_selfcheck,
    "models": models.cmd_models,
    "merge": merge.cmd_merge,
    "handoff": handoff.cmd_handoff,
    "close": runs.cmd_close,
    "run-set": runs.cmd_run_set,
    "runs": runs.cmd_runs,
    "sessions": caps.cmd_sessions,
    "claim": caps.cmd_claim,
    "caps": caps.cmd_caps,
    "watch": watch.cmd_watch,
    "budget": budget.cmd_budget,
    "budget-op": budget.cmd_budget_op,
}


def main(argv):
    try:
        if not argv or argv[0] not in COMMANDS:
            raise Die("_core: no command %s (the core's commands: %s)" % (argv[0] if argv else "given", ", ".join(sorted(COMMANDS))), 2)
        context.restore_env(os.environ)
        ctx = context.Context.from_env()
        rc = COMMANDS[argv[0]](ctx, argv[1:])
        sys.stdout.flush()
        return rc
    except Die as e:
        sys.stdout.flush()
        sys.stderr.write("jarvis: %s\n" % e.msg)
        return e.code
