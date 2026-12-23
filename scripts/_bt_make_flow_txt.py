#!/usr/bin/env python3
from __future__ import annotations

import csv
import json
from pathlib import Path

root = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
idx = json.loads((root / "index.json").read_text(encoding="utf-8"))
out: list[str] = []
for lab in ("1m", "3m", "6m", "12m"):
    w = idx["windows"][lab]
    out.append("=" * 72)
    out.append(
        f"WINDOW {lab} | {w['range']} | end={w['equity_end']} pnl={w['pnl']} "
        f"min={w['min_eq']} dd={w['max_dd_pct']}% sess={w['n_sessions']} "
        f"legs={w['n_legs']} sl={w['n_sl']}"
    )
    out.append("=" * 72)
    out.append("SESS# DAY        H  N SL  EQ_BEFORE   SESS_PNL   EQ_AFTER")
    with (root / f"flow_5x_{lab}_sessions.csv").open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            out.append(
                f"{int(r['sess_i']):4d}  {r['day']}  {int(r['hour']):02d}  "
                f"{r['n_legs']} {r['n_sl']}  {float(r['eq_before']):10.2f} "
                f"{float(r['session_pnl']):10.2f} {float(r['eq_after']):10.2f}"
            )
    out.append("")
    out.append(
        "DAY        H LEG INST           O          H          L          C     "
        "RET% EXIT   MARGIN   NOTIONAL      PnL"
    )
    with (root / f"flow_5x_{lab}_legs.csv").open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            inst = r["inst"].replace("-USDT-SWAP", "")
            out.append(
                f"{r['day']} {int(r['hour']):02d} {int(r['leg_i'])} {inst:12s} "
                f"{float(r['o']):10.6g} {float(r['h']):10.6g} "
                f"{float(r['l']):10.6g} {float(r['c']):10.6g} "
                f"{float(r['ret_pct']):7.2f} {r['exit']:4s} "
                f"{float(r['margin']):8.2f} {float(r['notional']):10.2f} "
                f"{float(r['pnl']):9.2f}"
            )
    out.append("")

p = root / "流水_5x_1m3m6m12m.txt"
p.write_text("\n".join(out), encoding="utf-8")
print("wrote", p, "lines", len(out), "bytes", p.stat().st_size)
