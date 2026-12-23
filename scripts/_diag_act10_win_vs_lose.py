# -*- coding: utf-8 -*-
"""对照 act10 误杀赢单 vs 该砍亏单路径特征。"""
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
SRC = FLOW / "F_diag_act10_fp_ake_trades_jan25_sep26.json"
OUT = FLOW / "F_diag_act10_win_vs_lose.json"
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


def feats(ib: IntraBarResolver, lab: str, h: dict) -> dict | None:
    t = load_trade(lab, h["inst"], h["entry_bj"])
    if not t:
        return None
    entry_ts = int(t["entry_ts"])
    entry = float(t["entry_px"])
    inst = str(t["inst"])
    exit_ts = int(t["exit_ts"])
    t0m = (entry_ts // MIN) * MIN
    decide = t0m + 10 * HOUR - MIN
    bars: list = []
    for href in range(t0m - HOUR, max(exit_ts, decide) + 2 * HOUR, HOUR):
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
    peak = 0.0
    peak_ts = t0m
    near_ts = None
    near_fav = None
    bounce_n = 0
    deep_rc = 0.0
    mae = 0.0
    tt = t0m
    while tt <= decide:
        r = by.get(tt)
        if r and tt + 59_999 >= entry_ts:
            h_, l, c = float(r[2]), float(r[3]), float(r[4])
            fav = h_ / entry - 1.0
            adv = (entry - l) / entry
            rc = c / entry - 1.0
            if fav > peak + 1e-15:
                peak, peak_ts = fav, tt
            if adv > mae:
                mae = adv
            if rc < deep_rc:
                deep_rc = rc
            if (
                peak_ts > t0m
                and tt >= peak_ts + HOUR
                and -0.01 - 1e-15 <= fav < 0.01 - 1e-15
            ):
                bounce_n += 1
                if near_ts is None:
                    near_ts, near_fav = tt, fav
        tt += MIN
    if decide not in by or not launch:
        return None
    dc = float(by[decide][4])
    drc = dc / entry - 1.0
    closes = []
    for i in range(59, -1, -1):
        r = by.get(decide - i * MIN)
        if r:
            closes.append(float(r[4]))
    red60 = sum(1 for i in range(1, len(closes)) if closes[i] < closes[i - 1])
    # after decide until actual exit
    post_peak = peak
    post_max_rc = drc
    post_min_rc = drc
    armed_ts = None
    tt = decide
    while tt <= exit_ts:
        r = by.get(tt)
        if r:
            h_, c = float(r[2]), float(r[4])
            fav = h_ / entry - 1.0
            rc = c / entry - 1.0
            if fav > post_peak:
                post_peak = fav
            if rc > post_max_rc:
                post_max_rc = rc
            if rc < post_min_rc:
                post_min_rc = rc
            if armed_ts is None and fav >= 0.03 - 1e-15:
                armed_ts = tt
        tt += MIN
    # last 2h before decide: net / red
    last2 = []
    for i in range(120):
        r = by.get(decide - (119 - i) * MIN)
        if r:
            last2.append(float(r[4]))
    red120 = sum(1 for i in range(1, len(last2)) if last2[i] < last2[i - 1])
    net2 = (last2[-1] / last2[0] - 1.0) if len(last2) >= 2 and last2[0] > 0 else None
    return {
        "tag": "WIN" if h["win"] else "LOSE",
        "lab": lab,
        "inst": inst.split("-")[0],
        "base_reason": h["base_reason"],
        "base_pnl": h["base_pnl"],
        "act10_pnl": h["act10_pnl"],
        "delta": h["delta"],
        "peak": round(peak, 4),
        "peak_min": round((peak_ts - t0m) / MIN, 1),
        "near_bj": bj(near_ts),
        "near_fav": None if near_fav is None else round(near_fav, 4),
        "bounce_n": bounce_n,
        "peak_to_near_h": (
            round((near_ts - peak_ts) / HOUR, 2) if near_ts else None
        ),
        "near_to_decide_h": (
            round((decide - near_ts) / HOUR, 2) if near_ts else None
        ),
        "deep_rc10": round(deep_rc, 4),
        "mae10": round(mae, 4),
        "drc": round(drc, 4),
        "vs_launch": round((dc - launch) / launch, 4),
        "red60": red60,
        "red120": red120,
        "net2h": None if net2 is None else round(net2, 4),
        "post_max_rc": round(post_max_rc, 4),
        "post_min_rc": round(post_min_rc, 4),
        "post_peak": round(post_peak, 4),
        "armed_later": post_peak >= 0.03 - 1e-15,
        "armed_bj": bj(armed_ts),
        "exit_bj": t.get("exit_bj"),
        "hold_h": t.get("hold_h"),
    }


def main() -> None:
    hits = json.loads(SRC.read_text(encoding="utf-8"))
    rows = hits["winner_hits"] + hits["loser_hits"]
    keep_ms = ovn._ms("2025-01-01") - 3 * HOUR
    last_ms = ovn._ms("2026-10-01")
    ib = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, keep_to_ms=last_ms, http_workers=4
    )
    ib.drop_cache_daily = False
    out_rows = []
    for h in rows:
        f = feats(ib, h["lab"], h)
        if f:
            out_rows.append(f)
            print(
                f["tag"],
                f["lab"],
                f["inst"],
                "peak",
                f["peak"],
                "near",
                f["near_bj"],
                "bounce_n",
                f["bounce_n"],
                "deep",
                f["deep_rc10"],
                "drc",
                f["drc"],
                "red60",
                f["red60"],
                "post_peak",
                f["post_peak"],
                "armed",
                f["armed_later"],
                "pnl",
                f["base_pnl"],
                flush=True,
            )

    wins = [r for r in out_rows if r["tag"] == "WIN"]
    loses = [r for r in out_rows if r["tag"] == "LOSE"]

    def avg(xs, k):
        v = [float(x[k]) for x in xs if x.get(k) is not None]
        return round(sum(v) / len(v), 4) if v else None

    summary = {
        "n_win": len(wins),
        "n_lose": len(loses),
        "win_avg": {
            k: avg(wins, k)
            for k in (
                "peak",
                "bounce_n",
                "deep_rc10",
                "mae10",
                "drc",
                "vs_launch",
                "red60",
                "red120",
                "net2h",
                "post_peak",
                "peak_to_near_h",
                "near_to_decide_h",
            )
        },
        "lose_avg": {
            k: avg(loses, k)
            for k in (
                "peak",
                "bounce_n",
                "deep_rc10",
                "mae10",
                "drc",
                "vs_launch",
                "red60",
                "red120",
                "net2h",
                "post_peak",
                "peak_to_near_h",
                "near_to_decide_h",
            )
        },
        "win_armed_later": sum(1 for x in wins if x["armed_later"]),
        "lose_armed_later": sum(1 for x in loses if x["armed_later"]),
        "rows": out_rows,
    }
    # candidate separators
    cands = []
    for r in out_rows:
        # decide still not too deep?
        cands.append(
            {
                "inst": r["inst"],
                "tag": r["tag"],
                "drc_gt_-4pct": r["drc"] > -0.04,
                "mae_lt_6pct": r["mae10"] < 0.06,
                "red60_lt_30": r["red60"] < 30,
                "bounce_n_lt_30": r["bounce_n"] < 30,
                "near_to_decide_lt_4h": (r["near_to_decide_h"] or 99) < 4,
                "armed_later": r["armed_later"],
            }
        )
    summary["separator_flags"] = cands
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("OUT", OUT, flush=True)
    print("win_avg", summary["win_avg"], flush=True)
    print("lose_avg", summary["lose_avg"], flush=True)
    print(
        "armed_later win/lose",
        summary["win_armed_later"],
        summary["lose_armed_later"],
        flush=True,
    )


if __name__ == "__main__":
    main()
