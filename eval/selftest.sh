#!/usr/bin/env bash
# Offline self-test of jev.sh (fail-open paths, request shape, secret masking)
# and of bin/jarvis (spawn cap and band, merge, the idle guard, the watcher,
# the statusline tap, leftover processes, the tmux host), against a throwaway repo, a fake
# `superset` and real processes of its own, all stopped before it exits. Most of it runs
# as child suites (eval/*test.sh, eval/selftest-*.sh, eval/*_test.py), each in its
# own process group and temp dir, alongside one another.
# No API key, no network, no cost — run it after any change to either script.
#
#   eval/selftest.sh                 every section
#   eval/selftest.sh --list          the section names, one per line; runs nothing
#   eval/selftest.sh --filter <s>    only sections whose name holds <s> (any case; repeatable)
#   eval/selftest.sh --for <path>    only the sections that cover <path> (repeatable); a path
#                                    it can't place runs every section
#   eval/selftest.sh --changed       --for each file git shows as changed or new (in a shared
#                                    checkout that includes other workers' files: use --for)
#                                    Add --list to either to see the sections and run nothing.
#   eval/selftest.sh --shard K/N     the Kth of N parts: N machines that run one each run every
#                                    section once between them (the CI workflow). With --list, its sections
#   eval/installtest.sh, captest.sh and headlesstest.sh, run on their own, run their groups side by
#   side, and one group with --group <part of its name> (--list names them): eval/groups.sh.
#   SELFTEST_JOBS=N eval/selftest.sh  child suites in parallel (default half the CPUs,
#                                    clamped to 2–4; 1 is sequential)
#   SELFTEST_LOCK_WAIT=S eval/selftest.sh  give up after S seconds if another run holds
#                                    the machine-wide lease (default: wait for it)
# A run that fails ends with the failed checks by name, and keeps every suite's whole output in
# a folder it names (two days): read that, don't run it again because `| tail` cut something off.
# Only one selftest runs at a time per machine, from any checkout: a second run prints
# the holder's PID and waits. Run Homebrew bash and /bin/bash one after another.
set -u
# One brace group ending in exit, so bash reads the whole file before running any of it:
# it reads a script as it goes, and an edit made mid-run (another worker's, in a shared
# checkout) resumes it at a stale offset, in the caller's directory, outside every `cd`.
{
selftest_args=(${1+"$@"})  # kept for the lease below; the loop shifts "$@" away
list=; filters=; paths=; by_path=; shard=; shards=1
while [ $# -gt 0 ]; do
  case "$1" in
    --list) list=1 ;;
    --filter) [ -n "${2:-}" ] || { echo "selftest: --filter needs a substring" >&2; exit 2; }
      filters="${filters:+$filters
}$2"; shift ;;
    --filter=?*) filters="${filters:+$filters
}${1#--filter=}" ;;
    --for) [ -n "${2:-}" ] || { echo "selftest: --for needs a path" >&2; exit 2; }
      by_path=1; paths="$paths$2
"; shift ;;
    --shard) case "${2:-}" in
        [1-9]/[1-9]) shard=${2%/*}; shards=${2#*/} ;;
        *) shard=9; shards=0 ;;
      esac
      [ "$shard" -le "$shards" ] || { echo "selftest: --shard needs K/N, 1 to 9, K no more than N" >&2; exit 2; }
      shift ;;
    --changed) by_path=1
      top=$(cd "$(dirname "$0")/.." && pwd) && changed=$(git -C "$top" diff --name-only HEAD && git -C "$top" ls-files --others --exclude-standard) \
        || { echo "selftest: --changed needs a git checkout" >&2; exit 2; }
      paths="$paths$changed
" ;;
    -h|--help) sed -n '2,/^set -u/p' "$0" | sed -e '/^set -u/d' -e 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "selftest: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
# only_suites <script>…: those child suites, plus the short sections that run bin/jarvis or read its lib/
only_suites() { printf 'eval/%s\n' "$@"; printf '%s\n' 'launch URL' 'lib/ beside' 'skill size limits'; }
# sections_for <path>: a --filter per line for the sections that cover it, ALL when only the
# whole suite does (shared code, the harness, anything not placed here), nothing for a file
# no section reads. Err toward ALL: a missed section shows up only in CI.
sections_for() {
  local f=${1#./} t=plugins/jarvis/skills/setup/templates
  case "$f" in
    site/*|docs/*|handoffs/*|README.md|CHANGELOG.md|CONTRIBUTING.md|LICENSE|AGENTS.md|CLAUDE.md|.gitignore|.github/*) ;;
    eval/selftest.sh|eval/selftest-lib.sh|eval/partest.py|eval/headless_fakes.py|eval/hook-payloads/*) echo ALL ;;
    eval/briefs/*) printf '%s\n' fail-open 'request shape' masking ;;
    eval/terminals/*) printf '%s\n' fail-open 'request shape' 'API call' eval/selftest-fastpath.sh eval/selftest-events.sh eval/core_py_test.py ;;
    # run by hand or by CI, never from here
    eval/headless_py_test.py|eval/lessons/*|eval/models/*|eval/agents/*|eval/jarvis-model/*|eval/labels.json|eval/run.sh|eval/phase3-measure.sh|eval/vision-e2e.sh) ;;
    eval/groups.sh) echo ALL ;;
    eval/*test.sh|eval/selftest-*.sh|eval/*_test.py) echo "$f" ;;
    plugins/jarvis/install.sh) echo eval/installtest.sh ;;
    "$t"/handoffs/bin/jarvis-usage.py) echo eval/usagetest.sh ;;
    "$t"/handoffs/bin/cc_usage_audit.py) printf '%s\n' eval/usagetest.sh eval/budgettest.sh eval/core_py_test.py ;;
    "$t"/handoffs/bin/jarvis-verify.py) echo eval/verifytest.sh ;;
    "$t"/handoffs/bin/jarvis-scope.py) echo eval/selftest-overlap.sh ;;
    "$t"/handoffs/bin/jarvis-lessons.py|"$t"/handoffs/bin/lessons-prompt.txt) echo eval/selftest-core.sh ;;
    "$t"/handoffs/bin/jev.sh) printf '%s\n' fail-open 'request shape' 'API call' masking eval/selftest-core.sh ;;
    "$t"/handoffs/bin/lib/host-rex.sh) echo eval/selftest-rex.sh ;;
    "$t"/handoffs/bin/lib/host-ultron.sh) echo eval/selftest-ultron.sh ;;
    "$t"/handoffs/bin/lib/jarvis_core/pr_watch.py) printf '%s\n' eval/pr_watch_test.py eval/pr_land_test.py eval/core_py_test.py ;;
    "$t"/handoffs/bin/lib/jarvis_core/pr_land.py) echo eval/pr_land_test.py ;;
    "$t"/handoffs/bin/lib/jarvis_core/machine.py) echo eval/machine_test.py ;;
    "$t"/handoffs/bin/lib/jarvis_core/models.py) printf '%s\n' eval/selftest-models.sh eval/core_py_test.py ;;
    # shared, but a third or more of the suites' CPU goes to ones that never touch them. Listed: each
    # suite that ran a function of the file when all were traced (2026-12-28), or that names it.
    # When a suite starts using one of these, add it here
    "$t"/handoffs/bin/lib/jarvis_core/lead_cli.py|"$t"/handoffs/bin/lib/jarvis_core/lead_supervisor.py)
      only_suites lead_handover_test.py selftest-leads.sh visiontest.sh core_py_test.py ;;
    "$t"/handoffs/bin/lib/jarvis_core/lead_quota.py)
      only_suites lead_handover_test.py selftest-leads.sh core_py_test.py budgettest.sh selftest-core.sh selftest-events.sh selftest-fastpath.sh headlesstest.sh machine_test.py pr_watch_test.py selftest-team.sh selftest-tmux.sh visiontest.sh waketest.sh ;;
    "$t"/handoffs/bin/lib/jarvis_core/prompt_guard.py)
      only_suites core_py_test.py selftest-fastpath.sh selftest-events.sh budgettest.sh selftest-core.sh selftest-leads.sh pr_watch_test.py selftest-team.sh selftest-tmux.sh ;;
    "$t"/handoffs/bin/lib/jarvis_core/gitio.py|"$t"/handoffs/bin/lib/jarvis_core/merge.py)
      only_suites core_py_test.py selftest-team.sh selftest-core.sh visiontest.sh headlesstest.sh selftest-leads.sh selftest-reap.sh selftest-rex.sh telemetrytest.sh selftest-tmux.sh verifytest.sh ;;
    "$t"/handoffs/bin/lib/event-hook.sh)
      only_suites selftest-events.sh selftest-core.sh fabletest.sh headlesstest.sh lead_handover_test.py selftest-leads.sh selftest-rex.sh selftest-team.sh telemetrytest.sh selftest-tmux.sh ;;
    "$t"/handoffs/bin/lib/spawn.sh)
      only_suites core_py_test.py budgettest.sh captest.sh headlesstest.sh telemetrytest.sh selftest-core.sh fabletest.sh selftest-overlap.sh selftest-tmux.sh selftest-leads.sh selftest-reap.sh selftest-rex.sh selftest-team.sh ;;
    # the other hosts, spawn and the leads quote and launch with its functions
    "$t"/handoffs/bin/lib/host-tmux.sh)
      only_suites selftest-tmux.sh selftest-rex.sh selftest-leads.sh lead_handover_test.py core_py_test.py budgettest.sh captest.sh headlesstest.sh telemetrytest.sh selftest-core.sh fabletest.sh selftest-overlap.sh selftest-reap.sh selftest-team.sh visiontest.sh ;;
    "$t"/handoffs/bin/lib/lock.sh)
      only_suites locktest.sh verifytest.sh selftest-reap.sh selftest-overlap.sh fabletest.sh headlesstest.sh selftest-rex.sh budgettest.sh captest.sh selftest-core.sh selftest-leads.sh selftest-team.sh telemetrytest.sh selftest-tmux.sh ;;
    "$t"/handoffs/bin/lib/merge.sh)
      only_suites selftest-core.sh headlesstest.sh lead_handover_test.py selftest-leads.sh selftest-rex.sh selftest-tmux.sh budgettest.sh captest.sh selftest-reap.sh selftest-team.sh telemetrytest.sh core_py_test.py ;;
    "$t"/handoffs/bin/jarvis-headless.py)
      only_suites headlesstest.sh telemetrytest.sh budgettest.sh captest.sh lead_handover_test.py installtest.sh selftest-leads.sh selftest-models.sh core_py_test.py machine_test.py ;;
    "$t"/*.md|"$t"/handoffs/*.md) printf '%s\n' eval/installtest.sh 'brief template' 'skill size limits' eval/selftest-core.sh ;;
    plugins/jarvis/skills/*.md) printf '%s\n' eval/installtest.sh 'skill size limits' eval/selftest-leads.sh ;;
    *) echo ALL ;;
  esac
}
if [ -n "$by_path" ]; then
  note() { [ -n "${SELFTEST_LOCK_HOLDER:-}" ] || echo "selftest: $1" >&2; }  # once: the lease below re-runs this script
  shell=
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    names=$(sections_for "$f")
    case "$names" in "") ;; *) case "$f" in *.sh|*/bin/jarvis) shell=1 ;; esac ;; esac
    filters="${filters:+$filters
}$names"
  done <<EOT
$paths
EOT
  filters=$(printf '%s\n' "$filters" | grep . | sort -u)
  [ -n "$filters" ] || { note "no section covers these files; nothing to run"; exit 0; }
  if printf '%s\n' "$filters" | grep -qx ALL; then
    note "these files need every section"; filters=
  fi
  [ -z "$shell" ] || [ "${BASH_VERSINFO[0]}" -lt 4 ] || note "shell changed: run this again with /bin/bash (3.2) afterwards"
fi
# want <name>: run this section? Under --list it prints the name and says no; picked says
# the same without printing (for a section's skip line and shared fixtures).
matches() { [ -z "$filters" ] || printf '%s\n' "$1" | grep -qiF -- "$filters"; }
picked() { here_too && [ -z "$list" ] && matches "$1"; }
# Under --shard, the sections written out in this file are the last shard's; suite() places the others.
here_too() { [ -z "$shard" ] || [ -n "${placed:-}" ] || [ "$shard" = "$shards" ]; }
want() { here_too || return 1; [ -z "$list" ] || { ! matches "$1" || echo "$1"; return 1; }; picked "$1"; }
if [ -n "$filters" ] && [ -z "$list" ]; then
  names=$("${BASH:-bash}" "$0" --list)
  while IFS= read -r f; do
    printf '%s\n' "$names" | grep -qiF -- "$f" || { echo "selftest: no section matches \"$f\" (see --list)" >&2; exit 2; }
  done <<EOT
$filters
EOT
fi
if [ -n "${SELFTEST_JOBS:-}" ]; then
  jobs=$SELFTEST_JOBS
else
  cpus=$(sysctl -n hw.ncpu 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)
  case "$cpus" in *[!0-9]*|'') cpus=4 ;; esac
  jobs=$((cpus / 2))
  [ "$jobs" -ge 2 ] || jobs=2
  [ "$jobs" -le 4 ] || jobs=4
fi
case "$jobs" in
  *[!0-9]*|'') echo "selftest: SELFTEST_JOBS must be a positive integer" >&2; exit 2 ;;
esac
[ "$jobs" -gt 0 ] 2>/dev/null || { echo "selftest: SELFTEST_JOBS must be a positive integer" >&2; exit 2; }
# One selftest at a time per machine: a perl parent takes an flock on the lease file,
# then runs this script as its child and holds the lock until that child ends. The lock
# never reaches a descendant's fds, so a daemon a test leaks cannot pin it; the kernel
# drops it when the holder dies however it dies, so a stale lease is just taken over.
# A second run says whose turn it is and waits (SELFTEST_LOCK_WAIT=seconds gives up).
# A run nested under the holder (the --filter checks below) already has the lease: it
# would otherwise wait on its own grandparent forever.
lock_held=; lock_p=$PPID
while [ -n "${SELFTEST_LOCK_HOLDER:-}" ] && [ "${lock_p:-0}" -gt 1 ] 2>/dev/null; do
  [ "$lock_p" = "$SELFTEST_LOCK_HOLDER" ] && { lock_held=1; break; }
  lock_p=$(ps -o ppid= -p "$lock_p" 2>/dev/null | tr -d ' ')
done
if [ -z "$list" ] && [ -z "$lock_held" ]; then
  if command -v perl >/dev/null 2>&1; then
    lock_dir=${TMPDIR:-/tmp}
    SELFTEST_LOCK_PATH="${lock_dir%/}/jarvis-selftest.lock" exec perl -MFcntl=:DEFAULT,:flock -e '
      my ($bash, @argv) = @ARGV; my $path = $ENV{SELFTEST_LOCK_PATH}; my $wait = $ENV{SELFTEST_LOCK_WAIT} || 0;
      sysopen(my $lock, $path, O_RDWR | O_CREAT, 0600) or die "selftest: open $path: $!\n";
      if (!flock($lock, LOCK_EX | LOCK_NB)) {
        seek($lock, 0, 0); my $pid = <$lock>; $pid = defined $pid && $pid =~ /(\d+)/ ? $1 : "unknown";
        print STDERR "selftest: another selftest (PID $pid) holds $path; waiting for it to finish\n";
        my $t0 = time;
        until (flock($lock, LOCK_EX | LOCK_NB)) {
          if ($wait > 0 && time - $t0 >= $wait) { print STDERR "selftest: gave up after ${wait}s waiting for PID $pid\n"; exit 75; }
          sleep 1;
        }
      }
      truncate($lock, 0); seek($lock, 0, 0); syswrite($lock, "$$\n");
      $ENV{SELFTEST_LOCK_HOLDER} = $$;
      my $kid = fork; defined $kid or die "selftest: fork: $!\n";
      if (!$kid) { close $lock; exec { $bash } $bash, @argv; die "selftest: exec $bash: $!\n"; }
      $SIG{$_} = sub { kill $_[0], $kid } for qw(INT TERM HUP);
      waitpid($kid, 0);
      exit($? & 127 ? 128 + ($? & 127) : $? >> 8);
    ' "$BASH" "$0" ${selftest_args[@]+"${selftest_args[@]}"}
  fi
  echo "selftest: no perl, so running without the machine-wide lease" >&2
fi
here=$(cd "$(dirname "$0")" && pwd)
jev="$here/../plugins/jarvis/skills/setup/templates/handoffs/bin/jev.sh"
brief="$here/briefs/$(ls "$here/briefs" | head -n 1)"
term="$here/terminals/$(ls "$here/terminals" | head -n 1)"
tpl="$here/../plugins/jarvis/skills/setup/templates"
if [ -n "$list" ]; then tmp=; else tmp=$(mktemp -d "${TMPDIR:-/tmp}/jev-selftest.XXXXXX"); fi
child_pids=('')  # bash 3.2 with set -u treats an empty array expansion as unbound
stop_children() { # each child suite leads a process group of its own: end the whole group
  local pid
  for pid in "${child_pids[@]}"; do [ -z "$pid" ] || kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || :; done
  for pid in "${child_pids[@]}"; do [ -z "$pid" ] || wait "$pid" 2>/dev/null || :; done
}
trap stop_children EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
. "$here/test-env.sh" || exit 1
fails=0
ok() { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); echo "  FAIL  $1" >> "$tmp/failed"; }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }
# body_done <its output> <its status>: after a section's `( … ) | tee <out>`, count the checks that
# failed in it. One that stopped partway prints no FAIL for the checks it never reached.
body_done() {
  [ "$2" = 0 ] || echo "  FAIL  stopped before its end (exit $2): the checks after the last one above never ran" | tee -a "$1"
  fails=$((fails + $(grep -c '^  FAIL' "$1"))); grep '^  FAIL' "$1" >> "$tmp/failed"
}

if want "caller env cleared"; then
  echo "caller env cleared"
  [ -z "${JARVIS_ROLE:-}${JARVIS_BRIEF:-}${JARVIS_RUN:-}${REX_BLOCK:-}${TMUX:-}${TMUX_PANE:-}${SUPERSET_TERMINAL_ID:-}${JARVIS_LOCK_DIR:-}${JARVIS_LOCKS_HELD:-}" ]
  check "no JARVIS_ROLE/BRIEF/RUN, REX_BLOCK, TMUX, SUPERSET_* or an outer lock's JARVIS_LOCK_DIR reaches the tests" $?
fi

if want "checks read their own status"; then
  echo "checks read their own status"
  # check "… $(cmd) …" $? passes cmd's status, not the test's, so it can't fail: keep the status first (rc=$?)
  n=$(grep -nE 'check "([^"]*[^"\\])?\$\([^(].*\$\?$' "$here"/*.sh "$here"/*/*.sh "$here"/*/*/*.sh); [ -z "$n" ]
  check "no check runs a command in its name and then reads \$?${n:+: $(printf '%s\n' "$n" | cut -d: -f1,2 | tr '\n' ' ')}" $((${#n} > 0))
fi

if want "selftest --list and --filter"; then
  echo "selftest --list and --filter"
  mkdir -p "$tmp/st-tmp"
  out=$(TMPDIR="$tmp/st-tmp" "$BASH" "$here/selftest.sh" --list); rc=$?
  [ $rc = 0 ] && printf '%s\n' "$out" | grep -qx 'bin/jarvis (throwaway repo, fake superset) (eval/selftest-core.sh)' && printf '%s\n' "$out" | grep -qx 'setup permission allowlist' \
    && [ -z "$(ls -A "$tmp/st-tmp")" ] && ! printf '%s' "$out" | grep -q '  ok '; check "--list prints the section names, runs nothing and makes no temp dir" $?
  out_list=$out; missing=
  for f in "$here"/selftest-*.sh; do
    case "$f" in */selftest-lib.sh) continue ;; esac
    printf '%s\n' "$out" | grep -qF "(eval/${f##*/})" || missing="$missing ${f##*/}"
  done
  [ -z "$missing" ]; check "--list names every eval/selftest-*.sh child suite${missing:+ (missing:$missing)}" $?
  missing=
  for n in 2 4 5; do
    k=1; out=
    while [ $k -le $n ]; do out="$out$(TMPDIR="$tmp/st-tmp" "$BASH" "$here/selftest.sh" --list --shard $k/$n)
"; k=$((k + 1)); done
    lead=$(printf '%s\n' "$out" | grep -c 'eval/lead_handover_test.py')
    [ "$lead" = $n ] && [ "$(printf '%s' "$out" | sort | uniq -c | awk '$1 > 1' | wc -l | tr -d ' ')" = 1 ] \
      && [ "$(printf '%s' "$out" | sort -u)" = "$(printf '%s\n' "$out_list" | sort -u)" ] || missing="$missing $n"
  done
  [ -z "$missing" ]; check "--shard: every section is in exactly one shard, the lead handover tests shared by all${missing:+ (not of:$missing)}" $?
  missing=   # a suite run a few groups at a time: each of its groups in one of its sections, never none
  for f in $(grep '^suite .* --group ' "$here/selftest.sh" | sed -E 's/.*\(eval\/([^)]*)\).*/\1/' | sort -u); do
    while IFS= read -r n; do
      k=0
      while IFS= read -r g; do case "$n" in *"$g"*) k=$((k + 1)) ;; esac; done <<EOT
$(grep "^suite .*(eval/$f)" "$here/selftest.sh" | grep -oE "\-\-group '[^']+'" | sed "s/^--group '//; s/'\$//")
EOT
      [ $k = 1 ] || missing="$missing $f:$n"
    done <<EOT
$("$BASH" "$here/$f" --list)
EOT
  done
  [ -z "$missing" ]; check "a suite listed by --group: each of its groups runs once${missing:+ (not:$missing)}" $?
  missing=
  for f in 0/2 3/2 2 a/b ''; do "$BASH" "$here/selftest.sh" --list --shard "$f" >/dev/null 2>&1; [ $? = 2 ] || missing="$missing [$f]"; done
  [ -z "$missing" ]; check "--shard that isn't K/N exits 2${missing:+ (not:$missing)}" $?
  TMPDIR="$tmp/st-tmp" "$BASH" "$here/selftest.sh" --filter no-such-section >/dev/null 2>&1; [ $? = 2 ] && [ -z "$(ls -A "$tmp/st-tmp")" ]; check "--filter matching no section exits 2 before any work" $?
  out=$(JARVIS_ROLE=worker JARVIS_BRIEF=b.md JARVIS_RUN=r1 REX_BLOCK=block:abc TMUX=/tmp/x,1,0 JARVIS_LOCK_DIR="$tmp/outer-locks" JARVIS_LOCKS_HELD=suite@x \
    "$BASH" "$here/selftest.sh" --filter 'CALLER ENV' 2>&1); rc=$?
  [ $rc = 0 ] && [ "$(printf '%s\n' "$out" | grep -c '^  ok ')" = 1 ] && printf '%s' "$out" | grep -q '^selftest: all passed'; check "--filter runs only its section, any case; a worker's env is cleared" $?
  # a copy of this script beside one suite that fails: what a failed run leaves to read
  mkdir -p "$tmp/st-copy/eval/briefs" "$tmp/st-copy/eval/terminals"; cp "$here/selftest.sh" "$here/test-env.sh" "$tmp/st-copy/eval/"
  printf 'echo "  ok    fine"; echo "  FAIL  a planted check"; echo "      why it failed"; echo "locktest: 1 failed"; exit 1\n' > "$tmp/st-copy/eval/locktest.sh"
  out=$(TMPDIR="$tmp/st-tmp" "$BASH" "$tmp/st-copy/eval/selftest.sh" --filter eval/locktest.sh 2>&1 | tail -n 7)
  printf '%s\n' "$out" | grep -A2 '^failed checks:' | grep -qx '  FAIL  a planted check' && [ "$(printf '%s\n' "$out" | tail -n 1)" = 'selftest: 1 failed' ]; check "a failed run ends with the failed checks by name" $?
  grep -qx '      why it failed' "$(printf '%s\n' "$out" | sed -n "s/^each suite's whole output: //p")/lock.out"; check "…and names the folder that keeps each suite's whole output" $?
  rm -rf "$tmp/st-tmp" "$tmp/st-copy"; mkdir -p "$tmp/st-tmp"
  st_for() { "$BASH" "$here/selftest.sh" --list "$@" 2>/dev/null; }
  t_dir=plugins/jarvis/skills/setup/templates st_bin=plugins/jarvis/skills/setup/templates/handoffs/bin
  [ "$(st_for --for "$st_bin/jarvis-usage.py")" = 'jarvis usage (eval/usagetest.sh)' ]; check "--for a file with a section of its own picks that section only" $?
  [ "$(st_for --for "$st_bin/jarvis-usage.py" --for "$st_bin/lib/host-rex.sh" | wc -l | tr -d ' ')" = 2 ]; check "--for twice picks both files' sections" $?
  out=$(st_for --for "$st_bin/lib/spawn.sh")
  printf '%s\n' "$out" | grep -q 'eval/captest.sh' && printf '%s\n' "$out" | grep -q '^launch URL' && ! printf '%s\n' "$out" | grep -q 'eval/installtest.sh'; check "--for a shared file few suites run picks those and the short sections" $?
  [ "$(st_for --for "$st_bin/lib/core.sh")" = "$out_list" ] && [ "$(st_for --for "$st_bin/jarvis-usage.py" --for no/such/file)" = "$out_list" ]; check "--for shared code, or a path it can't place, picks every section" $?
  out=$(st_for --for "$(cd "$here/.." && ls eval/terminals/41-*.txt)"); missing=
  for f in $(grep -lE '/terminals/|^def capture\(' "$here"/*test.sh "$here"/selftest-*.sh "$here"/*_test.py); do
    printf '%s\n' "$out_list" | grep -qF "(eval/${f##*/})" || continue
    printf '%s\n' "$out" | grep -qF "(eval/${f##*/})" || missing="$missing ${f##*/}"
  done
  [ -n "$out" ] && [ -z "$missing" ]; check "--for a terminal fixture picks every suite that reads them${missing:+ (missing:$missing)}" $?
  [ -z "$(st_for --for site/index.html --for README.md)" ]; check "--for files no section reads picks none" $?
  missing=
  for f in $(sed -n '/^sections_for() {/,/^}/p' "$here/selftest.sh" | sed -nE 's/^[^)]*\) (echo|printf) (.*);;$/\2/p' | grep -oE 'eval/[A-Za-z0-9_.-]+'); do
    printf '%s\n' "$out_list" | grep -qF "$f" || missing="$missing $f"
  done
  for f in $(sed -n '/^sections_for() {/,/^}/p' "$here/selftest.sh" | sed -n 's/^ *only_suites \(.*\) ;;$/\1/p'); do
    printf '%s\n' "$out_list" | grep -qF "(eval/$f)" || missing="$missing $f"
  done
  [ -z "$missing" ]; check "every section --for names exists${missing:+ (missing:$missing)}" $?
  # a suite that names one of the files listed with `only_suites` belongs in that list
  missing=
  for f in $(sed -n '/^sections_for() {/,/^}/p' "$here/selftest.sh" | grep -B1 '^ *only_suites ' | grep -oE 'handoffs/bin/[A-Za-z0-9_./-]+'); do
    out=$(st_for --for "$t_dir/$f")
    for name in $(grep -lE "(^|[^A-Za-z0-9_-])$(printf '%s' "${f##*/}" | sed 's/\./\\./g')([^A-Za-z0-9_]|\$)" "$here"/*test.sh "$here"/selftest-*.sh "$here"/*_test.py); do
      printf '%s\n' "$out_list" | grep -qF "(eval/${name##*/})" || continue
      printf '%s\n' "$out" | grep -qF "(eval/${name##*/})" || missing="$missing ${f##*/}:${name##*/}"
    done
  done
  [ -z "$missing" ]; check "--for picks every suite that names a file it narrows${missing:+ (missing:$missing)}" $?
fi

if want "fail-open"; then
  echo "fail-open"
  out=$(env -u TYPESAFE_API_KEY "$jev" brief "$brief" 2>&1); rc=$?
  [ $rc = 0 ] && printf '%s' "$out" | grep -q '^jev: skipped'; check "brief without a key skips, exit 0" $?
  out=$(env -u TYPESAFE_API_KEY "$jev" triage --file "$term" 2>&1); rc=$?
  [ $rc = 0 ] && printf '%s\n' "$out" | grep -qF "$(grep . "$term" | tail -n 1)"; check "triage without a key falls back to the raw tail, exit 0" $?
  start=$(date +%s)
  out=$(TYPESAFE_API_KEY=selftest TYPESAFE_API_URL=http://127.0.0.1:9/ "$jev" brief "$brief" 2>&1); rc=$?
  [ $rc = 0 ] && printf '%s' "$out" | grep -q '^jev: skipped'; check "brief with the API unreachable skips, exit 0" $?
  [ $(( $(date +%s) - start )) -le 20 ]; check "…and gives up within 20s" $?
  out=$(env -u TYPESAFE_API_KEY "$jev" outcome "$brief" clean 2>&1); rc=$?
  [ $rc = 0 ] && ! printf '%s' "$out" | grep -q 'TYPESAFE_API_KEY not set'; check "outcome needs no key" $?
  [ ! -e "$JEV_LOG_DIR/log.jsonl" ] || ! grep -q '"kind":"brief"' "$JEV_LOG_DIR/log.jsonl"; check "skipped calls log no verdict" $?
fi

if want "request shape (--dry-run)" && command -v jq >/dev/null 2>&1; then
  echo "request shape (--dry-run)"
  p=$(env -u TYPESAFE_API_KEY "$jev" --dry-run brief "$brief" 2>/dev/null)
  printf '%s' "$p" | jq -e '(.questions | length) == 13 and (.state | type) == "string" and .model != null' >/dev/null; check "brief: 13 questions, string state, a model" $?
  printf '%s' "$p" | jq -e '.state | test("(^|\n)(worker|model|effort):") | not' >/dev/null; check "brief: Jarvis's model choice is stripped from the state" $?
  printf '%s' "$p" | jq -e '[.questions[] | .type] | unique - ["noul","score","choice"] == []' >/dev/null; check "brief: only noul/score/choice questions" $?
  p=$(env -u TYPESAFE_API_KEY "$jev" --dry-run triage --file "$term" 2>/dev/null)
  printf '%s' "$p" | jq -es '.[0].questions | has("state") and has("repeating")' >/dev/null; check "triage: state + repeating questions" $?
elif picked "request shape (--dry-run)"; then
  echo "request shape: skipped (jq not installed)"
fi

# A fake curl stands in for the API: it keeps its arguments and the header it was handed by
# file, and answers with $JEV_FAKE_RESP.
if want "API call" && command -v jq >/dev/null 2>&1; then
  echo "API call"
  mkdir -p "$tmp/api/bin"
  cat > "$tmp/api/bin/curl" <<'EOT'
#!/bin/sh
printf '%s\n' "$@" > "$JEV_FAKE_DIR/argv"
for a in "$@"; do case "$a" in @-) ;; @*) cat "${a#@}" > "$JEV_FAKE_DIR/header" ;; esac; done
cat > /dev/null
printf '%s\n200 0.1' "$JEV_FAKE_RESP"
EOT
  chmod +x "$tmp/api/bin/curl"
  api_triage() { # $1 = the confidence the API answers with, as JSON
    PATH="$tmp/api/bin:$PATH" JEV_FAKE_DIR="$tmp/api" TYPESAFE_API_KEY=selftest-canary \
      JEV_FAKE_RESP='{"answers":{"state":{"choice":"working","confidence":'"$1"'},"repeating":{"noul":0}}}' \
      "$BASH" "$jev" triage --file "$term" 2>&1
  }
  out=$(api_triage 0.95)
  [ "$(printf '%s\n' "$out" | wc -l | tr -d ' ')" = 1 ] && printf '%s' "$out" | grep -q 'working (0.95)$'; check "a confident working verdict is one line" $?
  [ "$(cat "$tmp/api/header")" = 'Authorization: Bearer selftest-canary' ]; check "the key reaches curl in the header" $?
  [ -s "$tmp/api/argv" ] && ! grep -q selftest-canary "$tmp/api/argv"; check "…and is never in its arguments" $?
  out=$(api_triage 0.3); [ "$(printf '%s\n' "$out" | wc -l)" -gt 1 ]; check "a working verdict under the floor shows the screen" $?
  out=$(api_triage '"system(\"touch '"$tmp"'/api/ran\")+1"')
  [ ! -e "$tmp/api/ran" ]; check "a confidence that is code is never run" $?
  [ "$(printf '%s\n' "$out" | wc -l)" -gt 1 ]; check "…and shows the screen, as no confidence" $?
  mkdir -p "$tmp/api/log" && printf '%s\n' \
    '{"kind":"brief","brief":"a.md","jarvis":{"model":"gemini-4-neon-high","tier":null},"jev_tier":"light","lint":{"files":1,"pattern":1,"done":1,"fence":1}}' \
    '{"kind":"brief","brief":"b.md","jarvis":{"model":"opus","tier":"workhorse"},"jev_tier":"light","lint":{"files":1,"pattern":1,"done":1,"fence":1}}' \
    '{"kind":"outcome","brief":"a.md","outcome":"escalated"}' > "$tmp/api/log/log.jsonl"
  out=$(JEV_LOG_DIR="$tmp/api/log" "$BASH" "$jev" report 2>&1)
  [ $? = 0 ] && printf '%s' "$out" | grep -q '^Jev vs Jarvis tier: .*unknown: 1' && printf '%s' "$out" | grep -q 'jev lower: 1'; check "report: a brief whose model has no known tier counts as unknown" $?
elif picked "API call"; then
  echo "API call: skipped (jq not installed)"
fi

if want "masking"; then
  echo "masking"
  # Token shapes are split with "" and joined at run time, so no token-shaped
  # literal sits in the repo.
  eval "$(awk '/^clean\(\) \{/{p=1} p{print} p&&/^}/{exit}' "$jev")"
  export SELFTEST_DEPLOY_TOKEN="literal-env-value-xyz123"
  masked=$(sed 's/""//g' <<EOT | clean
DATABASE_URL=postgres://app:hunter2secret@db.internal:5432/notes
password: "correct horse battery"
  "api_key": "abcd1234efgh",
clientSecret=qqqq1111wwww
-----BEGIN RSA PRIVATE KEY-----
MIIEowIBAAKCAQEA1234
-----END RSA PRIVATE KEY-----
gh""p_FAKE1234567890abcdefgh github""_pat_11ABCDEFG0123456789abcdefgh
AI""zaSyA1234567890abcdefghijklmnopqrstuv s""k_live_FAKE1234567890abcdef
h""f_FAKEabcdefghijklmnopqrstuv s""k-ant-FAKE-abcdefghijklmnop
Authorization: Bearer abcdefghijklmnop123456
Set-Cookie: sid=s3ss10nvalue123; Path=/
echo literal-env-value-xyz123
Keybindings: src/keys.ts and tokenizer: fast-bpe-v2
Tests: 12 passed, 0 failed
EOT
  )
  for leak in hunter2secret "correct horse" abcd1234efgh qqqq1111wwww MIIEow FAKE AIzaSy abcdefghijklmnop123456 s3ss10nvalue123 literal-env-value; do
    printf '%s' "$masked" | grep -q -- "$leak"; [ $? != 0 ]; check "masks $leak" $?
  done
  for keep in "src/keys.ts" "fast-bpe-v2" "12 passed" "db.internal:5432/notes"; do
    printf '%s' "$masked" | grep -q -- "$keep"; check "keeps $keep" $?
  done
fi

# A helper of bin/jarvis, run on its own from the template's source: the OpenCode plugin's
# URL in a launch line (a checkout path with a space, # ? and %).
if want "launch URL"; then
  echo "launch URL"
  fn() { awk -v n="$1" 'index($0, n "() {") == 1 {p=1; one = /\}( *#.*)?$/} p {print} p && (one || /^}$/) {exit}' "$jbin" "${jbin%/*}/lib"/*.sh; }  # a function of the script or its lib/, whole
  jbin="$here/../plugins/jarvis/skills/setup/templates/handoffs/bin/jarvis"
  if command -v node >/dev/null 2>&1; then
    # shellcheck disable=SC2034 # the variables are read by the functions eval'd inside
    (
      ROOT="$tmp/we ird#q?p%25/repo"; H=handoffs; STATE=$H/.jarvis; BIN=$H/bin; SPAWN_BRIEF=handoffs/briefs/x.md
      mkdir -p "$ROOT/$STATE/launch" && cd "$ROOT" || exit 1
      eval "$(fn tmux_sq)"; eval "$(fn url_path)"; eval "$(fn tmux_opencode_plugin)"; eval "$(fn tmux_event_lines)"
      tmux_event_lines opencode > "$tmp/oc-line.sh"
      unset OPENCODE_CONFIG_CONTENT; . "$tmp/oc-line.sh"
      got=$(node --input-type=module -e '
        import { fileURLToPath } from "node:url";
        const u = JSON.parse(process.env.OPENCODE_CONFIG_CONTENT).plugin[0];
        const m = await import(u);
        console.log(fileURLToPath(u) + "|" + typeof m.JarvisEvents);')
      [ "$got" = "$ROOT/$STATE/launch/opencode-events.js|function" ]
      check "opencode plugin URL: a checkout path with a space, #, ? and % loads the plugin file" $?
    ) | tee "$tmp/ocurl.out"
    body_done "$tmp/ocurl.out" "${PIPESTATUS[0]}"
  else
    echo "  (plugin URL check skipped: no node)"
  fi
  (
    eval "$(fn url_path)"
    tb=$(printf '\t'); cr=$(printf '\r'); lf='
'
    [ "$(url_path "/a${tb}b")" = "/a%09b" ] && [ "$(url_path "/a${cr}b")" = "/a%0Db" ] \
      && [ "$(url_path "/a${lf}b")" = "/a%0Ab" ] && [ "$(url_path "/a b#c?d%e")" = "/a%20b%23c%3Fd%25e" ]
    check "url_path: a tab, CR and LF are percent-encoded, % first (no %25 of the new %0A)" $?
  ) | tee "$tmp/up.out"
  body_done "$tmp/up.out" "${PIPESTATUS[0]}"
fi

# bin/jarvis sources lib/ from beside its real file: called through symlinks that live
# elsewhere (no lib/ next to them) and by a relative path, it still finds it; with no
# lib/ at all, commands stop with a pointer to setup and the hooks' fast paths stay silent.
if want "lib/ beside bin/jarvis"; then
  echo "lib/ beside bin/jarvis"
  (
    tpl="$here/../plugins/jarvis/skills/setup/templates"; lr="$tmp/lr/repo"; export JARVIS_HOME="$tmp/lr/jh"
    mkdir -p "$lr/sub" "$tmp/lr/links" "$JARVIS_HOME" && cd "$lr" || exit 1
    git init -q && cp -R "$tpl/handoffs" . \
      && sed -e 's/{{MAX_CLAUDE}}/3/' -e 's/{{AMBER}}/50/' -e 's/{{RED}}/75/' "$tpl/handoffs/jarvis.conf" > handoffs/jarvis.conf
    now=$(date +%s)
    echo "{\"five_hour\":{\"used_percentage\":30,\"resets_at\":$((now + 2 * 3600))},\"ts\":$now}" > "$JARVIS_HOME/usage.json"
    ln -s ../repo/handoffs/bin/jarvis "$tmp/lr/links/rel"; ln -s "$lr/handoffs/bin/jarvis" "$tmp/lr/links/abs"
    ln -s rel "$tmp/lr/links/rel2"
    for l in rel abs rel2; do
      out=$(cd sub && "$BASH" "$tmp/lr/links/$l" band 2>&1); rc=$?
      [ $rc = 0 ] && printf '%s' "$out" | grep -Eq '^(green|amber|red) '; check "band through the $l symlink, from a subdirectory: lib/ found beside the real file" $?
    done
    out=$(cd handoffs && "$BASH" bin/jarvis band 2>&1); rc=$?
    [ $rc = 0 ] && printf '%s' "$out" | grep -Eq '^(green|amber|red) '; check "band as bin/jarvis from handoffs/" $?
    # the Python core rides along in lib/jarvis_core/: launched, its config round-tripped through one _bridge call
    for l in rel abs rel2; do
      out=$(cd sub && "$BASH" "$tmp/lr/links/$l" _core selfcheck 2>&1); rc=$?
      [ $rc = 0 ] && printf '%s\n' "$out" | grep -q "^package: $(pwd -P)/handoffs/bin/lib/jarvis_core\$" && printf '%s\n' "$out" | tail -n 1 | grep -qx 'selfcheck: ok'
      check "_core selfcheck through the $l symlink, from a subdirectory: the core beside the real file" $?
    done
    out=$(cd handoffs && "$BASH" bin/jarvis _core selfcheck 2>&1); rc=$?
    [ $rc = 0 ] && printf '%s\n' "$out" | grep -q '^config: [0-9]* settings, the same in a fresh bash through the bridge'; check "_core selfcheck as bin/jarvis from handoffs/" $?
    [ -z "$(find "$lr/handoffs" -name __pycache__)" ]; check "…and no __pycache__ written anywhere" $?
    rm -rf handoffs/bin/lib
    out=$("$BASH" handoffs/bin/jarvis status 2>&1); rc=$?
    [ $rc = 1 ] && [ "$out" = "jarvis: no $PWD/handoffs/bin/lib/ beside bin/jarvis — re-run jarvis:setup" ]
    check "no lib/: status exits 1, pointing at jarvis:setup" $?
    out=$(echo '{"hook_event_name":"Stop"}' | JARVIS_ROLE=worker JARVIS_BRIEF=handoffs/briefs/x.md "$BASH" handoffs/bin/jarvis hook event stop 2>&1); rc=$?
    [ $rc = 0 ] && [ -z "$out" ]; check "no lib/: hook event stop exits 0, silent" $?
    out=$(echo '{"tool_name":"Edit","tool_input":{"file_path":"app.txt"}}' | "$BASH" handoffs/bin/jarvis hook pretool 2>&1); rc=$?
    [ $rc = 0 ] && [ -z "$out" ]; check "no lib/: hook pretool on other input exits 0, silent" $?
    err=$(echo '{"prompt":"hi"}' | "$BASH" handoffs/bin/jarvis hook prompt 2>&1 >/dev/null); rc=$?
    [ $rc = 1 ] && printf '%s' "$err" | grep -q 're-run jarvis:setup$'; check "no lib/: hook prompt exits 1, the message on stderr" $?
  ) | tee "$tmp/lib.out"
  body_done "$tmp/lib.out" "${PIPESTATUS[0]}"
fi

if want "brief template"; then
  echo "brief template"
  body=$(awk '/^```bash verify/ {on = 1; next} on && /^```/ {exit} on' "$here/../plugins/jarvis/skills/setup/templates/handoffs/briefs/TEMPLATE.md")
  printf '%s\n' "$body" | grep -qx '<.*>' && ! "$BASH" -n -c "$body" 2>/dev/null; check "its verify block is a placeholder bash won't run" $?
fi

# Child suites run up to SELFTEST_JOBS at once, the longest declared first so none is left
# running alone at the end (re-sort when a suite's time changes much). A free slot is refilled as soon as any child exits (bash 3.2 has
# no wait -n: a reaped child fails kill -0, and wait still returns its status); each child's
# output is printed in declaration order once it and every one before it are done.
child_names=(); child_scripts=(); child_stems=(); child_rcs=(); child_secs=(); child_total=0; child_next=0; child_running=0
reap_children() {
  local i=$child_next rc
  while [ "$i" -lt "$child_total" ]; do
    if [ -n "${child_pids[$i]}" ] && ! kill -0 "${child_pids[$i]}" 2>/dev/null; then
      rc=0; wait "${child_pids[$i]}" || rc=$?
      child_pids[$i]=; child_rcs[$i]=$rc; child_secs[$i]=$((SECONDS - ${child_secs[$i]})); child_running=$((child_running - 1))
    fi
    i=$((i + 1))
  done
}
print_child() {
  local i=$child_next rc=${child_rcs[$child_next]} n
  echo "${child_names[$i]} [${child_secs[$i]}s]"
  if [ "${child_scripts[$i]%.py}" != "${child_scripts[$i]}" ]; then  # a python unittest suite: its own summary
    tail -n 3 "$tmp/${child_stems[$i]}.out" | sed 's/^/  /'
    [ "$rc" = 0 ] && grep -Eqx 'OK( \(skipped=[0-9]+\))?' "$tmp/${child_stems[$i]}.out"; check "python3 -I -B eval/${child_scripts[$i]} passes" $?
    [ "$rc" = 0 ] || sed -n '/^=====*$/,$p' "$tmp/${child_stems[$i]}.out" | head -n 200 | sed 's/^/    /'
  else
    cat "$tmp/${child_stems[$i]}.out"
    if [ "$rc" != 0 ] || ! grep -q "^${child_scripts[$i]%.sh}: all passed" "$tmp/${child_stems[$i]}.out"; then
      n=$(grep -c '^  FAIL' "$tmp/${child_stems[$i]}.out")
      { echo "eval/${child_scripts[$i]} (exit $rc):"; grep '^  FAIL' "$tmp/${child_stems[$i]}.out" || echo "  stopped before its end, with no failed check"; } >> "$tmp/failed"
      fails=$((fails + (n > 0 ? n : 1)))
    fi
  fi
  child_next=$((child_next + 1))
}
# children_until <n>: reap and print until at most n children are still running
children_until() {
  while :; do
    reap_children
    while [ "$child_next" -lt "$child_total" ] && [ -z "${child_pids[$child_next]}" ]; do print_child; done
    [ "$child_running" -gt "$1" ] || return 0
    sleep 0.2
  done
}
export GROUP_JOBS=1   # eval/groups.sh: whole suites run side by side here, so each runs its groups in order
# Under --shard each suite goes to the shard with the least to do so far, the same way in all of
# them: what runs where depends only on this list, never on a --filter.
# The last one starts with the sections above and below and what CI runs beside it.
loads=(); i=1; shard_extra=150
while [ "$i" -le "$shards" ]; do loads[$i]=0; i=$((i + 1)); done
loads[$shards]=$shard_extra
place() { # $1 = its seconds: is it this shard's?
  [ -n "$shard" ] || return 0
  local i=1 to=1
  while [ "$i" -le "$shards" ]; do [ "${loads[$i]}" -ge "${loads[$to]}" ] || to=$i; i=$((i + 1)); done
  loads[$to]=$((${loads[$to]} + $1))
  [ "$to" = "$shard" ]
}
suite() { # <its seconds, one at a time> <section name> <script> <stem> [<the script's arguments>…]
  local mine=1 placed=1
  [ -n "${everywhere:-}" ] || place "$1" || mine=
  shift
  [ -n "$mine" ] && want "$1" || return 0
  child_names[$child_total]=$1
  child_scripts[$child_total]=$2
  child_stems[$child_total]=$3
  local script=$2 stem=$3
  shift 3
  case "$script" in *.py) set -- env CORE_TEST_BASH="$BASH" python3 -I -B "$here/$script" "$@" ;; *) set -- "$BASH" "$here/$script" "$@" ;; esac
  # a process group of its own (stop_children ends it whole), when perl is there to make one
  if command -v perl >/dev/null 2>&1; then
    ( exec perl -e 'setpgrp(0, 0); exec { $ARGV[0] } @ARGV or die "selftest: exec $ARGV[0]: $!\n"' "$@" ) > "$tmp/$stem.out" 2>&1 &
  else
    ( exec "$@" ) > "$tmp/$stem.out" 2>&1 &
  fi
  child_pids[$child_total]=$!; child_secs[$child_total]=$SECONDS
  child_total=$((child_total + 1)); child_running=$((child_running + 1))
  children_until $((jobs - 1))
}
# The first number: its seconds on CI's macOS runner (each section's time is in the log), for
# the order and the shards. A python suite's is its time there by the CPUs it keeps busy.
# The python suites run their own tests side by side (eval/partest.py), so each has the machine
# to itself, first: a process per CPU, or SELFTEST_JOBS when it is given.
export PARTEST_JOBS="${SELFTEST_JOBS:-}"
suite_alone() { suite "$@"; children_until 0; }
# the longest by far: each shard runs its share of the tests, so it weighs the same on all
everywhere=1
suite_alone 585 "lead handover state and quota policy (eval/lead_handover_test.py)" lead_handover_test.py lead_handover ${shard:+--shard "$shard/$shards"}
everywhere=
suite_alone 51 "core_py (eval/core_py_test.py)" core_py_test.py core_py
suite_alone 45 "PR polling (eval/pr_watch_test.py)" pr_watch_test.py pr_watch
suite_alone 9 "machine load and selftest tmux (eval/machine_test.py)" machine_test.py machine
suite_alone 3 "landing a pull request (eval/pr_land_test.py)" pr_land_test.py pr_land
suite_alone 5 "running tests side by side (eval/partest_test.py)" partest_test.py partest
suite 172 "installer (eval/installtest.sh)" installtest.sh install
suite 125 "claude caps and band (eval/captest.sh)" captest.sh cap
suite 120 "headless host: one checkout's runs (eval/headlesstest.sh)" headlesstest.sh headless_runs --group 'HL02'
suite 120 "headless host: the rest (eval/headlesstest.sh)" headlesstest.sh headless_rest --group 'HL01' --group 'HL07' --group 'HL11' --group 'HL12'
suite 115 "bin/jarvis leftovers, lifecycle and doctor (eval/selftest-reap.sh)" selftest-reap.sh reap
suite 107 "bin/jarvis (throwaway repo, fake superset) (eval/selftest-core.sh)" selftest-core.sh core
suite 90 "worker budgets: minutes (eval/budgettest.sh)" budgettest.sh budget_minutes --group 'minutes, the ask'
suite 90 "worker budgets: estimates and respawns (eval/budgettest.sh)" budgettest.sh budget_estimates --group 'estimate, context'
suite 82 "fable gate (eval/fabletest.sh)" fabletest.sh fable
suite 80 "bin/jarvis git-ignored handoffs, agy and non-Claude leads: agy (eval/selftest-leads.sh)" selftest-leads.sh leads_agy --group 'git-ignored' --group 'agy workers' --group 'Jarvis on agy'
suite 78 "vision capture and Bash guard (eval/visiontest.sh)" visiontest.sh vision
suite 75 "merge --verify (eval/verifytest.sh)" verifytest.sh verify
suite 74 "bin/jarvis git-ignored handoffs, agy and non-Claude leads: managed (eval/selftest-leads.sh)" selftest-leads.sh leads_managed --group 'managed leads'
suite 72 "bin/jarvis git-ignored handoffs, agy and non-Claude leads: codex and opencode (eval/selftest-leads.sh)" selftest-leads.sh leads_codex --group 'codex and opencode'
suite 70 "telemetry ledger and producers (eval/telemetrytest.sh)" telemetrytest.sh telemetry
suite 61 "bin/jarvis watch fast paths (eval/selftest-fastpath.sh)" selftest-fastpath.sh fastpath
suite 48 "spawn overlap (eval/selftest-overlap.sh)" selftest-overlap.sh overlap
suite 48 "tmux host (eval/selftest-tmux.sh)" selftest-tmux.sh tmux
suite 40 "bin/jarvis hook events (eval/selftest-events.sh)" selftest-events.sh events
suite 34 "watch wake delivery (eval/waketest.sh)" waketest.sh wake
suite 30 "worker budgets: headless (eval/budgettest.sh)" budgettest.sh budget_headless --group 'headless workers'
suite 21 "jarvis models (fake CLIs) (eval/selftest-models.sh)" selftest-models.sh models
suite 16 "bin/jarvis team mode (eval/selftest-team.sh)" selftest-team.sh team
suite 16 "rex host (fake rex) (eval/selftest-rex.sh)" selftest-rex.sh rex
suite 13 "jarvis usage (eval/usagetest.sh)" usagetest.sh usage
suite 10 "jarvis lock (eval/locktest.sh)" locktest.sh lock
suite 6 "what the shell suites share (eval/groupstest.sh)" groupstest.sh groups
suite 6 "ultron host (eval/selftest-ultron.sh)" selftest-ultron.sh ultron  # needs ultron for the live part
suite 2 "provider report from a view of the ledgers (eval/provider_view_test.py)" provider_view_test.py provider_view
children_until 0

# Keep setup's no-prompt surface equal to the security-reviewed command set.
if want "setup permission allowlist"; then
  echo "setup permission allowlist"
  python3 - "$tpl/.claude/settings.json" <<'PY'
import json, sys
allow = json.load(open(sys.argv[1], encoding="utf-8"))["permissions"]["allow"]
paths = ("handoffs/bin/jarvis ", "./handoffs/bin/jarvis ")
commands = ("start", "status", "band", "sessions", "resources", "doctor", "read *", "log *",
            "lessons status", "lessons show", "lessons show *", "usage")
expected = ["Bash(" + path + command + ")" for command in commands for path in paths]
raise SystemExit(0 if allow == expected else 1)
PY
  check "only reviewed Jarvis commands are allowed without a prompt, in both path spellings" $?
fi

# Nothing above (nor a developer's run) may leave python's cache in the templates: install.sh would skip it, but it must not exist
if want "no __pycache__ in the templates"; then
  echo "no __pycache__ in the templates"
  [ -z "$(find "$tpl" -name __pycache__ -o -name '*.pyc')" ]; check "find plugins/jarvis/skills/setup/templates -name __pycache__ is empty" $?
fi

# agy refuses a skill over 24000 bytes; setup keeps its detail in references/
if want "skill size limits"; then
  echo "skill size limits"
  skills=$(dirname "$(dirname "$tpl")")
  [ "$(wc -c < "$skills/run/SKILL.md")" -lt 24000 ]; check "run/SKILL.md is under agy's 24000-byte skill limit" $?
  [ "$(wc -c < "$skills/setup/SKILL.md")" -lt 24000 ]; check "setup/SKILL.md is under agy's 24000-byte skill limit" $?
  [ -s "$skills/setup/references/inventory.md" ] && [ -s "$skills/setup/references/upgrading.md" ]; check "setup/references/inventory.md and upgrading.md exist and are not empty" $?
  # every worker reads these at launch: keep them small
  [ "$(wc -c < "$tpl/AGENTS.md")" -lt 8192 ]; check "templates/AGENTS.md is under 8192 bytes" $?
  [ "$(wc -c < "$tpl/handoffs/briefs/TEMPLATE.md")" -lt 4096 ]; check "handoffs/briefs/TEMPLATE.md is under 4096 bytes" $?
  # spawn.sh's own prompt lines, run with --after and a 60-char brief path for each worker with a sentence of its own
  prompt_src=$(sed -n '/^  prompt="You are a Jarvis worker/,/Put every question in one first handoff/p' "$tpl/handoffs/bin/lib/spawn.sh")
  prompt_len=$(for w in agy claude; do
    brief=$(printf 'handoffs/briefs/%042d.md' 0) after=$(printf 'handoffs/%047d.md' 0) worker=$w perms=auto bash -c "$prompt_src"'; printf %s "$prompt" | wc -c'
  done | tr -d ' ' | sort -n | tail -n 1)
  [ -n "$prompt_src" ] && [ "${prompt_len:-9999}" -gt 100 ] && [ "$prompt_len" -lt 512 ]; check "the worst-case worker launch prompt is under 512 bytes ($prompt_len)" $?
fi

[ -z "$list" ] || exit 0
if [ "$fails" != 0 ]; then
  find "${TMPDIR:-/tmp}/" -maxdepth 1 -type d -name 'jarvis-selftest-failed.*' -user "$(id -u)" -mtime +2 -exec rm -rf {} + 2>/dev/null
  echo; echo "failed checks:"; head -n 30 "$tmp/failed"
  n=$(wc -l < "$tmp/failed"); [ "$n" -le 30 ] || echo "  … and $((n - 30)) more lines, in failed.out"
  mv "$tmp/failed" "$tmp/failed.out"
  keep=$(mktemp -d "${TMPDIR:-/tmp}/jarvis-selftest-failed.XXXXXX") && cp "$tmp"/*.out "$keep/" && echo "each suite's whole output: $keep"
fi
rm -rf "$tmp"
echo; [ "$fails" = 0 ] && echo "selftest: all passed" || { echo "selftest: $fails failed"; exit 1; }
exit # inside the group: bash never reads past it
}
