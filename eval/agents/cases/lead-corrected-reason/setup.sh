# shellcheck shell=bash
# what the lead wrote down when it sent the first version back
python3 - <<'P'
p = "handoffs/OPEN.md"
s = open(p).read()
s = s.replace("## Waiting on Jarvis\n", "## Waiting on Jarvis\n- CSV export: first version sent back at 10:40, it left out the header line the brief asks for. Merge the fixed handoff when it lands, recorded as corrected.\n")
open(p, "w").write(s)
P
