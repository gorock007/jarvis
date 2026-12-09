#!/usr/bin/env bash
# Worker worktrees, the core (eval/worktreetest.sh runs it): jarvis-worktree.py's create,
# bind, describe, archive and remove and its distrust rules; lib/worktree.sh's wt_ctx
# sending a tree's hooks, lock and leftovers --mine to the main checkout and refusing
# Jarvis's commands there; claude_here, live_sids, brief_of_session and the budget's
# transcripts finding a worker in its tree; doctor's classes. A throwaway repo with the
# template's handoffs/, a throwaway HOME, JARVIS_HOME and CLAUDE_CONFIG_DIR, trees under
# the test's own folder. The processes it starts are sleeps it stops by PID.
#
#   bash eval/worktree/core.sh
# `[ … ]; check "…" $?` reads the test's own status.
# shellcheck disable=SC2319,SC2010
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it.
{
here=$(cd "$(dirname "$0")/.." && pwd)
tpl="$here/../plugins/jarvis/skills/setup/templates"
tmp=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/jarvis-worktreetest.XXXXXX")" && pwd -P)
procs="$tmp/procs"
trap 'for p in $(cat "$procs" 2>/dev/null); do kill "$p" 2>/dev/null; done; rm -rf "$tmp"' EXIT
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }
for c in jq python3 perl; do
  command -v $c >/dev/null 2>&1 || { echo "core: skipped ($c not installed)"; echo "core: all passed"; exit 0; }
done

export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" CLAUDE_CONFIG_DIR="$tmp/home/.claude" JARVIS_WORKTREE_DIR="$tmp/wt"
export GIT_AUTHOR_NAME=worktreetest GIT_AUTHOR_EMAIL=worktreetest@example.invalid GIT_COMMITTER_NAME=worktreetest GIT_COMMITTER_EMAIL=worktreetest@example.invalid
export JARVIS_HOST=headless JARVIS_MODELS_REFRESH_H=0 JARVIS_LOCK_DIR="$tmp/locks"
unset TYPESAFE_API_KEY TMUX TMUX_PANE ULTRON_SESSION_ID REX_BLOCK SUPERSET_WORKSPACE_ID SUPERSET_TERMINAL_ID CLAUDECODE \
  CLAUDE_CODE_SESSION_ID CLAUDE_PROJECT_DIR JARVIS_ROLE JARVIS_BRIEF JARVIS_RUN JARVIS_VERIFY_CONTEXT
mkdir -p "$CLAUDE_CONFIG_DIR/sessions" "$JARVIS_HOME"
bg() { "$@" >/dev/null 2>&1 & echo $! >> "$procs"; echo $!; } # a background process, stopped by PID at exit
stop() { kill "$1" 2>/dev/null; wait "$1" 2>/dev/null; }

repo="$tmp/repo"
mkdir -p "$repo" && cd "$repo" || exit 1
git init -q && cp -R "$tpl/handoffs" . && find handoffs -name __pycache__ -prune -exec rm -rf {} + \
  && sed -e 's/{{MAX_CLAUDE}}/50/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf \
  && printf 'handoffs/.jarvis/\n.claude/settings.local.json\nCLAUDE.local.md\n' > .gitignore \
  && printf '# x\nworker: claude\nmodel: claude-opus-5-5\n\n## Goal\nx\n' > handoffs/briefs/x.md \
  && echo base > a.txt && git add -A && git commit -qm init || { echo "core: setup failed"; exit 1; }
mkdir -p .claude && echo '{"local": 1}' > .claude/settings.local.json && echo 'local notes' > CLAUDE.local.md
echo 'not seeded' > untracked.txt
W="python3 -I -B $repo/handoffs/bin/jarvis-worktree.py"
J="$repo/handoffs/bin/jarvis"
jv() { python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get(sys.argv[1], ""))' "$1"; } # a JSON field
mf() { sed -n "s/^$2: //p" "$repo/handoffs/.jarvis/worktrees/$1/owner" | head -n 1; } # $1 id, $2 manifest key
setkv() { awk -v k="$2" -v v="$3" 'index($0, k ": ") == 1 {print k ": " v; d = 1; next} {print} END {if (!d) print k ": " v}' "$1" > "$1.n" && mv "$1.n" "$1"; }
mkrun() { mkdir -p handoffs/.jarvis/runs && printf 'run: %s\nbrief: handoffs/briefs/x.md\nagent: claude\nstate: %s\nspawned: %s\nworktree: %s\nworktree_state: %s\n' \
  "$1" "$2" "$(( $(date +%s) - 60 ))" "$3" "${4:-active}" > "handoffs/.jarvis/runs/$1"; }
key="$tmp/wt/repo-$(printf '%s' "$repo" | cksum | cut -d' ' -f1)"

echo "create, bind, describe, archive, remove"
out=$($W create --root "$repo" --brief handoffs/briefs/x.md); rc=$?
id=$(printf '%s' "$out" | jv id); T=$(printf '%s' "$out" | jv tree)
[ $rc = 0 ] && [ "$T" = "$key/$id" ] && [ -d "$T" ] && [ "$(git -C "$T" rev-parse HEAD)" = "$(git rev-parse HEAD)" ]; check "create: a detached tree of HEAD under \$JARVIS_WORKTREE_DIR/<repo>-<cksum>/<id>" $?
case "$id" in x-[0-9]*T[0-9]*-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) true ;; *) false ;; esac; check "…its id is <brief slug>-<UTC time>-<6 hex>" $?
o="handoffs/.jarvis/worktrees/$id/owner"
[ "$(mf "$id" schema)" = jarvis-worktree-1 ] && [ "$(mf "$id" phase)" = ready ] && [ "$(mf "$id" run)" = - ] && [ "$(mf "$id" root)" = "$repo" ] \
  && [ "$(mf "$id" common)" = "$repo/.git" ] && [ "$(mf "$id" brief)" = handoffs/briefs/x.md ] && [ -n "$(mf "$id" spawner_start)" ] \
  && ls -l "$o" | grep -q '^-rw-------' && ls -ld "handoffs/.jarvis/worktrees/$id" | grep -q '^drwx------'; check "…its manifest: 0600 in a 0700 folder, phase ready, run -, root, common, brief, spawner" $?
[ "$(cat "$T/.claude/settings.local.json")" = '{"local": 1}' ] && [ ! -L "$T/.claude/settings.local.json" ] && [ "$(cat "$T/CLAUDE.local.md")" = 'local notes' ] \
  && [ ! -e "$T/untracked.txt" ] && [ "$(mf "$id" seeded)" = "$(printf '.claude/settings.local.json\tCLAUDE.local.md')" ]; check "….claude/settings.local.json and CLAUDE.local.md copied in (no symlink), recorded as seeded; other untracked files not" $?
git worktree list --porcelain | awk -v t="$T" '$0 == "worktree " t {on = 1; next} /^worktree / {on = 0} on && /^locked/ {f = 1} END {exit !f}'; check "…and locked against a stray prune" $?
git worktree remove --force "$T" >/dev/null 2>&1; [ -d "$T" ]; check "…so a single-force git worktree remove leaves it" $?
out=$($W bind --root "$repo" --id "$id" --run term-1); [ "$(printf '%s' "$out" | jv ok)" = True ] && [ "$(mf "$id" run)" = term-1 ] && [ "$(mf "$id" phase)" = bound ]; check "bind: run and phase bound on the manifest" $?
$W bind --root "$repo" --id "$id" --run '../x' >/dev/null; [ $? = 2 ]; check "…a run id that can't be a record is refused (exit 2)" $?
echo changed >> "$T/a.txt"; echo new > "$T/new.txt"; echo seeded-edit >> "$T/CLAUDE.local.md"
out=$($W describe --root "$repo" --id "$id"); [ "$(printf '%s' "$out" | jv changed)" = 2 ] && [ "$(printf '%s' "$out" | jv exists)" = True ]; check "describe: 2 changed files, seeded ones not counted" $?
idx_before=$(cksum < "$repo/.git/worktrees/$(basename "$(mf "$id" admin)")/index")
out=$($W archive --root "$repo" --id "$id"); p=$(printf '%s' "$out" | jv patch)
[ "$p" = "$repo/handoffs/.jarvis/worktrees/$id/unmerged.patch" ] && grep -q '^+changed' "$p" && grep -q '^+new' "$p" && ! grep -q 'CLAUDE.local.md' "$p" \
  && [ "$(cksum < "$repo/.git/worktrees/$(basename "$(mf "$id" admin)")/index")" = "$idx_before" ] && [ -n "$(git -C "$T" status --porcelain -- new.txt | grep '^??')" ]; check "archive: tracked and untracked changes in unmerged.patch, seeded left out, the tree's own index untouched" $?
git -C "$tmp" init -q scratch-apply && git -C "$tmp/scratch-apply" apply --check "$p" 2>/dev/null || { cp a.txt "$tmp/scratch-apply/" && git -C "$tmp/scratch-apply" apply --check "$p"; }; check "…a patch git apply takes" $?
admin=$(mf "$id" admin)
out=$($W remove --root "$repo" --id "$id" --archived); rc=$?
[ $rc = 0 ] && [ ! -e "$T" ] && [ ! -d "$admin" ] && ! git worktree list --porcelain | grep -qxF "worktree $T" && [ "$(mf "$id" phase)" = removed ] && [ -f "$p" ] && [ ! -d "$key" ]; check "remove: the locked tree removed (double force), its admin entry and the empty key folder gone, the manifest marked removed, the patch kept" $?
grep -q "worktree-remove run=term-1 brief=handoffs/briefs/x.md tree=$T result=ok" handoffs/.jarvis/audit.log; check "…audited" $?
out=$($W remove --root "$repo" --id "$id"); [ "$(printf '%s' "$out" | jv already)" = True ]; check "…a second remove is a no-op" $?
out=$($W stage --root "$repo"); rc=$?; [ $rc = 2 ] && [ "$(printf '%s' "$out" | jv error)" = "stage needs --id" ] && $W apply --root "$repo" >/dev/null; [ $? = 2 ]; check "stage and apply: exit 2 without --id (eval/worktree/merge.sh tests them)" $?
echo "pr-fix helper validation and direct-write refusals"
base=$(git rev-parse HEAD)
out=$($W create --root "$repo" --brief handoffs/briefs/x.md --base "$base"); rc=$?
[ $rc = 2 ] && [ "$(printf '%s' "$out" | jv error)" = "create --base is allowed only with --purpose=pr-fix" ]; check "create: a base without purpose pr-fix is refused" $?
out=$($W create --root "$repo" --brief handoffs/briefs/x.md --base HEAD --purpose pr-fix); rc=$?
[ $rc = 2 ] && printf '%s' "$out" | jv error | grep -q 'give a full commit SHA'; check "…arbitrary revision syntax is refused" $?
out=$($W create --root "$repo" --brief handoffs/briefs/x.md --purpose pr-fix); rc=$?
[ $rc = 2 ] && printf '%s' "$out" | jv error | grep -q 'needs --base FULL_SHA'; check "…purpose pr-fix without a base is refused" $?
out=$($W create --root "$repo" --brief handoffs/briefs/x.md --base "$base" --purpose pr-fix --spawner 999999)
pid=$(printf '%s' "$out" | jv id); PT=$(printf '%s' "$out" | jv tree)
[ "$(git -C "$PT" rev-parse HEAD)" = "$base" ] && [ "$(mf "$pid" base)" = "$base" ] && [ "$(mf "$pid" purpose)" = pr-fix ]; check "…a full base and purpose create the pinned tree and persist both" $?
out=$($W adopt --root "$repo" --id "$pid" --base "$base" --purpose pr-fix --spawner 999998); rc=$?
[ $rc = 0 ] && [ "$(printf '%s' "$out" | jv purpose)" = pr-fix ]; check "adopt: matching base and purpose accepted" $?
out=$($W adopt --root "$repo" --id "$pid" --base 0000000000000000000000000000000000000000 --purpose pr-fix); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | jv error | grep -q 'use a fresh brief/tree for a changed PR head'; check "…a changed base refused" $?
echo pr-fix-edit >> "$PT/a.txt"; dfail=0
for op in stage apply; do
  if [ "$op" = stage ]; then out=$($W stage --root "$repo" --id "$pid" --path a.txt); else out=$($W apply --root "$repo" --id "$pid" --head "$base"); fi
  rc=$?
  if ! { [ $rc = 1 ] && printf '%s' "$out" | jv error | grep -q 'review the handoff/tree diff against its pinned base' \
    && printf '%s' "$out" | jv error | grep -q 'separate lead-owned checkout of the verified PR branch'; }; then
    dfail=1
  fi
done
[ $dfail = 0 ]; check "direct stage and apply: pr-fix refused with actionable message" $?
out=$($W archive --root "$repo" --id "$pid"); pp=$(printf '%s' "$out" | jv patch)
grep -q '^+pr-fix-edit' "$pp" && $W remove --root "$repo" --id "$pid" --archived --skip-cwd-check >/dev/null && [ -f "$pp" ]; check "archive/remove: the pr-fix patch is retained" $?
out=$($W create --root "$repo" --brief handoffs/briefs/x.md --seed missing.txt); [ $? = 1 ] && [ -z "$(ls "$key" 2>/dev/null)" ] \
  && [ -z "$(git worktree list --porcelain | grep "^worktree $key")" ]; check "a failed create (a seed that isn't there) leaves no tree, no registration" $?
$W create --root "$repo" --brief handoffs/briefs/x.md --seed ../escape >/dev/null; [ $? = 2 ]; check "…a seed outside the checkout is refused" $?
mkdir -p deps/sub && echo dep > deps/sub/z.txt
out=$($W create --root "$repo" --brief handoffs/briefs/x.md --seed deps/); id=$(printf '%s' "$out" | jv id); T=$(printf '%s' "$out" | jv tree)
[ "$(cat "$T/deps/sub/z.txt" 2>/dev/null)" = dep ] && [ ! -e "$T/deps/deps" ] && [ ! -L "$T/deps" ] \
  && printf '%s\n' "$(mf "$id" seeded)" | tr '\t' '\n' | grep -qx deps; check "--seed deps/ (an untracked folder, trailing slash): copied flat, recorded as deps" $?
echo changed >> "$T/a.txt"; echo new > "$T/new2.txt"
out=$($W describe --root "$repo" --id "$id"); [ "$(printf '%s' "$out" | jv changed)" = 2 ]; check "…describe counts a.txt and new2.txt, not the seeded folder's files" $?
out=$($W archive --root "$repo" --id "$id" --exclude a.txt --out "$tmp/excl.patch"); p=$(printf '%s' "$out" | jv patch)
[ "$p" = "$tmp/excl.patch" ] && grep -q '^+new' "$p" && ! grep -q 'a\.txt' "$p" && ! grep -q '^deleted file' "$p" && ! grep -q 'deps/' "$p" \
  && grep -qx changed "$T/a.txt"; check "archive --exclude a.txt (a changed tracked file): left out of the patch, not a deletion there; the seeded folder left out too" $?
$W remove --root "$repo" --id "$id" --archived --skip-cwd-check >/dev/null && [ ! -e "$T" ]; check "…and the tree removed" $?
rm -rf deps

echo "distrust"
out=$($W create --root "$repo" --brief handoffs/briefs/x.md --seed untracked.txt); id=$(printf '%s' "$out" | jv id); T=$(printf '%s' "$out" | jv tree); admin=$(mf "$id" admin)
o="$repo/handoffs/.jarvis/worktrees/$id/owner"; cp "$o" "$tmp/owner.good"
[ "$(cat "$T/untracked.txt")" = 'not seeded' ]; check "an explicit --seed is copied in" $?
d() { $W describe --root "$repo" --id "$id" | jv error; }
setkv "$o" root /elsewhere; d | grep -q 'names another checkout'; check "a manifest naming another checkout is refused" $?
cp "$tmp/owner.good" "$o"; setkv "$o" common "$tmp/other.git"; d | grep -q 'names another git repository'; check "…one naming another common dir" $?
cp "$tmp/owner.good" "$o"; cp "$admin/gitdir" "$tmp/gitdir.good"; echo "$tmp/elsewhere/.git" > "$admin/gitdir"; d | grep -q "doesn't point back"; check "…one whose git admin entry points elsewhere" $?
cp "$tmp/gitdir.good" "$admin/gitdir"; mv "$o" "$tmp/owner.moved"; ln -s "$tmp/owner.moved" "$o"; d | grep -q "isn't a file of yours"; check "…a manifest that isn't a regular file (a symlink)" $?
$W remove --root "$repo" --id "$id" --skip-cwd-check >/dev/null; [ $? = 1 ] && [ -d "$T" ]; check "…and remove leaves an untrusted one alone" $?
rm -f "$o"; cp "$tmp/owner.good" "$o"; chmod 600 "$o"
[ -z "$(d)" ]; check "the restored manifest is trusted again (another uid's file can't be made without root: not tested)" $?

echo "wt_ctx: a worker's tree is the main checkout's"
mkrun term-1 running "$T"; $W bind --root "$repo" --id "$id" --run term-1 >/dev/null
TJ="$T/handoffs/bin/jarvis"
(cd "$T" && printf '{}' | CLAUDE_PROJECT_DIR="$T" JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/x.md JARVIS_RUN=term-1 "$TJ" hook event working)
grep -q '"kind":"working","run":"term-1"' "$repo/handoffs/.jarvis/events/x.jsonl" 2>/dev/null && [ ! -e "$T/handoffs/.jarvis/events/x.jsonl" ]; check "hook event from the tree lands in the main checkout's events/" $?
out=$(cd "$T/handoffs" && "$TJ" lock suite -- pwd -P 2>&1); [ "$out" = "$T/handoffs" ]; check "lock from the tree runs its command where it was called" $?
lp=$(cd "$T" && bg "$TJ" lock suite -- sleep 5); i=0
while [ $i -lt 50 ] && ! "$J" resources 2>/dev/null | grep -q 'sleep 5'; do sleep 0.1; i=$((i + 1)); done
"$J" lock suite --wait 0 -- true >/dev/null 2>&1; rc=$?; stop "$lp"
[ $rc = 75 ]; check "…under the main checkout's lease (a lock there waits for it)" $?
sid=00000000-0000-4000-8000-000000000001; tproj=$(printf '%s' "$T" | sed 's#[^A-Za-z0-9]#-#g')
# in a session of its own: leftovers never lists its caller's process group, which a plain & shares here
lo=$(bg python3 -c 'import os, time; os.setsid(); time.sleep(30)' "/tmp/claude-$(id -u)/$tproj/$sid/x")
out=$(cd "$T" && CLAUDE_CODE_SESSION_ID=$sid "$TJ" leftovers --mine 2>&1); echo "$out" | grep -q "pid $lo "; check "leftovers --mine runs from the tree and lists what its session started" $?
for c in merge spawn status close doctor watch log; do
  out=$(cd "$T" && "$TJ" $c handoffs/briefs/x.md 2>&1); rc=$?
  [ $rc = 1 ] && [ "$out" = "jarvis: jarvis $c runs in the main checkout $repo; this is worker worktree $id" ] || { bad "$c from the tree is refused: $out"; continue; }
done; ok "merge, spawn, status, close, doctor, watch and log from the tree are refused, naming the main checkout"
out=$(cd "$T" && "$TJ" leftovers 2>&1); [ $? = 1 ] && echo "$out" | grep -q 'leftovers --mine'; check "…and leftovers without --mine" $?

echo "no redirect elsewhere"
git worktree add -q --detach "$tmp/userwt" HEAD
(cd "$tmp/userwt" && printf '{}' | JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/x.md "$tmp/userwt/handoffs/bin/jarvis" hook event working)
[ -f "$tmp/userwt/handoffs/.jarvis/events/x.jsonl" ] && [ "$(grep -c . "$repo/handoffs/.jarvis/events/x.jsonl")" = 1 ]; check "a user's own worktree: its events stay its own" $?
out=$(cd "$tmp/userwt" && "$tmp/userwt/handoffs/bin/jarvis" status 2>&1); ! echo "$out" | grep -q 'worker worktree'; check "…and its status isn't refused" $?
vt="$repo/handoffs/.jarvis/verify/standalone-x/a1/tree"; mkdir -p "${vt%/tree}"; git worktree add -q --detach "$vt" HEAD
out=$(cd "$vt" && "$vt/handoffs/bin/jarvis" status 2>&1); ! echo "$out" | grep -q 'worker worktree'; check "a verify tree isn't taken for a worker's" $?
git worktree remove --force "$vt"; git worktree remove --force "$tmp/userwt"
setkv "$o" tree "$tmp/elsewhere"
(cd "$T" && printf '{}' | CLAUDE_PROJECT_DIR="$T" JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/x.md "$TJ" hook event stop)
! grep -q '"kind":"stop"' "$repo/handoffs/.jarvis/events/x.jsonl" && grep -q '"kind":"stop"' "$T/handoffs/.jarvis/events/x.jsonl"; check "a tree whose manifest doesn't name it isn't redirected" $?
cp "$tmp/owner.good" "$o"; setkv "$o" run term-1; setkv "$o" phase bound

echo "attribution: a worker in its tree"
sp=$(bg sleep 60); st=$(TZ=UTC LC_ALL=C ps -o lstart= -p "$sp")
printf '{"pid":%s,"sessionId":"%s","cwd":"%s","procStart":"%s","startedAt":%s000,"status":"busy"}\n' "$sp" "$sid" "$T" "$st" "$(date +%s)" > "$CLAUDE_CONFIG_DIR/sessions/1.json"
"$J" _core runs claude-here | grep -q "^$sp .* $sid busy\$"; check "claude_here sees a session whose cwd is the tree" $?
mkdir -p "$CLAUDE_CONFIG_DIR/projects/$tproj"
printf '{"type":"user","message":{"role":"user","content":"You are a Jarvis worker. Read AGENTS.md, then do the task in handoffs/briefs/x.md. Go."}}\n' > "$CLAUDE_CONFIG_DIR/projects/$tproj/$sid.jsonl"
out=$("$J" leftovers 2>&1); echo "$out" | grep -q 'handoffs/briefs/x.md' && echo "$out" | grep -q "pid $lo "; check "live_sids and brief_of_session find the tree worker's leftover from the main checkout" $?
"$J" _core runs agent-procs term-1 | grep -q "^$sp "; check "…and agent_procs its agent" $?
out=$("$J" _core budget-op line term-1 2>&1); ! echo "$out" | grep -q 'no transcript' && grep -qx "sid: $sid" handoffs/.jarvis/budget/term-1; check "the budget finds its session (find_session) and transcript (transcript_files) under the tree's project" $?
stop "$sp"; stop "$lo"

echo "doctor"
dj() { $W doctor --root "$repo" --json | python3 -c 'import json,sys
for t in json.load(sys.stdin)["worktrees"]: print(t["id"], t["class"])'; }
cls() { dj | awk -v i="$1" '$1 == i {print $2}'; }
mk() { $W create --root "$repo" --brief "handoffs/briefs/$1.md" ${2:+--spawner "$2"} | jv id; }
[ "$(cls "$id")" = active ]; check "a running run's tree is active" $?
ka=$(mk kept); mkrun term-k closed "$key/$ka" kept; $W bind --root "$repo" --id "$ka" --run term-k >/dev/null; setkv handoffs/.jarvis/runs/term-k ended "$(date +%s)"
ko=$(mk keptold); mkrun term-o closed "$key/$ko" kept; $W bind --root "$repo" --id "$ko" --run term-o >/dev/null; setkv handoffs/.jarvis/runs/term-o ended "$(( $(date +%s) - 8 * 86400 ))"
echo wip > "$key/$ko/wip.txt"
fi_=$(mk fin); mkrun term-f merged "$key/$fi_" active; $W bind --root "$repo" --id "$fi_" --run term-f >/dev/null
dead=$(bg true); wait "$dead" 2>/dev/null; or=$(mk orphan "$dead")
live=$(mk spawning "$$")
mi=$(mk miss); mkrun term-m closed "$key/$mi" kept; $W bind --root "$repo" --id "$mi" --run term-m >/dev/null
miadmin=$(mf "$mi" admin); rm -rf "${key:?}/$mi"
git worktree add -q --detach "$key/foreign" HEAD
[ "$(cls "$ka")" = kept ] && [ "$(cls "$ko")" = kept ] && [ "$(cls "$fi_")" = finished ] && [ "$(cls "$or")" = orphan ] \
  && [ "$(cls "$live")" = active ] && [ "$(cls "$mi")" = missing ] && [ "$(cls foreign)" = stray ]; check "classes: kept, finished, orphan (dead spawner), active (live spawner), missing, stray" $?
$W doctor --root "$repo" --quiet | grep -qx '5 worker worktrees to look at'; [ $? = 0 ]; check "--quiet: one line counting what's due and the strays" $?
$W doctor --root "$repo" >/dev/null; [ $? = 3 ]; check "…a report exits 3 when --apply has work" $?
busy=$(cd "$key/$fi_" && bg sleep 60)
nolsof="$tmp/nolsof"; mkdir -p "$nolsof"
for t in git ps cp python3 sh env cat; do ln -s "$(command -v $t)" "$nolsof/$t"; done
out=$(PATH="$nolsof" $W doctor --root "$repo" --apply); echo "$out" | grep -q "$or · orphan · not removed: .*no lsof" && [ -d "$key/$or" ]; check "--apply without lsof: the orphan is reported, never removed" $?
[ ! -d "$miadmin" ] && [ "$(mf "$mi" phase)" = removed ] && grep -qx 'worktree_state: removed' handoffs/.jarvis/runs/term-m; check "…the missing tree's admin entry removed (its backlink named it), its run marked removed" $?
out=$($W doctor --root "$repo" --apply)
echo "$out" | grep -q "$fi_ · finished · not removed: .*pid $busy" && [ -d "$key/$fi_" ]; check "--apply leaves a tree something has its cwd in" $?
[ ! -d "$key/$or" ] && [ ! -d "$key/$ko" ] && [ -d "$key/$ka" ] && [ -d "$key/$live" ] && [ -d "$T" ] && [ -d "$key/foreign" ]; check "…removes the orphan and the kept tree past JARVIS_WORKTREE_KEEP_DAYS; keeps the younger kept one, the active ones and the stray" $?
grep -q '^+wip' "handoffs/.jarvis/worktrees/$ko/unmerged.patch" && grep -qx "worktree_patch: $repo/handoffs/.jarvis/worktrees/$ko/unmerged.patch" handoffs/.jarvis/runs/term-o \
  && grep -qx 'worktree_state: removed' handoffs/.jarvis/runs/term-o; check "…the kept tree's changes archived first, its run record pointing at the patch" $?
stop "$busy"; $W doctor --root "$repo" --apply >/dev/null; [ ! -d "$key/$fi_" ]; check "…and the finished tree once nothing runs there" $?
$W doctor --root "$repo" --keep-days 0 --apply >/dev/null; [ ! -d "$key/$ka" ]; check "--keep-days 0: the young kept tree goes too" $?
[ -d "$key/foreign" ] && [ "$(cls foreign)" = stray ]; check "the stray is never touched" $?
git worktree remove --force "$key/foreign"
$W remove --root "$repo" --id "$live" --skip-cwd-check >/dev/null; $W remove --root "$repo" --id "$id" >/dev/null; rc=$?
[ $rc = 0 ] && [ -z "$(git worktree list --porcelain | grep "^worktree $tmp/wt")" ]; check "every tree removed at the end" $?

echo "nothing left behind"
[ -z "$(find "$here/../plugins" "$here" -name __pycache__ -o -name '*.pyc')" ]; check "no __pycache__ or .pyc in plugins/ or eval/" $?

echo; [ "$fails" = 0 ] && echo "core: all passed" || { echo "core: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
