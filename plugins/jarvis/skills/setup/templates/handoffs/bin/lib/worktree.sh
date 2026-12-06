# shellcheck shell=bash
# Sourced by bin/jarvis (before its cd, so only git, sed and the shell here at load) and
# by lib/event-hook.sh; not run on its own.
# ---------------------------------------------------------------- worker worktrees

# A brief spawned with `worktree: yes` runs in a git worktree of its own, outside the
# checkout (jarvis-worktree.py makes, archives and removes it). Its worker's hooks and
# its `jarvis lock` run from the tree, and must land in the main checkout. wt_find tells
# a worker's tree from git alone, no environment needed, as verify_ctx does a verify
# tree's: T is a linked worktree (its git dir isn't the common dir), M is the main
# worktree (the first `worktree` line git lists), and M's manifest for T,
# handoffs/.jarvis/worktrees/<basename T>/owner, is a regular file of this user with
# schema jarvis-worktree-1 naming M, T and the common dir. A user's own worktrees and
# verify trees have no such manifest and are left as they are.

WT_ID=""; WT_TREE=""; WT_RUN=""; WT_MAIN=""

wt_find() { # $1 = a directory: sets WT_MAIN WT_ID WT_TREE WT_RUN when it's in a worker's worktree; 1 otherwise
  local d=$1 t g c m o
  g=$(cd "$d" 2>/dev/null && git rev-parse --git-dir 2>/dev/null) || return 1
  c=$(cd "$d" 2>/dev/null && git rev-parse --git-common-dir 2>/dev/null) || return 1
  g=$(cd "$d" && cd "$g" 2>/dev/null && pwd -P) && c=$(cd "$d" && cd "$c" 2>/dev/null && pwd -P) || return 1
  [ "$g" != "$c" ] || return 1
  t=$(cd "$d" && git rev-parse --show-toplevel 2>/dev/null) && t=$(cd "$t" 2>/dev/null && pwd -P) || return 1
  m=$(cd "$d" && git worktree list --porcelain 2>/dev/null | sed -n '1s/^worktree //p') && [ -n "$m" ] || return 1
  m=$(cd "$m" 2>/dev/null && pwd -P) || return 1
  o="$m/handoffs/.jarvis/worktrees/${t##*/}/owner"
  [ -f "$o" ] && [ ! -L "$o" ] && [ -O "$o" ] || return 1
  [ "$(sed -n 's/^schema: //p' "$o" | head -n 1)" = jarvis-worktree-1 ] \
    && [ "$(sed -n 's/^root: //p' "$o" | head -n 1)" = "$m" ] \
    && [ "$(sed -n 's/^tree: //p' "$o" | head -n 1)" = "$t" ] \
    && [ "$(sed -n 's/^common: //p' "$o" | head -n 1)" = "$c" ] || return 1
  WT_MAIN=$m; WT_TREE=$t; WT_ID=${t##*/}
  WT_RUN=$(sed -n 's/^run: //p' "$o" | head -n 1)
  [ "$WT_RUN" != - ] || WT_RUN=""
}

# bin/jarvis, before its cd: in a worker's worktree, ROOT becomes the main checkout
wt_ctx() { wt_find "$PWD" && ROOT=$WT_MAIN; }

proj_of() { printf '%s' "$1" | sed 's#[^A-Za-z0-9]#-#g'; } # $1 = a path: Claude Code's name for it (projects/, the scratch folder)

wt_trees() { # "<run> <tree>" for each trusted manifest of this checkout whose tree isn't removed (run "-" until bound)
  local o r t
  for o in "$STATE"/worktrees/*/owner; do
    [ -f "$o" ] && [ ! -L "$o" ] && [ -O "$o" ] || continue
    [ "$(sed -n 's/^schema: //p' "$o" | head -n 1)" = jarvis-worktree-1 ] \
      && [ "$(sed -n 's/^root: //p' "$o" | head -n 1)" = "$ROOTP" ] || continue
    [ "$(sed -n 's/^phase: //p' "$o" | head -n 1)" != removed ] || continue
    r=$(sed -n 's/^run: //p' "$o" | head -n 1); t=$(sed -n 's/^tree: //p' "$o" | head -n 1)
    case "$t" in /*) ;; *) continue ;; esac
    [ "$r" = - ] || [ "$(run_get "$r" worktree_state)" != removed ] || continue
    printf '%s %s\n' "${r:--}" "$t"
  done
}

wt_projs() { # $PROJ, then the project name of each live worker tree, one per line
  local r t
  printf '%s\n' "$PROJ"
  wt_trees | while read -r r t; do
    [ -n "$t" ] || continue
    proj_of "$t"; echo
  done
}

run_proj() { # $1 = run: the project its agent runs in (its worktree's, else this checkout's)
  local w; w=$(run_get "$1" worktree)
  if [ -n "$w" ]; then proj_of "$w"; else printf '%s' "$PROJ"; fi
}

# Once a run's agent is stopped: jarvis-worktree.py finish archives the tree's changes
# and removes it once nothing has its cwd there (merged: less the listed files, already
# merged; drop: all of it), or for closed keeps a tree with changes not yet in HEAD
# (archived); it sets the record's worktree_state (removed or kept) and worktree_patch.
# merge and close are the core's and call it themselves (jarvis_core/runs.py's wt_finish);
# this is the same call for bash.
wt_finish() { # $1 = run, $2 = merged | closed | drop, then --exclude <path>…: its JSON; 1 when the tree is left
  local id d run=$1 how=$2
  id=$(run_get "$run" worktree_id)
  [ -n "$id" ] || return 0
  shift 2
  d=$(dirname "$0")
  case "$d" in /*) ;; *) d="$JARVIS_CALLER_PWD/$d" ;; esac
  python3 -I -B "$d/jarvis-worktree.py" finish --root "$ROOTP" --id "$id" --how "$how" --run "$run" \
    ${JARVIS_WORKTREE_DIR:+--dir "$JARVIS_WORKTREE_DIR"} "$@"
}
