# -*- coding: utf-8 -*-
import csv
import re
from pathlib import Path

flow = Path(r"D:/okxuai/runs/bt_flows")
log = flow / "_probe_rank_vs_amp.log"
ref = {"jan26": 194.5, "feb26": 4073.5, "jun26": 2717.4, "sep26": 882.9}
knives = ["base", "sk0", "sk2", "p1only", "a10", "a12", "a15"]
months = ["jan26", "feb26", "jun26", "sep26"]
ends = {
    "jan26": "2026-01-31",
    "feb26": "2026-02-28",
    "jun26": "2026-06-30",
    "sep26": "2026-09-30",
}
done: dict[tuple[str, str], float | None] = {}
if log.exists():
    for line in log.open(encoding="utf-8", errors="replace"):
        m = re.search(r"DONE A_bj01_rva_(\w+)/(\w+) eq (\S+)", line)
        if m:
            eq = m.group(3)
            done[(m.group(1), m.group(2))] = None if eq == "None" else float(eq)


def last_eq(k: str, m: str):
    p = flow / f"F_overnight_A_bj01_rva_{k}_{m}_daily.csv"
    if not p.exists():
        return None, 0, ""
    rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
    if not rows:
        return None, 0, ""
    keys = list(rows[0].keys())
    return float(rows[-1][keys[1]]), len(rows), rows[-1][keys[0]]


print("knife    jan              feb              jun              sep              sum")
for k in knives:
    parts = []
    s = 0.0
    n = 0
    for m in months:
        key = (k, m)
        if key in done:
            eq = done[key]
            if eq is None:
                parts.append(f"{m[:3]}=ERR")
                continue
            d = eq - ref[m]
            parts.append(f"{m[:3]}={eq:.0f}({d:+.0f})")
            s += eq
            n += 1
            continue
        peq, nrows, ld = last_eq(k, m)
        if peq is None:
            parts.append(f"{m[:3]}=--")
            continue
        if ld == ends[m] and nrows >= 27:
            d = peq - ref[m]
            parts.append(f"{m[:3]}={peq:.0f}({d:+.0f})*")
            s += peq
            n += 1
        else:
            day = ld[8:] if len(ld) >= 10 else "?"
            parts.append(f"{m[:3]}~{peq:.0f}/d{day}({nrows})")
    sum_s = f"{s:.0f}" if n == 4 else (f"{s:.0f}*n={n}" if n else "--")
    print(f"{k:8} " + " | ".join(parts) + f" | {sum_s}")

print()
print("DONE count", len(done), "/ 28")
print("* = csv 月末但 log 无 DONE；~ = 未跑完")
print("含义: base双跳 sk0不跳 sk2过跳 p1only只组池跳 a10/12/15=单跳+振幅门")
