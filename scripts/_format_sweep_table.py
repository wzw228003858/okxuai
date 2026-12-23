#!/usr/bin/env python3
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
j = json.loads((ROOT / "runs/bt_flows/sweep_lever_sl.json").read_text(encoding="utf-8"))
rows = j["rows"]
order_sl = ["5%", "8%", "10%", "12%", "15%", "20%", "none"]

lines = [
    "lever x SL sweep | sizing=equity*0.95/2 | eq0=500",
    "comp = growth/dd across 1m+3m+6m; 12m wipe penalized",
    "",
]
hdr = (
    f"{'lev':>4} {'SL':>5} {'comp':>7} {'avgDD':>6} | "
    f"{'1m_end':>10} {'1m_ret%':>8} {'1m_dd':>6} {'1m_sl':>5} | "
    f"{'3m_end':>12} {'3m_ret%':>9} {'3m_dd':>6} | "
    f"{'6m_end':>12} {'6m_ret%':>9} {'6m_dd':>6} | "
    f"{'12m_end':>10} {'12m_ret%':>9} {'12m_dd':>6}"
)
lines += [hdr, "-" * len(hdr)]

csv_rows = []
for r in sorted(rows, key=lambda x: (x["lever"], order_sl.index(x["sl"]) if x["sl"] in order_sl else 99)):
    w = r["windows"]
    avgdd = r.get("avg_dd_1_3_6", "")
    lines.append(
        f"{r['lever']:4.0f} {r['sl']:>5} {r['composite']:7.2f} {str(avgdd):>6} | "
        f"{w['1m']['equity_end']:10.1f} {w['1m']['ret_pct']:8.1f} {w['1m']['dd']:6.1f} {w['1m']['n_sl']:5d} | "
        f"{w['3m']['equity_end']:12.1f} {w['3m']['ret_pct']:9.1f} {w['3m']['dd']:6.1f} | "
        f"{w['6m']['equity_end']:12.1f} {w['6m']['ret_pct']:9.1f} {w['6m']['dd']:6.1f} | "
        f"{w['12m']['equity_end']:10.1f} {w['12m']['ret_pct']:9.1f} {w['12m']['dd']:6.1f}"
    )
    csv_rows.append(
        {
            "lever": r["lever"],
            "sl": r["sl"],
            "composite": r["composite"],
            "avg_dd_1_3_6": avgdd,
            "1m_end": w["1m"]["equity_end"],
            "1m_ret_pct": w["1m"]["ret_pct"],
            "1m_dd": w["1m"]["dd"],
            "1m_sl_hits": w["1m"]["n_sl"],
            "1m_win_sess": w["1m"]["win_sess_pct"],
            "3m_end": w["3m"]["equity_end"],
            "3m_ret_pct": w["3m"]["ret_pct"],
            "3m_dd": w["3m"]["dd"],
            "3m_sl_hits": w["3m"]["n_sl"],
            "6m_end": w["6m"]["equity_end"],
            "6m_ret_pct": w["6m"]["ret_pct"],
            "6m_dd": w["6m"]["dd"],
            "12m_end": w["12m"]["equity_end"],
            "12m_ret_pct": w["12m"]["ret_pct"],
            "12m_dd": w["12m"]["dd"],
            "12m_min": w["12m"]["min_eq"],
        }
    )

lines += ["", "=== TOP 10 by composite ==="]
for i, r in enumerate(j["top_composite"], 1):
    w = r["windows"]
    lines.append(f"{i:2d}. {r['lever']:.0f}x SL={r['sl']} comp={r['composite']} avgDD={r['avg_dd']}")
    for lab in ("1m", "3m", "6m", "12m"):
        x = w[lab]
        lines.append(
            f"    {lab}: end={x['equity_end']} ret={x['ret_pct']}% dd={x['dd']}% "
            f"min={x['min_eq']} sess={x['n_sessions']} sl_hits={x['n_sl']} winS={x['win_sess_pct']}%"
        )

lines += ["", "=== RECOMMEND ===", json.dumps(j["recommend"], ensure_ascii=False, indent=2)]

out_txt = ROOT / "runs/bt_flows/sweep_lever_sl_明细.txt"
out_csv = ROOT / "runs/bt_flows/sweep_lever_sl_明细.csv"
out_txt.write_text("\n".join(lines), encoding="utf-8")
with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(csv_rows[0].keys()))
    w.writeheader()
    w.writerows(csv_rows)
print(f"wrote {out_txt}")
print(f"wrote {out_csv}")
print("\n".join(lines))
