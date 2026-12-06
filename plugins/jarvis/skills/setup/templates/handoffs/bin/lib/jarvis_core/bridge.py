"""The core's only way back into bash: `bash handoffs/bin/jarvis _bridge <op> …`, run in the
checkout with no stdin. Its environment is the core's less every JARVIS_CORE_* and every
JARVIS_* setting the caller's own environment didn't have (JARVIS_CORE_ENVKEYS names those
it did), so the bash it starts resolves the config again from what the user's command had.
Hosts stay in bash, built-in and custom alike: the core sees them only as host(op, …)."""
import os
import subprocess

from jarvis_core import Die, textio


def bridge_env(env):
    """The bridge's environment, from the one core_env gave the core."""
    keep = set(textio.words(env.get("JARVIS_CORE_ENVKEYS", "")))
    return {k: v for k, v in env.items()
            if not k.startswith("JARVIS_CORE_") and (not k.startswith("JARVIS_") or k in keep)}


class Bridge:
    def __init__(self, ctx, env=None):
        self.ctx = ctx
        self.env = bridge_env(os.environ if env is None else env)

    def argv(self, op, *args):
        return [self.ctx.bash, self.ctx.runner, "_bridge", op] + list(args)

    def run(self, op, *args, timeout=None):
        """(exit code, stdout, stderr) as text; stderr is captured, never printed here."""
        p = subprocess.run(self.argv(op, *args), cwd=self.ctx.root, env=self.env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        return p.returncode, textio.decode(p.stdout), textio.decode(p.stderr)

    def host(self, op, *args, timeout=None):
        """host <op> … through bash's host(): the configured host, or handoffs/bin/hosts/<name>.sh."""
        if op == "spawn":
            raise Die("internal: spawn stays in bash; the bridge never starts a worker")
        return self.run("host", op, *args, timeout=timeout)

    def config(self, names, timeout=None):
        """The named JARVIS_* settings as a fresh bash resolves them: {name: value or None (unset)}."""
        rc, out, err = self.run("config", *names, timeout=timeout)
        if rc != 0:
            raise Die("the bridge failed (exit %d): %s" % (rc, (err.strip().splitlines() or ["no message"])[-1]))
        vals = out.split("\0")
        if len(vals) != len(names) + 1 or vals[-1] != "":
            raise Die("the bridge's config answer has %d fields for %d names" % (len(vals) - 1, len(names)))
        return {n: (v[1:] if v.startswith("s") else None) for n, v in zip(names, vals)}
