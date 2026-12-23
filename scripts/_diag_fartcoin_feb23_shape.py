# -*- coding: utf-8 -*-
"""FARTCOIN 2025-02-23 long SL：先看形状（特殊出场第 1 步）。"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_fartcoin_feb23_shape.json"
BJ = timezone(timedelta(hours=8))
INST = "FARTCOIN-USDT-SWAP"
TR = next(
    t
    for t in json.loads(
        (FLOW / "F_trades_A_bj01_sm_slv06_pnut_feb25.json").read_text(encoding="utf-8")
    )
    if "FARTCOIN" in str(t.get("inst"))
    and str(t.get("entry_bj", "")).startswith("2025-02-23")
)
ENTRY_TS = int(float(TR["entry_ts"]) * (1000 if float(TR["entry_ts"]) < 1e12 else 1))
EXIT_TS = int(float(TR["exit_ts"]) * (1000 if float(TR["exit_ts"]) < 1e12 else 1))
ENTRY_PX = float(TR["entry_px"])
HOUR_MS = 3_600_000
MIN_MS = 60_000


def _bars_1m(ib: IntraBarResolver, t0: int, t1: int) -> list[list]:
    out: list[list] = []
    h0 = (t0 // HOUR_MS) * HOUR_MS
    h1 = (t1 // HOUR_MS) * HOUR_MS
    for href in range(h0, h1 + HOUR_MS, HOUR_MS):
        try:
            chunk = ib._hour_rows(INST, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in chunk:
            try:
                t = int(float(r[0]))
            except Exception:
                continue
            if t0 <= t <= t1:
                out.append(r)
    out.sort(key=lambda r: int(float(r[0])))
    return out


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, BJ).strftime("%Y-%m-%d %H:%M")


def main() -> None:
    ib = IntraBarResolver(offline=False)
    bars = _bars_1m(ib, ENTRY_TS, EXIT_TS + MIN_MS)
    print("bars", len(bars), "entry", _bj(ENTRY_TS), "exit", _bj(EXIT_TS), flush=True)

    peak = mae = 0.0
    peak_ts = mae_ts = ENTRY_TS
    first: dict[str, dict] = {}
    milestones = [
        ("peak_0.5%", "peak", 0.005),
        ("peak_1%", "peak", 0.01),
        ("peak_2%", "peak", 0.02),
        ("peak_3%", "peak", 0.03),
        ("mae_1%", "mae", 0.01),
        ("mae_2%", "mae", 0.02),
        ("mae_3%", "mae", 0.03),
        ("mae_5%", "mae", 0.05),
        ("mae_8%", "mae", 0.08),
        ("rc_-1%", "rc", -0.01),
        ("rc_-2%", "rc", -0.02),
        ("rc_-3%", "rc", -0.03),
        ("rc_-5%", "rc", -0.05),
        ("rc_-8%", "rc", -0.08),
    ]
    soft1_m = None
    reclaim_entry = False
    ease_after_mae2 = False  # close > -1% after mae2
    mae2_seen = False
    path_snap: list[dict] = []
    sm08_would = None
    aave_like = None  # soft>=8m, hold>=4h, rc<=-5%, peak<3%

    for r in bars:
        t = int(float(r[0]))
        if t < ENTRY_TS:
            continue
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        if h <= 0 or l <= 0 or c <= 0:
            continue
        fav = (h - ENTRY_PX) / ENTRY_PX
        adv = (ENTRY_PX - l) / ENTRY_PX
        rc = (c - ENTRY_PX) / ENTRY_PX
        hold_m = (t - ENTRY_TS) // MIN_MS + 1
        if fav > peak + 1e-15:
            peak = fav
            peak_ts = t
        if adv > mae + 1e-15:
            mae = adv
            mae_ts = t
        if soft1_m is None and peak >= 0.01 - 1e-15:
            soft1_m = hold_m
        if rc >= -1e-15:
            reclaim_entry = True
        if not mae2_seen and mae >= 0.02 - 1e-15:
            mae2_seen = True
        if mae2_seen and rc > -0.01 + 1e-15:
            ease_after_mae2 = True
        for name, kind, thr in milestones:
            if name in first:
                continue
            hit = False
            if kind == "peak" and peak >= thr - 1e-15:
                hit = True
            elif kind == "mae" and mae >= thr - 1e-15:
                hit = True
            elif kind == "rc" and rc <= thr + 1e-15:
                hit = True
            if hit:
                first[name] = {
                    "t": t,
                    "bj": _bj(t),
                    "hold_min": round((t - ENTRY_TS) / MIN_MS, 1),
                    "peak": round(peak, 4),
                    "mae": round(mae, 4),
                    "rc": round(rc, 4),
                    "c": c,
                }
        if (
            sm08_would is None
            and peak < 0.01 - 1e-15
            and mae >= 0.08 - 1e-15
            and rc < 0
        ):
            sm08_would = {"bj": _bj(t), "hold_min": hold_m, "mae": round(mae, 4)}
        if (
            aave_like is None
            and soft1_m is not None
            and soft1_m >= 8
            and hold_m >= 240
            and peak < 0.03 - 1e-15
            and rc <= -0.05 + 1e-15
        ):
            aave_like = {"bj": _bj(t), "hold_min": hold_m, "rc": round(rc, 4)}
        # snap every 15m + last
        if hold_m % 15 == 0 or t + MIN_MS > EXIT_TS:
            path_snap.append(
                {
                    "bj": _bj(t),
                    "hold_m": hold_m,
                    "peak": round(peak * 100, 3),
                    "mae": round(mae * 100, 3),
                    "rc": round(rc * 100, 3),
                }
            )

    payload = {
        "seed": {
            "inst": INST,
            "side": "long",
            "entry_bj": TR.get("entry_bj"),
            "exit_bj": TR.get("exit_bj"),
            "entry_px": ENTRY_PX,
            "exit_px": TR.get("exit_px"),
            "reason": TR.get("reason"),
            "pnl": TR.get("pnl"),
            "hold_h": TR.get("hold_h"),
            "px_ret": TR.get("px_ret"),
        },
        "n_bars": len(bars),
        "peak": round(peak, 4),
        "peak_bj": _bj(peak_ts),
        "peak_hold_min": round((peak_ts - ENTRY_TS) / MIN_MS, 1),
        "mae": round(mae, 4),
        "mae_bj": _bj(mae_ts),
        "mae_hold_min": round((mae_ts - ENTRY_TS) / MIN_MS, 1),
        "soft1_hold_m": soft1_m,
        "reclaim_entry": reclaim_entry,
        "ease_after_mae2": ease_after_mae2,
        "sm08_would": sm08_would,
        "aave_like_fire": aave_like,
        "first_touch": first,
        "path_snap_15m": path_snap,
        "why_existing_miss": {
            "sm08L": "needs peak<1% and mae>=8%; check sm08_would / peak",
            "aave": "needs soft first>=8m and hold>=4h rc<=-5%; hold only ~4h at SL",
            "pnut": "needs mae5 first hold>=600 (~10h); this leg SL at ~4h",
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: payload[k] for k in (
        "peak", "peak_bj", "peak_hold_min", "mae", "mae_bj", "mae_hold_min",
        "soft1_hold_m", "reclaim_entry", "ease_after_mae2", "sm08_would", "aave_like_fire",
    )}, ensure_ascii=False, indent=2), flush=True)
    print("first_touch:", flush=True)
    for k, v in first.items():
        print(f"  {k}: {v['bj']} hold={v['hold_min']}m peak={v['peak']} mae={v['mae']} rc={v['rc']}", flush=True)
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
