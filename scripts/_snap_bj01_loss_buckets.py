# -*- coding: utf-8 -*-
"""Quick loss-bucket snapshot from existing diag trades + ledger abs months."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
MONTHS = [
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]
ABS = {"nov25", "feb26", "mar26", "aug26"}


def main() -> None:
    led = json.loads((FLOW / "F_D_STARS_LEDGER.json").read_text(encoding="utf-8"))
    cells = (led.get("data") or {}).get("bj01_sm08L") or {}
    print("ABS loss (t1mf ledger eq<500):")
    for m in [
        "oct25",
        "nov25",
        "dec25",
        *MONTHS,
    ]:
        eq = float((cells.get(m) or {}).get("eq") or 0)
        if eq and eq < 500:
            print(f"  {m}: {eq:.1f}")

    print("\nOld-path diag trade buckets (mechanism shape; eqs pre-t1mf):")
    for lab in MONTHS:
        p = FLOW / f"F_trades_A_bj01_sm_diag_{lab}.json"
        if not p.exists():
            print(f"  {lab}: NO TRADES")
            continue
        trades = json.loads(p.read_text(encoding="utf-8"))
        lose = [t for t in trades if float(t.get("pnl") or 0) < 0]
        win = [t for t in trades if float(t.get("pnl") or 0) > 0]
        bs: dict[str, float] = defaultdict(float)
        for t in lose:
            k = f"{t.get('reason')}|{t.get('side')}"
            bs[k] += float(t.get("pnl") or 0)
        wtrail = sum(float(t.get("pnl") or 0) for t in win if t.get("reason") == "trail")
        mark = " ABS" if lab in ABS else ""
        print(
            f"  {lab}{mark}: lose={sum(float(t.get('pnl') or 0) for t in lose):.0f} "
            f"win_trail={wtrail:.0f}"
        )
        for k, v in sorted(bs.items(), key=lambda x: x[1])[:5]:
            print(f"    {k}: {v:.0f}")


if __name__ == "__main__":
    main()
