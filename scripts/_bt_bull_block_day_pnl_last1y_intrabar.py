#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""最近1年：BTC bull 日盈亏 — INTRABAR 下钻版.

Same as _bt_bull_block_day_pnl_last1y.py but intrabar 30m→1s on TP+SL dual.
"""
from __future__ import annotations

import gc
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")
os.environ.setdefault("BT_INTRA_MAX_FILES", "20")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
MAX_SLOTS = 8
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "bull_block_day_pnl_last1y_intrabar.json"
TXT = OUT.with_suffix(".txt")


def _sim_kw() -> dict:
    return dict(
        cool=False,
        tp=0.03,
        sl=0.10,
        max_slots=MAX_SLOTS,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=True,
        fullbook_loss_frac=0.75,
        fullbook_loss_flat=True,
        fullbook_loss_hold_h=1.0,
    )


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    print(
        "parity: bull-day PnL tag | last-1y | intrabar | no bull-block | compound eq*0.95/8",
        flush=True,
    )
    print("loading panel...", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t0 = int(last - 365 * bt.DAY_MS)
    maps = h18._trim(maps, t0 - TREND_PAD, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    del stamps_all
    gc.collect()
    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(f"range={rng} hours={len(stamps)} eq0={EQ0}", flush=True)

    closes = a6.build_bj_daily_closes(maps.get("BTC-USDT-SWAP") or {})
    bt.GATES["min_abs_ret"] = 0.10
    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
    ib.drop_cache_daily = True

    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        intrabar=ib,
        daily_path=FLOW / "bull_block_day_pnl_last1y_intrabar_daily.csv",
        **_sim_kw(),
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()

    by_regime: dict[str, dict] = defaultdict(
        lambda: {
            "days": 0,
            "trade_days": 0,
            "win_days": 0,
            "loss_days": 0,
            "flat_days": 0,
            "day_pnl_sum": 0.0,
            "enter_sum": 0,
        }
    )
    bull_days_detail: list[dict] = []

    for row in r.get("daily") or []:
        day = str(row.get("day") or "")
        if not day:
            continue
        regime = a6.trend_regime_at(closes, day)
        dp = float(row.get("day_pnl") or 0.0)
        ent = int(row.get("n_enter") or 0)
        rec = by_regime[regime]
        rec["days"] += 1
        rec["day_pnl_sum"] += dp
        rec["enter_sum"] += ent
        if ent > 0:
            rec["trade_days"] += 1
        if dp > 0.01:
            rec["win_days"] += 1
        elif dp < -0.01:
            rec["loss_days"] += 1
        else:
            rec["flat_days"] += 1
        if regime == "bull":
            bull_days_detail.append(
                {"day": day, "day_pnl": round(dp, 2), "n_enter": ent, "mtm": row.get("mtm")}
            )

    bull_trade = [d for d in bull_days_detail if d["n_enter"] > 0]
    bull = by_regime["bull"]
    bull_trade_pnl = sum(d["day_pnl"] for d in bull_trade)

    summary = {
        "window": "last1y",
        "range": rng,
        "eq0": EQ0,
        "method": "F_sl10 no bull-block; intrabar 30m→1s; tag day by BTC MA stack",
        "total_pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "by_regime": {k: dict(v) for k, v in sorted(by_regime.items())},
        "bull": {
            "calendar_days": bull["days"],
            "trade_days": bull["trade_days"],
            "no_trade_days": bull["days"] - bull["trade_days"],
            "day_pnl_all_bull_days": round(bull["day_pnl_sum"], 2),
            "day_pnl_on_bull_trade_days_only": round(bull_trade_pnl, 2),
            "avg_pnl_per_bull_day": round(bull["day_pnl_sum"] / max(bull["days"], 1), 2),
            "avg_pnl_per_bull_trade_day": round(
                bull_trade_pnl / max(len(bull_trade), 1), 2
            ),
            "win_days": bull["win_days"],
            "loss_days": bull["loss_days"],
            "flat_days": bull["flat_days"],
        },
        "bull_trade_days_list": bull_trade,
        "coarse_compare": str(FLOW / "bull_block_day_pnl_last1y_coarse.json"),
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "=== BTC bull 日盈亏 INTRABAR 最近1年 (假设不禁开) ===",
        f"range={rng} eq0={EQ0}",
        f"total_pnl={float(r.get('pnl') or 0):+.1f} end={r.get('equity_end')} dd={r.get('dd')}%",
        f"intrabar={r.get('n_intrabar')} fallback={r.get('n_intrabar_fallback')}",
        "",
        "按 regime:",
    ]
    for reg in ("bull", "range", "bear"):
        x = by_regime.get(reg) or {}
        if not x.get("days"):
            continue
        lines.append(
            f"  {reg:5s} days={x['days']} trade_days={x['trade_days']} "
            f"day_pnl_sum={x['day_pnl_sum']:+.1f} win/loss/flat={x['win_days']}/{x['loss_days']}/{x['flat_days']}"
        )
    b = summary["bull"]
    lines.extend(
        [
            "",
            "→ bull 日 (bull-block 会禁开):",
            f"  日历天={b['calendar_days']} 有开仓={b['trade_days']}",
            f"  bull 日 day_pnl 合计={b['day_pnl_all_bull_days']:+.1f}U",
            f"  有交易 bull 日合计={b['day_pnl_on_bull_trade_days_only']:+.1f}U",
            f"  盈/亏/平={b['win_days']}/{b['loss_days']}/{b['flat_days']}",
        ]
    )
    if bull_trade:
        lines.append("")
        lines.append("bull 有开仓日:")
        for d in bull_trade:
            lines.append(f"  {d['day']} pnl={d['day_pnl']:+.1f} ent={d['n_enter']}")
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    print(text, flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
