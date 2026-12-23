# -*- coding: utf-8 -*-
"""Recompute mae/bounce at actual ct_shape fire for new aave trades."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_aave"
HOUR, MIN = 3_600_000, 60_000
N = 30


def load_bars(ib, inst, t0, t1):
    by = {}
    href = (t0 // HOUR) * HOUR
    while href <= t1:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR
    return by


def main() -> None:
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    for p in sorted(FLOW.glob(f"F_trades_{TAG}_*.json")):
        lab = p.stem.split("_")[-1]
        for t in json.loads(p.read_text(encoding="utf-8")):
            if t.get("reason") != "ct_shape":
                continue
            inst = t["inst"]
            entry = float(t["entry_px"])
            em = int(t["entry_ts"])
            exit_ts = int(t["exit_ts"])
            fire_bar = (exit_ts // MIN) * MIN
            by = load_bars(ib, inst, em, fire_bar + HOUR)
            bars = []
            tt = (em // MIN) * MIN
            while tt <= fire_bar:
                got = by.get(tt)
                if got and got[0] > 0 and tt + 59_999 >= em:
                    bars.append((tt, *got))
                tt += MIN
            peak = mae = 0.0
            for _, _o, h, l, c in bars:
                peak = max(peak, h / entry - 1.0)
                mae = max(mae, (entry - l) / entry)
            win = bars[-N:]
            closes = [b[4] for b in win]
            lows = [b[3] for b in win]
            highs = [b[2] for b in win]
            bounce = (max(closes) - min(lows)) / entry
            rc = closes[-1] / entry - 1.0
            hold = (fire_bar + 59_999 - em) / 60_000.0
            pass_mae = mae >= 0.055 - 1e-12
            pass_bo = bounce <= 0.05 + 1e-12
            print(
                f"{lab} {inst.split('-')[0]:8} hold={hold:.0f} mae={mae:.4f} "
                f"bounce={bounce:.4f} rc={rc:.4f} peak={peak:.4f} "
                f"pass_mae={pass_mae} pass_bo={pass_bo} pnl={float(t['pnl']):+.1f}",
                flush=True,
            )


if __name__ == "__main__":
    main()
