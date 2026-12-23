#!/usr/bin/env python3
"""Coarse baseline only (1H, no intrabar) for 6/8 slot live pack."""
from __future__ import annotations

import gc
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt
import retest_live_6slot_anytime as a6
import retest_live_onboard_offboard as ob

EQ0 = 3000.0
INTRA_REF = {6: 613139.44, 8: 844351.97}
OUT = ROOT / "runs" / "bt_flows" / "live_coarse_baseline_6v8_eq3000.json"


def main() -> int:
    bt.GATES["min_abs_ret"] = 0.10
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps)
    t0 = stamps_all[-1] - 365 * bt.DAY_MS
    stamps = [t for t in stamps_all if t >= t0]
    maps = {
        inst: {t: r for t, r in m.items() if t >= t0 - bt.DAY_MS}
        for inst, m in maps.items()
        if any(t >= t0 - bt.DAY_MS for t in m)
    }
    rng = (
        f"{datetime.fromtimestamp(stamps[0]/1000, bt.BJ):%Y-%m-%d}"
        f"->{datetime.fromtimestamp(stamps[-1]/1000, bt.BJ):%Y-%m-%d}"
    )
    rows = []
    for slots in (6, 8):
        r = a6.simulate_6slot(
            maps,
            stamps,
            set(),
            cool=False,
            eq0=EQ0,
            max_slots=slots,
            max_hold_h=18,
            tp=0.03,
            sl=0.10,
            sl_cool_h=1.0,
            entry_window_sec=0,
            intrabar=None,
            topup_floor=0.0,
        )
        ref = INTRA_REF[slots]
        row = {
            "slots": slots,
            "mode": "coarse_1H",
            "pnl": r["pnl"],
            "equity_end": r["equity_end"],
            "dd": r["dd"],
            "n_enter": r["n_enter"],
            "n_tp": r["n_tp"],
            "n_sl": r["n_sl"],
            "intrabar_pnl_ref": ref,
            "delta_vs_intrabar": round(float(r["pnl"]) - ref, 2),
        }
        rows.append(row)
        print(
            f"{slots}slot COARSE pnl={r['pnl']:+.1f} dd={r['dd']:.1f} "
            f"ent={r['n_enter']} | intrabar ref={ref:+.1f} "
            f"delta={row['delta_vs_intrabar']:+.1f}",
            flush=True,
        )
    report = {
        "mode": "coarse_1H_no_intrabar",
        "note": "screen only; intrabar refs from prior full BT",
        "eq0": EQ0,
        "range": rng,
        "pack": "min_abs>=10% TP3/SL10 hold18 no_window SL cool 1h compound",
        "rows": rows,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
