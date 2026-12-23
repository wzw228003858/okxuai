#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网当前宇宙(缓存≤40) vs 全量USDT永续：同规则收益对比。"""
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
OUT_TXT = ROOT / "runs" / "bt_flows" / "universe_live_vs_all.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "universe_live_vs_all.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
MIN_BARS = 200
UNIVERSE_N = 40  # live cfg.universe_n


def live_universe() -> list[str]:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    uni = list(json.loads(prev.read_text(encoding="utf-8")).get("universe") or [])
    return uni[:UNIVERSE_N]


def all_universe() -> list[str]:
    p = ROOT / "runs" / "universe_all_usdt_swap.json"
    items = json.loads(p.read_text(encoding="utf-8")).get("instruments") or []
    return [x["instId"] for x in items]


def load_panel(uni: list[str]) -> dict:
    panel = {}
    for inst in uni:
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
    return panel


def build_legs(panel) -> list[dict]:
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def simulate(legs: list[dict], *, t0: int, t1: int) -> dict:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)

    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    recent: list[float] = []
    n_tr = n_sk = 0
    blew = False
    names: set[str] = set()

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50:
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
            names.add(x["inst"])
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        if past5 is not None and past5 >= COOL:
            n_sk += 1
            continue
        budget = eq * FRAC / N_WIN
        margin = budget / len(grp)
        pnl = 0.0
        for ret in rets:
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        n_tr += 1
        if eq <= 0:
            blew = True
            eq = 0.0
            break

    return {
        "equity_end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "peak": round(peak, 2),
        "n_tr": n_tr,
        "n_sk": n_sk,
        "n_legs": len(wlegs),
        "n_names": len(names),
        "blew": blew,
    }


def fmt(r: dict) -> str:
    return (
        f"end={r['equity_end']:>12.2f} pnl={r['pnl']:>+12.2f} "
        f"DD={r['dd']:6.2f}% min={r['min_eq']:8.2f} "
        f"tr={r['n_tr']:4d} skip={r['n_sk']:3d} legs={r['n_legs']:5d} "
        f"names={r['n_names']:3d} blew={r['blew']}"
    )


def main() -> int:
    live_uni = live_universe()
    all_uni = all_universe()
    print(f"live uni={len(live_uni)} all uni={len(all_uni)}", flush=True)

    print("loading panels…", flush=True)
    live_panel = load_panel(live_uni)
    all_panel = load_panel(all_uni)
    print(f"live panel={len(live_panel)} all panel={len(all_panel)}", flush=True)

    print("building legs…", flush=True)
    live_legs = build_legs(live_panel)
    all_legs = build_legs(all_panel)
    print(f"live legs={len(live_legs)} all legs={len(all_legs)}", flush=True)

    now = datetime.now(BJ)
    windows = [
        ("30d", now - timedelta(days=30), now),
        ("90d", now - timedelta(days=90), now),
        ("180d", now - timedelta(days=180), now),
        ("365d", now - timedelta(days=365), now),
    ]
    years = sorted({int(x["day"][:4]) for x in live_legs + all_legs})

    report: dict = {
        "equity0": EQ0,
        "rules": "compound live 5x SL10% cool≥40% BJ00+01 FRAC0.95/2",
        "live_universe_n": len(live_uni),
        "live_panel_n": len(live_panel),
        "all_universe_n": len(all_uni),
        "all_panel_n": len(all_panel),
        "live_universe": live_uni,
        "windows": {},
        "years": {},
    }

    lines = [
        "现网宇宙 vs 全币种 · 同规则收益对比",
        f"eq0={EQ0} 5x SL10% cool≥40% BJ00+01 复利 equity*0.95/2/n",
        f"现网宇宙: {len(live_uni)} (panel {len(live_panel)}) | "
        f"全币种: {len(all_uni)} (panel {len(all_panel)})",
        f"现网名单: {', '.join(x.split('-')[0] for x in live_uni)}",
        "",
        "===== 滚动窗口（截至现在）=====",
    ]

    for tag, d0, d1 in windows:
        t0 = int(d0.timestamp() * 1000)
        t1 = int(d1.timestamp() * 1000)
        a = simulate(live_legs, t0=t0, t1=t1)
        b = simulate(all_legs, t0=t0, t1=t1)
        report["windows"][tag] = {"live": a, "all": b, "pnl_diff_all_minus_live": round(b["pnl"] - a["pnl"], 2)}
        lines.append(f"--- {tag} {d0.date()} → {d1.date()} ---")
        lines.append(f"  现网  {fmt(a)}")
        lines.append(f"  全币  {fmt(b)}")
        lines.append(f"  差额(全-现) pnl={b['pnl'] - a['pnl']:+.2f}")
        lines.append("")

    lines.append("===== 自然年（每年独立从500起）=====")
    for y in years:
        t0 = int(datetime(y, 1, 1, tzinfo=BJ).timestamp() * 1000)
        t1_dt = datetime(y + 1, 1, 1, tzinfo=BJ)
        if y == now.year:
            t1_dt = now
        t1 = int(t1_dt.timestamp() * 1000)
        a = simulate(live_legs, t0=t0, t1=t1)
        b = simulate(all_legs, t0=t0, t1=t1)
        report["years"][str(y)] = {
            "live": a,
            "all": b,
            "pnl_diff_all_minus_live": round(b["pnl"] - a["pnl"], 2),
        }
        lines.append(f"--- {y} ---")
        lines.append(f"  现网  {fmt(a)}")
        lines.append(f"  全币  {fmt(b)}")
        lines.append(f"  差额(全-现) pnl={b['pnl'] - a['pnl']:+.2f}")
        lines.append("")

    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"\nwrote {OUT_TXT}", flush=True)
    print(f"wrote {OUT_JSON}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
