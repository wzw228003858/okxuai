#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OKX USDT-SWAP listed in last 1y: strategy BT in first 3d/7d after listTime.

Engine: BJ00+01 Top3→gate SL10% (same as coin-screen). Per-leg equal-weight
attribution (fixed margin) so early-window stats are readable.
Also reports market close/close return over the same early windows.
"""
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
OUT = ROOT / "runs" / "bt_flows" / "new_listings_1y_early_bt.json"
TXT = ROOT / "runs" / "bt_flows" / "new_listings_1y_early_bt.txt"

LISTED_WITHIN_DAYS = 365
EARLY_DAYS = (3, 7)
# Fixed bookkeeping for early-window leg PnL (not path compound)
MARGIN = 50.0
LEVER = 5.0
FEE = 0.0005
SL = 0.10


def _market_ret(candles: list, t0: int, t1: int) -> dict | None:
    rows = [r for r in candles if t0 <= int(r[0]) <= t1]
    if len(rows) < 2:
        return None
    o = float(rows[0][1] or 0)
    c = float(rows[-1][4] or 0)
    if o <= 0 or c <= 0:
        return None
    hi = max(float(r[2] or 0) for r in rows)
    lo = min(float(r[3] or 0) for r in rows if float(r[3] or 0) > 0)
    return {
        "ret_pct": round((c / o - 1.0) * 100, 3),
        "max_up_pct": round((hi / o - 1.0) * 100, 3),
        "max_dn_pct": round((lo / o - 1.0) * 100, 3) if lo else None,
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
    n_win = 0
    n_sl = 0
    pnl = 0.0
    for x in legs:
        ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
        ret = max(-0.25, min(0.25, ret))
        sum_ret += ret
        is_sl = reason == "sl"
        n_sl += int(is_sl)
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
    listed_after = int((now - timedelta(days=LISTED_WITHIN_DAYS)).timestamp() * 1000)

    items = json.loads(UNI.read_text(encoding="utf-8")).get("instruments") or []
    news: list[tuple[str, int]] = []
    for it in items:
        inst = str(it.get("instId") or "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        lt = int(it.get("listTime") or 0)
        if lt >= listed_after and lt > 0:
            news.append((inst, lt))
    news.sort(key=lambda x: x[1], reverse=True)
    print(
        f"new_listings_1y n={len(news)} asof={now:%Y-%m-%d} "
        f"early={EARLY_DAYS}d margin={MARGIN}@{LEVER}x",
        flush=True,
    )

    uni = s.all_universe()
    panel = s.load_panel(uni)
    print(f"panel={len(panel)} build legs…", flush=True)
    legs = s.build_legs(panel)
    print(f"legs_all={len(legs)}", flush=True)

    by_inst: dict[str, list[dict]] = defaultdict(list)
    for x in legs:
        by_inst[str(x["inst"])].append(x)

    rows = []
    for inst, lt in news:
        base = inst.split("-")[0]
        listed_bj = datetime.fromtimestamp(lt / 1000, BJ).strftime("%Y-%m-%d %H:%M")
        age_d = round((now_ms - lt) / 86400000.0, 2)
        candles = load_stored_candles(inst, "1H")
        early = {}
        for d_days in EARLY_DAYS:
            t1 = min(now_ms, lt + d_days * 86400000)
            win_legs = [
                x
                for x in by_inst.get(inst, [])
                if lt <= int(x["ts"]) < t1
            ]
            st = _leg_stats(win_legs)
            mkt = _market_ret(candles, lt, t1)
            early[f"{d_days}d"] = {"bt": st, "mkt": mkt}
        rows.append(
            {
                "base": base,
                "inst": inst,
                "listTime": lt,
                "listed_bj": listed_bj,
                "age_days": age_d,
                "early": early,
            }
        )

    # Aggregate among coins that actually traded early
    summary = {}
    for d_days in EARLY_DAYS:
        key = f"{d_days}d"
        traded = [r for r in rows if (r["early"][key]["bt"]["n"] or 0) > 0]
        avgs = [
            float(r["early"][key]["bt"]["avg_ret_pct"])
            for r in traded
            if r["early"][key]["bt"]["avg_ret_pct"] is not None
        ]
        pnls = [float(r["early"][key]["bt"]["pnl_fixed"]) for r in traded]
        losers = [r for r in traded if float(r["early"][key]["bt"]["pnl_fixed"]) < 0]
        winners = [r for r in traded if float(r["early"][key]["bt"]["pnl_fixed"]) > 0]
        summary[key] = {
            "n_listed": len(rows),
            "n_traded_early": len(traded),
            "n_never_early": len(rows) - len(traded),
            "n_win_coins": len(winners),
            "n_loss_coins": len(losers),
            "mean_avg_ret_pct": round(sum(avgs) / len(avgs), 3) if avgs else None,
            "median_avg_ret_pct": round(sorted(avgs)[len(avgs) // 2], 3) if avgs else None,
            "sum_pnl_fixed": round(sum(pnls), 2),
            "worst": sorted(
                traded,
                key=lambda r: float(r["early"][key]["bt"]["avg_ret_pct"] or 0),
            )[:15],
            "best": sorted(
                traded,
                key=lambda r: -float(r["early"][key]["bt"]["avg_ret_pct"] or 0),
            )[:10],
        }

    report = {
        "asof": now.strftime("%Y-%m-%d %H:%M"),
        "listed_within_days": LISTED_WITHIN_DAYS,
        "early_days": list(EARLY_DAYS),
        "rules": (
            "BJ00+01 Top3→gate SL10%; early window = [listTime, listTime+Nd); "
            f"fixed margin {MARGIN}U ×{LEVER}x per leg (not path compound); "
            "market = 1H open→close over same window"
        ),
        "n_new": len(rows),
        "summary": {
            k: {kk: vv for kk, vv in v.items() if kk not in ("worst", "best")}
            | {
                "worst_bases": [
                    {
                        "base": r["base"],
                        "listed": r["listed_bj"],
                        "n": r["early"][k]["bt"]["n"],
                        "avg_ret_pct": r["early"][k]["bt"]["avg_ret_pct"],
                        "sl_pct": r["early"][k]["bt"]["sl_pct"],
                        "pnl_fixed": r["early"][k]["bt"]["pnl_fixed"],
                        "mkt_ret_pct": (r["early"][k]["mkt"] or {}).get("ret_pct"),
                    }
                    for r in v["worst"]
                ],
                "best_bases": [
                    {
                        "base": r["base"],
                        "listed": r["listed_bj"],
                        "n": r["early"][k]["bt"]["n"],
                        "avg_ret_pct": r["early"][k]["bt"]["avg_ret_pct"],
                        "pnl_fixed": r["early"][k]["bt"]["pnl_fixed"],
                        "mkt_ret_pct": (r["early"][k]["mkt"] or {}).get("ret_pct"),
                    }
                    for r in v["best"]
                ],
            }
            for k, v in summary.items()
        },
        "coins": rows,
    }
    # Fix summary build - the dict merge above is messy. Rebuild cleanly.
    clean_sum = {}
    for d_days in EARLY_DAYS:
        key = f"{d_days}d"
        v = summary[key]
        clean_sum[key] = {
            "n_listed": v["n_listed"],
            "n_traded_early": v["n_traded_early"],
            "n_never_early": v["n_never_early"],
            "n_win_coins": v["n_win_coins"],
            "n_loss_coins": v["n_loss_coins"],
            "mean_avg_ret_pct": v["mean_avg_ret_pct"],
            "median_avg_ret_pct": v["median_avg_ret_pct"],
            "sum_pnl_fixed": v["sum_pnl_fixed"],
            "worst_bases": [
                {
                    "base": r["base"],
                    "listed": r["listed_bj"],
                    "n": r["early"][key]["bt"]["n"],
                    "avg_ret_pct": r["early"][key]["bt"]["avg_ret_pct"],
                    "sl_pct": r["early"][key]["bt"]["sl_pct"],
                    "pnl_fixed": r["early"][key]["bt"]["pnl_fixed"],
                    "mkt_ret_pct": (r["early"][key]["mkt"] or {}).get("ret_pct"),
                }
                for r in v["worst"]
            ],
            "best_bases": [
                {
                    "base": r["base"],
                    "listed": r["listed_bj"],
                    "n": r["early"][key]["bt"]["n"],
                    "avg_ret_pct": r["early"][key]["bt"]["avg_ret_pct"],
                    "pnl_fixed": r["early"][key]["bt"]["pnl_fixed"],
                    "mkt_ret_pct": (r["early"][key]["mkt"] or {}).get("ret_pct"),
                }
                for r in v["best"]
            ],
        }
    report["summary"] = clean_sum

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"OKX 近1年新上 USDT-SWAP · 刚上前{EARLY_DAYS}天回测  asof={now:%Y-%m-%d}",
        report["rules"],
        f"新上合约数={len(rows)}",
        "",
    ]
    for d_days in EARLY_DAYS:
        key = f"{d_days}d"
        sm = clean_sum[key]
        lines += [
            f"=== 刚上前 {d_days} 天 ===",
            f"进榜成交币 {sm['n_traded_early']}/{sm['n_listed']}  "
            f"亏币{sm['n_loss_coins']} 盈币{sm['n_win_coins']}  "
            f"均笔均收益={sm['mean_avg_ret_pct']} 中位={sm['median_avg_ret_pct']}  "
            f"固定保证金合计pnl={sm['sum_pnl_fixed']:+.1f}",
            "最差:",
        ]
        for r in sm["worst_bases"][:12]:
            lines.append(
                f"  {r['base']:12s} listed={r['listed'][5:16]} n={r['n']:2d} "
                f"avg={r['avg_ret_pct']:+7.2f}% sl={r['sl_pct']:5.1f}% "
                f"pnl={r['pnl_fixed']:+8.1f} mkt={r['mkt_ret_pct']}"
            )
        lines.append("最好:")
        for r in sm["best_bases"][:8]:
            lines.append(
                f"  {r['base']:12s} listed={r['listed'][5:16]} n={r['n']:2d} "
                f"avg={r['avg_ret_pct']:+7.2f}% pnl={r['pnl_fixed']:+8.1f} "
                f"mkt={r['mkt_ret_pct']}"
            )
        lines.append("")

    # Print all traded early 7d compact
    lines.append("=== 全部刚上7天有成交 ===")
    traded7 = [
        r
        for r in rows
        if (r["early"]["7d"]["bt"]["n"] or 0) > 0
    ]
    traded7.sort(key=lambda r: float(r["early"]["7d"]["bt"]["avg_ret_pct"] or 0))
    for r in traded7:
        bt = r["early"]["7d"]["bt"]
        mkt = r["early"]["7d"]["mkt"] or {}
        tag = "LOSS" if bt["pnl_fixed"] < 0 else "WIN "
        lines.append(
            f"{tag} {r['base']:12s} {r['listed_bj'][5:16]} n={bt['n']:2d} "
            f"avg={bt['avg_ret_pct']:+7.2f}% win={bt['win_pct']:5.1f}% "
            f"sl={bt['sl_pct']:5.1f}% pnl={bt['pnl_fixed']:+8.1f} "
            f"mkt={mkt.get('ret_pct')}"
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
