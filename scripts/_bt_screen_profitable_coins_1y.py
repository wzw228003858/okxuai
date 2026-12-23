#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全币种宇宙 · 现网规则 · 最近一年：按币种归因，筛出净盈利币。

规则对齐实盘:
  BJ00+01 crush Top3→gate (disp≥8% vol≥20e6 abs_ret 3%~30%)
  5x SL10% cool past5SL≥40%
  复利仓位: margin = equity*0.95/2/n_legs（路径依赖；币种 pnl 为该路径上贡献）
  不计资金费
"""
from __future__ import annotations

import json
import os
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
OUT_DIR = ROOT / "runs" / "bt_flows"
OUT_JSON = OUT_DIR / "screen_profitable_coins_1y_compound.json"
OUT_TXT = OUT_DIR / "screen_profitable_coins_1y_compound.txt"
OUT_CSV = OUT_DIR / "screen_profitable_coins_1y_compound.csv"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
# Align live BT: book SL as 50% margin @5x + market exit slip (not 60% lump).
SL_BOOK_MARGIN = float(os.environ.get("BT_SL_BOOK_MARGIN") or 0.50)
EXIT_SLIP = float(os.environ.get("BT_EXIT_SLIP") or 0.0015)
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200
DAYS = 365


def all_universe() -> list[str]:
    p = ROOT / "runs" / "universe_all_usdt_swap.json"
    items = json.loads(p.read_text(encoding="utf-8")).get("instruments") or []
    return [x["instId"] for x in items]


def live_universe() -> set[str]:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    return set(json.loads(prev.read_text(encoding="utf-8")).get("universe") or [])


def load_panel(uni: list[str]) -> dict:
    panel = {}
    for i, inst in enumerate(uni, 1):
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
        if i % 50 == 0:
            print(f"  load {i}/{len(uni)} panel={len(panel)}", flush=True)
    return panel


def build_legs(panel) -> list[dict]:
    legs = []
    for h in (0, 1):
        print(f"  snaps bj_hour={h}…", flush=True)
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
        print(f"  legs so far={len(legs)}", flush=True)
    return legs


def simulate_by_coin(legs: list[dict], *, t0: int, t1: int) -> tuple[dict, dict]:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    eq = float(EQ0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    blew = False
    recent: list[float] = []
    by_coin: dict[str, dict] = {}
    book = {
        "n_sessions": 0,
        "n_trade": 0,
        "n_cool_skip": 0,
        "n_legs_raw": len(wlegs),
        "pnl_total": 0.0,
        "equity0": EQ0,
        "equity_end": EQ0,
        "min_eq": EQ0,
        "dd": 0.0,
        "blew": False,
    }

    def coin_row(inst: str) -> dict:
        if inst not in by_coin:
            by_coin[inst] = {
                "inst": inst,
                "base": inst.split("-")[0],
                "n": 0,
                "n_win": 0,
                "n_loss": 0,
                "n_sl": 0,
                "pnl": 0.0,
                "sum_ret": 0.0,
            }
        return by_coin[inst]

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        book["n_sessions"] += 1
        if eq < 50:
            blew = True
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append((x["inst"], ret, reason == "sl"))
            n_sl += int(reason == "sl")
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        if past5 is not None and past5 >= COOL:
            book["n_cool_skip"] += 1
            continue
        book["n_trade"] += 1
        margin = eq * FRAC / N_WIN / len(grp)
        notional = margin * LEVER
        sess_pnl = 0.0
        for inst, ret, is_sl in rets:
            # SL: clamp price ret to -book_m/lever, then charge exit_slip.
            if is_sl and SL_BOOK_MARGIN > 0 and LEVER > 0:
                ret = min(float(ret), -SL_BOOK_MARGIN / float(LEVER))
            slip = float(EXIT_SLIP) if is_sl else 0.0
            pnl = notional * ret - notional * (FEE * 2 + slip)
            sess_pnl += pnl
            row = coin_row(inst)
            row["n"] += 1
            row["pnl"] += pnl
            row["sum_ret"] += ret
            row["n_sl"] += int(is_sl)
            if pnl > 0:
                row["n_win"] += 1
            elif pnl < 0:
                row["n_loss"] += 1
            book["pnl_total"] += pnl
        eq += sess_pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        if eq <= 0:
            blew = True
            eq = 0.0
            break

    book["equity_end"] = round(eq, 2)
    book["min_eq"] = round(min_eq, 2)
    book["dd"] = round(max_dd, 2)
    book["blew"] = blew
    book["pnl_total"] = round(eq - EQ0, 2) if not blew or eq > 0 else round(eq - EQ0, 2)
    # keep attributed sum separately for sanity
    book["pnl_attributed"] = round(sum(r["pnl"] for r in by_coin.values()), 2)
    return book, by_coin


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now(BJ)
    t1 = int(now.timestamp() * 1000)
    t0 = int((now - timedelta(days=DAYS)).timestamp() * 1000)
    d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
    d1 = now.strftime("%Y-%m-%d")

    uni = all_universe()
    live_uni = live_universe()
    print(f"all_uni={len(uni)} window={d0}→{d1}", flush=True)
    panel = load_panel(uni)
    print(f"panel={len(panel)}", flush=True)
    legs = build_legs(panel)
    print(f"legs_all={len(legs)}", flush=True)

    book, by_coin = simulate_by_coin(legs, t0=t0, t1=t1)
    rows = list(by_coin.values())
    for r in rows:
        r["pnl"] = round(r["pnl"], 2)
        r["avg_ret_pct"] = round(r["sum_ret"] / r["n"] * 100, 3) if r["n"] else 0.0
        r["win_pct"] = round(r["n_win"] / r["n"] * 100, 2) if r["n"] else 0.0
        r["sl_pct"] = round(r["n_sl"] / r["n"] * 100, 2) if r["n"] else 0.0
        r["in_live_uni"] = r["inst"] in live_uni
        del r["sum_ret"]

    rows.sort(key=lambda x: (-x["pnl"], -x["n"]))
    profitable = [r for r in rows if r["pnl"] > 0]
    losers = [r for r in rows if r["pnl"] <= 0]

    # also: profitable with enough samples
    solid = [r for r in profitable if r["n"] >= 5]

    report = {
        "window": {"start": d0, "end": d1, "days": DAYS},
        "rules": (
            "all USDT-SWAP panel; BJ00+01 Top3→gate; 5x SL10% "
            f"(book SL={SL_BOOK_MARGIN:.0%} margin + exit_slip={EXIT_SLIP}); "
            f"cool≥40%; COMPOUND equity margin=eq*{FRAC}/{N_WIN}/n_legs seed={EQ0}; no funding"
        ),
        "sl_book_margin": SL_BOOK_MARGIN,
        "exit_slip_on_sl": EXIT_SLIP,
        "panel_n": len(panel),
        "book": {
            **{k: v for k, v in book.items()},
            "n_traded_names": len(rows),
            "n_profitable": len(profitable),
            "n_losers": len(losers),
            "n_profitable_n_ge_5": len(solid),
        },
        "profitable": profitable,
        "profitable_n_ge_5": solid,
        "all_traded": rows,
        "live_uni_overlap": {
            "in_profitable": [r["base"] for r in profitable if r["in_live_uni"]],
            "in_losers": [r["base"] for r in losers if r["in_live_uni"]],
            "never_traded": sorted(
                x.split("-")[0] for x in live_uni if x not in by_coin
            ),
        },
    }

    lines = [
        f"全币种现网规则近1年币种筛选(复利)  {d0} → {d1}",
        f"panel={len(panel)} sessions={book['n_sessions']} trade={book['n_trade']} "
        f"cool_skip={book['n_cool_skip']} legs={book['n_legs_raw']}",
        f"seed={EQ0} end={book['equity_end']} pnl={book['pnl_total']:+.2f} "
        f"DD={book['dd']}% min_eq={book['min_eq']} blew={book['blew']}",
        f"traded_names={len(rows)} profitable={len(profitable)} "
        f"losers={len(losers)} profitable&n≥5={len(solid)}",
        "",
        "=== 盈利币（复利路径归因 pnl 降序）===",
    ]
    for r in profitable:
        mark = " [live25]" if r["in_live_uni"] else ""
        lines.append(
            f"{r['base']:<12} pnl={r['pnl']:+8.2f} n={r['n']:3d} "
            f"win={r['win_pct']:5.1f}% sl={r['sl_pct']:5.1f}% "
            f"avgRet={r['avg_ret_pct']:+6.2f}%{mark}"
        )
    lines += [
        "",
        "=== 盈利且 n≥5 ===",
        ", ".join(r["base"] for r in solid) or "(none)",
        "",
        "=== 现网25重叠 ===",
        "盈利: " + (", ".join(report["live_uni_overlap"]["in_profitable"]) or "(none)"),
        "亏损: " + (", ".join(report["live_uni_overlap"]["in_losers"]) or "(none)"),
        "未成交: " + (", ".join(report["live_uni_overlap"]["never_traded"]) or "(none)"),
        "",
        "=== 亏损最多 Top20 ===",
    ]
    for r in sorted(losers, key=lambda x: x["pnl"])[:20]:
        mark = " [live25]" if r["in_live_uni"] else ""
        lines.append(
            f"{r['base']:<12} pnl={r['pnl']:+8.2f} n={r['n']:3d} "
            f"win={r['win_pct']:5.1f}% sl={r['sl_pct']:5.1f}%{mark}"
        )

    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with OUT_CSV.open("w", encoding="utf-8") as f:
        f.write("base,inst,pnl,n,n_win,n_loss,n_sl,win_pct,sl_pct,avg_ret_pct,in_live_uni\n")
        for r in rows:
            f.write(
                f"{r['base']},{r['inst']},{r['pnl']},{r['n']},{r['n_win']},{r['n_loss']},"
                f"{r['n_sl']},{r['win_pct']},{r['sl_pct']},{r['avg_ret_pct']},{int(r['in_live_uni'])}\n"
            )

    print("\n".join(lines[:40]), flush=True)
    if len(lines) > 40:
        print(f"... ({len(lines)-40} more lines)", flush=True)
    print(f"\nwrote {OUT_TXT}", flush=True)
    print(f"wrote {OUT_JSON}", flush=True)
    print(f"wrote {OUT_CSV}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
