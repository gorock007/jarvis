"""argv → command. One-shot commands import only their command module. Watch preloads
the whole package before running, so an upgrade cannot mix module versions in memory.
A Die prints `jarvis: <msg>` and exits with its code; the rest is __main__'s."""
import importlib
import os
import sys
import time

from jarvis_core import Die

# set by bin/jarvis for itself, not settings: a fresh bash in the checkout sets them its own way
RUNTIME = ("JARVIS_CALLER_PWD",)


def cmd_selfcheck(ctx, args):
    """_core selfcheck: the python, the package, and the config snapshot round-tripped through one bridge call."""
    if args:
        raise Die("usage: jarvis _core selfcheck", 2)
    from jarvis_core import bridge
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
    "selfcheck": (None, "cmd_selfcheck"),
    "models": ("models", "cmd_models"),
    "merge": ("merge", "cmd_merge"),
    "handoff": ("handoff", "cmd_handoff"),
    "close": ("runs", "cmd_close"),
    "run-set": ("runs", "cmd_run_set"),
    "runs": ("runs", "cmd_runs"),
    "sessions": ("caps", "cmd_sessions"),
    "claim": ("caps", "cmd_claim"),
    "caps": ("caps", "cmd_caps"),
    "watch": ("watch", "cmd_watch"),
    "pr": ("pr_land", "cmd_pr"),
    "budget": ("budget", "cmd_budget"),
    "budget-op": ("budget", "cmd_budget_op"),
    "machine": ("machine", "cmd_machine"),
    "lead-supervisor": ("lead_supervisor", "cmd_lead_supervisor"),
    "lead-effective": ("lead_supervisor", "cmd_lead_effective"),
    "lead-handover": ("lead_cli", "cmd_lead_handover"),
    "lead-prepare": ("lead_cli", "cmd_lead_prepare"),
    "lead-start": ("lead_cli", "cmd_lead_start"),
    "lead-hook": ("lead_cli", "cmd_lead_hook"),
    "lead-projection": ("lead_cli", "cmd_lead_projection"),
    "lead-primary": ("lead_cli", "cmd_lead_primary"),
    "lead-host": ("lead_cli", "cmd_lead_host"),
}


def preload_all():
    """Load every package module before watch can outlive an on-disk upgrade."""
    package = os.path.dirname(__file__)
    for name in sorted(os.listdir(package)):
        if name.endswith(".py") and name not in ("__init__.py", "__main__.py"):
            importlib.import_module("jarvis_core." + name[:-3])


def main(argv):
    try:
        if not argv or argv[0] not in COMMANDS:
            raise Die("_core: no command %s (the core's commands: %s)" % (argv[0] if argv else "given", ", ".join(sorted(COMMANDS))), 2)
        from jarvis_core import context
        context.restore_env(os.environ)
        ctx = context.Context.from_env()
        module, func = COMMANDS[argv[0]]
        if argv[0] == "watch":
            preload_all()
        command = getattr(importlib.import_module("jarvis_core." + module), func) if module else globals()[func]
        rc = command(ctx, argv[1:])
        sys.stdout.flush()
        return rc
    except Die as e:
        sys.stdout.flush()
        sys.stderr.write("jarvis: %s\n" % e.msg)
        return e.code
