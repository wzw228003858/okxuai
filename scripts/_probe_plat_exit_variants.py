# -*- coding: utf-8 -*-
"""plat_exit 邻域变体：在 v2 栈上比抬升，禁瞎网格。

形状依据：
- 种子 CAP 断崖 mae≈4.1%/rc≈−4% @438；v2=mae4+rc3
- 遗漏大亏多为 mae360≥3%（无平台），非 CAP 同形；试松平台要单列
- 路径：更早开火可能再抬；过松易误杀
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
OUT = FLOW / "F_probe_bj01_plat_exit_variants.json"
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

# name -> (peak_lo, peak_cap, peak_by, plat_hold, plat_mae_cap, fire_mae, fire_rc)
VARIANTS = {
    "v2_m4r3": (0.01, 0.02, 60, 360, 0.03, 0.04, -0.03),
    "m35r3": (0.01, 0.02, 60, 360, 0.03, 0.035, -0.03),
    "m3r3": (0.01, 0.02, 60, 360, 0.03, 0.03, -0.03),
    "m4r25": (0.01, 0.02, 60, 360, 0.03, 0.04, -0.025),
    "m45r3": (0.01, 0.02, 60, 360, 0.03, 0.045, -0.03),
    "plat35_m4r3": (0.01, 0.02, 60, 360, 0.035, 0.04, -0.03),
    "plat4_m4r3": (0.01, 0.02, 60, 360, 0.04, 0.04, -0.03),
    "plat300_m4r3": (0.01, 0.02, 60, 300, 0.03, 0.04, -0.03),
    "peak90_m4r3": (0.01, 0.02, 90, 360, 0.03, 0.04, -0.03),
    "pcap25_m4r3": (0.01, 0.025, 60, 360, 0.03, 0.04, -0.03),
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


def fire_one(bars, entry, ets, xts, cfg):
    peak_lo, peak_cap, peak_by, plat_hold, plat_mae, fire_mae, fire_rc = cfg
    peak = mae = 0.0
    peak_m = None
    plat_ok = False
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
        if peak >= peak_cap - 1e-15:
            return None
        if hold >= plat_hold and mae < plat_mae - 1e-15:
            plat_ok = True
        if peak < peak_lo - 1e-15:
            continue
        if peak_m is None or peak_m > peak_by:
            continue
        if not plat_ok or hold < plat_hold:
            continue
        if mae >= fire_mae - 1e-15 and rc <= fire_rc + 1e-15:
            return {"hold": hold, "rc": rc, "mae": mae, "peak": peak, "ts": t}
    return None


def main():
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    sbars = seed_bars()
    seed_hits = {
        name: fire_one(sbars, SEED_ENTRY, SEED_ENTRY_TS, SEED_EXIT_TS, cfg) is not None
        for name, cfg in VARIANTS.items()
    }
    print("seed:", {k: v for k, v in seed_hits.items()}, flush=True)

    # collect long trades once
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

    # cache bars by (inst,entry_ts,exit_ts)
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
        for name, cfg in VARIANTS.items():
            fire = fire_one(bars, entry, ets, xts, cfg)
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
                    "rc_pct": round(fire["rc"] * 100, 3),
                    "mae_pct": round(fire["mae"] * 100, 3),
                }
            )
        if (i + 1) % 200 == 0:
            print(f"  scanned {i+1}/{len(trades)}", flush=True)

    summary = {}
    for name, hits in results.items():
        n = len(hits)
        n_mis = sum(1 for h in hits if h["tag"] == "miskill")
        n_saved = sum(1 for h in hits if h["tag"] == "saved")
        rate = (n_mis / n) if n else 1.0
        sd = round(sum(h["delta"] for h in hits), 2)
        seed_ok = bool(seed_hits[name])
        gate = n >= 5 and rate <= 0.20 + 1e-12 and seed_ok
        summary[name] = {
            "n_fire": n,
            "n_saved": n_saved,
            "n_miskill": n_mis,
            "miskill_rate": round(rate, 4),
            "sum_delta": sd,
            "seed_hit": seed_ok,
            "gate_pass": gate,
            "hits": hits,
        }
        print(
            f"{name:14} n={n:2} mis={n_mis} rate={rate:.0%} "
            f"sumΔ={sd:+7.1f} seed={seed_ok} gate={gate}",
            flush=True,
        )

    ranked = sorted(
        summary.items(),
        key=lambda kv: (
            not kv[1]["gate_pass"],
            -kv[1]["sum_delta"],
            kv[1]["n_miskill"],
        ),
    )
    best = ranked[0][0] if ranked else None
    out = {
        "note": "plat_exit neighborhood vs v2; shape-guided not thr grid",
        "baseline": "v2_m4r3 expected ~+91.4",
        "best_gate": best,
        "best_sum_delta": summary[best]["sum_delta"] if best else None,
        "variants": summary,
        "rank": [
            {
                "name": n,
                "sum_delta": s["sum_delta"],
                "n_fire": s["n_fire"],
                "n_miskill": s["n_miskill"],
                "gate_pass": s["gate_pass"],
                "seed_hit": s["seed_hit"],
            }
            for n, s in ranked
        ],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("best_gate", best, "sumΔ", out["best_sum_delta"], "wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
