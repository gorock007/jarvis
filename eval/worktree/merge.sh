#!/usr/bin/env bash
# Worker worktrees, merge and close (eval/worktreetest.sh runs it): jarvis merge from a
# run's own tree (stage onto HEAD as it is, untouched or through a 3-way merge; a conflict,
# a commit in the tree or a listed path dirty in the main checkout refused, --force or not;
# a failed apply putting every path back), --check and --check --verify on the staged bytes,
# --run, --keep-open, jarvis close (a clean tree removed, a dirty one kept with its patch,
# --drop-worktree refused while something has its cwd there), the tree's unlisted changes
# archived before it goes, doctor's worker worktrees and status's misplaced-handoff notice.
# A throwaway repo with the template's handoffs/ and a fake host of its own (a file of open
# terminals), a throwaway HOME, JARVIS_HOME and CLAUDE_CONFIG_DIR, trees under the test's
# own folder. The processes it starts are sleeps it stops by PID.
#
#   bash eval/worktree/merge.sh
# `[ … ]; check "…" $?` reads the test's own status.
# shellcheck disable=SC2319,SC2086
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it.
{
here=$(cd "$(dirname "$0")/.." && pwd)
tpl="$here/../plugins/jarvis/skills/setup/templates"
tmp=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/jarvis-worktreemerge.XXXXXX")" && pwd -P)
procs="$tmp/procs"
trap 'for p in $(cat "$procs" 2>/dev/null); do kill "$p" 2>/dev/null; done; rm -rf "$tmp"' EXIT
fails=0
ok() { echo "  ok    $1"; }
out=""
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); [ -z "${MERGE_DEBUG:-}" ] || printf '%s\n' "$out" | tail -n 25 | sed 's/^/        | /'; }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }
for c in jq python3 perl lsof; do
  command -v $c >/dev/null 2>&1 || { echo "merge: skipped ($c not installed)"; echo "merge: all passed"; exit 0; }
done
v=$(git --version | sed -n 's/^git version \([0-9]*\)\.\([0-9]*\).*/\1 \2/p')
set -- $v
[ "${1:-0}" -gt 2 ] || { [ "${1:-0}" = 2 ] && [ "${2:-0}" -ge 38 ]; } || { echo "merge: skipped (git older than 2.38)"; echo "merge: all passed"; exit 0; }

export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" CLAUDE_CONFIG_DIR="$tmp/home/.claude" JARVIS_WORKTREE_DIR="$tmp/wt"
export GIT_AUTHOR_NAME=worktreetest GIT_AUTHOR_EMAIL=worktreetest@example.invalid GIT_COMMITTER_NAME=worktreetest GIT_COMMITTER_EMAIL=worktreetest@example.invalid
export JARVIS_HOST=fake JARVIS_STOP_GRACE=0 JARVIS_MODELS_REFRESH_H=0 JARVIS_LOCK_DIR="$tmp/locks" FAKE_TERMS="$tmp/terms"
unset TYPESAFE_API_KEY TMUX TMUX_PANE ULTRON_SESSION_ID REX_BLOCK SUPERSET_WORKSPACE_ID SUPERSET_TERMINAL_ID CLAUDECODE \
  CLAUDE_CODE_SESSION_ID CLAUDE_PROJECT_DIR JARVIS_ROLE JARVIS_BRIEF JARVIS_RUN JARVIS_VERIFY_CONTEXT JARVIS_WORKTREE_TEST_FAIL_AT
mkdir -p "$CLAUDE_CONFIG_DIR/sessions" "$JARVIS_HOME"
: > "$FAKE_TERMS"
bg() { "$@" >/dev/null 2>&1 & echo $! >> "$procs"; echo $!; } # a background process, stopped by PID at exit
stop() { kill "$1" 2>/dev/null; wait "$1" 2>/dev/null; }

repo="$tmp/repo"
mkdir -p "$repo" && cd "$repo" || exit 1
git init -q && cp -R "$tpl/handoffs" . && find handoffs -name __pycache__ -prune -exec rm -rf {} + \
  && sed -e 's/{{MAX_CLAUDE}}/50/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf \
  && printf 'JARVIS_PUSH=0\nJARVIS_HOST=fake\nJARVIS_STOP_GRACE=0\n' >> handoffs/jarvis.conf && mkdir -p handoffs/bin/hosts \
  && cat > handoffs/bin/hosts/fake.sh <<'EOT' \
  && printf 'handoffs/.jarvis/\n.claude/settings.local.json\nCLAUDE.local.md\n' > .gitignore \
  && printf '1\n2\n3\n4\n5\n6\n7\n8\n' > a.txt && echo b > b.txt && echo c > c.txt && echo gone > d.txt && echo e > e.txt \
  && git add -A && git commit -qm init || { echo "merge: setup failed"; exit 1; }
fake_self() { printf jarvis-t; }
fake_list() { cat "$FAKE_TERMS" 2>/dev/null; }
fake_close() { grep -vxF "$1" "$FAKE_TERMS" > "$FAKE_TERMS.n"; mv "$FAKE_TERMS.n" "$FAKE_TERMS"; }
fake_read() { :; }
fake_send() { :; }
EOT
echo 'local notes' > CLAUDE.local.md
W="python3 -I -B $repo/handoffs/bin/jarvis-worktree.py"
J="$repo/handoffs/bin/jarvis"
jv() { python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get(sys.argv[1], ""))' "$1"; } # a JSON field
rg() { sed -n "s/^$2: //p" "handoffs/.jarvis/runs/$1" | head -n 1; } # $1 run, $2 key
brief() { # $1 = name, stdin = its ## Checks body (committed, as Jarvis commits a brief before spawning)
  { printf '# %s\nworker: claude\nworktree: yes\n\n## Goal\nx\n## Checks\n' "$1"; cat; printf '## Phase\none\n'; } > "handoffs/briefs/$1.md"
  git add "handoffs/briefs/$1.md" && git commit -qm "brief $1"
}
newrun() { # $1 = run, $2 = brief name: a tree of HEAD bound to a running run its fake terminal hosts; sets ID and T
  local o
  o=$($W create --root "$repo" --brief "handoffs/briefs/$2.md") || { echo "create failed: $o"; return 1; }
  ID=$(printf '%s' "$o" | jv id); T=$(printf '%s' "$o" | jv tree)
  $W bind --root "$repo" --id "$ID" --run "$1" >/dev/null
  mkdir -p handoffs/.jarvis/runs
  printf 'run: %s\nbrief: handoffs/briefs/%s.md\nagent: claude\nhost: fake\nstate: running\nspawned: %s\nworktree: %s\nworktree_id: %s\nworktree_base: %s\nworktree_state: active\n' \
    "$1" "$2" "$(date +%s)" "$T" "$ID" "$(git rev-parse HEAD)" > "handoffs/.jarvis/runs/$1"
  echo "$1" >> "$FAKE_TERMS"
}
newprrun() { # $1 = run, $2 = brief: a pr-fix tree pinned to current HEAD; sets ID and T
  local o base
  base=$(git rev-parse HEAD)
  o=$($W create --root "$repo" --brief "handoffs/briefs/$2.md" --base "$base" --purpose pr-fix) \
    || { echo "pr-fix create failed: $o"; return 1; }
  ID=$(printf '%s' "$o" | jv id); T=$(printf '%s' "$o" | jv tree)
  $W bind --root "$repo" --id "$ID" --run "$1" >/dev/null
  mkdir -p handoffs/.jarvis/runs
  printf 'run: %s\nbrief: handoffs/briefs/%s.md\nagent: claude\nhost: fake\nstate: running\nspawned: %s\nworktree: %s\nworktree_id: %s\nworktree_base: %s\nworktree_purpose: pr-fix\nworktree_state: active\n' \
    "$1" "$2" "$(date +%s)" "$T" "$ID" "$base" > "handoffs/.jarvis/runs/$1"
  echo "$1" >> "$FAKE_TERMS"
}
ho() { # $1 = handoff name, $2 = brief name, then the listed files
  local n=$1 b=$2
  shift 2
  { printf '# %s\nstatus: done\nagent: claude test\nbrief: handoffs/briefs/%s.md\n## What changed\nx\n## Files\n' "$n" "$b"
    for p; do printf -- '- %s\n' "$p"; done
    printf '## Checks run\nnone\n'; } > "handoffs/$n.md"
}
clean_here() { [ -z "$(git status --porcelain -uall -- . ':!handoffs')" ]; } # the main checkout as HEAD has it (handoffs/ aside)
noop_brief() { brief "$1" <<'EOF'
none
EOF
}

echo "same base: --check, then the merge writes the tree's listed files here"
noop_brief one
newrun r-one one
sed 's/^8$/EIGHT/' a.txt > "$T/a.txt"
mkdir -p "$T/lib" && echo new > "$T/lib/n.txt" && rm "$T/d.txt" && echo unlisted > "$T/u.txt" && echo seeded-edit >> "$T/CLAUDE.local.md"
ho one one a.txt lib/n.txt d.txt
head0=$(git rev-parse HEAD)
out=$($J merge handoffs/one.md --check 2>&1); rc=$?
[ $rc = 0 ] && printf '%s' "$out" | grep -q "worktree $ID · run r-one" && printf '%s' "$out" | grep -q 'a.txt  *| 2 +-' \
  && printf '%s' "$out" | grep -q 'new: lib/n.txt (1 lines)' && ! printf '%s' "$out" | grep -q '✗'; check "--check: listed files against the tree, its diff stat against HEAD, exit 0" $?
printf '%s\n' "$out" | grep -A1 'other changes in the worktree (archived at merge, not merged):' | grep -qx '    u.txt' \
  && ! printf '%s' "$out" | grep -q 'CLAUDE.local.md'; check "…the tree's unlisted change shown as archived, not merged; a seeded file not counted" $?
clean_here && [ "$(git rev-parse HEAD)" = "$head0" ]; check "…and nothing here changed" $?
out=$($J merge handoffs/one.md 2>&1); rc=$?
[ $rc = 0 ] && [ "$(git show HEAD:a.txt | tail -n 1)" = EIGHT ] && [ "$(git show HEAD:lib/n.txt)" = new ] && ! git cat-file -e HEAD:d.txt 2>/dev/null \
  && ! git cat-file -e HEAD:u.txt 2>/dev/null && clean_here && [ ! -e u.txt ]; check "merge: a.txt, lib/n.txt and the deletion of d.txt committed; u.txt not" $?
[ "$(rg r-one state)" = merged ] && [ "$(rg r-one worktree_state)" = removed ] && [ ! -e "$T" ] && ! git worktree list --porcelain | grep -qxF "worktree $T" \
  && printf '%s' "$out" | grep -q 'worktree removed (its unlisted changes kept in '; check "…the run closed, its tree archived and removed (worktree_state removed)" $?
p=$(rg r-one worktree_patch)
[ "$p" = "$repo/handoffs/.jarvis/worktrees/$ID/unmerged.patch" ] && grep -q '^+unlisted' "$p" && ! grep -q 'a.txt' "$p" && ! grep -q 'CLAUDE.local.md' "$p"; check "…the unlisted change archived in unmerged.patch before removal (listed and seeded files left out)" $?
grep -q " worktree-remove run=r-one .*result=ok (merged)" handoffs/.jarvis/audit.log; check "…audited" $?

echo "HEAD moved on other files: untouched"
noop_brief two
newrun r-two two
echo B2 > "$T/b.txt"
echo C-up > c.txt && git commit -qam "upstream c"
ho two two b.txt
out=$($J merge handoffs/two.md --check 2>&1); rc=$?
[ $rc = 0 ] && printf '%s' "$out" | grep -q 'HEAD moved 1 commit since base .*; listed files changed upstream: none'; check "--check: HEAD moved 1 commit, no listed file changed upstream" $?
$J merge handoffs/two.md >/dev/null 2>&1 && [ "$(git show HEAD:b.txt)" = B2 ] && [ "$(git show HEAD:c.txt)" = C-up ] && clean_here; check "merge: the tree's b.txt over HEAD's, HEAD's c.txt kept" $?

echo "HEAD moved on a listed file: a clean 3-way merge"
noop_brief three
newrun r-three three
sed 's/^7$/SEVEN/' a.txt > "$T/a.txt"
sed 's/^1$/ONE/' a.txt > a.n && mv a.n a.txt && git commit -qam "upstream a"
ho three three a.txt
out=$($J merge handoffs/three.md --check 2>&1); rc=$?
[ $rc = 0 ] && printf '%s' "$out" | grep -q 'listed files changed upstream: a.txt → 3-way: clean'; check "--check: a.txt changed upstream → 3-way: clean" $?
$J merge handoffs/three.md >/dev/null 2>&1 && [ "$(git show HEAD:a.txt | head -n 1)" = ONE ] && [ "$(git show HEAD:a.txt | sed -n 7p)" = SEVEN ] \
  && [ "$(git show HEAD:a.txt | tail -n 1)" = EIGHT ] && clean_here; check "merge: both sides' lines in a.txt" $?

echo "a conflict"
noop_brief four
newrun r-four four
echo tree-side > "$T/b.txt"
echo main-side > b.txt && git commit -qam "upstream b"
ho four four b.txt
head0=$(git rev-parse HEAD); sum0=$(cksum < b.txt)
out=$($J merge handoffs/four.md --check 2>&1); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | grep -q '✗ HEAD moved 1 commit since base .* → CONFLICT in b.txt' \
  && printf '%s' "$out" | grep -qF "handoffs/bin/jarvis spawn handoffs/briefs/four.md --after handoffs/four.md --attach $repo/handoffs/.jarvis/worktrees/$ID/changes.patch"; check "--check: CONFLICT in b.txt, exit 1, the spawn --after --attach line" $?
out=$($J merge handoffs/four.md --force 2>&1); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | grep -q 'nothing merged' && [ "$(git rev-parse HEAD)" = "$head0" ] && [ "$(cksum < b.txt)" = "$sum0" ] && clean_here \
  && [ -f handoffs/four.md ]; check "merge (even --force): refused, nothing merged, the main checkout byte-identical" $?
grep -q '^+tree-side' "handoffs/.jarvis/worktrees/$ID/changes.patch" && [ "$(rg r-four state)" = running ] && [ -d "$T" ]; check "…changes.patch holds the tree's change; the run and its tree left as they were" $?
out=$($J merge handoffs/four.md --check --verify 2>&1); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | grep -q 'verify: not run: the listed changes conflict with HEAD' && [ ! -d handoffs/.jarvis/verify-results ]; check "--check --verify: exit 1 before any verification starts" $?

echo "a listed path dirty in the main checkout"
noop_brief five
newrun r-five five
echo tree-c > "$T/c.txt"
echo another-workers-edit > c.txt
ho five five c.txt
head0=$(git rev-parse HEAD)
out=$($J merge handoffs/five.md --check 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q '✗ c.txt has uncommitted changes in the main checkout (another worker'; check "--check: ✗ c.txt has uncommitted changes in the main checkout" $?
out=$($J merge handoffs/five.md --force 2>&1); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | grep -q 'nothing merged' && [ "$(cat c.txt)" = another-workers-edit ] && [ "$(git rev-parse HEAD)" = "$head0" ]; check "merge --force: refused, the other worker's edit left as it was" $?
git checkout -q -- c.txt

echo "a worker's commit in the tree"
noop_brief six
newrun r-six six
echo committed > "$T/e.txt" && git -C "$T" commit -qam "worker commit"
ho six six e.txt
out=$($J merge handoffs/six.md --check 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q "✗ the worktree's HEAD is .*, not its base .* (a commit in the tree?)"; check "--check: ✗ the tree's HEAD left its base" $?
head0=$(git rev-parse HEAD)
out=$($J merge handoffs/six.md --force 2>&1); [ $? = 1 ] && [ "$(git rev-parse HEAD)" = "$head0" ] && [ "$(cat e.txt)" = e ]; check "merge --force: refused, nothing merged" $?
out=$($J close r-six 2>&1); [ $? = 0 ] && [ "$(rg r-six worktree_state)" = kept ] && [ -d "$T" ] && grep -q '^+committed' "$(rg r-six worktree_patch)"; check "close: the commit counts as a change: tree kept, the commit in its patch" $?

echo "a write failing mid-apply"
noop_brief seven
newrun r-seven seven
sed 's/^2$/TWO/' a.txt > "$T/a.txt"; rm "$T/e.txt"; mkdir -p "$T/deep/er"; echo x > "$T/deep/er/x.txt"; echo B7 > "$T/b.txt"
ho seven seven a.txt e.txt b.txt deep/er/x.txt
head0=$(git rev-parse HEAD); sums0=$(cksum a.txt b.txt e.txt)
out=$(JARVIS_WORKTREE_TEST_FAIL_AT=deep/er/x.txt $J merge handoffs/seven.md 2>&1); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | grep -q 'apply failed at deep/er/x.txt (injected failure (JARVIS_WORKTREE_TEST_FAIL_AT)): nothing merged; main checkout restored$'; check "merge: an injected failure on the last write: nothing merged; main checkout restored" $?
[ "$(cksum a.txt b.txt e.txt)" = "$sums0" ] && [ ! -e deep ] && clean_here && [ "$(git rev-parse HEAD)" = "$head0" ] \
  && [ -z "$(find . -maxdepth 1 -name '*jarvis-apply*')" ]; check "…every path as HEAD has it: a.txt and b.txt rewritten back, e.txt undeleted, deep/ gone, no temp file" $?
[ -f handoffs/seven.md ] && [ "$(rg r-seven state)" = running ]; check "…the handoff not filed, the run not closed" $?
out=$(JARVIS_WORKTREE_TEST_FAIL_AT=e.txt $J merge handoffs/seven.md 2>&1); [ $? = 1 ] && [ "$(cksum a.txt b.txt e.txt)" = "$sums0" ] && clean_here; check "…a failure on the first path (a deletion) restores too" $?
$J merge handoffs/seven.md >/dev/null 2>&1 && [ "$(git show HEAD:deep/er/x.txt)" = x ] && ! git cat-file -e HEAD:e.txt 2>/dev/null && clean_here; check "…and the same merge goes through once nothing fails" $?

echo "--check --verify on the staged bytes"
brief eight <<'EOF'
```bash verify class=light timeout=60
grep -qx EIGHT8 a.txt
```
EOF
newrun r-eight eight
sed 's/^EIGHT$/EIGHT8/' a.txt > "$T/a.txt"
ho eight eight a.txt
out=$($J merge handoffs/eight.md --check --verify 2>&1); rc=$?
[ $rc = 0 ] && printf '%s' "$out" | grep -q 'verify: passed 1/1 checks' && ! grep -q EIGHT8 a.txt; check "--check --verify: the check passes on the tree's staged a.txt (not here)" $?
out=$($J merge handoffs/eight.md --check --verify --reuse 2>&1); rc=$?
[ $rc = 0 ] && printf '%s' "$out" | grep -q 'verify: reused pass from'; check "…--reuse finds that pass for the same staged bytes" $?
sed 's/^EIGHT$/EIGHT9/' a.txt > "$T/a.txt"
out=$($J merge handoffs/eight.md --check --verify --reuse 2>&1); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | grep -q 'verify: not reusing' && printf '%s' "$out" | grep -q 'check 1'; check "…the tree changed: not reused, the check fails, exit 1" $?
$J close r-eight >/dev/null 2>&1

echo "two runs with a worktree: --run"
noop_brief nine
newrun r-nine-a nine; Ta=$T
newrun r-nine-b nine; Tb=$T
echo nine-a > "$Ta/b.txt"; echo nine-b > "$Tb/b.txt"
ho nine nine b.txt
out=$($J merge handoffs/nine.md --check 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q 'has 2 runs with a worktree: r-nine-a r-nine-b; say which: --run <id>'; check "two tree runs: merge asks for --run" $?
out=$($J merge handoffs/nine.md --check --run r-nine-z 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q -- '--run r-nine-z: not a run of'; check "…--run naming no tree run refused" $?

echo "--keep-open, then close"
out=$($J merge handoffs/nine.md --run r-nine-a --keep-open 2>&1); rc=$?
[ $rc = 0 ] && [ "$(git show HEAD:b.txt)" = nine-a ] && [ -d "$Ta" ] && [ "$(rg r-nine-a worktree_state)" = active ] \
  && printf '%s' "$out" | grep -q -- "--keep-open: worktree $Ta stays"; check "merge --run --keep-open: merged from that tree, the tree kept (active)" $?
out=$($J close r-nine-a 2>&1); rc=$?
[ $rc = 0 ] && [ ! -e "$Ta" ] && [ "$(rg r-nine-a worktree_state)" = removed ] && printf '%s' "$out" | grep -q 'worktree removed'; check "close: a tree whose changes are all in HEAD is removed" $?
echo more-nine > "$Tb/c.txt"
out=$($J close r-nine-b 2>&1); rc=$?
pb=$(rg r-nine-b worktree_patch)
[ $rc = 0 ] && [ -d "$Tb" ] && [ "$(rg r-nine-b worktree_state)" = kept ] && grep -q '^+more-nine' "$pb" \
  && printf '%s' "$out" | grep -qF "kept $Tb (2 changed files; patch at $pb): spawn --after to continue there, or jarvis close r-nine-b --drop-worktree"; check "close: a tree with changes kept (worktree_state kept), unmerged.patch written" $?
s=$(bg perl -e 'chdir(shift) or die; exec "sleep", "300"' "$Tb"); sleep 0.3
out=$($J close r-nine-b --drop-worktree 2>&1); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | grep -q "worktree NOT dropped: .*pid $s still has its cwd there" && [ -d "$Tb" ]; check "close --drop-worktree on the closed run: refused while a process has its cwd in the tree" $?
stop "$s"
out=$($J close r-nine-b --drop-worktree 2>&1); rc=$?
[ $rc = 0 ] && [ ! -e "$Tb" ] && [ "$(rg r-nine-b worktree_state)" = removed ] && [ -f "$pb" ]; check "…once it's gone: archived and removed, the patch kept" $?
out=$($J close r-nine-b --drop-worktree 2>&1); [ $? = 0 ] && printf '%s' "$out" | grep -q 'already removed'; check "…again: already removed" $?
out=$($J close r-one --drop-worktree 2>&1); [ $? = 0 ]; check "…a merged run's removed tree: nothing to do" $?

echo "pr-fix never enters the shared checkout"
noop_brief prfix
newprrun r-prfix prfix
echo pr-fix-change > "$T/b.txt"
ho prfix prfix b.txt
head0=$(git rev-parse HEAD); sum0=$(cksum < b.txt); prfail=0
verify_before=$(find handoffs/.jarvis/verify-results -type f 2>/dev/null | wc -l | tr -d ' ')
for flags in plain check force verify; do
  case "$flags" in
    plain) out=$($J merge handoffs/prfix.md 2>&1); rc=$? ;;
    check) out=$($J merge handoffs/prfix.md --check 2>&1); rc=$? ;;
    force) out=$($J merge handoffs/prfix.md --force 2>&1); rc=$? ;;
    verify) out=$($J merge handoffs/prfix.md --check --verify 2>&1); rc=$? ;;
  esac
  [ $rc = 1 ] && printf '%s' "$out" | grep -q 'pr-fix worktrees never merge into the shared checkout' \
    && printf '%s' "$out" | grep -q 'review the handoff/tree diff against its pinned base' \
    && printf '%s' "$out" | grep -q 'separate lead-owned checkout of the verified PR branch' || prfail=1
done
[ $prfail = 0 ] && [ "$(git rev-parse HEAD)" = "$head0" ] && [ "$(cksum < b.txt)" = "$sum0" ] \
  && [ "$(find handoffs/.jarvis/verify-results -type f 2>/dev/null | wc -l | tr -d ' ')" = "$verify_before" ]; check "merge, --check, --force and --check --verify: pr-fix refused actionably, nothing staged/applied/verified" $?
out=$($W stage --root "$repo" --id "$ID" --path b.txt); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | jv error | grep -q 'pr-fix worktrees never stage or apply' \
  && printf '%s' "$out" | jv error | grep -q 'export/archive the patch'; check "direct helper stage: pr-fix refused" $?
out=$($W apply --root "$repo" --id "$ID" --head "$head0"); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | jv error | grep -q 'pr-fix worktrees never stage or apply' \
  && [ "$(cksum < b.txt)" = "$sum0" ]; check "direct helper apply: pr-fix refused, shared file unchanged" $?
out=$($W finish --root "$repo" --id "$ID" --how merged --run r-prfix); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | jv error | grep -q 'pr-fix worktrees never stage or apply' && [ -d "$T" ] \
  && [ "$(rg r-prfix worktree_state)" = active ]; check "direct helper finish --how merged: pr-fix refused, tree and state untouched" $?
out=$($W archive --root "$repo" --id "$ID"); pp=$(printf '%s' "$out" | jv patch)
grep -q '^+pr-fix-change' "$pp"; check "archive: pr-fix edit retained as a patch" $?
out=$($J close r-prfix 2>&1); rc=$?; cp=$(rg r-prfix worktree_patch)
[ $rc = 0 ] && [ "$(rg r-prfix state)" = closed ] && [ "$(rg r-prfix worktree_state)" = kept ] && [ "$cp" = "$pp" ] \
  && [ -d "$T" ] && grep -q '^+pr-fix-change' "$cp"; check "close: pr-fix tree kept and its patch retained" $?
setkv() { awk -v k="$2" -v v="$3" 'index($0, k ": ") == 1 {print k ": " v; d = 1; next} {print} END {if (!d) print k ": " v}' "$1" > "$1.n" && mv "$1.n" "$1"; }
setkv handoffs/.jarvis/runs/r-prfix ended "$(( $(date +%s) - 8 * 86400 ))"
out=$($J doctor --apply 2>&1)
[ ! -e "$T" ] && [ -f "$pp" ] && grep -q '^+pr-fix-change' "$pp" && [ "$(rg r-prfix worktree_state)" = removed ]; check "doctor --apply: old pr-fix tree removed only after its patch stays archived" $?
echo shared-edit > b.txt
out=$($J merge handoffs/prfix.md 2>&1); rc=$?
[ $rc = 1 ] && printf '%s' "$out" | grep -q 'pr-fix worktrees never merge into the shared checkout' && [ "$(git rev-parse HEAD)" = "$head0" ] \
  && [ "$(cat b.txt)" = shared-edit ]; check "…and with its tree gone, merge still refuses rather than commit the shared checkout's b.txt" $?
sed 's|^brief: .*|brief: ./handoffs/briefs/prfix.md|' handoffs/prfix.md > handoffs/prfix-respelt.md
grep -v '^brief:' handoffs/prfix.md > handoffs/2026-12-09-1800-prfix.md
prfail=0
for h in prfix-respelt 2026-12-09-1800-prfix; do
  out=$($J merge "handoffs/$h.md" 2>&1); rc=$?
  if ! { [ $rc = 1 ] && printf '%s' "$out" | grep -q 'pr-fix worktrees never merge into the shared checkout'; }; then prfail=1; fi
done
[ $prfail = 0 ] && [ "$(git rev-parse HEAD)" = "$head0" ] && [ "$(cat b.txt)" = shared-edit ]; check "…nor through a handoff that spells its brief ./handoffs/… or names none (matched by slug)" $?
rm -f handoffs/prfix-respelt.md handoffs/2026-12-09-1800-prfix.md
git show HEAD:b.txt > b.txt

echo "a handoff written inside the tree"
noop_brief ten
newrun r-ten ten
echo ten > "$T/b.txt"
ho ten ten b.txt
awk -v l="- $(date '+%Y-%m-%d %H:%M') · claude/claude-opus-5-5 · term r-ten · handoffs/briefs/ten.md" '{print} /^## Running workers/ {print l}' handoffs/OPEN.md > o.n && mv o.n handoffs/OPEN.md
mkdir -p "$T/handoffs" && cp handoffs/ten.md "$T/handoffs/ten.md"
out=$($J merge handoffs/ten.md --check 2>&1); [ $? = 1 ] && printf '%s' "$out" | grep -q "✗ handoff written inside worktree $ID: move it to handoffs/ (handoffs/ten.md)"; check "--check: ✗ handoff written inside worktree" $?
out=$($J status 2>&1); printf '%s' "$out" | grep -qF "handoff written inside worktree $ID: move it to handoffs/ ($T/handoffs/ten.md)"; check "status: the same notice" $?
printf '%s' "$out" | grep -q "worktree: $T · base [0-9a-f]\{7\} · active"; check "status: the tree run's worktree line" $?

echo "doctor"
noop_brief eleven
newrun r-eleven eleven
echo leftover > "$T/b.txt"
awk '{ if (index($0, "state: ") == 1) print "state: merged"; else print }' handoffs/.jarvis/runs/r-eleven > r.n && mv r.n handoffs/.jarvis/runs/r-eleven
grep -vxF r-eleven "$FAKE_TERMS" > t.n; mv t.n "$FAKE_TERMS"
out=$($J doctor --quiet 2>&1); printf '%s' "$out" | grep -q '^doctor: .*1 worker worktree to look at'; check "doctor --quiet: 1 worker worktree to look at (a merged run's tree still there)" $?
out=$($J doctor 2>&1); printf '%s\n' "$out" | grep -A20 '^worker worktrees:' | grep -q "  $ID · finished · run r-eleven merged, the tree still there"; check "doctor: worker worktrees: the finished one" $?
printf '%s' "$out" | grep -q 'handoffs/bin/jarvis doctor --apply'; check "…and the --apply hint" $?
out=$($J doctor --apply 2>&1); [ ! -e "$T" ] && printf '%s' "$out" | grep -q "$ID · finished · removed · its changes kept in " \
  && grep -q " worktree-remove run=r-eleven .*result=ok (finished)" handoffs/.jarvis/audit.log && [ "$(rg r-eleven worktree_state)" = removed ]; check "doctor --apply: archived, removed, audited" $?

echo
for f in $(git -C "$here/.." ls-files -o --exclude-standard plugins eval 2>/dev/null | grep -E '(__pycache__|\.pyc$)'); do echo "  stray: $f"; done
[ -z "$(find "$here/../plugins" "$here" -name __pycache__ -o -name '*.pyc' 2>/dev/null)" ]; check "no __pycache__ or .pyc in plugins/ or eval/" $?
echo; [ "$fails" = 0 ] && echo "merge: all passed" || { echo "merge: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
