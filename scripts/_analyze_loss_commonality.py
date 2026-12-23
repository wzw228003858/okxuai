#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Analyze loss-day + losing-leg commonalities.

Sources:
  - daily: live_melt17_block_2021now_eq500_topup500_daily.csv
  - trades: optional *_trades.jsonl / keep_trades dump
"""
from __future__ import annotations

import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "runs" / "bt_flows" / "live_melt17_block_2021now_eq500_topup500_daily.csv"
TRADES = ROOT / "runs" / "bt_flows" / "live_melt17_block_last1y_eq500_trades.jsonl"
OUT = ROOT / "runs" / "bt_flows" / "loss_commonality_report.json"


def _f(r: dict, k: str) -> float:
    try:
        return float(r.get(k) or 0)
    except Exception:
        return 0.0


def analyze_daily(path: Path) -> dict:
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    loss = [r for r in rows if _f(r, "当日盈亏") < -1e-9]
    win = [r for r in rows if _f(r, "当日盈亏") > 1e-9]
    flat = [r for r in rows if abs(_f(r, "当日盈亏")) <= 1e-9]

    def bucket(pred):
        sub = [r for r in loss if pred(r)]
        return {
            "n": len(sub),
            "pct_of_loss_days": round(100.0 * len(sub) / max(1, len(loss)), 1),
            "pnl_sum": round(sum(_f(r, "当日盈亏") for r in sub), 1),
        }

    wd_n: Counter[str] = Counter()
    wd_pnl: dict[str, float] = defaultdict(float)
    for r in loss:
        d = datetime.strptime(r["日期"], "%Y-%m-%d")
        k = d.strftime("%a")
        wd_n[k] += 1
        wd_pnl[k] += _f(r, "当日盈亏")

    ym_pnl: dict[str, float] = defaultdict(float)
    ym_n: Counter[str] = Counter()
    for r in loss:
        ym = r["日期"][:7]
        ym_n[ym] += 1
        ym_pnl[ym] += _f(r, "当日盈亏")

    worst = sorted(loss, key=lambda r: _f(r, "当日盈亏"))[:20]
    return {
        "source": str(path),
        "n_days": len(rows),
        "n_win": len(win),
        "n_loss": len(loss),
        "n_flat": len(flat),
        "loss_pnl_sum": round(sum(_f(r, "当日盈亏") for r in loss), 1),
        "win_pnl_sum": round(sum(_f(r, "当日盈亏") for r in win), 1),
        "loss_avg_sl": round(mean(_f(r, "当日止损") for r in loss), 2) if loss else 0,
        "loss_avg_tp": round(mean(_f(r, "当日止盈") for r in loss), 2) if loss else 0,
        "loss_avg_ent": round(mean(_f(r, "当日开仓") for r in loss), 2) if loss else 0,
        "win_avg_sl": round(mean(_f(r, "当日止损") for r in win), 2) if win else 0,
        "win_avg_tp": round(mean(_f(r, "当日止盈") for r in win), 2) if win else 0,
        "win_avg_ent": round(mean(_f(r, "当日开仓") for r in win), 2) if win else 0,
        "buckets": {
            "sl>=3": bucket(lambda r: _f(r, "当日止损") >= 3),
            "sl>=2": bucket(lambda r: _f(r, "当日止损") >= 2),
            "sl>=1": bucket(lambda r: _f(r, "当日止损") >= 1),
            "sl=0": bucket(lambda r: _f(r, "当日止损") == 0),
            "maxhold>=1": bucket(lambda r: _f(r, "当日超时平") >= 1),
            "ent=0": bucket(lambda r: _f(r, "当日开仓") == 0),
            "topup>0": bucket(lambda r: _f(r, "当日补金") > 0),
            "ret<=-10%": bucket(lambda r: _f(r, "当日收益率%") <= -10),
            "ret<=-17%": bucket(lambda r: _f(r, "当日收益率%") <= -17),
        },
        "loss_by_weekday": {
            k: {"n": wd_n[k], "pnl": round(wd_pnl[k], 1)} for k in sorted(wd_n)
        },
        "worst20": [
            {
                "day": r["日期"],
                "pnl": _f(r, "当日盈亏"),
                "ret_pct": _f(r, "当日收益率%"),
                "sl": int(_f(r, "当日止损")),
                "tp": int(_f(r, "当日止盈")),
                "ent": int(_f(r, "当日开仓")),
                "maxhold": int(_f(r, "当日超时平")),
                "topup": _f(r, "当日补金"),
            }
            for r in worst
        ],
        "worst_months": sorted(
            (
                {"ym": ym, "n": ym_n[ym], "pnl": round(ym_pnl[ym], 1)}
                for ym in ym_pnl
            ),
            key=lambda x: x["pnl"],
        )[:12],
    }


def analyze_trades(path: Path) -> dict | None:
    if not path.exists():
        return None
    legs = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            legs.append(json.loads(line))
    loss = [t for t in legs if float(t.get("pnl") or 0) < -1e-9]
    win = [t for t in legs if float(t.get("pnl") or 0) > 1e-9]
    by_reason = Counter(str(t.get("reason") or "") for t in loss)
    by_inst = Counter(str(t.get("inst") or "") for t in loss)
    hold_loss = [float(t.get("hold_h") or 0) for t in loss]
    hold_win = [float(t.get("hold_h") or 0) for t in win]
    rank_loss = [float(t.get("rank_ret") or 0) for t in loss]
    rank_win = [float(t.get("rank_ret") or 0) for t in win]

    entry_hour: Counter[int] = Counter()
    exit_hour: Counter[int] = Counter()
    for t in loss:
        try:
            entry_hour[datetime.fromtimestamp(int(t["entry_ts"]) / 1000).hour] += 1
            exit_hour[datetime.fromtimestamp(int(t["exit_ts"]) / 1000).hour] += 1
        except Exception:
            pass

    # hold buckets for SL only
    sl = [t for t in loss if str(t.get("reason")) in ("sl", "liq")]
    mh = [t for t in loss if str(t.get("reason")) == "maxhold"]
    hold_sl = [float(t.get("hold_h") or 0) for t in sl]

    def hold_hist(xs: list[float]) -> dict:
        bins = [("0-1h", 0, 1), ("1-3h", 1, 3), ("3-6h", 3, 6), ("6-12h", 6, 12), ("12-18h", 12, 18.01)]
        out = {}
        for name, a, b in bins:
            out[name] = sum(1 for x in xs if a <= x < b)
        return out

    return {
        "source": str(path),
        "n_legs": len(legs),
        "n_loss": len(loss),
        "n_win": len(win),
        "loss_pnl_sum": round(sum(float(t.get("pnl") or 0) for t in loss), 1),
        "win_pnl_sum": round(sum(float(t.get("pnl") or 0) for t in win), 1),
        "loss_by_reason": dict(by_reason.most_common()),
        "loss_pnl_by_reason": {
            k: round(
                sum(float(t.get("pnl") or 0) for t in loss if str(t.get("reason")) == k),
                1,
            )
            for k in by_reason
        },
        "top_loss_inst": [
            {"inst": i, "n": n, "pnl": round(sum(float(t.get("pnl") or 0) for t in loss if t.get("inst") == i), 1)}
            for i, n in by_inst.most_common(15)
        ],
        "hold_h": {
            "loss_med": round(median(hold_loss), 2) if hold_loss else 0,
            "loss_mean": round(mean(hold_loss), 2) if hold_loss else 0,
            "win_med": round(median(hold_win), 2) if hold_win else 0,
            "win_mean": round(mean(hold_win), 2) if hold_win else 0,
            "sl_hist": hold_hist(hold_sl),
            "maxhold_n": len(mh),
            "sl_n": len(sl),
        },
        "rank_ret_open24": {
            "loss_med": round(median(rank_loss), 4) if rank_loss else 0,
            "loss_mean": round(mean(rank_loss), 4) if rank_loss else 0,
            "win_med": round(median(rank_win), 4) if rank_win else 0,
            "win_mean": round(mean(rank_win), 4) if rank_win else 0,
        },
        "loss_entry_hour_utc": dict(sorted(entry_hour.items())),
        "loss_exit_hour_utc": dict(sorted(exit_hour.items())),
    }


def main() -> int:
    trades_path = Path(sys.argv[1]) if len(sys.argv) > 1 else TRADES
    daily = analyze_daily(DAILY)
    trades = analyze_trades(trades_path)
    report = {
        "daily_loss_days": daily,
        "losing_legs": trades,
        "note": (
            "daily = 2021→now topup500 day PnL; "
            "legs = last1y keep_trades dump if present"
        ),
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
