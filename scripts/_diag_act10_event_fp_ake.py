# -*- coding: utf-8 -*-
"""事件触发版 act 形状出场：用 ake 成交筛误杀（不重跑 BT）。

条件齐了就平（无固定 +10h 决定点）：
- 开仓后 2h 内出现软峰 [1%, 2%)
- 峰后满 1h，高点回到开仓 [-1%, +1%) → near
- 从未收盘收回峰；全程峰从未到 3%（到了作废）
- 某根已收盘 1m：收盘 ≤ launch60×1.002 且 rc≤−2% → 立刻平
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
OUT = FLOW / "F_diag_act10_event_fp_ake_jan25_sep26.json"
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
    # load 1m through actual exit (+1h pad)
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
    near = False
    near_ts = 0
    fire_ts = None
    fire_rc = None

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
            # 峰≥3% → trail 接管，本规则作废；峰≥2% 也不再是软峰形状
            if peak >= 0.02 - 1e-15:
                break
            if (
                peak_ts > t0m
                and tt >= peak_ts + HOUR
                and -0.01 - 1e-15 <= fav < 0.01 - 1e-15
            ):
                if not near:
                    near_ts = tt
                near = True
            soft_ok = (
                0.01 - 1e-15 <= peak < 0.02 - 1e-15
                and 0 <= peak_ts - t0m <= 2 * HOUR
            )
            if (
                soft_ok
                and near
                and not reclaim
                and c <= launch * 1.002 + 1e-12
                and rc <= -0.02 + 1e-15
            ):
                fire_ts = tt
                fire_rc = rc
                break
        tt += MIN

    if fire_ts is None:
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
        "fire_bj": bj(fire_ts),
        "fire_h": round((fire_ts - entry_ts) / HOUR, 2),
        "near_bj": bj(near_ts) if near_ts else None,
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
        trades = json.loads(tp.read_text(encoding="utf-8"))
        for t in trades:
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
                    "fire",
                    h["fire_bj"],
                    f"+{h['fire_h']}h",
                    "base",
                    h["base_reason"],
                    h["base_pnl"],
                    "->",
                    h["act_pnl"],
                    "d",
                    h["delta"],
                    "WIN" if h["win"] else "LOSE",
                )

    wins = [h for h in hits if h["win"]]
    loses = [h for h in hits if not h["win"]]
    summary = {
        "rule": "event_act_shape",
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


if __name__ == "__main__":
    main()
