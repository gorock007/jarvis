# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
# ---------------------------------------------------------------- runs

# One file per spawn, handoffs/.jarvis/runs/<run>, run = the terminal id the host
# returned: "key: value" lines (run, brief, agent, model, effort, host, spawned,
# state, ended, reason, outcome); state is running | merged | closed | lost. It
# holds what spawn and close decided. Whether a process is alive is asked of ps,
# Claude Code's session records and the host each time, never stored. A headless run
# (hl-…) is a logical handle, not a process: it stays running after its CLI exits,
# until review, merge or close; headless_invocation, headless_phase, headless_exit and
# headless_log summarize the helper's own state (handoffs/.jarvis/headless/<run>/).
# The queries, stop_run, jarvis close and _run-set are the Python core's
# (lib/jarvis_core/runs.py, procs.py); the wrappers below ask it for the bash modules.
RUNS="$STATE/runs"

run_ok() { case "$1" in ""|.|..|*[!A-Za-z0-9_%.-]*) return 1 ;; esac; }

# Every update is read, merged and moved into place under a kernel flock on the
# record's own lock file, handoffs/.jarvis/run-locks/<run>.write-lock (outside runs/,
# so runs_of never reads one), so merge --verify, watch and close writing at once
# don't lose each other's keys. jarvis-verify.py writes through _run-set, the same lock.
RUN_SET_PL='
use strict; use warnings; use Fcntl qw(:DEFAULT :flock);
my ($lk, $f, $need, $ck, $cv, @kv) = @ARGV;
sysopen(my $l, $lk, O_RDWR | O_CREAT, 0600) or die "jarvis: cannot open $lk: $!\n";
flock($l, LOCK_EX) or die "jarvis: cannot lock $lk: $!\n";
exit 4 if $need && !-f $f;
my @r;
if (open(my $in, "<", $f)) { @r = <$in>; close $in; chomp @r }
if (length $ck) { my ($v) = map { substr($_, length($ck) + 2) } grep { index($_, "$ck: ") == 0 } @r; exit 3 if ($v // "") ne $cv }
while (@kv >= 2) {
  my ($k, $v) = splice @kv, 0, 2;
  $v =~ s/\n/ /g;
  my ($done, @o) = (0);
  for (@r) { if (index($_, "$k: ") == 0 || $_ eq "$k:") { push @o, "$k: $v" unless $done++; next } push @o, $_ }
  push @o, "$k: $v" unless $done;
  @r = @o;
}
(my $tmp = $f) =~ s{([^/]*)$}{.tmp.$1.$$};
sysopen(my $o, $tmp, O_WRONLY | O_CREAT | O_TRUNC, 0600) or die "jarvis: cannot write $tmp: $!\n";
print $o map { "$_\n" } @r;
close $o or die "jarvis: cannot write $tmp: $!\n";
rename $tmp, $f or do { unlink $tmp; die "jarvis: cannot replace $f: $!\n" };
'

run_write() { # $1 = run, $2 = 1: only an existing record (else exit 4), $3 $4 = only while key $3 is $4 (else exit 3; "" = always), then <key> <value> pairs
  local lk="$STATE/run-locks"
  [ "$RUNS" = "$STATE/runs" ] || lk="$lk/${RUNS##*/}"
  mkdir -p "$RUNS" "$lk" || return 1
  perl -e "$RUN_SET_PL" "$lk/$1.write-lock" "$RUNS/$1" "$2" "$3" "$4" "${@:5}"
}

run_set() { # $1 = run, then <key> <value> pairs
  local run=$1 f tmp tm=""
  run_ok "$run" || return 1
  shift
  case " $* " in *" state "*|*" spawned "*) tm=1 ;; esac   # a lifecycle fact, for run_telemetry
  if have perl; then run_write "$run" 0 "" "" "$@"; run_telemetry "$run" "$tm"; return; fi
  [ -n "${RUN_SET_WARNED:-}" ] || echo "jarvis: no perl here, so run records are written without their lock; an update made at the same moment can be lost" >&2
  RUN_SET_WARNED=1
  mkdir -p "$RUNS" && tmp=$(mktemp "$RUNS/.tmp.XXXXXX") || return 1
  f="$RUNS/$run"
  [ -f "$f" ] && cat "$f" > "$tmp"
  while [ $# -ge 2 ]; do
    J_V=$(printf '%s' "$2" | tr '\n' ' ') awk -v k="$1" '
      index($0, k ": ") == 1 || $0 == k ":" { if (!done) print k ": " ENVIRON["J_V"]; done = 1; next }
      {print} END { if (!done) print k ": " ENVIRON["J_V"] }' "$tmp" > "$tmp.n" && mv "$tmp.n" "$tmp"
    shift 2
  done
  mv "$tmp" "$f"
  run_telemetry "$run" "$tm"
}

# Telemetry (lib/telemetry.sh, jarvis-telemetry.py), after the record's lock is let go and
# never through run_set: a record that says it was spawned is its run's registry start, one
# that then says merged, closed or lost is its end (a spawn that failed: outcome failed).
# Best effort and silent, the caller's status kept. Event ids come from the run, its spawn
# and its state, so a repeat, or the same fact from the Python core (runs.py), is one event.
run_telemetry() { # $1 = run, $2 = non-empty when the write named state or spawned
  local s=$? sp st en br ag md why ms="" out
  [ "$s" = 0 ] && [ -n "${2:-}" ] && type telemetry_emit >/dev/null 2>&1 || return "$s"
  { IFS= read -r sp; IFS= read -r st; IFS= read -r en; IFS= read -r br; IFS= read -r ag; IFS= read -r md; IFS= read -r why; } <<EOF
$(awk 'function v(k) { return (k in r) ? r[k] : "" }
  { i = index($0, ": "); if (i > 1) { k = substr($0, 1, i - 1); if (!(k in r)) r[k] = substr($0, i + 2) } }
  END { print v("spawned"); print v("state"); print v("ended"); print v("brief"); print v("agent"); print v("model"); print substr(v("reason"), 1, 13) }' "$RUNS/$1" 2>/dev/null)
EOF
  case "$sp" in ""|*[!0-9]*) return "$s" ;; esac
  case "$md" in ""|default) md="" ;; *) ms=launch ;; esac
  case "/$br/" in *//*|*/./*|*/../*) br="" ;; esac   # checkout-relative only
  tm_json s:event run.start s:source registry s:role worker s:native_run "$1" s:agent "$ag" s:model "$md" s:model_source "$ms" \
    s:brief "$br" n:invocation 1 n:observed_at_ms "${sp}000" s:source_key "registry-start:$1:$sp" j:binding "{\"spawned_epoch\":$sp}" \
    | telemetry_emit
  case "$st" in merged|lost) out=$st ;; closed) out=closed; [ "$why" = "spawn failed:" ] && out=failed ;; *) return "$s" ;; esac
  case "$en" in ""|*[!0-9]*) en=$(date +%s) ;; esac
  tm_json s:event run.end s:source registry s:role worker s:native_run "$1" s:agent "$ag" s:brief "$br" s:outcome "$out" \
    n:observed_at_ms "${en}000" n:ended_at_ms "${en}000" s:source_key "registry-end:$1:$sp:$st" j:binding "{\"spawned_epoch\":$sp}" \
    | telemetry_emit
  return "$s"
}

# One telemetry payload, built without jq: pairs <type>:<key> <value>, s = string, n = whole
# number, j = JSON as given. An empty value is left out, and so is a string with a character
# outside the helper's identifier set (a quote, a space, a control byte) or over 256 long:
# nothing a hook was handed reaches the ledger unchecked.
tm_json() {
  local out="" t k v
  while [ $# -ge 2 ]; do
    t=${1%%:*}; k=${1#*:}; v=$2; shift 2
    [ -n "$v" ] || continue
    case "$t" in
      s) case "$v" in *[!A-Za-z0-9_.:@%+/-]*) continue ;; esac; [ ${#v} -le 256 ] || continue; v="\"$v\"" ;;
      n) case "$v" in *[!0-9]*) continue ;; esac ;;
    esac
    out="$out${out:+,}\"$k\":$v"
  done
  printf '{%s}' "$out"
}
tm_tok() { case "$1" in *[!A-Za-z0-9_.:@%+/-]*) ;; *) [ ${#1} -gt 256 ] || printf '%s' "$1" ;; esac; } # $1 if it's an identifier tm_json takes
tm_ms() { perl -MTime::HiRes=time -e 'printf "%d", time() * 1000' 2>/dev/null || printf '%s000' "$(date +%s)"; } # now, in epoch ms

run_resolve() { core_py runs resolve "$1"; } # $1 = a terminal id, maybe cut short: the run whose id it is or starts, else $1; dies when it starts several

run_get() { # $1 = run, $2 = key; no fork: status and doctor call it for every run there ever was
  local l
  run_ok "$1" && [ -f "$RUNS/$1" ] || return 0
  while IFS= read -r l || [ -n "$l" ]; do
    case "$l" in "$2: "*) printf '%s\n' "${l#"$2: "}"; return 0 ;; esac
  done < "$RUNS/$1"
  return 0
}

runs_of() { core_py runs of "$1" "${2:-}"; } # $1 = brief, $2 = only runs in this state: the runs spawned from that brief, oldest first

lstart_of() { # $1 = pid: its start time as ps tells it in UTC, spaces as _; empty if gone or a zombie
  TZ=UTC LC_ALL=C ps -o stat=,lstart= -p "$1" 2>/dev/null | awk '$1 !~ /^Z/ && NF >= 6 {print $2 "_" $3 "_" $4 "_" $5 "_" $6}'
}

same_proc() { [ -n "$2" ] && [ "$(lstart_of "$1")" = "$2" ]; } # $1 pid, $2 its start time: still that process?

start_epoch() { # $1 = a start time from lstart_of
  local t; t=$(printf '%s' "$1" | tr _ ' ')
  date -j -u -f '%a %b %d %T %Y' "$t" +%s 2>/dev/null || date -u -d "$t" +%s 2>/dev/null
}

ancestors() { # this command's PID and those of the processes above it
  local p=$$
  while [ -n "$p" ] && [ "$p" -gt 1 ] 2>/dev/null; do
    printf '%s ' "$p"; p=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' ')
  done
}

# "<pid> <procstart> <session> <status>" for each live Claude process whose cwd is this checkout
claude_here() { core_py runs claude-here; }

run_by_start() { core_py runs run-by-start "$1" "$2"; } # $1 = brief, $2 = a process's start time: the run of that brief spawned last before it

merged_at() { # $1 = a handoff in handoffs/merged/: when it was added there (its commit, else its mtime)
  local t
  [ -f "$1" ] || return 0
  t=$(git log --diff-filter=A --format=%ct -1 -- "$1" 2>/dev/null)
  [ -n "$t" ] || t=$(mtime "$1")
  [ "$t" != 0 ] && echo "$t"
}

# One that started more than 60 s after its run ended is never the run's worker.
after_end() { # $1 = a start time from lstart_of, $2 = when the run ended (epoch; empty = it hasn't)
  case "${2:-}" in ""|*[!0-9]*) return 1 ;; esac
  core_py runs after-end "$1" "$2"
}

agent_procs() { core_py runs agent-procs "$1"; } # $1 = run: its agent processes, as claude_here lines

term_listed() { host list 2>/dev/null | grep -qxF "$1"; } # unknown (host can't be asked) = not listed

audit() { # $1 action, $2 run, $3 brief, $4 target (terminal=… | pid=… procstart=…), $5 result
  mkdir -p "$STATE" && printf '%s %s run=%s brief=%s %s result=%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$2" "${3:--}" "$4" "$5" >> "$STATE/audit.log"
}

# $1 = alive_of lines: TERM, up to 10 s, then KILL, each re-checked; "<pid> <what happened>" for each
reap_left() { core_py runs reap-left "$2" "$3" "$1"; } # $2 run, $3 brief

stop_run() { core_py runs stop-run "$@"; } # $1 = run, $2 = merged | closed, $3 = why, $4 = the merged handoff: one fragment of the caller's line; fails when the close did

brief_runs() { core_py runs brief-runs "$1"; } # $1 = brief: every worker terminal of it that may still be open
