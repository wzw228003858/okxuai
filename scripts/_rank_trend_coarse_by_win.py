#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Re-rank trend coarse screen by win rate."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "runs" / "bt_flows" / "live_melt17_trend_regime_coarse_eq500.json"
TXT = ROOT / "runs" / "bt_flows" / "live_melt17_trend_regime_coarse_eq500_by_win.txt"

d = json.loads(SRC.read_text(encoding="utf-8"))
rows = []
for k, v in d["by_label"].items():
    L = v["last1y"]
    R = v["random12"]
    wr = float(L.get("win_exit_pct") or 0)
    r12_wr = 100.0 * R["pos"] / max(1, R["n"])
    rows.append(
        {
            "label": k,
            "bull": v.get("trend_bull"),
            "range": v.get("trend_range"),
            "bear": v.get("trend_bear"),
            "win_pct": wr,
            "r12_win_pct": round(r12_wr, 1),
            "r12_pos": R["pos"],
            "r12_n": R["n"],
            "last1y_pnl": L.get("pnl"),
            "dd": L.get("dd"),
            "r12_med": R["med_pnl"],
            "r12_dd": R["med_dd"],
            "vs_melt17": L.get("vs_melt17"),
            "vs_med": R.get("vs_melt17_med"),
        }
    )

# primary: last1y exit win%; tie: r12 window win%; then r12 med pnl
rows.sort(
    key=lambda x: (x["win_pct"], x["r12_win_pct"], float(x["r12_med"] or 0)),
    reverse=True,
)
best = rows[0]["label"]
d["best_coarse_by_win"] = best
SRC.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")

lines = [
    "=== trend regime COARSE ranked by win% (exit win last1y) ===",
    d.get("last1y_range", ""),
    "sort: last1y win_exit_pct → r12 pos/n → r12 med_pnl",
    "",
    f"{'label':>16} {'B/R/E':>16} {'win%':>7} {'r12_wr':>7} {'last1y_pnl':>12} "
    f"{'dd%':>7} {'r12_med':>10} {'r12_dd':>7}",
]
for r in rows:
    mark = " <<" if r["label"] == best else ""
    bre = f"{r['bull']}/{r['range']}/{r['bear']}"
    lines.append(
        f"{r['label']:>16} {bre:>16} {r['win_pct']:6.1f}% "
        f"{r['r12_pos']:2d}/{r['r12_n']:<2d}({r['r12_win_pct']:4.0f}%) "
        f"{float(r['last1y_pnl'] or 0):+12.1f} {float(r['dd'] or 0):7.1f} "
        f"{float(r['r12_med'] or 0):+10.1f} {float(r['r12_dd'] or 0):7.1f}{mark}"
    )
lines.append("")
lines.append(f"best_by_win%: {best}")
TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
print("\n".join(lines))
print(f"wrote {TXT}")
