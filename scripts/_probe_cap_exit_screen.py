# -*- coding: utf-8 -*-
"""cap_exit 纸面筛（挖新刀）：多单首小时冲高后瀑布。

种子 CAP 2026-10-26 00:00 long SL：峰+2.50%@~30m → 40m 瀑布 mae4%/rc-3.5%
→ 48–49m SL10%。现网 sm08L/fart/h60 要峰<1%；长磨刀要数小时 — 都盖不住。

松规则 v1：
  long；峰曾≥1% 且始终<3%（≥3%作废）；
  hold∈[35,60)；mae≥4% 且 rc≤−3% 仍红 → 市价平。
不拦 = fart keep_trades 实际出场；拦带杠杆。
未接线 / 未全窗。种子在台账窗外，另做路径自检。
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
from okxuai.history import fetch_history_candles, load_stored_candles, merge_by_ts, save_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_cap_exit_screen_v1.json"
TAG = "A_bj01_sm_slv06_fart"
LABS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
HOUR_MS = 3_600_000
MIN_MS = 60_000
LEVER = float(getattr(ovn, "LEVER", 5.0) or 5.0)

PEAK_MIN = 0.01
PEAK_CAP = 0.03
HOLD_LO = 35
HOLD_HI = 60
FIRE_MAE = 0.04
FIRE_RC = -0.03

# live seed (outside ledger window)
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
    margin = float(tr.get("margin") or 0)
    return margin * LEVER * float(fire_rc)


def _scan_bars(
    bars: list[tuple[int, float, float, float, float]],
    entry_px: float,
    entry_ts: int,
    exit_ts: int,
) -> dict | None:
    """bars: (t,o,h,l,c) sorted. Long-only CAP shape."""
    peak = mae = 0.0
    fire = None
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
        peak = max(peak, fav)
        mae = max(mae, adv)
        if peak >= PEAK_CAP - 1e-15:
            break
        if peak < PEAK_MIN - 1e-15:
            continue
        if hold_m < HOLD_LO or hold_m >= HOLD_HI:
            continue
        if mae >= FIRE_MAE - 1e-15 and rc <= FIRE_RC + 1e-15:
            fire = {
                "fire_ts": int(t),
                "fire_bj": _bj(t),
                "hold_m": int(hold_m),
                "peak_pct": round(peak * 100, 3),
                "mae_pct": round(mae * 100, 3),
                "rc": float(rc),
                "rc_pct": round(rc * 100, 3),
            }
            break
    return fire


def _hour_bars(ib: IntraBarResolver, inst: str, entry_ts: int, exit_ts: int) -> list:
    out = []
    h0 = (entry_ts // HOUR_MS) * HOUR_MS
    h1 = (exit_ts // HOUR_MS) * HOUR_MS
    for href in range(h0, h1 + HOUR_MS, HOUR_MS):
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in chunk:
            try:
                t = int(float(r[0]))
                o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
            except Exception:
                continue
            out.append((t, o, h, l, c))
    out.sort(key=lambda x: x[0])
    return out


def _scan_one(tr: dict, ib: IntraBarResolver) -> dict | None:
    if str(tr.get("side") or "") != "long":
        return None
    inst = str(tr.get("inst") or "")
    entry_px = float(tr.get("entry_px") or 0)
    if entry_px <= 0 or not inst:
        return None
    entry_ts = _ts_ms(tr, "entry_ts")
    exit_ts = _ts_ms(tr, "exit_ts")
    bars = _hour_bars(ib, inst, entry_ts, exit_ts)
    fire = _scan_bars(bars, entry_px, entry_ts, exit_ts)
    if not fire:
        return None
    if int(fire["fire_ts"]) >= exit_ts - 30_000:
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
        "peak_pct": fire["peak_pct"],
        "mae_pct": fire["mae_pct"],
        "rc_pct": fire["rc_pct"],
        "block_pnl": round(block, 2),
        "noblock_pnl": round(noblock, 2),
        "delta": round(delta, 2),
        "tag": tag,
    }


def _seed_check() -> dict:
    """CAP live path: ensure rule fires before SL."""
    start = SEED_ENTRY_TS - 10 * MIN_MS
    end = SEED_EXIT_TS + 10 * MIN_MS
    hist = fetch_history_candles(
        SEED_INST, "1m", after_ms=start, before_ms=end, max_pages=3
    )
    stored = load_stored_candles(SEED_INST, "1m") or []
    merged = merge_by_ts(stored, hist)
    save_stored_candles(SEED_INST, "1m", merged)
    bars = []
    for r in merged:
        t = int(float(r[0]))
        if t < start or t > end:
            continue
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        bars.append((t, o, h, l, c))
    bars.sort()
    fire = _scan_bars(bars, SEED_ENTRY, SEED_ENTRY_TS, SEED_EXIT_TS)
    return {
        "inst": SEED_INST,
        "entry_bj": _bj(SEED_ENTRY_TS),
        "exit_bj": _bj(SEED_EXIT_TS),
        "hit": fire is not None,
        "fire": fire,
    }


def _load_lab(lab: str) -> list[dict]:
    p = FLOW / f"F_trades_{TAG}_{lab}.json"
    if not p.is_file():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


def main() -> None:
    print("seed check CAP…", flush=True)
    seed = _seed_check()
    print(
        f"  seed hit={seed['hit']} fire={seed.get('fire')}",
        flush=True,
    )
    print(f"jobs={len(LABS)} workers=1 knife=cap_exit_v1", flush=True)
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    hits: list[dict] = []
    for lab in LABS:
        hs = []
        for tr in _load_lab(lab):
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
    n_tie = sum(1 for h in hits if h["tag"] == "tie")
    rate = (n_mis / n_fire) if n_fire else 1.0
    seed_hit = bool(seed.get("hit"))
    gate = n_fire >= 5 and rate <= 0.20 + 1e-12 and seed_hit
    out = {
        "note": (
            "cap_exit v1 纸面筛：多 峰[1%,3)+hold[35,60)+mae≥4% rc≤−3%。"
            "种子 CAP 2026-10-26 live（台账窗外，路径自检）。"
            "不拦=fart keep_trades；拦带杠杆。未接线/未全窗。"
        ),
        "rule": [
            "long only",
            "peak ever ≥1% and always <3% (cancel if ≥3%)",
            "hold ∈ [35, 60)",
            "mae ≥4% and close rc ≤ −3% → market flat",
        ],
        "rule_ver": "v1_peak1to3_hold35_60_mae4_rc3",
        "pnl_scale": "block=(base_pnl/base_px_ret)*fire_rc ; fallback margin*LEVER*rc",
        "lever_fallback": LEVER,
        "seed": seed,
        "n_fire": n_fire,
        "n_saved": n_saved,
        "n_miskill": n_mis,
        "n_tie": n_tie,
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
            f"  {h['lab']} {str(h['inst']).split('-')[0]:10} "
            f"{h['tag']:7} Δ={h['delta']:+7.1f} "
            f"block={h['block_pnl']:+.1f} base={h['noblock_pnl']:+.1f}/{h['base_reason']} "
            f"fire@{str(h['fire_bj'])[5:16]} hold={h['hold_m_fire']}m "
            f"peak={h['peak_pct']}% mae={h['mae_pct']}% rc={h['rc_pct']}%",
            flush=True,
        )
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
