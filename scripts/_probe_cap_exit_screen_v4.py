# -*- coding: utf-8 -*-
"""cap_exit v4 纸面筛：峰后曾绿（非纯阴磨）。

v3 晚峰 peak_m≥15 → n_fire=1 未过门（只 BIO+种子）。
omit2：救到/种子峰后 max_rc≥1.2% 且 times_green≥6；
误杀 ENSO/LIGHT 峰后几乎不绿（max_rc 0.02%/0.56%），事后才 trail reclaim（前视）。
当时可知差 = 峰后收盘曾回到 ≥+1%。

v4 = 软峰瀑布 + 峰后曾绿：
  long；峰∈[2%,3)；峰后 max close-rc ≥1%；hold∈[35,60)；mae≥5% 且 rc≤−5%。
hold 回到 v1 同会话窗（形状仍是开仓后约 1h 内瀑布，非 thr 网格）。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402
from okxuai.history import (  # noqa: E402
    fetch_history_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_cap_exit_screen_v4.json"
TAG = "A_bj01_sm_slv06_fart"
LABS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
HOUR_MS, MIN_MS = 3_600_000, 60_000
LEVER = float(getattr(ovn, "LEVER", 5.0) or 5.0)

PEAK_MIN, PEAK_CAP = 0.02, 0.03
AFTER_PEAK_RC_MIN = 0.01  # 峰后收盘曾 ≥ +1%
HOLD_LO, HOLD_HI = 35, 60
FIRE_MAE, FIRE_RC = 0.05, -0.05

SEED_INST = "CAP-USDT-SWAP"
SEED_ENTRY = 0.1077053684210531
SEED_ENTRY_TS = 1792944000214
SEED_EXIT_TS = 1792946884027


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, BJ).strftime("%Y-%m-%d %H:%M:%S")


def _ts_ms(tr: dict, key: str) -> int:
    v = float(tr[key])
    return int(v * 1000) if v < 1e12 else int(v)


def _block_pnl(tr: dict, fire_rc: float) -> float:
    base_pnl = float(tr.get("pnl") or 0)
    base_px = float(tr.get("px_ret") or 0)
    if abs(base_px) > 1e-12:
        return (base_pnl / base_px) * float(fire_rc)
    return float(tr.get("margin") or 0) * LEVER * float(fire_rc)


def _scan_bars(bars, entry_px, entry_ts, exit_ts):
    peak = mae = 0.0
    peak_m = None
    max_rc_after_peak = None
    t0m = (entry_ts // MIN_MS) * MIN_MS
    for t, _o, h, l, c in bars:
        if t + 59_999 < entry_ts:
            continue
        if t > exit_ts:
            break
        if h <= 0 or l <= 0 or c <= 0 or entry_px <= 0:
            continue
        fav = (h - entry_px) / entry_px
        adv = (entry_px - l) / entry_px
        rc = (c - entry_px) / entry_px
        hold_m = (t - t0m) // MIN_MS + 1
        if fav > peak + 1e-15:
            peak = fav
            peak_m = hold_m
            max_rc_after_peak = rc  # reset; peak minute itself counts
        elif peak_m is not None:
            if max_rc_after_peak is None or rc > max_rc_after_peak + 1e-15:
                max_rc_after_peak = rc
        mae = max(mae, adv)
        if peak >= PEAK_CAP - 1e-15:
            break
        if peak < PEAK_MIN - 1e-15:
            continue
        if max_rc_after_peak is None or max_rc_after_peak < AFTER_PEAK_RC_MIN - 1e-15:
            continue
        if hold_m < HOLD_LO or hold_m >= HOLD_HI:
            continue
        if mae >= FIRE_MAE - 1e-15 and rc <= FIRE_RC + 1e-15:
            return {
                "fire_ts": int(t),
                "fire_bj": _bj(t),
                "hold_m": int(hold_m),
                "peak_m": int(peak_m) if peak_m is not None else None,
                "peak_pct": round(peak * 100, 3),
                "mae_pct": round(mae * 100, 3),
                "rc": float(rc),
                "rc_pct": round(rc * 100, 3),
                "max_rc_after_peak_pct": round(float(max_rc_after_peak) * 100, 3),
            }
    return None


def _hour_bars(ib, inst, entry_ts, exit_ts):
    out = []
    for href in range(
        (entry_ts // HOUR_MS) * HOUR_MS,
        (exit_ts // HOUR_MS) * HOUR_MS + HOUR_MS,
        HOUR_MS,
    ):
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in chunk:
            try:
                out.append((int(float(r[0])), *map(float, r[1:5])))
            except Exception:
                continue
    out.sort(key=lambda x: x[0])
    return out


def _scan_one(tr, ib):
    if str(tr.get("side") or "") != "long":
        return None
    inst = str(tr.get("inst") or "")
    entry_px = float(tr.get("entry_px") or 0)
    if entry_px <= 0 or not inst:
        return None
    entry_ts, exit_ts = _ts_ms(tr, "entry_ts"), _ts_ms(tr, "exit_ts")
    fire = _scan_bars(_hour_bars(ib, inst, entry_ts, exit_ts), entry_px, entry_ts, exit_ts)
    if not fire or int(fire["fire_ts"]) >= exit_ts - 30_000:
        return None
    block = _block_pnl(tr, float(fire["rc"]))
    noblock = float(tr.get("pnl") or 0)
    delta = block - noblock
    tag = "saved" if delta > 1e-6 else ("miskill" if delta < -1e-6 else "tie")
    return {
        "inst": inst,
        "entry_bj": tr.get("entry_bj"),
        "base_exit_bj": tr.get("exit_bj"),
        "base_reason": tr.get("reason"),
        "base_pnl": round(noblock, 2),
        "fire_bj": fire["fire_bj"],
        "hold_m_fire": fire["hold_m"],
        "peak_m": fire["peak_m"],
        "peak_pct": fire["peak_pct"],
        "mae_pct": fire["mae_pct"],
        "rc_pct": fire["rc_pct"],
        "max_rc_after_peak_pct": fire["max_rc_after_peak_pct"],
        "block_pnl": round(block, 2),
        "noblock_pnl": round(noblock, 2),
        "delta": round(delta, 2),
        "tag": tag,
    }


def _seed_check():
    start, end = SEED_ENTRY_TS - 10 * MIN_MS, SEED_EXIT_TS + 10 * MIN_MS
    hist = fetch_history_candles(SEED_INST, "1m", after_ms=start, before_ms=end, max_pages=3)
    merged = merge_by_ts(load_stored_candles(SEED_INST, "1m") or [], hist)
    save_stored_candles(SEED_INST, "1m", merged)
    bars = [
        (int(float(r[0])), *map(float, r[1:5]))
        for r in merged
        if start <= int(float(r[0])) <= end
    ]
    bars.sort()
    fire = _scan_bars(bars, SEED_ENTRY, SEED_ENTRY_TS, SEED_EXIT_TS)
    return {"inst": SEED_INST, "entry_bj": _bj(SEED_ENTRY_TS), "hit": fire is not None, "fire": fire}


def main() -> None:
    seed = _seed_check()
    print(f"seed hit={seed['hit']} fire={seed.get('fire')}", flush=True)
    print(f"jobs={len(LABS)} workers=1 knife=cap_exit_v4", flush=True)
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    hits = []
    for lab in LABS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        trades = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []
        hs = []
        for tr in trades:
            h = _scan_one(tr, ib)
            if h:
                h["lab"] = lab
                hs.append(h)
        print(f"  {lab} fire={len(hs)}", flush=True)
        hits.extend(hs)
    hits.sort(key=lambda x: (x["lab"], str(x.get("entry_bj") or "")))
    n_fire = len(hits)
    n_mis = sum(1 for h in hits if h["tag"] == "miskill")
    n_saved = sum(1 for h in hits if h["tag"] == "saved")
    rate = (n_mis / n_fire) if n_fire else 1.0
    seed_hit = bool(seed.get("hit"))
    gate = n_fire >= 5 and rate <= 0.20 + 1e-12 and seed_hit
    out = {
        "note": (
            "cap_exit v4：软峰[2%,3)+峰后收盘曾≥+1%+hold[35,60)+mae≥5%仍红。"
            "omit2/v3：晚峰过紧；误杀=早峰纯阴磨。不拦=fart keep_trades；拦带杠杆。未接线。"
        ),
        "rule": [
            "long only",
            "peak ∈ [2%, 3%) (cancel if ≥3%)",
            "after peak, max 1m close-rc ≥ +1% (bounce; cancel pure red grind)",
            "hold ∈ [35, 60)",
            "mae ≥5% and rc ≤ −5% → market flat",
        ],
        "rule_ver": "v4_softpeak_bounce1_hold35_60_mae5_rc5",
        "pnl_scale": "block=(base_pnl/base_px_ret)*fire_rc ; fallback margin*LEVER*rc",
        "seed": seed,
        "n_fire": n_fire,
        "n_saved": n_saved,
        "n_miskill": n_mis,
        "n_tie": sum(1 for h in hits if h["tag"] == "tie"),
        "miskill_rate": round(rate, 4),
        "gate_pass": gate,
        "gate": "n_fire≥5 and miskill_rate≤0.20 and seed_hit",
        "sum_delta": round(sum(float(h["delta"]) for h in hits), 2),
        "hits": hits,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"n_fire={n_fire} saved={n_saved} mis={n_mis} rate={rate:.0%} "
        f"seed={seed_hit} gate={gate} sumΔ={out['sum_delta']:+.1f}",
        flush=True,
    )
    for h in hits:
        print(
            f"  {h['lab']} {str(h['inst']).split('-')[0]:10} {h['tag']:7} "
            f"Δ={h['delta']:+7.1f} base={h['noblock_pnl']:+.1f}/{h['base_reason']} "
            f"fire@{str(h['fire_bj'])[5:16]} peak_m={h['peak_m']} "
            f"bounce={h['max_rc_after_peak_pct']}% "
            f"hold={h['hold_m_fire']}m peak={h['peak_pct']}% mae={h['mae_pct']}%",
            flush=True,
        )
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
