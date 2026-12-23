#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Recent-day PnL for newly added 2022now deny coins (BJ00+01 Top3 screen)."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import _bt_screen_profitable_coins_1y as s  # noqa: E402

BJ = timezone(timedelta(hours=8))
DENY = ROOT / "runs" / "deny_useless_like.json"
OUT = ROOT / "runs" / "bt_flows" / "deny_new_recent_days.json"


def main() -> int:
    den = json.loads(DENY.read_text(encoding="utf-8"))
    new_bases = {
        str(x.get("base"))
        for x in den.get("stats") or []
        if str(x.get("src") or "") == "2022now"
    }
    if not new_bases:
        # fallback: last sources_added
        for src in den.get("sources") or []:
            if "2022" in str(src.get("file") or ""):
                new_bases |= set(src.get("bases_added") or [])

    print(f"new_deny_bases={sorted(new_bases)}", flush=True)
    uni = s.all_universe()
    print(f"load panel uni={len(uni)}", flush=True)
    panel = s.load_panel(uni)
    print(f"panel={len(panel)} build legs…", flush=True)
    legs = s.build_legs(panel)
    print(f"legs_all={len(legs)}", flush=True)

    now = datetime.now(BJ)
    t1 = int(now.timestamp() * 1000)
    windows = {
        "last3d": int((now - timedelta(days=3)).timestamp() * 1000),
        "last7d": int((now - timedelta(days=7)).timestamp() * 1000),
        "last14d": int((now - timedelta(days=14)).timestamp() * 1000),
    }

    report: dict = {
        "asof": now.strftime("%Y-%m-%d %H:%M"),
        "new_bases": sorted(new_bases),
        "rules": s.__doc__,
        "windows": {},
    }

    for name, t0 in windows.items():
        book, by_coin = s.simulate_by_coin(legs, t0=t0, t1=t1)
        rows = []
        for inst, r in by_coin.items():
            base = r["base"]
            if base not in new_bases:
                continue
            n = int(r["n"])
            avg = round(r["sum_ret"] / n * 100, 3) if n else 0.0
            rows.append(
                {
                    "base": base,
                    "inst": inst,
                    "n": n,
                    "n_win": r["n_win"],
                    "n_sl": r["n_sl"],
                    "pnl": round(r["pnl"], 2),
                    "avg_ret_pct": avg,
                    "win_pct": round(r["n_win"] / n * 100, 1) if n else 0.0,
                    "sl_pct": round(r["n_sl"] / n * 100, 1) if n else 0.0,
                }
            )
        rows.sort(key=lambda x: x["pnl"])
        traded = {r["base"] for r in rows}
        never = sorted(new_bases - traded)
        pnl_sum = round(sum(r["pnl"] for r in rows), 2)
        n_sum = sum(r["n"] for r in rows)
        report["windows"][name] = {
            "start": datetime.fromtimestamp(t0 / 1000, BJ).strftime("%Y-%m-%d"),
            "end": now.strftime("%Y-%m-%d"),
            "book_pnl": book.get("pnl_total"),
            "book_eq_end": book.get("equity_end"),
            "new_coins_pnl_sum": pnl_sum,
            "new_coins_n_trades": n_sum,
            "traded": rows,
            "never_traded": never,
        }
        print(
            f"\n=== {name} {report['windows'][name]['start']}→{report['windows'][name]['end']} "
            f"new_pnl_sum={pnl_sum:+.2f} n={n_sum} never={len(never)} ===",
            flush=True,
        )
        for r in rows:
            tag = "LOSS" if r["pnl"] < 0 else ("WIN" if r["pnl"] > 0 else "FLAT")
            print(
                f"  {tag:4s} {r['base']:8s} n={r['n']:3d} avg={r['avg_ret_pct']:+6.2f}% "
                f"win={r['win_pct']:5.1f}% sl={r['sl_pct']:5.1f}% pnl={r['pnl']:+10.2f}",
                flush=True,
            )
        if never:
            print(f"  never: {', '.join(never)}", flush=True)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nwrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
