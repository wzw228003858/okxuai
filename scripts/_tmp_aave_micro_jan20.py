# -*- coding: utf-8 -*-
"""Micro BT 2025-01-20 only with aave_exit on; expect fire on AAVE/LINK."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ.pop("BT_INTRA_NO_PERSIST", None)

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_aave_exit_jan25_sep26 import _ov  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_aave_micro"


def main() -> None:
    ov = _ov()
    print("ov aave_exit", ov.get("aave_exit"), "wif", ov.get("wif_exit"))
    # only Jan 20–21 stamps inside jan25 win
    lab = "jan25"
    _lab, start, end = ovn._win(lab)
    t0, t1 = ovn._ms("2025-01-20"), ovn._ms("2025-01-21")
    ovn._init(t0, t1)
    stamps = [t for t in ovn._WORKER["stamps_all"] if t0 <= t < t1]
    print("stamps", len(stamps), "first", stamps[0] if stamps else None)
    job = (TAG, "A", "jan20micro", ov, "1m")
    # monkey: need custom stamps - call simulate directly
    import retest_live_6slot_anytime as a6

    maps = ovn._WORKER["maps"]
    ib = ovn._WORKER["intrabar"]
    daily = FLOW / f"F_overnight_{TAG}_jan20_daily.csv"
    trades_p = FLOW / f"F_trades_{TAG}_jan20.json"
    for p in (daily, trades_p):
        if p.exists():
            p.unlink()
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=a6.PAST5_COOL_OFF,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + ovn.bt.HOUR_MS,
        tp=a6.NO_FIXED_TP_PCT,
        sl=0.10,
        lever=float(ovn.LEVER),
        max_slots=8,
        max_hold_h=a6.MAX_HOLD_DISABLED_H,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=float(ovn.EQ0),
        daily_path=str(daily),
        daily_print_tag=TAG,
        keep_trades=True,
        majors_maps={"BTC-USDT-SWAP": {}, "ETH-USDT-SWAP": {}, "SOL-USDT-SWAP": {}},
        majors_maps_bar_ms=60_000,
    )
    kw.update({k: v for k, v in ov.items() if k not in {"force_entry_short"}})
    print("kw aave_exit", kw.get("aave_exit"))
    r = a6.simulate_6slot(**kw)
    print(
        "n_aave",
        r.get("n_aave_exit"),
        "n_wif",
        r.get("n_wif_exit"),
        "n_sl",
        r.get("n_sl"),
        "eq",
        r.get("equity_end"),
    )
    aaves = [t for t in (r.get("trades") or []) if t.get("reason") == "aave_exit"]
    print("aave trades", len(aaves))
    for t in aaves:
        print(
            " ",
            t.get("inst"),
            t.get("entry_bj"),
            "->",
            t.get("exit_bj"),
            t.get("pnl"),
        )
    # also AAVE leg whatever reason
    for t in r.get("trades") or []:
        if "AAVE" in str(t.get("inst")) or "LINK" in str(t.get("inst")):
            print(
                "leg",
                t.get("inst"),
                t.get("side"),
                t.get("reason"),
                t.get("entry_bj"),
                t.get("exit_bj"),
                round(float(t.get("pnl") or 0), 2),
            )


if __name__ == "__main__":
    main()
