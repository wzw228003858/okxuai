# -*- coding: utf-8 -*-
"""AVAX 4/13：纸面筛 block_pnl vs 全窗 pnut_exit pnl 差在哪。"""
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path("runs/bt_flows")


def main() -> None:
    base = json.loads(
        (FLOW / "F_trades_A_bj01_sm_slv06_aave_apr25.json").read_text(encoding="utf-8")
    )
    pnut = json.loads(
        (FLOW / "F_trades_A_bj01_sm_slv06_pnut_apr25.json").read_text(encoding="utf-8")
    )
    scr = json.loads(
        (FLOW / "F_probe_bj01_pnut_exit_screen_v2.json").read_text(encoding="utf-8")
    )

    tb = next(
        t
        for t in base
        if "AVAX" in str(t.get("inst"))
        and str(t.get("entry_bj", "")).startswith("2025-04-13")
    )
    tp = next(
        t
        for t in pnut
        if "AVAX" in str(t.get("inst"))
        and str(t.get("entry_bj", "")).startswith("2025-04-13")
    )
    h = next(
        x
        for x in scr["hits"]
        if x["lab"] == "apr25" and "AVAX" in x["inst"]
    )

    print("=== keep_trades base AVAX ===")
    for k in (
        "inst",
        "side",
        "entry_bj",
        "exit_bj",
        "reason",
        "entry_px",
        "exit_px",
        "px_ret",
        "pnl",
        "margin",
        "notional",
        "lever",
        "qty",
        "fee",
        "slip",
    ):
        if k in tb or True:
            print(f"  {k}: {tb.get(k)}")

    print("\n=== fullwin pnut AVAX ===")
    for k in (
        "inst",
        "side",
        "entry_bj",
        "exit_bj",
        "reason",
        "entry_px",
        "exit_px",
        "px_ret",
        "pnl",
        "margin",
        "notional",
        "lever",
        "qty",
        "fee",
        "slip",
    ):
        print(f"  {k}: {tp.get(k)}")

    print("\n=== paper screen hit ===")
    for k in (
        "fire_bj",
        "base_reason",
        "peak_pct",
        "mae_pct",
        "rc_pct",
        "block_pnl",
        "noblock_pnl",
        "delta",
        "tag",
    ):
        print(f"  {k}: {h.get(k)}")

    ep = float(tb.get("entry_px") or 0)
    px_ret_base = float(tb.get("px_ret") or 0)
    pnl_base = float(tb.get("pnl") or 0)
    margin = float(tb.get("margin") or 0)
    lever = float(tb.get("lever") or tb.get("lv") or 0)
    notional = float(tb.get("notional") or 0)
    if margin <= 0 and abs(px_ret_base) > 1e-12:
        margin = abs(pnl_base / px_ret_base)
        print(f"\ninferred margin from pnl/px_ret = {margin:.4f}")

    rc = float(h["rc_pct"]) / 100.0
    print("\n=== rebuild paper formulas ===")
    print(f"  screen block = margin * rc = {margin:.4f} * {rc:.6f} = {margin * rc:.4f}")
    print(f"  screen said block_pnl = {h['block_pnl']}")
    if lever > 0:
        print(
            f"  margin*lever*rc = {margin:.4f}*{lever}*{rc:.6f} = {margin * lever * rc:.4f}"
        )
    if notional > 0:
        print(f"  notional*rc = {notional:.4f}*{rc:.6f} = {notional * rc:.4f}")

    # pnut exit ret
    ep2 = float(tp.get("entry_px") or 0)
    xp2 = float(tp.get("exit_px") or 0)
    if ep2 > 0 and xp2 > 0:
        rc_bt = xp2 / ep2 - 1.0
        print(f"\n=== BT exit px ret ===")
        print(f"  entry_px={ep2} exit_px={xp2} rc={rc_bt*100:.4f}%")
        print(f"  recorded px_ret={tp.get('px_ret')} pnl={tp.get('pnl')}")
        m2 = float(tp.get("margin") or 0)
        n2 = float(tp.get("notional") or 0)
        lv2 = float(tp.get("lever") or tp.get("lv") or 0)
        print(f"  margin={m2} notional={n2} lever={lv2}")
        if m2:
            print(f"  margin*rc={m2*rc_bt:.4f}  margin*lever*rc={m2*lv2*rc_bt:.4f}")
        if n2:
            print(f"  notional*rc={n2*rc_bt:.4f}")

    # dump all keys for both trades to spot fee/slip fields
    print("\n=== base keys ===", sorted(tb.keys()))
    print("=== pnut keys ===", sorted(tp.keys()))


if __name__ == "__main__":
    main()
