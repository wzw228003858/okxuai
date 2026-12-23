# -*- coding: utf-8 -*-
"""plat_exit v3 纸面筛：全窗 plat4 亏在腾仓连环，按形状收紧。

全窗诊断（F_diag_plat_fullwin_path_shape / cascade）：
- 腿纸面都「救到」，但 MORPHO/LPT/XPL/AVAX 早平后腾出仓位 → FARTCOIN/ZEC shallow 等连环
- 真断崖救到（MOVE/ADA）：mae360≈3.4–4.0%，plat→fire lag 仅 6–61m
- 亏月腿：mae360≈2.0–3.0%，lag 181–943m（慢磨再触 4%）

v3 在 plat4_m4r3 上加形状条件（非瞎网格）：
1) mae_at_360 ≥ thr（已挖深的平台，非太平）
2) 或 fire_lag ≤ thr（平台后很快断崖）
3) 组合

不拦 = dood keep_trades。拦带杠杆。未接线/未全窗。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402
from okxuai.history import ensure_candles, load_stored_candles  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_dood"
OUT = FLOW / "F_probe_bj01_plat_exit_screen_v3.json"
LABS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25",
    "jul25", "aug25", "sep25", "oct25", "nov25", "dec25",
    "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
BJ = timezone(timedelta(hours=8))
HOUR, MIN = 3_600_000, 60_000
LEVER = 5.0

SEED_INST = "CAP-USDT-SWAP"
SEED_ENTRY = 0.09976
SEED_ENTRY_TS = int(datetime(2026, 10, 27, 1, 0, 0, tzinfo=BJ).timestamp() * 1000)
SEED_EXIT_TS = int(datetime(2026, 10, 27, 8, 27, 6, tzinfo=BJ).timestamp() * 1000)

# base plat4: peak[1,2) by≤60, plat hold360 mae<4%, fire mae≥4% rc≤−3%
# extras: mae360_min (None=off), fire_lag_max (None=off)
VARIANTS = {
    "plat4_ref": (None, None),  # fullwin knife, for contrast
    "m360_30": (0.030, None),
    "m360_32": (0.032, None),
    "m360_34": (0.034, None),
    "m360_35": (0.035, None),
    "lag90": (None, 90),
    "lag120": (None, 120),
    "lag180": (None, 180),
    "m32_lag180": (0.032, 180),
    "m34_lag120": (0.034, 120),
    "m30_lag180": (0.030, 180),
}


def ts_ms(tr, k):
    v = float(tr[k])
    return int(v * 1000) if v < 1e12 else int(v)


def block_pnl(tr, fire_rc):
    base_pnl = float(tr.get("pnl") or 0)
    base_px = float(tr.get("px_ret") or 0)
    if abs(base_px) > 1e-12:
        return (base_pnl / base_px) * float(fire_rc)
    return float(tr.get("margin") or 0) * LEVER * float(fire_rc)


def load_bars(ib, inst, t0, t1):
    out = []
    for href in range((t0 // HOUR) * HOUR, (t1 // HOUR) * HOUR + HOUR, HOUR):
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in chunk:
            try:
                out.append((int(float(r[0])), *map(float, r[1:5])))
            except Exception:
                pass
    out.sort()
    return out


def seed_bars():
    ensure_candles(SEED_INST, "1m", refresh_tip=True, limit=5000, min_bars=1, seed_months=0)
    start, end = SEED_ENTRY_TS - 10 * MIN, SEED_EXIT_TS + 10 * MIN
    merged = load_stored_candles(SEED_INST, "1m") or []
    bars = [
        (int(float(r[0])), *map(float, r[1:5]))
        for r in merged
        if start <= int(float(r[0])) <= end
    ]
    bars.sort()
    return bars


def fire_one(bars, entry, ets, xts, mae360_min, lag_max):
    """plat4 + optional mae360 floor + optional max lag after first plat."""
    peak = mae = 0.0
    peak_m = None
    plat_h = None
    mae360 = None
    t0m = (ets // MIN) * MIN
    for t, _o, h, l, c in bars:
        if t + 59_999 < ets:
            continue
        if t > xts:
            break
        if h <= 0 or l <= 0 or c <= 0 or entry <= 0:
            continue
        fav = (h - entry) / entry
        adv = (entry - l) / entry
        rc = (c - entry) / entry
        hold = (t - t0m) // MIN + 1
        if fav > peak:
            peak = fav
            peak_m = hold
        if adv > mae:
            mae = adv
        if peak >= 0.02 - 1e-15:
            return None
        if hold == 360:
            mae360 = mae
        # plat4: hold≥360 and mae still <4%
        if hold >= 360 and mae < 0.04 - 1e-15 and plat_h is None:
            plat_h = hold
        if peak < 0.01 - 1e-15:
            continue
        if peak_m is None or peak_m > 60:
            continue
        if plat_h is None or hold < 360:
            continue
        if mae360_min is not None:
            if mae360 is None or mae360 < mae360_min - 1e-15:
                continue
        if lag_max is not None and (hold - plat_h) > lag_max:
            continue
        if mae >= 0.04 - 1e-15 and rc <= -0.03 + 1e-15:
            return {
                "hold": hold,
                "rc": rc,
                "mae": mae,
                "peak": peak,
                "ts": t,
                "mae360": mae360,
                "plat_h": plat_h,
                "lag": hold - plat_h,
            }
    return None


def main() -> None:
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    sbars = seed_bars()
    seed_hits = {
        name: fire_one(sbars, SEED_ENTRY, SEED_ENTRY_TS, SEED_EXIT_TS, m360, lag) is not None
        for name, (m360, lag) in VARIANTS.items()
    }
    print("seed:", seed_hits, flush=True)

    trades = []
    for lab in LABS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.is_file():
            continue
        for tr in json.loads(p.read_text(encoding="utf-8")):
            if str(tr.get("side")) != "long":
                continue
            trades.append((lab, tr))
    print(f"long trades={len(trades)} variants={len(VARIANTS)}", flush=True)

    bar_cache: dict = {}
    results = {name: [] for name in VARIANTS}

    for i, (lab, tr) in enumerate(trades):
        inst = str(tr.get("inst") or "")
        entry = float(tr.get("entry_px") or 0)
        if not inst or entry <= 0:
            continue
        ets, xts = ts_ms(tr, "entry_ts"), ts_ms(tr, "exit_ts")
        key = (inst, ets, xts)
        if key not in bar_cache:
            bar_cache[key] = load_bars(ib, inst, ets, xts)
        bars = bar_cache[key]
        for name, (m360, lag) in VARIANTS.items():
            fire = fire_one(bars, entry, ets, xts, m360, lag)
            if not fire or int(fire["ts"]) >= xts - 30_000:
                continue
            block = block_pnl(tr, float(fire["rc"]))
            noblock = float(tr.get("pnl") or 0)
            delta = block - noblock
            tag = "saved" if delta > 1e-6 else ("miskill" if delta < -1e-6 else "tie")
            results[name].append(
                {
                    "lab": lab,
                    "inst": inst.split("-")[0],
                    "delta": round(delta, 2),
                    "tag": tag,
                    "base_reason": tr.get("reason"),
                    "base_pnl": round(noblock, 2),
                    "block_pnl": round(block, 2),
                    "hold": fire["hold"],
                    "lag": fire["lag"],
                    "mae360_pct": None
                    if fire["mae360"] is None
                    else round(fire["mae360"] * 100, 3),
                    "rc_pct": round(fire["rc"] * 100, 3),
                    "mae_pct": round(fire["mae"] * 100, 3),
                }
            )
        if (i + 1) % 200 == 0:
            print(f"  scanned {i + 1}/{len(trades)}", flush=True)

    summary = {}
    for name, hits in results.items():
        n = len(hits)
        n_mis = sum(1 for h in hits if h["tag"] == "miskill")
        n_saved = sum(1 for h in hits if h["tag"] == "saved")
        rate = (n_mis / n) if n else 1.0
        sd = round(sum(h["delta"] for h in hits), 2)
        seed_ok = bool(seed_hits[name])
        gate = n >= 5 and rate <= 0.20 + 1e-12 and seed_ok
        # cascade-prone known legs
        cascade = {"MORPHO", "LPT", "AVAX", "XPL"}
        n_casc = sum(1 for h in hits if h["inst"] in cascade)
        n_move = sum(1 for h in hits if h["inst"] == "MOVE")
        summary[name] = {
            "n_fire": n,
            "n_saved": n_saved,
            "n_miskill": n_mis,
            "miskill_rate": round(rate, 4),
            "sum_delta": sd,
            "seed_hit": seed_ok,
            "gate_pass": gate,
            "n_cascade_known": n_casc,
            "hit_MOVE": n_move > 0,
            "hits": hits,
            "cfg": {"mae360_min": VARIANTS[name][0], "fire_lag_max": VARIANTS[name][1]},
        }
        print(
            f"{name:12} n={n:2} mis={n_mis} rate={rate:.0%} "
            f"sumΔ={sd:+7.1f} seed={seed_ok} gate={gate} "
            f"casc={n_casc} MOVE={n_move > 0}",
            flush=True,
        )

    ranked = sorted(
        summary.items(),
        key=lambda kv: (
            not kv[1]["gate_pass"],
            kv[1]["n_cascade_known"],  # fewer cascade legs better
            -kv[1]["sum_delta"],
            kv[1]["n_miskill"],
        ),
    )
    best = ranked[0][0] if ranked else None
    out = {
        "note": (
            "2026-10-31 plat_exit v3：全窗 plat4 Δ−66 后按形状收紧。"
            "亏月=腾仓连环；救到=mae360高+快断崖。未接线/未全窗。"
        ),
        "vs_fullwin": "plat4_m4r3 sumΔ=-66.2 n_plat=10",
        "vs_paper_plat4": "+187.5 / mis0（腿账好看，全窗路径负）",
        "best_gate": best,
        "best_sum_delta": summary[best]["sum_delta"] if best else None,
        "variants": summary,
        "rank": [
            {
                "name": n,
                "gate_pass": s["gate_pass"],
                "sum_delta": s["sum_delta"],
                "n_fire": s["n_fire"],
                "n_miskill": s["n_miskill"],
                "n_cascade_known": s["n_cascade_known"],
                "hit_MOVE": s["hit_MOVE"],
                "seed_hit": s["seed_hit"],
            }
            for n, s in ranked
        ],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"OUT {OUT} best={best}", flush=True)


if __name__ == "__main__":
    main()
