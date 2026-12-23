# -*- coding: utf-8 -*-
"""对照事件版命中：阴跌过程特征（ACT 类 vs 误杀赢单）。"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
SRC = FLOW / "F_diag_act10_event_fp_ake_jan25_sep26.json"
OUT = FLOW / "F_diag_act10_grind_process.json"
HOUR = 3_600_000
MIN = 60_000


def load_trade(lab: str, inst: str, entry_bj: str) -> dict | None:
    tp = FLOW / f"F_trades_A_bj01_sm_slv06_ake_{lab}.json"
    for t in json.loads(tp.read_text(encoding="utf-8")):
        if t.get("inst") == inst and t.get("entry_bj") == entry_bj:
            return t
    return None


def bj(ts: int | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts / 1000, tz=ovn.BJ).strftime("%m-%d %H:%M")


def path_feats(ib: IntraBarResolver, lab: str, h: dict) -> dict | None:
    t = load_trade(lab, h["inst"], h["entry_bj"])
    if not t:
        return None
    entry_ts = int(t["entry_ts"])
    entry = float(t["entry_px"])
    inst = str(t["inst"])
    exit_ts = int(t["exit_ts"])
    t0m = (entry_ts // MIN) * MIN
    bars: list = []
    for href in range(t0m - HOUR, max(exit_ts, t0m + 12 * HOUR) + 2 * HOUR, HOUR):
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        bars.extend(chunk)
    by = {int(float(r[0])): r for r in bars}
    t_pre = entry_ts - 60 * MIN
    launch = None
    for d in range(0, 3):
        r = by.get(t_pre - d * MIN)
        if r and float(r[1]) > 0:
            launch = float(r[1])
            break
    if not launch:
        return None

    peak = 0.0
    peak_ts = t0m
    reclaim = False
    near_ts = None
    # grind phase1: peak → first near
    # grind phase2: near → fire (or first under-launch+rc-2%)
    fire_ts = None
    fire_rc = None
    tt = t0m
    while tt <= exit_ts:
        r = by.get(tt)
        if not r or tt + 59_999 < entry_ts:
            tt += MIN
            continue
        hi, c = float(r[2]), float(r[4])
        fav = hi / entry - 1.0
        rc = c / entry - 1.0
        if fav > peak + 1e-15:
            peak, peak_ts, reclaim = fav, tt, False
        elif peak_ts > t0m and tt > peak_ts and rc >= peak - 1e-15:
            reclaim = True
        if peak >= 0.02 - 1e-15:
            break
        if (
            near_ts is None
            and peak_ts > t0m
            and tt >= peak_ts + HOUR
            and -0.01 - 1e-15 <= fav < 0.01 - 1e-15
        ):
            near_ts = tt
        soft_ok = (
            0.01 - 1e-15 <= peak < 0.02 - 1e-15
            and 0 <= peak_ts - t0m <= 2 * HOUR
        )
        if (
            fire_ts is None
            and soft_ok
            and near_ts is not None
            and not reclaim
            and c <= launch * 1.002 + 1e-12
            and rc <= -0.02 + 1e-15
        ):
            fire_ts = tt
            fire_rc = rc
            break
        tt += MIN
    if fire_ts is None or near_ts is None:
        return None

    def seg(a: int, b: int) -> dict:
        closes = []
        red = 0
        n = 0
        min_rc = 0.0
        max_rc = -9.0
        net = None
        tt2 = a
        prev = None
        while tt2 <= b:
            r = by.get(tt2)
            if r:
                c = float(r[4])
                rc = c / entry - 1.0
                closes.append(c)
                n += 1
                if rc < min_rc:
                    min_rc = rc
                if rc > max_rc:
                    max_rc = rc
                if prev is not None and c < prev:
                    red += 1
                prev = c
            tt2 += MIN
        if len(closes) >= 2 and closes[0] > 0:
            net = closes[-1] / closes[0] - 1.0
        return {
            "mins": n,
            "red": red,
            "red_frac": round(red / max(n - 1, 1), 3),
            "net": None if net is None else round(net, 4),
            "min_rc": round(min_rc, 4),
            "max_rc": round(max_rc, 4),
        }

    # phase A: after peak+1h to near (should be 阴跌 into bounce)
    a0 = peak_ts + HOUR
    a1 = near_ts
    # phase B: near to fire (再阴跌)
    b0 = near_ts
    b1 = fire_ts
    # also first 4h after entry overall grind
    g4 = seg(t0m, min(t0m + 4 * HOUR, fire_ts))
    # deep before near: did we grind below -2% before bounce?
    deep_before_near = 0.0
    tt2 = t0m
    while tt2 < near_ts:
        r = by.get(tt2)
        if r and tt2 + 59_999 >= entry_ts:
            rc = float(r[4]) / entry - 1.0
            if rc < deep_before_near:
                deep_before_near = rc
        tt2 += MIN

    # bounce quality: near high fav, then did we go green after near before fire?
    post_near_max_rc = -9.0
    tt2 = near_ts
    while tt2 <= fire_ts:
        r = by.get(tt2)
        if r:
            rc = float(r[4]) / entry - 1.0
            if rc > post_near_max_rc:
                post_near_max_rc = rc
        tt2 += MIN

    pa = seg(a0, a1) if a1 > a0 else None
    pb = seg(b0, b1)
    return {
        "tag": "WIN" if h["win"] else "LOSE",
        "lab": lab,
        "inst": inst.split("-")[0],
        "base_pnl": h["base_pnl"],
        "delta": h["delta"],
        "peak": round(peak, 4),
        "peak_bj": bj(peak_ts),
        "near_bj": bj(near_ts),
        "fire_bj": bj(fire_ts),
        "peak_to_near_h": round((near_ts - peak_ts) / HOUR, 2),
        "near_to_fire_h": round((fire_ts - near_ts) / HOUR, 2),
        "fire_h": round((fire_ts - entry_ts) / HOUR, 2),
        "deep_before_near": round(deep_before_near, 4),
        "post_near_max_rc": round(post_near_max_rc, 4),
        "phase_to_near": pa,
        "phase_near_to_fire": pb,
        "grind4h": g4,
        "fire_rc": round(float(fire_rc), 4),
    }


def avg(rows: list[dict], key: str):
    xs = []
    for r in rows:
        v = r
        for k in key.split("."):
            if v is None:
                break
            v = v.get(k) if isinstance(v, dict) else None
        if isinstance(v, (int, float)):
            xs.append(float(v))
    if not xs:
        return None
    return round(sum(xs) / len(xs), 4)


def main() -> None:
    hits = json.loads(SRC.read_text(encoding="utf-8"))["all_hits"]
    keep_ms = ovn._ms("2025-01-01") - 3 * HOUR
    last_ms = ovn._ms("2026-10-01")
    ib = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, keep_to_ms=last_ms, http_workers=4
    )
    ib.drop_cache_daily = False
    rows = []
    for h in hits:
        f = path_feats(ib, h["lab"], h)
        if f:
            rows.append(f)
            print(
                f["tag"],
                f["lab"],
                f["inst"],
                "p2n",
                f["peak_to_near_h"],
                "n2f",
                f["near_to_fire_h"],
                "deep0",
                f["deep_before_near"],
                "pn_max",
                f["post_near_max_rc"],
                "to_near_red",
                (f["phase_to_near"] or {}).get("red_frac"),
                "n2f_red",
                f["phase_near_to_fire"]["red_frac"],
                "n2f_net",
                f["phase_near_to_fire"]["net"],
            )

    wins = [r for r in rows if r["tag"] == "WIN"]
    loses = [r for r in rows if r["tag"] == "LOSE"]
    keys = [
        "peak_to_near_h",
        "near_to_fire_h",
        "fire_h",
        "deep_before_near",
        "post_near_max_rc",
        "phase_to_near.red_frac",
        "phase_to_near.net",
        "phase_to_near.min_rc",
        "phase_near_to_fire.red_frac",
        "phase_near_to_fire.net",
        "phase_near_to_fire.mins",
        "grind4h.red_frac",
        "grind4h.net",
    ]
    summary = {
        "n_win": len(wins),
        "n_lose": len(loses),
        "win_avg": {k: avg(wins, k) for k in keys},
        "lose_avg": {k: avg(loses, k) for k in keys},
        "act": next((r for r in rows if r["inst"] == "ACT"), None),
        "rows": rows,
    }
    # proposed separators: long grind before near + re-grind after near
    for thr_p2n, thr_n2f, thr_deep, thr_red in [
        (3.0, 1.0, -0.02, 0.55),
        (4.0, 1.5, -0.025, 0.55),
        (5.0, 2.0, -0.03, 0.55),
        (3.0, 2.0, -0.02, 0.52),
        (4.0, 1.0, -0.02, 0.55),
    ]:
        def ok(r):
            pa = r.get("phase_to_near") or {}
            pb = r["phase_near_to_fire"]
            return (
                r["peak_to_near_h"] >= thr_p2n
                and r["near_to_fire_h"] >= thr_n2f
                and r["deep_before_near"] <= thr_deep + 1e-15
                and float(pa.get("red_frac") or 0) >= thr_red
                and float(pb.get("red_frac") or 0) >= thr_red
            )

        ww = sum(1 for r in wins if ok(r))
        ll = sum(1 for r in loses if ok(r))
        act_ok = ok(summary["act"]) if summary["act"] else None
        summary.setdefault("gates", []).append(
            {
                "p2n": thr_p2n,
                "n2f": thr_n2f,
                "deep": thr_deep,
                "red": thr_red,
                "win_pass": ww,
                "lose_pass": ll,
                "act": act_ok,
            }
        )
        print(
            "GATE",
            thr_p2n,
            thr_n2f,
            thr_deep,
            thr_red,
            "win",
            ww,
            "lose",
            ll,
            "act",
            act_ok,
        )

    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("OUT", OUT)
    print("win_avg", summary["win_avg"])
    print("lose_avg", summary["lose_avg"])
    if summary["act"]:
        a = summary["act"]
        print(
            "ACT",
            "p2n",
            a["peak_to_near_h"],
            "n2f",
            a["near_to_fire_h"],
            "deep",
            a["deep_before_near"],
            "to_near",
            a["phase_to_near"],
            "n2f",
            a["phase_near_to_fire"],
        )


if __name__ == "__main__":
    main()
