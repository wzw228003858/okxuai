# -*- coding: utf-8 -*-
"""bera_exit 纸面筛（挖新刀）：空单卡死反抽形。

种子：BERA 2025-02-09 01:00 short → SL −119。
v5（v4 深挖 JELLY/NEIRO）：
  - 继承 v4：峰<0.4%；soft@hold≥30；soft→火≥30m；soft后 mae≥4.5%作废；
    hold≥120；开火 mae∈[3%,4.5)∧rc≤−2%
  - 新增（横磨 vs 深套假 soft）：
    1) hold 90–120 内须至少 1 根 soft（rc>−2%）— 挡 NEIRO 晚 soft
    2) 开火前累计 rc≤−3% 的分钟 ≤25 — 挡 JELLY 深套后再假 bounce

不拦 = fart keep_trades；拦带杠杆。未接线/未全窗。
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

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_fart"
LABS = [
    "jan25",
    "feb25",
    "mar25",
    "apr25",
    "may25",
    "jun25",
    "jul25",
    "aug25",
    "sep25",
    "oct25",
    "nov25",
    "dec25",
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]
OUT = FLOW / "F_probe_bj01_bera_exit_screen_v5.json"
BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
MIN_MS = 60_000
LEVER = 5.0
SEED = ("BERA-USDT-SWAP", "2025-02-09 01:00:00")

H60_MAE = 0.03
PEAK_CAP = 0.004
SOFT_RC = -0.02
SOFT_HOLD_MIN = 30
SOFT_TO_FIRE_MIN = 30
AFTER_SOFT_MAE_CAP = 0.045
HOLD_MIN = 120
FIRE_MAE_LO = 0.03
FIRE_MAE_HI = 0.045
FIRE_RC = -0.02
DEEP_RC = -0.03
DEEP_MINUTES_MAX = 25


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
    margin = float(tr.get("margin") or 0)
    return margin * LEVER * float(fire_rc)


def _scan_one(tr: dict, ib: IntraBarResolver) -> dict | None:
    if str(tr.get("side") or "") != "short":
        return None
    inst = str(tr.get("inst") or "")
    entry_px = float(tr.get("entry_px") or 0)
    if entry_px <= 0:
        return None
    entry_ts = _ts_ms(tr, "entry_ts")
    exit_ts = _ts_ms(tr, "exit_ts")

    peak = mae = 0.0
    h60_mae = 0.0
    seen_mae3 = False
    soft = False
    soft_ts: int | None = None
    soft_bj = None
    soft_in_90_120 = False
    deep_minutes = 0
    fire = None
    h0 = (entry_ts // HOUR_MS) * HOUR_MS
    h1 = (exit_ts // HOUR_MS) * HOUR_MS
    stop = False
    for href in range(h0, h1 + HOUR_MS, HOUR_MS):
        if stop:
            break
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in sorted(chunk, key=lambda x: int(float(x[0]))):
            t = int(float(r[0]))
            if t < entry_ts:
                continue
            if t > exit_ts:
                stop = True
                break
            _o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
            if h <= 0 or l <= 0 or c <= 0:
                continue
            fav = (entry_px - l) / entry_px
            adv = (h - entry_px) / entry_px
            rc = (entry_px - c) / entry_px
            hold_m = (t - entry_ts) // MIN_MS + 1
            peak = max(peak, fav)
            mae = max(mae, adv)
            if hold_m <= 60:
                h60_mae = max(h60_mae, adv)

            if peak >= PEAK_CAP - 1e-15:
                stop = True
                break
            if hold_m > 60 and h60_mae < H60_MAE - 1e-15:
                stop = True
                break

            if mae >= FIRE_MAE_LO - 1e-15:
                seen_mae3 = True
            if seen_mae3 and rc <= DEEP_RC + 1e-15:
                deep_minutes += 1
                if deep_minutes > DEEP_MINUTES_MAX:
                    stop = True
                    break

            if (
                seen_mae3
                and not soft
                and hold_m >= SOFT_HOLD_MIN
                and rc > SOFT_RC + 1e-15
            ):
                soft = True
                soft_ts = t
                soft_bj = _bj(t)
            if (
                seen_mae3
                and hold_m >= 90
                and hold_m <= 120
                and rc > SOFT_RC + 1e-15
            ):
                soft_in_90_120 = True

            if soft and mae >= AFTER_SOFT_MAE_CAP - 1e-15:
                stop = True
                break

            if h60_mae < H60_MAE - 1e-15:
                continue
            if not soft or soft_ts is None:
                continue
            if not soft_in_90_120:
                continue
            grind_m = (t - soft_ts) // MIN_MS
            if grind_m < SOFT_TO_FIRE_MIN:
                continue
            if hold_m < HOLD_MIN:
                continue
            if (
                mae >= FIRE_MAE_LO - 1e-15
                and mae < FIRE_MAE_HI - 1e-15
                and rc <= FIRE_RC + 1e-15
            ):
                fire = {
                    "fire_bj": _bj(t),
                    "fire_ts": t,
                    "hold_m": int(hold_m),
                    "grind_m": int(grind_m),
                    "peak_pct": round(peak * 100, 3),
                    "mae_pct": round(mae * 100, 3),
                    "rc": rc,
                    "rc_pct": round(rc * 100, 3),
                    "h60_mae_pct": round(h60_mae * 100, 3),
                    "soft_bj": soft_bj,
                    "deep_minutes": deep_minutes,
                    "soft_in_90_120": True,
                }
                stop = True
                break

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
        "soft_bj": fire["soft_bj"],
        "hold_m_fire": fire["hold_m"],
        "grind_m_fire": fire["grind_m"],
        "peak_pct": fire["peak_pct"],
        "mae_pct": fire["mae_pct"],
        "rc_pct": fire["rc_pct"],
        "h60_mae_pct": fire["h60_mae_pct"],
        "deep_minutes": fire["deep_minutes"],
        "block_pnl": round(block, 2),
        "noblock_pnl": round(noblock, 2),
        "delta": round(delta, 2),
        "tag": tag,
    }


def _load_lab(lab: str) -> list[dict]:
    p = FLOW / f"F_trades_{TAG}_{lab}.json"
    if not p.is_file():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


def main() -> None:
    print(f"jobs={len(LABS)} workers=1 knife=bera_exit_v5", flush=True)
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

    hits.sort(key=lambda x: (x["lab"], x["entry_bj"]))
    n_fire = len(hits)
    n_mis = sum(1 for h in hits if h["tag"] == "miskill")
    n_saved = sum(1 for h in hits if h["tag"] == "saved")
    n_tie = sum(1 for h in hits if h["tag"] == "tie")
    rate = (n_mis / n_fire) if n_fire else 1.0
    seed_hit = any(
        SEED[0] in str(h.get("inst")) and str(h.get("entry_bj", "")).startswith(SEED[1][:16])
        for h in hits
    )
    gate = n_fire >= 5 and rate <= 0.20 + 1e-12 and seed_hit
    out = {
        "note": (
            "bera_exit v5 纸面筛：v4 + soft@90–120 + deep(rc≤−3%)分钟≤25。"
            "不拦=fart keep_trades；拦带杠杆。未接线/未全窗。"
        ),
        "rule": [
            "short only",
            "first 60m mae ≥ 3%",
            "peak always < 0.4%",
            "after mae≥3% hold≥30: soft-bounce rc > −2%",
            "after soft: mae ≥ 4.5% → cancel",
            "before fire: minutes with rc ≤ −3% ≤ 25",
            "must soft at least once in hold 90–120",
            "hold ≥ 120m and ≥30m after soft",
            "fire: mae in [3%, 4.5%) and rc ≤ −2%",
        ],
        "rule_ver": "v5_v4_plus_soft90120_deep25",
        "pnl_scale": "block=(base_pnl/base_px_ret)*fire_rc ; fallback margin*LEVER*rc",
        "lever_fallback": LEVER,
        "seed": {"inst": SEED[0], "entry_bj": SEED[1], "hit": seed_hit},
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
            f"fire@{h['fire_bj'][5:16]} hold={h['hold_m_fire']}m "
            f"deep={h.get('deep_minutes')} peak={h['peak_pct']}% mae={h['mae_pct']}%",
            flush=True,
        )
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
