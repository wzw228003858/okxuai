# -*- coding: utf-8 -*-
"""Per-trade arithmetic audit for sk0 apr/may."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
FEE_TOL = 0.004  # allow ~0.4% fee/slippage vs pure px*margin*lev


def audit(lab: str, seed: float = 500.0) -> None:
    trades = json.loads((FLOW / f"F_trades_A_bj01_rva_sk0_{lab}.json").read_text(encoding="utf-8"))
    end_eq = trades[-1]["eq_after"] if trades else seed
    sum_pnl = sum(t["pnl"] for t in trades)
    print(f"\n======== {lab} n={len(trades)} ========")
    print(f"sum_pnl={sum_pnl:+.2f}  seed+sum={seed+sum_pnl:.2f}  last_eq_after={end_eq:.2f}  gap={end_eq-(seed+sum_pnl):+.2f}")

    bad_arith = []
    bad_side = []
    bad_candle = []
    huge = []
    for t in trades:
        ep, xp = float(t["entry_px"]), float(t["exit_px"])
        margin = float(t["margin"])
        pnl = float(t["pnl"])
        side = str(t["side"])
        if ep <= 0 or xp <= 0 or margin <= 0:
            bad_arith.append((t, "nonpositive"))
            continue
        px_ret = (xp / ep - 1.0) if side == "long" else (ep - xp) / ep
        # infer lev from recorded fields if present
        # pnl ≈ margin * lev * px_ret
        if abs(px_ret) < 1e-12:
            lev_impl = None
            expect = 0.0
        else:
            lev_impl = pnl / (margin * px_ret)
            expect = margin * 5.0 * px_ret  # book uses lv~5
        # check stated px_ret if any
        stated = t.get("px_ret")
        if stated is not None and abs(float(stated) - ((xp/ep-1) if side=="long" else (ep-xp)/ep)) > 1e-3:
            # short px_ret in trades might be (entry-exit)/entry
            pass
        # arithmetic vs lv=5
        err5 = abs(pnl - expect) / max(1.0, abs(expect), abs(pnl))
        if err5 > FEE_TOL and abs(pnl) > 1.0:
            bad_arith.append((t, f"lv5_err={err5:.3%} impl_lev={lev_impl}"))
        if abs(pnl) > 2000:
            huge.append(t)
        # side vs rank_ret
        rr = t.get("rank_ret")
        if rr is not None:
            if side == "long" and float(rr) < 0:
                bad_side.append(t)
            if side == "short" and float(rr) > 0:
                bad_side.append(t)

    print(f"arith_suspicious={len(bad_arith)} side_vs_rank_bad={len(bad_side)} |pnl|>2000={len(huge)}")
    if bad_arith[:8]:
        print("  arith samples:")
        for t, why in bad_arith[:8]:
            ep, xp = t["entry_px"], t["exit_px"]
            pr = (xp / ep - 1) if t["side"] == "long" else (ep - xp) / ep
            print(
                f"    {t['day']} {t['inst']} {t['side']} {t['reason']} "
                f"pnl={t['pnl']:+.1f} m={t['margin']:.1f} px_ret={pr:+.4f} {why}"
            )

    # eq_after chain
    eq = seed
    chain_bad = 0
    for t in trades:
        eq2 = float(t["eq_after"])
        expect = eq + float(t["pnl"])
        if abs(eq2 - expect) > 0.15:
            chain_bad += 1
            if chain_bad <= 5:
                print(
                    f"  chain break {t['day']} {t['inst']}: prev+pnl={expect:.2f} eq_after={eq2:.2f}"
                )
        eq = eq2
    print(f"eq_after chain breaks (>0.15): {chain_bad}")

    # top 10 winners — verify vs 1m candle path
    print("\n--- top 10 winners: candle spot-check ---")
    tops = sorted(trades, key=lambda x: -x["pnl"])[:10]
    for t in tops:
        ok, detail = _candle_check(t)
        flag = "OK" if ok else "MISMATCH"
        print(
            f"  {flag} {t['day']} {t['inst']:22} {t['side']:5} {t['reason']:12} "
            f"pnl={t['pnl']:+8.1f} ret≈{_trade_ret(t):+.2%} m={t['margin']:.0f} "
            f"rr={t.get('rank_ret')} {detail}"
        )

    # tip concentration
    print("\n--- |rank_ret| bands ---")
    bands = [(0, 0.05), (0.05, 0.10), (0.10, 0.20), (0.20, 0.50), (0.50, 9)]
    for lo, hi in bands:
        xs = [t for t in trades if t.get("rank_ret") is not None and lo <= abs(float(t["rank_ret"])) < hi]
        if not xs:
            continue
        print(
            f"  |rr|[{lo:.0%},{hi:.0%}) n={len(xs):3} sum={sum(t['pnl'] for t in xs):+9.1f} "
            f"avg={sum(t['pnl'] for t in xs)/len(xs):+7.1f}"
        )

    # day 4/27 and 5/20 detail
    focus = {
        "apr26": ["2026-04-27", "2026-04-23", "2026-04-25"],
        "may26": ["2026-05-20", "2026-05-21", "2026-05-26"],
    }.get(lab, [])
    for d in focus:
        xs = [t for t in trades if t["day"] == d]
        print(f"\n--- focus day {d} n={len(xs)} day_pnl={sum(t['pnl'] for t in xs):+.1f} ---")
        for t in sorted(xs, key=lambda x: -x["pnl"]):
            print(
                f"  {t['inst']:22} {t['side']:5} {t['reason']:12} "
                f"pnl={t['pnl']:+8.1f} hold={t['hold_h']:.1f}h "
                f"entry={t['entry_bj'][5:16]} exit={t['exit_bj'][5:16]} "
                f"rr={t.get('rank_ret')} ret={_trade_ret(t):+.2%}"
            )


def _trade_ret(t: dict) -> float:
    ep, xp = float(t["entry_px"]), float(t["exit_px"])
    if t["side"] == "long":
        return xp / ep - 1.0
    return (ep - xp) / ep


def _candle_check(t: dict) -> tuple[bool, str]:
    """Check entry/exit px within 1m bar range around timestamps."""
    inst = t["inst"]
    et, xt = int(t["entry_ts"]), int(t["exit_ts"])
    ep, xp = float(t["entry_px"]), float(t["exit_px"])
    try:
        rows = load_stored_candles(inst, "1m")
    except Exception as e:
        return False, f"no_candles:{e}"
    by = {int(r[0]): r for r in rows}

    def near(ts: int, px: float, kind: str) -> str:
        # bar open ts = floor minute
        minute = (ts // 60_000) * 60_000
        # entry may use fill within minute; check ±2m
        ok = False
        lo = hi = None
        for off in (0, -60_000, 60_000, -120_000, 120_000):
            r = by.get(minute + off)
            if not r:
                continue
            o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
            lo = l if lo is None else min(lo, l)
            hi = h if hi is None else max(hi, h)
            if l - 1e-12 <= px <= h + 1e-12:
                ok = True
        if ok:
            return f"{kind}=in_1m"
        if lo is None:
            return f"{kind}=no_bar"
        # allow small outside for fee/mark
        if lo * 0.98 <= px <= hi * 1.02:
            return f"{kind}=near_1m"
        return f"{kind}=OUT px={px} band=[{lo},{hi}]"

    e = near(et, ep, "entry")
    x = near(xt, xp, "exit")
    ok = ("OUT" not in e) and ("OUT" not in x) and ("no_bar" not in e) and ("no_bar" not in x)
    return ok, f"{e}; {x}"


if __name__ == "__main__":
    for lab in ("apr26", "may26"):
        audit(lab)
