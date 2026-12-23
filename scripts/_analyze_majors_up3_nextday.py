#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Test: BTC+ETH+SOL all up >= thr on day D → strategy loss on D+1?

Uses full-year daily CSVs + local 1H majors for day returns.
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT = ROOT / "runs" / "bt_flows" / "majors_up3_nextday_loss.json"
TXT = ROOT / "runs" / "bt_flows" / "majors_up3_nextday_loss.txt"

MAJORS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")
DAILY_SOURCES = [
    ("live_no_window_1y_topup500", ROOT / "runs" / "bt_flows" / "live_no_window_last1y_topup500_daily.csv"),
    ("live_6slot_1y_topup500", ROOT / "runs" / "bt_flows" / "live_6slot_last1y_topup500_daily.csv"),
    ("live_6slot_1y_compound", ROOT / "runs" / "bt_flows" / "live_6slot_last1y_daily.csv"),
    ("live_8slot_hold18_1y_compound", ROOT / "runs" / "bt_flows" / "live_8slot_hold18_last1y_daily.csv"),
]


def _day_ret(rows: list, day: str) -> float | None:
    bars = []
    for r in rows:
        ts = int(r[0])
        dt = datetime.fromtimestamp(ts / 1000.0, BJ)
        if dt.strftime("%Y-%m-%d") != day:
            continue
        o, c = float(r[1]), float(r[4])
        if o > 0 and c > 0:
            bars.append((ts, o, c))
    if not bars:
        return None
    bars.sort()
    return bars[-1][2] / bars[0][1] - 1.0


def _load_daily(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        r = csv.reader(f)
        header = next(r, None)
        if not header:
            return rows
        # support zh header or en
        for parts in r:
            if not parts:
                continue
            day = parts[0]
            # day_pnl is col index 3 in zh template
            try:
                day_pnl = float(parts[3])
            except Exception:
                continue
            try:
                day_ret = float(parts[4])
            except Exception:
                day_ret = 0.0
            try:
                n_sl = int(float(parts[10])) if len(parts) > 10 else 0
                n_tp = int(float(parts[9])) if len(parts) > 9 else 0
            except Exception:
                n_sl = n_tp = 0
            rows.append(
                {
                    "day": day,
                    "day_pnl": day_pnl,
                    "day_ret_pct": day_ret,
                    "n_sl": n_sl,
                    "n_tp": n_tp,
                }
            )
    rows.sort(key=lambda x: x["day"])
    return rows


def _summarize(events: list[dict], baseline: list[dict]) -> dict:
    n = len(events)
    if n == 0:
        return {"n": 0}
    loss = [e for e in events if e["next_pnl"] < -1e-9]
    win = [e for e in events if e["next_pnl"] > 1e-9]
    flat = [e for e in events if abs(e["next_pnl"]) <= 1e-9]
    pnls = [e["next_pnl"] for e in events]
    rets = [e["next_ret_pct"] for e in events]
    base_loss = sum(1 for d in baseline if d["day_pnl"] < -1e-9)
    return {
        "n": n,
        "next_loss": len(loss),
        "next_win": len(win),
        "next_flat": len(flat),
        "next_loss_pct": round(100.0 * len(loss) / n, 1),
        "next_win_pct": round(100.0 * len(win) / n, 1),
        "mean_next_pnl": round(sum(pnls) / n, 2),
        "median_next_pnl": round(sorted(pnls)[n // 2], 2),
        "mean_next_ret_pct": round(sum(rets) / n, 2),
        "sum_next_pnl": round(sum(pnls), 2),
        "baseline_loss_pct": round(100.0 * base_loss / max(1, len(baseline)), 1),
        "lift_vs_baseline_pp": round(
            100.0 * len(loss) / n - 100.0 * base_loss / max(1, len(baseline)), 1
        ),
        "mean_sl": round(sum(e["next_sl"] for e in events) / n, 2),
        "mean_tp": round(sum(e["next_tp"] for e in events) / n, 2),
        "worst5": sorted(events, key=lambda e: e["next_pnl"])[:5],
        "best5": sorted(events, key=lambda e: e["next_pnl"], reverse=True)[:5],
    }


def analyze_source(name: str, daily: list[dict], major_by_day: dict, thr: float) -> dict:
    by_day = {d["day"]: d for d in daily}
    days = [d["day"] for d in daily]
    events = []
    for i, day in enumerate(days[:-1]):
        m = major_by_day.get(day) or {}
        btc, eth, sol = m.get("BTC"), m.get("ETH"), m.get("SOL")
        if btc is None or eth is None or sol is None:
            continue
        if min(btc, eth, sol) < thr:
            continue
        nxt = by_day.get(days[i + 1])
        if not nxt:
            continue
        events.append(
            {
                "signal_day": day,
                "next_day": days[i + 1],
                "btc": round(btc * 100, 2),
                "eth": round(eth * 100, 2),
                "sol": round(sol * 100, 2),
                "min_major_pct": round(min(btc, eth, sol) * 100, 2),
                "next_pnl": round(float(nxt["day_pnl"]), 2),
                "next_ret_pct": round(float(nxt["day_ret_pct"]), 2),
                "next_sl": int(nxt.get("n_sl") or 0),
                "next_tp": int(nxt.get("n_tp") or 0),
            }
        )
    # same-day for contrast
    same = []
    for day in days:
        m = major_by_day.get(day) or {}
        btc, eth, sol = m.get("BTC"), m.get("ETH"), m.get("SOL")
        if btc is None or eth is None or sol is None:
            continue
        if min(btc, eth, sol) < thr:
            continue
        d = by_day[day]
        same.append(
            {
                "day": day,
                "pnl": round(float(d["day_pnl"]), 2),
                "ret_pct": round(float(d["day_ret_pct"]), 2),
            }
        )
    same_loss = sum(1 for x in same if x["pnl"] < -1e-9)
    return {
        "source": name,
        "thr_pct": round(thr * 100, 1),
        "n_daily": len(daily),
        "range": f"{days[0]}→{days[-1]}" if days else "-",
        "next_day": _summarize(events, daily),
        "same_day": {
            "n": len(same),
            "loss": same_loss,
            "loss_pct": round(100.0 * same_loss / max(1, len(same)), 1),
            "mean_pnl": round(sum(x["pnl"] for x in same) / max(1, len(same)), 2) if same else 0,
        },
        "events": events,
    }


def main() -> int:
    print("loading majors 1H…", flush=True)
    major_rows = {inst: load_stored_candles(inst, "1H") for inst in MAJORS}
    # union of days from BTC
    days_set: set[str] = set()
    for r in major_rows["BTC-USDT-SWAP"]:
        days_set.add(datetime.fromtimestamp(int(r[0]) / 1000, BJ).strftime("%Y-%m-%d"))
    days = sorted(days_set)
    # only last ~400d enough
    days = days[-450:]
    major_by_day: dict[str, dict] = {}
    for day in days:
        major_by_day[day] = {
            k.split("-")[0]: _day_ret(major_rows[k], day) for k in MAJORS
        }
    print(f"major days={len(days)} {days[0]}→{days[-1]}", flush=True)

    thr_list = [0.01, 0.02, 0.03, 0.04]
    report: dict = {
        "question": "BTC+ETH+SOL all >= thr on day D → strategy loss on D+1?",
        "parity_note": "Uses existing BT daily CSVs (not a fresh 8slot hold18 full-year run). Primary: no_window topup + 6slot last1y.",
        "by_source": {},
    }
    lines = [
        "=== BTC+ETH+SOL 普涨 → 次日策略亏损？ ===",
        report["parity_note"],
        "",
    ]

    for name, path in DAILY_SOURCES:
        if not path.exists():
            print(f"skip missing {path.name}", flush=True)
            continue
        daily = _load_daily(path)
        if len(daily) < 10:
            print(f"skip short {name} n={len(daily)}", flush=True)
            continue
        print(f"analyze {name} n={len(daily)}…", flush=True)
        blocks = []
        for thr in thr_list:
            blocks.append(analyze_source(name, daily, major_by_day, thr))
        report["by_source"][name] = blocks

        lines.append(f"## {name}  ({daily[0]['day']}→{daily[-1]['day']}, n={len(daily)})")
        lines.append(
            f"{'thr':>5} {'n':>4} {'次日亏%':>8} {'基线亏%':>8} {'lift_pp':>8} "
            f"{'次日均pnl':>10} {'同日亏%':>8} {'同日均pnl':>10}"
        )
        for b in blocks:
            nd = b["next_day"]
            sd = b["same_day"]
            if not nd.get("n"):
                lines.append(f"{b['thr_pct']:>4.0f}% {'0':>4}  (no events)")
                continue
            lines.append(
                f"{b['thr_pct']:>4.0f}% {nd['n']:4d} {nd['next_loss_pct']:7.1f}% "
                f"{nd['baseline_loss_pct']:7.1f}% {nd['lift_vs_baseline_pp']:+7.1f} "
                f"{nd['mean_next_pnl']:+10.1f} {sd['loss_pct']:7.1f}% {sd['mean_pnl']:+10.1f}"
            )
        # detail for 3%
        b3 = next(x for x in blocks if abs(x["thr_pct"] - 3.0) < 1e-9)
        nd = b3["next_day"]
        lines.append(f"  @3%: events={nd.get('n',0)} next_loss={nd.get('next_loss')}/"
                     f"{nd.get('n')} ({nd.get('next_loss_pct')}%) "
                     f"mean_next_pnl={nd.get('mean_next_pnl')} "
                     f"mean_sl={nd.get('mean_sl')} mean_tp={nd.get('mean_tp')}")
        if nd.get("n"):
            lines.append("  worst next days:")
            for e in nd.get("worst5") or []:
                lines.append(
                    f"    {e['signal_day']}→{e['next_day']} "
                    f"maj={e['btc']}/{e['eth']}/{e['sol']}% "
                    f"next_pnl={e['next_pnl']:+.1f} sl={e['next_sl']} tp={e['next_tp']}"
                )
        lines.append("")

    # verdict from primary source
    primary = report["by_source"].get("live_no_window_1y_topup500") or next(
        iter(report["by_source"].values()), None
    )
    if primary:
        b3 = next(x for x in primary if abs(x["thr_pct"] - 3.0) < 1e-9)
        nd = b3["next_day"]
        if nd.get("n", 0) >= 5:
            # universal if loss rate clearly above baseline (e.g. +15pp) and >=70%
            universal = nd["next_loss_pct"] >= 70 and nd["lift_vs_baseline_pp"] >= 15
            mild = nd["next_loss_pct"] >= 55 and nd["lift_vs_baseline_pp"] >= 5
            if universal:
                verd = "有偏强普遍性：普涨≥3% 后次日亏损明显高于基线"
            elif mild:
                verd = "有弱/中等倾向，但谈不上普遍铁律"
            else:
                verd = "没有明显普遍性：次日亏率和基线差不多，或样本不足"
            report["verdict"] = {
                "text": verd,
                "source": b3["source"],
                "n": nd["n"],
                "next_loss_pct": nd["next_loss_pct"],
                "baseline_loss_pct": nd["baseline_loss_pct"],
                "lift_pp": nd["lift_vs_baseline_pp"],
            }
            lines.append("## VERDICT")
            lines.append(
                f"{verd}  (source={b3['source']} n={nd['n']} "
                f"next_loss={nd['next_loss_pct']}% vs baseline={nd['baseline_loss_pct']}% "
                f"lift={nd['lift_vs_baseline_pp']:+.1f}pp)"
            )

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
