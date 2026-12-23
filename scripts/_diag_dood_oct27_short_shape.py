# -*- coding: utf-8 -*-
"""Shape dig: DOOD short live SL 2026-10-27 H00 (seed for possible special exit)."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from okxuai.history import ensure_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
INST = "DOOD-USDT-SWAP"
# live fills ~0.001988–0.001990; use czd/wl mid
ENTRY = 0.001989
ENTRY_TS = datetime(2026, 10, 27, 0, 0, 0, tzinfo=BJ)
# earliest SL resolve ~00:15; later ~00:23
SL_TS_A = datetime(2026, 10, 27, 0, 15, 36, tzinfo=BJ)
SL_TS_B = datetime(2026, 10, 27, 0, 23, 6, tzinfo=BJ)
OUT = ROOT / "runs" / "bt_flows" / "F_diag_dood_oct27_short_shape.json"


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def main() -> int:
    t0 = _ms(ENTRY_TS - timedelta(hours=1))
    t1 = _ms(ENTRY_TS + timedelta(hours=2))
    rows = ensure_candles(
        INST, "1m", refresh_tip=True, limit=3000, min_bars=1, seed_months=0
    )
    bars = [r for r in rows if t0 <= int(r[0]) < t1]
    # OHLCV: ts,o,h,l,c,vol...
    path = []
    peak = 0.0  # short fav = down
    mae = 0.0  # short adv = up
    first = {
        "fav05": None,
        "fav1": None,
        "fav2": None,
        "fav3": None,
        "adv1": None,
        "adv2": None,
        "adv3": None,
        "adv5": None,
        "adv8": None,
        "adv10": None,
    }
    reclaim_after_adv3 = False
    soft_peak_after_adv = None

    for r in bars:
        ts = int(r[0])
        o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
        if ts + 60_000 <= _ms(ENTRY_TS):
            continue  # only after entry minute starts
        hold_min = (ts - _ms(ENTRY_TS)) / 60_000.0
        # short: fav from high-of-path low, adv from high
        # per-bar:
        bar_fav = (ENTRY - l) / ENTRY  # max fav this bar
        bar_adv = (h - ENTRY) / ENTRY
        bar_fav_c = (ENTRY - c) / ENTRY
        bar_adv_c = (c - ENTRY) / ENTRY
        peak = max(peak, bar_fav)
        mae = max(mae, bar_adv)

        def mark(key: str, thr: float, use_high: bool) -> None:
            if first[key] is not None:
                return
            hit = (bar_adv >= thr) if use_high else (bar_fav >= thr)
            if hit:
                first[key] = {
                    "hold_min": round(hold_min, 2),
                    "bj": datetime.fromtimestamp(ts / 1000, BJ).strftime("%H:%M"),
                    "o": o,
                    "h": h,
                    "l": l,
                    "c": c,
                    "fav": round(bar_fav, 4),
                    "adv": round(bar_adv, 4),
                    "rc": round(bar_adv_c if use_high else bar_fav_c, 4),
                }

        mark("fav05", 0.005, False)
        mark("fav1", 0.01, False)
        mark("fav2", 0.02, False)
        mark("fav3", 0.03, False)
        mark("adv1", 0.01, True)
        mark("adv2", 0.02, True)
        mark("adv3", 0.03, True)
        mark("adv5", 0.05, True)
        mark("adv8", 0.08, True)
        mark("adv10", 0.10, True)

        if first["adv3"] is not None and bar_adv_c < 0.02:
            reclaim_after_adv3 = True

        path.append(
            {
                "bj": datetime.fromtimestamp(ts / 1000, BJ).strftime("%H:%M"),
                "hold_min": round(hold_min, 2),
                "o": o,
                "h": h,
                "l": l,
                "c": c,
                "fav_wick": round(bar_fav, 4),
                "adv_wick": round(bar_adv, 4),
                "rc_close": round((-1) * (c - ENTRY) / ENTRY, 4),  # short pnl frac close
                "peak": round(peak, 4),
                "mae": round(mae, 4),
            }
        )

    # minutes until SL marks
    def hold_at(dt: datetime) -> float:
        return (dt - ENTRY_TS).total_seconds() / 60.0

    # summarize path in chunks
    early = [p for p in path if p["hold_min"] <= 30]
    print(f"DOOD short entry={ENTRY} @{ENTRY_TS.strftime('%Y-%m-%d %H:%M')} BJ")
    print(f"SL resolves ~{SL_TS_A.strftime('%H:%M')} / {SL_TS_B.strftime('%H:%M')}")
    print(f"bars_after_entry={len(path)} peak_fav={peak:.4%} mae_adv={mae:.4%}")
    print("--- first-touch ---")
    for k, v in first.items():
        print(f"  {k}: {v}")
    print(f"reclaim_close<2%_after_adv3_wick: {reclaim_after_adv3}")
    print("--- 1m path entry→+30m (compact) ---")
    for p in early:
        flag = ""
        if p["adv_wick"] >= 0.05:
            flag += " ADV5"
        if p["adv_wick"] >= 0.08:
            flag += " ADV8"
        if p["adv_wick"] >= 0.10:
            flag += " ADV10"
        if p["fav_wick"] >= 0.01:
            flag += " FAV1"
        print(
            f"  {p['bj']} m={p['hold_min']:.0f} o={p['o']:.6g} h={p['h']:.6g} "
            f"l={p['l']:.6g} c={p['c']:.6g} fav={p['fav_wick']*100:.2f}% "
            f"adv={p['adv_wick']*100:.2f}% rc={p['rc_close']*100:.2f}% "
            f"peak={p['peak']*100:.2f}% mae={p['mae']*100:.2f}%{flag}"
        )

    # existing special-exit families (short-relevant): bera is short shallow grind
    note = {
        "seed": {
            "inst": INST,
            "side": "short",
            "entry": ENTRY,
            "entry_bj": ENTRY_TS.strftime("%Y-%m-%d %H:%M:%S"),
            "sl_bj": [SL_TS_A.strftime("%H:%M:%S"), SL_TS_B.strftime("%H:%M:%S")],
            "live_accounts_sl": ["D_czd", "D_wl"],
            "hold_to_sl_min": [round(hold_at(SL_TS_A), 1), round(hold_at(SL_TS_B), 1)],
        },
        "path_stats": {
            "peak_fav": round(peak, 6),
            "mae_adv": round(mae, 6),
            "first": first,
            "reclaim_after_adv3": reclaim_after_adv3,
        },
        "shape_read": [],
        "vs_existing_knives": [],
        "path_30m": early,
    }

    # Shape narrative
    shapes = []
    if peak < 0.005 and mae >= 0.08:
        shapes.append("几乎无浮盈直冲止损（浅峰+深MAE）")
    if first["fav1"] is None and first["adv5"] is not None:
        shapes.append("从未摸到+1%有利，已先摸5%不利")
    if first["adv3"] and first["adv10"]:
        t3 = first["adv3"]["hold_min"]
        t10 = first["adv10"]["hold_min"]
        shapes.append(f"不利3%@{t3}m → 不利10%@{t10}m（间隔{t10-t3:.1f}m）")
    if first["fav05"] is None:
        shapes.append("连0.5%有利影线都没有")
    note["shape_read"] = shapes

    # Compare to existing short knives
    knives = []
    knives.append(
        {
            "name": "bera_exit",
            "fit": "partial?",
            "why": "bera=空浅卡死横磨（峰帽+soft窗+深不利）；本种子若无软磨、直冲SL则可能对不齐",
        }
    )
    knives.append(
        {
            "name": "aixbt_exit",
            "fit": "short-only window first-break 5%",
            "why": "空：窗内首次破5%；若本单首破5%后仍拖到10%可救；需看是否峰帽",
        }
    )
    knives.append(
        {
            "name": "shallow_mae / sm08L",
            "fit": "long_only on live",
            "why": "现网 shallow_mae 只多；本种子是空，不适用",
        }
    )
    note["vs_existing_knives"] = knives

    OUT.write_text(json.dumps(note, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nshape_read: {shapes}")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
