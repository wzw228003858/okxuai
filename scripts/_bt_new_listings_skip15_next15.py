#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""New listings: skip first 15d, measure BT in next 15d (age 15–30d after listTime)."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import _bt_screen_profitable_coins_1y as s  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
UNI = ROOT / "runs" / "universe_all_usdt_swap.json"
OUT = ROOT / "runs" / "bt_flows" / "new_listings_skip15_next15_bt.json"
TXT = ROOT / "runs" / "bt_flows" / "new_listings_skip15_next15_bt.txt"

SKIP_D = 15
NEXT_D = 15  # window = [list+15d, list+30d)
SL = 0.10
MARGIN = 50.0
LEVER = 5.0
FEE = 0.0005


def _market_ret(candles: list, t0: int, t1: int) -> dict | None:
    rows = [r for r in candles if t0 <= int(r[0]) <= t1]
    if len(rows) < 2:
        return None
    o = float(rows[0][1] or 0)
    c = float(rows[-1][4] or 0)
    if o <= 0 or c <= 0:
        return None
    return {
        "ret_pct": round((c / o - 1.0) * 100, 3),
        "bars": len(rows),
    }


def _leg_stats(legs: list[dict]) -> dict:
    if not legs:
        return {
            "n": 0,
            "n_win": 0,
            "n_sl": 0,
            "avg_ret_pct": None,
            "win_pct": None,
            "sl_pct": None,
            "pnl_fixed": 0.0,
        }
    notional = MARGIN * LEVER
    sum_ret = 0.0
    n_win = n_sl = 0
    pnl = 0.0
    for x in legs:
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        ret = max(-0.25, min(0.25, ret))
        sum_ret += ret
        n_sl += int(reason == "sl")
        leg_pnl = notional * ret - notional * FEE * 2
        pnl += leg_pnl
        if leg_pnl > 0:
            n_win += 1
    n = len(legs)
    return {
        "n": n,
        "n_win": n_win,
        "n_sl": n_sl,
        "avg_ret_pct": round(sum_ret / n * 100, 3),
        "win_pct": round(n_win / n * 100, 1),
        "sl_pct": round(n_sl / n * 100, 1),
        "pnl_fixed": round(pnl, 2),
    }


def main() -> int:
    now = datetime.now(BJ)
    now_ms = int(now.timestamp() * 1000)
    # Need listTime old enough that 15–30d window can exist
    listed_after = int((now - timedelta(days=365)).timestamp() * 1000)

    items = json.loads(UNI.read_text(encoding="utf-8")).get("instruments") or []
    news = []
    for it in items:
        inst = str(it.get("instId") or "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        lt = int(it.get("listTime") or 0)
        if lt >= listed_after and lt > 0:
            news.append((inst, lt))
    news.sort(key=lambda x: x[1], reverse=True)

    panel = s.load_panel(s.all_universe())
    legs = s.build_legs(panel)
    by_inst: dict[str, list] = defaultdict(list)
    for x in legs:
        by_inst[str(x["inst"])].append(x)

    DAY = 86400000
    rows = []
    for inst, lt in news:
        t0 = lt + SKIP_D * DAY
        t1 = lt + (SKIP_D + NEXT_D) * DAY
        # only count if window has started
        if t0 >= now_ms:
            status = "too_new_skip_window_not_started"
            win_legs = []
            mkt = None
        else:
            status = "ok"
            t1_eff = min(t1, now_ms)
            win_legs = [
                x for x in by_inst.get(inst, []) if t0 <= int(x["ts"]) < t1_eff
            ]
            candles = load_stored_candles(inst, "1H")
            mkt = _market_ret(candles, t0, t1_eff)
        bt = _leg_stats(win_legs)
        rows.append(
            {
                "base": inst.split("-")[0],
                "inst": inst,
                "listed_bj": datetime.fromtimestamp(lt / 1000, BJ).strftime(
                    "%Y-%m-%d %H:%M"
                ),
                "window_bj": (
                    datetime.fromtimestamp(t0 / 1000, BJ).strftime("%Y-%m-%d")
                    + "→"
                    + datetime.fromtimestamp(min(t1, now_ms) / 1000, BJ).strftime(
                        "%Y-%m-%d"
                    )
                ),
                "status": status,
                "bt": bt,
                "mkt": mkt,
            }
        )

    eligible = [r for r in rows if r["status"] == "ok"]
    traded = [r for r in eligible if r["bt"]["n"] > 0]
    never = [r for r in eligible if r["bt"]["n"] == 0]
    winners = [r for r in traded if r["bt"]["pnl_fixed"] > 0]
    losers = [r for r in traded if r["bt"]["pnl_fixed"] < 0]
    avgs = [float(r["bt"]["avg_ret_pct"]) for r in traded]
    pnls = [float(r["bt"]["pnl_fixed"]) for r in traded]

    # also compare vs first-15d for same eligible coins
    first15 = []
    for inst, lt in news:
        t0 = lt
        t1 = lt + SKIP_D * DAY
        if t1 > now_ms and lt + SKIP_D * DAY > now_ms:
            # if skip window not complete, still can measure partial — skip for fair compare
            if lt + SKIP_D * DAY > now_ms:
                continue
        win_legs = [x for x in by_inst.get(inst, []) if t0 <= int(x["ts"]) < t1]
        if not win_legs and inst not in {r["inst"] for r in eligible}:
            continue
        first15.append(_leg_stats(win_legs))

    # fair: only coins whose 15-30 window fully available (list+30d <= now)
    full = []
    for inst, lt in news:
        if lt + (SKIP_D + NEXT_D) * DAY > now_ms:
            continue
        t0 = lt + SKIP_D * DAY
        t1 = lt + (SKIP_D + NEXT_D) * DAY
        win = [x for x in by_inst.get(inst, []) if t0 <= int(x["ts"]) < t1]
        early = [x for x in by_inst.get(inst, []) if lt <= int(x["ts"]) < t0]
        full.append(
            {
                "base": inst.split("-")[0],
                "inst": inst,
                "listed_bj": datetime.fromtimestamp(lt / 1000, BJ).strftime(
                    "%Y-%m-%d %H:%M"
                ),
                "first15": _leg_stats(early),
                "next15": _leg_stats(win),
                "mkt_next15": _market_ret(
                    load_stored_candles(inst, "1H"), t0, t1
                ),
            }
        )

    full_traded_next = [r for r in full if r["next15"]["n"] > 0]
    full_traded_first = [r for r in full if r["first15"]["n"] > 0]

    def agg(xs: list, key: str) -> dict:
        subset = [r[key] for r in xs if r[key]["n"] > 0]
        if not subset:
            return {"n_coins": 0, "n_legs": 0}
        av = [float(s["avg_ret_pct"]) for s in subset]
        pn = [float(s["pnl_fixed"]) for s in subset]
        return {
            "n_coins": len(subset),
            "n_legs": sum(s["n"] for s in subset),
            "mean_avg_ret_pct": round(sum(av) / len(av), 3),
            "median_avg_ret_pct": round(sorted(av)[len(av) // 2], 3),
            "sum_pnl_fixed": round(sum(pn), 2),
            "n_win_coins": sum(1 for s in subset if s["pnl_fixed"] > 0),
            "n_loss_coins": sum(1 for s in subset if s["pnl_fixed"] < 0),
        }

    report = {
        "asof": now.strftime("%Y-%m-%d %H:%M"),
        "rules": (
            f"BJ00+01 Top3→gate SL10%; skip first {SKIP_D}d; "
            f"measure next {NEXT_D}d = age[{SKIP_D},{SKIP_D+NEXT_D})d; "
            f"fixed {MARGIN}U×{LEVER}x"
        ),
        "n_listed_1y": len(news),
        "n_eligible_window_started": len(eligible),
        "n_full_30d_available": len(full),
        "partial_or_full_next15": {
            "n_traded": len(traded),
            "n_never": len(never),
            "n_win_coins": len(winners),
            "n_loss_coins": len(losers),
            "mean_avg_ret_pct": round(sum(avgs) / len(avgs), 3) if avgs else None,
            "median_avg_ret_pct": round(sorted(avgs)[len(avgs) // 2], 3)
            if avgs
            else None,
            "sum_pnl_fixed": round(sum(pnls), 2) if pnls else 0.0,
        },
        "full_cohort_compare": {
            "first_15d": agg(full, "first15"),
            "next_15d_after_skip": agg(full, "next15"),
        },
        "worst_next15": sorted(
            full_traded_next,
            key=lambda r: float(r["next15"]["avg_ret_pct"] or 0),
        )[:15],
        "best_next15": sorted(
            full_traded_next,
            key=lambda r: -float(r["next15"]["avg_ret_pct"] or 0),
        )[:10],
        "coins": rows,
    }

    # slim worst/best for json
    def slim(r: dict) -> dict:
        return {
            "base": r["base"],
            "listed": r["listed_bj"],
            "n": r["next15"]["n"],
            "avg_ret_pct": r["next15"]["avg_ret_pct"],
            "win_pct": r["next15"]["win_pct"],
            "sl_pct": r["next15"]["sl_pct"],
            "pnl_fixed": r["next15"]["pnl_fixed"],
            "mkt_ret_pct": (r.get("mkt_next15") or {}).get("ret_pct"),
            "first15_avg": r["first15"]["avg_ret_pct"],
            "first15_n": r["first15"]["n"],
        }

    report["worst_next15"] = [slim(r) for r in report["worst_next15"]]
    report["best_next15"] = [slim(r) for r in report["best_next15"]]

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    fc = report["full_cohort_compare"]
    lines = [
        f"新币跳过前{SKIP_D}天 · 看后{NEXT_D}天(上市第{SKIP_D}-{SKIP_D+NEXT_D}天) "
        f"asof={now:%Y-%m-%d}",
        report["rules"],
        f"近1年新上={len(news)}  满30天可完整对比={len(full)}",
        "",
        "=== 完整队列对比（上市已满30天）===",
        f"前15天: coins={fc['first_15d'].get('n_coins')} legs={fc['first_15d'].get('n_legs')} "
        f"mean_avg={fc['first_15d'].get('mean_avg_ret_pct')} "
        f"med={fc['first_15d'].get('median_avg_ret_pct')} "
        f"pnl={fc['first_15d'].get('sum_pnl_fixed')} "
        f"盈/亏币={fc['first_15d'].get('n_win_coins')}/{fc['first_15d'].get('n_loss_coins')}",
        f"后15天: coins={fc['next_15d_after_skip'].get('n_coins')} legs={fc['next_15d_after_skip'].get('n_legs')} "
        f"mean_avg={fc['next_15d_after_skip'].get('mean_avg_ret_pct')} "
        f"med={fc['next_15d_after_skip'].get('median_avg_ret_pct')} "
        f"pnl={fc['next_15d_after_skip'].get('sum_pnl_fixed')} "
        f"盈/亏币={fc['next_15d_after_skip'].get('n_win_coins')}/{fc['next_15d_after_skip'].get('n_loss_coins')}",
        "",
        "后15天最差:",
    ]
    for r in report["worst_next15"][:12]:
        lines.append(
            f"  {r['base']:12s} listed={r['listed'][5:16]} n={r['n']:2d} "
            f"avg={r['avg_ret_pct']:+7.2f}% sl={r['sl_pct']:5.1f}% "
            f"pnl={r['pnl_fixed']:+8.1f} mkt={r['mkt_ret_pct']} "
            f"(前15 avg={r['first15_avg']} n={r['first15_n']})"
        )
    lines.append("后15天最好:")
    for r in report["best_next15"][:8]:
        lines.append(
            f"  {r['base']:12s} listed={r['listed'][5:16]} n={r['n']:2d} "
            f"avg={r['avg_ret_pct']:+7.2f}% pnl={r['pnl_fixed']:+8.1f} "
            f"mkt={r['mkt_ret_pct']}"
        )

    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(text.encode("utf-8", errors="replace"))
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
