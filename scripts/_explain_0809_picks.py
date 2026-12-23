#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Explain why BT Aug9 picks differ from live H/ALLO/ESP."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

BJ = timezone(timedelta(hours=8))
DAY = "2026-08-09"
WATCH = {"H-USDT-SWAP", "ALLO-USDT-SWAP", "ESP-USDT-SWAP"}


def main() -> int:
    panel = d.load_panel()
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        snap = None
        for s in snaps:
            dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
            if dt.strftime("%Y-%m-%d") == DAY:
                snap = s
                break
        print(f"\n======== H{h:02d} snap {'FOUND' if snap else 'MISSING'} ========")
        if not snap:
            continue
        items = sorted(snap.rets.items(), key=lambda x: x[1])
        vals = list(snap.rets.values())
        disp = max(vals) - min(vals)
        btc = snap.rets.get("BTC-USDT-SWAP")
        print(f"n_univ={len(items)} disp={disp*100:.2f}% btc={None if btc is None else round(btc*100,2)}%")
        print("raw worst Top8:")
        for i, (inst, rr) in enumerate(items[:8], 1):
            vol = snap.vols.get(inst, 0)
            ok = la.pass_leg(inst, rr, vol, disp, btc, la.GATES)
            mark = " <<" if inst in WATCH else ""
            print(
                f"  {i}. {inst:18s} ret={rr*100:+.2f}% vol={vol/1e6:.1f}M "
                f"gate={'PASS' if ok else 'FAIL'}{mark}"
            )
        print("watch detail:")
        for inst in ("H-USDT-SWAP", "ALLO-USDT-SWAP", "ESP-USDT-SWAP"):
            rr = snap.rets.get(inst)
            vol = snap.vols.get(inst, 0)
            if rr is None:
                print(f"  {inst}: NOT IN BOARD")
                continue
            ar = abs(rr)
            reasons = []
            if disp < la.GATES["min_disp"]:
                reasons.append(f"disp<{la.GATES['min_disp']}")
            if ar < la.GATES["min_abs_ret"]:
                reasons.append(f"|ret|<{la.GATES['min_abs_ret']}")
            if ar >= la.GATES["max_abs_ret"]:
                reasons.append(f"|ret|>={la.GATES['max_abs_ret']}")
            if vol < la.GATES["min_vol"]:
                reasons.append(f"vol<{la.GATES['min_vol']}")
            # top3?
            top3 = {i for i, _ in items[:3]}
            in_top3 = inst in top3
            print(
                f"  {inst}: ret={rr*100:+.2f}% vol={vol/1e6:.1f}M in_raw_top3={in_top3} "
                f"gate={'PASS' if not reasons else 'FAIL:'+','.join(reasons)}"
            )
            if inst in snap.px:
                o, hi, lo, c = snap.px[inst], snap.hi[inst], snap.lo[inst], snap.exit_px[inst]
                ret, reason = d.apply_sl_ret(o, hi, lo, c, "sell", 0.10)
                print(
                    f"    path o={o:.6g} h={hi:.6g} l={lo:.6g} c={c:.6g} -> {reason} ret={ret*100:+.2f}%"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
