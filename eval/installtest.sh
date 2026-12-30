#!/usr/bin/env bash
# Offline test of plugins/jarvis/install.sh: each case runs it in a throwaway git repo,
# with fake agent CLIs and hosts on a PATH that holds nothing else but the system tools
# it needs. The fakes log every call and exit at once; nothing is left running.
# No model, no network, no cost. Run it on both bashes:
#
#   eval/installtest.sh && /bin/bash eval/installtest.sh
# shellcheck disable=SC2012,SC2013,SC2016,SC2086,SC2319 # ls -l for a mode, keys are words; literal backticks; $ALL splits on purpose; the check "…" $? idiom
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it
# (another worker's mid-run edit can't replay part of it).
{
here=$(cd "$(dirname "$0")" && pwd -P)
. "$here/groups.sh"; groups_main "$0" "$@"
root=$(cd "$here/.." && pwd -P)
INST="$root/plugins/jarvis/install.sh"
TPL="$root/plugins/jarvis/skills/setup/templates"
SHIPPED="$root/plugins/jarvis/skills/setup/shipped-lines.txt"
tmp=$(mktemp -d "${TMPDIR:-/tmp}/jarvis-installtest.XXXXXX")
tmp=$(cd "$tmp" && pwd -P)
trap 'rm -rf "$tmp"' EXIT
# nothing below may reach the real ~/.jarvis, ~/.claude or the user's CLI config
export HOME="$tmp/home" JARVIS_HOME="$tmp/jh" CLAUDE_CONFIG_DIR="$tmp/cc" JARVIS_MODELS_REFRESH_H=0 JARVIS_AGY_QUOTA_REFRESH_MIN=0
export GIT_AUTHOR_NAME=installtest GIT_AUTHOR_EMAIL=installtest@example.invalid GIT_COMMITTER_NAME=installtest GIT_COMMITTER_EMAIL=installtest@example.invalid
unset CLAUDECODE CLAUDE_CODE_SESSION_ID CLAUDE_CODE_ENTRYPOINT ANTIGRAVITY_AGENT OPENCODE CODEX_THREAD_ID CODEX_SHELL \
  JARVIS_ROLE JARVIS_BRIEF JARVIS_RUN JARVIS_AGENT JARVIS_MODEL JARVIS_EFFORT JARVIS_GENERATION JARVIS_PROMPT \
  JARVIS_OWNER JARVIS_OPEN JARVIS_VERIFY_CONTEXT JARVIS_SPAWN_RAN JARVIS_LEAD_LAUNCHED_AGENT \
  JARVIS_HEADLESS_EVENTS JARVIS_HEADLESS_GENERATION JARVIS_HEADLESS_INVOCATION JARVIS_HEADLESS_JOB TMUX SUPERSET_WORKSPACE_ID ULTRON_SESSION_ID REX_BLOCK
mkdir -p "$HOME" "$JARVIS_HOME" "$CLAUDE_CONFIG_DIR"
export FAKE_LOG="$tmp/fake.log"
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }

# The system tools, one symlink each, so no real agent CLI or host on this machine is seen.
# bash is the one running this test: install.sh is run with it, and handoffs/bin/jarvis's
# `#!/usr/bin/env bash` finds it here.
sys="$tmp/sys"; mkdir -p "$sys"
for t in sh env git awk sed grep find cp mv mkdir chmod cat tr dirname basename rm rmdir perl python3 \
         date head tail sort uniq wc ls ln readlink touch mktemp id uname cut tee xargs od shasum cksum \
         diff cmp sleep ps hostname stat expr comm printf tput less; do
  p=$(command -v "$t" 2>/dev/null) && [ -x "$p" ] && ln -s "$p" "$sys/$t"
done
ln -s "$BASH" "$sys/bash"
nojq="$tmp/sys-nojq"; cp -R "$sys" "$nojq"
p=$(command -v jq) && ln -s "$p" "$sys/jq"
# the same tools less python3 or perl: the headless host can't run on either
nopy="$tmp/sys-nopy"; cp -R "$sys" "$nopy"; rm -f "$nopy/python3"
noperl="$tmp/sys-noperl"; cp -R "$sys" "$noperl"; rm -f "$noperl/perl"
# a python3 older than 3.9, and one that is there but fails (a Mac's /usr/bin/python3 without the CLT)
oldpy="$tmp/sys-oldpy"; cp -R "$sys" "$oldpy"; rm -f "$oldpy/python3"
printf '#!/bin/sh\ncase "$*" in *"(3, 9)"*) exit 1 ;; *print*) echo 3.8 ;; esac\n' > "$oldpy/python3"; chmod +x "$oldpy/python3"
deadpy="$tmp/sys-deadpy"; cp -R "$sys" "$deadpy"; rm -f "$deadpy/python3"
printf '#!/bin/sh\necho "xcrun: error: invalid active developer path" >&2; exit 1\n' > "$deadpy/python3"; chmod +x "$deadpy/python3"

# fakes <names…>: a folder of fake CLIs, printed. Each logs "<name> <args>" and answers
# what install.sh and jarvis lead --print may ask; anything else just exits 0.
n=0
fakes() {
  local d f
  d=$(mktemp -d "$tmp/fakes.XXXXXX")
  for f in "$@"; do
    cat > "$d/$f" <<'EOF'
#!/bin/sh
me=$(basename "$0")
echo "$me $*" >> "$FAKE_LOG"
case "$me $1" in
  "tmux -V") echo "tmux ${FAKE_TMUX_V:-3.4}" ;;
  "opencode models") printf 'opencode/big-pickle\nanthropic/claude-sonnet-5-5\nnot an id\n' ;;
  "agy plugin") echo '[]' ;;
esac
exit 0
EOF
    chmod +x "$d/$f"
  done
  echo "$d"
}
ALL="claude codex agy opencode superset ultron rex tmux"

newrepo() { # a fresh git repo in $R; the rest of the arguments are files to create in it ("path=content")
  n=$((n + 1)); R="$tmp/repo $n"   # a space in the path, as real checkouts can have
  mkdir -p "$R" && git -C "$R" init -q
  local kv
  for kv in "$@"; do mkdir -p "$(dirname "$R/${kv%%=*}")"; printf '%s\n' "${kv#*=}" > "$R/${kv%%=*}"; done
}
snap() { (cd "$R" && find . -path ./.git -prune -o -print | LC_ALL=C sort) }
# inst <fakes dir> <args…>: run install.sh in $R, not on a terminal; output in $OUT, status in $RC
inst() {
  local f=$1; shift
  : > "$FAKE_LOG"
  OUT=$(cd "$R" && PATH="$f:$sys" "$BASH" "$INST" "$@" </dev/null 2>&1); RC=$?
}
# inst_on <system tools dir> <fakes dir> <args…>: inst with other system tools
inst_on() {
  local s=$1 f=$2; shift 2
  : > "$FAKE_LOG"
  OUT=$(cd "$R" && PATH="$f:$s" "$BASH" "$INST" "$@" </dev/null 2>&1); RC=$?
}
said() { printf '%s' "$OUT" | grep -qF -- "$1"; }
conf() { grep -qx -- "$1" "$R/handoffs/jarvis.conf"; }   # a whole line of jarvis.conf
# jarvis <args…>: the installed handoffs/bin/jarvis in $R, with its own home
J() { (cd "$R" && HOME="$tmp/jhome" JARVIS_HOME="$tmp/jhome/.jarvis" CLAUDE_CONFIG_DIR="$tmp/jhome/.claude" PATH="$sys" handoffs/bin/jarvis "$@") }
home_clean() { [ -z "$(find "$HOME" "$JARVIS_HOME" "$CLAUDE_CONFIG_DIR" -mindepth 1 | head -n 1)" ]; }
# the model never ran: the only calls install.sh made were tmux -V and opencode models
only_listings() { ! grep -vxE 'tmux -V|opencode models' "$FAKE_LOG" | grep -q .; }
no_paths() { ! grep -rlF -e "$tmp" -e "$root" "$R" --exclude-dir=.git --exclude-dir=.jarvis 2>/dev/null | grep -q .; }

VER=$(sed -n 's/^[[:space:]]*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$root/plugins/jarvis/.claude-plugin/plugin.json" | head -n 1)
# every file but jarvis's ignored local state, with its checksum and mode: a refusal or a
# second run must leave this as it was; and nothing staged is left in .git
sums() { (cd "$R" && find . \( -path ./.git -o -path ./handoffs/.jarvis \) -prune -o -type f -print | LC_ALL=C sort | while IFS= read -r f; do printf '%s %s\n' "$(cksum < "$f")" "$(ls -l "$f" | cut -c1-10)"; done) }
commit() { git -C "$R" add -A && git -C "$R" commit -qm "$1"; }
changed_list() { printf '%s\n' "$OUT" | sed -n '/^changed (/,/^do by hand:/p' | sed -n 's/^- \(.*\) — [a-z]*$/\1/p' | LC_ALL=C sort; }
git_list() { git -C "$R" status --porcelain -uall | cut -c4- | LC_ALL=C sort; }
hand_list() { printf '%s\n' "$OUT" | sed -n '/^do by hand:/,$p'; }
lead_line() { hand_list | grep -m 1 '^jarvis: '; }   # the first of status's jarvis: lines, at the end
no_stage() { ! ls -d "$R"/.git/jarvis-upgrade.* >/dev/null 2>&1; }
# swap_para <file> <start> <new text>: the paragraph starting with <start> becomes <new text>
swap_para() {
  printf '%s\n' "$3" > "$tmp/para"
  START=$2 awk -v newf="$tmp/para" 'BEGIN { s = ENVIRON["START"]; pb = 1 }
    /^[[:space:]]*$/ { skip = 0; pb = 1; print; next }
    pb && index($0, s) == 1 { skip = 1; while ((getline l < newf) > 0) print l }
    { pb = 0 } !skip' "$1" > "$1.x" && mv "$1.x" "$1"
}
drop_para() { # <file> <start>: the paragraph and the blank line after it removed
  START=$2 awk 'BEGIN { s = ENVIRON["START"]; pb = 1 }
    skip && /^[[:space:]]*$/ { skip = 0; next } skip { next }
    /^[[:space:]]*$/ { pb = 1; print; next }
    pb && index($0, s) == 1 { skip = 1; next } { pb = 0; print }' "$1" > "$1.x" && mv "$1.x" "$1"
}
# managed blocks: MARK is a marker line; blk <file> <id> prints the block, markers included, and
# fails unless the file has exactly one begin line before one end line for it
MARK='^[[:space:]]*<!-- jarvis:(begin|end) [A-Za-z0-9_-]+ -->[[:space:]]*$'
unmark() { grep -vE "$MARK" "$1"; }
blk() {
  ID=$2 awk '{ t = $0; sub(/^[ \t]+/, "", t); sub(/[ \t]+$/, "", t) }
    t == "<!-- jarvis:begin " ENVIRON["ID"] " -->" { nb++; on = 1 }
    on { out = out $0 "\n" }
    t == "<!-- jarvis:end " ENVIRON["ID"] " -->" { ne++; if (!on) bad = 1; on = 0 }
    END { if (nb != 1 || ne != 1 || bad) exit 1; printf "%s", out }' "$1"
}
same_blocks() { # <repo file> <ids…>: each block there, valid and exactly the template's
  local f=$1 id; shift
  for id; do
    blk "$R/$f" "$id" >/dev/null && [ "$(blk "$R/$f" "$id")" = "$(blk "$TPL/$f" "$id")" ] || { echo "    $f: $id"; return 1; }
  done
}
all_blocks() {
  same_blocks AGENTS.md agents-role agents-budget-lock && same_blocks CLAUDE.md claude-lead-note \
    && same_blocks handoffs/JARVIS.md jarvis-merge-gate jarvis-team-mode jarvis-loop jarvis-budget-rules \
    && same_blocks handoffs/briefs/TEMPLATE.md brief-template
}
strip_marks() { # <files…> in $R: every marker line removed, as a repo set up before the markers has them
  local f
  for f; do unmark "$R/$f" > "$tmp/u" && cp "$tmp/u" "$R/$f"; done
}
OLD_ROLE='This repo runs the Jarvis workflow. **If you are Codex, OpenCode,
or any agent other than Claude Code, you are always a worker.** If you are
Claude Code, you are a worker when your first prompt is a task brief or points
at `handoffs/briefs/`; otherwise you are Jarvis — read `CLAUDE.md` instead.'
# 5522d90's wording, which Google answered with 429s
BAD_ROLE='This repo runs the Jarvis workflow. **If you are Codex, OpenCode, agy,
or any agent other than Claude Code, you are a worker**, with one exception:
a session started by `handoffs/bin/jarvis lead` whose first or fresh prompt
begins "You are Jarvis, on <agent>" (agy, codex or opencode) is Jarvis, and
follows that prompt instead of this file. If you are Claude Code, you are a worker when your first prompt is a
task brief or points at `handoffs/briefs/`; otherwise you are Jarvis — read
`CLAUDE.md` instead.'
AGY_PARA='**Jarvis on agy** (`JARVIS_LEAD_AGENT=agy` in `jarvis.conf`): the user starts
you with `handoffs/bin/jarvis lead`, and `OPEN.md`'"'"'s `Jarvis session:` line
names `agy/<model>`. You don'"'"'t count toward the Claude caps, and you may be the
only merge reviewer. A 429 from Google leaves you silent; the watcher says so
in its terminal and `jarvis status` shows it. What you lose: the jarvis:run
skill'"'"'s `references/hosts.md`, "Jarvis on agy".'
# oldrepo <fakes>: a fresh install made to look like one set up with jarvis 1.0 and since
# customised: no lead support or telemetry helpers in bin/, an older jarvis.conf with values of its own, the old
# role paragraph and a project rule in AGENTS.md, CLAUDE.md and JARVIS.md without section
# 11's lines, an older brief template, a lib file the plugin dropped, a host of its own
oldrepo() {
  newrepo "Makefile=test:"; inst "$1" --yes --host tmux || return 1
  strip_marks AGENTS.md CLAUDE.md handoffs/JARVIS.md
  rm -f "$R/handoffs/bin/lib/lead.sh" "$R/handoffs/bin/lib/jarvis_core/models.py" "$R/handoffs/bin/lead-opencode.mjs" "$R/handoffs/bin/jarvis-headless.py" \
    "$R/handoffs/bin/jarvis-telemetry.py" "$R/handoffs/bin/lib/telemetry.sh" "$R/handoffs/bin/jarvis-usage.py" "$R/handoffs/bin/jarvis-provider.py"
  echo '# a module 1.0 had' > "$R/handoffs/bin/lib/retired.sh"
  echo '# the web chat 1.5 had' > "$R/handoffs/bin/jarvis-ui.py"
  echo '# the worker worktrees 1.5 had' > "$R/handoffs/bin/jarvis-worktree.py"
  printf '#!/usr/bin/env bash\necho jarvis 1.0\n' > "$R/handoffs/bin/jarvis"
  mkdir -p "$R/handoffs/bin/hosts" && echo '# my host' > "$R/handoffs/bin/hosts/mine.sh"
  cat > "$R/handoffs/jarvis.conf" <<'EOF'
# Settings for handoffs/bin/jarvis. Plain shell assignments; jarvis sources this file.

# Claude sessions running at once in this checkout, Jarvis included.
JARVIS_MAX_CLAUDE=5

# Spawn also counts every active Claude session on this machine, in any repo.
# JARVIS_MAX_CLAUDE_GLOBAL=4   # machine-wide, Jarvis sessions not counted
JARVIS_MAX_OPUS=1
# JARVIS_ACTIVE_MIN=10
# JARVIS_PENDING_SEC=180       # a spawn holds its slot this long

JARVIS_AMBER=40
JARVIS_RED=70

JARVIS_IDLE_MIN=30
JARVIS_HOST=tmux
JARVIS_LOCK_e2e="host 2"   # our own suite
EOF
  swap_para "$R/AGENTS.md" "This repo runs the Jarvis workflow." "$OLD_ROLE"
  printf '\n## Project rules\n\n- Never edit vendor/: it is generated.\n' >> "$R/AGENTS.md"
  awk '/^  If `handoffs\/jarvis.conf` sets `JARVIS_LEAD_AGENT`/ { skip = 1 } !skip { print } /second Jarvis\.$/ { skip = 0 }' \
    "$R/CLAUDE.md" > "$R/CLAUDE.md.x" && mv "$R/CLAUDE.md.x" "$R/CLAUDE.md"
  drop_para "$R/handoffs/JARVIS.md" "**Jarvis on another agent**"
  echo '# an older brief template' > "$R/handoffs/briefs/TEMPLATE.md"
  commit "set up with jarvis 1.0"
}

if group "refusals (nothing written)"; then
F=$(fakes tmux); newrepo; before=$(snap); inst "$F" --yes
[ $RC = 1 ] && said "no agent CLI on PATH" && said "claude" && said "opencode" && [ "$(snap)" = "$before" ]; check "no agent CLI: refused, says what to install" $?
F=$(fakes claude codex); newrepo; before=$(snap); inst_on "$nojq" "$F" --yes
[ $RC = 1 ] && said "no host" && said "install jq for the headless host" && said "tmux 3.0" && said "superset" && [ "$(snap)" = "$before" ]; check "no terminal host and no jq: refused, says what to install" $?
inst_on "$nopy" "$F" --yes
[ $RC = 1 ] && said "no python3 on PATH: Jarvis needs python3 3.9 or newer" && [ "$(snap)" = "$before" ]; check "no python3: refused before writing, naming python3 3.9 (bin/jarvis's core needs it on every host)" $?
inst_on "$oldpy" "$F" --yes
[ $RC = 1 ] && said "python3 is 3.8; Jarvis needs 3.9 or newer" && [ "$(snap)" = "$before" ]; check "python3 3.8: refused before writing, naming the version" $?
inst_on "$deadpy" "$F" --yes
[ $RC = 1 ] && said "python3 is on PATH but doesn't run" && said "xcode-select --install" && [ "$(snap)" = "$before" ]; check "a python3 that doesn't run (no CLT): refused before writing" $?
F=$(fakes claude tmux); FAKE_TMUX_V=2.9 inst_on "$noperl" "$F" --yes
[ $RC = 1 ] && said "tmux 2.9 is too old" && said "install perl for the headless host" && [ "$(snap)" = "$before" ]; check "tmux older than 3.0 and no perl: refused, naming both" $?
F=$(fakes $ALL); inst_on "$nojq" "$F" --yes --host headless
[ $RC = 1 ] && said "--host headless needs python3, perl, jq" && said "(missing: jq)" && [ "$(snap)" = "$before" ]; check "--host headless without jq: refused before writing, inside a terminal host too" $?
inst_on "$nopy" "$F" --yes --host headless
[ $RC = 1 ] && said "no python3 on PATH" && [ "$(snap)" = "$before" ]; check "--host headless without python3: refused before writing" $?
F=$(fakes $ALL); newrepo "handoffs/JARVIS.md=# old"; before=$(snap); inst "$F" --yes
[ $RC = 1 ] && said "already set up; upgrade with install.sh --upgrade" && [ "$(snap)" = "$before" ]; check "handoffs/JARVIS.md exists: already set up" $?
newrepo "handoffs/OPEN.md=# old"; before=$(snap); inst "$F" --yes
[ $RC = 1 ] && said "already set up" && [ "$(snap)" = "$before" ]; check "an older Jarvis (handoffs/OPEN.md): already set up" $?
newrepo "CLAUDE.md=Run handoffs/bin/jarvis start"; before=$(snap); inst "$F" --yes
[ $RC = 1 ] && said "already set up" && [ "$(snap)" = "$before" ]; check "a CLAUDE.md naming handoffs/bin/jarvis: already set up" $?
for pair in "CLAUDE.md AGENTS.md" "AGENTS.md CLAUDE.md"; do
  link=${pair% *} file=${pair#* }
  newrepo "$file=# My rules"; ln -s "$file" "$R/$link"; before=$(snap); inst "$F" --yes
  [ $RC = 1 ] && said "$link is a symlink ($file)" && [ "$(snap)" = "$before" ] && [ -L "$R/$link" ] && [ "$(cat "$R/$file")" = "# My rules" ]
  check "$link a symlink to $file: refused before writing" $?
done
(cd "$R" && cp AGENTS.md AGENTS.md.new && mv AGENTS.md.new AGENTS.md); inst "$F" --yes
[ $RC = 0 ] && ! grep -q 'as a worker$' "$R/CLAUDE.md" && grep -q 'as a worker$' "$R/AGENTS.md"; check "…and set up once it is a file of its own, as the message says" $?
newrepo "sub/x=1"; before=$(snap); OUT=$(cd "$R/sub" && PATH="$F:$sys" "$BASH" "$INST" --yes </dev/null 2>&1); RC=$?
[ $RC = 1 ] && said "repo's root" && [ "$(snap)" = "$before" ]; check "run from a folder inside the repo: refused" $?
n=$((n + 1)); mkdir -p "$tmp/plain $n"; OUT=$(cd "$tmp/plain $n" && PATH="$F:$sys" "$BASH" "$INST" --yes </dev/null 2>&1); RC=$?
[ $RC = 1 ] && said "isn't a git repo" && [ -z "$(ls -A "$tmp/plain $n")" ]; check "not a git repo: refused" $?
newrepo; before=$(snap)
inst "$F" --yes --lead-model claude-FABLE-5; [ $RC = 1 ] && said "Fable never runs Jarvis" && [ "$(snap)" = "$before" ]; check "--lead-model with Fable in any case: refused" $?
inst "$F" --yes --lead opencode --lead-model anthropic/Fable-x; [ $RC = 1 ] && said "Fable never runs Jarvis" && [ "$(snap)" = "$before" ]; check "…behind a provider too" $?
inst "$F" --yes --lead opencode; [ $RC = 1 ] && said "--lead-model provider/model" && said "opencode models" && [ "$(snap)" = "$before" ]; check "opencode lead, no --lead-model, --yes: refused, names the flag" $?
inst "$F" --lead opencode; [ $RC = 1 ] && said "--lead-model" && [ "$(snap)" = "$before" ]; check "…and the same without --yes when stdin isn't a terminal" $?
inst "$F" --yes --lead opencode --lead-model big-pickle; [ $RC = 1 ] && said "provider/model" && [ "$(snap)" = "$before" ]; check "opencode model without a provider: refused" $?
inst "$F" --yes --lead-model "two words"; [ $RC = 1 ] && [ "$(snap)" = "$before" ]; check "a model id with a space: refused" $?
inst "$F" --yes --lead gemini; [ $RC = 2 ] && said "give claude, agy, codex or opencode" && [ "$(snap)" = "$before" ]; check "--lead gemini: bad argument (exit 2)" $?
inst "$F" --yes --host screen; [ $RC = 2 ] && [ "$(snap)" = "$before" ]; check "--host screen: bad argument (exit 2)" $?
inst "$F" --yes --frobnicate; [ $RC = 2 ] && said "unknown argument" && [ "$(snap)" = "$before" ]; check "an unknown flag: exit 2" $?
inst "$F" --yes --lead; [ $RC = 2 ] && said "needs a value" && [ "$(snap)" = "$before" ]; check "a flag without its value: exit 2" $?
inst "$F" --yes --workers claude,gemini; [ $RC = 1 ] && said "gemini" && [ "$(snap)" = "$before" ]; check "--workers with an unknown agent: refused" $?
inst "$F" --yes --checks ""; [ $RC = 1 ] && said "empty" && [ "$(snap)" = "$before" ]; check "--checks empty: refused" $?
inst "$F" --yes --checks "a
b"; [ $RC = 1 ] && said "one shell line" && [ "$(snap)" = "$before" ]; check "--checks over two lines: refused" $?
F2=$(fakes claude tmux)
inst "$F2" --yes --lead codex; [ $RC = 1 ] && said "codex isn't on PATH" && [ "$(snap)" = "$before" ]; check "--lead an agent that isn't installed: refused" $?
inst "$F2" --yes --host superset; [ $RC = 1 ] && said "isn't available" && [ "$(snap)" = "$before" ]; check "--host one that isn't installed: refused" $?
inst "$F2" --yes --workers claude,codex; [ $RC = 1 ] && said "codex isn't on PATH" && [ "$(snap)" = "$before" ]; check "--workers one that isn't installed: refused" $?
newrepo ".claude/settings.json={ not json"; before=$(snap); inst "$F" --yes
[ $RC = 1 ] && said "isn't a JSON object" && [ "$(snap)" = "$before" ]; check "an existing .claude/settings.json that isn't JSON: refused before writing" $?
newrepo '.claude/settings.json={"hooks":{"Stop":"not a list"}}'; before=$(snap); inst "$F" --yes
[ $RC = 1 ] && said "can't merge Jarvis's settings" && [ "$(snap)" = "$before" ]; check "a settings.json the merge can't read: refused before writing" $?
newrepo '.claude/settings.json={"model":"x"}'; before=$(snap); : > "$FAKE_LOG"
OUT=$(cd "$R" && PATH="$F:$nojq" "$BASH" "$INST" --yes </dev/null 2>&1); RC=$?
[ $RC = 1 ] && said "needs jq" && [ "$(snap)" = "$before" ]; check "an existing settings.json and no jq: refused before writing" $?
home_clean; check "no refusal wrote to the home folder" $?
fi

if group "defaults: every agent and host, stdin not a terminal, no --yes"; then
F=$(fakes $ALL); newrepo 'package.json={"scripts":{"test":"vitest run","dev":"vite"}}' "package-lock.json={}"
inst "$F"
check "exit 0" $RC
said "agents: claude codex agy opencode" && said "hosts:  superset ultron rex tmux headless"; check "prints the agents and hosts it found" $?
conf JARVIS_LEAD_AGENT=claude && grep -q '^JARVIS_LEAD_MODEL=claude-opus-5-5 ' "$R/handoffs/jarvis.conf" && conf JARVIS_HOST=superset; check "jarvis.conf: lead claude/claude-opus-5-5, host superset" $?
said "claude-opus-5-5 (recommended)"; check "the model is shown as recommended" $?
conf JARVIS_MAX_CLAUDE=unlimited && conf JARVIS_AMBER=50 && conf JARVIS_RED=75; check "jarvis.conf: the setup skill's defaults for the caps (unlimited) and bands" $?
said "- no cap on Claude sessions (JARVIS_MAX_CLAUDE=unlimited; a whole number opts into one)"; check "…and the summary says the caps are off by default" $?
grep -qF '`npm test`' "$R/CLAUDE.md" && grep -qF '`npm test`' "$R/AGENTS.md"; check "checks inferred from package.json: npm test, in CLAUDE.md and AGENTS.md" $?
! grep -rlE '\{\{[A-Z_]+\}\}' "$R" --exclude-dir=.git | grep -q .; check "no {{placeholder}} left anywhere" $?
grep -q '^# Working in repo [0-9]* as a worker' "$R/AGENTS.md" && grep -q '^# Jarvis in repo [0-9]*$' "$R/handoffs/JARVIS.md"; check "the project name is the folder's" $?
grep -qF '`package-lock.json`' "$R/handoffs/JARVIS.md" && grep -qF '`package.json`' "$R/AGENTS.md"; check "the lockfile is Jarvis-only, package.json is a shared file" $?
grep -q 'in a browser' "$R/handoffs/JARVIS.md"; check "a dev script means the user verifies in a browser" $?
grep -q '^install.sh set this repo up for workers on claude, codex, agy, opencode\.' "$R/handoffs/JARVIS.md"; check "JARVIS.md names every detected agent as a worker" $?
rc=0; for f in jarvis jarvis-lock.pl jarvis-headless.py jev.sh; do [ -x "$R/handoffs/bin/$f" ] || rc=1; done; check "handoffs/bin/jarvis, jarvis-lock.pl, jarvis-headless.py and jev.sh are executable" $rc
(cd "$TPL/handoffs" && find . -type f ! -name .DS_Store) | while IFS= read -r f; do [ -f "$R/handoffs/$f" ] || exit 1; done; check "every template file under handoffs/ is there, lib/ and the .gitkeeps included" $?
cmp -s "$TPL/handoffs/bin/lib/lead.sh" "$R/handoffs/bin/lib/lead.sh" && cmp -s "$TPL/handoffs/bin/jarvis" "$R/handoffs/bin/jarvis"; check "…copied unchanged" $?
rc=0; for f in jarvis-telemetry.py lib/telemetry.sh jarvis-usage.py jarvis-provider.py; do cmp -s "$TPL/handoffs/bin/$f" "$R/handoffs/bin/$f" || rc=1; done
check "…the telemetry and usage helpers too (jarvis-telemetry.py, lib/telemetry.sh, jarvis-usage.py, jarvis-provider.py)" $rc
[ ! -e "$R/handoffs/skills" ]; check "a Claude lead gets no handoffs/skills/ copy" $?
jq -S . "$TPL/.claude/settings.json" > "$tmp/want.json" && jq -S . "$R/.claude/settings.json" | cmp -s - "$tmp/want.json"; check ".claude/settings.json is the template (no file there before)" $?
cmp -s "$TPL/.claude/agents/scout.md" "$R/.claude/agents/scout.md" && cmp -s "$TPL/.claude/agents/diff-reviewer.md" "$R/.claude/agents/diff-reviewer.md"; check ".claude/agents/ copied" $?
rc=0; for l in handoffs/.jev/ handoffs/.jarvis/ handoffs/jarvis.local.conf 'handoffs/bin/**/__pycache__/'; do grep -qxF "$l" "$R/.gitignore" || rc=1; done; check ".gitignore has the three local paths and python's cache" $rc
said "you're Jarvis" && said "claude plugin install jarvis@jarvis"; check "next step: open Claude Code and say you're Jarvis" $?
only_listings; check "it called no agent CLI beyond tmux -V and opencode models" $?
home_clean; check "it wrote nothing to the home folder (user config untouched)" $?
no_paths; check "no local path in anything it wrote" $?
J > "$tmp/help" 2>&1; [ $? = 2 ] && grep -q 'jarvis lead' "$tmp/help" && ! grep -q 're-run jarvis:setup' "$tmp/help"; check "handoffs/bin/jarvis with no arguments loads every lib file and prints its help" $?
J lead --print > "$tmp/lp" 2>&1 && grep -q '^managed: ' "$tmp/lp" && grep -q 'command claude --settings' "$tmp/lp"; check "jarvis lead --print previews a managed Claude lead" $?
echo '{}' | J hook prompt > "$tmp/hp" 2>&1 && [ ! -s "$tmp/hp" ]; check "jarvis hook prompt: exit 0, prints nothing" $?
inst "$F" --yes; [ $RC = 1 ] && said "already set up"; check "a second run is refused" $?
fi

if group "--yes takes the same defaults"; then
F=$(fakes $ALL)
newrepo; inst "$F" --yes
[ $RC = 0 ] && conf JARVIS_LEAD_AGENT=claude && conf JARVIS_HOST=superset && grep -qF '`true`' "$R/CLAUDE.md" && said 'checks are `true`'; check "--yes: claude, superset; no test command, so checks true with a note" $?
grep -q 'the checks only' "$R/handoffs/JARVIS.md"; check "an empty repo: verification by the checks only" $?
fi

if group "headless host"; then
F=$(fakes claude codex); newrepo; inst "$F" --yes
[ $RC = 0 ] && conf JARVIS_HOST=headless && said "hosts:  headless"; check "no terminal host: headless, when python3, perl and jq are there" $?
[ -x "$R/handoffs/bin/jarvis-headless.py" ] && cmp -s "$TPL/handoffs/bin/jarvis-headless.py" "$R/handoffs/bin/jarvis-headless.py"; check "…jarvis-headless.py copied unchanged, executable" $?
said "Any plain terminal or ADE" && said "jarvis watch --ack <token>" && said "you're Jarvis"; check "…next step: Claude Code anywhere; the alerts wait in jarvis status" $?
only_listings && home_clean && no_paths; check "…no model called, home untouched, no local paths" $?
F=$(fakes claude tmux); newrepo; FAKE_TMUX_V=2.9 inst "$F" --yes
[ $RC = 0 ] && said "tmux 2.9 is too old" && conf JARVIS_HOST=headless; check "tmux older than 3.0: headless instead" $?
F=$(fakes $ALL); newrepo; inst "$F" --yes --host headless
[ $RC = 0 ] && conf JARVIS_HOST=headless && conf JARVIS_LEAD_AGENT=claude; check "--host headless wins inside a terminal host; claude stays the lead" $?
F=$(fakes codex tmux); newrepo; inst "$F" --yes --host headless
[ $RC = 0 ] && conf JARVIS_HOST=headless && said "in a plain terminal in this repo's root, run handoffs/bin/jarvis lead" \
  && said "follow handoffs/JARVIS.md and the jarvis:run skill"; check "codex lead on headless: jarvis lead in a plain terminal, or an ADE" $?
only_listings && home_clean && no_paths; check "…no model called, home untouched, no local paths" $?
fi

if group "codex lead (no claude)"; then
F=$(fakes codex agy opencode ultron tmux); newrepo "go.mod=module x"
inst "$F" --yes
[ $RC = 0 ] && conf JARVIS_LEAD_AGENT=codex && grep -q '^JARVIS_LEAD_MODEL=gpt-6.3-astra ' "$R/handoffs/jarvis.conf" && conf JARVIS_HOST=ultron; check "no claude: lead codex/gpt-6.3-astra, host ultron before tmux" $?
grep -qF '`go test ./...`' "$R/CLAUDE.md"; check "checks inferred from go.mod: go test ./..." $?
[ ! -e "$R/.claude" ] && [ -f "$R/CLAUDE.md" ]; check "no .claude/ without claude (CLAUDE.md still written)" $?
cmp -s "$root/plugins/jarvis/skills/run/SKILL.md" "$R/handoffs/skills/jarvis-run/SKILL.md" \
  && diff -r "$root/plugins/jarvis/skills/run/references" "$R/handoffs/skills/jarvis-run/references" >/dev/null; check "the run skill copied to handoffs/skills/jarvis-run/ (SKILL.md, references/)" $?
said "handoffs/bin/jarvis lead" && said "Ultron session" && said "trust this folder"; check "next step: jarvis lead, on its host" $?
only_listings && home_clean && no_paths; check "no model called, home untouched, no local paths" $?
J lead --print > "$tmp/lp" 2>&1; check "jarvis lead --print accepts the codex setup" $?
grep -q 'gpt-6.3-astra' "$tmp/lp" && grep -q 'You are Jarvis, on codex' "$tmp/lp" && grep -q 'handoffs/skills/jarvis-run/SKILL.md' "$tmp/lp"; check "…its model, its role prompt and the skill copy" $?
fi

if group "agy lead"; then
F=$(fakes agy tmux); newrepo "Cargo.toml=[package]"
inst "$F" --yes
[ $RC = 0 ] && conf JARVIS_LEAD_AGENT=agy && grep -q '^JARVIS_LEAD_MODEL=gemini-4-neon-high ' "$R/handoffs/jarvis.conf" && conf JARVIS_HOST=tmux; check "agy only: lead agy/gemini-4-neon-high, host tmux" $?
said "gemini-4-neon-high (recommended)"; check "the model is shown as recommended" $?
said "agy plugin install $root/plugins/jarvis" && ! grep -q 'plugin install' "$FAKE_LOG"; check "prints agy plugin install <the plugin folder>, doesn't run it" $?
grep -qF '`cargo test`' "$R/AGENTS.md"; check "checks inferred from Cargo.toml: cargo test" $?
[ ! -e "$R/handoffs/skills" ] && [ ! -e "$R/.claude" ]; check "no skill copy (agy reads the plugin) and no .claude/" $?
only_listings && home_clean && no_paths; check "no model called, home untouched, no local paths" $?
J lead --print > "$tmp/lp" 2>&1 && grep -q 'JARVIS_MODEL=gemini-4-neon-high' "$tmp/lp" && grep -q 'You are Jarvis, on agy' "$tmp/lp"; check "jarvis lead --print accepts the agy setup" $?
fi

if group "opencode lead"; then
F=$(fakes opencode tmux); newrepo "pyproject.toml=[tool.pytest.ini_options]"
inst "$F" --yes --lead-model opencode/big-pickle
[ $RC = 0 ] && conf JARVIS_LEAD_AGENT=opencode && grep -q '^JARVIS_LEAD_MODEL=opencode/big-pickle ' "$R/handoffs/jarvis.conf"; check "--lead-model opencode/big-pickle with --yes: written" $?
grep -qF '`pytest`' "$R/CLAUDE.md"; check "checks inferred from pyproject.toml: pytest" $?
[ -s "$R/handoffs/skills/jarvis-run/SKILL.md" ]; check "the run skill copied for an opencode lead" $?
J lead --print > "$tmp/lp" 2>&1 && grep -q 'opencode/big-pickle' "$tmp/lp"; check "jarvis lead --print accepts the opencode setup" $?
fi

if group "flags"; then
F=$(fakes $ALL); newrepo "Makefile=test:"
inst "$F" --lead=codex --workers codex,claude,codex --host tmux --checks 'make check && echo "a/b" | grep -q a\1' --yes
[ $RC = 0 ] && conf JARVIS_LEAD_AGENT=codex && conf JARVIS_HOST=tmux; check "--lead=codex --host tmux" $?
grep -qF '`make check && echo "a/b" | grep -q a\1`' "$R/CLAUDE.md" && grep -qF '`make check && echo "a/b" | grep -q a\1`' "$R/AGENTS.md"; check "--checks verbatim, & / \\ and quotes kept" $?
grep -q 'workers on codex, claude\.' "$R/handoffs/JARVIS.md"; check "--workers in order, deduplicated" $?
[ -f "$R/.claude/settings.json" ] && [ -s "$R/handoffs/skills/jarvis-run/SKILL.md" ]; check "claude installed: .claude/ written for a codex lead too, beside the skill copy" $?
newrepo "Makefile=test:"; inst "$F" --yes --host ultron --lead agy --lead-model gemini-4-neon-low
[ $RC = 0 ] && conf JARVIS_HOST=ultron && grep -q '^JARVIS_LEAD_MODEL=gemini-4-neon-low ' "$R/handoffs/jarvis.conf" && grep -qF '`make test`' "$R/CLAUDE.md"; check "--host ultron, --lead-model for agy; checks from the Makefile: make test" $?
newrepo "Makefile=test:"; inst "$F" --yes --host rex
[ $RC = 0 ] && conf JARVIS_HOST=rex && said "In Rex:"; check "--host rex writes JARVIS_HOST=rex and prints Rex start instructions" $?
newrepo 'package.json={"scripts":{"test":"echo \"Error: no test specified\" && exit 1"}}' "pnpm-lock.yaml=x"
inst "$F" --yes; grep -qF '`true`' "$R/CLAUDE.md"; check "npm's placeholder test script isn't a check" $?
newrepo 'package.json={"scripts":{"test":"vitest"}}' "pnpm-lock.yaml=x"
inst "$F" --yes; grep -qF '`pnpm test`' "$R/CLAUDE.md"; check "a pnpm lockfile: pnpm test" $?
fi

if group "merging into what's there"; then
F=$(fakes $ALL)
cat > "$tmp/user.json" <<'EOF'
{
  "model": "opus",
  "env": {"CLAUDE_CODE_SUBAGENT_MODEL": "haiku", "MINE": "1"},
  "permissions": {"allow": ["Bash(ls)", "Bash(handoffs/bin/jarvis *)", "Bash(./handoffs/bin/jarvis usage *)"], "deny": ["Bash(rm -rf *)"]},
  "hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "my-hook"},
                                    {"type": "command", "command": "\"$CLAUDE_PROJECT_DIR\"/handoffs/bin/jarvis hook prompt", "timeout": 10}]}],
    "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "bash-guard"}]}]
  },
  "statusLine": {"type": "command", "command": "my-status --say 'hi'"},
  "enabledPlugins": {"x@y": true}
}
EOF
newrepo "CLAUDE.md=# My rules" "AGENTS.md=# Agents: be nice" ".gitignore=node_modules" ".claude/agents/scout.md=my scout"
cp "$tmp/user.json" "$R/.claude/settings.json"
inst "$F" --yes
s="$R/.claude/settings.json"
[ $RC = 0 ]; check "exit 0" $?
jq -e '.model == "opus" and .env.MINE == "1" and .env.CLAUDE_CODE_SUBAGENT_MODEL == "haiku" and .env.ENABLE_STOP_REVIEW == "0" and .enabledPlugins["x@y"] == true' "$s" >/dev/null; check "the user's keys kept; their env values win; Jarvis's env added" $?
jq -e '.permissions.deny == ["Bash(rm -rf *)"] and (.permissions.allow | index("Bash(ls)")) != null
       and (.permissions.allow | map(select(. == "Bash(handoffs/bin/jarvis *)" or . == "Bash(./handoffs/bin/jarvis usage *)")) | length) == 0' "$s" >/dev/null; check "deny and the user's allow rules kept; the broad and retired jarvis rules gone" $?
jq -e --slurpfile t "$TPL/.claude/settings.json" '($t[0].permissions.allow - .permissions.allow) == [] and (.permissions.allow | length) == (.permissions.allow | unique | length)' "$s" >/dev/null; check "every reviewed allow rule added, none twice" $?
jq -e '[.hooks.UserPromptSubmit[].hooks[].command] | (index("my-hook") != null) and (map(select(endswith("jarvis hook prompt"))) | length) == 1 and (map(select(endswith("jarvis hook event working"))) | length) == 1' "$s" >/dev/null; check "UserPromptSubmit: the user's hook kept, Jarvis's two there once each" $?
jq -e '(.hooks.PreToolUse | length) == 2 and .hooks.PreToolUse[0].matcher == "Bash" and .hooks.PreToolUse[1].matcher == "Agent|Task|Edit|Write|MultiEdit|Bash"' "$s" >/dev/null; check "PreToolUse: the Fable and Vision guard appended as its own matcher, Bash in it" $?
jq -e '.hooks.Stop and .hooks.Notification and .hooks.SessionEnd' "$s" >/dev/null; check "Stop, Notification and SessionEnd added" $?
jq -e --slurpfile t "$TPL/.claude/settings.json" '.statusLine == $t[0].statusLine' "$s" >/dev/null; check "statusLine is the tap" $?
v=$(cd "$R" && sh -c '. handoffs/jarvis.conf; printf %s "$JARVIS_STATUSLINE_CMD"'); [ "$v" = "my-status --say 'hi'" ]; check "the old statusline goes to JARVIS_STATUSLINE_CMD, quotes intact" $?
[ "$(head -n 1 "$R/CLAUDE.md")" = "# My rules" ] && grep -q '^# Working in repo' "$R/CLAUDE.md" && [ "$(head -n 1 "$R/AGENTS.md")" = "# Agents: be nice" ] && grep -q 'as a worker$' "$R/AGENTS.md"; check "existing CLAUDE.md and AGENTS.md kept, Jarvis's part appended" $?
said "appended Jarvis's part to your CLAUDE.md"; check "…and it says so" $?
[ "$(cat "$R/.claude/agents/scout.md")" = "my scout" ] && said "kept your .claude/agents/scout.md" && [ -f "$R/.claude/agents/diff-reviewer.md" ]; check "an existing agent of the same name is left alone, and named" $?
[ "$(head -n 1 "$R/.gitignore")" = node_modules ] && [ "$(grep -c . "$R/.gitignore")" = 5 ]; check ".gitignore: its line kept, four added on lines of their own" $?
fi

if group "--upgrade"; then
F=$(fakes claude agy codex opencode tmux)

oldrepo "$F"; grep -q 'you are always a worker' "$R/AGENTS.md" && ! grep -q 'JARVIS_LEAD_AGENT' "$R/CLAUDE.md" \
  && ! grep -q 'Jarvis on another agent' "$R/handoffs/JARVIS.md" && [ -z "$(git_list)" ]; check "the old-layout fixture looks like 1.0, committed" $?
cp "$R/AGENTS.md" "$tmp/agents.before"
inst "$F" --upgrade --lead agy
[ $RC = 0 ]; check "old layout, --upgrade --lead agy: exit 0" $?
diff -r "$TPL/handoffs/bin/lib" "$R/handoffs/bin/lib" >/dev/null; check "handoffs/bin/lib/ replaced whole (lead.sh, jarvis_core/models.py back; the retired module gone)" $?
cmp -s "$TPL/handoffs/bin/jarvis" "$R/handoffs/bin/jarvis" && [ -x "$R/handoffs/bin/jarvis" ] && cmp -s "$TPL/handoffs/bin/lead-opencode.mjs" "$R/handoffs/bin/lead-opencode.mjs" \
  && [ -x "$R/handoffs/bin/jarvis-lock.pl" ] && [ -x "$R/handoffs/bin/jev.sh" ]; check "bin/jarvis and lead-opencode.mjs copied, modes kept" $?
cmp -s "$TPL/handoffs/bin/jarvis-headless.py" "$R/handoffs/bin/jarvis-headless.py" && [ -x "$R/handoffs/bin/jarvis-headless.py" ] \
  && said 'handoffs/bin/jarvis-headless.py — created'; check "jarvis-headless.py added, executable; the host stays tmux" $?
rc=0; for f in jarvis-telemetry.py lib/telemetry.sh jarvis-usage.py jarvis-provider.py; do cmp -s "$TPL/handoffs/bin/$f" "$R/handoffs/bin/$f" && said "handoffs/bin/$f — created" || rc=1; done
check "the telemetry and usage helpers added unchanged (jarvis-telemetry.py, lib/telemetry.sh, jarvis-usage.py, jarvis-provider.py)" $rc
[ "$(cat "$R/handoffs/bin/hosts/mine.sh")" = '# my host' ]; check "handoffs/bin/hosts/ left alone" $?
conf JARVIS_MAX_CLAUDE=5 && conf JARVIS_MAX_OPUS=1 && conf JARVIS_AMBER=40 && conf JARVIS_RED=70 && conf JARVIS_IDLE_MIN=30 && conf JARVIS_HOST=tmux \
  && conf 'JARVIS_LOCK_e2e="host 2"   # our own suite' && conf '# JARVIS_PENDING_SEC=180       # a spawn holds its slot this long'; check "jarvis.conf: every value of its own kept, as it was" $?
rc=0; for k in $(sed -n 's/^\(# \)\{0,1\}\(JARVIS_[A-Za-z0-9_]*\)=.*/\2/p' "$TPL/handoffs/jarvis.conf" | sort -u); do
  grep -qE "^(# )?$k=" "$R/handoffs/jarvis.conf" || { echo "    missing $k"; rc=1; }
done; check "…and every key of the template's is there now" $rc
[ "$(grep -c '^JARVIS_MAX_CLAUDE=' "$R/handoffs/jarvis.conf")" = 1 ] && [ "$(grep -cE '^(# )?JARVIS_ACTIVE_MIN=' "$R/handoffs/jarvis.conf")" = 1 ] \
  && grep -q '^# JARVIS_SPAWN_WAIT=120' "$R/handoffs/jarvis.conf" && grep -q '^# JARVIS_TIER_top_claude=' "$R/handoffs/jarvis.conf"; check "…none twice: a block it had in part gets only its missing keys" $?
conf JARVIS_LEAD_AGENT=agy && grep -q '^JARVIS_LEAD_MODEL=gemini-4-neon-high ' "$R/handoffs/jarvis.conf" && conf "JARVIS_PLUGIN_VERSION=$VER"; check "--lead agy: lead agy/gemini-4-neon-high, and the version marker $VER" $?
v=$(cd "$R" && sh -c '. handoffs/jarvis.conf; printf "%s %s %s" "$JARVIS_MAX_CLAUDE" "$JARVIS_LEAD_AGENT" "$JARVIS_LOCK_e2e"'); [ "$v" = "5 agy host 2" ]; check "…and it still sources as shell" $?
grep -qF -- "$(sed -n 4p "$TPL/AGENTS.md")" "$R/AGENTS.md" && ! grep -q 'you are always a worker' "$R/AGENTS.md" \
  && grep -q '^- Never edit vendor/: it is generated\.$' "$R/AGENTS.md" && [ "$(grep -c '^This repo runs the Jarvis workflow' "$R/AGENTS.md")" = 1 ]; check "AGENTS.md: the role paragraph is the template's now; the project rule kept" $?
swap_para "$tmp/agents.before" "This repo runs the Jarvis workflow." "$(blk "$TPL/AGENTS.md" agents-role | unmark /dev/stdin)"
unmark "$R/AGENTS.md" | cmp -s "$tmp/agents.before" -; check "…and nothing else in it changed but the marker lines" $?
same_blocks AGENTS.md agents-role agents-budget-lock && same_blocks CLAUDE.md claude-lead-note \
  && same_blocks handoffs/JARVIS.md jarvis-merge-gate jarvis-team-mode jarvis-loop jarvis-budget-rules; check "every block of AGENTS.md, CLAUDE.md and JARVIS.md is the template's now, between its markers" $?
said "\"## The loop\" section is the template's now" && said "\"## Budget rules\" section is the template's now"; check "…and the two replaced JARVIS.md sections are named" $?
awk '/then run `handoffs\/bin\/jarvis start`\.$/ { getline; exit !/^  <!-- jarvis:begin claude-lead-note -->$/ } END { }' "$R/CLAUDE.md" && same_blocks CLAUDE.md claude-lead-note; check "CLAUDE.md: the non-Claude-lead sentence after jarvis start, in its block" $?
awk '/\*\*Jarvis on another agent\*\*/ { p = NR } /^## Budget rules/ { b = NR } END { exit !(p && b && p < b) }' "$R/handoffs/JARVIS.md"; check "JARVIS.md: the Jarvis-on-another-agent paragraph, before ## Budget rules" $?
[ -z "$(cd "$R" && git diff --stat -- handoffs/briefs/TEMPLATE.md)" ] && hand_list | grep -q 'handoffs/briefs/TEMPLATE.md differs'; check "an older brief template: kept, and listed to do by hand" $?
[ "$(changed_list)" = "$(git_list)" ] && [ -n "$(git_list)" ]; check "the file list it prints is exactly what git status shows" $?
changed_list | grep -qx 'handoffs/bin/lib/retired.sh' && said 'handoffs/bin/lib/retired.sh — deleted' && said 'handoffs/bin/jarvis-ui.py — deleted' && [ ! -e "$R/handoffs/bin/jarvis-ui.py" ] \
  && said 'handoffs/bin/jarvis-worktree.py — deleted' && [ ! -e "$R/handoffs/bin/jarvis-worktree.py" ] && said 'handoffs/bin/lib/lead.sh — created'; check "…each marked created, modified or deleted" $?
said "agy plugin install $root/plugins/jarvis" && ! grep -q 'plugin install' "$FAKE_LOG"; check "prints agy plugin install, doesn't run it" $?
lead_line | grep -q '^jarvis: agy/gemini-4-neon-high'; check "ends with jarvis status's line: agy/gemini-4-neon-high" $?
! printf '%s\n' "$OUT" | grep '^jarvis: ' | grep -qv '^jarvis: agy/\|idle unknown'; check "…and no config error on it" $?
[ ! -e "$R/handoffs/skills" ]; check "no run-skill copy for an agy lead" $?
! grep -qE '^(claude|codex|agy|opencode) ' "$FAKE_LOG"; check "no agent CLI was run" $?
home_clean && no_paths; check "home untouched, no local paths written" $?
J lead --print > "$tmp/lp" 2>&1 && grep -q 'You are Jarvis, on agy' "$tmp/lp"; check "jarvis lead --print accepts the upgraded repo" $?
[ "$(git -C "$R" log --oneline | wc -l | tr -d ' ')" = 1 ]; check "nothing committed" $?
commit "upgraded"; before=$(sums); inst "$F" --upgrade --lead agy
[ $RC = 0 ] && said "changed: nothing" && [ "$(sums)" = "$before" ] && [ -z "$(git_list)" ]; check "a second run changes nothing" $?

newrepo "Makefile=test:"; inst "$F" --yes --host tmux; commit "fresh"
grep -q "^JARVIS_PLUGIN_VERSION=$VER\$" "$R/handoffs/jarvis.conf"; check "a fresh install writes the version marker too" $?
before=$(sums); inst "$F" --upgrade
[ $RC = 0 ] && said "changed: nothing" && [ "$(sums)" = "$before" ] && [ -z "$(git_list)" ]; check "current layout (a fresh install), --upgrade: a no-op" $?
hand_list | grep -qx -- '- nothing' && lead_line | grep -q '^jarvis: claude'; check "…nothing to do by hand; the last line says Claude is Jarvis" $?
inst "$F" --upgrade --lead codex
[ $RC = 0 ] && conf JARVIS_LEAD_AGENT=codex && grep -q '^JARVIS_LEAD_MODEL=gpt-6.3-astra ' "$R/handoffs/jarvis.conf" \
  && diff -r "$root/plugins/jarvis/skills/run" "$R/handoffs/skills/jarvis-run" >/dev/null; check "--lead codex: lead codex/gpt-6.3-astra, the run skill copied" $?
[ "$(changed_list)" = "$(git_list)" ] && lead_line | grep -q '^jarvis: codex/gpt-6.3-astra'; check "…the list exact, the jarvis: line codex's" $?
commit "codex"; echo '# stale' > "$R/handoffs/skills/jarvis-run/references/gone.md"; commit "a stale skill file"
inst "$F" --upgrade; [ $RC = 0 ] && [ ! -e "$R/handoffs/skills/jarvis-run/references/gone.md" ] && said 'gone.md — deleted'; check "a later upgrade keeps the skill copy matching the plugin" $?
commit "x"; echo finder > "$R/handoffs/skills/jarvis-run/.DS_Store"; git -C "$R" add -f handoffs/skills/jarvis-run/.DS_Store; commit "a Finder file"
inst "$F" --upgrade; [ $RC = 0 ] && said "changed: nothing" && [ -f "$R/handoffs/skills/jarvis-run/.DS_Store" ]; check "a .DS_Store is no change, and isn't deleted" $?
inst "$F" --upgrade --lead opencode --lead-model opencode/big-pickle
[ $RC = 0 ] && conf JARVIS_LEAD_AGENT=opencode && grep -q '^JARVIS_LEAD_MODEL=opencode/big-pickle ' "$R/handoffs/jarvis.conf"; check "--lead opencode --lead-model provider/model" $?

commit "opencode"; printf '%s\n' JARVIS_MODELS_REFRESH_H=1 JARVIS_AGY_QUOTA_REFRESH_MIN=1 >> "$R/handoffs/jarvis.conf"; commit "refresh often"
inst "$F" --upgrade; sleep 2
[ $RC = 0 ] && ! grep -qE '^(claude|codex|agy|opencode) ' "$FAKE_LOG" && home_clean; check "refresh hours set in jarvis.conf: its status still runs no agent CLI" $?

oldrepo "$F"; mkdir -p "$tmp/wts"; git -C "$R" worktree add -q --detach "$tmp/wts/r-1/w1"
OUT=$(JARVIS_WORKTREE_DIR="$tmp/wts"; export JARVIS_WORKTREE_DIR; inst "$F" --upgrade; printf '%s\nrc=%s\n' "$OUT" "$RC")
said "rc=0" && hand_list | grep -q "a worker worktree is still here.*wts/r-1/w1" && [ -f "$tmp/wts/r-1/w1/AGENTS.md" ]; check "a worker worktree 1.5 kept: named, to remove by hand" $?

newrepo "Makefile=test:"; inst "$F" --yes --host headless; chmod -x "$R/handoffs/bin/jarvis-headless.py"; commit "headless, mode lost"
inst "$F" --upgrade
[ $RC = 0 ] && conf JARVIS_HOST=headless && [ -x "$R/handoffs/bin/jarvis-headless.py" ] && said 'handoffs/bin/jarvis-headless.py — modified'; check "a headless repo: the host kept, jarvis-headless.py made executable again" $?

oldrepo "$F"; rm "$R/handoffs/bin/jev.sh"; commit "no Jev"; inst "$F" --upgrade
[ $RC = 0 ] && [ ! -e "$R/handoffs/bin/jev.sh" ] && said "jev.sh isn't there"; check "a repo set up without Jev doesn't get jev.sh" $?
fi

if group "--upgrade: GitHub PR polling reaches a repo set up before it"; then
F=$(fakes claude agy codex opencode tmux)
PR_KEYS="JARVIS_GH_BIN JARVIS_PR_REPO JARVIS_PR_WARM_SEC JARVIS_PR_COLD_SEC JARVIS_PR_AMBER_MIN JARVIS_PR_IGNORE_AUTHORS"
# prrepo [jarvis.conf lines…]: oldrepo without the poller's modules or its docs, those lines added to its
# jarvis.conf, a jarvis.local.conf of its own and a watcher's queued PR alerts in handoffs/.jarvis/
prrepo() {
  local l
  oldrepo "$F" || return 1
  rm -f "$R/handoffs/bin/lib/jarvis_core/pr_watch.py" "$R/handoffs/bin/lib/jarvis_core/watch_pending.py"
  for l; do printf '%s\n' "$l" >> "$R/handoffs/jarvis.conf"; done
  printf 'JARVIS_PR_POLL_MIN=3\nJARVIS_MAX_CLAUDE=2\n' > "$R/handoffs/jarvis.local.conf"
  mkdir -p "$R/handoffs/.jarvis"
  printf 'opened: 1765000000\nkinds: handoff pr-comment\nevents:  handoff a.md; PR github.com/octo/app#42 comments: 1 change (latest id 123, rev 12ab34cd);\nnojarvis: \ntold: \npr_meta: {"schema":1,"items":[]}\n' \
    > "$R/handoffs/.jarvis/watch.pending"
  printf '{"schema":1,"repo":"github.com/octo/app","outbox":[{"id":"x","seq":1}]}\n' > "$R/handoffs/.jarvis/pr-state.json"
  commit "before PR polling"
  cp "$R/handoffs/jarvis.local.conf" "$tmp/local.before"
  cp "$R/handoffs/.jarvis/watch.pending" "$tmp/pending.before"; cp "$R/handoffs/.jarvis/pr-state.json" "$tmp/prstate.before"
}
alerts_kept() { cmp -s "$tmp/pending.before" "$R/handoffs/.jarvis/watch.pending" && cmp -s "$tmp/prstate.before" "$R/handoffs/.jarvis/pr-state.json"; }
prconf() { (cd "$R" && sh -c '. handoffs/jarvis.conf; printf "%s|%s" "$JARVIS_PR_POLL_MIN" "$JARVIS_GH_BIN"'); }
prrepo; inst "$F" --upgrade --lead codex
[ $RC = 0 ] && [ "$(grep -c '^JARVIS_PR_POLL_MIN=' "$R/handoffs/jarvis.conf")" = 1 ] && conf 'JARVIS_PR_POLL_MIN=0             # minutes between polls (5 is a good start); 0 = off' \
  && [ "$(prconf)" = "0|" ]; check "no PR block: the template's appended, polling off" $?
rc=0; for k in $PR_KEYS; do [ "$(grep -cE "^# $k=" "$R/handoffs/jarvis.conf")" = 1 ] || { echo "    $k"; rc=1; }; done
check "…each of its other keys once, commented" $rc
cmp -s "$tmp/local.before" "$R/handoffs/jarvis.local.conf"; check "jarvis.local.conf untouched" $?
alerts_kept; check "the queued PR alerts (watch.pending with pr_meta, the PR outbox) kept as they were" $?
cmp -s "$TPL/handoffs/bin/lib/jarvis_core/pr_watch.py" "$R/handoffs/bin/lib/jarvis_core/pr_watch.py" \
  && cmp -s "$TPL/handoffs/bin/lib/jarvis_core/watch_pending.py" "$R/handoffs/bin/lib/jarvis_core/watch_pending.py" \
  && said 'handoffs/bin/lib/jarvis_core/pr_watch.py — created' && said 'handoffs/bin/lib/jarvis_core/watch_pending.py — created'; check "pr_watch.py and watch_pending.py copied into lib" $?
cmp -s "$root/plugins/jarvis/skills/run/references/pr-watching.md" "$R/handoffs/skills/jarvis-run/references/pr-watching.md"; check "references/pr-watching.md copied with the run skill" $?
commit "upgraded"; before=$(sums); inst "$F" --upgrade
[ $RC = 0 ] && said "changed: nothing" && [ "$(sums)" = "$before" ] && [ -z "$(git_list)" ] && alerts_kept \
  && [ "$(grep -c 'JARVIS_PR_WARM_SEC=' "$R/handoffs/jarvis.conf")" = 1 ]; check "a second upgrade changes nothing: no second PR block, alerts kept" $?

prrepo 'JARVIS_PR_POLL_MIN=0'; inst "$F" --upgrade
[ $RC = 0 ] && [ "$(grep -c '^JARVIS_PR_POLL_MIN=' "$R/handoffs/jarvis.conf")" = 1 ] && conf 'JARVIS_PR_POLL_MIN=0' && [ "$(prconf)" = "0|" ] \
  && grep -q '^# JARVIS_PR_WARM_SEC=60 ' "$R/handoffs/jarvis.conf"; check "an explicit JARVIS_PR_POLL_MIN=0 kept, once; the block's missing keys added" $?
prrepo 'JARVIS_PR_POLL_MIN=7   # ours' 'JARVIS_GH_BIN=/opt/gh/bin/gh'; inst "$F" --upgrade
[ $RC = 0 ] && conf 'JARVIS_PR_POLL_MIN=7   # ours' && conf 'JARVIS_GH_BIN=/opt/gh/bin/gh' && [ "$(prconf)" = "7|/opt/gh/bin/gh" ] \
  && [ "$(grep -cE '^(# )?JARVIS_(PR_POLL_MIN|GH_BIN)=' "$R/handoffs/jarvis.conf")" = 2 ] && cmp -s "$tmp/local.before" "$R/handoffs/jarvis.local.conf"; check "a custom interval and gh binary kept, neither added again; jarvis.local.conf untouched" $?
fi

if group "--upgrade from 1.4: Vision's Bash matcher and keys, the repo's own settings kept (AT14)"; then
F=$(fakes claude agy codex opencode tmux)
JM='Agent|Task|Edit|Write|MultiEdit'   # 1.4.1's matcher for jarvis hook pretool
# v141repo <fakes> [matcher]: a fresh install made to look like one set up with jarvis 1.4.1
# and since used: the pretool group's matcher [matcher] (1.4.1's), between two hooks of the
# user's own; settings, jarvis.conf values, handoffs, briefs and OPEN.md lines of its own;
# no Vision keys in jarvis.conf
v141repo() {
  newrepo "Makefile=test:"; inst "$1" --yes --host tmux || return 1
  jq --arg m "${2:-$JM}" '.model = "opus" | .env.MINE = "1" | .permissions.allow += ["Bash(ls)"]
    | .hooks.PreToolUse = [{matcher: "Bash", hooks: [{type: "command", command: "bash-guard"}]}]
        + [.hooks.PreToolUse[] | .matcher = $m]
        + [{matcher: "Write", hooks: [{type: "command", command: "write-guard", timeout: 5}]}]' \
    "$R/.claude/settings.json" > "$tmp/s.json" && mv "$tmp/s.json" "$R/.claude/settings.json"
  awk 'BEGIN { RS = ""; ORS = "\n\n" } !/JARVIS_VISION/' "$R/handoffs/jarvis.conf" \
    | sed -e 's/^JARVIS_MAX_CLAUDE=unlimited/JARVIS_MAX_CLAUDE=3/' -e 's/^JARVIS_AMBER=50/JARVIS_AMBER=45/' \
          -e 's/^JARVIS_PLUGIN_VERSION=.*/JARVIS_PLUGIN_VERSION=1.4.1/' > "$tmp/c.conf"
  printf 'JARVIS_LOCK_e2e="host 2"   # our own suite\n' >> "$tmp/c.conf"; mv "$tmp/c.conf" "$R/handoffs/jarvis.conf"
  printf '# Ship the logo\nstatus: done\n' > "$R/handoffs/2026-12-01-1200-logo.md"
  printf '# Ship the logo\nworker: claude\n' > "$R/handoffs/briefs/2026-12-01-1100-logo.md"
  printf '# merged note\n' > "$R/handoffs/merged/2026-11-30-0900-old.md"
  printf -- '- 2026-12-01 · decide the logo colour\n' >> "$R/handoffs/OPEN.md"
  commit "set up with jarvis 1.4.1, then used"
}
pre() { jq -c '[.hooks.PreToolUse[] | {m: .matcher, c: [.hooks[].command]}]' "$R/.claude/settings.json"; }
kept() { (cd "$R" && find AGENTS.md CLAUDE.md handoffs/JARVIS.md handoffs/OPEN.md handoffs/briefs handoffs/merged handoffs/log handoffs/*.md -type f 2>/dev/null | LC_ALL=C sort | xargs cksum) }
FV=$(fakes claude tmux vision)
v141repo "$FV"; ! grep -q JARVIS_VISION "$R/handoffs/jarvis.conf" && [ "$(jq -r '.hooks.PreToolUse[1].matcher' "$R/.claude/settings.json")" = "$JM" ] && [ -z "$(git_list)" ]
check "the 1.4.1 fixture: no Vision keys, the old matcher, committed" $?
s0=$(jq -S 'del(.hooks.PreToolUse)' "$R/.claude/settings.json"); p0=$(pre); k0=$(kept); h0=$(git -C "$R" rev-parse HEAD)
g0=$(git -C "$R" config --local --list; ls "$R/.git/hooks")
inst "$FV" --upgrade
[ $RC = 0 ]; check "--upgrade: exit 0" $?
[ "$(jq -r '.hooks.PreToolUse[1].matcher' "$R/.claude/settings.json")" = "$JM|Bash" ]; check "(a) the pretool group's matcher widened: $JM|Bash" $?
[ "$(pre)" = "$(printf '%s\n' "$p0" | jq -c '.[1].m += "|Bash"')" ]; check "(b) the user's Bash and Write groups untouched, the pretool group's hooks too" $?
[ "$(jq -S 'del(.hooks.PreToolUse)' "$R/.claude/settings.json")" = "$s0" ]; check "(e) every other setting as it was (model, env, permissions, other hooks, statusline)" $?
conf JARVIS_MAX_CLAUDE=3 && conf JARVIS_AMBER=45 && conf 'JARVIS_LOCK_e2e="host 2"   # our own suite' && conf "JARVIS_PLUGIN_VERSION=$VER"; check "(d) jarvis.conf: its own values kept, the version marker $VER" $?
rc=0; for k in JARVIS_VISION JARVIS_VISION_RECALL JARVIS_VISION_RECALL_TOKENS JARVIS_VISION_BIN; do
  [ "$(grep -cE "^# $k=" "$R/handoffs/jarvis.conf")" = 1 ] || { echo "    $k"; rc=1; }
done; check "(d) …the commented Vision block appended, each key once" $rc
! grep -qE '^[[:space:]]*(export[[:space:]]+)?JARVIS_VISION[A-Z_]*=' "$R/handoffs/jarvis.conf" \
  && v=$(cd "$R" && sh -c '. handoffs/jarvis.conf; printf %s "${JARVIS_VISION-unset}"') && [ "$v" = unset ]; check "Vision stays off: no JARVIS_VISION line set, the conf sources without one" $?
! grep -q '^vision' "$FAKE_LOG" && [ -z "$(find "$R" -name vision -not -path '*/.git/*' -type f)" ]; check "no vision binary called or installed" $?
[ "$(kept)" = "$k0" ]; check "(e) handoffs, briefs, merged notes, OPEN.md, JARVIS.md, CLAUDE.md, AGENTS.md: byte for byte" $?
[ "$(git -C "$R" rev-parse HEAD)" = "$h0" ] && [ "$(git -C "$R" config --local --list; ls "$R/.git/hooks")" = "$g0" ]; check "(e) git: nothing committed, no git config or hook changed" $?
[ "$(changed_list)" = "$(git_list)" ] && changed_list | grep -qx .claude/settings.json && changed_list | grep -qx handoffs/jarvis.conf; check "…the file list exact, settings.json and jarvis.conf in it" $?
hj='{"session_id":"s1","tool_name":"Agent","tool_input":{"model":"claude-fable-5-1","prompt":"x"}}'
printf '%s' "$hj" | J hook pretool 2>/dev/null | jq -e '.hookSpecificOutput.permissionDecision == "deny"' >/dev/null; check "(e) gates: the Fable guard still denies a Fable subagent" $?
o=$(printf '%s' '{"tool_name":"Bash","tool_input":{"command":"ls"}}' | J hook pretool 2>&1); [ $? = 0 ] && [ -z "$o" ]; check "…and a plain Bash call through the widened matcher passes, silent" $?
commit "upgraded"; before=$(sums); inst "$FV" --upgrade
[ $RC = 0 ] && said "changed: nothing" && [ "$(sums)" = "$before" ] && [ -z "$(git_list)" ]; check "(c) a second upgrade changes nothing: no second |Bash, no second Vision block" $?

v141repo "$FV" "$JM|BashOutput"; p0=$(pre); inst "$FV" --upgrade
[ $RC = 0 ] && [ "$(pre)" = "$(printf '%s\n' "$p0" | jq -c '.[1].m += "|Bash"')" ]; check "(b) a matcher the user customised (…|BashOutput): |Bash appended, BashOutput isn't Bash; the other groups untouched" $?
v141repo "$FV" "Bash|$JM"; p0=$(pre); inst "$FV" --upgrade
[ $RC = 0 ] && [ "$(pre)" = "$p0" ] && ! changed_list | grep -qx .claude/settings.json; check "(c) a matcher that already has Bash, in any place: settings.json not changed" $?
v141repo "$FV" "*"; p0=$(pre); inst "$FV" --upgrade
[ $RC = 0 ] && [ "$(pre)" = "$p0" ]; check "…nor one that matches every tool (*)" $?
# the pretool hook sharing a group with a hook of the user's (the merge puts it into a user
# group with the same matcher): that group keeps its matcher, so the user's hook never starts
# firing on Bash; the pretool hook alone goes into a Bash group of its own (review of vision-03)
v141repo "$FV"
jq '.hooks.PreToolUse[1].hooks = [{type: "command", command: "my-guard"}] + .hooks.PreToolUse[1].hooks' \
  "$R/.claude/settings.json" > "$tmp/s.json" && mv "$tmp/s.json" "$R/.claude/settings.json" && commit "a hook of our own beside jarvis's"
p0=$(pre); inst "$FV" --upgrade
[ $RC = 0 ] && [ "$(pre)" = "$(printf '%s\n' "$p0" | jq -c '. + [{m: "Bash", c: [.[1].c[1]]}]')" ] \
  && jq -e '.hooks.PreToolUse[-1].hooks == [.hooks.PreToolUse[1].hooks[1]]' "$R/.claude/settings.json" >/dev/null
check "a group holding the user's hook and the pretool hook: left as it was, a Bash group of the pretool hook alone added" $?
commit "upgraded"; before=$(sums); inst "$FV" --upgrade
[ $RC = 0 ] && said "changed: nothing" && [ "$(sums)" = "$before" ]; check "…and a second upgrade adds no second Bash group" $?
fi

if group "--upgrade refusals (nothing written)"; then
F=$(fakes claude agy codex opencode tmux)
newrepo "x=1"; before=$(sums); inst "$F" --upgrade
[ $RC = 1 ] && said "not set up: run without --upgrade" && [ "$(sums)" = "$before" ] && no_stage; check "no handoffs/JARVIS.md: not set up" $?
newrepo "handoffs/OPEN.md=# Open items"; before=$(sums); inst "$F" --upgrade
[ $RC = 1 ] && said "0.2 or earlier" && said "jarvis:setup" && [ "$(sums)" = "$before" ] && no_stage; check "OPEN.md but no JARVIS.md (0.2): sent to jarvis:setup" $?
oldrepo "$F"; before=$(sums)
inst "$F" --upgrade --host tmux; [ $RC = 2 ] && [ "$(sums)" = "$before" ] && no_stage; check "--upgrade --host: bad argument (exit 2)" $?
inst "$F" --upgrade --lead-model claude-Fable-5; [ $RC = 1 ] && said "Fable never runs Jarvis" && [ "$(sums)" = "$before" ] && no_stage; check "--upgrade --lead-model Fable: refused" $?
inst "$F" --upgrade --lead opencode --lead-model anthropic/fable-x; [ $RC = 1 ] && said "Fable never runs Jarvis" && [ "$(sums)" = "$before" ] && no_stage; check "…behind a provider too" $?
inst "$F" --upgrade --lead opencode; [ $RC = 1 ] && said "--lead-model provider/model" && [ "$(sums)" = "$before" ] && no_stage; check "--upgrade --lead opencode with no model: refused" $?
inst "$F" --upgrade --lead opencode --lead-model big-pickle; [ $RC = 1 ] && said "provider/model" && [ "$(sums)" = "$before" ] && no_stage; check "…and a model without its provider" $?
inst "$(fakes claude tmux)" --upgrade --lead agy; [ $RC = 1 ] && said "agy isn't on PATH" && [ "$(sums)" = "$before" ] && no_stage; check "--upgrade --lead an agent that isn't installed: refused" $?
echo "- a line of mine" >> "$R/AGENTS.md"; echo dirty > "$R/handoffs/bin/lib/core.sh"; echo "unrelated" > "$R/notes.txt"; before=$(sums)
inst "$F" --upgrade; [ $RC = 1 ] && said "uncommitted changes" && said "  AGENTS.md" && said "  handoffs/bin/lib/core.sh" && ! said "notes.txt" && [ "$(sums)" = "$before" ] && no_stage; check "a file it would write has uncommitted changes: refused, naming each (not other files)" $?
git -C "$R" checkout -q -- . && rm -f "$R/notes.txt"
printf '\n## Running workers\n- 2026-11-27 08:00 · claude/claude-opus-5-5 high · term abc123 · handoffs/briefs/x.md\n' >> "$R/handoffs/OPEN.md"; commit "a worker"; before=$(sums)
inst "$F" --upgrade; [ $RC = 1 ] && said "workers are running" && said "term abc123" && [ "$(sums)" = "$before" ] && no_stage; check "OPEN.md lists a running worker: refused" $?
oldrepo "$F"; mkdir -p "$R/handoffs/.jarvis"; before=$(sums)
python3 -c 'import time; time.sleep(120)' jarvis-ui.py & uipid=$!
echo "$uipid Thu Jan  1 00:00:00 1970" > "$R/handoffs/.jarvis/ui.pid"
inst "$F" --upgrade; [ $RC = 1 ] && said "the web chat is running (pid $uipid)" && [ "$(sums)" = "$before" ] && no_stage; check "1.5's web chat still running: refused, says how to stop it" $?
kill "$uipid" 2>/dev/null; wait "$uipid" 2>/dev/null
inst "$F" --upgrade; [ $RC = 0 ]; check "…and once it has stopped, it upgrades" $?
oldrepo "$F"; echo 'JARVIS_PLUGIN_VERSION=99.0.0' >> "$R/handoffs/jarvis.conf"; commit "from the future"; before=$(sums)
inst "$F" --upgrade; [ $RC = 1 ] && said "jarvis 99.0.0 upgraded this repo last" && [ "$(sums)" = "$before" ] && no_stage; check "a repo upgraded by a newer plugin: refused" $?
inst_on "$nopy" "$F" --upgrade; [ $RC = 1 ] && said "no python3 on PATH" && [ "$(sums)" = "$before" ] && no_stage; check "--upgrade without python3: refused, nothing written" $?
inst_on "$oldpy" "$F" --upgrade; [ $RC = 1 ] && said "python3 is 3.8" && [ "$(sums)" = "$before" ] && no_stage; check "--upgrade on python3 3.8: refused, nothing written" $?
home_clean; check "no refusal wrote to the home folder" $?
fi

if group "python's cache (never shipped, never left behind)"; then
FC=$(fakes claude tmux)
newrepo "Makefile=test:"; inst "$FC" --yes --host tmux
git -C "$R" check-ignore -q handoffs/bin/lib/jarvis_core/__pycache__/x.pyc; check "a fresh install's .gitignore keeps handoffs/bin/**/__pycache__/ out of git" $?
grep -vxF 'handoffs/bin/**/__pycache__/' "$R/.gitignore" > "$tmp/gi" && cp "$tmp/gi" "$R/.gitignore"   # as a repo set up before the line has it
echo '# a module the core dropped' > "$R/handoffs/bin/lib/jarvis_core/retired.py"; commit "set up before the cache line, with a retired core module"
mkdir -p "$R/handoffs/bin/lib/jarvis_core/__pycache__" "$R/handoffs/bin/__pycache__" \
  && echo x > "$R/handoffs/bin/lib/jarvis_core/__pycache__/x.cpython-39.pyc" && echo x > "$R/handoffs/bin/__pycache__/y.pyc"
inst "$FC" --upgrade
[ $RC = 0 ] && [ -z "$(find "$R/handoffs/bin" -name __pycache__)" ]; check "--upgrade: a planted __pycache__ (untracked, not ignored) is removed and doesn't block it" $?
said "handoffs/bin/lib/jarvis_core/__pycache__/ removed" && ! said "__pycache__/x.cpython-39.pyc"; check "…said under left as they were, never listed as a change" $?
[ ! -e "$R/handoffs/bin/lib/jarvis_core/retired.py" ] && said 'handoffs/bin/lib/jarvis_core/retired.py — deleted' \
  && diff -r "$TPL/handoffs/bin/lib" "$R/handoffs/bin/lib" >/dev/null; check "…a retired lib/jarvis_core/ module is deleted, the package replaced whole" $?
grep -qxF 'handoffs/bin/**/__pycache__/' "$R/.gitignore" && said '.gitignore — modified' && [ "$(changed_list)" = "$(git_list)" ]; check "….gitignore gains the cache line; the list is exactly git status" $?
# a plugin copy with a developer's stray cache in its templates: none of it reaches a repo
pc="$tmp/plugin copy"; mkdir -p "$pc" && cp -R "$root/plugins/jarvis" "$pc/"
mkdir -p "$pc/jarvis/skills/setup/templates/handoffs/bin/lib/jarvis_core/__pycache__" \
  && echo x > "$pc/jarvis/skills/setup/templates/handoffs/bin/lib/jarvis_core/__pycache__/cli.cpython-313.pyc" \
  && echo x > "$pc/jarvis/skills/setup/templates/handoffs/bin/stray.pyc"
newrepo; OUT=$(cd "$R" && PATH="$FC:$sys" "$BASH" "$pc/jarvis/install.sh" --yes --host tmux </dev/null 2>&1); RC=$?
[ $RC = 0 ] && [ -f "$R/handoffs/bin/lib/jarvis_core/cli.py" ] && [ -z "$(find "$R" -path "$R/.git" -prune -o \( -name __pycache__ -o -name '*.pyc' \) -print)" ]; check "a fresh install copies no template __pycache__ or .pyc" $?
commit "fresh"; OUT=$(cd "$R" && PATH="$FC:$sys" "$BASH" "$pc/jarvis/install.sh" --upgrade </dev/null 2>&1); RC=$?
[ $RC = 0 ] && said "changed: nothing" && [ -z "$(git_list)" ] && [ -z "$(find "$R/handoffs" -name __pycache__ -o -name '*.pyc')" ]; check "…nor does --upgrade from it: a no-op" $?
fi

if group "--upgrade: what it can't place"; then
F=$(fakes claude agy codex opencode tmux)
oldrepo "$F"
swap_para "$R/AGENTS.md" "This repo runs the Jarvis workflow." 'Workers here: everyone but Jarvis. Our own wording.'
commit "own wording"; cp "$R/AGENTS.md" "$tmp/agents.before"
inst "$F" --upgrade
[ $RC = 0 ] && unmark "$R/AGENTS.md" | cmp -s "$tmp/agents.before" - && ! blk "$R/AGENTS.md" agents-role >/dev/null && same_blocks AGENTS.md agents-budget-lock; check "AGENTS.md without the role paragraph's anchor: its text untouched (only the budget/lock bullets wrapped)" $?
hand_list | grep -q '^- AGENTS.md: no one role paragraph' && hand_list | grep -qF "      $(sed -n 4p "$TPL/AGENTS.md")"; check "…listed under do by hand, with the exact paragraph" $?
grep -q 'JARVIS_LEAD_AGENT' "$R/CLAUDE.md" && [ "$(changed_list)" = "$(git_list)" ]; check "…the rest of the upgrade still done, the list exact" $?
oldrepo "$F"
swap_para "$R/AGENTS.md" "This repo runs the Jarvis workflow." "$BAD_ROLE"
P=$AGY_PARA awk '/^## Budget rules/ { print ENVIRON["P"]; print "" } { print }' "$R/handoffs/JARVIS.md" > "$tmp/j" && cp "$tmp/j" "$R/handoffs/JARVIS.md"
grep -q 'Jarvis on agy' "$R/handoffs/JARVIS.md" && grep -q 'follows that prompt instead' "$R/AGENTS.md"; check "the 5522d90 fixture has both old paragraphs" $?
commit "set up from 5522d90"; inst "$F" --upgrade
[ $RC = 0 ] && ! grep -q 'follows that prompt instead of this file' "$R/AGENTS.md" && grep -qF -- "$(sed -n 4p "$TPL/AGENTS.md")" "$R/AGENTS.md"; check "5522d90's role paragraph (the 429 one) replaced by the template's" $?
! grep -q 'Jarvis on agy' "$R/handoffs/JARVIS.md" && [ "$(grep -c 'Jarvis on another agent' "$R/handoffs/JARVIS.md")" = 1 ]; check "…and e382a4d's Jarvis-on-agy paragraph by the new one, once" $?
oldrepo "$F"; awk '!/^## Budget rules/' "$R/handoffs/JARVIS.md" > "$tmp/j" && cp "$tmp/j" "$R/handoffs/JARVIS.md"
sed 's/then run `handoffs\/bin\/jarvis start`\.$/then start it./' "$R/CLAUDE.md" > "$tmp/c" && cp "$tmp/c" "$R/CLAUDE.md"; commit "no anchors"
cp "$R/handoffs/JARVIS.md" "$tmp/j.before"; cp "$R/CLAUDE.md" "$tmp/c.before"; inst "$F" --upgrade
[ $RC = 0 ] && unmark "$R/handoffs/JARVIS.md" | cmp -s "$tmp/j.before" - && ! blk "$R/handoffs/JARVIS.md" jarvis-loop >/dev/null && cmp -s "$tmp/c.before" "$R/CLAUDE.md" \
  && hand_list | grep -q '^- handoffs/JARVIS.md: no "## Budget rules"' && hand_list | grep -q '^- CLAUDE.md: no one line' \
  && hand_list | grep -qF '      If `handoffs/jarvis.conf` sets'; check "JARVIS.md and CLAUDE.md without anchors: their text untouched, listed with it" $?
oldrepo "$F"; before=$(cd "$R" && cksum < .claude/settings.json; ls .claude/agents)
inst "$(fakes agy tmux)" --upgrade
[ $RC = 0 ] && [ "$(cd "$R" && cksum < .claude/settings.json; ls .claude/agents)" = "$before" ] && said ".claude/ left as it is: claude isn't on PATH"; check "no claude on PATH: .claude/ untouched, and it says so" $?
oldrepo "$F"; jq '.permissions.allow += ["Bash(handoffs/bin/jarvis *)"] | del(.hooks.SessionEnd)' "$R/.claude/settings.json" > "$tmp/s" && cp "$tmp/s" "$R/.claude/settings.json"; commit "old settings"
inst "$F" --upgrade
[ $RC = 0 ] && jq -e '.hooks.SessionEnd and (.permissions.allow | index("Bash(handoffs/bin/jarvis *)")) == null' "$R/.claude/settings.json" >/dev/null && changed_list | grep -qx .claude/settings.json; check "claude on PATH: .claude/settings.json merged as a fresh install does" $?
fi

if group "--upgrade: managed blocks"; then
F=$(fakes claude agy codex opencode tmux)
newrepo "Makefile=test:"; inst "$F" --yes --host tmux; commit "fresh"
all_blocks; check "a fresh install: every managed block in AGENTS.md, CLAUDE.md, JARVIS.md and the brief template, valid" $?
[ "$(sed -n 1p "$R/handoffs/briefs/TEMPLATE.md")" = "$(sed -n 1p "$TPL/handoffs/briefs/TEMPLATE.md")" ]; check "…the brief template's title line stays first" $?
# --upgrade copies a block as the template has it and fills nothing in, so the template's must hold no placeholder
! { blk "$TPL/AGENTS.md" agents-role; blk "$TPL/AGENTS.md" agents-budget-lock; } | grep -q '{{' \
  && ! blk "$R/handoffs/JARVIS.md" jarvis-merge-gate | grep -q 'Also only Jarvis'; check "…no project line inside a block" $?
before=$(sums); inst "$F" --upgrade
[ $RC = 0 ] && said "changed: nothing" && [ "$(sums)" = "$before" ] && hand_list | grep -qx -- '- nothing'; check "…and --upgrade right after: a no-op, nothing to do by hand" $?
# text of the project's own above, between and below the blocks, and Jarvis's text inside them edited
awk '{ print } NR == 1 { print ""; print "Our own intro." } /^<!-- jarvis:end agents-role -->$/ { print ""; print "Between: ours." }' "$R/AGENTS.md" > "$tmp/a" \
  && printf '\n## Ours\n\nBelow: ours.\n' >> "$tmp/a" && cp "$tmp/a" "$R/AGENTS.md"
awk '{ print } /^- \*\*Never send to OpenCode/ { print "- **Our bullet:** between the blocks." }' "$R/handoffs/JARVIS.md" > "$tmp/a" \
  && printf '\nBelow: ours.\n' >> "$tmp/a" && cp "$tmp/a" "$R/handoffs/JARVIS.md"
printf '\nBelow: ours.\n' >> "$R/CLAUDE.md"
awk 'NR == 2 { print "Above: our note." } { print } END { print "Below: our note." }' "$R/handoffs/briefs/TEMPLATE.md" > "$tmp/a" && cp "$tmp/a" "$R/handoffs/briefs/TEMPLATE.md"
commit "our own text"; mkdir -p "$tmp/want"
for f in AGENTS.md CLAUDE.md handoffs/JARVIS.md handoffs/briefs/TEMPLATE.md; do cp "$R/$f" "$tmp/want/${f##*/}"; done
edit() { sed "s/$2/$3/" "$R/$1" > "$tmp/a" && ! cmp -s "$tmp/a" "$R/$1" && cp "$tmp/a" "$R/$1"; }
edit AGENTS.md 'Codex, OpenCode, agy' 'EDITED' && edit AGENTS.md 'Drop the$' 'EDITED' \
  && edit CLAUDE.md "tell the user, don't" 'EDITED' && edit handoffs/JARVIS.md 'Workers run only targeted checks' 'EDITED' \
  && edit handoffs/JARVIS.md 'your notes file is' 'EDITED' && edit handoffs/JARVIS.md 'claim this terminal' 'EDITED' \
  && edit handoffs/JARVIS.md 'Fable is off' 'Fable is on' && edit handoffs/briefs/TEMPLATE.md 'Put every question' 'EDITED'; check "the fixture: Jarvis's text edited inside each block" $?
commit "edited inside the blocks"; inst "$F" --upgrade
r=0; for f in AGENTS.md CLAUDE.md handoffs/JARVIS.md handoffs/briefs/TEMPLATE.md; do cmp -s "$tmp/want/${f##*/}" "$R/$f" || { echo "    $f"; r=1; }; done
[ $RC = 0 ] && [ $r = 0 ]; check "--upgrade: every block the template's again; the project's text above, between and below them byte for byte" $?
[ "$(changed_list)" = "$(printf '%s\n' AGENTS.md CLAUDE.md handoffs/JARVIS.md handoffs/briefs/TEMPLATE.md | LC_ALL=C sort)" ] \
  && [ "$(changed_list)" = "$(git_list)" ]; check "…exactly those four files changed" $?
[ "$(hand_list | grep -c "^- .*: these lines aren't Jarvis's")" = 4 ] && [ "$(hand_list | grep -c '^      .*EDITED')" = 7 ] && [ "$(hand_list | grep -c '^      ')" = 8 ] \
  && hand_list | grep -q '^      .*Fable is on'; check "…and the eight edited lines it put back, only those, quoted to do by hand" $?
commit "synced"; before=$(sums); inst "$F" --upgrade
[ $RC = 0 ] && said "changed: nothing" && [ "$(sums)" = "$before" ] && hand_list | grep -qx -- '- nothing'; check "…and a second run is a no-op" $?

# the project's own text written inside a block: a section above "## The loop", one in the middle holding a
# code block and one of Jarvis's lines, one stray line; and a line Jarvis shipped once and dropped since
newrepo "Makefile=test:"; inst "$F" --yes --host tmux; commit "fresh"; cp "$R/handoffs/JARVIS.md" "$tmp/j.fresh"
printf '## Our releases\n\nNothing goes live without the owner.\n\n1. Ask.\n   Then wait.\n' > "$tmp/own1"
printf '### Our suites\n\n```bash\n## not a heading\nmake ours\nhandoffs/bin/jarvis start\n```\n\nWhen `status` or `start` ends with a `doctor:` line, act on it: run\nours first.\n\n```bash\nmake last\n```\n' > "$tmp/own2"
old=$(awk 'NR == FNR { t[$0] = 1; next } /^- \*\*Cap:\*\*/ && !($0 in t) { print; exit }' "$TPL/handoffs/JARVIS.md" "$SHIPPED")
A="$tmp/own1" B="$tmp/own2" OLD=$old awk '
  function put(f,   l) { while ((getline l < f) > 0) print l; close(f) }
  /^## The loop/ { put(ENVIRON["A"]); print "" } { print }
  /^lost things\. Details:/ { print ""; put(ENVIRON["B"]) }
  /^## Budget rules/ { print ""; print ENVIRON["OLD"]; print "- **Ours:** never on a Friday." }' "$tmp/j.fresh" > "$R/handoffs/JARVIS.md"
[ -n "$old" ] && [ "$(grep -c 'Our \|never on a Friday' "$R/handoffs/JARVIS.md")" = 3 ]; check "the fixture: three texts of the project's inside Jarvis's blocks, one old line of Jarvis's" $?
commit "our text inside the blocks"; inst "$F" --upgrade
[ $RC = 0 ] && same_blocks handoffs/JARVIS.md jarvis-merge-gate jarvis-team-mode jarvis-loop jarvis-budget-rules; check "--upgrade: the blocks are the template's again" $?
A="$tmp/own1" B="$tmp/own2" awk '
  function put(f,   l) { while ((getline l < f) > 0) print l; close(f) }
  /^<!-- jarvis:begin jarvis-loop -->$/ { put(ENVIRON["A"]); print "" } { print }
  /^<!-- jarvis:end jarvis-loop -->$/ { print ""; put(ENVIRON["B"]) }' "$tmp/j.fresh" | cmp -s - "$R/handoffs/JARVIS.md"; check "…the project's sections kept whole: the first just above the block, the other just below it" $?
said 'your own text from "## Our releases" on was inside'; check "…and it says so" $?
[ "$(hand_list | grep '^      ')" = "      - **Ours:** never on a Friday." ]; check "…the stray line quoted to do by hand; Jarvis's own old line isn't" $?
commit "moved out"; before=$(sums); inst "$F" --upgrade
[ $RC = 0 ] && said "changed: nothing" && [ "$(sums)" = "$before" ] && hand_list | grep -qx -- '- nothing'; check "…and a second run is a no-op" $?
# the same in a repo with no markers yet, whose sections are found by their headings
newrepo "Makefile=test:"; inst "$F" --yes --host tmux; strip_marks handoffs/JARVIS.md
grep -v '^## not a heading' "$tmp/own2" > "$tmp/a" && cp "$tmp/a" "$tmp/own2"
B="$tmp/own2" awk '{ print } /^lost things\. Details:/ { print ""; while ((getline l < ENVIRON["B"]) > 0) print l } /^- \*\*The merge gate/ { print "  Ours: never on a Friday." }' "$R/handoffs/JARVIS.md" > "$tmp/a" && cp "$tmp/a" "$R/handoffs/JARVIS.md"
commit "no markers, our text"; inst "$F" --upgrade
[ $RC = 0 ] && same_blocks handoffs/JARVIS.md jarvis-loop jarvis-merge-gate && [ "$(sed -n '/^<!-- jarvis:end jarvis-loop -->$/,/^<!-- jarvis:begin/p' "$R/handoffs/JARVIS.md" | sed '1,2d;$d' | sed '$d')" = "$(cat "$tmp/own2")" ] \
  && [ "$(hand_list | grep '^      ')" = "      Ours: never on a Friday." ]; check "a repo without markers: the project's section kept, its stray line quoted" $?
# the record those tell Jarvis's lines from: complete, or an old line of Jarvis's would be taken for the project's
for f in AGENTS.md CLAUDE.md handoffs/JARVIS.md handoffs/briefs/TEMPLATE.md; do unmark "$TPL/$f"; done | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | grep -v '{{' | grep . \
  | grep -vxF -f "$SHIPPED" > "$tmp/unlisted"
[ ! -s "$tmp/unlisted" ] || { echo "    append these to plugins/jarvis/skills/setup/shipped-lines.txt:"; sed 's/^/    /' "$tmp/unlisted"; }
[ ! -s "$tmp/unlisted" ]; check "shipped-lines.txt has every line of the managed files' templates" $?

# malformed markers: an unclosed begin, a duplicate begin, an end before its begin
newrepo "Makefile=test:"; inst "$F" --yes --host tmux; commit "fresh"
awk '!/^<!-- jarvis:end jarvis-team-mode -->$/' "$R/handoffs/JARVIS.md" > "$tmp/a" && cp "$tmp/a" "$R/handoffs/JARVIS.md"
edit handoffs/JARVIS.md 'your notes file is' 'EDITED'
awk '{ print } /^<!-- jarvis:begin agents-role -->$/ { print }' "$R/AGENTS.md" > "$tmp/a" && cp "$tmp/a" "$R/AGENTS.md"
edit AGENTS.md 'Codex, OpenCode, agy' 'EDITED'
awk 'NR == 1 { print "<!-- jarvis:end brief-template -->" } !/^<!-- jarvis:end brief-template -->$/' "$R/handoffs/briefs/TEMPLATE.md" > "$tmp/a" && cp "$tmp/a" "$R/handoffs/briefs/TEMPLATE.md"
edit handoffs/briefs/TEMPLATE.md 'Put every question' 'EDITED'
commit "broken markers"; for f in AGENTS.md handoffs/JARVIS.md handoffs/briefs/TEMPLATE.md; do cp "$R/$f" "$tmp/want/${f##*/}"; done
inst "$F" --upgrade
r=0; for f in AGENTS.md handoffs/JARVIS.md handoffs/briefs/TEMPLATE.md; do cmp -s "$tmp/want/${f##*/}" "$R/$f" || { echo "    $f"; r=1; }; done
[ $RC = 0 ] && [ $r = 0 ] && [ -z "$(git_list)" ]; check "malformed markers (unclosed, duplicate, end before begin): those files left exactly as they were" $?
hand_list | grep -q '^- handoffs/JARVIS.md: its jarvis:begin/end jarvis-team-mode markers' && hand_list | grep -q '^- AGENTS.md: its jarvis:begin/end agents-role markers' \
  && hand_list | grep -q '^- handoffs/briefs/TEMPLATE.md: its jarvis:begin/end brief-template markers'; check "…each listed to do by hand, naming the file and the block" $?

# a repo set up by jarvis 1.3: today's text, no markers
newrepo "Makefile=test:"; inst "$F" --yes --host tmux
strip_marks AGENTS.md CLAUDE.md handoffs/JARVIS.md handoffs/briefs/TEMPLATE.md; commit "1.3, no markers"
mkdir -p "$tmp/w13"; for f in AGENTS.md CLAUDE.md handoffs/JARVIS.md handoffs/briefs/TEMPLATE.md; do cp "$R/$f" "$tmp/w13/${f##*/}"; done
inst "$F" --upgrade
r=0; for f in AGENTS.md CLAUDE.md handoffs/JARVIS.md handoffs/briefs/TEMPLATE.md; do unmark "$R/$f" | cmp -s "$tmp/w13/${f##*/}" - || { echo "    $f"; r=1; }; done
[ $RC = 0 ] && [ $r = 0 ]; check "a 1.3 repo without markers: only marker lines added" $?
same_blocks AGENTS.md agents-role agents-budget-lock && same_blocks handoffs/JARVIS.md jarvis-merge-gate jarvis-team-mode jarvis-loop jarvis-budget-rules \
  && same_blocks handoffs/briefs/TEMPLATE.md brief-template && cmp -s "$tmp/w13/CLAUDE.md" "$R/CLAUDE.md" && hand_list | grep -qx -- '- nothing'; check "…every block wrapped but CLAUDE.md's lead sentence (kept as it is); nothing to do by hand" $?
commit "wrapped"; before=$(sums); inst "$F" --upgrade
[ $RC = 0 ] && said "changed: nothing" && [ "$(sums)" = "$before" ] && hand_list | grep -qx -- '- nothing'; check "…and a second run is a no-op" $?
# both budget/lock bullets missing: put before the Verification bullet
newrepo "Makefile=test:"; inst "$F" --yes --host tmux; strip_marks AGENTS.md
awk '/^- \*\*When a `\[jarvis\] Budget reached`/ { skip = 1 } /^- \*\*Verification:\*\*/ { skip = 0 } !skip' "$R/AGENTS.md" > "$tmp/a" && cp "$tmp/a" "$R/AGENTS.md"
! grep -q 'Budget reached\|Run heavy suites' "$R/AGENTS.md"; check "the fixture: AGENTS.md with neither budget/lock bullet" $?
commit "no budget rules"; inst "$F" --upgrade
[ $RC = 0 ] && same_blocks AGENTS.md agents-role agents-budget-lock && grep -A1 '^<!-- jarvis:end agents-budget-lock -->$' "$R/AGENTS.md" | grep -q '^- \*\*Verification:\*\*'; check "…both added as their block, right before the Verification bullet" $?
fi

if group "on a terminal"; then
# A pseudo-terminal from python3's pty module. Each answer is typed only once install.sh
# has printed a prompt (output ending in ": "), so nothing races its reads.
cat > "$tmp/drive-pty.py" <<'PY'
import os, pty, select, sys, time
answers = sys.argv[1].split("\n") if sys.argv[1] else []
pid, fd = pty.fork()
if pid == 0:
    os.execvp(sys.argv[2], sys.argv[2:])
out, seen, end = b"", 0, time.time() + 30
while time.time() < end:
    r, _, _ = select.select([fd], [], [], 0.2)
    if r:
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    if answers and len(out) > seen and out.endswith(b": "):
        os.write(fd, answers.pop(0).encode() + b"\n")
        seen = len(out)
else:
    os.kill(pid, 9)
_, st = os.waitpid(pid, 0)
sys.stdout.write(out.decode(errors="replace").replace("\r", ""))
sys.exit(os.WEXITSTATUS(st) if os.WIFEXITED(st) else 99)
PY
if command -v python3 >/dev/null 2>&1; then
  # tty <fakes> <answers, one per line> <args…>: run install.sh on a terminal, answering its prompts
  tty() {
    local f=$1 in=$2; shift 2
    : > "$FAKE_LOG"
    OUT=$(cd "$R" && PATH="$f:$sys" python3 -I "$tmp/drive-pty.py" "$in" "$BASH" "$INST" "$@" 2>&1); RC=$?
  }
  F=$(fakes claude codex ultron tmux); newrepo
  tty "$F" "gemini
codex
claude-Fable-9

codex,foo
codex

make check && echo a/b"
  [ $RC = 0 ] && conf JARVIS_LEAD_AGENT=codex && grep -q '^JARVIS_LEAD_MODEL=gpt-6.3-astra ' "$R/handoffs/jarvis.conf" && conf JARVIS_HOST=ultron; check "asks: a bad lead and a Fable model are asked again; empty takes the default" $?
  said "Fable never runs Jarvis" && said "gemini: pick one of claude, codex" && said "foo: give claude"; check "…saying why" $?
  grep -q 'workers on codex\.' "$R/handoffs/JARVIS.md" && grep -qF '`make check && echo a/b`' "$R/CLAUDE.md"; check "…workers and checks as typed" $?
  F=$(fakes opencode tmux); newrepo
  tty "$F" "
9
0
2



"
  said "9: not on the list" && said "0: not on the list"; check "opencode: a number that isn't on the list is asked again" $?
  [ $RC = 0 ] && grep -q '^JARVIS_LEAD_MODEL=anthropic/claude-sonnet-5-5 ' "$R/handoffs/jarvis.conf"; check "opencode: lists opencode models and takes a number" $?
  said "opencode/big-pickle" && ! said "not an id"; check "…the list holds only well-formed provider/model ids" $?
  newrepo; tty "$F" "" --yes --lead-model opencode/big-pickle
  [ $RC = 0 ] && conf JARVIS_LEAD_AGENT=opencode && ! said "]: "; check "--yes on a terminal never prompts" $?
  newrepo; tty "$F" "" --lead opencode --lead-model opencode/big-pickle --workers opencode --host tmux --checks true
  [ $RC = 0 ] && ! said "]: "; check "every choice given by a flag: no prompt" $?
  F=$(fakes claude agy tmux); oldrepo "$F"; before=$(sums)
  tty "$F" "n" --upgrade
  [ $RC = 1 ] && said "handoffs/bin/lib/lead.sh — created" && said "Write these" && said "nothing written" && [ "$(sums)" = "$before" ] && no_stage; check "--upgrade on a terminal lists the changes and asks; n writes nothing" $?
  tty "$F" "y" --upgrade
  [ $RC = 0 ] && cmp -s "$TPL/handoffs/bin/lib/lead.sh" "$R/handoffs/bin/lib/lead.sh"; check "…and y writes them" $?
  commit "upgraded" && tty "$F" "" --upgrade; [ $RC = 0 ] && ! said "]: " && said "changed: nothing"; check "…with nothing to change it doesn't ask" $?
else
  echo "  skip  no python3: the prompts weren't tested"
fi
fi

home_clean; check "nothing anywhere wrote to the home folder" $?
echo
if [ $fails = 0 ]; then echo "installtest: all passed ($BASH_VERSION)"; else echo "installtest: $fails FAILED ($BASH_VERSION)"; fi
[ $fails = 0 ]; exit
}
