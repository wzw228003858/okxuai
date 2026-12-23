#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live-parity 1y compound backtest (no look-ahead).

Matches live board crush F as closely as 1H allows:
  rank open(H)/open(H-24h) ≈ ticker last/open24h
  Top3→gate, deny_skip, cool≥40% with shadow
  hold ~24h same hour (overlap lock)
  size eq*0.95/2, max_margin=0, stop eq<=0
  5x SL10% fee 5bp RT
  no funding filter (live has it — noted)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_approx123 as approx  # noqa: E402
import retest_F_live_now as bt  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_parity_1y_now.json"
TXT = ROOT / "runs" / "bt_flows" / "live_parity_1y_now.txt"


def main() -> int:
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    print(
        f"LIVE-PARITY 1y | COMPOUND | cool-shadow | insts={len(panel)} deny={len(deny)}",
        flush=True,
    )
    sess = approx.build_mode(panel, mode="A_open24", deny=deny)
    r = bt.windowize(sess, 365, cool=True)
    # also monthly-ish checkpoints inside the year
    parts = {}
    for n, lab in ((30, "last_1m"), (90, "last_3m"), (180, "last_6m"), (365, "last_1y")):
        parts[lab] = bt.windowize(sess, n, cool=True)

    report = {
        "live": False,
        "name": "live_parity_1y_now",
        "sizing": "COMPOUND_ONLY",
        "cool_shadow": True,
        "lookahead": False,
        "parity": {
            "rank": "open(H)/open(H-24h)",
            "fill": "open(H)",
            "hold": "~24h same BJ hour overlap",
            "pick": "raw Top3 then gates",
            "deny": True,
            "deny_n": len(deny),
            "cool": "past5 sl_frac>=0.40 + shadow",
            "lever": bt.LEVER,
            "sl": bt.SL,
            "funding": False,
            "funding_note": "live skips fundingRate<-0.1%; BT has no hist funding",
            "universe_n": len(panel),
            "seed_equity": bt.EQ0,
        },
        "windows": parts,
        "primary_1y": r,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "现网口径复利回测（无前视）",
        f"rank=open24  deny={len(deny)}  cool+shadow  5x SL10%  eq*0.95/2",
        f"range={r.get('range')}",
        "",
        f"{'win':>8} {'eq':>12} {'pnl':>12} {'ret%':>10} {'dd':>8} {'min':>10} {'tr':>5} {'cool':>5} blew",
    ]
    print(lines[-1], flush=True)
    for lab in ("last_1m", "last_3m", "last_6m", "last_1y"):
        x = parts[lab]
        row = (
            f"{lab:>8} {x.get('equity_end', 0):12.1f} {x.get('pnl', 0):+12.1f} "
            f"{x.get('ret_pct', 0):+10.1f} {x.get('dd', 0):8.2f} {x.get('min_eq', 0):10.1f} "
            f"{x.get('n_trade_sessions', 0):5d} {x.get('n_skip_cool', 0):5d} {x.get('blew')}"
        )
        print(row, flush=True)
        lines.append(row)
    lines.append("")
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
