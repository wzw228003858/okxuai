# -*- coding: utf-8 -*-
"""dood_exit v2 纸面筛：v1 + 峰后 mae3 后须曾缓（rc>−2%）再破。

v1：n=14 mis=8 rate=57% 未过门。误杀多为 trail/major_flat 直冲腿；
种子 DOOD：mae3@6m 后 00:09 收盘曾缓到不利≈1.9%，再磨到 mae5@15m。
遗漏条件=ease，非 thr 网格。

v2 = v1 且：见 mae≥3% 之后、开火前，至少 1 根 1m 收盘 rc>−2%。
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
TAG = "A_bj01_sm_slv06_cap"
LABS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25",
    "jul25", "aug25", "sep25", "oct25", "nov25", "dec25",
    "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
OUT = FLOW / "F_probe_bj01_dood_exit_screen_v2.json"
BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
MIN_MS = 60_000
LEVER = 5.0

PEAK_LO = 0.01
PEAK_CAP = 0.03
PEAK_BY_HOLD = 15
NEED_MAE3 = 0.03
EASE_RC = -0.02
FIRE_MAE = 0.05
FIRE_RC = -0.03
HOLD_LO = 10
HOLD_HI = 40

SEED_INST = "DOOD-USDT-SWAP"
SEED_ENTRY = 0.001989
SEED_ENTRY_TS = int(datetime(2026, 10, 27, 0, 0, 0, tzinfo=BJ).timestamp() * 1000)
SEED_EXIT_TS = int(datetime(2026, 10, 27, 0, 23, 6, tzinfo=BJ).timestamp() * 1000)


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
    peak = mae = 0.0
    peak_m = None
    seen_mae3 = False
    eased = False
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
        if seen_mae3 and rc > EASE_RC + 1e-15:
            eased = True
        if peak < PEAK_LO - 1e-15:
            continue
        if peak_m is None or peak_m > PEAK_BY_HOLD:
            continue
        if not seen_mae3 or not eased:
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
                "eased": True,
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
    print(f"jobs={len(LABS)} knife=dood_exit_v2 tag={TAG}", flush=True)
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
            "dood_exit v2：v1 + mae3 后须 ease(rc>−2%) 再破。种子 DOOD 有缓。"
            "不拦=cap keep_trades。未接线/未全窗。"
        ),
        "rule": [
            "short only",
            "peak ∈ [1%, 3%) (cancel ≥3%)",
            "first peak≥1% hold ≤ 15m",
            "mae ≥ 3% then at least one close rc > −2% (ease)",
            "hold ∈ [10, 40)",
            "mae ≥5% and rc ≤ −3% → market flat",
        ],
        "rule_ver": "v2_v1_plus_ease_after_mae3",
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
        "vs_v1": "F_probe_bj01_dood_exit_screen_v1.json",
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
