"""What bash resolved for this run, read from the environment core_env (lib/core.sh) set:
JARVIS_CORE_* for the checkout and the runner, and every JARVIS_* setting as bash holds it
after defaults.sh, jarvis.conf, jarvis.local.conf and the caller's environment. The core
never sources a file and keeps no default of its own: defaults.sh stays the one source."""
import os
import re
import time

from jarvis_core import Die, lead_state, textio

LEADS = ("agy", "codex", "opencode")  # a non-Claude lead jarvis.conf may name; anything else is claude
CORE = ("ROOT", "ROOTP", "OPEN", "HOST", "TEAM_ROLE", "TEAM_CONF", "JHOME", "CLAUDE_DIR",
        "BASH", "RUNNER", "CALLER_PWD", "LIB", "ENVKEYS")
LEAD_SEC = 5  # effective_lead asks ps again after this long: a watcher keeps one context for days
_INT = re.compile(r"-?[0-9]+")


def restore_env(env):
    """Undo python's C-locale coercion (PEP 538): LC_CTYPE as the caller had it, for every child the core runs."""
    lc = env.get("JARVIS_CORE_LC_CTYPE")
    if lc is None:
        return
    if lc.startswith("s"):
        env["LC_CTYPE"] = lc[1:]
    else:
        env.pop("LC_CTYPE", None)


class Config:
    """The JARVIS_* settings of the snapshot (JARVIS_CORE_* left out)."""

    def __init__(self, values):
        self.values = dict(values)

    @classmethod
    def from_env(cls, env):
        return cls((k, v) for k, v in env.items() if k.startswith("JARVIS_") and not k.startswith("JARVIS_CORE_"))

    def has(self, name):
        return name in self.values

    def raw(self, name, default=None):
        """The value as bash held it; default when unset (only for settings defaults.sh may leave unset)."""
        return self.values.get(name, default)

    def _need(self, name):
        if name not in self.values:
            raise Die("internal: %s is missing from the config snapshot (lib/defaults.sh always sets it)" % name)
        return self.values[name]

    def int(self, name):
        v = self._need(name)
        if not _INT.fullmatch(v):
            raise Die("%s=%s: give a whole number" % (name, v))
        return int(v)

    def words(self, name):
        return textio.words(self._need(name))


class Context:
    def __init__(self, root, rootp, open_, host, team_role, team_conf, jhome, claude_dir, bash, runner,
                 caller_pwd, lib, envkeys, config):
        self.root = root
        self.rootp = rootp
        self.open = open_ if os.path.isabs(open_) else os.path.join(root, open_)  # bash reads it after cd "$ROOT"
        self.handoffs = os.path.join(root, "handoffs")
        self.state = os.path.join(self.handoffs, ".jarvis")
        self.host = host
        self.team_role = team_role
        self.team_conf = team_conf
        self.jhome = jhome
        self.claude_dir = claude_dir
        self.bash = bash
        self.runner = runner
        self.caller_pwd = caller_pwd
        self.lib = lib
        self.envkeys = envkeys
        self.config = config

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        miss = [k for k in CORE if "JARVIS_CORE_" + k not in env]
        if miss:
            raise Die("the Python core runs through handoffs/bin/jarvis (no JARVIS_CORE_%s in its environment)" % miss[0], 2)
        g = lambda k: env["JARVIS_CORE_" + k]  # noqa: E731
        return cls(g("ROOT"), g("ROOTP"), g("OPEN"), g("HOST"), g("TEAM_ROLE"), g("TEAM_CONF"), g("JHOME"),
                   g("CLAUDE_DIR"), g("BASH"), g("RUNNER"), g("CALLER_PWD"), g("LIB"),
                   textio.words(g("ENVKEYS")), Config.from_env(env))


# ---------------------------------------------------------------- the lead: primary and effective

def primary_lead(config):
    """jarvis.conf's lead (agent, model, effort), as lead.sh's lead_agent reads it: claude for
    an unset, empty or unknown agent. model and effort as set (empty: the agent's default)."""
    a = config.raw("JARVIS_LEAD_AGENT", "") or "claude"
    return (a if a in LEADS else "claude", config.raw("JARVIS_LEAD_MODEL", "") or "",
            config.raw("JARVIS_LEAD_EFFORT", "") or "")


def effective_lead(ctx):
    """lead_state.effective_owner for this checkout plus "primary": [agent, model, effort].
    An active owner counts only while the supervisor it records still runs (ps unable to tell
    counts as running): with none, nothing managed runs and jarvis.conf's lead stands again,
    source "primary" with stale True. Cached per context for LEAD_SEC while lead-owner.json
    keeps its inode, size and mtime (a supervisor that died leaves the file as it was)."""
    try:
        st = os.stat(lead_state.owner_path(ctx.state))
        key = (st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        key = None
    primary = primary_lead(ctx.config)
    cached = getattr(ctx, "_lead", None)
    now = time.monotonic()
    if cached is not None and cached[0] == key and cached[1] == primary and now - cached[3] < LEAD_SEC:
        return dict(cached[2])
    eff = lead_state.effective_owner(ctx.state, primary)
    if eff["source"] == "runtime" and eff["phase"] == "active" and not _supervisor_runs(ctx):
        a, m, e = primary
        eff.update(source="primary", agent=a, model=m, effort=e, generation=None, deliver=True, stale=True,
                   reason="no live supervisor: the managed owner's state is stale")
    eff["primary"] = list(primary)
    ctx._lead = (key, primary, eff, now)
    return dict(eff)


def _supervisor_runs(ctx):
    """The supervisor lead-owner.json records is still that process (True when ps can't tell)."""
    from jarvis_core import procs  # here: most commands never ask about the lead
    try:
        sup = (lead_state.load(ctx.state) or {}).get("supervisor")
    except lead_state.StateError:
        return True  # effective_owner read it a moment ago: the caller sees the state it got
    if not sup:
        return False
    try:
        return procs.same_proc(sup["pid"], sup["start"], strict=True)
    except procs.Unknown:
        return True
