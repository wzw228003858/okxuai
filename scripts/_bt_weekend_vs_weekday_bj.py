#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网最近似 · 近1年 · 北京时间 周末 vs 工作日盈亏。"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT_TXT = ROOT / "runs" / "bt_flows" / "weekend_vs_weekday_bj.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "weekend_vs_weekday_bj.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200
DAYS = 365
WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def session_budget(base_eq: float, hour: int, day: str, day_used: dict[str, float]) -> float:
    n_win = 2 if int(hour) == 0 else 1
    budget = max(0.0, float(base_eq) * FRAC) / float(n_win)
    if int(hour) == 1:
        leftover = max(0.0, float(base_eq) * FRAC - float(day_used.get(day) or 0.0))
        budget = min(budget, leftover)
    return budget


def main() -> int:
    deny = set(
        json.loads((ROOT / "runs" / "universe_wf_deny.json").read_text(encoding="utf-8"))[
            "instruments"
        ]
    )
    uni = [
        x["instId"]
        for x in json.loads((ROOT / "runs" / "universe_all_usdt_swap.json").read_text(encoding="utf-8"))[
            "instruments"
        ]
    ]
    panel = {}
    for i, inst in enumerate(uni, 1):
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
        if i % 100 == 0:
            print(f"  load {i}/{len(uni)} panel={len(panel)}", flush=True)
    print(f"panel={len(panel)} deny={len(deny)}", flush=True)

    legs = []
    for h in (0, 1):
        print(f"  snaps bj={h}…", flush=True)
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))

    now = datetime.now(BJ)
    t1 = int(now.timestamp() * 1000)
    t0 = int((now - timedelta(days=DAYS)).timestamp() * 1000)
    d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")

    wlegs = [x for x in legs if t0 <= x["ts"] < t1 and x["inst"] not in deny]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    # Fixed sizing — comparable per-session PnL (weekend vs weekday)
    recent: list[float] = []
    day_used: dict[str, float] = {}
    sess_rows: list[dict] = []

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        day = str(grp[0]["day"])
        hour = int(grp[0].get("bj_hour") or 0)
        # BJ calendar weekday from day string
        wd = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).weekday()
        is_we = wd >= 5
        if past5 is not None and past5 >= COOL:
            sess_rows.append(
                {
                    "day": day,
                    "hour": hour,
                    "weekday": wd,
                    "weekend": is_we,
                    "action": "cool_skip",
                    "pnl": 0.0,
                    "n_legs": len(grp),
                    "n_sl": n_sl,
                }
            )
            continue
        budget = session_budget(EQ0, hour, day, day_used)
        margin = budget / max(len(grp), 1)
        notional = margin * LEVER
        pnl = sum(notional * r - notional * FEE * 2 for r in rets)
        day_used[day] = float(day_used.get(day) or 0.0) + budget
        sess_rows.append(
            {
                "day": day,
                "hour": hour,
                "weekday": wd,
                "weekend": is_we,
                "action": "trade",
                "pnl": round(pnl, 4),
                "n_legs": len(grp),
                "n_sl": n_sl,
            }
        )

    def summarize(rows: list[dict], label: str) -> dict:
        trades = [r for r in rows if r["action"] == "trade"]
        skips = [r for r in rows if r["action"] == "cool_skip"]
        pnls = [float(r["pnl"]) for r in trades]
        wins = sum(1 for p in pnls if p > 0)
        losses = sum(1 for p in pnls if p < 0)
        days = sorted({r["day"] for r in trades})
        by_day: dict[str, float] = defaultdict(float)
        for r in trades:
            by_day[r["day"]] += float(r["pnl"])
        day_pnls = list(by_day.values())
        green_days = sum(1 for p in day_pnls if p > 0)
        return {
            "label": label,
            "n_sess_trade": len(trades),
            "n_cool_skip": len(skips),
            "n_days_traded": len(days),
            "pnl_sum": round(sum(pnls), 2),
            "pnl_avg_sess": round(sum(pnls) / len(pnls), 2) if pnls else 0.0,
            "win_sess": wins,
            "loss_sess": losses,
            "win_sess_pct": round(100.0 * wins / len(trades), 1) if trades else 0.0,
            "green_days": green_days,
            "red_days": len(day_pnls) - green_days,
            "pnl_avg_day": round(sum(day_pnls) / len(day_pnls), 2) if day_pnls else 0.0,
            "best_day": round(max(day_pnls), 2) if day_pnls else 0.0,
            "worst_day": round(min(day_pnls), 2) if day_pnls else 0.0,
        }

    we = summarize([r for r in sess_rows if r["weekend"]], "BJ周末(六日)")
    wd_ = summarize([r for r in sess_rows if not r["weekend"]], "BJ工作日(一至五)")
    by_wd = {
        WD[i]: summarize([r for r in sess_rows if r["weekday"] == i], WD[i]) for i in range(7)
    }

    # Per-calendar-day density: how many Sat/Sun vs Mon-Fri in window
    d0d = datetime.fromtimestamp(t0 / 1000, tz=BJ).date()
    d1d = datetime.fromtimestamp(t1 / 1000, tz=BJ).date()
    cal_we = cal_wd = 0
    cur = d0d
    while cur < d1d:
        if cur.weekday() >= 5:
            cal_we += 1
        else:
            cal_wd += 1
        cur += timedelta(days=1)

    lines = [
        "现网最近似 · 北京时间 周末 vs 工作日（近1年固定500仓位）",
        f"窗口 {d0} → {d1}",
        "规则: Top3→gate deny cool≥40%影子 5x SL10% H00÷2 H01÷1",
        f"日历天: 周末={cal_we} 工作日={cal_wd}",
        "",
        f"{'桶':<16} {'pnl合计':>10} {'日均pnl':>9} {'会话均':>9} "
        f"{'交易会话':>8} {'胜率%':>7} {'绿日':>5} {'红日':>5} {'冷却跳过':>8}",
    ]

    def fmt(s: dict) -> str:
        return (
            f"{s['label']:<16} {s['pnl_sum']:>+10.1f} {s['pnl_avg_day']:>+9.1f} "
            f"{s['pnl_avg_sess']:>+9.1f} {s['n_sess_trade']:>8d} {s['win_sess_pct']:>7.1f} "
            f"{s['green_days']:>5d} {s['red_days']:>5d} {s['n_cool_skip']:>8d}"
        )

    lines.append(fmt(we))
    lines.append(fmt(wd_))
    lines.append("")
    lines.append("=== 按北京星期 ===")
    for name in WD:
        lines.append(fmt(by_wd[name]))

    # Verdict
    we_day = we["pnl_avg_day"]
    wd_day = wd_["pnl_avg_day"]
    we_sess = we["pnl_avg_sess"]
    wd_sess = wd_["pnl_avg_sess"]
    if we["pnl_sum"] > wd_["pnl_sum"] and we_day > wd_day:
        verdict = "周末合计与日均都更好 → 周末偏赚多"
    elif we["pnl_sum"] < wd_["pnl_sum"] and we_day < wd_day:
        verdict = "周末合计与日均都更差 → 周末偏亏多/赚更少"
    elif we_day > wd_day:
        verdict = (
            f"周末日均更好({we_day:+.1f} vs {wd_day:+.1f})，"
            f"但工作日合计更大（交易日更多）"
        )
    elif we_day < wd_day:
        verdict = (
            f"周末日均更差({we_day:+.1f} vs {wd_day:+.1f})，"
            f"会话均 {we_sess:+.1f} vs {wd_sess:+.1f}"
        )
    else:
        verdict = "周末与工作日日均接近"

    lines.extend(
        [
            "",
            f"结论: {verdict}",
            f"周末会话均pnl={we_sess:+.1f}  工作日会话均pnl={wd_sess:+.1f}",
            f"周末总pnl={we['pnl_sum']:+.1f} ({we['n_days_traded']}交易日)  "
            f"工作日总pnl={wd_['pnl_sum']:+.1f} ({wd_['n_days_traded']}交易日)",
            "说明: 用固定本金会话盈亏比较边缘；复利会放大后期权重。",
        ]
    )

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(
        json.dumps(
            {
                "window": {"start": d0, "end": d1},
                "calendar": {"weekend_days": cal_we, "weekday_days": cal_wd},
                "weekend": we,
                "weekday": wd_,
                "by_weekday": by_wd,
                "verdict": verdict,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
