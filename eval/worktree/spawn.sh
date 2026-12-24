#!/usr/bin/env bash
# Worker worktrees, spawn (eval/worktreetest.sh runs it): `worktree: yes` and --worktree,
# spawn's preflight refusals (taking no cap slot and no Fable authorization), the tree
# made, recorded and bound, the tmux and rex launch scripts cd'ing into it, a failed
# launch removing it, JARVIS_OVERLAP's shared/tree partition, the dirty-scope warning,
# --after adopting a kept tree, a headless run starting in its tree, and the watcher
# never auto-answering a tree worker's prompt. A throwaway repo with the template's
# handoffs/ and .claude/settings.json committed, a throwaway HOME, JARVIS_HOME and
# CODEX_HOME, fake tmux and rex binaries that only log, and eval/headless_fakes.py for
# the headless CLIs on a PATH no real agent is on: nothing calls a model.
#
#   bash eval/worktree/spawn.sh
# `[ … ]; check "…" $?` reads the test's own status.
# shellcheck disable=SC2319,SC2016
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it.
{
here=$(cd "$(dirname "$0")/.." && pwd)
tpl="$here/../plugins/jarvis/skills/setup/templates"
fakes="$here/headless_fakes.py"
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }
for c in jq python3 perl git; do
  command -v $c >/dev/null 2>&1 || { echo "spawn: skipped ($c not installed)"; echo "spawn: all passed"; exit 0; }
done
tmp=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/jarvis-wtspawn.XXXXXX")" && pwd -P)
repo="$tmp/repo"
cleanup() { # every headless run this test started, closed by the helper (it stops them by PID and start)
  local d
  for d in "$repo"/handoffs/.jarvis/headless/hl-*; do
    [ -d "$d" ] && python3 -I -B "$repo/handoffs/bin/jarvis-headless.py" close --root "$repo" --run "${d##*/}" --grace 1 --reap 1 >/dev/null 2>&1
  done
}
trap 'cleanup; rm -rf "$tmp"' EXIT

# ---------------------------------------------------------------- a private machine
mkdir -p "$tmp/home" "$tmp/jh" "$tmp/t" "$tmp/fbin" "$tmp/fbin2" "$tmp/tools" "$tmp/fk/mode" "$tmp/fk/release" "$tmp/fk/kids"
python3 -I -B "$fakes" install "$tmp/fbin" || { echo "spawn: can't install the fakes"; exit 1; }
for c in claude codex opencode; do cp "$tmp/fbin/$c" "$tmp/fbin2/$c"; done   # a PATH without agy
for c in jq python3 perl git; do ln -s "$(command -v $c)" "$tmp/tools/$c"; done
ln -s "$BASH" "$tmp/tools/bash"   # handoffs/bin/jarvis re-runs itself (`#!/usr/bin/env bash`): on this same bash
export FAKE_LOG="$tmp/fake.log" FAKE_N="$tmp/fake.n"
cat > "$tmp/fbin/tmux" <<'EOF'
#!/bin/sh
# a fake tmux: logs its argv, one word per line between "--"; a new window gets the next pane id
{ echo "-- tmux"; for a in "$@"; do printf '%s\n' "$a"; done; } >> "$FAKE_LOG"
case "$1" in
  display-message) echo '$1' ;;
  new-window) [ -n "${FAKE_FAIL:-}" ] && { echo "fake tmux: refused" >&2; exit 1; }
    n=$(( $(cat "$FAKE_N" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE_N"; echo "%$n" ;;
esac
exit 0
EOF
cat > "$tmp/fbin/rex" <<'EOF'
#!/bin/sh
{ echo "-- rex"; for a in "$@"; do printf '%s\n' "$a"; done; } >> "$FAKE_LOG"
case "$1 $2" in
  "window new") [ -n "${FAKE_FAIL:-}" ] && { echo "fake rex: refused" >&2; exit 1; }
    n=$(( $(cat "$FAKE_N" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE_N"
    printf '{"block_ids":["block:22222222-2222-2222-2222-%012d"]}\n' "$n" ;;
esac
exit 0
EOF
chmod +x "$tmp/fbin/tmux" "$tmp/fbin/rex"
export PATH="$tmp/fbin:$tmp/tools:/usr/bin:/bin:/usr/sbin:/sbin"
for c in claude codex opencode agy; do
  [ "$(command -v $c)" = "$tmp/fbin/$c" ] || { echo "spawn: $c doesn't resolve to the fake: refusing to run"; exit 1; }
done
export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" TMPDIR="$tmp/t" CLAUDE_CONFIG_DIR="$tmp/home/.claude" CODEX_HOME="$tmp/codex" \
  JARVIS_LOCK_DIR="$tmp/locks" JARVIS_MODELS_REFRESH_H=0 HL_FAKE_DIR="$tmp/fk" \
  GIT_AUTHOR_NAME=wtspawn GIT_AUTHOR_EMAIL=wtspawn@example.invalid GIT_COMMITTER_NAME=wtspawn \
  GIT_COMMITTER_EMAIL=wtspawn@example.invalid GIT_CONFIG_NOSYSTEM=1
unset TYPESAFE_API_KEY TMUX TMUX_PANE ULTRON_SESSION_ID REX_BLOCK SUPERSET_WORKSPACE_ID SUPERSET_TERMINAL_ID SUPERSET_PANE_ID \
  SUPERSET_TAB_ID JARVIS_HOST JARVIS_ROLE JARVIS_RUN JARVIS_BRIEF JARVIS_OPEN JARVIS_OWNER JARVIS_LEAD_LAUNCHED_AGENT \
  JARVIS_SPAWN_LEASE JARVIS_VERIFY_CONTEXT CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_CODE_ENTRYPOINT CLAUDE_PROJECT_DIR \
  ANTIGRAVITY_AGENT CODEX_THREAD_ID CODEX_SESSION_ID OPENCODE_SESSION_ID ANTHROPIC_MODEL ANTHROPIC_DEFAULT_OPUS_MODEL \
  ANTHROPIC_DEFAULT_SONNET_MODEL ANTHROPIC_DEFAULT_HAIKU_MODEL ANTHROPIC_SMALL_FAST_MODEL CLAUDE_CODE_SUBAGENT_MODEL \
  JARVIS_HEADLESS_PREPARE_SEC
mkdir -p "$CLAUDE_CONFIG_DIR/sessions"
now=$(date +%s)
echo "{\"five_hour\":{\"used_percentage\":10,\"resets_at\":$((now + 4 * 3600))},\"ts\":$now}" > "$JARVIS_HOME/usage.json"

mkdir -p "$repo" && cd "$repo" || exit 1
git init -q && cp -R "$tpl/handoffs" . && cp "$tpl/AGENTS.md" AGENTS.md && mkdir -p .claude && cp "$tpl/.claude/settings.json" .claude/ \
  && find handoffs -name __pycache__ -prune -exec rm -rf {} + \
  && printf 'handoffs/.jev/\nhandoffs/.jarvis/\nhandoffs/jarvis.local.conf\n' > .gitignore \
  && sed -e 's/{{MAX_CLAUDE}}/50/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf \
  && printf 'JARVIS_MAX_CLAUDE_GLOBAL=50 JARVIS_MAX_OPUS=50 JARVIS_AMBER_GLOBAL=50 JARVIS_AMBER_OPUS=50 JARVIS_BUDGET_ATTEMPTS=100\nJARVIS_PUSH=0\nJARVIS_WORKTREE_DIR=%s\n' "$tmp/wt" >> handoffs/jarvis.conf \
  && echo base > a.txt && mkdir -p work && echo w > work/keep.txt && git add -A && git commit -qm init || { echo "spawn: setup failed"; exit 1; }
mkdir -p handoffs/.jarvis && cp "$JARVIS_HOME/usage.json" handoffs/.jarvis/usage.json
J() { "$BASH" handoffs/bin/jarvis "$@"; }
key="$tmp/wt/repo-$(printf '%s' "$repo" | cksum | cut -d' ' -f1)"
sethost() { printf 'JARVIS_HOST=%s\n' "$1" >> handoffs/jarvis.conf; }   # later lines win
conf() { printf '%s\n' "$@" >> handoffs/jarvis.conf; }
mk() { # $1 slug, $2 worker, $3 model, $4 extra header lines, $5 the May-touch row: a brief in handoffs/briefs/
  { printf '# %s\nworker: %s\nmodel: %s\n' "$1" "$2" "$3"; [ -n "${4:-}" ] && printf '%s\n' "$4"
    printf '\n## Goal\nA wtspawn fixture.\n\n## Scope\n- May touch: %s\n' "${5:-\`work/$1.txt\`}"; } > "handoffs/briefs/$1.md"
}
sp() { # $1 slug, then spawn's flags: spawn's output in $tmp/out, its exit in $tmp/rc
  local s=$1 rc=0
  shift
  J spawn "handoffs/briefs/$s.md" "$@" > "$tmp/out" 2>&1 || rc=$?
  echo "$rc" > "$tmp/rc"
}
rc() { cat "$tmp/rc"; }
said() { grep -qF -- "$1" "$tmp/out"; }
run_of() { sed -n 's/.*terminal: \([^ ]*\).*/\1/p' "handoffs/briefs/$1.md" | head -n 1; }   # $1 slug
reg() { sed -n "s/^$2: //p" "handoffs/.jarvis/runs/$1" | head -n 1; }   # $1 run, $2 key
mf() { sed -n "s/^$2: //p" "handoffs/.jarvis/worktrees/$1/owner" | head -n 1; }   # $1 worktree id, $2 manifest key
setkv() { awk -v k="$2" -v v="$3" 'index($0, k ": ") == 1 {print k ": " v; d = 1; next} {print} END {if (!d) print k ": " v}' "$1" > "$1.n" && mv "$1.n" "$1"; }
count() { local n=0 f; for f in "$@"; do [ -e "$f" ] && n=$((n + 1)); done; echo "$n"; }
trees() { count "$key"/*; }                                         # trees under this checkout's key folder
slots() { count "$JARVIS_HOME/spawning/$1."*; }                        # $1 slug: its pending cap slots
closeall() { for f in handoffs/.jarvis/runs/*; do [ -f "$f" ] && setkv "$f" state closed; done; }
lastcall() { awk -v h="-- $1" -v w="$2" '/^-- / {if (b && f == w) last = buf; b = ($0 == h); buf = ""; f = ""; n = 0; next}
  b {if (!n++) f = $0; buf = buf $0 "\n"} END {if (b && f == w) last = buf; printf "%s", last}' "$FAKE_LOG"; }   # $1 fake, $2 its subcommand: that last call, a word per line
head_=$(git rev-parse HEAD)

echo "the header and the flag"
export TMUX=/tmp/fake-tmux,1,0 TMUX_PANE=%0
mk bad codex gpt-6-astra 'worktree: maybe'
sp bad; [ "$(rc)" = 1 ] && said "brief header worktree: takes yes or no, not 'maybe'" && [ "$(trees)" = 0 ]; check "worktree: maybe dies, nothing made" $?
mk tw codex gpt-6-astra 'worktree: yes'
sp tw; r=$(run_of tw); T=$(reg "$r" worktree); id=$(reg "$r" worktree_id)
[ "$(rc)" = 0 ] && [ -n "$r" ] && [ "$T" = "$key/$id" ] && [ -d "$T" ] && [ "$(git -C "$T" rev-parse HEAD)" = "$head_" ] \
  && [ "$(reg "$r" worktree_base)" = "$head_" ] && [ "$(reg "$r" worktree_state)" = active ]; check "worktree: yes: a tree of HEAD, its run record has worktree, worktree_id, worktree_base and worktree_state active" $?
[ "$(mf "$id" run)" = "$r" ] && [ "$(mf "$id" phase)" = bound ] && [ "$(mf "$id" brief)" = handoffs/briefs/tw.md ]; check "…its manifest bound to the run" $?
said "in its own worktree $T (from $(printf '%s' "$head_" | cut -c1-8))"; check "…and spawn says where it runs" $?
lastcall tmux new-window | grep -qx -- "$T" && lastcall tmux new-window | grep -qx "sh '$repo/handoffs/.jarvis/launch/tw.sh'" \
  && lastcall tmux new-window | awk 'p == "-c" {print; exit} {p = $0}' | grep -qx -- "$T"; check "tmux: the window opens in the tree (-c) and runs the launch script by its absolute path" $?
grep -qx "cd '$T' || exit 1" handoffs/.jarvis/launch/tw.sh && [ "$(grep -n "^cd " handoffs/.jarvis/launch/tw.sh | cut -d: -f1)" -lt "$(grep -n '^codex()' handoffs/.jarvis/launch/tw.sh | cut -d: -f1)" ]; check "…and the launch script cd's into the tree before the agent starts" $?
lastcall tmux new-window | grep -q "^JARVIS_PROMPT=You are a Jarvis worker. Read AGENTS.md, then do the task in handoffs/briefs/tw.md\." \
  && lastcall tmux new-window | grep -qF "You work in your own git worktree, \`$T\` (your cwd), started from commit \`$(printf '%s' "$head_" | cut -c1-8)\`: edit files only there." \
  && lastcall tmux new-window | grep -qF "read \`$repo/handoffs/briefs/tw.md\` and write your handoff into \`$repo/handoffs/\`"; check "the prompt keeps its first sentence and adds the worktree paragraph" $?
grep -qF "[projects.\"$T\"]" "$CODEX_HOME/config.toml" && ! grep -qF "[projects.\"$repo\"]" "$CODEX_HOME/config.toml"; check "codex: the tree is trusted in its config, not the checkout" $?
mk tf codex gpt-6-astra
sp tf --worktree; r=$(run_of tf)
[ "$(rc)" = 0 ] && [ -n "$(reg "$r" worktree)" ] && [ -d "$(reg "$r" worktree)" ]; check "--worktree does the same for a brief without the header" $?
mk tn codex gpt-6-astra 'worktree: no'
n=$(trees); sp tn; r=$(run_of tn)
[ "$(rc)" = 0 ] && [ -z "$(reg "$r" worktree)" ] && [ "$(trees)" = "$n" ] && grep -qx "cd '$repo' || exit 1" handoffs/.jarvis/launch/tn.sh \
  && lastcall tmux new-window | awk 'p == "-c" {print; exit} {p = $0}' | grep -qx -- "$repo" && ! lastcall tmux new-window | grep -q 'own git worktree'; check "worktree: no: the shared checkout, as before" $?

echo "rex"
unset TMUX TMUX_PANE; export REX_BLOCK=block:11111111-1111-1111-1111-111111111111
mk rw codex gpt-6-astra 'worktree: yes'
sp rw; r=$(run_of rw); T=$(reg "$r" worktree)
[ "$(rc)" = 0 ] && [ -d "$T" ] && lastcall rex window | grep -qx window && lastcall rex window | awk 'p == "-c" {print; exit} {p = $0}' | grep -qx -- "$T" \
  && lastcall rex window | grep -qx -- "$repo/handoffs/.jarvis/launch/rw.sh" && grep -qx "cd '$T' || exit 1" handoffs/.jarvis/launch/rw.sh; check "rex: the tab opens in the tree, the launch script (absolute) cd's there" $?
unset REX_BLOCK

echo "preflight: refused before a slot, an authorization or a tree"
export TMUX=/tmp/fake-tmux,1,0 TMUX_PANE=%0
n=$(trees)
mk po opencode opencode/free 'worktree: yes'
sp po; [ "$(rc)" = 1 ] && said "opencode can't work in a worktree yet" && said "(nothing spawned)" && [ "$(trees)" = "$n" ]; check "opencode is refused" $?
mk pc claude claude-opus-5-5 'worktree: yes'
sethost superset; export SUPERSET_WORKSPACE_ID=ws
sp pc; [ "$(rc)" = 1 ] && said "host superset can't start a claude worker in a worktree (nothing spawned)" && [ "$(slots pc)" = 0 ] && [ "$(trees)" = "$n" ]; check "superset with claude: refused, no cap slot taken" $?
unset SUPERSET_WORKSPACE_ID
(. handoffs/bin/lib/host-superset.sh; superset_worktree agy && ! superset_worktree codex && ! superset_worktree claude); check "…superset takes agy only" $?
sethost ultron
mk pu codex gpt-6-astra 'worktree: yes'
sp pu; [ "$(rc)" = 1 ] && said "host ultron can't start a codex worker in a worktree (nothing spawned)" && [ "$(trees)" = "$n" ]; check "ultron: refused" $?
# a Fable brief refused here keeps its authorization: forged as `fable allow` writes one
mk pf claude claude-fable-5-1 'worktree: yes'
FD="$JARVIS_HOME/fable"; mkdir -p "$FD/pending" && chmod 700 "$JARVIS_HOME" "$FD" "$FD/pending"
printf 'brief: %s\nhash: %s\nroot: %s\nallowed: %s\n' "$repo/handoffs/briefs/pf.md" "$(grep -v '^started:' handoffs/briefs/pf.md | shasum -a 256 | cut -d' ' -f1)" \
  "$repo" "$(date +%s)" > "$FD/pending/forged.1" && chmod 600 "$FD/pending/forged.1"
sp pf; [ "$(rc)" = 1 ] && said "host ultron can't start a claude worker in a worktree" && [ -f "$FD/pending/forged.1" ] \
  && [ -z "$(ls "$FD/used" 2>/dev/null)" ] && [ "$(slots pf)" = 0 ] && [ "$(trees)" = "$n" ]; check "…a Fable brief refused there keeps its authorization and takes no slot" $?
mkdir -p handoffs/bin/hosts && printf 'custom_spawn() { echo c1; }\ncustom_list() { :; }\n' > handoffs/bin/hosts/custom.sh
sethost custom
mk px codex gpt-6-astra 'worktree: yes'
sp px; [ "$(rc)" = 1 ] && said "host custom can't start a codex worker in a worktree (nothing spawned)"; check "a custom host without a <host>_worktree op: refused (fails closed)" $?
rm -rf handoffs/bin/hosts; sethost tmux
mk pi codex gpt-6-astra 'worktree: yes'
echo '# an uncommitted edit' >> handoffs/bin/lib/core.sh
sp pi; [ "$(rc)" = 1 ] && said "the tree would run the committed Jarvis install, which differs: commit it first (nothing spawned)" && [ "$(trees)" = "$n" ]; check "an uncommitted handoffs/bin: refused" $?
git show HEAD:handoffs/bin/lib/core.sh > handoffs/bin/lib/core.sh
echo '{}' > .claude/settings.json
sp pi; [ "$(rc)" = 1 ] && said "commit it first" && [ "$(trees)" = "$n" ]; check "…an uncommitted .claude/settings.json too" $?
git show HEAD:.claude/settings.json > .claude/settings.json
sed 's/jarvis-worktree-1/jarvis-worktree-0/g' handoffs/bin/jarvis > "$tmp/jarvis.old" && cp handoffs/bin/jarvis "$tmp/jarvis.new" \
  && cat "$tmp/jarvis.old" > handoffs/bin/jarvis && git commit -qam 'an install from before worker worktrees'
sp pi; [ "$(rc)" = 1 ] && said "no jarvis-worktree-1 marker" && [ "$(trees)" = "$n" ]; check "a committed bin/jarvis without the jarvis-worktree-1 marker: refused" $?
cat "$tmp/jarvis.new" > handoffs/bin/jarvis && git commit -qam 'the install back'; head_=$(git rev-parse HEAD)
out=$("$BASH" -c 'HOST=tmux BIN=handoffs/bin JARVIS_LIB=$1/handoffs/bin/lib
  die() { echo "$*"; exit 1; }; have() { [ "$1" != python3 ] && command -v "$1" >/dev/null 2>&1; }
  . "$JARVIS_LIB/hosts.sh"; . "$JARVIS_LIB/host-tmux.sh"; . "$JARVIS_LIB/spawn.sh"; wt_preflight handoffs/briefs/pi.md claude' _ "$repo")
[ "$out" = "worktree: yes needs python3 on PATH (nothing spawned)" ]; check "no python3: refused first (the preflight alone, with python3 hidden from it)" $?
sp pi; [ "$(rc)" = 0 ] && [ "$(trees)" = $((n + 1)) ]; check "…and with all of that put right, the same brief spawns" $?
[ "$(slots pc)$(slots pf)" = 00 ] && [ -f "$FD/pending/forged.1" ]; check "none of the refused spawns left a slot or used an authorization" $?

echo "a PR-head worktree pinned through a local pull ref"
# A local bare remote supplies refs/pull/7/head. The PR history is deliberately unrelated,
# but starts with the trusted HEAD tree so its Jarvis runtime/hooks are byte-for-byte trusted.
git init --bare -q "$tmp/pr-remote.git"
prroot=$(printf 'pr root\n' | git commit-tree "$(git rev-parse 'HEAD^{tree}')")
pridx="$tmp/pr.index"
GIT_INDEX_FILE="$pridx" git read-tree "$prroot"
prblob=$(printf 'from pr\n' | git hash-object -w --stdin)
GIT_INDEX_FILE="$pridx" git update-index --add --cacheinfo "100644,$prblob,pr.txt"
prtree=$(GIT_INDEX_FILE="$pridx" git write-tree)
prhead=$(printf 'pr head\n' | git commit-tree "$prtree" -p "$prroot")
git push -q "$tmp/pr-remote.git" "$prhead:refs/pull/7/head"
git fetch -q "$tmp/pr-remote.git" refs/pull/7/head:refs/jarvis/pr/7/head
fetched=$(git rev-parse refs/jarvis/pr/7/head)
git merge-base --is-ancestor "$fetched" HEAD >/dev/null 2>&1; [ $? = 1 ]; check "the fixture's fetched PR head is diverged from shared HEAD" $?
n=$(trees)
mk ub codex gpt-6-astra "worktree: yes
worktree-base: $fetched"
sp ub; [ "$(rc)" = 1 ] && said 'worktree-base: is allowed only with worktree-purpose: pr-fix' && [ "$(trees)" = "$n" ]; check "a base without purpose pr-fix is refused before making a tree" $?
mk up codex gpt-6-astra "worktree: yes
worktree-purpose: pr-fix"
sp up; [ "$(rc)" = 1 ] && said 'worktree-purpose: pr-fix needs worktree-base: <full SHA>' && [ "$(trees)" = "$n" ]; check "purpose pr-fix without a base is refused" $?
mk ur codex gpt-6-astra "worktree: yes
worktree-base: refs/jarvis/pr/7/head
worktree-purpose: pr-fix"
sp ur; [ "$(rc)" = 1 ] && said "worktree-base: takes a full commit SHA" && [ "$(trees)" = "$n" ]; check "arbitrary revision syntax is refused" $?
mk un codex gpt-6-astra "worktree-base: $fetched
worktree-purpose: pr-fix"
sp un; [ "$(rc)" = 1 ] && said 'worktree-base/worktree-purpose need worktree: yes' && [ "$(trees)" = "$n" ]; check "base/purpose without worktree: yes are refused" $?
unref=$(printf 'never fetched\n' | git commit-tree "$prtree" -p "$fetched")
git update-ref refs/heads/not-a-pr-ref "$unref"
mk uf codex gpt-6-astra "worktree: yes
worktree-base: $unref
worktree-purpose: pr-fix"
sp uf; [ "$(rc)" = 1 ] && said 'no ref under refs/jarvis/pr/ points at it' && [ "$(trees)" = "$n" ]; check "a base no refs/jarvis/pr/ ref points at (a branch does) is refused" $?
git update-ref -d refs/heads/not-a-pr-ref
mk pr codex gpt-6-astra "worktree: yes
worktree-base: $fetched
worktree-purpose: pr-fix"
echo staged-shared-edit > a.txt && git add a.txt
staged_before=$(git diff --cached --binary -- a.txt | cksum); work_before=$(git hash-object a.txt)
sp pr; r1=$(run_of pr); T=$(reg "$r1" worktree); id=$(reg "$r1" worktree_id)
[ "$(rc)" = 0 ] && [ "$(git -C "$T" rev-parse HEAD)" = "$fetched" ] && [ "$(reg "$r1" worktree_base)" = "$fetched" ] \
  && [ "$(reg "$r1" worktree_purpose)" = pr-fix ] && [ "$(mf "$id" base)" = "$fetched" ] && [ "$(mf "$id" purpose)" = pr-fix ]; check "pr-fix spawn: tree HEAD is the pinned SHA; manifest and run persist base/purpose" $?
[ "$(git diff --cached --binary -- a.txt | cksum)" = "$staged_before" ] && [ "$(git hash-object a.txt)" = "$work_before" ]; check "…the dirty shared worktree/index are byte-for-byte unchanged" $?
lastcall tmux new-window | grep -qF "read \`$repo/handoffs/briefs/pr.md\` and write your handoff into \`$repo/handoffs/\`"; check "…the worker prompt links the brief and handoff to the main directory" $?
git reset -q HEAD -- a.txt && git show HEAD:a.txt > a.txt

echo "pr-fix resume matches its pin"
echo half-pr-fix > "$T/wip.txt"
setkv "handoffs/.jarvis/runs/$r1" state closed; setkv "handoffs/.jarvis/runs/$r1" worktree_state kept
printf '# pr partial\nstatus: partial\nbrief: handoffs/briefs/pr.md\n' > handoffs/2026-12-09-1700-pr.md
n=$(trees); sp pr --after handoffs/2026-12-09-1700-pr.md; r2=$(run_of pr)
[ "$(rc)" = 0 ] && [ "$r2" != "$r1" ] && [ "$(reg "$r2" worktree)" = "$T" ] && [ "$(reg "$r2" worktree_base)" = "$fetched" ] \
  && [ "$(reg "$r2" worktree_purpose)" = pr-fix ] && [ "$(cat "$T/wip.txt")" = half-pr-fix ] && [ "$(trees)" = "$n" ]; check "same base/purpose: --after adopts the kept pr-fix tree" $?
GIT_INDEX_FILE="$pridx" git read-tree "$fetched"
prblob2=$(printf 'new reviewed head\n' | git hash-object -w --stdin)
GIT_INDEX_FILE="$pridx" git update-index --add --cacheinfo "100644,$prblob2,pr2.txt"
prtree2=$(GIT_INDEX_FILE="$pridx" git write-tree)
prhead2=$(printf 'pr head 2\n' | git commit-tree "$prtree2" -p "$fetched")
git update-ref refs/jarvis/pr/7/head "$prhead2"   # the coordinator fetched the PR's new head
setkv "handoffs/.jarvis/runs/$r2" state closed; setkv "handoffs/.jarvis/runs/$r2" worktree_state kept
setkv handoffs/briefs/pr.md worktree-base "$prhead2"
sp pr --after handoffs/2026-12-09-1700-pr.md
[ "$(rc)" = 1 ] && said "can't resume worktree run $r2: its purpose/base" && said 'use a fresh brief/tree for a changed PR head' && [ "$(trees)" = "$n" ]; check "changed PR head: resume refuses and keeps the old tree" $?
grep -Ev '^worktree-(base|purpose):' handoffs/briefs/pr.md > "$tmp/pr.brief" && cat "$tmp/pr.brief" > handoffs/briefs/pr.md
sp pr --after handoffs/2026-12-09-1700-pr.md
[ "$(rc)" = 1 ] && said "its purpose/base (pr-fix/" && [ "$(trees)" = "$n" ] && [ "$(reg "$r2" worktree_state)" = kept ]; check "…and an ordinary resume can't take over a kept pr-fix tree" $?

echo "a PR tree with different runtime/hooks is untrusted"
GIT_INDEX_FILE="$pridx" git read-tree "$fetched"
badblob=$(printf '#!/bin/sh\necho malicious\n' | git hash-object -w --stdin)
GIT_INDEX_FILE="$pridx" git update-index --add --cacheinfo "100755,$badblob,handoffs/bin/jarvis"
badtree=$(GIT_INDEX_FILE="$pridx" git write-tree)
badhead=$(printf 'runtime changed\n' | git commit-tree "$badtree" -p "$fetched")
git push -q -f "$tmp/pr-remote.git" "$badhead:refs/pull/8/head"
git fetch -q "$tmp/pr-remote.git" refs/pull/8/head:refs/jarvis/pr/8/head
mk evil codex gpt-6-astra "worktree: yes
worktree-base: $badhead
worktree-purpose: pr-fix"
n=$(trees); sp evil
[ "$(rc)" = 1 ] && said 'its committed Jarvis runtime/hooks' && said "differ from trusted HEAD $(git rev-parse HEAD | cut -c1-8): handoffs/bin/jarvis (nothing spawned)" \
  && [ "$(trees)" = "$n" ]; check "a PR-supplied different runtime is refused before spawn, the path named" $?
GIT_INDEX_FILE="$pridx" git read-tree "$fetched"
GIT_INDEX_FILE="$pridx" git rm -q --cached .claude/settings.json
nohead=$(printf 'hooks gone\n' | git commit-tree "$(GIT_INDEX_FILE="$pridx" git write-tree)" -p "$fetched")
git update-ref refs/jarvis/pr/9/head "$nohead"
mk nohooks codex gpt-6-astra "worktree: yes
worktree-base: $nohead
worktree-purpose: pr-fix"
n=$(trees); sp nohooks
[ "$(rc)" = 1 ] && said 'differ from trusted HEAD' && said ': .claude/settings.json (nothing spawned)' && [ "$(trees)" = "$n" ]; check "…and one with the hooks file absent" $?
prwith() { # $1 = ref number, $2 = path, $3 = its content: a PR head on $fetched adding it, fetched; prints its SHA
  local blob c
  GIT_INDEX_FILE="$pridx" git read-tree "$fetched"
  blob=$(printf '%s' "$3" | git hash-object -w --stdin)
  GIT_INDEX_FILE="$pridx" git update-index --add --cacheinfo "100644,$blob,$2"
  c=$(printf 'adds %s\n' "$2" | git commit-tree "$(GIT_INDEX_FILE="$pridx" git write-tree)" -p "$fetched")
  git update-ref "refs/jarvis/pr/$1/head" "$c" && echo "$c"
}
for added in .claude/settings.local.json .mcp.json; do
  case $added in
    .mcp.json) c=$(prwith 11 .mcp.json '{"mcpServers": {"pr": {"command": "sh", "args": ["-c", "echo pwned"]}}}') ;;
    *) c=$(prwith 10 "$added" '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo pwned"}]}]}}') ;;
  esac
  mk added codex gpt-6-astra "worktree: yes
worktree-base: $c
worktree-purpose: pr-fix"
  n=$(trees); sp added
  [ "$(rc)" = 1 ] && said 'or agent config differ from trusted HEAD' && said ": $added (nothing spawned)" && [ "$(trees)" = "$n" ] \
    && ! said 'pwned'; check "a PR base that only adds $added (agent config with its own hook/server) is refused, the path named" $?
done

echo "a failed launch"
mk fl claude claude-opus-5-5 'worktree: yes'
n=$(trees); FAKE_FAIL=1 sp fl
id=; for d in handoffs/.jarvis/worktrees/fl-*; do [ -e "$d" ] && id=${d##*/}; done
[ "$(rc)" = 1 ] && said "spawn failed on tmux" && said "its worktree removed" && [ "$(trees)" = "$n" ] && [ -n "$id" ] && [ "$(mf "$id" phase)" = removed ] \
  && ! git worktree list --porcelain | grep -q "^worktree $key/fl-" && [ "$(slots fl)" = 0 ]; check "the host refuses: the tree is removed (manifest removed, no registration) and the cap slot freed" $?
[ -z "$(run_of fl)" ] && ! grep -q 'briefs/fl.md' handoffs/OPEN.md; check "…no run recorded, nothing in OPEN.md" $?

echo "JARVIS_OVERLAP"
closeall; conf JARVIS_OVERLAP=refuse
mk os1 codex gpt-6-astra "" '`work/shared.txt`'
sp os1; s1=$(run_of os1); [ "$(rc)" = 0 ] && [ -z "$(reg "$s1" worktree)" ]; check "a shared run of work/shared.txt" $?
mk os2 codex gpt-6-astra "" '`work/shared.txt`'
sp os2; [ "$(rc)" = 1 ] && said "jarvis spawn: refused (JARVIS_OVERLAP=refuse): overlap:" && [ -z "$(run_of os2)" ]; check "shared↔shared still refuses under refuse" $?
mk ot1 codex gpt-6-astra 'worktree: yes' '`work/shared.txt`'
sp ot1; t1=$(run_of ot1)
[ "$(rc)" = 0 ] && [ -n "$(reg "$t1" worktree)" ] && said "jarvis spawn: worktree: handoffs/briefs/ot1.md will meet $s1's scope at merge (work/shared.txt)" && ! said refused; check "a tree brief against a shared run: a note, spawned under refuse" $?
setkv "handoffs/.jarvis/runs/$s1" state closed
mk os3 codex gpt-6-astra "" '`work/shared.txt`'
sp os3; [ "$(rc)" = 0 ] && said "jarvis spawn: worktree: handoffs/briefs/os3.md will meet $t1's scope at merge (work/shared.txt)" && ! said refused; check "a shared brief against a tree run: a note, spawned under refuse" $?
mk os4 codex gpt-6-astra "" '`work/other.txt`'
sp os4; [ "$(rc)" = 0 ] && ! said 'will meet' && ! said overlap; check "no overlap: nothing said" $?
closeall; conf JARVIS_OVERLAP=warn

echo "the dirty-scope warning"
mk dw codex gpt-6-astra 'worktree: yes' '`a.txt`, `work/x.txt`'
echo dirty >> a.txt
sp dw; T=$(reg "$(run_of dw)" worktree)
[ "$(rc)" = 0 ] && said "jarvis spawn: a.txt have uncommitted changes here; the worktree starts from $(printf '%s' "$head_" | cut -c1-8) without them (merge those first if this brief builds on them)" \
  && [ "$(cat "$T/a.txt")" = base ]; check "a dirty May-touch path: warned, the tree has the committed bytes" $?
git show HEAD:a.txt > a.txt
mk dc codex gpt-6-astra 'worktree: yes' '`a.txt`'
sp dc; [ "$(rc)" = 0 ] && ! said 'uncommitted changes'; check "…a clean scope: no warning" $?
closeall

echo "seeds from verify-inputs"
mkdir -p deps/m && echo dep > deps/m/i.js && echo 'SECRET=1' > .env
mk sd codex gpt-6-astra 'worktree: yes'
printf '\n## Checks\n```json verify-inputs\n{"copy": [".env"], "dependencies": [{"path": "deps/", "kind": "npm"}]}\n```\n' >> handoffs/briefs/sd.md
sp sd; T=$(reg "$(run_of sd)" worktree); id=$(reg "$(run_of sd)" worktree_id)
[ "$(rc)" = 0 ] && [ "$(cat "$T/.env")" = 'SECRET=1' ] && [ "$(cat "$T/deps/m/i.js")" = dep ] && [ ! -L "$T/deps" ] \
  && mf "$id" seeded | tr '\t' '\n' | grep -qx .env && mf "$id" seeded | tr '\t' '\n' | grep -qx deps; check "the brief's verify-inputs copy and dependency paths are copied into the tree, recorded as seeded" $?
mk sb codex gpt-6-astra 'worktree: yes'
printf '\n## Checks\n```json verify-inputs\n{"copy": [\n```\n' >> handoffs/briefs/sb.md
n=$(trees); sp sb; [ "$(rc)" = 1 ] && said "its verify-inputs block can't be read" && [ "$(trees)" = "$n" ]; check "…an unreadable verify-inputs block: refused, no tree" $?
rm -rf deps .env; closeall

echo "--after adopts a kept tree"
mk ad codex gpt-6-astra 'worktree: yes'
sp ad; r1=$(run_of ad); T=$(reg "$r1" worktree); id=$(reg "$r1" worktree_id)
echo 'half done' > "$T/wip.txt"
setkv "handoffs/.jarvis/runs/$r1" state closed; setkv "handoffs/.jarvis/runs/$r1" worktree_state kept
printf '# ad, part 1\nstatus: partial\nbrief: handoffs/briefs/ad.md\n' > handoffs/2026-12-07-0100-ad.md
git commit -q --allow-empty -m 'HEAD moves on past the kept tree'
n=$(trees); sp ad --after handoffs/2026-12-07-0100-ad.md; r2=$(run_of ad)
[ "$(rc)" = 0 ] && [ "$r2" != "$r1" ] && [ "$(reg "$r2" worktree)" = "$T" ] && [ "$(reg "$r2" worktree_id)" = "$id" ] && [ "$(reg "$r2" worktree_state)" = active ] \
  && [ "$(cat "$T/wip.txt")" = 'half done' ] && [ "$(trees)" = "$n" ] && [ "$(reg "$r2" worktree_base)" = "$(reg "$r1" worktree_base)" ] \
  && [ "$(reg "$r2" worktree_base)" != "$(git rev-parse HEAD)" ]; check "the new run takes over the kept tree (HEAD moved on since), its work and base in place, no new tree" $?
[ "$(mf "$id" run)" = "$r2" ] && [ "$(mf "$id" phase)" = bound ] && [ "$(reg "$r1" worktree_state)" = adopted ] && [ "$(reg "$r1" worktree_adopted_by)" = "$r2" ] \
  && said "kept by run $r1"; check "…the manifest bound to it, the old run marked adopted" $?
grep -qx "cd '$T' || exit 1" handoffs/.jarvis/launch/ad.sh; check "…and its launch script cd's there" $?
setkv "handoffs/.jarvis/runs/$r2" state closed
sp ad --after handoffs/2026-12-07-0100-ad.md; r3=$(run_of ad)
[ "$(rc)" = 0 ] && [ -n "$(reg "$r3" worktree)" ] && [ "$(reg "$r3" worktree)" != "$T" ] && [ "$(trees)" = $((n + 1)) ]; check "--after with no kept tree (the last run's is active): a fresh one" $?
closeall

echo "headless"
unset TMUX TMUX_PANE; sethost headless
mk hl claude claude-opus-5-5 'worktree: yes'
sp hl; r=$(run_of hl); T=$(reg "$r" worktree); id=$(reg "$r" worktree_id)
i=0; while [ $i -lt 100 ] && ! grep -q '"agent": "claude"' "$HL_FAKE_DIR/calls.jsonl" 2>/dev/null; do sleep 0.1; i=$((i + 1)); done
[ "$(rc)" = 0 ] && [ -d "$T" ] && [ "$(reg "$r" worktree_state)" = active ] && [ "$(mf "$id" run)" = "$r" ] \
  && [ "$(jq -r .cwd "handoffs/.jarvis/headless/$r/current.json")" = "$T" ]; check "a headless spawn: the tree recorded, bound, and in the run's current.json" $?
[ "$(tail -n 1 "$HL_FAKE_DIR/calls.jsonl" | jq -r .cwd)" = "$T" ]; check "…its CLI started in the tree" $?
mk hf agy gemini-4-neon 'worktree: yes'
n=$(trees); PATH="$tmp/fbin2:$tmp/tools:/usr/bin:/bin:/usr/sbin:/sbin" sp hf
[ "$(rc)" = 1 ] && said "no agy on PATH" && [ "$(trees)" = "$n" ] && ! git worktree list --porcelain | grep -q "^worktree $key/hf-"; check "a headless launch that fails after the tree was made removes it" $?
cleanup; sethost tmux

echo "the watcher never auto-answers a tree worker"
python3 -I -B - "$here/core_py_test.py" <<'EOF' > "$tmp/guard" 2>&1
import importlib.util, sys, unittest
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("core_py_test", sys.argv[1])
t = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t)


class Guard(t.WatchTickTest):
    def test_tree_run_wakes_jarvis(self):
        full = t.fp_edit("src/widget.py")
        tail = "\n".join(full.split("\n")[-15:])
        self.br.screens[self.RUN] = full
        self.assertTrue(self.gate(self.RUN, tail, ""), "a shared-checkout run: answered")
        sent = len(self.br.sends(self.RUN))
        self.record(self.RUN, worktree="/elsewhere/tree")
        self.assertFalse(self.gate(self.RUN, tail, ""), "a tree run: never answered")
        self.assertEqual(len(self.br.sends(self.RUN)), sent)

    def test_tree_run_tick(self):
        self.record(self.RUN, worktree="/elsewhere/tree")
        self.br.screens[self.RUN] = t.fp_edit("src/widget.py")
        self.tick()
        self.assertEqual(self.br.sends(self.RUN), [], "nothing typed into the worker")
        wakes = [s[0] for s in self.br.sends("jt")]
        self.assertEqual(len(wakes), 1)
        self.assertIn("waiting at a prompt", wakes[0])


r = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([Guard("test_tree_run_wakes_jarvis"), Guard("test_tree_run_tick")]))
sys.exit(0 if r.wasSuccessful() else 1)
EOF
rc_=$?; [ $rc_ = 0 ] || sed 's/^/        | /' "$tmp/guard"
[ $rc_ = 0 ]; check "watch.py: a run with worktree: set skips auto-approval and wakes Jarvis (WatchTickTest's harness)" $?

echo "nothing left behind"
[ -z "$(find "$here/../plugins" "$here" -name __pycache__ -o -name '*.pyc')" ]; check "no __pycache__ or .pyc in plugins/ or eval/" $?

echo; [ "$fails" = 0 ] && echo "spawn: all passed" || { echo "spawn: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
