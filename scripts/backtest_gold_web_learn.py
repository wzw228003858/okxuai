#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Learn from public gold playbooks → implement → hunt daily equity 2–5%.

Sources distilled:
- Asia box → London breakout (Bitget / MQL LondonBreakout / United Kings)
- Asia sweep then reverse (SMC/ICT Judas simplified)
- NY/COMEX-style ORB window (GC 15m ORB idea → UTC afternoon window)
- Killzone time filter (London + NY only)

Target: calendar-day equity return mostly in 2–5%, few red days, since 2026-06-01, eq=4500.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from fix_xau_orb_v3 import tf_bias_map  # noqa: E402
from search_xau_orb import utc_hour  # noqa: E402
import search_xau_native as base  # noqa: E402
from diagnose_xau_orb import sim_trades  # noqa: E402
from search_friend_xau_daily import fill_calendar  # noqa: E402
from search_friend_curve import summarize_eod, day_id  # noqa: E402

CACHE = ROOT / "data" / "candles" / "XAU_USDT_SWAP_1m.json"
OUT = ROOT / "runs" / "backtest_gold_web_learn.json"
REC = ROOT / "runs" / "recommend_gold_web_learn.json"
base.CT = 0.001
EQ0 = 4500.0
JUN1 = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp() * 1000)
SL, RR = 22.0, 1.5


def make_asia_london(
    candles,
    *,
    asia_start=0,
    asia_end=7,
    trade_end=16,
    buffer=1.5,
    min_range=5.0,
    max_range=40.0,
    sl_pts=22.0,
    rr=1.5,
    require_1h=True,
    once=True,
    confirm_close=True,
):
    """Asia range breakout into London (web classic)."""
    _o, h, l, c = base.prep(candles)
    day_box = {}
    for row in candles:
        ts = int(row[0])
        hr = utc_hour(ts)
        day = ts // 86400000
        if asia_start <= hr < asia_end:
            if day not in day_box:
                day_box[day] = [float("-inf"), float("inf")]
            day_box[day][0] = max(day_box[day][0], float(row[2]))
            day_box[day][1] = min(day_box[day][1], float(row[3]))
    bias = tf_bias_map(candles, 60) if require_1h else {}
    traded = set()

    def signal_fn(i, rows):
        if i < 200:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if hr < asia_end or hr >= trade_end:
            return None
        day = ts // 86400000
        box = day_box.get(day)
        if not box or box[0] == float("-inf"):
            return None
        hi, lo = box
        rng = hi - lo
        if rng < min_range or rng > max_range:
            return None
        if once and day in traded:
            return None
        trend = bias.get(ts, "flat") if require_1h else "both"
        entry = float(rows[i + 1][1])
        # breakout with buffer
        if confirm_close:
            up = c[i] > hi + buffer and c[i - 1] <= hi + buffer
            dn = c[i] < lo - buffer and c[i - 1] >= lo - buffer
        else:
            up = c[i] > hi + buffer and c[i - 1] <= hi + buffer
            dn = c[i] < lo - buffer and c[i - 1] >= lo - buffer
        if up:
            if require_1h and trend != "buy":
                return None
            if once:
                traded.add(day)
            return ("buy", entry, entry - sl_pts, entry + sl_pts * rr, None)
        if dn:
            if require_1h and trend != "sell":
                return None
            if once:
                traded.add(day)
            return ("sell", entry, entry + sl_pts, entry - sl_pts * rr, None)
        return None

    return signal_fn


def make_asia_sweep_rev(
    candles,
    *,
    asia_start=0,
    asia_end=7,
    trade_end=12,
    sweep_pts=3.0,
    sl_pts=25.0,
    rr=1.8,
    require_1h=True,
    once=True,
):
    """Simplified Judas: London sweeps Asia H/L then closes back through level → reverse."""
    _o, h, l, c = base.prep(candles)
    day_box = {}
    for row in candles:
        ts = int(row[0])
        hr = utc_hour(ts)
        day = ts // 86400000
        if asia_start <= hr < asia_end:
            if day not in day_box:
                day_box[day] = [float("-inf"), float("inf")]
            day_box[day][0] = max(day_box[day][0], float(row[2]))
            day_box[day][1] = min(day_box[day][1], float(row[3]))
    bias = tf_bias_map(candles, 60) if require_1h else {}
    traded = set()
    # track if swept today
    swept_hi = set()
    swept_lo = set()

    def signal_fn(i, rows):
        if i < 200:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        day = ts // 86400000
        box = day_box.get(day)
        if not box or box[0] == float("-inf"):
            return None
        hi, lo = box
        # mark sweeps during London morning
        if asia_end <= hr < trade_end:
            if h[i] >= hi + sweep_pts:
                swept_hi.add(day)
            if l[i] <= lo - sweep_pts:
                swept_lo.add(day)
        if hr < asia_end or hr >= trade_end:
            return None
        if once and day in traded:
            return None
        trend = bias.get(ts, "flat") if require_1h else "both"
        entry = float(rows[i + 1][1])
        # reverse long: swept low, then close back above asia low
        if day in swept_lo and c[i] > lo and c[i - 1] <= lo:
            if require_1h and trend == "sell":
                return None
            if once:
                traded.add(day)
            return ("buy", entry, entry - sl_pts, entry + sl_pts * rr, None)
        if day in swept_hi and c[i] < hi and c[i - 1] >= hi:
            if require_1h and trend == "buy":
                return None
            if once:
                traded.add(day)
            return ("sell", entry, entry + sl_pts, entry - sl_pts * rr, None)
        return None

    return signal_fn


def make_ny_orb(
    candles,
    *,
    orb_start=12,
    orb_end=13,
    trade_end=20,
    buffer=1.0,
    min_range=4.0,
    max_range=35.0,
    sl_pts=22.0,
    rr=1.5,
    require_1h=True,
    once=True,
):
    """NY afternoon ORB (proxy for COMEX/NY expansion window on crypto XAU)."""
    _o, h, l, c = base.prep(candles)
    day_orb = {}
    for row in candles:
        ts = int(row[0])
        hr = utc_hour(ts)
        day = ts // 86400000
        if orb_start <= hr < orb_end:
            if day not in day_orb:
                day_orb[day] = [float("-inf"), float("inf")]
            day_orb[day][0] = max(day_orb[day][0], float(row[2]))
            day_orb[day][1] = min(day_orb[day][1], float(row[3]))
    bias = tf_bias_map(candles, 60) if require_1h else {}
    traded = set()

    def signal_fn(i, rows):
        if i < 200:
            return None
        ts = int(rows[i][0])
        hr = utc_hour(ts)
        if hr < orb_end or hr >= trade_end:
            return None
        day = ts // 86400000
        orb = day_orb.get(day)
        if not orb or orb[0] == float("-inf"):
            return None
        oh, ol = orb
        rng = oh - ol
        if rng < min_range or rng > max_range:
            return None
        if once and day in traded:
            return None
        trend = bias.get(ts, "flat") if require_1h else "both"
        entry = float(rows[i + 1][1])
        if c[i] > oh + buffer and c[i - 1] <= oh + buffer:
            if require_1h and trend != "buy":
                return None
            if once:
                traded.add(day)
            return ("buy", entry, entry - sl_pts, entry + sl_pts * rr, None)
        if c[i] < ol - buffer and c[i - 1] >= ol - buffer:
            if require_1h and trend != "sell":
                return None
            if once:
                traded.add(day)
            return ("sell", entry, entry + sl_pts, entry - sl_pts * rr, None)
        return None

    return signal_fn


def make_dual_session(candles, **kw):
    """London asia-break + NY orb, up to 2 trades/day (web: trade killzones only)."""
    a = make_asia_london(candles, once=True, trade_end=12, **{k: v for k, v in kw.items() if k in (
        "buffer", "min_range", "max_range", "sl_pts", "rr", "require_1h"
    )})
    n = make_ny_orb(candles, once=True, **{k: v for k, v in kw.items() if k in (
        "buffer", "min_range", "max_range", "sl_pts", "rr", "require_1h"
    )})
    # separate once flags already inside each
    def signal_fn(i, rows):
        return a(i, rows) or n(i, rows)

    return signal_fn


def make_dna_once(candles, **kw):
    from backtest_xau_orb_dna_1y import make_orb_dna

    return make_orb_dna(candles)


def eval_daily(rows, maker, sk, start_ts=JUN1, equity0=EQ0):
    warm_start = start_ts - 5 * 86400000
    warm = [r for r in rows if int(r[0]) >= warm_start]
    sig = maker(warm)
    trades = [t for t in sim_trades(warm, sig, equity0=equity0, **sk) if t["entry_ts"] >= start_ts]
    # build eod from trade exits
    eod = {}
    eq = equity0
    for t in sorted(trades, key=lambda x: x["exit_ts"]):
        eq += t["pnl"]
        eod[day_id(t["exit_ts"])] = eq
    end_ts = int(warm[-1][0])
    eod_full = fill_calendar(eod, start_ts, end_ts, equity0)
    st = summarize_eod(eod_full, equity0)
    st["n_trades"] = len(trades)
    st["per_day"] = round(len(trades) / max(st["n_cal_days"], 1), 2)
    # days in 2-5% band
    # rebuild day rets
    days = sorted(eod_full)
    prev = equity0
    band = 0
    for d in days:
        ret = (eod_full[d] - prev) / prev * 100 if prev else 0
        if 2 <= ret <= 5:
            band += 1
        prev = eod_full[d]
    st["days_in_2_5"] = band
    st["pct_days_in_2_5"] = round(band / len(days) * 100, 1) if days else 0
    return st


def main() -> int:
    rows = json.loads(CACHE.read_text(encoding="utf-8"))
    print(f"XAU days≈{len(rows)/1440:.1f} target daily 2-5% since Jun1 eq={EQ0}", flush=True)

    variants = []
    # Asia-London grid
    for buf in (0.5, 1.5, 3.0):
        for rr in (1.2, 1.5, 2.0):
            for sl in (18, 22, 28):
                for req in (True, False):
                    for mn, mx in ((5, 25), (5, 40), (8, 30)):
                        variants.append(
                            (
                                f"asia_lon_b{buf}_rr{rr}_sl{sl}_1h{int(req)}_r{mn}-{mx}",
                                lambda c, b=buf, r=rr, s=sl, q=req, n=mn, x=mx: make_asia_london(
                                    c, buffer=b, rr=r, sl_pts=s, require_1h=q, min_range=n, max_range=x
                                ),
                            )
                        )
    # Sweep reverse
    for sw in (2.0, 4.0, 6.0):
        for rr in (1.5, 2.0):
            for req in (True, False):
                variants.append(
                    (
                        f"sweep_sw{sw}_rr{rr}_1h{int(req)}",
                        lambda c, w=sw, r=rr, q=req: make_asia_sweep_rev(
                            c, sweep_pts=w, rr=r, require_1h=q, sl_pts=25
                        ),
                    )
                )
    # NY ORB
    for buf in (0.5, 1.5):
        for rr in (1.2, 1.5, 2.0):
            for req in (True, False):
                variants.append(
                    (
                        f"ny_b{buf}_rr{rr}_1h{int(req)}",
                        lambda c, b=buf, r=rr, q=req: make_ny_orb(
                            c, buffer=b, rr=r, require_1h=q, sl_pts=22
                        ),
                    )
                )
    # Dual killzone
    for rr in (1.2, 1.5):
        for req in (True,):
            variants.append(
                (
                    f"dual_rr{rr}_1h{int(req)}",
                    lambda c, r=rr, q=req: make_dual_session(c, rr=r, require_1h=q, sl_pts=22, buffer=1.5, min_range=5, max_range=35),
                )
            )
    # DNA baseline
    variants.append(("dna_once", lambda c: make_dna_once(c)))

    # subsample
    step = max(1, len(variants) // 80)
    variants = variants[::step]
    print(f"variants={len(variants)}", flush=True)

    risk_grid = [
        (0.03, 10, 0.5),
        (0.04, 10, 0.65),
        (0.05, 12, 0.7),
        (0.08, 15, 0.8),
        (0.10, 20, 0.9),
    ]

    hits = []
    for vi, (name, maker) in enumerate(variants, 1):
        for risk, lever, cap in risk_grid:
            sk = dict(max_hold=360, cool=20, risk_frac=risk, margin_cap=cap, lever=lever)
            try:
                st = eval_daily(rows, maker, sk)
            except Exception:
                continue
            if st["n_trades"] < 10:
                continue
            # score toward 2-5% daily profile
            # prefer: high pct in band, high green, avg_ret in [1.5, 5], low red
            avg = st["avg_ret"]
            score = (
                st["pct_days_in_2_5"] * 3
                + st["green_rate"] * 1.5
                + (20 if 1.5 <= avg <= 5 else 0)
                + (40 if 2 <= avg <= 5 else 0)
                - st["red"] * 2
                - max(0, avg - 5) * 5
                - max(0, 1.5 - avg) * 3
            )
            row = {
                "name": name,
                "risk_frac": risk,
                "lever": lever,
                "margin_cap": cap,
                **st,
                "score": round(score, 2),
                "hit_2_5_goal": st["avg_ret"] >= 2 and st["avg_ret"] <= 5 and st["green_rate"] >= 80 and st["red"] <= 5,
                "near_2_5": st["avg_ret"] >= 1.5 and st["green_rate"] >= 70 and st["red"] <= 10,
            }
            hits.append(row)
        if vi % 10 == 0 and hits:
            b = max(hits, key=lambda x: x["score"])
            print(
                f"... {vi}/{len(variants)} best={b['name']} avg={b['avg_ret']} G={b['green_rate']}% "
                f"band={b['pct_days_in_2_5']}% red={b['red']} score={b['score']}",
                flush=True,
            )

    hits.sort(key=lambda x: (x["hit_2_5_goal"], x["near_2_5"], x["score"], x["avg_ret"]), reverse=True)
    print("\n=== TOP ===", flush=True)
    for h in hits[:20]:
        print(
            f"hit={h['hit_2_5_goal']} near={h['near_2_5']} avg={h['avg_ret']:5.2f} G={h['green_rate']:5.1f}% "
            f"band2-5={h['pct_days_in_2_5']:5.1f}% red={h['red']:2d} n={h['n_trades']:3d} "
            f"pnl={h['pnl']:8.1f} r={h['risk_frac']} L={h['lever']}  {h['name']}",
            flush=True,
        )

    goal = [h for h in hits if h["hit_2_5_goal"]]
    near = [h for h in hits if h["near_2_5"]]
    report = {
        "learned_from_web": [
            "Asia range → London breakout (+ buffer, range filter)",
            "Asia liquidity sweep then reverse (Judas/SMC simplified)",
            "NY session ORB / killzone",
            "Dual London+NY sessions",
            "Risk per trade sized; not all-day scalping",
        ],
        "sources": [
            "unitedkings London breakout XAUUSD",
            "Bitget 伦敦突破法",
            "ICT/SMC London Judas + killzones",
            "GC ORB COMEX open idea → NY UTC window",
            "MQL GoldLondonBreakout Asia→London",
        ],
        "equity0": EQ0,
        "period": "2026-06-01→cache end",
        "n_hits": len(hits),
        "n_goal_2_5": len(goal),
        "n_near": len(near),
        "top": hits[:30],
        "best": hits[0] if hits else None,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(
        json.dumps(
            {
                "name": "gold_web_learn_daily_2_5",
                "live": False,
                "target": "日历日权益综合收益约 2%–5%，尽量少红盘",
                "found_goal": len(goal) > 0,
                "found_near": len(near) > 0,
                "best_effort": hits[0] if hits else None,
                "verdict": (
                    "网上黄金主流玩法已实现并回测；仍未稳定达到「日终 2–5% 且高绿盘」。"
                    if not goal
                    else "找到达标配置（需防过拟合，仅 Jun1 样本）"
                ),
                "practical_note": "公开资料普遍建议单笔风险1–2%、做时段而非刷整天；没有人把「每天权益+2~5%」写成可验证常态。",
                "detail": str(OUT),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\ngoal={len(goal)} near={len(near)}", flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
