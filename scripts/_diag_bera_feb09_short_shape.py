# -*- coding: utf-8 -*-
"""BERA 2025-02-09 short SL：特殊出场第 1 步 — 先看形状。"""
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
OUT = FLOW / "F_diag_bera_feb09_short_shape.json"
BJ = timezone(timedelta(hours=8))
INST = "BERA-USDT-SWAP"
TR = next(
    t
    for t in json.loads(
        (FLOW / "F_trades_A_bj01_sm_slv06_fart_feb25.json").read_text(encoding="utf-8")
    )
    if "BERA" in str(t.get("inst"))
    and str(t.get("side")) == "short"
    and str(t.get("entry_bj", "")).startswith("2025-02-09")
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

    # short: fav = 跌幅, mae = 涨幅, rc = (entry-close)/entry （跌为正）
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
        ("mae_10%", "mae", 0.10),
        ("rc_-1%", "rc_neg", -0.01),  # short 浮亏 1% = 价涨，rc_short=-1%
        ("rc_-2%", "rc_neg", -0.02),
        ("rc_-3%", "rc_neg", -0.03),
        ("rc_-5%", "rc_neg", -0.05),
        ("rc_-8%", "rc_neg", -0.08),
        ("rc_+0.5%", "rc_pos", 0.005),
        ("rc_+1%", "rc_pos", 0.01),
    ]
    reclaim_entry = False  # short: close <= entry (price back to entry or below)
    ease_after_mae2 = False  # after mae>=2%, close once less adverse than -1%
    mae2_seen = False
    mae3_seen = False
    ease_after_mae3 = False
    path_snap: list[dict] = []
    h60_adv = 0.0

    for r in bars:
        t = int(float(r[0]))
        if t < ENTRY_TS:
            continue
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        if h <= 0 or l <= 0 or c <= 0:
            continue
        fav = (ENTRY_PX - l) / ENTRY_PX  # dump helps short
        adv = (h - ENTRY_PX) / ENTRY_PX  # rally hurts short
        rc = (ENTRY_PX - c) / ENTRY_PX  # + if price down
        hold_m = (t - ENTRY_TS) // MIN_MS + 1
        if fav > peak + 1e-15:
            peak = fav
            peak_ts = t
        if adv > mae + 1e-15:
            mae = adv
            mae_ts = t
        if hold_m <= 60:
            h60_adv = max(h60_adv, adv)
        if rc >= -1e-15:
            reclaim_entry = True
        if not mae2_seen and mae >= 0.02 - 1e-15:
            mae2_seen = True
        if not mae3_seen and mae >= 0.03 - 1e-15:
            mae3_seen = True
        if mae2_seen and rc > -0.01 + 1e-15:
            ease_after_mae2 = True
        if mae3_seen and rc > -0.015 + 1e-15:
            ease_after_mae3 = True
        for name, kind, thr in milestones:
            if name in first:
                continue
            hit = False
            if kind == "peak" and peak >= thr - 1e-15:
                hit = True
            elif kind == "mae" and mae >= thr - 1e-15:
                hit = True
            elif kind == "rc_neg" and rc <= thr + 1e-15:
                hit = True
            elif kind == "rc_pos" and rc >= thr - 1e-15:
                hit = True
            if hit:
                first[name] = {
                    "bj": _bj(t),
                    "hold_m": hold_m,
                    "rc_pct": round(rc * 100, 3),
                    "peak_pct": round(peak * 100, 3),
                    "mae_pct": round(mae * 100, 3),
                }
        # sparse path: every 15m or milestone-ish
        if hold_m in (1, 5, 15, 30, 45, 60, 90, 120, 180, 240, 300, 360, 420) or t >= EXIT_TS:
            path_snap.append(
                {
                    "bj": _bj(t),
                    "hold_m": hold_m,
                    "o": o,
                    "h": h,
                    "l": l,
                    "c": c,
                    "rc_pct": round(rc * 100, 3),
                    "peak_pct": round(peak * 100, 3),
                    "mae_pct": round(mae * 100, 3),
                }
            )

    # sequential fire scan（松：峰<1% + hold≥30 + mae≥5% + rc≤−5%）
    fire_cands: list[dict] = []
    pk = md = 0.0
    mae2 = mae3 = False
    ease2 = ease3 = False
    for r in bars:
        t = int(float(r[0]))
        if t < ENTRY_TS:
            continue
        if t > EXIT_TS:
            break
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        if h <= 0 or l <= 0 or c <= 0:
            continue
        fav = (ENTRY_PX - l) / ENTRY_PX
        adv = (h - ENTRY_PX) / ENTRY_PX
        rc = (ENTRY_PX - c) / ENTRY_PX
        hold_m = (t - ENTRY_TS) // MIN_MS + 1
        pk = max(pk, fav)
        md = max(md, adv)
        if md >= 0.02:
            mae2 = True
        if md >= 0.03:
            mae3 = True
        if mae2 and rc > -0.01:
            ease2 = True
        if mae3 and rc > -0.015:
            ease3 = True
        if pk < 0.01 and hold_m >= 30 and md >= 0.05 and rc <= -0.05:
            fire_cands.append(
                {
                    "bj": _bj(t),
                    "hold_m": hold_m,
                    "rc_pct": round(rc * 100, 3),
                    "peak_pct": round(pk * 100, 3),
                    "mae_pct": round(md * 100, 3),
                    "ease2": ease2,
                    "ease3": ease3,
                }
            )
            break

    out = {
        "seed": {
            "inst": INST,
            "side": "short",
            "entry_bj": TR.get("entry_bj"),
            "exit_bj": TR.get("exit_bj"),
            "reason": TR.get("reason"),
            "pnl": TR.get("pnl"),
            "px_ret": TR.get("px_ret"),
            "hold_h": TR.get("hold_h"),
            "entry_px": ENTRY_PX,
            "exit_px": TR.get("exit_px"),
            "margin": TR.get("margin"),
        },
        "n_bars": len(bars),
        "final": {
            "peak_pct": round(peak * 100, 3),
            "peak_bj": _bj(peak_ts),
            "mae_pct": round(mae * 100, 3),
            "mae_bj": _bj(mae_ts),
            "h60_mae_pct": round(h60_adv * 100, 3),
            "reclaim_entry": reclaim_entry,
            "ease_after_mae2": ease_after_mae2,
            "ease_after_mae3": ease_after_mae3,
        },
        "first_touch": first,
        "path_snap": path_snap,
        "loose_fire_first": fire_cands[0] if fire_cands else None,
        "note": (
            "short 口径：peak=有利跌幅，mae=不利涨幅，rc=(entry-close)/entry（跌为正）。"
            "SL≈+10% 涨幅。先看形状，未写可上线规则。"
        ),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out["final"], ensure_ascii=False, indent=2))
    print("first_touch:")
    for k, v in first.items():
        print(f"  {k}: {v}")
    print("loose_fire", fire_cands[0] if fire_cands else None)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
