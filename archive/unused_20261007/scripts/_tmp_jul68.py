# -*- coding: utf-8 -*-
import json
from pathlib import Path

p = Path(r"D:\okxuai\runs\bt_flows\F_trades_A_bj01_h15_le6m_jul26.json")
tr = json.loads(p.read_text(encoding="utf-8"))
for day in ("2026-07-06", "2026-07-08"):
    rows = [t for t in tr if t.get("day") == day]
    print("====", day, "n", len(rows), "pnl", round(sum(float(x.get("pnl") or 0) for x in rows), 1))
    for t in sorted(rows, key=lambda x: -float(x.get("pnl") or 0)):
        print(
            str(t.get("inst")).split("-")[0],
            t.get("side"),
            t.get("reason"),
            round(float(t.get("pnl") or 0), 1),
            str(t.get("entry_bj"))[11:13],
            "rr",
            round(float(t.get("rank_ret") or 0), 4),
            "hold",
            t.get("hold_h"),
        )
