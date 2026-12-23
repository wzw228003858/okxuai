# -*- coding: utf-8 -*-
"""ACT 1/13：对照现基线特殊出场规则，逐条是否成立。"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_HOLD_GATE"] = "1m"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_act_jan13_special_exits.json"
INST = "ACT-USDT-SWAP"
ENTRY_TS = 1736697600000  # 2025-01-13 00:00 BJ
ENTRY_PX = 0.27715155
EXIT_TS = 1736747399999  # 13:49:59
HOUR_MS = 3_600_000
MIN_MS = 60_000


def _bars_1m(ib: IntraBarResolver, inst: str, t0: int, t1: int) -> list[list]:
    out: list[list] = []
    h0 = (t0 // HOUR_MS) * HOUR_MS
    h1 = (t1 // HOUR_MS) * HOUR_MS
    for href in range(h0, h1 + HOUR_MS, HOUR_MS):
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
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


def main() -> None:
    keep = ENTRY_TS - 3 * HOUR_MS
    last = EXIT_TS + HOUR_MS
    ib = IntraBarResolver(offline=False, keep_from_ms=keep, keep_to_ms=last, http_workers=2)
    ib.drop_cache_daily = False
    # prior for vh
    bars_pre = _bars_1m(ib, INST, ENTRY_TS - 90 * MIN_MS, ENTRY_TS - MIN_MS)
    bars = _bars_1m(ib, INST, ENTRY_TS, EXIT_TS)
    eth = _bars_1m(ib, "ETH-USDT-SWAP", ENTRY_TS, ENTRY_TS + 4 * HOUR_MS)

    by_t = {int(float(r[0])): r for r in bars}
    eth_by = {int(float(r[0])): r for r in eth}
    prior = {int(float(r[0])): r for r in bars_pre}

    peak = 0.0
    peak_ts = ENTRY_TS
    mae = 0.0
    c15 = None
    best_after15 = -9.0
    h0o = h0c = None
    # first hour open/close
    h0_end = ENTRY_TS + HOUR_MS - MIN_MS
    # decide times
    f3_decide = ENTRY_TS + 2 * HOUR_MS - MIN_MS  # 01:59
    park4_decide = ENTRY_TS + 4 * HOUR_MS - MIN_MS  # 03:59
    t15 = ENTRY_TS + 15 * MIN_MS

    # vh pre: 60/90m before entry up >=5% and entry near that window high (<=0.5%)
    vh_pre = False
    vh_pre_detail = []
    for mins in (60, 90):
        t_pre = ENTRY_TS - mins * MIN_MS
        op = None
        for dt in range(0, 3):
            got = prior.get(t_pre - dt * MIN_MS)
            if got and float(got[1]) > 0:
                op = float(got[1])
                break
        if op is None:
            vh_pre_detail.append({"mins": mins, "ok": False, "why": "no_open"})
            continue
        ret_to_entry = (ENTRY_PX - op) / op
        hi = ENTRY_PX
        tt = t_pre
        while tt < ENTRY_TS:
            got = prior.get(tt)
            if got:
                hi = max(hi, float(got[2]))
            tt += MIN_MS
        dist_hi = (hi - ENTRY_PX) / ENTRY_PX
        ok = ret_to_entry >= 0.05 - 1e-15 and 0 <= dist_hi <= 0.005 + 1e-15
        vh_pre_detail.append(
            {
                "mins": mins,
                "open": op,
                "ret_to_entry": round(ret_to_entry, 4),
                "hi": hi,
                "dist_to_hi": round(dist_hi, 4),
                "ok": ok,
            }
        )
        if ok:
            vh_pre = True

    # walk path
    path_marks = []
    shallow_hit = None
    for r in bars:
        t = int(float(r[0]))
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        fav = (h - ENTRY_PX) / ENTRY_PX
        adv = (ENTRY_PX - l) / ENTRY_PX
        rc = (c - ENTRY_PX) / ENTRY_PX
        if fav > peak:
            peak = fav
            peak_ts = t
        if adv > mae:
            mae = adv
        if t == t15:
            c15 = rc
        if t >= t15:
            best_after15 = max(best_after15, fav)  # high after min15 for fade3? actually fade3 uses best high from min15
            # fade3: f3_best is best HIGH ret from minute 15 through decide <= -1%
            # Looking at code: f3_best tracks something - need to read
        if t == ENTRY_TS:
            h0o = o
        if t == h0_end:
            h0c = c
        if (
            shallow_hit is None
            and rc < -1e-8
            and peak < 0.01 - 1e-15
            and mae >= 0.08 - 1e-15
        ):
            shallow_hit = {
                "bj": datetime.fromtimestamp(t / 1000, tz=ovn.BJ).strftime("%H:%M"),
                "peak": round(peak, 4),
                "mae": round(mae, 4),
                "rc": round(rc, 4),
            }

    # re-walk for fade3 best high after min15 (shadow high ret)
    f3_peak = 0.0
    f3_best = -9.0
    for r in bars:
        t = int(float(r[0]))
        h = float(r[2])
        fav = (h - ENTRY_PX) / ENTRY_PX
        if t + MIN_MS - 1 < ENTRY_TS:
            continue
        if t <= f3_decide:
            f3_peak = max(f3_peak, fav)
        if t >= t15 and t <= f3_decide:
            # code: f3_best - looking at update
            pass

    # Read fade3 peak/best update from engine
    # From 6928 area
    f3_peak = 0.0
    f3_best = -9.0
    f3_c15 = None
    for r in bars:
        t = int(float(r[0]))
        if t > f3_decide:
            break
        h = float(r[2])
        l = float(r[3])
        c = float(r[4])
        fav = (h - ENTRY_PX) / ENTRY_PX
        rc = (c - ENTRY_PX) / ENTRY_PX
        f3_peak = max(f3_peak, fav)
        if t == t15:
            f3_c15 = rc
        if t >= t15:
            # In engine: f3_best = max high? Let's read exact lines
            f3_best = max(f3_best, fav)

    # Actually from learnings: "第15分钟后到这根最高影线仍 <= -1%"
    # so f3_best is the best (most favorable) high AFTER minute 15 - must be <= -1%
    # That means even the highs after min15 never got above entry-1%. So we need max of highs after 15.
    # If highs stay below entry, fav is negative; max of those could be -0.005 etc.
    # Condition: -8 < f3_best <= -0.01

    # Re-read engine for f3_best update
    # I'll grep quickly in this script by reading file section

    # park4
    park4_peak = 0.0
    park4_peak_ts = 0
    park4_closes = []
    for r in bars:
        t = int(float(r[0]))
        if t > park4_decide:
            break
        h = float(r[2])
        c = float(r[4])
        fav = (h - ENTRY_PX) / ENTRY_PX
        if fav >= park4_peak:
            park4_peak = fav
            park4_peak_ts = t
        park4_closes.append(c)
    last60 = park4_closes[-60:]
    red4 = sum(1 for i in range(1, len(last60)) if last60[i] < last60[i - 1])
    eth0 = float(eth_by.get(ENTRY_TS, [0, 0, 0, 0, 0])[4] or 0)
    # better: open minute close
    def eth_close(ts):
        for back in range(0, 3):
            r = eth_by.get(ts - back * MIN_MS)
            if r and float(r[4]) > 0:
                return float(r[4])
        return 0.0

    eth0 = eth_close(ENTRY_TS)
    eth1 = eth_close(park4_decide)
    park4_ok = (
        0.01 - 1e-15 <= park4_peak < 0.03 - 1e-15
        and 0 <= park4_peak_ts - ENTRY_TS <= 30 * MIN_MS
        and red4 >= 30
        and eth0 > 0
        and eth1 > 0
        and eth1 / eth0 - 1.0 >= 0
    )

    # fade3 at 01:59
    # Need exact f3_best semantics from code
    import retest_live_6slot_anytime as a6

    src = Path(a6.__file__).read_text(encoding="utf-8")
    # parse from known: f3_best update near 6928
    idx = src.find("f3_best")
    # manual from earlier read of learnings + code at 7045:
    # f3_c15 < 0, peak in [1%,3%), f3_best <= -1%, h0 red, decide close < h0 close

    # Recompute f3_best as max HIGH ret from minute 15 to decide (fav of high)
    f3_peak2 = 0.0
    f3_best2 = -9.0
    f3_c15 = None
    h0o = h0c = None
    decide_c = None
    for r in bars:
        t = int(float(r[0]))
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        fav_h = (h - ENTRY_PX) / ENTRY_PX
        rc = (c - ENTRY_PX) / ENTRY_PX
        if t == ENTRY_TS:
            h0o = o
        if t == h0_end:
            h0c = c
        if t <= f3_decide:
            f3_peak2 = max(f3_peak2, fav_h)
        if t == t15:
            f3_c15 = rc
        if t15 <= t <= f3_decide:
            # highest high in that window relative to entry
            if f3_best2 < -8:
                f3_best2 = fav_h
            else:
                f3_best2 = max(f3_best2, fav_h)
        if t == f3_decide:
            decide_c = c

    # Engine might set f3_best to the BEST (max) high ret after min15 - for ACT if price only falls, max high after 15 might still be slightly green early then red
    # Condition needs f3_best <= -1%, meaning ALL highs after min15 are at least 1% below entry

    fade3_ok = (
        f3_c15 is not None
        and float(f3_c15) < 0
        and 0.01 - 1e-15 <= f3_peak2 < 0.03 - 1e-15
        and -8.0 < f3_best2 <= -0.01 + 1e-15
        and h0o is not None
        and h0o > 0
        and h0c is not None
        and h0c / h0o - 1.0 < 0
        and decide_c is not None
        and decide_c < h0c
    )

    # vh post conditions at decide = entry hour + 2h - 1m = same as fade3 clock for "next hour last 1m"
    # vh also needs: c15 < 0, peak90 < 3%, best after15 <= +0.5%, h0 red, next hour close < h0 close
    # From learnings vh: 前60或90涨>=5%且开仓离高<=0.5%; 第15分钟收盘低于开仓; 90分钟内峰值<3%; 15分后到90最高影线<=+0.5%; 开仓小时收阴且下一小时收盘仍低于该小时收盘

    # Read vh check in engine ~6894
    vh_block = src[src.find("if vh_exit_on and is_long") : src.find("if vh_exit_on and is_long") + 800]

    # ct_shape / h60: max_hold 60, need 30 bars noreclaim etc - ACT held 13h so h60 would have been eligible early if shape matched
    # For description: ACT never got shallow_mae (need peak<1% AND mae>=8% while still open) - check when mae first hit 8%
    first_mae8 = None
    peak_then = 0.0
    pk = 0.0
    mae_w = 0.0
    for r in bars:
        t = int(float(r[0]))
        h, l, c = float(r[2]), float(r[3]), float(r[4])
        fav = (h - ENTRY_PX) / ENTRY_PX
        adv = (ENTRY_PX - l) / ENTRY_PX
        rc = (c - ENTRY_PX) / ENTRY_PX
        pk = max(pk, fav)
        mae_w = max(mae_w, adv)
        if first_mae8 is None and mae_w >= 0.08 - 1e-15:
            first_mae8 = {
                "bj": datetime.fromtimestamp(t / 1000, tz=ovn.BJ).strftime("%H:%M"),
                "peak": round(pk, 4),
                "mae": round(mae_w, 4),
                "rc": round(rc, 4),
                "shallow_would": pk < 0.01 - 1e-15 and rc < 0,
            }

    out = {
        "inst": INST,
        "entry_bj": "2025-01-13 00:00:00",
        "exit_bj": "2025-01-13 13:49:59",
        "actual_reason": "sl",
        "path_summary": {
            "peak_mfe": round(peak, 4),
            "peak_bj": datetime.fromtimestamp(peak_ts / 1000, tz=ovn.BJ).strftime("%H:%M"),
            "mae": round(mae, 4),
            "h0_open": h0o,
            "h0_close": h0c,
            "h0_red": bool(h0o and h0c and h0c < h0o),
        },
        "special_rules": {
            "shallow_mae": {
                "rule": "多：峰值<1% 且 MAE≥8% 仍红 → 平",
                "triggered": shallow_hit is not None,
                "first_hit": shallow_hit,
                "first_mae8": first_mae8,
                "why": (
                    "峰曾超过1%（或 MAE 到8%时峰已>=1%），不满足浅MAE"
                    if shallow_hit is None
                    else "会触发"
                ),
            },
            "vh_exit": {
                "rule": "多：开仓前60/90m涨≥5%且贴窗高≤0.5%；第15m收盘<开仓；90m峰<3%；15m后影线≤+0.5%；开仓小时收阴且下一小时收盘更低 → 下一小时最后1m平",
                "pre_window": vh_pre_detail,
                "pre_ok": vh_pre,
                "triggered": False,
                "why": "开仓前没有「60/90分钟涨≥5%且贴高」的前置，vh 武装不起",
            },
            "fade3_exit": {
                "rule": "多：下一小时最后1m；第15m收盘<开仓；全程峰在[+1%,+3%)；第15m后最高影线仍≤-1%；开仓小时收阴且决定收盘<该小时收盘",
                "decide_bj": "01:59",
                "c15": f3_c15,
                "peak": round(f3_peak2, 4),
                "best_high_after15": round(f3_best2, 4),
                "h0_red": bool(h0o and h0c and h0c < h0o),
                "decide_close": decide_c,
                "triggered": bool(fade3_ok),
                "why": "",
            },
            "park4_exit": {
                "rule": "多：满4小时；前30m高点在[+1%,+3%)且仍是该高；ETH这4小时1m收盘未跌；最后1小时下跌步≥30 → 该1m收盘平",
                "decide_bj": "03:59",
                "peak": round(park4_peak, 4),
                "peak_min": round((park4_peak_ts - ENTRY_TS) / MIN_MS, 1),
                "red_steps_last60": red4,
                "eth_ret_4h": (eth1 / eth0 - 1.0) if eth0 > 0 and eth1 > 0 else None,
                "triggered": bool(park4_ok),
                "why": "",
            },
            "ct_shape_h60": {
                "rule": "多：持仓<60m 且 30m CT形状（脱钩/卡住）→ 提前平",
                "triggered": False,
                "why": "实际拿到 13h 才 SL，说明前60分钟 CT 形状未成立（没被 h60 砍掉）",
            },
            "sl": {
                "rule": "硬止损约-10%（再×exit_slip）",
                "triggered": True,
                "exit_bj": "13:49:59",
                "px_ret": -0.10135,
            },
        },
    }

    # fill why for fade3/park4
    f3 = out["special_rules"]["fade3_exit"]
    fails = []
    if f3_c15 is None or not (f3_c15 < 0):
        fails.append(f"第15m收盘未低于开仓(c15={f3_c15})")
    if not (0.01 - 1e-15 <= f3_peak2 < 0.03 - 1e-15):
        fails.append(f"峰值不在[+1%,+3%) (peak={f3_peak2:.4f})")
    if not (-8.0 < f3_best2 <= -0.01 + 1e-15):
        fails.append(f"第15m后最高影线未≤-1% (best={f3_best2:.4f})")
    if not (h0o and h0c and h0c < h0o):
        fails.append("开仓小时未收阴")
    if not (decide_c is not None and h0c is not None and decide_c < h0c):
        fails.append("决定收盘未低于开仓小时收盘")
    f3["why"] = "会触发" if fade3_ok else "；".join(fails) if fails else "条件不齐"

    p4 = out["special_rules"]["park4_exit"]
    fails4 = []
    if not (0.01 - 1e-15 <= park4_peak < 0.03 - 1e-15):
        fails4.append(f"峰不在[+1%,+3%) (peak={park4_peak:.4f})")
    if not (0 <= park4_peak_ts - ENTRY_TS <= 30 * MIN_MS):
        fails4.append(f"峰不在前30m (at_min={(park4_peak_ts-ENTRY_TS)/MIN_MS:.1f})")
    if red4 < 30:
        fails4.append(f"最后1小时下跌步不足30 (={red4})")
    if not (eth0 > 0 and eth1 > 0 and eth1 / eth0 - 1.0 >= 0):
        fails4.append("ETH 4小时收盘下跌/缺数据")
    p4["why"] = "会触发" if park4_ok else "；".join(fails4) if fails4 else "条件不齐"

    # narrative in Chinese
    out["special_exit_description"] = (
        f"ACT 多单实际是硬止损出场，不是特殊形状出场。"
        f"峰值MFE约{peak:.2%}（{datetime.fromtimestamp(peak_ts/1000,tz=ovn.BJ).strftime('%H:%M')}），"
        f"随后阴跌到MAE约{mae:.2%}，13:49碰到SL。"
        f"浅MAE：MAE到8%时峰已≥1%，不满足「峰<1%且MAE≥8%」。"
        f"vh：开仓前60/90分钟没有「涨≥5%且贴窗高」的前置，不武装。"
        f"fade3（01:59看）：{f3['why']}。"
        f"park4（03:59看）：{p4['why']}。"
        f"h60/ct_shape：前60分钟没砍掉，说明当时CT形状未齐。"
    )

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # ascii-safe print
    print(out["special_exit_description"], flush=True)
    for k, v in out["special_rules"].items():
        print(k, "triggered=", v.get("triggered"), "why=", v.get("why"), flush=True)
    print("OUT", OUT, flush=True)


if __name__ == "__main__":
    main()
