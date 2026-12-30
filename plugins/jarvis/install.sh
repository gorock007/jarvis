#!/usr/bin/env bash
# install.sh — set up the Jarvis workflow in the git repo you run it from, from any agent
# CLI: no Claude Code needed. It is jarvis:setup's sections 1–4 made mechanical. It finds
# the agent CLIs and hosts on PATH, asks (or takes from flags) the lead, its model, the
# workers, the host and the checks, then writes CLAUDE.md, AGENTS.md, handoffs/ and, when
# claude is installed, .claude/ from skills/setup/templates/. Where the skill asks for
# judgment it takes the default and says how to change it.
# It calls no model, writes nothing outside the repo and never the user's own CLI config.
# A repo already set up is refused; --upgrade brings it to this plugin instead.
#
#   cd <your repo> && <a clone of jarvis>/plugins/jarvis/install.sh [flags]
#     --lead claude|agy|codex|opencode   the agent Jarvis runs on
#     --lead-model <id>                  its model (opencode: provider/model, required)
#     --workers a,b                      the agents workers may run on
#     --host superset|ultron|rex|tmux|headless
#                                        where workers run (headless: no terminal, needs
#                                        python3, perl and jq)
#     --checks "<cmd>"                   what workers run before handing off
#     --yes                              accept the defaults, never prompt
#     --upgrade [--lead …] [--lead-model …] [--yes]
#                                        upgrade a repo already set up (jarvis:setup 5–11)
# It prompts only when stdin is a terminal and --yes isn't given; otherwise it takes the
# defaults. Exit 0 = set up, 1 = refused (nothing written), 2 = bad arguments.
# shellcheck disable=SC2015,SC2016 # "A && B || die": it dies when either fails, as meant; literal backticks
set -u

PLUGIN=$(cd "$(dirname "$0")" && pwd -P)
T="$PLUGIN/skills/setup/templates"
RUN="$PLUGIN/skills/run"
AGENTS="claude codex agy opencode"    # also the lead's default order
HOSTS="superset ultron rex tmux headless" # also the host's default order
HEADLESS_NEEDS="python3 perl jq"     # what the headless host runs on
MODEL_RE='^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$'
IGNORES="handoffs/.jev/ handoffs/.jarvis/ handoffs/jarvis.local.conf handoffs/bin/**/__pycache__/"

say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }
bad() { printf 'install.sh: %s\n' "$*" >&2; printf 'usage: install.sh [--lead claude|agy|codex|opencode] [--lead-model <id>] [--workers a,b] [--host superset|ultron|rex|tmux|headless] [--checks "<cmd>"] [--yes]\n       install.sh --upgrade [--lead claude|agy|codex|opencode] [--lead-model <id>] [--yes]\n' >&2; exit 2; }
have() { command -v "$1" >/dev/null 2>&1; }
in_list() { case " $2 " in *" $1 "*) return 0 ;; esac; return 1; }
comma() { printf '%s' "$*" | sed 's/ /, /g'; }

# ---------------------------------------------------------------- arguments

O_LEAD="" O_MODEL="" O_WORKERS="" O_HOST="" O_CHECKS="" YES=0 UPGRADE=0
G_LEAD=0 G_MODEL=0 G_WORKERS=0 G_HOST=0 G_CHECKS=0
opt() { # $1 = flag, $2 = value
  case "$1" in
    --lead) O_LEAD=$2; G_LEAD=1 ;;
    --lead-model) O_MODEL=$2; G_MODEL=1 ;;
    --workers) O_WORKERS=$2; G_WORKERS=1 ;;
    --host) O_HOST=$2; G_HOST=1 ;;
    --checks) O_CHECKS=$2; G_CHECKS=1 ;;
  esac
}
while [ $# -gt 0 ]; do
  case "$1" in
    --lead|--lead-model|--workers|--host|--checks)
      [ $# -ge 2 ] || bad "$1 needs a value"
      opt "$1" "$2"; shift 2 ;;
    --lead=*|--lead-model=*|--workers=*|--host=*|--checks=*) opt "${1%%=*}" "${1#*=}"; shift ;;
    --yes|-y) YES=1; shift ;;
    --upgrade) UPGRADE=1; shift ;;
    -h|--help) sed -n '2,23s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) bad "unknown argument: $1" ;;
  esac
done
if [ $UPGRADE = 1 ] && [ $((G_WORKERS + G_HOST + G_CHECKS)) -gt 0 ]; then
  bad "--upgrade takes only --lead, --lead-model and --yes: the workers, host and checks stay as the repo has them"
fi
if [ $G_LEAD = 1 ] && ! in_list "$O_LEAD" "$AGENTS"; then bad "--lead $O_LEAD: give claude, agy, codex or opencode"; fi
if [ $G_HOST = 1 ] && ! in_list "$O_HOST" "$HOSTS"; then bad "--host $O_HOST: give superset, ultron, rex, tmux or headless"; fi
INTERACTIVE=0
[ $YES = 0 ] && [ -t 0 ] && INTERACTIVE=1

ask() { # $1 = question, $2 = default: the answer in REPLY, the default when it's empty
  printf '%s [%s]: ' "$1" "$2"
  IFS= read -r REPLY || REPLY=""
  [ -n "$REPLY" ] || REPLY=$2
}

# ---------------------------------------------------------------- checks of the ground

[ -d "$T/handoffs/bin" ] && [ -f "$RUN/SKILL.md" ] || die "can't find the templates next to this script ($T): run install.sh from a clone of the jarvis repo"
have git || die "no git on PATH: install it first"
top=$(git rev-parse --show-toplevel 2>/dev/null) || die "this isn't a git repo: run install.sh from the root of the repo to set up (git init first)"
[ "$(cd "$top" && pwd -P)" = "$(pwd -P)" ] || die "run install.sh from the repo's root, not a folder inside it: cd $top"
if [ $UPGRADE = 0 ]; then
  [ ! -e handoffs/JARVIS.md ] || die "already set up; upgrade with install.sh --upgrade or jarvis:setup (handoffs/JARVIS.md exists)"
  for f in handoffs/OPEN.md handoffs/jarvis.conf handoffs/bin/jarvis; do
    [ ! -e "$f" ] || die "already set up; upgrade with jarvis:setup ($f exists: an older Jarvis)"
  done
  [ -f CLAUDE.md ] && grep -qE 'handoffs/bin/jarvis|Jarvis workflow' CLAUDE.md \
    && die "already set up; upgrade with jarvis:setup (CLAUDE.md names the Jarvis workflow: an older Jarvis)"
  # each gets its own part, the lead's and the workers': through a link, one file would get both
  for f in CLAUDE.md AGENTS.md; do
    [ ! -L "$f" ] || die "$f is a symlink ($(readlink "$f")), and Jarvis gives CLAUDE.md and AGENTS.md different instructions: make it a file of its own (cp $f $f.new && mv $f.new $f), then run this again"
  done
fi
# handoffs/bin/jarvis runs part of itself in python3 (lib/jarvis_core/): 3.9 or newer, run, not
# just found (a Mac without the Command Line Tools has a /usr/bin/python3 that only offers to install them)
if ! python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
  v=$(python3 -I -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null) || v=""
  if [ -n "$v" ]; then die "python3 is $v; Jarvis needs 3.9 or newer: install a newer python3, then run this again"
  elif have python3; then die "python3 is on PATH but doesn't run (on a Mac: xcode-select --install); Jarvis needs python3 3.9 or newer, then run this again"
  else die "no python3 on PATH: Jarvis needs python3 3.9 or newer; install it, then run this again"; fi
fi

found_agents=""
for a in $AGENTS; do have "$a" && found_agents="$found_agents${found_agents:+ }$a"; done
found_hosts=""
have superset && found_hosts="superset"
have ultron && found_hosts="$found_hosts${found_hosts:+ }ultron"
have rex && found_hosts="$found_hosts${found_hosts:+ }rex"
host_notes=""
if have tmux; then
  v=$(tmux -V 2>/dev/null); v=${v#tmux }; v=${v#next-}; major=${v%%.*}
  case "$major" in ''|*[!0-9]*) major=0 ;; esac
  if [ "$major" -ge 3 ]; then found_hosts="$found_hosts${found_hosts:+ }tmux"; else host_notes=" (tmux $v is too old: 3.0 or later)"; fi
fi
# headless needs no terminal, only what its helper and spawn run on
hl_missing=""
for c in $HEADLESS_NEEDS; do have "$c" || hl_missing="$hl_missing${hl_missing:+ }$c"; done
if [ -z "$hl_missing" ]; then found_hosts="$found_hosts${found_hosts:+ }headless"; else host_notes="$host_notes (headless needs $(comma "$hl_missing"))"; fi
say "agents: ${found_agents:-none}"
say "hosts:  ${found_hosts:-none}$host_notes"
if [ $UPGRADE = 0 ]; then
  [ -n "$found_agents" ] || die "no agent CLI on PATH: install one of Claude Code (claude), Codex (codex), Antigravity (agy) or OpenCode (opencode), then run this again"
  [ -n "$found_hosts" ] || die "no host for the workers: install $(comma "$hl_missing") for the headless host (workers with no terminal), or Superset (https://docs.superset.sh/install), Ultron, Rex (https://www.superlogical.com/rex), or tmux 3.0 or later, then run this again"
  [ $G_HOST = 0 ] || [ "$O_HOST" != headless ] || [ -z "$hl_missing" ] \
    || die "--host headless needs $(comma "$HEADLESS_NEEDS") on PATH (missing: $(comma "$hl_missing")): install them, then run this again"
fi

# ---------------------------------------------------------------- the choices

model_ok() { # $1 = lead, $2 = model: prints why not and returns 1
  case "$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]')" in *fable*) echo "$2: Fable never runs Jarvis"; return 1 ;; esac
  case "$2" in
    "") echo "the model id is empty"; return 1 ;;
    *[[:space:]]*|*[[:cntrl:]]*) echo "'$2' has a space or control character in it"; return 1 ;;
  esac
  printf '%s\n' "$2" | grep -Eq "$MODEL_RE" || { echo "$2 isn't a model id"; return 1; }
  if [ "$1" = opencode ]; then
    case "$2" in /*|*/|*//*) echo "$2: give it as provider/model (opencode models lists them)"; return 1 ;; */*) ;;
      *) echo "$2: give it as provider/model (opencode models lists them)"; return 1 ;; esac
  fi
  return 0
}
default_model() {
  case "$1" in claude) echo claude-opus-5-5 ;; agy) echo gemini-4-neon-high ;; codex) echo gpt-6.3-astra ;; *) echo "" ;; esac
}
model_note() {
  case "$1" in claude) echo " (recommended)" ;; agy) echo " (recommended)" ;; *) echo "" ;; esac
}
opencode_models() { # the ids `opencode models` lists (it calls no model), cut off after 30 s
  if have perl; then perl -e 'alarm shift; exec @ARGV or exit 127' 30 opencode models </dev/null 2>/dev/null
  else opencode models </dev/null 2>/dev/null; fi | awk -v re="$MODEL_RE" '$1 ~ re && $1 ~ /\// && length($1) <= 100 && !seen[$1]++ {print $1}'
}

# ---------------------------------------------------------------- helpers both paths use

plugin_version() { sed -n 's/^[[:space:]]*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$PLUGIN/.claude-plugin/plugin.json" 2>/dev/null | head -n 1; }
fill() { # $1 = a file: every {{NAME}} becomes $P_NAME, verbatim (no sed: values hold & and /)
  awk '{
    out = ""; line = $0
    while ((i = index(line, "{{")) > 0) {
      rest = substr(line, i + 2); j = index(rest, "}}")
      if (j == 0) break
      name = substr(rest, 1, j - 1)
      if (("P_" name) in ENVIRON) { out = out substr(line, 1, i - 1) ENVIRON["P_" name]; line = substr(rest, j + 2) }
      else { out = out substr(line, 1, i + 1); line = rest }
    }
    print out line
  }' "$1" > "$1.install.$$" && mv "$1.install.$$" "$1" || die "can't write $1"
}
conf_put() { # $1 = file, $2 = key, $3 = value: the last "KEY=" line, else the first "# KEY=" line, becomes
  # KEY=value with the rest of that line (its comment) kept; with neither, it's appended
  K=$2 V=$3 awk 'BEGIN { k = ENVIRON["K"]; v = ENVIRON["V"] }
    { line[NR] = $0; if (index($0, k "=") == 1) on = NR; else if (!off && index($0, "# " k "=") == 1) off = NR }
    END {
      at = on ? on : off
      for (i = 1; i <= NR; i++) {
        if (i != at) { print line[i]; continue }
        rest = line[i]; sub(/^# /, "", rest); rest = substr(rest, length(k) + 2); sub(/^[^ ]*/, "", rest)
        print k "=" v rest
      }
      if (!at) print k "=" v
    }' "$1" > "$1.install.$$" && mv "$1.install.$$" "$1" || die "can't write $1"
}
tpl_files() { find . -name __pycache__ -prune -o -type f ! -name .DS_Store ! -name '*.pyc' -print; } # in a template folder: what ships (no python cache)
# copy_files <from> <to> [keep]: tpl_files of a template folder into <to>, one cp for each folder
# rather than one a file. keep: a file already there stays, and is named.
copy_files() {
  local from=$1 to=$2 keep=${3:-}
  (cd "$from" && tpl_files | sort) | {
    dir=""; set --
    while IFS= read -r f; do
      f=${f#./}
      case "$f" in */*) d=${f%/*} ;; *) d=. ;; esac
      if [ "$d" != "$dir" ]; then
        [ $# = 0 ] || cp -p "$@" "$to/$dir/" || exit 1
        dir=$d; set --
        [ -d "$to/$d" ] || mkdir -p "$to/$d" || exit 1
      fi
      if [ -n "$keep" ] && [ -e "$to/$f" ]; then echo "  kept your ${to%/}/$f"; else set -- "$@" "$from/$f"; fi
    done
    [ $# = 0 ] || cp -p "$@" "$to/$dir/" || exit 1
  }
}
copy_tree() { # $1 = from, $2 = to: every file not already there; prints the ones kept
  copy_files "$1" "$2" keep || die "can't copy $1 to $2"
}
gitignore_add() { # $1 = a .gitignore: the local paths added, each on a line of its own
  touch "$1" || die "can't write $1"
  [ ! -s "$1" ] || [ -z "$(tail -c 1 "$1")" ] || printf '\n' >> "$1"
  set -f   # handoffs/bin/**/__pycache__/ is a line to add, not a glob
  for l in $IGNORES; do grep -qxF "$l" "$1" || printf '%s\n' "$l" >> "$1"; done
  set +f
}
settings_merge() { # .claude/settings.json and the template merged into $merged; dies, writing nothing, when it can't
  have jq || die ".claude/settings.json exists and merging into it needs jq: install jq, then run this again"
  jq -e 'type == "object"' .claude/settings.json >/dev/null 2>&1 || die ".claude/settings.json isn't a JSON object: fix it, then run this again"
  # jarvis:setup section 3's merge: the user's keys and rules kept, Jarvis's appended once,
  # its broad and retired allow rules removed, the statusline tap in (the old one goes to
  # JARVIS_STATUSLINE_CMD). Made before any write, so a file it can't merge stops it.
  old_tap=$(jq -r '(.statusLine | objects | .command) // empty' .claude/settings.json)
  tap=$(jq -r '.statusLine.command' "$T/.claude/settings.json")
  merged=$(jq --slurpfile t "$T/.claude/settings.json" '
      $t[0] as $t
      | ["Bash(handoffs/bin/jarvis *)", "Bash(./handoffs/bin/jarvis *)",
         "Bash(handoffs/bin/jarvis lessons select *)", "Bash(./handoffs/bin/jarvis lessons select *)",
         "Bash(handoffs/bin/jarvis usage *)", "Bash(./handoffs/bin/jarvis usage *)"] as $retired
      | .permissions = (.permissions // {})
      | .permissions.allow = ((.permissions.allow // []) | map(select(. as $r | $retired | index([$r]) | not))
                              | . + ($t.permissions.allow - .))
      | .env = ($t.env + (.env // {}))
      | .hooks = reduce ($t.hooks | to_entries[]) as $e (.hooks // {};
          .[$e.key] = reduce $e.value[] as $g (.[$e.key] // [];
            reduce $g.hooks[] as $h (.;
              if any(.[]?.hooks[]?; .command == $h.command) then .
              else ([range(length) as $k | select(.[$k].matcher == $g.matcher) | $k] | first) as $i
                | if $i == null then . + [$g | .hooks = [$h]] else .[$i].hooks += [$h] end
              end)))
      # a hook already there kept its matcher above: Vision'"'"'s guard needs jarvis hook pretool
      # on Bash too. A group whose matcher misses Bash (not one of its alternatives, nor a
      # match-all) gets |Bash when every hook in it is Jarvis'"'"'s; one holding the user'"'"'s own
      # hooks is left alone, and a Bash group of the pretool hook alone is added, once
      | def jh($re): (.command | type) == "string" and (.command | test("(^|/)handoffs/bin/jarvis hook " + $re));
        def bashless: (.matcher | type) == "string" and (.matcher | IN("", "*", ".*") | not)
                      and (.matcher | split("|") | index(["Bash"]) == null);
        .hooks.PreToolUse |= (if type == "array" then
          map(if any(.hooks[]?; jh("pretool$")) and bashless and all(.hooks[]?; jh(""))
              then .matcher += "|Bash" else . end)
          | if any(.[]; any(.hooks[]?; jh("pretool$")) and bashless)
               and (any(.[]; any(.hooks[]?; jh("pretool$")) and (bashless | not)) | not)
            then . + [{matcher: "Bash", hooks: [first(.[].hooks[]? | select(jh("pretool$")))]}] else . end
          else . end)
      | .statusLine = $t.statusLine
      | .enabledPlugins = (.enabledPlugins // {})
    ' .claude/settings.json 2>&1) \
    || die "can't merge Jarvis's settings into .claude/settings.json ($merged): fix it, then run this again"
}
statusline_keep() { # $1 = a jarvis.conf: the repo's own statusline, which the tap replaced, kept as JARVIS_STATUSLINE_CMD
  [ -n "$old_tap" ] && [ "$old_tap" != "$tap" ] || return 0
  grep -q '^JARVIS_STATUSLINE_CMD=' "$1" && { echo "handoffs/jarvis.conf already sets JARVIS_STATUSLINE_CMD, so your statusLine command ($old_tap) isn't in it: put it there by hand if it should run"; return 0; }
  case "$old_tap" in
    *"
"*) echo "your statusLine command has a newline in it: put it in handoffs/jarvis.conf as JARVIS_STATUSLINE_CMD by hand" ;;
    *) q=$(printf '%s' "$old_tap" | sed "s/'/'\\\\''/g")
       printf "\n# The repo's own statusline, which the tap (jarvis statusline) runs after saving its reading.\nJARVIS_STATUSLINE_CMD='%s'\n" "$q" >> "$1" \
         || die "can't write $1" ;;
  esac
}

# ---------------------------------------------------------------- --upgrade

# jarvis:setup sections 5–11 made mechanical, for a repo that has handoffs/JARVIS.md (set
# up with jarvis 0.3 or later). Each step is decided by what the repo holds, not by its
# version. Everything is first staged inside .git, compared with the repo, and written
# only when no file it changes has uncommitted changes and no worker is running, so a
# refusal writes nothing and a second run changes nothing. Where a step needs judgment it
# adds, never deletes, the project's own text; what it can't place goes under "do by hand".

U="" UN="" UDEL="" UHAND="" UNOTE=""
SHIPPED="$PLUGIN/skills/setup/shipped-lines.txt"   # every line the managed files ever shipped with
MARK_RE='^[[:space:]]*<!-- jarvis:(begin|end) [A-Za-z0-9_-]+ -->[[:space:]]*$'   # a managed block's marker line
u_hand() { printf -- '- %s\n' "$*" >> "$UHAND"; }
u_note() { printf -- '- %s\n' "$*" >> "$UNOTE"; }
u_stage() { # $1 = a repo path: prints its staged copy, made from the repo's file on first use
  mkdir -p "$(dirname "$UN/$1")" || die "can't stage $1"
  [ -e "$UN/$1" ] || [ ! -f "$1" ] || cp -p "$1" "$UN/$1" || die "can't stage $1"
  printf '%s\n' "$UN/$1"
}
u_tree() { # $1 = template folder, $2 = repo folder: $2 staged as a copy of $1 (its other files deleted)
  local f
  copy_files "$1" "$UN/$2" || die "can't stage $2"
  [ -d "$2" ] || return 0
  while IFS= read -r f; do
    [ -n "$f" ] && [ ! -e "$1/$f" ] && printf '%s\n' "$2/$f" >> "$UDEL"
  done <<EOF
$(cd "$2" && find . -type f ! -name .DS_Store | sed 's|^\./||')
EOF
}
flat() { tr '\n\t' '  ' < "$1" | tr -s ' ' | sed 's/^ //; s/ $//'; }   # a file as one line, spaces squeezed
para_replace() { # $1 = file, $2 = start, $3 = end ("" = any), $4 = new lines: prints $1 with the one paragraph
  # that (spaces squeezed) starts with $2 and ends with $3 replaced; exit 3 unless exactly one does
  START=$2 END=$3 awk -v newf="$4" '
    function flush(   t, i, l) {
      if (!n) return
      t = text; gsub(/[[:space:]]+/, " ", t); sub(/^ /, "", t); sub(/ $/, "", t)
      if (index(t, ENVIRON["START"]) == 1 && (ENVIRON["END"] == "" || substr(t, length(t) - length(ENVIRON["END"]) + 1) == ENVIRON["END"])) {
        hits++; while ((getline l < newf) > 0) out[++o] = l; close(newf)
      } else for (i = 1; i <= n; i++) out[++o] = buf[i]
      n = 0; text = ""
    }
    /^[[:space:]]*$/ { flush(); out[++o] = $0; next }
    { buf[++n] = $0; text = text " " $0 }
    END { flush(); if (hits != 1) exit 3; for (i = 1; i <= o; i++) print out[i] }' "$1"
}
line_insert() { # $1 = file, $2 = before|after, $3 = ERE, $4 = new lines: prints $1 with them next to the one
  # line matching $3, indented as it is; exit 3 unless exactly one line matches
  RE=$3 awk -v where="$2" -v newf="$4" '
    { line[NR] = $0; if ($0 ~ ENVIRON["RE"]) { hits++; at = NR } }
    END {
      if (hits != 1) exit 3
      match(line[at], /^[ \t]*/); ind = substr(line[at], 1, RLENGTH)
      for (i = 1; i <= NR; i++) {
        if (i == at && where == "after") print line[i]
        if (i == at) { while ((getline l < newf) > 0) print (l == "" ? "" : ind l); close(newf) }
        if (i != at || where != "after") print line[i]
      }
    }' "$1"
}
# Managed blocks: the lines from "<!-- jarvis:begin <id> -->" to "<!-- jarvis:end <id> -->", each
# alone on its line (indenting allowed), are Jarvis's; --upgrade makes them the template's.
# Every line outside them is the project's and is never changed; a line of the project's own inside
# one is moved out with its section, or listed to do by hand (own_split, own_lost).
block_scan() { # $1 = file, $2 = id: "<begin line> <end line>"; exit 3 when $1 has neither marker,
  # 4 when its markers aren't exactly one begin before one end
  ID=$2 awk '
    { t = $0; sub(/^[ \t]+/, "", t); sub(/[ \t\r]+$/, "", t) }
    t == "<!-- jarvis:begin " ENVIRON["ID"] " -->" { nb++; b = NR }
    t == "<!-- jarvis:end " ENVIRON["ID"] " -->" { ne++; e = NR }
    END { if (!nb && !ne) exit 3; if (nb != 1 || ne != 1 || e < b) exit 4; print b, e }' "$1"
}
block_extract() { # $1 = file, $2 = id: prints the block, markers included; exits as block_scan does
  local r
  r=$(block_scan "$1" "$2") || return
  sed -n "${r% *},${r#* }p" "$1"
}
lines_replace() { # $1 = file, $2 and $3 = first and last line ($3 = $2 - 1: none, so the new
  # lines go before line $2), $4 = new lines: prints $1 with them in place of that range
  awk -v a="$2" -v z="$3" -v newf="$4" '
    function put(   l) { while ((getline l < newf) > 0) print l; close(newf) }
    NR == a { put() } NR < a || NR > z { print } END { if (a > NR) put() }' "$1"
}
line_of() { # $1 = file, $2 = ERE: the number of the one line matching it; exit 3 unless exactly one does
  RE=$2 awk '$0 ~ ENVIRON["RE"] { n++; at = NR } END { if (n != 1) exit 3; print at }' "$1"
}
bullet_end() { # $1 = file, $2 = the line a top-level "- " bullet starts on: its last line (indented ones included)
  awk -v s="$2" 'NR > s && !/^[ \t]+[^ \t]/ { exit } NR >= s { e = NR } END { print e }' "$1"
}
section_next() { # $1 = file, $2 = a "## " heading's line: the next "## " heading or block marker after it (lines + 1 if none)
  awk -v h="$2" 'NR > h && (/^## / || /^[ \t]*<!-- jarvis:(begin|end) /) { n = NR; exit } END { print (n ? n : NR + 1) }' "$1"
}
text_before() { # $1 = file, $2 = a line: the last non-blank line before it, $2 - 1 first skipped if it's a begin marker
  awk -v h="$2" 'NR < h { l[NR] = $0 } END { i = h - 1; if (l[i] ~ /^[ \t]*<!-- jarvis:begin /) i--; while (i > 0 && l[i] !~ /[^ \t]/) i--; print i }' "$1"
}
own_split() { # $1 = file, $2 and $3 = the lines about to be replaced: every section in them that Jarvis never
  # shipped (its heading isn't in $SHIPPED), to its last line that wasn't shipped either, goes to $U/own.before
  # when no shipped text comes first, else to $U/own.after
  : > "$U/own.before" && : > "$U/own.after" || die "can't write $U"
  awk -v a="$2" -v z="$3" -v known="$SHIPPED" -v before="$U/own.before" -v after="$U/own.after" '
    function trim(t) { sub(/^[ \t]+/, "", t); sub(/[ \t\r]+$/, "", t); return t }
    BEGIN { while ((getline l < known) > 0) k[trim(l)] = 1; close(known) }
    NR < a || NR > z { next }
    { t = trim($0) }
    t ~ /^<!-- jarvis:(begin|end) / { next }
    t ~ /^```/ { fence = !fence; if (fence) cut = 0 }
    !fence && t ~ /^##+ / { own = !(t in k); if (own) out = (seen ? after : before); else held = "" }
    own {   # a blank or shipped line waits for one of the project'"'"'s own after it; a code block it is in stays whole
      held = held $0 "\n"
      if ((t != "" && !(t in k)) || (t ~ /^```/ && !fence && cut)) { printf "%s", held > out; held = ""; cut = fence }
      next
    }
    t != "" { seen = 1 }' "$1" || die "can't read $1"
}
own_lost() { # $1 = a repo file, $2 = its staged copy: $1's lines that $2 drops and Jarvis never shipped
  awk -v known="$SHIPPED" -v new="$2" '
    function trim(t) { sub(/^[ \t]+/, "", t); sub(/[ \t\r]+$/, "", t); return t }
    BEGIN { while ((getline l < known) > 0) k[trim(l)] = 1; close(known)
            while ((getline l < new) > 0) k[trim(l)] = 1; close(new) }
    { t = trim($0) } t != "" && t !~ /^<!-- jarvis:(begin|end) / && !(t in k)' "$1"
}
u_block() { # $1 = staged file, $2 = its repo path, $3 = id: its block made the template's ($U/b.$3);
  # exit 3 when $1 has no markers for it, 4 (listed to do by hand) when they're malformed
  local rc=0 r
  r=$(block_scan "$1" "$3") || rc=$?
  case $rc in
    0) u_lines "$1" "${r% *}" "${r#* }" "$U/b.$3" "$2" ;;
    4) u_hand "$2: its jarvis:begin/end $3 markers aren't one begin line before one end line, so that block was left as it is: fix them, or put the template's $3 block from $T/$2 in their place" ;;
  esac
  return $rc
}
u_lines() { # $1 = staged file, $2 and $3 = line range, $4 = new lines, $5 = its repo path: lines_replace,
  # staged, with the project's own sections in that range put just outside the new lines
  local h
  own_split "$1" "$2" "$3"
  { if [ -s "$U/own.before" ]; then cat "$U/own.before" && echo; fi
    cat "$4"
    if [ -s "$U/own.after" ]; then echo && cat "$U/own.after"; fi; } > "$U/y" \
    && lines_replace "$1" "$2" "$3" "$U/y" > "$U/x" && cat "$U/x" > "$1" || die "can't stage $1"
  h=$(cat "$U/own.before" "$U/own.after" | grep -m1 '^[[:space:]]*##')
  [ -z "$h" ] || u_note "$5: your own text from \"$h\" on was inside one of Jarvis's jarvis:begin/end blocks, which every upgrade replaces: it's unchanged, just outside that block now"
}
conf_missing() { # $1 = a jarvis.conf, $2 = the filled template: the template's blocks none of whose keys $1
  # mentions (set or commented), and from a block it mentions in part, the key lines it lacks
  awk '
    function key(l,   k) {
      if (!match(l, /^(# )?JARVIS_[A-Za-z0-9_]+=/)) return ""
      k = substr(l, RSTART, RLENGTH - 1); sub(/^# /, "", k); return k
    }
    function flush(   i, k, nk, miss, take) {
      nk = 0; miss = 0
      for (i = 1; i <= n; i++) if ((k = key(b[i])) != "") { nk++; if (!(k in have)) miss++ }
      if (nk && miss == nk) { printf "\n"; for (i = 1; i <= n; i++) print b[i] }
      else if (miss) {
        printf "\n"; take = 0
        for (i = 1; i <= n; i++) {
          if ((k = key(b[i])) != "") take = !(k in have); else if (b[i] !~ /^#  /) take = 0
          if (take) print b[i]
        }
      }
      n = 0
    }
    FNR == NR {
      if (match($0, /^[ \t]*(#[ \t]*)?(export[ \t]+)?JARVIS_[A-Za-z0-9_]+=/)) {
        k = substr($0, RSTART, RLENGTH - 1); sub(/^[ \t]*(#[ \t]*)?(export[ \t]+)?/, "", k); have[k] = 1
      }
      next
    }
    /^[ \t]*$/ { flush(); next }
    { b[++n] = $0 }
    END { flush() }' "$1" "$2"
}
conf_get() { # $1 = key: its value in handoffs/jarvis.conf (the last line setting it), without quotes or comment
  [ -f handoffs/jarvis.conf ] || return 0
  sed -n "s/^$1=//p" handoffs/jarvis.conf | tail -n 1 | sed -e 's/[[:space:]][[:space:]]*#.*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}
ver_lt() { # $1 < $2, as dotted numbers
  awk -v a="$1" -v b="$2" 'BEGIN { n = split(a, x, "."); m = split(b, y, "."); if (m > n) n = m
    for (i = 1; i <= n; i++) { if (x[i] + 0 < y[i] + 0) exit 0; if (x[i] + 0 > y[i] + 0) exit 1 } exit 1 }'
}

upgrade() {
  local f d s v_to v_from cur lead="" model="" why eff running rel what x1 x2 dirty="" st jl rc a h b
  if [ ! -f handoffs/JARVIS.md ]; then
    for f in handoffs/OPEN.md handoffs/jarvis.conf handoffs/bin/jarvis; do
      [ ! -e "$f" ] || die "set up by jarvis 0.2 or earlier ($f, but no handoffs/JARVIS.md): upgrade it with jarvis:setup, whose section 5 moves its rules by judgment"
    done
    die "not set up: run without --upgrade (there's no handoffs/JARVIS.md)"
  fi
  running=$(for f in handoffs/OPEN.md handoffs/OPEN.*.md; do
    [ -f "$f" ] && awk -v f="$f" '/^## /{on = ($0 ~ /^## Running workers/); next} on && /^- / {print "  " f ": " $0}' "$f"
  done)
  [ -z "$running" ] || die "workers are running: merge or close them first (handoffs/bin/jarvis status), then run this again
$running"
  # 1.x's web chat: this version removes it, the command that stops it included
  if [ -f handoffs/bin/jarvis-ui.py ] && read -r d s 2>/dev/null < handoffs/.jarvis/ui.pid; then
    case "$d" in ''|*[!0-9]*) ;; *) ! ps -o command= -p "$d" 2>/dev/null | grep -qF jarvis-ui.py \
      || die "the web chat is running (pid $d), and this version has no command to stop it: handoffs/bin/jarvis ui --stop, then run this again" ;; esac
  fi
  [ -s "$SHIPPED" ] || die "$SHIPPED is missing: this clone is incomplete, update it and run this again"
  v_to=$(plugin_version)
  [ -n "$v_to" ] || die "can't read the version in $PLUGIN/.claude-plugin/plugin.json"
  v_from=$(conf_get JARVIS_PLUGIN_VERSION)
  if [ -n "$v_from" ] && ver_lt "$v_to" "$v_from"; then
    die "jarvis $v_from upgraded this repo last, and this clone is jarvis $v_to: update the clone, then run this again"
  fi

  # the lead: the same checks as a fresh install, only when a flag asks for a change
  cur=$(conf_get JARVIS_LEAD_AGENT); cur=${cur:-claude}
  if [ $G_LEAD = 1 ]; then
    in_list "$O_LEAD" "$found_agents" || die "--lead $O_LEAD: $O_LEAD isn't on PATH (found: ${found_agents:-none})"
    lead=$O_LEAD
  elif [ $G_MODEL = 1 ]; then
    in_list "$cur" "$AGENTS" || die "--lead-model: handoffs/jarvis.conf's JARVIS_LEAD_AGENT=$cur isn't claude, agy, codex or opencode; pass --lead too"
    lead=$cur
  fi
  if [ -n "$lead" ]; then
    if [ $G_MODEL = 1 ]; then why=$(model_ok "$lead" "$O_MODEL") || die "--lead-model $why"; model=$O_MODEL
    elif [ "$lead" = opencode ]; then die "an OpenCode Jarvis has no default model: pass --lead-model provider/model (opencode models lists them)"
    else model=$(default_model "$lead"); fi
  fi
  eff=${lead:-$cur}

  U="$(git rev-parse --absolute-git-dir)/jarvis-upgrade.$$" || die "can't find the repo's .git"
  UN="$U/new" UDEL="$U/del" UHAND="$U/hand" UNOTE="$U/note"
  trap 'rm -rf "$U"' EXIT
  mkdir -p "$UN" && : > "$UDEL" && : > "$UHAND" && : > "$UNOTE" || die "can't make $U"
  export P_MAX_CLAUDE=unlimited P_AMBER=50 P_RED=75

  # the template's managed blocks, which steps 2 and 5 put in the repo's files
  for f in AGENTS.md:agents-role AGENTS.md:agents-budget-lock CLAUDE.md:claude-lead-note handoffs/JARVIS.md:jarvis-merge-gate \
           handoffs/JARVIS.md:jarvis-team-mode handoffs/JARVIS.md:jarvis-loop handoffs/JARVIS.md:jarvis-budget-rules handoffs/briefs/TEMPLATE.md:brief-template; do
    block_extract "$T/${f%%:*}" "${f#*:}" > "$U/b.${f#*:}" && sed '1d;$d' "$U/b.${f#*:}" > "$U/i.${f#*:}" \
      || die "the template ${f%%:*} has no one ${f#*:} block: this install.sh doesn't match the templates"
  done

  # 1. handoffs/bin: lib/ replaced whole, then every helper beside bin/jarvis (hosts/ left alone).
  # Python's cache is generated, never anyone's edit: gone first, so it is neither listed as
  # deleted nor, untracked, the dirty check's refusal.
  s=$(find handoffs/bin -type d -name __pycache__ -prune -print 2>/dev/null)
  if [ -n "$s" ]; then
    printf '%s\n' "$s" | while IFS= read -r f; do rm -rf "$f" && u_note "$f/ removed: python's cache, never tracked" || exit 1; done \
      || die "can't remove the python cache in handoffs/bin"
  fi
  u_tree "$T/handoffs/bin/lib" handoffs/bin/lib
  set --
  for f in "$T"/handoffs/bin/*; do
    [ -f "$f" ] || continue
    case ${f##*/} in *.pyc) continue ;; esac   # a stray python cache file never ships
    if [ "${f##*/}" = jev.sh ] && [ ! -e handoffs/bin/jev.sh ]; then u_note "handoffs/bin/jev.sh isn't there (Jev was left out at setup), so it wasn't added"; continue; fi
    set -- "$@" "$f"
  done
  cp -p "$@" "$UN/handoffs/bin/" || die "can't stage handoffs/bin"
  # worker worktrees 1.4 and 1.5 kept: this version neither lists nor removes them
  if [ -f handoffs/bin/jarvis-worktree.py ]; then
    while IFS= read -r d; do
      [ -z "$d" ] || u_hand "a worker worktree is still here, and this version doesn't know it: $d (keep what you need from it, then git worktree remove $d)"
    done <<EOF
$(git worktree list --porcelain | sed -n 's/^worktree //p' | grep -F "$(cd "${JARVIS_WORKTREE_DIR:-${JARVIS_HOME:-$HOME/.jarvis}/worktrees}" 2>/dev/null && pwd -P || echo /nonexistent)/")
EOF
  fi
  # helpers a release retired
  for f in jarvis-ui.py jarvis-worktree.py; do
    [ ! -f "handoffs/bin/$f" ] || echo "handoffs/bin/$f" >> "$UDEL"
  done
  chmod +x "$UN/handoffs/bin/jarvis" "$UN/handoffs/bin/jarvis-lock.pl" "$UN/handoffs/bin/jarvis-headless.py" || die "can't chmod the staged handoffs/bin"
  [ ! -f "$UN/handoffs/bin/jev.sh" ] || chmod +x "$UN/handoffs/bin/jev.sh" || die "can't chmod the staged jev.sh"

  # 2. the other template files under handoffs/: the ones missing added, the rest kept
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    case "$f" in bin/*) continue ;; esac
    rel=handoffs/$f
    if [ ! -e "$rel" ]; then
      [ "$f" = OPEN.md ] && ls handoffs/OPEN.*.md >/dev/null 2>&1 && continue   # team mode: each person's notes file
      s=$(u_stage "$rel"); cp -p "$T/$rel" "$s" && fill "$s" || die "can't stage $rel"
    else
      case "$f" in
        TEMPLATE.md)
          cmp -s "$T/$rel" "$rel" || u_hand "$rel differs from the plugin's template (jarvis:setup sections 7–9 changed it): merge in what's new, keeping your own lines — diff $rel $T/$rel" ;;
        briefs/TEMPLATE.md)   # its brief-template block kept current; one without markers wrapped only when it is the template's text
          s=$(u_stage "$rel"); rc=0; u_block "$s" "$rel" brief-template || rc=$?
          if [ $rc = 3 ]; then
            if grep -vE "$MARK_RE" "$T/$rel" | cmp -s - "$rel"; then cat "$T/$rel" > "$s" || die "can't stage $rel"
            else u_hand "$rel differs from the plugin's template (jarvis:setup sections 7–9 changed it): merge in what's new, keeping your own lines, with its jarvis:begin/end brief-template marker lines so later upgrades keep it current — diff $rel $T/$rel"; fi
          fi ;;
      esac
    fi
  done <<EOF
$(cd "$T/handoffs" && find . -type f ! -name .DS_Store | sed 's|^\./||')
EOF

  # 3. jarvis.conf: every value kept; the template's blocks and keys it lacks appended
  s=$(u_stage handoffs/jarvis.conf)
  cp "$T/handoffs/jarvis.conf" "$U/tpl.conf" && fill "$U/tpl.conf" || die "can't read the template jarvis.conf"
  conf_missing "$s" "$U/tpl.conf" > "$U/add.conf" || die "can't compare handoffs/jarvis.conf with the template"
  if [ -s "$U/add.conf" ]; then
    [ ! -s "$s" ] || [ -z "$(tail -c 1 "$s")" ] || printf '\n' >> "$s"
    cat "$U/add.conf" >> "$s" || die "can't stage handoffs/jarvis.conf"
  fi
  if [ -n "$lead" ]; then conf_put "$s" JARVIS_LEAD_AGENT "$lead"; conf_put "$s" JARVIS_LEAD_MODEL "$model"; fi
  conf_put "$s" JARVIS_PLUGIN_VERSION "$v_to"
  grep -q 'jarvis\.local\.conf' "$s" \
    || u_hand "handoffs/jarvis.conf: add the template's header comment on handoffs/jarvis.local.conf (jarvis:setup section 10 step 3)"

  # 4. the run skill, which a Codex or OpenCode Jarvis reads from the repo: kept matching the plugin
  if [ "$eff" = codex ] || [ "$eff" = opencode ] || [ -d handoffs/skills/jarvis-run ]; then
    u_tree "$RUN" handoffs/skills/jarvis-run
  fi

  # 5. the managed blocks in AGENTS.md, CLAUDE.md and handoffs/JARVIS.md made the template's. A
  # file set up before the markers gets each one placed by an anchor it must hold, markers
  # included, so the next upgrade finds them; what has no anchor goes under "do by hand"
  if [ ! -f AGENTS.md ]; then u_hand "AGENTS.md is missing: write it from $T/AGENTS.md, filling its placeholders (jarvis:setup section 3)"
  else
    s=$(u_stage AGENTS.md)
    rc=0; u_block "$s" AGENTS.md agents-role || rc=$?
    if [ $rc = 3 ]; then
      if para_replace "$s" "This repo runs the Jarvis workflow" '`CLAUDE.md` instead.' "$U/b.agents-role" > "$U/x"; then cat "$U/x" > "$s"
      else case "$(flat "$s")" in *"$(flat "$U/i.agents-role")"*) ;;
        *) u_hand "AGENTS.md: no one role paragraph (\"This repo runs the Jarvis workflow…\", ending \"\`CLAUDE.md\` instead.\") to replace. Put this one in place of yours, its jarvis:begin/end agents-role lines included:"
           sed 's/^/      /' "$U/b.agents-role" >> "$UHAND" ;;
      esac; fi
    fi
    rc=0; u_block "$s" AGENTS.md agents-budget-lock || rc=$?
    if [ $rc = 3 ]; then
      if ! grep -qF 'Budget reached' "$s" && ! grep -qF 'Run heavy suites only through their lock' "$s" \
        && a=$(line_of "$s" '^- \*\*Verification:\*\*'); then u_lines "$s" "$a" $((a - 1)) "$U/b.agents-budget-lock" AGENTS.md
      elif a=$(line_of "$s" '^- \*\*When a `\[jarvis\] Budget reached` message arrives') \
        && b=$(line_of "$s" '^- \*\*Run heavy suites only through their lock\.\*\*') && [ "$b" = $(($(bullet_end "$s" "$a") + 1)) ]; then
        u_lines "$s" "$a" "$(bullet_end "$s" "$b")" "$U/b.agents-budget-lock" AGENTS.md
      else u_hand "AGENTS.md: the \"Budget reached\" and \"Run heavy suites only through their lock\" rules (jarvis:setup sections 7 and 8) aren't two bullets one after the other, nor both missing with one \"- **Verification:**\" bullet to go before: put the template's agents-budget-lock block from $T/AGENTS.md in place, markers included"; fi
    fi
  fi

  s=$(u_stage handoffs/JARVIS.md)
  rc=0; u_block "$s" handoffs/JARVIS.md jarvis-merge-gate || rc=$?
  if [ $rc = 3 ]; then
    if a=$(line_of "$s" '^- \*\*The merge gate\.\*\*'); then u_lines "$s" "$a" "$(bullet_end "$s" "$a")" "$U/b.jarvis-merge-gate" handoffs/JARVIS.md
    elif ! grep -qF '**The merge gate.**' "$s" && a=$(line_of "$s" '^- \*\*Also only Jarvis:\*\*'); then u_lines "$s" "$a" $((a - 1)) "$U/b.jarvis-merge-gate" handoffs/JARVIS.md
    else u_hand "handoffs/JARVIS.md: add the template's \"The merge gate\" bullet (jarvis:setup sections 7 and 9), its jarvis-merge-gate markers included, from $T/handoffs/JARVIS.md"; fi
  fi
  rc=0; u_block "$s" handoffs/JARVIS.md jarvis-team-mode || rc=$?
  if [ $rc = 3 ]; then
    if a=$(line_of "$s" '^- \*\*Team mode:\*\*'); then u_lines "$s" "$a" "$(bullet_end "$s" "$a")" "$U/b.jarvis-team-mode" handoffs/JARVIS.md
    elif ! grep -qF '**Team mode:**' "$s" && h=$(line_of "$s" '^## The loop[[:space:]]*$'); then a=$(text_before "$s" "$h"); u_lines "$s" $((a + 1)) "$a" "$U/b.jarvis-team-mode" handoffs/JARVIS.md
    else u_hand "handoffs/JARVIS.md: add the template's \"Team mode\" bullet (jarvis:setup section 10 step 3), its jarvis-team-mode markers included, from $T/handoffs/JARVIS.md"; fi
  fi
  # the two sections, each from its heading to the next: Jarvis's whole, so an old one is replaced
  rc=0; u_block "$s" handoffs/JARVIS.md jarvis-loop || rc=$?
  if [ $rc = 3 ]; then
    if h=$(line_of "$s" '^## The loop[[:space:]]*$') && b=$(line_of "$s" '^## Budget rules[[:space:]]*$') \
      && a=$(section_next "$s" "$h") && { [ "$a" = "$b" ] || [ "$a" = $((b - 1)) ]; }; then
      u_lines "$s" "$h" "$(text_before "$s" "$a")" "$U/b.jarvis-loop" handoffs/JARVIS.md
      u_note "handoffs/JARVIS.md: its \"## The loop\" section is the template's now, between jarvis-loop markers"
    else u_hand "handoffs/JARVIS.md: no \"## Budget rules\" heading right after one \"## The loop\" section, so it wasn't upgraded: put the template's jarvis-loop block from $T/handoffs/JARVIS.md in its place, markers included"; fi
  fi
  rc=0; u_block "$s" handoffs/JARVIS.md jarvis-budget-rules || rc=$?
  if [ $rc = 3 ]; then
    if b=$(line_of "$s" '^## Budget rules[[:space:]]*$'); then
      u_lines "$s" "$b" "$(text_before "$s" "$(section_next "$s" "$b")")" "$U/b.jarvis-budget-rules" handoffs/JARVIS.md
      u_note "handoffs/JARVIS.md: its \"## Budget rules\" section is the template's now, between jarvis-budget-rules markers"
    else u_hand "handoffs/JARVIS.md: no one \"## Budget rules\" heading, so that section wasn't upgraded: add the template's jarvis-budget-rules block from $T/handoffs/JARVIS.md, markers included"; fi
  fi

  if [ ! -f CLAUDE.md ]; then u_hand "CLAUDE.md is missing: write it from $T/CLAUDE.md, filling its placeholders (jarvis:setup section 3)"
  else
    s=$(u_stage CLAUDE.md)
    rc=0; u_block "$s" CLAUDE.md claude-lead-note || rc=$?
    if [ $rc = 3 ]; then
      case "$(flat "$s")" in
        *"$(flat "$U/i.claude-lead-note")"*) ;;   # there without markers: it shares a line with the bullet's start, so kept as it is
        *) sed 's/^  //' "$U/b.claude-lead-note" > "$U/p.claude"
           if line_insert "$s" after 'then run `handoffs/bin/jarvis start`\.[[:space:]]*$' "$U/p.claude" > "$U/x"; then cat "$U/x" > "$s"
           else u_hand "CLAUDE.md: no one line ending \"then run \`handoffs/bin/jarvis start\`.\" to add it after. Add this to the Jarvis bullet, its jarvis:begin/end claude-lead-note lines included:"
             sed 's/^[[:space:]]*/      /' "$U/b.claude-lead-note" >> "$UHAND"; fi ;;
      esac
    fi
  fi

  # what a replaced block held of the project's own, and no section above kept: quoted, never dropped unsaid
  for f in AGENTS.md CLAUDE.md handoffs/JARVIS.md handoffs/briefs/TEMPLATE.md; do
    [ -f "$f" ] && [ -f "$UN/$f" ] || continue
    own_lost "$f" "$UN/$f" > "$U/lost" || die "can't compare $f"
    [ -s "$U/lost" ] || continue
    u_hand "$f: these lines aren't Jarvis's, and were in text of its own that this upgrade replaced. Put back any you still need, outside the jarvis:begin/end blocks:"
    sed 's/^[[:space:]]*/      /' "$U/lost" >> "$UHAND"
  done

  # 6. .gitignore: the local paths
  gitignore_add "$(u_stage .gitignore)"

  # 7. .claude/, only where Claude Code is installed (as a fresh install does)
  if in_list claude "$found_agents"; then
    while IFS= read -r f; do
      [ -n "$f" ] || continue
      if [ ! -e ".claude/agents/$f" ]; then s=$(u_stage ".claude/agents/$f"); cp -p "$T/.claude/agents/$f" "$s" || die "can't stage .claude/agents/$f"
      elif ! cmp -s "$T/.claude/agents/$f" ".claude/agents/$f"; then u_note ".claude/agents/$f is yours, not the template's: kept"; fi
    done <<EOF
$(cd "$T/.claude/agents" && find . -type f ! -name .DS_Store | sed 's|^\./||')
EOF
    if [ -e .claude/settings.json ]; then
      settings_merge
      [ "$(printf '%s\n' "$merged" | jq -S .)" = "$(jq -S . .claude/settings.json)" ] || printf '%s\n' "$merged" > "$(u_stage .claude/settings.json)" || die "can't stage .claude/settings.json"
      why=$(statusline_keep "$UN/handoffs/jarvis.conf"); [ -z "$why" ] || u_hand "$why"
    else
      cp "$T/.claude/settings.json" "$(u_stage .claude/settings.json)" || die "can't stage .claude/settings.json"
    fi
  else
    u_note ".claude/ left as it is: claude isn't on PATH (run this again once it is)"
  fi

  # what would change: staged files that differ from the repo's, and the deletions
  : > "$U/list"
  while IFS= read -r rel; do
    [ -n "$rel" ] || continue
    if [ -L "$rel" ]; then u_hand "$rel is a symlink, so it wasn't upgraded: replace it with $T/$rel or point it there"; continue; fi
    if [ ! -e "$rel" ]; then printf '%s\tcreated\n' "$rel" >> "$U/list"; continue; fi
    x1=0; [ -x "$rel" ] && x1=1; x2=0; [ -x "$UN/$rel" ] && x2=1
    cmp -s "$UN/$rel" "$rel" && [ $x1 = $x2 ] || printf '%s\tmodified\n' "$rel" >> "$U/list"
  done <<EOF
$(cd "$UN" && find . -type f | sed 's|^\./||' | LC_ALL=C sort)
EOF
  while IFS= read -r rel; do
    [ -n "$rel" ] && [ -e "$rel" ] && printf '%s\tdeleted\n' "$rel" >> "$U/list"
  done < "$UDEL"
  while IFS="$(printf '\t')" read -r rel what; do
    [ -z "$(git status --porcelain -- "$rel" 2>/dev/null)" ] || dirty="$dirty
  $rel"
  done < "$U/list"
  [ -z "$dirty" ] || die "these files it would write have uncommitted changes: commit them or undo them, then run this again$dirty"

  say ""
  say "upgrade: jarvis ${v_from:-of an unknown version (no JARVIS_PLUGIN_VERSION yet)} → $v_to"
  if [ -s "$U/list" ] && [ $INTERACTIVE = 1 ]; then
    sed 's/	/ — /; s/^/  /' "$U/list"
    ask "Write these $(wc -l < "$U/list" | tr -d ' ') changes" "y"
    case "$REPLY" in y|Y|yes) ;; *) die "nothing written" ;; esac
  fi
  while IFS="$(printf '\t')" read -r rel what; do
    if [ "$what" = deleted ]; then rm -f "$rel" || die "can't delete $rel"; continue; fi
    case "$rel" in */*) d=${rel%/*} ;; *) d=. ;; esac
    { [ -d "$d" ] || mkdir -p "$d"; } && cp -p "$UN/$rel" "$rel.install.$$" && mv -f "$rel.install.$$" "$rel" \
      || { rm -f "$rel.install.$$"; die "can't write $rel"; }
  done < "$U/list"

  # jarvis status's lead line; the band line status writes into the notes file is put back.
  # No background refresh: the models list and agy's quota (`agy -p /quota`) would run an
  # agent CLI and write to the home folder from an install.
  mkdir -p "$U/open" || die "can't make $U/open"
  for f in handoffs/OPEN*.md; do [ -f "$f" ] && cp -p "$f" "$U/open/"; done
  st=$(JARVIS_NO_REFRESH=1 handoffs/bin/jarvis status </dev/null 2>&1) || st="jarvis: handoffs/bin/jarvis status failed: $(printf '%s\n' "$st" | tail -n 1)
$st"
  for f in handoffs/OPEN*.md; do
    [ -f "$f" ] || continue
    # whole, mode included: status's rewrite goes through mktemp, which leaves it 0600
    if [ -f "$U/open/${f##*/}" ]; then cp -p "$U/open/${f##*/}" "$f" || die "can't put $f back as it was"; else rm -f "$f"; fi
  done
  jl=$(printf '%s\n' "$st" | grep -E '^(jarvis: |JARVIS_LEAD_AGENT=|JARVIS IS LIMITED)')
  [ -n "$jl" ] || jl="jarvis: $eff — Claude Code is Jarvis here, so status prints no lead line"

  if [ "$eff" = agy ]; then
    say "agy needs the jarvis:run skill, once (this script doesn't run it):"
    say "  agy plugin install $PLUGIN"
  fi
  if [ -s "$UNOTE" ]; then say "left as they were:"; cat "$UNOTE"; fi
  if [ -s "$U/list" ]; then
    say "changed (nothing committed: look it over with git diff, then commit it, e.g. \"chore: upgrade Jarvis to $v_to\"):"
    sed 's/	/ — /; s/^/- /' "$U/list"
  else
    say "changed: nothing — already up to date with jarvis $v_to"
  fi
  say "do by hand:"
  if [ -s "$UHAND" ]; then cat "$UHAND"; else say "- nothing"; fi
  printf '%s\n' "$jl"
}
[ $UPGRADE = 0 ] || { upgrade; exit 0; }

# the lead
lead=""
for a in $AGENTS; do in_list "$a" "$found_agents" && { lead=$a; break; }; done
if [ $G_LEAD = 1 ]; then
  in_list "$O_LEAD" "$found_agents" || die "--lead $O_LEAD: $O_LEAD isn't on PATH (found: $found_agents)"
  lead=$O_LEAD
elif [ $INTERACTIVE = 1 ]; then
  while :; do
    ask "Jarvis runs on ($(comma "$found_agents"))" "$lead"
    in_list "$REPLY" "$found_agents" && { lead=$REPLY; break; }
    say "  $REPLY: pick one of $(comma "$found_agents")"
  done
fi

# its model
model=$(default_model "$lead")
if [ $G_MODEL = 1 ]; then
  why=$(model_ok "$lead" "$O_MODEL") || die "--lead-model $why"
  model=$O_MODEL
elif [ "$lead" = opencode ]; then
  [ $INTERACTIVE = 1 ] || die "an OpenCode Jarvis has no default model: pass --lead-model provider/model (opencode models lists them)"
  list=$(opencode_models)
  if [ -n "$list" ]; then
    say "OpenCode's models (opencode models):"
    printf '%s\n' "$list" | awk '{printf "  %3d  %s\n", NR, $0}'
  else
    say "opencode models listed nothing: type the id as provider/model"
  fi
  while :; do
    printf 'Jarvis model, a number or provider/model: '
    IFS= read -r REPLY || die "no model chosen: an OpenCode Jarvis needs one (--lead-model provider/model)"
    case "$REPLY" in ''|*[!0-9]*) m=$REPLY ;; *) m=$(printf '%s\n' "$list" | awk -v n="$REPLY" 'NR == n + 0')
      [ -n "$m" ] || { say "  $REPLY: not on the list"; continue; } ;; esac
    if why=$(model_ok opencode "$m"); then model=$m; break; fi
    say "  $why"
  done
elif [ $INTERACTIVE = 1 ]; then
  while :; do
    ask "Jarvis's model$(model_note "$lead")" "$model"
    if why=$(model_ok "$lead" "$REPLY"); then model=$REPLY; break; fi
    say "  $why"
  done
fi

# the workers
workers=$found_agents
if [ $G_WORKERS = 1 ] || [ $INTERACTIVE = 1 ]; then
  if [ $G_WORKERS = 1 ]; then w=$O_WORKERS; else ask "Workers may run on" "$(comma "$found_agents")"; w=$REPLY; fi
  while :; do
    workers="" why=""
    set -f   # a * typed here is a word, not the files in this folder
    for a in $(printf '%s' "$w" | tr ',' ' '); do
      if ! in_list "$a" "$AGENTS"; then why="$a: give claude, agy, codex or opencode"; break; fi
      if ! in_list "$a" "$found_agents"; then why="$a isn't on PATH (found: $found_agents)"; break; fi
      in_list "$a" "$workers" || workers="$workers${workers:+ }$a"
    done
    set +f
    [ -n "$why" ] || [ -n "$workers" ] || why="no workers given"
    [ -n "$why" ] || break
    [ $G_WORKERS = 0 ] || die "--workers $why"
    say "  $why"; ask "Workers may run on" "$(comma "$found_agents")"; w=$REPLY
  done
fi

# the host
host=""
for h in $HOSTS; do in_list "$h" "$found_hosts" && { host=$h; break; }; done
if [ $G_HOST = 1 ]; then
  in_list "$O_HOST" "$found_hosts" || die "--host $O_HOST: it isn't available here (found: $found_hosts)"
  host=$O_HOST
elif [ $INTERACTIVE = 1 ]; then
  while :; do
    ask "Workers' host ($(comma "$found_hosts"))" "$host"
    in_list "$REPLY" "$found_hosts" && { host=$REPLY; break; }
    say "  $REPLY: pick one of $(comma "$found_hosts")"
  done
fi

# the checks, inferred as jarvis:setup's interview does
infer_checks() {
  if [ -f package.json ] && grep -Eq '"test"[[:space:]]*:' package.json && ! grep -q 'no test specified' package.json; then
    if [ -f pnpm-lock.yaml ]; then echo "pnpm test"
    elif [ -f yarn.lock ]; then echo "yarn test"
    elif [ -f bun.lock ] || [ -f bun.lockb ]; then echo "bun run test"
    else echo "npm test"; fi
  elif [ -f pytest.ini ] || [ -f conftest.py ] || { [ -f pyproject.toml ] && grep -q 'pytest' pyproject.toml; } \
       || { [ -f setup.cfg ] && grep -q 'tool:pytest' setup.cfg; } || { [ -f tox.ini ] && grep -q 'pytest' tox.ini; }; then
    echo "pytest"
  elif [ -f go.mod ]; then echo "go test ./..."
  elif [ -f Cargo.toml ]; then echo "cargo test"
  else
    for f in Makefile makefile GNUmakefile; do
      [ -f "$f" ] && grep -Eq '^test[[:space:]]*:' "$f" && { echo "make test"; break; }
    done
  fi
}
checks=$(infer_checks)
checks_note=""
[ -n "$checks" ] || { checks=true; checks_note="no test command found, so the checks are \`true\`: put the real ones on the Checks lines of CLAUDE.md and AGENTS.md"; }
checks_ok() { # prints why not and returns 1
  case "$1" in "") echo "the checks are empty: give a command, or true"; return 1 ;; esac
  case "$1" in *"
"*) echo "the checks must be one shell line"; return 1 ;; esac
  case "$1" in *'`'*) echo "the checks can't contain a backtick: they go inside one in CLAUDE.md and AGENTS.md"; return 1 ;; esac
  return 0
}
if [ $G_CHECKS = 1 ]; then
  why=$(checks_ok "$O_CHECKS") || die "--checks: $why"
  checks=$O_CHECKS checks_note=""
elif [ $INTERACTIVE = 1 ]; then
  while :; do
    ask "Checks workers run before handing off" "$checks"
    if why=$(checks_ok "$REPLY"); then [ "$REPLY" = "$checks" ] || checks_note=""; checks=$REPLY; break; fi
    say "  $why"
  done
fi

# what the .claude/ merge needs, checked before anything is written
claude_files=0
in_list claude "$found_agents" && claude_files=1
[ $claude_files = 0 ] || [ ! -e .claude/settings.json ] || settings_merge

# ---------------------------------------------------------------- the placeholders

lockfiles=""
for f in package-lock.json pnpm-lock.yaml yarn.lock bun.lock bun.lockb uv.lock poetry.lock Pipfile.lock Cargo.lock go.sum Gemfile.lock composer.lock; do
  [ -f "$f" ] && lockfiles="$lockfiles${lockfiles:+, }\`$f\`"
done
only=""
[ -z "$(find . -maxdepth 3 -type d -name migrations -not -path './.git/*' -not -path './node_modules/*' 2>/dev/null | head -n 1)" ] \
  || only="applying database migrations, "
[ -z "$lockfiles" ] || only="${only}editing $lockfiles, "
only="${only}deploys and releases, and touching real user data."

web=0
for f in index.html next.config.* vite.config.* astro.config.* svelte.config.*; do [ -e "$f" ] && web=1; done
[ -f package.json ] && grep -Eq '"(dev|start)"[[:space:]]*:' package.json && web=1
if [ $web = 1 ]; then
  verify="the user opens the app in a browser: the handoff names the URL, the page and what to look for."
elif [ -f package.json ] || [ -f pyproject.toml ] || [ -f setup.py ] || [ -f go.mod ] || [ -f Cargo.toml ] || [ -f Makefile ]; then
  verify="the user runs the commands the handoff lists and compares what they print with what it says to expect."
else
  verify="the checks only: the handoff says which ran and what they printed."
fi

shared=""
for f in package.json pyproject.toml Cargo.toml go.mod Makefile tsconfig.json setup.cfg .github/workflows; do
  [ -e "$f" ] && shared="$shared\`$f\`, "
done
shared="$shared\`.gitignore\`"

export P_PROJECT_NAME P_APP_DIR_NOTE P_CHECKS P_JARVIS_ONLY P_VERIFY P_SHARED_FILES P_FREE_TIER_NEVER P_MAX_CLAUDE P_AMBER P_RED
P_PROJECT_NAME=$(basename "$(pwd -P)")
P_APP_DIR_NOTE="The app lives at the repo root."
P_CHECKS=$checks
P_JARVIS_ONLY=$only
P_VERIFY=$verify
P_SHARED_FILES=$shared
P_FREE_TIER_NEVER="credentials, production data or proprietary logic: third parties serve those models."
P_MAX_CLAUDE=unlimited P_AMBER=50 P_RED=75

say ""
say "lead:    $lead"
say "model:   $model$(model_note "$lead")"
say "workers: $(comma "$workers")"
say "host:    $host"
say "checks:  $checks"

# ---------------------------------------------------------------- writing

say ""
copy_tree "$T/handoffs" handoffs
chmod +x handoffs/bin/jarvis handoffs/bin/jarvis-lock.pl handoffs/bin/jarvis-headless.py handoffs/bin/jev.sh || die "can't chmod handoffs/bin"
fill handoffs/JARVIS.md
fill handoffs/jarvis.conf
conf_put handoffs/jarvis.conf JARVIS_HOST "$host"
conf_put handoffs/jarvis.conf JARVIS_LEAD_AGENT "$lead"
conf_put handoffs/jarvis.conf JARVIS_LEAD_MODEL "$model"
v=$(plugin_version); [ -z "$v" ] || conf_put handoffs/jarvis.conf JARVIS_PLUGIN_VERSION "$v"
{ printf '\n## Worker agents\n\n'
  printf 'install.sh set this repo up for workers on %s. Spawn no other agent until the user has installed it and added it here.\n' "$(comma "$workers")"
} >> handoffs/JARVIS.md || die "can't write handoffs/JARVIS.md"
say "wrote handoffs/ (JARVIS.md, OPEN.md, jarvis.conf, bin/, briefs/)"

for f in CLAUDE.md AGENTS.md; do
  cp "$T/$f" "$f.install.$$" && fill "$f.install.$$" || die "can't write $f"
  if [ -e "$f" ]; then
    { printf '\n'; cat "$f.install.$$"; } >> "$f" && rm -f "$f.install.$$" || die "can't write $f"
    say "appended Jarvis's part to your $f: read it through and merge any rule that now says the same thing twice"
  else
    mv "$f.install.$$" "$f" || die "can't write $f"
    say "wrote $f"
  fi
done

if [ "$lead" = codex ] || [ "$lead" = opencode ]; then
  mkdir -p handoffs/skills/jarvis-run || die "can't make handoffs/skills/jarvis-run"
  copy_tree "$RUN" handoffs/skills/jarvis-run
  say "wrote handoffs/skills/jarvis-run/ (the jarvis:run skill, which a $lead Jarvis reads as a file)"
fi

if [ $claude_files = 1 ]; then
  mkdir -p .claude/agents || die "can't make .claude/agents"
  copy_tree "$T/.claude/agents" .claude/agents
  if [ -e .claude/settings.json ]; then
    printf '%s\n' "$merged" > .claude/settings.json.install.$$ && mv .claude/settings.json.install.$$ .claude/settings.json \
      || { rm -f .claude/settings.json.install.$$; die "can't merge .claude/settings.json"; }
    statusline_keep handoffs/jarvis.conf
    say "merged Jarvis's hooks, permissions, env and statusline tap into your .claude/settings.json (git diff shows them)"
  else
    cp "$T/.claude/settings.json" .claude/settings.json || die "can't write .claude/settings.json"
    say "wrote .claude/ (settings.json, agents/)"
  fi
fi

gitignore_add .gitignore

left=$(grep -lE '\{\{[A-Z_]+\}\}' CLAUDE.md AGENTS.md handoffs/JARVIS.md handoffs/jarvis.conf 2>/dev/null)
[ -z "$left" ] || say "WARNING: a {{PLACEHOLDER}} is left in $(comma "$left"): the templates gained one this script doesn't know; fill it by hand"

# ---------------------------------------------------------------- what's next

say ""
say "Defaults taken (change them in the files named):"
[ -z "$checks_note" ] || say "- $checks_note"
say "- no cap on Claude sessions (JARVIS_MAX_CLAUDE=unlimited; a whole number opts into one); bands amber 50%, red 75% (handoffs/jarvis.conf)"
say "- JARVIS_HOST=$host pins the host; empty it in handoffs/jarvis.conf to pick it per terminal"
say "- only Jarvis: $only (handoffs/JARVIS.md, AGENTS.md)"
say "- verification: $verify (handoffs/JARVIS.md, AGENTS.md)"
[ $claude_files = 0 ] || say "- statusline tap on; no plugins switched off; heavy suites not wrapped in jarvis lock (jarvis:setup's interview does both)"
[ $claude_files = 1 ] || say "- no .claude/: claude isn't installed (jarvis:setup adds it once it is)"
say "- Jev installed and inert: handoffs/bin/jev.sh does nothing without TYPESAFE_API_KEY"
have jq || say "- jq is missing: jarvis spawn, the hooks and the band need it"
have perl || say "- perl is missing: jarvis lock needs it"

say ""
case "$lead" in
  claude)
    say "Next: open Claude Code in this repo on $model, effort high, and say \"you're Jarvis\"."
    case "$host" in
      tmux) say "  From a plain terminal: tmux new-session -s jarvis \"claude --model $model --effort high 'You are Jarvis.'\"" ;;
      superset) say "  In Superset: this project's shared-checkout workspace, Claude Code on $model / high." ;;
      ultron) say "  On Ultron: ultron project add . then ultron agent spawn --role jarvis --agent claude --model $model --effort high --permission-mode bypassPermissions --title jarvis --prompt \"You are Jarvis.\"" ;;
      rex) say "  In Rex: open a session in this repo's root and run claude --model $model --effort high 'You are Jarvis.'" ;;
      headless) say "  Any plain terminal or ADE in this repo's root will do: workers run in the background, with no terminal of their own." ;;
    esac
    say "  Claude Code needs the jarvis plugin: claude plugin marketplace add gorock007/jarvis && claude plugin install jarvis@jarvis" ;;
  *)
    if [ "$lead" = agy ]; then
      say "First, once, so agy has the jarvis:run skill (this script doesn't run it):"
      say "  agy plugin install $PLUGIN"
    fi
    case "$host" in
      tmux) where="inside tmux (tmux new-session -s jarvis), in this repo's root" ;;
      superset) where="in a Superset terminal of this project's shared-checkout workspace" ;;
      ultron) where="in an Ultron session in this repo (ultron project add . first)" ;;
      rex) where="in a Rex tab in this repo's root" ;;
      headless) where="in a plain terminal in this repo's root" ;;
    esac
    say "Next: $where, run handoffs/bin/jarvis lead"
    say "  It starts Jarvis on $lead/$model in that terminal."
    [ "$host" != headless ] || say "  Or, in an ADE already running $lead in this repo, tell it to follow handoffs/JARVIS.md and the jarvis:run skill."
    [ "$lead" != codex ] || say "  Codex may ask once to trust this folder." ;;
esac
if [ "$host" = headless ]; then
  say "Headless workers run in the background; nothing can type into Jarvis's own session, so Jarvis isn't woken"
  say "  when one finishes: handoffs/bin/jarvis status shows the watcher's alerts, and jarvis watch --ack <token> clears them."
fi
say "Nothing is committed: look it over (git status), then commit it, e.g. \"chore: add Jarvis workflow\"."
exit 0
