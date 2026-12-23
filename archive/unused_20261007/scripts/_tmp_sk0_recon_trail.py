# -*- coding: utf-8 -*-
"""Reconstruct 1m trail walk for sk0 mega winners with hold_h=0."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]
from okxuai.history import load_stored_candles

BJ = timezone(timedelta(hours=8))
ARM, GAP = 0.03, 0.005
# day-green may use 0.05/0.01 — check both


def walk(inst, entry_ts, entry_px, side="long", arm=ARM, gap=GAP, hours=6):
    rows = load_stored_candles(inst, "1m")
    bars = []
    for r in rows:
        ts = int(r[0])
        if entry_ts <= ts < entry_ts + hours * 3600_000:
            bars.append((ts, float(r[1]), float(r[2]), float(r[3]), float(r[4])))
    bars.sort()
    peak = entry_px
    armed = False
    floor = None
    for ts, o, h, l, c in bars:
        if side == "long":
            if h > peak:
                peak = h
            if peak / entry_px - 1 >= arm:
                armed = True
                floor = peak * (1 - gap)
            if armed and floor is not None and l <= floor:
                fill = min(o, floor) if o <= floor else floor
                return {
                    "hit_ts": ts,
                    "hit_bj": datetime.fromtimestamp(ts / 1000, BJ).strftime("%m-%d %H:%M"),
                    "fill": fill,
                    "ret": fill / entry_px - 1,
                    "peak": peak,
                    "peak_ret": peak / entry_px - 1,
                }
        else:
            if l < peak:
                peak = l
            if entry_px / peak - 1 >= arm:  # short fav
                # short peak_ret = (entry-low)/entry
                pass
            fav = (entry_px - l) / entry_px
            # simplify short: track min low as peak price
            low_peak = peak if peak < entry_px else l
    return None


def main():
    for lab in ("apr26", "may26"):
        trades = json.loads(
            Path(rf"D:/okxuai/runs/bt_flows/F_trades_A_bj01_rva_sk0_{lab}.json").read_text(
                encoding="utf-8"
            )
        )
        zeros = [t for t in trades if float(t.get("hold_h") or 0) < 0.05 and t["pnl"] > 500]
        print(f"\n=== {lab} hold≈0 & pnl>500 : n={len(zeros)} ===")
        for t in sorted(zeros, key=lambda x: -x["pnl"])[:12]:
            for arm, gap, tag in ((0.03, 0.005, "a3g05"), (0.05, 0.01, "a5g10")):
                hit = walk(t["inst"], int(t["entry_ts"]), float(t["entry_px"]), t["side"], arm, gap)
                if hit:
                    break
            booked = float(t["exit_px"])
            print(
                f"  {t['day']} {t['inst']:20} pnl={t['pnl']:+8.1f} booked_exit={booked} "
                f"booked_ts={t['exit_bj'][5:16]} hold={t['hold_h']}"
            )
            if hit:
                dpx = abs(hit["fill"] - booked) / booked
                print(
                    f"    recon {tag} hit@{hit['hit_bj']} fill={hit['fill']:.6g} "
                    f"ret={hit['ret']:+.2%} peak={hit['peak_ret']:+.2%} "
                    f"vs_booked_px_err={dpx:.2%}"
                )
            else:
                print("    recon: no trail hit in 6h")


if __name__ == "__main__":
    main()
