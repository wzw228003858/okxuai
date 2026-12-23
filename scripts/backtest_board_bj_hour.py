#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Board rank at Beijing hour H (default 1:00) via 1H candles — backtest only.

Compare BJ 00:00 vs BJ 01:00 with same volume gates / strategy set.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_midnight_board as base  # noqa: E402
from okxuai.history import (  # noqa: E402
    fetch_history_candles,
    fetch_tip_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

OUT = ROOT / "runs" / "backtest_board_bj_hour.json"
REC = ROOT / "runs" / "recommend_board_bj_hour.json"
BJ = timezone(timedelta(hours=8))
EQ0 = 500.0


def ensure_1h(inst: str, days: int = 200) -> list[list[str]]:
    need = days * 24 + 48
    stored = load_stored_candles(inst, "1H")
    if len(stored) >= need * 0.9:
        try:
            tip = fetch_tip_candles(inst, "1H", limit=48)
            stored = merge_by_ts(stored, tip)
            save_stored_candles(inst, "1H", stored)
        except Exception as e:
            print(f"  tip skip {inst}: {e}", flush=True)
        return stored[-need:]
    print(f"  fetch 1H {inst} ...", flush=True)
    pages = max(8, int(need / 90) + 2)
    try:
        hist = fetch_history_candles(inst, "1H", limit=100, max_pages=pages, pause=0.1)
        tip = fetch_tip_candles(inst, "1H", limit=100)
        rows = merge_by_ts(stored, hist, tip)
        save_stored_candles(inst, "1H", rows)
        time.sleep(0.12)
        return rows[-need:]
    except Exception as e:
        print(f"  FAIL 1H {inst}: {e}", flush=True)
        return stored[-need:] if stored else []


def quote_vol(row: list[str]) -> float:
    """USDT quote volume for a 1H candle (volCcyQuote), when present."""
    try:
        if len(row) > 7 and row[7] not in ("", None):
            return float(row[7])
        if len(row) > 6:
            return float(row[6]) * float(row[4])
    except Exception:
        return 0.0
    return 0.0


def vol_ccy(row: list[str]) -> float:
    """Base-coin volume for a 1H candle (OKX ``volCcy``).

    Live ticker gate ``min_vol`` compares against ``volCcy24h`` (coin units),
    not USDT. Sum of 1H ``volCcy`` over the prior 24h is the BT-parity metric.
    """
    try:
        if len(row) > 6 and row[6] not in ("", None):
            return float(row[6])
    except Exception:
        return 0.0
    return 0.0


@dataclass
class Snap:
    ts: int  # bar open ms at BJ target hour
    rets: dict[str, float]
    px: dict[str, float]  # entry price ≈ this bar open
    hi: dict[str, float]  # path high until next snap (from subsequent hours)
    lo: dict[str, float]
    exit_px: dict[str, float]  # next snap open (or last)
    vols: dict[str, float]  # prior 24h quote vol


def build_snaps(
    panel_1h: dict[str, list[list[str]]],
    *,
    bj_hour: int,
    min_day_vol: float,
) -> list[Snap]:
    """One snapshot per calendar day at Beijing `bj_hour`."""
    # inst -> ts -> row
    maps: dict[str, dict[int, list[str]]] = {}
    for inst, rows in panel_1h.items():
        m = {}
        for r in rows:
            m[int(r[0])] = r
        maps[inst] = m

    # collect candidate snap timestamps from union
    snap_ts: set[int] = set()
    for m in maps.values():
        for ts in m:
            dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
            if dt.hour == bj_hour and dt.minute == 0:
                snap_ts.add(ts)
    stamps = sorted(snap_ts)
    out: list[Snap] = []
    day_ms = 24 * 3600 * 1000

    for i in range(1, len(stamps)):
        ts = stamps[i]
        prev = stamps[i - 1]
        # prefer exact 24h back; else previous snap
        rets: dict[str, float] = {}
        px: dict[str, float] = {}
        vols: dict[str, float] = {}
        for inst, m in maps.items():
            if ts not in m or prev not in m:
                continue
            c_now = float(m[ts][4])
            c_prev = float(m[prev][4])
            o_now = float(m[ts][1])
            if c_prev <= 0 or o_now <= 0:
                continue
            # 24h quote vol ending at this snap (sum hourly quotes from prev→ts)
            vol = 0.0
            t = prev
            while t < ts:
                row = m.get(t)
                if row:
                    vol += quote_vol(row)
                t += 3600_000
            if vol < min_day_vol:
                continue
            rets[inst] = c_now / c_prev - 1.0
            px[inst] = o_now  # trade at this hour's open (≈「1点打榜后开仓」)
            vols[inst] = vol
        if len(rets) < 8:
            continue

        # path to next snap for TP/SL / EOD-at-next-hour-board
        nxt = stamps[i + 1] if i + 1 < len(stamps) else None
        hi: dict[str, float] = {}
        lo: dict[str, float] = {}
        exit_px: dict[str, float] = {}
        for inst in rets:
            m = maps[inst]
            h = float(m[ts][2])
            l = float(m[ts][3])
            end = nxt if nxt is not None else ts + day_ms
            t = ts + 3600_000
            while t < end:
                row = m.get(t)
                if row:
                    h = max(h, float(row[2]))
                    l = min(l, float(row[3]))
                t += 3600_000
            hi[inst] = h
            lo[inst] = l
            if nxt is not None and nxt in m:
                exit_px[inst] = float(m[nxt][1])  # next board open
            else:
                # last available close in window
                last_c = float(m[ts][4])
                t = ts
                while t < end:
                    if t in m:
                        last_c = float(m[t][4])
                    t += 3600_000
                exit_px[inst] = last_c
        out.append(Snap(ts=ts, rets=rets, px=px, hi=hi, lo=lo, exit_px=exit_px, vols=vols))
    return out


def pick_sides(snap: Snap, kind: str, top_n: int) -> list[tuple[str, str]]:
    if len(snap.rets) < max(top_n, 3):
        return []
    items = sorted(snap.rets.items(), key=lambda x: x[1], reverse=True)
    gainers = [i for i, _ in items[:top_n]]
    losers = [i for i, _ in items[-top_n:]]
    if kind == "mom_long_gain":
        return [(i, "buy") for i in gainers]
    if kind == "fade_short_gain":
        return [(i, "sell") for i in gainers]
    if kind == "bounce_long_lose":
        return [(i, "buy") for i in losers]
    if kind == "crush_short_lose":
        return [(i, "sell") for i in losers]
    if kind == "ls_longlose_shortgain":
        return [(i, "buy") for i in losers] + [(i, "sell") for i in gainers]
    if kind == "ls_longgain_shortlose":
        return [(i, "buy") for i in gainers] + [(i, "sell") for i in losers]
    return []


def day_pnl(snap: Snap, legs: list[tuple[str, str]], *, tp, sl, bankroll, lever, fee) -> float:
    legs = [(i, s) for i, s in legs if i in snap.px and i in snap.exit_px]
    if not legs:
        return 0.0
    margin_each = bankroll / len(legs)
    pnl = 0.0
    for inst, side in legs:
        o = snap.px[inst]
        h, l, c = snap.hi[inst], snap.lo[inst], snap.exit_px[inst]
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
        ret = max(-0.25, min(0.25, float(ret)))
        pnl += notional * ret - fees
    return pnl


def run_strategy(snaps: list[Snap], *, kind, top_n, tp, sl, lever) -> dict:
    eq = EQ0
    peak = eq
    max_dd = 0.0
    trades = wins = 0
    for s in snaps:
        legs = pick_sides(s, kind, top_n)
        if not legs:
            continue
        pnl = day_pnl(
            s, legs, tp=tp, sl=sl, bankroll=EQ0, lever=lever, fee=base.FEE
        )
        eq += pnl
        trades += 1
        wins += int(pnl > 0)
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
    n = max(len(snaps), 1)
    return {
        "n_days": len(snaps),
        "n": trades,
        "per_day": round(trades / n, 2),
        "win": round(wins / trades * 100, 2) if trades else 0,
        "pnl": round(eq - EQ0, 2),
        "ret_pct": round((eq - EQ0) / EQ0 * 100, 2),
        "dd": round(max_dd, 2),
        "equity1": round(eq, 2),
    }


def window(snaps: list[Snap], days: int) -> list[Snap]:
    return snaps if days >= len(snaps) else snaps[-days:]


def eval_hour(snaps: list[Snap], lever: float) -> list[dict]:
    kinds = [
        "mom_long_gain",
        "fade_short_gain",
        "bounce_long_lose",
        "crush_short_lose",
        "ls_longlose_shortgain",
        "ls_longgain_shortlose",
    ]
    tops = [1, 3, 5]
    exits = [(None, None, "hold_to_next_board"), (0.03, 0.02, "tp3_sl2"), (0.05, 0.03, "tp5_sl3")]
    windows = [30, 60, 90, 180]
    results = []
    for kind in kinds:
        for top_n in tops:
            for tp, sl, ex in exits:
                row = {"kind": kind, "top_n": top_n, "exit": ex, "tp": tp, "sl": sl, "windows": {}}
                for d in windows:
                    if d > len(snaps):
                        continue
                    row["windows"][f"{d}d"] = run_strategy(
                        window(snaps, d), kind=kind, top_n=top_n, tp=tp, sl=sl, lever=lever
                    )
                w = row["windows"]
                if not w:
                    continue
                long_keys = [k for k in ("60d", "180d") if k in w]
                row["green_long"] = all(w[k]["pnl"] > 0 for k in long_keys) if long_keys else False
                row["green_all"] = row["green_long"] and w.get("30d", {}).get("pnl", -1) > 0
                # score prefer lower dd
                anchor = w.get("180d") or w.get("90d") or w.get("60d")
                row["score"] = (
                    (anchor["pnl"] if anchor else -1e9)
                    + 0.3 * w.get("60d", {}).get("pnl", 0)
                    - 2.5 * (anchor["dd"] if anchor else 100)
                )
                results.append(row)
    results.sort(key=lambda x: x.get("score", -1e9), reverse=True)
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", default="0,1", help="Beijing hours to compare, e.g. 0,1")
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--lever", type=float, default=2.0)
    ap.add_argument("--min-avg-vol", type=float, default=5_000_000.0)
    ap.add_argument("--min-day-vol", type=float, default=8_000_000.0)
    ap.add_argument("--max-names", type=int, default=28)
    args = ap.parse_args()
    hours = [int(x) for x in str(args.hours).split(",") if x.strip() != ""]

    # universe from prior 1D board list (already volume-aware) or rebuild from 1D cache
    prev = ROOT / "runs" / "backtest_midnight_board.json"
    if prev.exists():
        universe = json.loads(prev.read_text(encoding="utf-8")).get("universe") or []
    else:
        universe = []
    if not universe:
        # fall back: scan 1D stores with avg vol
        from okxuai.history import candles_dir

        for p in candles_dir().glob("*_USDT_SWAP_1D.json"):
            parts = p.stem.split("_")
            if len(parts) >= 4 and parts[-1] == "1D":
                universe.append(f"{parts[0]}-{parts[1]}-{parts[2]}")

    # keep those passing avg vol on 1D
    uni = []
    for inst in universe:
        rows = load_stored_candles(inst, "1D")
        if len(rows) < 60:
            continue
        if base.avg_quote_vol(rows) < args.min_avg_vol:
            continue
        uni.append(inst)
        if len(uni) >= args.max_names:
            break
    print(f"universe={len(uni)} days_1h={args.days} hours_bj={hours}", flush=True)

    panel: dict[str, list[list[str]]] = {}
    for inst in uni:
        rows = ensure_1h(inst, days=args.days)
        if len(rows) >= args.days * 20:
            panel[inst] = rows
            print(f"  ok {inst} 1H={len(rows)}", flush=True)
        else:
            print(f"  skip {inst} 1H={len(rows)}", flush=True)

    report = {
        "mode": "backtest_only",
        "equity0": EQ0,
        "lever": args.lever,
        "min_avg_quote_vol": args.min_avg_vol,
        "min_day_quote_vol_24h": args.min_day_vol,
        "hold": "to_next_board_open",
        "universe": list(panel.keys()),
        "by_hour": {},
    }

    for h in hours:
        snaps = build_snaps(panel, bj_hour=h, min_day_vol=args.min_day_vol)
        print(
            f"\n=== BJ {h:02d}:00 snaps={len(snaps)} "
            f"elig/day≈{sum(len(s.rets) for s in snaps)/max(len(snaps),1):.1f} ===",
            flush=True,
        )
        results = eval_hour(snaps, args.lever)
        greens = [r for r in results if r.get("green_all")]
        top = []
        for r in results[:12]:
            top.append(
                {
                    "kind": r["kind"],
                    "top_n": r["top_n"],
                    "exit": r["exit"],
                    "green_all": r.get("green_all"),
                    "score": round(r.get("score", 0), 2),
                    "30d": r["windows"].get("30d"),
                    "60d": r["windows"].get("60d"),
                    "90d": r["windows"].get("90d"),
                    "180d": r["windows"].get("180d"),
                }
            )
            w180 = r["windows"].get("180d") or {}
            print(
                f"  {r['kind']:22s} n={r['top_n']} {r['exit']:18s} "
                f"180={w180.get('pnl')} dd={w180.get('dd')} "
                f"60={r['windows'].get('60d',{}).get('pnl')} gA={r.get('green_all')}",
                flush=True,
            )
        best = None
        for r in results:
            if r.get("green_all"):
                best = r
                break
        if best is None and results:
            best = results[0]
        report["by_hour"][str(h)] = {
            "bj_hour": h,
            "n_snaps": len(snaps),
            "n_green_all": len(greens),
            "top": top,
            "best": {
                "kind": best["kind"],
                "top_n": best["top_n"],
                "exit": best["exit"],
                "windows": best["windows"],
                "green_all": best.get("green_all"),
            }
            if best
            else None,
        }

    # compare 0 vs 1 on fade_short_gain / crush
    cmp = {}
    for h, block in report["by_hour"].items():
        for row in block["top"]:
            if row["kind"] in ("fade_short_gain", "crush_short_lose") and row["top_n"] == 3 and row["exit"] == "hold_to_next_board":
                cmp.setdefault(row["kind"], {})[h] = {
                    "60d": row.get("60d"),
                    "180d": row.get("180d"),
                    "green_all": row.get("green_all"),
                }
    report["compare_0_vs_1"] = cmp
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    b0 = report["by_hour"].get("0", {}).get("best")
    b1 = report["by_hour"].get("1", {}).get("best")
    rec = {
        "name": "board_bj_hour_compare",
        "live": False,
        "question": "打榜时间从0点延后到北京时间1点是否更好？",
        "volume_gates": {
            "min_avg_90d": args.min_avg_vol,
            "min_24h_at_board": args.min_day_vol,
        },
        "best_bj00": b0,
        "best_bj01": b1,
        "compare_fade_crush_top3": cmp,
        "verdict": "",
        "detail": str(OUT),
    }
    # simple verdict
    def score_best(b):
        if not b:
            return -1e9
        w = b.get("windows") or {}
        a = w.get("180d") or w.get("90d") or {}
        return a.get("pnl", -1e9) - 2.0 * a.get("dd", 100)

    s0, s1 = score_best(b0), score_best(b1)
    if s1 > s0 + 20:
        rec["verdict"] = "bj01_better_on_paper"
    elif s0 > s1 + 20:
        rec["verdict"] = "bj00_better_on_paper"
    else:
        rec["verdict"] = "similar_neither_stable"
    # stability note
    g0 = report["by_hour"].get("0", {}).get("n_green_all", 0)
    g1 = report["by_hour"].get("1", {}).get("n_green_all", 0)
    rec["green_all_counts"] = {"bj00": g0, "bj01": g1}
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== VERDICT ===", rec["verdict"], f"green_all 0h={g0} 1h={g1}", flush=True)
    print("compare", json.dumps(cmp, ensure_ascii=False, indent=2), flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
