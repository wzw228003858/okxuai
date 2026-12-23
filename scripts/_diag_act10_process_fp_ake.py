# -*- coding: utf-8 -*-
"""过程版 act 形状：阴跌 → 反抽开仓附近 → 再阴跌 → 跌破起涨才平。

near 不再取「峰后第一次擦边」，必须先阴跌到位再认反抽。
"""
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
OUT = FLOW / "F_diag_act10_process_fp_ake_b2_70_jan25_sep26.json"
MONTHS = [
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
HOUR = 3_600_000
MIN = 60_000
SLIP = 0.0015

# 阴跌门槛（过程）
GRIND_MIN_H = 4.0  # 峰后至少阴跌这么久才允许认反抽
GRIND_DEEP = -0.02  # 反抽前收盘最深至少到 −2%
BELOW2_MIN = 70  # 反抽前收盘≤−2% 至少这么多根 1m
REGRIND_MIN_H = 1.0  # 反抽后再阴跌至少 1h 才允许触发
REGRIND_RED = 0.52  # 再阴跌段红分占比


def bj(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, tz=ovn.BJ).strftime("%Y-%m-%d %H:%M:%S")


def _fire(ib: IntraBarResolver, t: dict, lab: str) -> dict | None:
    if str(t.get("side") or "") != "long":
        return None
    entry_ts = int(t["entry_ts"])
    exit_ts = int(t["exit_ts"])
    entry = float(t["entry_px"])
    inst = str(t["inst"])
    margin = float(t.get("margin") or 0)
    if entry <= 0 or exit_ts <= entry_ts:
        return None
    t0m = (entry_ts // MIN) * MIN
    bars: list = []
    for href in range(t0m - HOUR, exit_ts + 2 * HOUR, HOUR):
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
    deep = 0.0
    below2 = 0
    near_ts = None
    fire_ts = None
    fire_rc = None
    # regrind stats after near
    re_red = 0
    re_n = 0
    re_prev = None

    tt = t0m
    while tt <= exit_ts:
        r = by.get(tt)
        if r and tt + 59_999 >= entry_ts:
            h, c = float(r[2]), float(r[4])
            fav = h / entry - 1.0
            rc = c / entry - 1.0
            if fav > peak + 1e-15:
                peak, peak_ts, reclaim = fav, tt, False
            elif peak_ts > t0m and tt > peak_ts and rc >= peak - 1e-15:
                reclaim = True
            if peak >= 0.02 - 1e-15:
                break
            if rc < deep:
                deep = rc
            if near_ts is None and rc <= -0.02 + 1e-15:
                below2 += 1

            soft_ok = (
                0.01 - 1e-15 <= peak < 0.02 - 1e-15
                and 0 <= peak_ts - t0m <= 2 * HOUR
            )
            # 反抽：峰后已阴跌够久+够深+below−2%够多根，高点才回到开仓附近
            if (
                near_ts is None
                and soft_ok
                and peak_ts > t0m
                and tt >= peak_ts + int(GRIND_MIN_H * HOUR)
                and deep <= GRIND_DEEP + 1e-15
                and below2 >= BELOW2_MIN
                and -0.01 - 1e-15 <= fav < 0.01 - 1e-15
            ):
                near_ts = tt
                re_red = 0
                re_n = 0
                re_prev = None

            if near_ts is not None and tt > near_ts:
                re_n += 1
                if re_prev is not None and c < re_prev:
                    re_red += 1
                re_prev = c
                re_h = (tt - near_ts) / HOUR
                re_frac = re_red / max(re_n - 1, 1) if re_n > 1 else 0.0
                if (
                    soft_ok
                    and not reclaim
                    and re_h >= REGRIND_MIN_H - 1e-15
                    and re_frac >= REGRIND_RED - 1e-15
                    and c <= launch * 1.002 + 1e-12
                    and rc <= -0.02 + 1e-15
                ):
                    fire_ts = tt
                    fire_rc = rc
                    break
        tt += MIN

    if fire_ts is None or near_ts is None:
        return None

    ret = (1.0 + float(fire_rc)) * (1.0 - SLIP) - 1.0
    notional = margin * 5.0
    b_ret = float(t.get("px_ret") or 0)
    b_pnl = float(t.get("pnl") or 0)
    fee_drag = (b_pnl - notional * b_ret) if notional > 0 else 0.0
    act_pnl = notional * ret + fee_drag
    return {
        "lab": lab,
        "inst": inst,
        "entry_bj": t.get("entry_bj"),
        "exit_bj": t.get("exit_bj"),
        "near_bj": bj(near_ts),
        "fire_bj": bj(fire_ts),
        "fire_h": round((fire_ts - entry_ts) / HOUR, 2),
        "peak_to_near_h": round((near_ts - peak_ts) / HOUR, 2),
        "near_to_fire_h": round((fire_ts - near_ts) / HOUR, 2),
        "deep_before_near": round(deep, 4),
        "below2_before_near": below2,
        "peak_at_fire": round(peak, 4),
        "base_reason": t.get("reason"),
        "base_pnl": round(b_pnl, 1),
        "act_pnl": round(act_pnl, 1),
        "delta": round(act_pnl - b_pnl, 1),
        "hold_h": t.get("hold_h"),
        "win": b_pnl > 0,
    }


def main() -> None:
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    ib = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, keep_to_ms=last_ms + HOUR, http_workers=4
    )
    ib.drop_cache_daily = False

    hits: list[dict] = []
    n_long = 0
    for lab in MONTHS:
        tp = FLOW / f"F_trades_A_bj01_sm_slv06_ake_{lab}.json"
        if not tp.exists():
            print("MISS", lab)
            continue
        for t in json.loads(tp.read_text(encoding="utf-8")):
            if str(t.get("side") or "") != "long":
                continue
            n_long += 1
            h = _fire(ib, t, lab)
            if h:
                hits.append(h)
                print(
                    "HIT",
                    lab,
                    h["inst"].split("-")[0],
                    "b2",
                    h["below2_before_near"],
                    "near",
                    h["near_bj"],
                    "fire",
                    h["fire_bj"],
                    f"+{h['fire_h']}h",
                    "base",
                    h["base_reason"],
                    h["base_pnl"],
                    "->",
                    h["act_pnl"],
                    "WIN" if h["win"] else "LOSE",
                )

    wins = [h for h in hits if h["win"]]
    loses = [h for h in hits if not h["win"]]
    summary = {
        "rule": "process_yin_die_bounce_regrind",
        "params": {
            "grind_min_h": GRIND_MIN_H,
            "grind_deep": GRIND_DEEP,
            "below2_min": BELOW2_MIN,
            "regrind_min_h": REGRIND_MIN_H,
            "regrind_red": REGRIND_RED,
        },
        "n_long_scanned": n_long,
        "n_hit": len(hits),
        "n_win_cut": len(wins),
        "n_lose_cut": len(loses),
        "sum_delta": round(sum(h["delta"] for h in hits), 1),
        "sum_delta_win": round(sum(h["delta"] for h in wins), 1),
        "sum_delta_lose": round(sum(h["delta"] for h in loses), 1),
        "winner_hits": wins,
        "loser_hits": sorted(loses, key=lambda x: x["delta"], reverse=True),
        "all_hits": hits,
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        "OUT",
        OUT,
        "hit",
        len(hits),
        "WIN_CUT",
        len(wins),
        "LOSE_CUT",
        len(loses),
        "sum_d",
        summary["sum_delta"],
        "win_d",
        summary["sum_delta_win"],
    )
    for h in wins:
        print(
            "  WIN",
            h["lab"],
            h["inst"].split("-")[0],
            h["near_bj"],
            "->",
            h["fire_bj"],
            h["base_pnl"],
            "d",
            h["delta"],
        )


if __name__ == "__main__":
    main()
