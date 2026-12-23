#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""New listings: skip first 30d, measure BT in next 30d (age 30–60d after listTime)."""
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
OUT = ROOT / "runs" / "bt_flows" / "new_listings_skip30_next30_bt.json"
TXT = ROOT / "runs" / "bt_flows" / "new_listings_skip30_next30_bt.txt"

SKIP_D = 30
NEXT_D = 30
SL = 0.10
MARGIN = 50.0
LEVER = 5.0
FEE = 0.0005
DAY = 86400000


def _market_ret(candles: list, t0: int, t1: int) -> dict | None:
    rows = [r for r in candles if t0 <= int(r[0]) <= t1]
    if len(rows) < 2:
        return None
    o = float(rows[0][1] or 0)
    c = float(rows[-1][4] or 0)
    if o <= 0 or c <= 0:
        return None
    return {"ret_pct": round((c / o - 1.0) * 100, 3), "bars": len(rows)}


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


def main() -> int:
    now = datetime.now(BJ)
    now_ms = int(now.timestamp() * 1000)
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

    panel = s.load_panel(s.all_universe())
    legs = s.build_legs(panel)
    by_inst: dict[str, list] = defaultdict(list)
    for x in legs:
        by_inst[str(x["inst"])].append(x)

    # Full cohort: list+60d already passed
    full = []
    for inst, lt in news:
        if lt + (SKIP_D + NEXT_D) * DAY > now_ms:
            continue
        t_skip_end = lt + SKIP_D * DAY
        t_next_end = lt + (SKIP_D + NEXT_D) * DAY
        first = [x for x in by_inst.get(inst, []) if lt <= int(x["ts"]) < t_skip_end]
        nxt = [
            x for x in by_inst.get(inst, []) if t_skip_end <= int(x["ts"]) < t_next_end
        ]
        full.append(
            {
                "base": inst.split("-")[0],
                "inst": inst,
                "listed_bj": datetime.fromtimestamp(lt / 1000, BJ).strftime(
                    "%Y-%m-%d %H:%M"
                ),
                "first30": _leg_stats(first),
                "next30": _leg_stats(nxt),
                "mkt_next30": _market_ret(
                    load_stored_candles(inst, "1H"), t_skip_end, t_next_end
                ),
            }
        )

    traded_next = [r for r in full if r["next30"]["n"] > 0]

    def slim(r: dict) -> dict:
        return {
            "base": r["base"],
            "listed": r["listed_bj"],
            "n": r["next30"]["n"],
            "avg_ret_pct": r["next30"]["avg_ret_pct"],
            "win_pct": r["next30"]["win_pct"],
            "sl_pct": r["next30"]["sl_pct"],
            "pnl_fixed": r["next30"]["pnl_fixed"],
            "mkt_ret_pct": (r.get("mkt_next30") or {}).get("ret_pct"),
            "first30_avg": r["first30"]["avg_ret_pct"],
            "first30_n": r["first30"]["n"],
        }

    report = {
        "asof": now.strftime("%Y-%m-%d %H:%M"),
        "rules": (
            f"BJ00+01 Top3→gate SL10%; skip first {SKIP_D}d; "
            f"measure next {NEXT_D}d = age[{SKIP_D},{SKIP_D+NEXT_D})d; "
            f"fixed {MARGIN}U×{LEVER}x"
        ),
        "n_listed_1y": len(news),
        "n_full_60d_available": len(full),
        "full_cohort_compare": {
            "first_30d": agg(full, "first30"),
            "next_30d_after_skip": agg(full, "next30"),
        },
        "worst_next30": [
            slim(r)
            for r in sorted(
                traded_next, key=lambda r: float(r["next30"]["avg_ret_pct"] or 0)
            )[:15]
        ],
        "best_next30": [
            slim(r)
            for r in sorted(
                traded_next, key=lambda r: -float(r["next30"]["avg_ret_pct"] or 0)
            )[:10]
        ],
    }

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    fc = report["full_cohort_compare"]
    lines = [
        f"新币跳过前{SKIP_D}天 · 看后{NEXT_D}天(上市第{SKIP_D}-{SKIP_D+NEXT_D}天) "
        f"asof={now:%Y-%m-%d}",
        report["rules"],
        f"近1年新上={len(news)}  满60天可完整对比={len(full)}",
        "",
        "=== 完整队列对比（上市已满60天）===",
        f"前30天: coins={fc['first_30d'].get('n_coins')} legs={fc['first_30d'].get('n_legs')} "
        f"mean_avg={fc['first_30d'].get('mean_avg_ret_pct')} "
        f"med={fc['first_30d'].get('median_avg_ret_pct')} "
        f"pnl={fc['first_30d'].get('sum_pnl_fixed')} "
        f"盈/亏币={fc['first_30d'].get('n_win_coins')}/{fc['first_30d'].get('n_loss_coins')}",
        f"后30天: coins={fc['next_30d_after_skip'].get('n_coins')} legs={fc['next_30d_after_skip'].get('n_legs')} "
        f"mean_avg={fc['next_30d_after_skip'].get('mean_avg_ret_pct')} "
        f"med={fc['next_30d_after_skip'].get('median_avg_ret_pct')} "
        f"pnl={fc['next_30d_after_skip'].get('sum_pnl_fixed')} "
        f"盈/亏币={fc['next_30d_after_skip'].get('n_win_coins')}/{fc['next_30d_after_skip'].get('n_loss_coins')}",
        "",
        "后30天最差:",
    ]
    for r in report["worst_next30"][:12]:
        lines.append(
            f"  {r['base']:12s} listed={r['listed'][5:16]} n={r['n']:2d} "
            f"avg={r['avg_ret_pct']:+7.2f}% sl={r['sl_pct']:5.1f}% "
            f"pnl={r['pnl_fixed']:+8.1f} mkt={r['mkt_ret_pct']} "
            f"(前30 avg={r['first30_avg']} n={r['first30_n']})"
        )
    lines.append("后30天最好:")
    for r in report["best_next30"][:8]:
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
