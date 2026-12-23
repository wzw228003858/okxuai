# -*- coding: utf-8 -*-
"""dood_exit v1 纸面筛（挖新刀）：空单早软峰翻红再冲。

种子：DOOD 2026-10-27 00:00 short 实盘 SL（峰≈2.9%@1m → 翻红 → mae5%@15m → SL@22m）。

松规则 v1（短）：
  - peak ∈ [1%, 3%)（≥3% 作废）
  - 首次摸到 1% 峰的 hold ≤ 15m
  - 峰后曾见 mae≥3%（确认翻红）
  - 开火：mae≥5% 且 rc≤−3%（空：rc=(entry−close)/entry），hold∈[10, 40)
  - 不拦 = 现网 cap keep_trades；拦带杠杆

未接线 / 未全窗。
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
from okxuai.history import (  # noqa: E402
    ensure_candles,
    fetch_history_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_cap"
LABS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25",
    "jul25", "aug25", "sep25", "oct25", "nov25", "dec25",
    "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
OUT = FLOW / "F_probe_bj01_dood_exit_screen_v1.json"
BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
MIN_MS = 60_000
LEVER = 5.0

PEAK_LO = 0.01
PEAK_CAP = 0.03
PEAK_BY_HOLD = 15
NEED_MAE3 = 0.03
FIRE_MAE = 0.05
FIRE_RC = -0.03
HOLD_LO = 10
HOLD_HI = 40

SEED_INST = "DOOD-USDT-SWAP"
SEED_ENTRY = 0.001989
SEED_ENTRY_TS = int(
    datetime(2026, 10, 27, 0, 0, 0, tzinfo=BJ).timestamp() * 1000
)
SEED_EXIT_TS = int(
    datetime(2026, 10, 27, 0, 23, 6, tzinfo=BJ).timestamp() * 1000
)


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, BJ).strftime("%Y-%m-%d %H:%M:%S")


def _ts_ms(tr: dict, key: str) -> int:
    v = float(tr[key])
    return int(v * 1000) if v < 1e12 else int(v)


def _block_pnl(tr: dict, fire_rc: float) -> float:
    base_pnl = float(tr.get("pnl") or 0)
    base_px = float(tr.get("px_ret") or 0)
    if abs(base_px) > 1e-12:
        return (base_pnl / base_px) * float(fire_rc)
    return float(tr.get("margin") or 0) * LEVER * float(fire_rc)


def _scan_bars(bars, entry_px: float, entry_ts: int, exit_ts: int) -> dict | None:
    """Short path: fav↓ peak, adv↑ mae, rc=(entry-c)/entry."""
    peak = mae = 0.0
    peak_m = None
    seen_mae3 = False
    t0m = (entry_ts // MIN_MS) * MIN_MS
    for t, _o, h, l, c in bars:
        if t + 59_999 < entry_ts:
            continue
        if t > exit_ts:
            break
        if h <= 0 or l <= 0 or c <= 0 or entry_px <= 0:
            continue
        fav = (entry_px - l) / entry_px
        adv = (h - entry_px) / entry_px
        rc = (entry_px - c) / entry_px
        hold_m = (t - t0m) // MIN_MS + 1
        if fav > peak + 1e-15:
            peak = fav
            peak_m = hold_m
        if adv > mae:
            mae = adv
        if peak >= PEAK_CAP - 1e-15:
            return None
        if mae >= NEED_MAE3 - 1e-15:
            seen_mae3 = True
        if peak < PEAK_LO - 1e-15:
            continue
        if peak_m is None or peak_m > PEAK_BY_HOLD:
            continue
        if not seen_mae3:
            continue
        if hold_m < HOLD_LO or hold_m >= HOLD_HI:
            continue
        if mae >= FIRE_MAE - 1e-15 and rc <= FIRE_RC + 1e-15:
            return {
                "fire_ts": int(t),
                "fire_bj": _bj(t),
                "hold_m": int(hold_m),
                "peak_m": int(peak_m),
                "peak_pct": round(peak * 100, 3),
                "mae_pct": round(mae * 100, 3),
                "rc": float(rc),
                "rc_pct": round(rc * 100, 3),
            }
    return None


def _hour_bars(ib: IntraBarResolver, inst: str, entry_ts: int, exit_ts: int):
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


def _scan_one(tr: dict, ib: IntraBarResolver) -> dict | None:
    if str(tr.get("side") or "") != "short":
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
        "block_pnl": round(block, 2),
        "noblock_pnl": round(noblock, 2),
        "delta": round(delta, 2),
        "tag": tag,
    }


def _seed_check() -> dict:
    ensure_candles(SEED_INST, "1m", refresh_tip=True, limit=3000, min_bars=1, seed_months=0)
    start, end = SEED_ENTRY_TS - 10 * MIN_MS, SEED_EXIT_TS + 10 * MIN_MS
    try:
        hist = fetch_history_candles(
            SEED_INST, "1m", after_ms=start, before_ms=end, max_pages=3
        )
        merged = merge_by_ts(load_stored_candles(SEED_INST, "1m") or [], hist)
        save_stored_candles(SEED_INST, "1m", merged)
    except Exception:
        merged = load_stored_candles(SEED_INST, "1m") or []
    bars = [
        (int(float(r[0])), *map(float, r[1:5]))
        for r in merged
        if start <= int(float(r[0])) <= end
    ]
    bars.sort()
    fire = _scan_bars(bars, SEED_ENTRY, SEED_ENTRY_TS, SEED_EXIT_TS)
    return {
        "inst": SEED_INST,
        "entry_bj": _bj(SEED_ENTRY_TS),
        "hit": fire is not None,
        "fire": fire,
    }


def main() -> None:
    seed = _seed_check()
    print(f"seed hit={seed['hit']} fire={seed.get('fire')}", flush=True)
    print(f"jobs={len(LABS)} workers=1 knife=dood_exit_v1 tag={TAG}", flush=True)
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
            "dood_exit v1：空早软峰[1%,3)@≤15m → 峰后mae≥3% → "
            "hold[10,40) mae≥5%∧rc≤−3% 市价平。种子=实盘 DOOD 2026-10-27。"
            "不拦=cap keep_trades；拦带杠杆。未接线/未全窗。"
        ),
        "rule": [
            "short only",
            "peak ∈ [1%, 3%) (cancel if ≥3%)",
            "first time peak≥1% hold ≤ 15m",
            "after peak, mae ≥ 3% (confirm reverse)",
            "hold ∈ [10, 40)",
            "mae ≥5% and rc ≤ −3% → market flat",
        ],
        "rule_ver": "v1_softpeak1_3_early15_mae3_hold10_40_mae5_rc3",
        "probe": "dood_exit",
        "pnl_scale": "block=(base_pnl/base_px_ret)*fire_rc ; fallback margin*LEVER*rc",
        "baseline_trades_tag": TAG,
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
            f"hold={h['hold_m_fire']}m peak={h['peak_pct']}% mae={h['mae_pct']}% "
            f"rc={h['rc_pct']}%",
            flush=True,
        )
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
