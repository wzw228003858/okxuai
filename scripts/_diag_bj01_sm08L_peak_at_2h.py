# -*- coding: utf-8 -*-
"""Diag: among long trail winners hold≥2h, what was peak at entry+2h?

If many were still peak<1% at 2h and only later armed, time knives are doomed.
Uses existing A_bj01_sm_diag trades oct25–sep26. No strategy change.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import retest_F_live_now as bt  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_diag"
OUT = FLOW / "F_diag_bj01_sm08L_peak_at_2h.json"
MONTHS = [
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
HOLD_H = 2.0
T2_MS = int(HOLD_H * 3_600_000)


def _peak_to(
    maps: dict,
    inst: str,
    entry_ts: int,
    until_ts: int,
    side: str,
    entry_px: float,
) -> float | None:
    if entry_px <= 0:
        return None
    m = maps.get(inst) or {}
    t0 = (int(entry_ts) // bt.HOUR_MS) * bt.HOUR_MS
    t1 = (int(until_ts) // bt.HOUR_MS) * bt.HOUR_MS
    if t1 < t0:
        return None
    peak = 0.0
    ts = t0
    while ts <= t1:
        row = m.get(ts)
        if row:
            try:
                h = float(row[2])
                lo = float(row[3])
            except Exception:
                ts += bt.HOUR_MS
                continue
            if side == "long" and h > 0:
                peak = max(peak, h / entry_px - 1.0)
            elif side != "long" and lo > 0:
                peak = max(peak, entry_px / lo - 1.0)
        ts += bt.HOUR_MS
    return float(peak)


def _pct(xs: list[float], q: float) -> float:
    ys = sorted(xs)
    if not ys:
        return float("nan")
    i = (len(ys) - 1) * q
    lo, hi = int(i), int(round(i + 0.5) if False else __import__("math").ceil(i))
    lo = int(__import__("math").floor(i))
    hi = int(__import__("math").ceil(i))
    if lo == hi:
        return ys[lo]
    t = i - lo
    return ys[lo] * (1 - t) + ys[hi] * t


def _summ(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "mean": round(sum(xs) / len(xs), 4),
        "p25": round(_pct(xs, 0.25), 4),
        "p50": round(_pct(xs, 0.5), 4),
        "p75": round(_pct(xs, 0.75), 4),
    }


def main() -> None:
    raw: list[dict] = []
    for lab in MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            print(f"missing {lab}", flush=True)
            continue
        for t in json.loads(p.read_text(encoding="utf-8")):
            t = dict(t)
            t["_lab"] = lab
            raw.append(t)
    print(f"trades={len(raw)} load panel…", flush=True)
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.02, max_abs_ret=0.0)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel

    trail_2h: list[dict] = []
    dead_2h: list[dict] = []  # long loser hold≥2h final peak<1%
    for t in raw:
        if str(t.get("side") or "").lower() != "long":
            continue
        hold = float(t.get("hold_h") or 0)
        if hold + 1e-9 < HOLD_H:
            continue
        et = int(t.get("entry_ts") or 0)
        xt = int(t.get("exit_ts") or 0)
        px = float(t.get("entry_px") or 0)
        inst = str(t.get("inst") or "")
        peak_2h = _peak_to(maps, inst, et, et + T2_MS, "long", px)
        peak_all = _peak_to(maps, inst, et, xt, "long", px)
        if peak_2h is None:
            continue
        row = {
            "lab": t.get("_lab"),
            "day": t.get("day"),
            "inst": inst.split("-")[0],
            "reason": t.get("reason"),
            "pnl": round(float(t.get("pnl") or 0), 1),
            "hold_h": round(hold, 3),
            "peak_at_2h": round(peak_2h, 4),
            "peak_all": None if peak_all is None else round(peak_all, 4),
        }
        pnl = float(t.get("pnl") or 0)
        if pnl > 0 and str(t.get("reason")) == "trail":
            trail_2h.append(row)
        elif pnl < 0 and peak_all is not None and peak_all < 0.01:
            dead_2h.append(row)

    def frac(xs: list[dict], thr: float) -> dict:
        n = len(xs)
        if n == 0:
            return {"n": 0, "n_below": 0, "share": None, "pnl_below": 0.0}
        below = [r for r in xs if float(r["peak_at_2h"]) < thr]
        return {
            "n": n,
            "n_below": len(below),
            "share": round(len(below) / n, 3),
            "pnl_below": round(sum(float(r["pnl"]) for r in below), 1),
            "pnl_all": round(sum(float(r["pnl"]) for r in xs), 1),
        }

    # Would dl2h have killed these trail winners? peak_at_2h<1% AND still red at 2h
    # Approximate still-red: need mark at 2h. Use 1H close at floor(entry+2h)-1bar or open.
    killed_trail = []
    for t in raw:
        if str(t.get("side") or "").lower() != "long":
            continue
        if float(t.get("hold_h") or 0) + 1e-9 < HOLD_H:
            continue
        if not (float(t.get("pnl") or 0) > 0 and str(t.get("reason")) == "trail"):
            continue
        et = int(t.get("entry_ts") or 0)
        px = float(t.get("entry_px") or 0)
        inst = str(t.get("inst") or "")
        peak_2h = _peak_to(maps, inst, et, et + T2_MS, "long", px)
        if peak_2h is None or peak_2h >= 0.01 - 1e-15:
            continue
        # mark at ~2h: 1H close of the bar containing entry+2h, or prior close
        t_chk = et + T2_MS
        hour = (t_chk // bt.HOUR_MS) * bt.HOUR_MS
        row = (maps.get(inst) or {}).get(hour) or (maps.get(inst) or {}).get(
            hour - bt.HOUR_MS
        )
        if not row:
            continue
        try:
            mark = float(row[4])  # close
        except Exception:
            continue
        if mark <= 0 or px <= 0:
            continue
        ret = mark / px - 1.0
        if ret < -1e-8:
            killed_trail.append(
                {
                    "lab": t.get("_lab"),
                    "day": t.get("day"),
                    "inst": inst.split("-")[0],
                    "pnl": round(float(t.get("pnl") or 0), 1),
                    "peak_at_2h": round(peak_2h, 4),
                    "ret_at_2h": round(ret, 4),
                    "hold_h": round(float(t.get("hold_h") or 0), 3),
                }
            )

    payload = {
        "note": (
            "多头持仓≥2h：刚满 2 小时时的 1H 路径峰值。"
            "若追踪赢单当时仍常 <1%，时间刀会误杀后来才武装的腿。"
        ),
        "trail_long_hold2h": {
            "n": len(trail_2h),
            "peak_at_2h": _summ([float(r["peak_at_2h"]) for r in trail_2h]),
            "peak_all": _summ(
                [float(r["peak_all"]) for r in trail_2h if r.get("peak_all") is not None]
            ),
            "share_peak_at_2h_lt_1pct": frac(trail_2h, 0.01),
            "share_peak_at_2h_lt_3pct": frac(trail_2h, 0.03),
            "share_peak_at_2h_lt_05pct": frac(trail_2h, 0.005),
        },
        "dead_long_hold2h_final_peak_lt_1pct": {
            "n": len(dead_2h),
            "peak_at_2h": _summ([float(r["peak_at_2h"]) for r in dead_2h]),
            "share_peak_at_2h_lt_1pct": frac(dead_2h, 0.01),
        },
        "dl2h_would_kill_trail": {
            "n": len(killed_trail),
            "pnl": round(sum(float(r["pnl"]) for r in killed_trail), 1),
            "share_of_trail2h": round(len(killed_trail) / max(1, len(trail_2h)), 3),
            "top": sorted(killed_trail, key=lambda r: -float(r["pnl"]))[:20],
        },
        "verdict": None,
    }
    share = payload["trail_long_hold2h"]["share_peak_at_2h_lt_1pct"]["share"]
    kill_n = len(killed_trail)
    if share is not None and share >= 0.25:
        payload["verdict"] = (
            f"追踪赢单在 2h 时仍有 {share:.0%} 峰值<1%；"
            f"其中当时还亏、会被死腿平掉的约 {kill_n} 笔。"
            "时间刀结构性会误杀，不宜再推。"
        )
    elif kill_n >= 10:
        payload["verdict"] = (
            f"峰值<1% 的占比不高，但仍有 {kill_n} 笔当时还亏的追踪赢单会被平掉 "
            f"(pnl约 {payload['dl2h_would_kill_trail']['pnl']})。时间刀仍贵。"
        )
    else:
        payload["verdict"] = (
            "追踪赢单在 2h 时几乎都已过 1%，误杀少。"
            "若再挖路径刀，须加更严条件（例如同期回撤），不是纯倒计时。"
        )

    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload["trail_long_hold2h"], ensure_ascii=False, indent=2), flush=True)
    print("dead:", json.dumps(payload["dead_long_hold2h_final_peak_lt_1pct"], ensure_ascii=False), flush=True)
    print("would_kill:", json.dumps(payload["dl2h_would_kill_trail"], ensure_ascii=False)[:500], flush=True)
    print("VERDICT:", payload["verdict"], flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
