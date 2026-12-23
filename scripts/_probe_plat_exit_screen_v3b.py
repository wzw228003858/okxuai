# -*- coding: utf-8 -*-
"""plat_exit v3b 纸面筛：砍腾仓连环，保 CAP/MOVE 快断崖。

全窗形状（对照 F_diag + cliff span）：
- 连环亏月 MORPHO/LPT：mae≥3% 后从未收复到 −2% 以上，却拖到 hold>450 才触 4%
- CAP/MOVE：同样无收复，但 fire≤450（快断崖）
- AVAX/XPL：有收复、开火极晚（>1000m）→ 限 fire_hold_max
- 纸面救到且全窗月正：MOVE/OP/UNI/ZEC/ADA（XRP 太晚砍掉）

规则 = plat4 + fire_hold≤Hmax + (曾收复 OR fire_hold≤Hfast)
未接线/未全窗。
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
OUT = FLOW / "F_probe_bj01_plat_exit_screen_v3b.json"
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

# name -> (fire_hold_max, fast_hold_if_no_reclaim)
# None fire_hold_max = no cap
VARIANTS = {
    "plat4_ref": (None, None),  # no extra
    "h1000_f450": (1000, 450),
    "h1100_f450": (1100, 450),
    "h900_f450": (900, 450),
    "h1000_f480": (1000, 480),
    "h1000_f420": (1000, 420),
    "h1200_f450": (1200, 450),
    "only_f450": (450, 450),  # only fast branch
}

CASCADE = {"MORPHO", "LPT", "AVAX", "XPL"}
GOOD_FW = {"MOVE", "OP", "UNI", "ZEC", "ADA", "XRP"}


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


def fire_one(bars, entry, ets, xts, hmax, hfast):
    peak = mae = 0.0
    peak_m = None
    plat_ok = False
    saw3 = False
    reclaim3 = False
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
        if hold >= 360 and mae < 0.04 - 1e-15:
            plat_ok = True
        if mae >= 0.03 - 1e-15:
            saw3 = True
        if saw3 and rc > -0.02 + 1e-15:
            reclaim3 = True
        if peak < 0.01 - 1e-15:
            continue
        if peak_m is None or peak_m > 60:
            continue
        if not plat_ok or hold < 360:
            continue
        if hmax is not None and hold > hmax:
            continue
        if mae < 0.04 - 1e-15 or rc > -0.03 + 1e-15:
            continue
        # v3b gate: reclaim after mae3, OR fast fire
        if hfast is not None:
            if (not reclaim3) and hold > hfast:
                continue
        return {
            "hold": hold,
            "rc": rc,
            "mae": mae,
            "peak": peak,
            "ts": t,
            "reclaim3": reclaim3,
        }
    return None


def main() -> None:
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    sbars = seed_bars()
    seed_hits = {
        name: fire_one(sbars, SEED_ENTRY, SEED_ENTRY_TS, SEED_EXIT_TS, hm, hf) is not None
        for name, (hm, hf) in VARIANTS.items()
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
        for name, (hm, hf) in VARIANTS.items():
            fire = fire_one(bars, entry, ets, xts, hm, hf)
            if not fire or int(fire["ts"]) >= xts - 30_000:
                continue
            block = block_pnl(tr, float(fire["rc"]))
            noblock = float(tr.get("pnl") or 0)
            delta = block - noblock
            tag = "saved" if delta > 1e-6 else ("miskill" if delta < -1e-6 else "tie")
            sym = inst.split("-")[0]
            results[name].append(
                {
                    "lab": lab,
                    "inst": sym,
                    "delta": round(delta, 2),
                    "tag": tag,
                    "base_reason": tr.get("reason"),
                    "base_pnl": round(noblock, 2),
                    "block_pnl": round(block, 2),
                    "hold": fire["hold"],
                    "reclaim3": fire["reclaim3"],
                    "rc_pct": round(fire["rc"] * 100, 3),
                    "mae_pct": round(fire["mae"] * 100, 3),
                    "cascade_known": sym in CASCADE,
                    "good_fw_known": sym in GOOD_FW,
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
        n_casc = sum(1 for h in hits if h["cascade_known"])
        n_good = sum(1 for h in hits if h["good_fw_known"])
        summary[name] = {
            "n_fire": n,
            "n_saved": n_saved,
            "n_miskill": n_mis,
            "miskill_rate": round(rate, 4),
            "sum_delta": sd,
            "seed_hit": seed_ok,
            "gate_pass": gate,
            "n_cascade_known": n_casc,
            "n_good_fw_known": n_good,
            "hit_MOVE": any(h["inst"] == "MOVE" for h in hits),
            "hits": hits,
            "cfg": {
                "fire_hold_max": VARIANTS[name][0],
                "fast_if_no_reclaim": VARIANTS[name][1],
            },
        }
        print(
            f"{name:12} n={n:2} mis={n_mis} rate={rate:.0%} "
            f"sumΔ={sd:+7.1f} seed={seed_ok} gate={gate} "
            f"casc={n_casc} good={n_good} MOVE={summary[name]['hit_MOVE']}",
            flush=True,
        )

    ranked = sorted(
        summary.items(),
        key=lambda kv: (
            not kv[1]["gate_pass"],
            kv[1]["n_cascade_known"],
            -kv[1]["n_good_fw_known"],
            -kv[1]["sum_delta"],
        ),
    )
    best = ranked[0][0] if ranked else None
    out = {
        "note": (
            "2026-10-31 plat_exit v3b：plat4 + hold帽 + "
            "无收复则必须快开火。砍 MORPHO/LPT/AVAX/XPL 连环型。"
        ),
        "vs_fullwin_plat4": "sumΔ=-66.2",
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
                "n_good_fw_known": s["n_good_fw_known"],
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
