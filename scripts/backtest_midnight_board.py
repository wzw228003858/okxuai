#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Midnight gainer/loser board strategies — backtest only (no live).

Daily ranking from OKX USDT-SWAP 1D candles (UTC day boundary).
Proxy for「每天打榜」: rank by prior-day return, enter next open, exit that close
(or hold N days). Sweeps momentum / fade / bounce / long-short.
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import (  # noqa: E402
    fetch_history_candles,
    fetch_tip_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

OUT = ROOT / "runs" / "backtest_midnight_board.json"
REC = ROOT / "runs" / "recommend_midnight_board.json"
CACHE_DIR = ROOT / "data" / "candles" / "board_1d"
EQ0 = 500.0
FEE = 0.0005  # taker one-way; round-trip 2*FEE
LEVER = 2.0  # keep modest — board names are noisy
MAX_NAMES = 60
MIN_DAYS = 120
# Universe: 近90日日均 quote 成交额下限
MIN_AVG_QUOTE_VOL = 5_000_000.0
# 打榜日：用「排名用的那一日」(昨日) quote 成交额再卡一道，太小直接不进榜
MIN_DAY_QUOTE_VOL = 8_000_000.0
BASE = "https://www.okx.com"


def _get(path: str, params: dict | None = None, retries: int = 6) -> dict:
    sess = requests.Session()
    sess.trust_env = True
    last = None
    for i in range(retries):
        try:
            r = sess.get(f"{BASE}{path}", params=params or {}, timeout=30)
            r.raise_for_status()
            j = r.json()
            if str(j.get("code")) != "0":
                raise RuntimeError(j)
            return j
        except Exception as e:
            last = e
            time.sleep(min(1.5 * (i + 1), 10))
    raise RuntimeError(f"GET {path} failed: {last}")


def pick_universe(n: int = MAX_NAMES) -> list[str]:
    """Top USDT-SWAP by 24h quote volume; skip weird tickers."""
    tickers = _get("/api/v5/market/tickers", {"instType": "SWAP"}).get("data") or []
    rows = []
    for t in tickers:
        inst = str(t.get("instId") or "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        base = inst.split("-")[0]
        # skip leveraged / unusual
        if any(x in base for x in ("UP", "DOWN", "BULL", "BEAR", "3L", "3S", "5L", "5S")):
            continue
        try:
            vol = float(t.get("volCcy24h") or t.get("vol24h") or 0)
            last = float(t.get("last") or 0)
        except Exception:
            continue
        if last <= 0 or vol <= 0:
            continue
        rows.append((vol, inst))
    rows.sort(reverse=True)
    # always keep majors first if present
    picked = []
    for maj in ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"):
        if any(i == maj for _, i in rows) and maj not in picked:
            picked.append(maj)
    for _, inst in rows:
        if inst not in picked:
            picked.append(inst)
        if len(picked) >= n:
            break
    return picked


def ensure_1d(inst: str, days: int = 400) -> list[list[str]]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    # reuse history store helper with custom path via load/save naming
    stored = load_stored_candles(inst, "1D")
    need = days + 5
    if len(stored) >= need:
        # light tip refresh
        try:
            tip = fetch_tip_candles(inst, "1D", limit=10)
            stored = merge_by_ts(stored, tip)
            save_stored_candles(inst, "1D", stored)
        except Exception as e:
            print(f"  tip skip {inst}: {e}", flush=True)
        return stored[-(need):]

    print(f"  fetch 1D {inst} ...", flush=True)
    try:
        hist = fetch_history_candles(inst, "1D", limit=100, max_pages=6, pause=0.12)
        tip = fetch_tip_candles(inst, "1D", limit=100)
        rows = merge_by_ts(stored, hist, tip)
        save_stored_candles(inst, "1D", rows)
        time.sleep(0.15)
        return rows[-(need):]
    except Exception as e:
        print(f"  FAIL {inst}: {e}", flush=True)
        return stored


def candle_quote_vol(row: list[str]) -> float:
    """OKX 1D: [ts,o,h,l,c,vol,volCcy,volCcyQuote,...]."""
    try:
        if len(row) > 7 and row[7] not in ("", None):
            return float(row[7])
        if len(row) > 6:
            return float(row[6]) * float(row[4])
    except Exception:
        return 0.0
    return 0.0


@dataclass
class DayBook:
    ts: int
    rets: dict[str, float]  # prior-day return used for ranking (volume-eligible only)
    opens: dict[str, float]
    highs: dict[str, float]
    lows: dict[str, float]
    closes: dict[str, float]
    rank_vols: dict[str, float]  # prior-day quote vol (heat used for gate)
    n_raw: int = 0  # names before vol gate
    n_eligible: int = 0


def build_books(
    panel: dict[str, list[list[str]]],
    *,
    min_day_quote: float = MIN_DAY_QUOTE_VOL,
) -> list[DayBook]:
    """Align by candle open ts. Rank day t by close-to-close of day t-1; trade day t OHLC.

    Heat gate: only names whose *prior-day* quote volume >= min_day_quote can enter the board.
    """
    # ts -> inst -> (o,h,l,c,qvol)
    by_ts: dict[int, dict[str, tuple[float, float, float, float, float]]] = {}
    for inst, rows in panel.items():
        for r in rows:
            ts = int(r[0])
            o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
            by_ts.setdefault(ts, {})[inst] = (o, h, l, c, candle_quote_vol(r))
    tss = sorted(by_ts)
    books: list[DayBook] = []
    for i in range(2, len(tss)):
        ts = tss[i]
        prev = tss[i - 1]
        prev2 = tss[i - 2]
        rets: dict[str, float] = {}
        opens: dict[str, float] = {}
        highs: dict[str, float] = {}
        lows: dict[str, float] = {}
        closes: dict[str, float] = {}
        rank_vols: dict[str, float] = {}
        n_raw = 0
        for inst, (o, h, l, c, _qv) in by_ts[ts].items():
            if inst not in by_ts[prev] or inst not in by_ts[prev2]:
                continue
            if o <= 0:
                continue
            po, ph, pl, pc, pq = by_ts[prev][inst]
            pc2 = by_ts[prev2][inst][3]
            if pc <= 0 or pc2 <= 0:
                continue
            n_raw += 1
            # 热度：排名日(昨日)成交额太小 → 不进涨跌榜
            if pq < min_day_quote:
                continue
            rets[inst] = pc / pc2 - 1.0
            opens[inst] = o
            highs[inst] = h
            lows[inst] = l
            closes[inst] = c
            rank_vols[inst] = pq
        if len(rets) >= 8:
            books.append(
                DayBook(
                    ts=ts,
                    rets=rets,
                    opens=opens,
                    highs=highs,
                    lows=lows,
                    closes=closes,
                    rank_vols=rank_vols,
                    n_raw=n_raw,
                    n_eligible=len(rets),
                )
            )
    return books


def pick_sides(book: DayBook, kind: str, top_n: int) -> list[tuple[str, str]]:
    """Return list of (inst, side) side in buy|sell. Board already volume-gated."""
    if len(book.rets) < max(top_n, 3):
        return []
    items = sorted(book.rets.items(), key=lambda x: x[1], reverse=True)
    gainers = [i for i, _ in items[:top_n]]
    losers = [i for i, _ in items[-top_n:]]
    out: list[tuple[str, str]] = []
    if kind == "mom_long_gain":
        out = [(i, "buy") for i in gainers]
    elif kind == "fade_short_gain":
        out = [(i, "sell") for i in gainers]
    elif kind == "bounce_long_lose":
        out = [(i, "buy") for i in losers]
    elif kind == "crush_short_lose":
        out = [(i, "sell") for i in losers]
    elif kind == "ls_longlose_shortgain":
        out = [(i, "buy") for i in losers] + [(i, "sell") for i in gainers]
    elif kind == "ls_longgain_shortlose":
        out = [(i, "buy") for i in gainers] + [(i, "sell") for i in losers]
    elif kind == "mom_long_gain_ex_btceth":
        g = [i for i, _ in items if not i.startswith(("BTC-", "ETH-"))][:top_n]
        out = [(i, "buy") for i in g]
    elif kind == "bounce_long_lose_ex_btceth":
        l = [i for i, _ in reversed(items) if not i.startswith(("BTC-", "ETH-"))][:top_n]
        out = [(i, "buy") for i in l]
    return out


def day_pnl(
    book: DayBook,
    legs: list[tuple[str, str]],
    *,
    tp: float | None,
    sl: float | None,
    bankroll: float,
    fee: float = FEE,
    lever: float = LEVER,
) -> float:
    """Equal-margin legs sized off fixed bankroll (no lottery compounding)."""
    if not legs:
        return 0.0
    legs = [(i, s) for i, s in legs if i in book.opens]
    if not legs:
        return 0.0
    margin_each = bankroll / len(legs)
    pnl = 0.0
    for inst, side in legs:
        o = book.opens[inst]
        h, l, c = book.highs[inst], book.lows[inst], book.closes[inst]
        notional = margin_each * lever
        fees = notional * fee * 2
        if side == "buy":
            hit_sl = sl is not None and l <= o * (1 - sl)
            hit_tp = tp is not None and h >= o * (1 + tp)
            if hit_sl and hit_tp:
                ret = -sl
            elif hit_sl:
                ret = -sl
            elif hit_tp:
                ret = tp
            else:
                ret = (c - o) / o
        else:
            hit_sl = sl is not None and h >= o * (1 + sl)
            hit_tp = tp is not None and l <= o * (1 - tp)
            if hit_sl and hit_tp:
                ret = -sl
            elif hit_sl:
                ret = -sl
            elif hit_tp:
                ret = tp
            else:
                ret = (o - c) / o
        # clamp single-leg day move to ±25% for sanity on illiquid wicks
        ret = max(-0.25, min(0.25, float(ret)))
        pnl += notional * ret - fees
    return pnl


def run_strategy(
    books: list[DayBook],
    *,
    kind: str,
    top_n: int,
    tp: float | None,
    sl: float | None,
    equity0: float = EQ0,
    lever: float = LEVER,
) -> dict:
    eq = equity0
    peak = eq
    max_dd = 0.0
    trades = 0
    wins = 0
    for b in books:
        legs = pick_sides(b, kind, top_n)
        if not legs:
            continue
        # constant risk on seed bankroll (stable comparison across windows)
        pnl = day_pnl(b, legs, tp=tp, sl=sl, bankroll=equity0, lever=lever)
        eq += pnl
        trades += 1
        if pnl > 0:
            wins += 1
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
    days = max(len(books), 1)
    return {
        "n_days": len(books),
        "n": trades,
        "per_day": round(trades / days, 2),
        "win": round(wins / trades * 100, 2) if trades else 0,
        "pnl": round(eq - equity0, 2),
        "ret_pct": round((eq - equity0) / equity0 * 100, 2),
        "dd": round(max_dd, 2),
        "equity1": round(eq, 2),
    }


def window_books(books: list[DayBook], days: int) -> list[DayBook]:
    if days >= len(books):
        return books
    return books[-days:]


def avg_quote_vol(rows: list[list[str]]) -> float:
    vals = []
    for r in rows[-(90):]:
        try:
            # OKX: volCcyQuote at index 7 when present
            if len(r) > 7 and r[7] not in ("", None):
                vals.append(float(r[7]))
            elif len(r) > 6:
                vals.append(float(r[6]) * float(r[4]))
        except Exception:
            continue
    return sum(vals) / len(vals) if vals else 0.0


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--reuse", action="store_true", help="only use already-cached 1D coins")
    ap.add_argument("--lever", type=float, default=LEVER)
    ap.add_argument("--min-avg-vol", type=float, default=MIN_AVG_QUOTE_VOL)
    ap.add_argument("--min-day-vol", type=float, default=MIN_DAY_QUOTE_VOL)
    args = ap.parse_args()
    lever = float(args.lever)
    min_avg = float(args.min_avg_vol)
    min_day = float(args.min_day_vol)

    print("=== midnight board backtest ===", flush=True)
    if args.reuse:
        # scan candle store for *-USDT-SWAP_1D.json
        from okxuai.history import candles_dir

        universe = []
        for p in sorted(candles_dir().glob("*_USDT_SWAP_1D.json")):
            name = p.stem.replace("_USDT_SWAP_1D", "-USDT-SWAP").replace("_", "-")
            # fix double: BTC-USDT-SWAP style — stem is BTC_USDT_SWAP_1D
            parts = p.stem.split("_")
            if len(parts) >= 4 and parts[-1] == "1D":
                name = f"{parts[0]}-{parts[1]}-{parts[2]}"
            universe.append(name)
        print(f"reuse cached universe={len(universe)}", flush=True)
    else:
        universe = pick_universe(MAX_NAMES)
        print(
            f"universe={len(universe)}: {', '.join(x.split('-')[0] for x in universe[:15])}...",
            flush=True,
        )

    panel: dict[str, list[list[str]]] = {}
    for inst in universe:
        rows = ensure_1d(inst, days=400) if not args.reuse else load_stored_candles(inst, "1D")
        if args.reuse and len(rows) < MIN_DAYS:
            # try light tip only
            try:
                tip = fetch_tip_candles(inst, "1D", limit=5)
                rows = merge_by_ts(rows, tip)
            except Exception:
                pass
        if len(rows) < MIN_DAYS:
            print(f"  skip {inst} bars={len(rows)}", flush=True)
            continue
        aq = avg_quote_vol(rows)
        last = float(rows[-1][4])
        if aq < min_avg:
            print(f"  skip {inst} low_avg_vol quote≈{aq:.0f} < {min_avg:.0f}", flush=True)
            continue
        if last <= 0:
            continue
        panel[inst] = rows
        print(f"  ok {inst} bars={len(rows)} avg_quote≈{aq:.0f}", flush=True)

    books = build_books(panel, min_day_quote=min_day)
    elig = [b.n_eligible for b in books]
    raw = [b.n_raw for b in books]
    print(
        f"aligned days={len(books)} eligible/day≈{sum(elig)/max(len(elig),1):.1f} "
        f"(raw≈{sum(raw)/max(len(raw),1):.1f}) min_day_vol={min_day:.0f}",
        flush=True,
    )
    if len(books) < 60:
        print("not enough days", flush=True)
        return 2

    kinds = [
        "mom_long_gain",
        "fade_short_gain",
        "bounce_long_lose",
        "crush_short_lose",
        "ls_longlose_shortgain",
        "ls_longgain_shortlose",
        "mom_long_gain_ex_btceth",
        "bounce_long_lose_ex_btceth",
    ]
    tops = [1, 3, 5]
    exits = [
        (None, None, "eod"),
        (0.03, 0.02, "tp3_sl2"),
        (0.05, 0.03, "tp5_sl3"),
        (0.08, 0.04, "tp8_sl4"),
        (0.02, 0.015, "tp2_sl1.5"),
    ]
    windows = [30, 60, 90, 180, 365]

    results = []
    for kind in kinds:
        for top_n in tops:
            for tp, sl, ex_name in exits:
                row = {
                    "kind": kind,
                    "top_n": top_n,
                    "exit": ex_name,
                    "tp": tp,
                    "sl": sl,
                    "windows": {},
                }
                ok_long = True
                for d in windows:
                    if d > len(books):
                        continue
                    r = run_strategy(
                        window_books(books, d),
                        kind=kind,
                        top_n=top_n,
                        tp=tp,
                        sl=sl,
                        lever=lever,
                    )
                    row["windows"][f"{d}d"] = r
                    if d in (60, 180, 365) and r["pnl"] <= 0:
                        ok_long = False
                row["green_long"] = ok_long and all(
                    f"{d}d" in row["windows"] for d in (60, 180, 365)
                )
                # also require 30d green for "stable recent"
                row["green_all"] = row["green_long"] and row["windows"].get("30d", {}).get(
                    "pnl", -1
                ) > 0
                if "365d" in row["windows"]:
                    w = row["windows"]
                    row["score"] = (
                        w["365d"]["pnl"]
                        + 0.35 * w.get("180d", {}).get("pnl", 0)
                        + 0.2 * w.get("60d", {}).get("pnl", 0)
                        - 2.0 * w["365d"]["dd"]
                    )
                else:
                    row["score"] = -1e9
                results.append(row)

    results.sort(key=lambda x: x.get("score", -1e9), reverse=True)
    greens = [r for r in results if r.get("green_all")]
    green_long = [r for r in results if r.get("green_long")]

    # segment check for top candidates
    def segs(kind, top_n, tp, sl, n_seg=10):
        out = []
        goods = 0
        for s in range(n_seg):
            lo, hi = s * 30, (s + 1) * 30
            if hi > len(books):
                break
            chunk = books[-hi:] if lo == 0 else books[-hi:-lo]
            if len(chunk) < 10:
                break
            r = run_strategy(chunk, kind=kind, top_n=top_n, tp=tp, sl=sl, lever=lever)
            out.append(r["pnl"])
            goods += int(r["pnl"] > 0)
        return {"green_segs": f"{goods}/{len(out)}", "seg_pnls": [round(x, 1) for x in out]}

    picks = []
    for r in (greens or green_long or results)[:8]:
        p = dict(r)
        p["segments"] = segs(r["kind"], r["top_n"], r["tp"], r["sl"])
        picks.append(p)

    best = picks[0] if picks else None
    report = {
        "mode": "backtest_only",
        "equity0": EQ0,
        "lever": lever,
        "fee_one_way": FEE,
        "sizing": "fixed_bankroll_EQ0",
        "min_avg_quote_vol": min_avg,
        "min_day_quote_vol": min_day,
        "heat_gate": "prior-day volCcyQuote must pass min_day_quote_vol to enter board",
        "universe_n": len(panel),
        "universe": list(panel.keys()),
        "aligned_days": len(books),
        "method": "UTC 1D prior-day return rank → next day open→close (proxy for nightly board)",
        "n_cfgs": len(results),
        "n_green_all": len(greens),
        "n_green_long": len(green_long),
        "top20": [
            {
                "kind": r["kind"],
                "top_n": r["top_n"],
                "exit": r["exit"],
                "green_all": r.get("green_all"),
                "green_long": r.get("green_long"),
                "score": round(r.get("score", 0), 2),
                "365d": r["windows"].get("365d"),
                "180d": r["windows"].get("180d"),
                "60d": r["windows"].get("60d"),
                "30d": r["windows"].get("30d"),
            }
            for r in results[:20]
        ],
        "picks": picks,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if greens:
        verdict = "found_green_all"
    elif green_long:
        verdict = "found_green_long_only"
    else:
        verdict = "none_stable"

    rec = {
        "name": "midnight_board_rank",
        "live": False,
        "equity0": EQ0,
        "question": "每天打榜（涨/跌幅榜）有无稳定盈利策略？",
        "verdict": verdict,
        "best": best,
        "summary": {
            "green_all": len(greens),
            "green_long_60_180_365": len(green_long),
            "tested": len(results),
            "universe": len(panel),
            "days": len(books),
        },
        "detail": str(OUT),
    }
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== RESULT ===", flush=True)
    print("verdict", verdict, f"green_all={len(greens)} green_long={len(green_long)}", flush=True)
    for r in results[:10]:
        w365 = r["windows"].get("365d", {})
        print(
            f"{r['kind']:28s} n={r['top_n']} {r['exit']:10s} "
            f"365={w365.get('pnl')} ({w365.get('ret_pct')}%) dd={w365.get('dd')} "
            f"60={r['windows'].get('60d',{}).get('pnl')} "
            f"gA={r.get('green_all')} gL={r.get('green_long')}",
            flush=True,
        )
    if best:
        print("\nBEST", best["kind"], best["top_n"], best["exit"], flush=True)
        print("windows", best["windows"], flush=True)
        print("segments", best.get("segments"), flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
