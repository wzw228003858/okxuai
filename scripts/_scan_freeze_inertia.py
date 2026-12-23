#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Batch-scan hour freeze boards: T+15m follow vs reverse, feature lift.

Parity: full USDT-SWAP 1H ∩ local cache; then-liquidity Top250 by trailing 24h
1H quote-vol; rank open/open-Nh (default Nh=6 like A/C). Outcome = 5m close at
hour+15m vs hour open. No live entry simulation.

Usage:
  set BT_SKIP_UNIVERSE_SYNC=1
  python scripts/_scan_freeze_inertia.py --days 14 --batch-hours 12
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

from retest_F_live_now import (  # noqa: E402
    board_open_nh,
    build_vol_prefix,
    load_panel_wide,
    _maps,
)
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
STOCK = {
    "MSTR",
    "NVDA",
    "CRCL",
    "SOXL",
    "SOXS",
    "SNDK",
    "HOOD",
    "COIN",
    "TSLA",
    "AAPL",
    "META",
    "AMZN",
    "MSFT",
    "BABA",
    "MARA",
    "RIOT",
    "AMD",
    "INTC",
    "PLTR",
    "NFLX",
    "JD",
    "PDD",
    "HIMS",
    "SOFT",
    "SKHYNIX",
    "TSM",
    "ASML",
    "ARM",
    "UBER",
    "SHOP",
}


def _bj_hour_floor(ms: int) -> int:
    dt = datetime.fromtimestamp(ms / 1000.0, tz=BJ).replace(minute=0, second=0, microsecond=0)
    return int(dt.timestamp() * 1000)


def _parse_bj_hour(s: str | None) -> int | None:
    if not s:
        return None
    raw = str(s).strip().replace(" ", "T")
    for fmt, n in (("%Y-%m-%dT%H:%M", 16), ("%Y-%m-%dT%H", 13), ("%Y-%m-%d", 10)):
        try:
            dt = datetime.strptime(raw[:n], fmt)
            dt = dt.replace(tzinfo=BJ, minute=0, second=0, microsecond=0)
            return int(dt.timestamp() * 1000)
        except Exception:
            continue
    return None


def _5m_global_tip() -> int:
    tip = 0
    for inst in ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"):
        rows = load_stored_candles(inst, "5m") or []
        if rows:
            try:
                tip = max(tip, int(float(rows[-1][0])))
            except Exception:
                pass
    return tip


def _load_5m_map(inst: str, cache: dict[str, list[tuple[int, float]]]) -> list[tuple[int, float]]:
    hit = cache.get(inst)
    if hit is not None:
        return hit
    rows = load_stored_candles(inst, "5m") or []
    arr: list[tuple[int, float]] = []
    for r in rows[-12000:]:
        try:
            arr.append((int(float(r[0])), float(r[4])))
        except Exception:
            continue
    cache[inst] = arr
    return arr


def _dense_hours(maps: dict, *, start: int, end: int) -> list[int]:
    count: dict[int, int] = defaultdict(int)
    for m in maps.values():
        for ts in m:
            t = int(ts)
            if start <= t <= end:
                count[t] += 1
    return sorted(t for t, n in count.items() if n >= 80)


def _feat_table(samples: list[dict]) -> list[tuple[str, float, float, int, int]]:
    """Return rows: name, P(follow|feat), P(follow|~), n_feat, n_not."""

    def rate(xs: list[dict]) -> float | None:
        if not xs:
            return None
        return sum(1 for s in xs if s["follow15"]) / len(xs)

    feats = [
        ("tail rank>=10", lambda s: s["rank"] >= 10),
        ("head rank<=3", lambda s: s["rank"] <= 3),
        ("|r|<2%", lambda s: s["abs_r"] < 0.02),
        ("|r|<3%", lambda s: s["abs_r"] < 0.03),
        ("|r|>=5%", lambda s: s["abs_r"] >= 0.05),
        ("|r|>=8%", lambda s: s["abs_r"] >= 0.08),
        ("stock", lambda s: s["stock"]),
        ("hi_vol>=50M", lambda s: s["vol"] >= 50e6),
        ("lo_vol<30M", lambda s: s["vol"] < 30e6),
        ("prior aligned", lambda s: s["prior_aligned"] is True),
        ("prior AGAINST", lambda s: s["prior_aligned"] is False),
        ("tail & |r|<2%", lambda s: s["rank"] >= 10 and s["abs_r"] < 0.02),
        ("head & |r|>=5%", lambda s: s["rank"] <= 3 and s["abs_r"] >= 0.05),
        ("short side", lambda s: s["side"] == "S"),
        ("long side", lambda s: s["side"] == "L"),
    ]
    out = []
    for name, pred in feats:
        a = [s for s in samples if pred(s)]
        b = [s for s in samples if not pred(s)]
        if len(a) < 20 or len(b) < 20:
            continue
        fa, fb = rate(a), rate(b)
        if fa is None or fb is None:
            continue
        out.append((name, fa, fb, len(a), len(b)))
    out.sort(key=lambda x: abs(x[1] - x[2]), reverse=True)
    return out


def _analyze(tag: str, samples: list[dict]) -> None:
    if not samples:
        print(f"[{tag}] empty", flush=True)
        return
    n = len(samples)
    nf = sum(1 for s in samples if s["follow15"])
    ns = sum(1 for s in samples if s["side"] == "S")
    nl = n - ns
    sf = sum(1 for s in samples if s["side"] == "S" and s["follow15"])
    lf = sum(1 for s in samples if s["side"] == "L" and s["follow15"])
    mean_f = sum(s["chg15"] for s in samples if s["follow15"]) / max(1, nf)
    mean_r = sum(s["chg15"] for s in samples if not s["follow15"]) / max(1, n - nf)
    print(
        f"[{tag}] n={n} hours≈{len({s['hk'] for s in samples})} "
        f"follow={nf}/{n}={100 * nf / n:.1f}% "
        f"S={sf}/{ns}={100 * sf / max(1, ns):.0f}% "
        f"L={lf}/{nl}={100 * lf / max(1, nl):.0f}% "
        f"mean_chg F={mean_f * 100:+.3f}% R={mean_r * 100:+.3f}%",
        flush=True,
    )
    # early 5m persistence only when both stamps exist and differ source-wise
    both = [s for s in samples if s.get("early_follow") is not None]
    if len(both) >= 40:
        persist = sum(1 for s in both if s["early_follow"] == s["follow15"]) / len(both)
        e_ok = [s for s in both if s["early_follow"]]
        e_bad = [s for s in both if not s["early_follow"]]
        print(
            f"  early5m persist→15m={persist * 100:.0f}% "
            f"| earlyOK→follow {sum(1 for s in e_ok if s['follow15']) / max(1, len(e_ok)) * 100:.0f}% (n={len(e_ok)}) "
            f"| earlyREV→follow {sum(1 for s in e_bad if s['follow15']) / max(1, len(e_bad)) * 100:.0f}% (n={len(e_bad)})",
            flush=True,
        )
    print("  top feature lifts |Δ P(follow)|:", flush=True)
    for name, fa, fb, na, nb in _feat_table(samples)[:8]:
        print(
            f"    {name}: feat {fa * 100:.0f}% (n={na}) vs ~ {fb * 100:.0f}% (n={nb}) "
            f"Δ{(fa - fb) * 100:+.0f}pp",
            flush=True,
        )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--batch-hours", type=int, default=12)
    ap.add_argument("--rank-h", type=int, default=6)
    ap.add_argument("--min-vol", type=float, default=2e6)
    ap.add_argument("--liquid-n", type=int, default=250)
    ap.add_argument("--top-n", type=int, default=20)
    ap.add_argument(
        "--end-bj",
        default="",
        help="BJ hour end inclusive, e.g. 2026-09-12T18; default=min(now-1h, local 5m tip)",
    )
    ap.add_argument(
        "--http-fill",
        action="store_true",
        help="ensure_candles 5m tip for board names (slow; for recent hours)",
    )
    ap.add_argument(
        "--out",
        default=str(ROOT / "runs" / "bt_flows" / "F_freeze_inertia_scan.json"),
    )
    args = ap.parse_args()

    t0 = time.time()
    print("loading 1H panel…", flush=True)
    panel = load_panel_wide()
    maps = _maps(panel)
    vol_idx = build_vol_prefix(maps)

    tip5 = _5m_global_tip()
    end_now = _bj_hour_floor(int(time.time() * 1000)) - HOUR_MS
    end_arg = _parse_bj_hour(args.end_bj) if args.end_bj else None
    # Need 5m bar at H+10 → tip must be >= H+10
    end_by_tip = (tip5 - 10 * 60_000) if tip5 else end_now
    end = min(end_now, end_by_tip)
    if end_arg is not None:
        end = min(end, end_arg)
    start = end - int(args.days) * 24 * HOUR_MS
    hours = _dense_hours(maps, start=start, end=end)
    tip_bj = (
        datetime.fromtimestamp(tip5 / 1000.0, tz=BJ).strftime("%Y-%m-%d %H:%M")
        if tip5
        else "none"
    )
    print(
        f"panel={len(panel)} hours={len(hours)} days={args.days} "
        f"rank_h={args.rank_h} min_vol={args.min_vol} top={args.top_n} "
        f"5m_tip={tip_bj} window="
        f"{datetime.fromtimestamp(start/1000,tz=BJ).strftime('%m-%dT%H')}→"
        f"{datetime.fromtimestamp(end/1000,tz=BJ).strftime('%m-%dT%H')} "
        f"http_fill={bool(args.http_fill)} load_sec={time.time() - t0:.1f}",
        flush=True,
    )
    if not hours:
        print("no hours in 5m-covered window — pull 5m or pass --http-fill/--end-bj", flush=True)
        return 1

    cache5: dict[str, list[tuple[int, float]]] = {}
    all_samples: list[dict] = []
    batch_n = max(1, int(args.batch_hours))
    batches = [hours[i : i + batch_n] for i in range(0, len(hours), batch_n)]

    from okxuai.history import ensure_candles

    for bi, batch in enumerate(batches, start=1):
        bt = time.time()
        batch_samples: list[dict] = []
        for hts in batch:
            hk = datetime.fromtimestamp(hts / 1000.0, tz=BJ).strftime("%Y-%m-%dT%H")
            board = board_open_nh(
                maps,
                hts,
                min_board_vol=float(args.min_vol),
                liquid_n=int(args.liquid_n),
                vol_idx=vol_idx,
                rank_h=int(args.rank_h),
            )
            rets = board.get("rets") or {}
            vols = board.get("vols") or {}
            if len(rets) < 30:
                continue
            ranked = sorted(rets.items(), key=lambda x: float(x[1]))
            shorts = ranked[: int(args.top_n)]
            longs = list(reversed(ranked[-int(args.top_n) :]))
            board_insts = [i for i, _ in shorts + longs]
            if args.http_fill:
                for inst in board_insts:
                    try:
                        # must persist tip/gap to data/candles (ensure_candles saves)
                        ensure_candles(
                            inst, "5m", limit=96, refresh_tip=True, tip_limit=48
                        )
                        cache5.pop(inst, None)
                    except Exception:
                        pass
            for side, board_rows, want_down in (
                ("S", shorts, True),
                ("L", longs, False),
            ):
                for rank, (inst, rr) in enumerate(board_rows, start=1):
                    row = (maps.get(inst) or {}).get(hts)
                    if not row:
                        continue
                    try:
                        fo = float(row[1])
                    except Exception:
                        continue
                    if fo <= 0:
                        continue
                    arr5 = _load_5m_map(inst, cache5)
                    by5 = {ts: c for ts, c in arr5}
                    c5 = by5.get(hts)
                    c15 = by5.get(hts + 10 * 60_000) or by5.get(hts + 15 * 60_000)
                    if c15 is None or c15 <= 0:
                        continue
                    chg15 = c15 / fo - 1.0
                    follow = (chg15 < 0) if want_down else (chg15 > 0)
                    early_follow = None
                    if c5 is not None and c5 > 0:
                        early = c5 / fo - 1.0
                        early_follow = (early < 0) if want_down else (early > 0)
                    prior = (maps.get(inst) or {}).get(hts - HOUR_MS)
                    prior_hret = None
                    prior_aligned = None
                    if prior:
                        try:
                            po, pc = float(prior[1]), float(prior[4])
                            if po > 0:
                                prior_hret = pc / po - 1.0
                                prior_aligned = (
                                    (prior_hret < 0) if want_down else (prior_hret > 0)
                                )
                        except Exception:
                            pass
                    base = inst.split("-")[0]
                    sample = {
                        "hk": hk,
                        "hts": hts,
                        "side": side,
                        "inst": inst,
                        "rank": rank,
                        "rr": float(rr),
                        "abs_r": abs(float(rr)),
                        "vol": float(vols.get(inst) or 0),
                        "stock": base in STOCK,
                        "follow15": bool(follow),
                        "chg15": float(chg15),
                        "early_follow": early_follow,
                        "prior_aligned": prior_aligned,
                        "prior_hret": prior_hret,
                    }
                    batch_samples.append(sample)
                    all_samples.append(sample)
        print(
            f"\n=== batch {bi}/{len(batches)} hours={len(batch)} "
            f"({datetime.fromtimestamp(batch[0]/1000,tz=BJ).strftime('%m-%dT%H')}→"
            f"{datetime.fromtimestamp(batch[-1]/1000,tz=BJ).strftime('%m-%dT%H')}) "
            f"sec={time.time() - bt:.1f} "
            f"batch_n={len(batch_samples)} cum={len(all_samples)} ===",
            flush=True,
        )
        _analyze(f"batch{bi}", batch_samples)
        _analyze("CUM", all_samples)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "saved_bj": datetime.now(tz=BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "days": args.days,
        "rank_h": args.rank_h,
        "min_vol": args.min_vol,
        "liquid_n": args.liquid_n,
        "top_n": args.top_n,
        "5m_tip_bj": tip_bj,
        "n_samples": len(all_samples),
        "n_hours": len({s["hk"] for s in all_samples}),
        "follow_rate": (
            sum(1 for s in all_samples if s["follow15"]) / len(all_samples)
            if all_samples
            else None
        ),
        "feat_lifts": [
            {
                "name": n,
                "p_follow_feat": fa,
                "p_follow_not": fb,
                "n_feat": na,
                "n_not": nb,
                "delta_pp": (fa - fb) * 100,
            }
            for n, fa, fb, na, nb in _feat_table(all_samples)
        ],
        "samples": all_samples,
    }
    out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"\nwrote {out} n={len(all_samples)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
