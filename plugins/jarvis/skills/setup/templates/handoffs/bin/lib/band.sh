# shellcheck shell=bash
# Sourced by bin/jarvis; not run on its own.
# ---------------------------------------------------------------- band

# Prints "<band>\t<one-line explanation>", band green | amber | red. The reading comes
# from `jarvis statusline`, which Claude Code feeds its own 5-hour and 7-day numbers;
# rate limits are per account, so one machine-wide reading serves every repo (the
# repo's own copy only when there is none yet). It fails closed: no reading, no jq or
# an unreadable one is amber, and so is a reading older than JARVIS_STALE_MIN whose
# window hasn't reset. A window that has reset since is green only while the reading
# is under 5 h old. Besides the window average (pace) it watches the burn rate from
# the history: amber when that rate would use up the window before it resets, or is
# JARVIS_BURN_AMBER or more; red when it reaches 100% within 30 minutes.
band() {
  local f burn
  have jq || { printf 'amber\tunknown band, treated as amber: jq not installed\n'; return; }
  f="$JHOME/usage.json"
  [ -s "$f" ] || f="$STATE/usage.json"
  [ -s "$f" ] || { printf 'amber\tunknown band, treated as amber: no statusline reading yet — check `/usage`\n'; return; }
  burn=$(usage_burn "$f")
  jq -r --argjson now "$(now)" --argjson amber "$JARVIS_AMBER" --argjson red "$JARVIS_RED" \
    --argjson amber7 "${JARVIS_AMBER_7D:-80}" --argjson red7 "${JARVIS_RED_7D:-95}" \
    --argjson stale "$JARVIS_STALE_MIN" --argjson bmin "$JARVIS_BURN_MIN" --argjson bamber "$JARVIS_BURN_AMBER" \
    --argjson burn "${burn:-null}" '
    def hm: (. / 60 | floor) as $m | "\($m / 60 | floor)h\($m % 60 | tostring | if length < 2 then "0" + . else . end)m";
    def dh: if . >= 86400 then "\((. / 86400) | floor)d\((((. % 86400) / 3600) | floor))h" else hm end;
    def worse($a; $b): if $a == "red" or $b == "red" then "red" elif $a == "amber" or $b == "amber" then "amber" else "green" end;
    (.five_hour.used_percentage // null) as $u
    | (.five_hour.resets_at // null) as $r
    | (if (.seven_day.used_percentage | type) == "number" and $now < (.seven_day.resets_at // $now + 1)
       then .seven_day.used_percentage else null end) as $w
    | (if $w != null and (.seven_day.resets_at | type) == "number" and .seven_day.resets_at > $now
       then " (resets in \((.seven_day.resets_at - $now) | dh))" else "" end) as $wr
    | (if (.ts | type) == "number" then (($now - .ts) / 60 | floor) else null end) as $age
    | (if $w == null then "green" elif $w >= $red7 then "red" elif $w >= $amber7 then "amber" else "green" end) as $wb
    | (if $w != null then " · 7d \($w | round)%\($wr)" else "" end) as $wt
    | if ($u | type) != "number" or ($r | type) != "number" or $age == null then
        "amber\tunknown band, treated as amber: the reading has no 5-hour window"
      elif $now >= $r then
        if $age < 300 then "\($wb)\tthe 5-hour window has reset since the last reading (\($age) min ago)\($wt)"
        else "amber\tunknown band, treated as amber: the last reading is \($age * 60 | hm) old and its window has reset since" end
      else
        (18000 - ($r - $now)) as $el
        | (($r - $now) / 60) as $left
        | (if $el >= 1800 then ($u * 18000 / $el) else null end) as $pace
        | (if $burn != null and $burn > 0 then $u + $burn * $left / $bmin else null end) as $proj
        | (if $burn != null and $burn > 0 then $u + $burn * ([30, $left] | min) / $bmin else null end) as $soon
        | (if $u >= $red or ($soon // 0) >= 100 then "red"
           elif $u >= $amber or ($pace // 0) >= 100 or ($proj // 0) >= 100 or ($burn // 0) >= $bamber then "amber"
           else "green" end) as $b5
        | ($age > $stale) as $old
        | worse(worse($b5; $wb); if $old then "amber" else "green" end) as $b
        | "\($b)\t" + (if $old then "stale reading (\($age) min old), treated as amber: " else "" end)
          + "5h \($u | round)% used, \($el | hm) into the window"
          + (if $pace then ", on pace for \($pace | round)%" else "" end)
          + (if $burn != null then ", burning \($burn | round) pts/\($bmin) min"
               + (if ($proj // 0) >= 100 then " (100% in \((100 - $u) * $bmin / $burn | floor) min)" else "" end)
             else "" end)
          + $wt
          + (if $age > 20 and ($old | not) then " · reading \($age) min old" else "" end)
      end' "$f" 2>/dev/null || printf 'amber\tunknown band, treated as amber: unreadable %s\n' "$f"
}

# $1 = the reading: 5-hour points used per JARVIS_BURN_MIN minutes, from the history
# lines of the same window; empty when the history spans under 5 minutes of it. The
# baseline is the last line at least JARVIS_BURN_MIN before the reading, else (or when
# that one is far older, after a gap) the first line since.
usage_burn() {
  local h="$JHOME/usage.hist" cur
  [ -s "$h" ] || return 0
  cur=$(jq -r '"\(.ts) \(.five_hour.used_percentage) \(.five_hour.resets_at)"' "$1" 2>/dev/null) || return 0
  tail -n 500 "$h" | awk -v cur="$cur" -v w=$((JARVIS_BURN_MIN * 60)) '
    BEGIN { split(cur, c, " "); ts = c[1] + 0; u = c[2] + 0; r = c[3] + 0 }
    NF >= 4 && $1 + 0 <= ts && $4 - r < 600 && r - $4 < 600 {
      if ($1 + 0 <= ts - w) { bt = $1; bu = $2; hb = 1 } else if (!fo) { ft = $1; fu = $2; fo = 1 }
    }
    END {
      if (hb && (!fo || ts - bt <= 2 * w || ts - ft < 300)) { t = bt; v = bu }
      else if (fo) { t = ft; v = fu }
      else exit
      if (ts - t < 300) exit
      d = u - v; if (d < 0) d = 0
      printf "%.1f\n", d * w / (ts - t)
    }'
}

# band() and the caps don't take this reducer's output; spawn's agy gate does (provider_agy_red).
provider_report() { # $1 format, $2 legacy band line, remaining query flags
  local format=$1 legacy=$2
  shift 2
  have python3 && [ -f "${JARVIS_LIB%/lib}/jarvis-provider.py" ] || return 1
  python3 -I -B "${JARVIS_LIB%/lib}/jarvis-provider.py" \
    --root "$ROOTP" --home "$JHOME" --state "$STATE" --format "$format" \
    --band "${legacy%%$TAB*}" --reason "${legacy#*$TAB}" --stale "$JARVIS_STALE_MIN" \
    --cooldown="${JARVIS_PROVIDER_COOLDOWN_MIN-15}" \
    --quota-cooldown="${JARVIS_PROVIDER_QUOTA_COOLDOWN_MIN-60}" \
    --decay="${JARVIS_PROVIDER_DECAY_MIN-30}" \
    --agy-amber-5h="${JARVIS_AGY_QUOTA_AMBER_5H-50}" --agy-red-5h="${JARVIS_AGY_QUOTA_RED_5H-20}" \
    --agy-amber-7d="${JARVIS_AGY_QUOTA_AMBER_7D-40}" --agy-red-7d="${JARVIS_AGY_QUOTA_RED_7D-15}" "$@"
}

provider_agy_refresh() { # `agy usage --json`, else `agy -p /quota`, into $JHOME/agy-quota.json; no model call
  have python3 && [ -f "${JARVIS_LIB%/lib}/jarvis-provider.py" ] || return 0
  python3 -I -B "${JARVIS_LIB%/lib}/jarvis-provider.py" --refresh-agy-quota --home "$JHOME"
}

# Starts that refresh (`agy usage --json`, falling back to `agy -p /quota`) in the background,
# at most once per JARVIS_AGY_QUOTA_REFRESH_MIN, and only when agy is in use here (the lead, a
# running worker) or a reading already exists. Never waits.
provider_agy_refresh_bg() {
  local m=${JARVIS_AGY_QUOTA_REFRESH_MIN-15} t
  [ -z "${JARVIS_NO_REFRESH:-}" ] || return 0   # install.sh's own status: jarvis.conf can't turn this back on
  case "$m" in ''|*[!0-9]*) m=x ;; esac
  if [ "$m" = x ] || [ "${#m}" -gt 4 ] || [ "$((10#$m))" -gt 1440 ]; then
    echo "jarvis: JARVIS_AGY_QUOTA_REFRESH_MIN must be integer minutes 0–1440; using 15" >&2
    m=15
  fi
  m=$((10#$m))
  [ "$m" -gt 0 ] && have python3 && have "${JARVIS_AGY_BIN:-agy}" || return 0
  [ "$(lead_agent)" = agy ] || [ -f "$JHOME/agy-quota.json" ] || running_lines | grep -q '· agy/' || return 0
  t=$(head -n 1 "$JHOME/agy-quota.tried" 2>/dev/null)
  case "$t" in ''|*[!0-9]*) ;; *) [ "$t" -gt "$(now)" ] || [ $(( $(now) - t )) -ge $((m * 60)) ] || return 0 ;; esac
  (provider_agy_refresh </dev/null >/dev/null 2>&1 &)
}

provider_advice() { # warnings never refuse or alter a launch
  provider_report advice "$(band)" --agent="$1" --model="${2:-}" >&2 \
    || echo 'jarvis spawn: provider warning: unknown · telemetry unavailable · expires unknown · source unknown' >&2
  return 0
}

provider_availability() {
  provider_report availability "$(band)" --agent="$1" --model="${2:-}" \
    || echo 'route availability: unknown (telemetry unavailable); quota is not guaranteed'
  return 0
}

provider_status() {
  provider_report status "$1" || printf 'claude caps: %s · stale/unknown-activity (provider telemetry unavailable) · %s\n' "${1%%$TAB*}" "${1#*$TAB}"
}

provider_agy_summary() { # one compact agy quota clause for OPEN.md, or empty when absent/stale
  local q=""
  [ "$(lead_agent)" = agy ] && q="--agent=agy"
  # shellcheck disable=SC2086
  provider_report agy-summary "$1" $q 2>/dev/null || true
}

provider_agy_red() { # prints Gemini quota summary when fresh and red, else empty; never runs agy
  provider_report agy-gate "$1" --agent=agy 2>/dev/null || true
}

cmd_band() {
  local legacy
  case "$#:${1:-}" in 0:|1:--claude|1:--json|1:--refresh) ;; *) echo 'usage: jarvis band [--claude | --json | --refresh]' >&2; return 2 ;; esac
  case "${1:-}" in
    --claude) ;;
    --refresh) provider_agy_refresh ;;
    *) provider_agy_refresh_bg ;;
  esac
  legacy=$(band)
  case "${1:-}" in
    --claude) printf '%s\n' "$legacy" | tr '\t' ' ' ;;
    --json)
      provider_report json "$legacy" || {
        if have jq; then
          jq -n --arg b "${legacy%%$TAB*}" --arg r "${legacy#*$TAB}" \
            '{schema:1,claude_enforcement:{band:$b,reason:$r},claude_tap:{state:"stale/unknown-activity",reason:"provider telemetry unavailable"},providers:[],coverage:{warnings:["provider_unavailable"]}}'
        else
          printf '%s\n' '{"schema":1,"claude_enforcement":{"band":"amber","reason":"unknown band, treated as amber: jq not installed"},"claude_tap":{"state":"stale/unknown-activity","reason":"provider telemetry unavailable"},"providers":[],"coverage":{"warnings":["provider_unavailable"]}}'
        fi
      } ;;
    *) printf '%s\n' "$legacy" | tr '\t' ' '
       provider_report lines "$legacy" || echo 'providers: unknown · telemetry unavailable' ;;
  esac
}
