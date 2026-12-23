#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ledger months (Feb–Aug 2026): freeze board follow at +5m/+15m/+30m.

Uses board_open_nh (rank_h=6, Top250 quote-vol, min_vol=2e6). Outcome = fine-bar
close vs hour open. Missing fine bars: optional ensure_candles (落盘).

Usage:
  set BT_SKIP_UNIVERSE_SYNC=1
  python scripts/_scan_ledger_freeze_horizons.py
  python scripts/_scan_ledger_freeze_horizons.py --http-fill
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
from okxuai.history import ensure_candles, load_stored_candles  # noqa: E402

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
}

# ledger spine months (A/C carry anchors)
MONTHS = [
    ("feb", 2026, 2),
    ("mar", 2026, 3),
    ("apr", 2026, 4),
    ("may", 2026, 5),
    ("jun", 2026, 6),
    ("jul", 2026, 7),
    ("aug", 2026, 8),
]

# horizon_min -> (bar, offset_ms to completed bar open-time)
# 5m: bar at H+0 = first 5m; for +5m use H+0 close; for +15 use H+10; for +30 use H+25
HORIZONS = {
    5: ("5m", 0),
    15: ("5m", 10 * 60_000),  # prefer 5m; fallback 15m bar at H+0 or H+15
    30: ("5m", 25 * 60_000),
}


def _month_range(y: int, m: int) -> tuple[int, int]:
    start = datetime(y, m, 1, tzinfo=BJ)
    if m == 12:
        end = datetime(y + 1, 1, 1, tzinfo=BJ)
    else:
        end = datetime(y, m + 1, 1, tzinfo=BJ)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def _load_bar_map(
    inst: str,
    bar: str,
    cache: dict[tuple[str, str], dict[int, float]],
    *,
    t0: int,
    t1: int,
) -> dict[int, float]:
    """Load closes only in [t0, t1] to keep RAM bounded."""
    key = (inst, bar)
    if key in cache:
        return cache[key]
    rows = load_stored_candles(inst, bar) or []
    mp: dict[int, float] = {}
    for r in rows:
        try:
            ts = int(float(r[0]))
            if ts < t0 or ts > t1:
                continue
            px = float(r[4])
            if px > 0:
                mp[ts] = px
        except Exception:
            continue
    cache[key] = mp
    return mp


def _close_at(
    inst: str,
    hts: int,
    horizon_min: int,
    cache: dict,
    *,
    http_fill: bool,
    win0: int,
    win1: int,
) -> float | None:
    """Price ~horizon_min after hour open (completed bar)."""
    alt_bars = {
        5: [("5m", hts)],
        15: [("5m", hts + 10 * 60_000), ("15m", hts), ("15m", hts + 15 * 60_000)],
        30: [
            ("5m", hts + 25 * 60_000),
            ("15m", hts + 15 * 60_000),
            ("30m", hts),
            ("30m", hts + 30 * 60_000),
        ],
    }[horizon_min]

    def lookup() -> float | None:
        for bar, ts_want in alt_bars:
            mp = _load_bar_map(inst, bar, cache, t0=win0, t1=win1)
            px = mp.get(ts_want)
            if px is not None and px > 0:
                return px
        return None

    px = lookup()
    if px is not None:
        return px
    if not http_fill:
        return None
    for bar, _ in alt_bars:
        try:
            ensure_candles(inst, bar, limit=200, refresh_tip=True, tip_limit=80)
            cache.pop((inst, bar), None)
        except Exception:
            continue
    return lookup()


def _feat_rows(samples: list[dict], horizon: int) -> list[str]:
    key = f"follow_{horizon}"
    xs = [s for s in samples if s.get(key) is not None]
    if len(xs) < 40:
        return [f"  {horizon}m: n={len(xs)} (skip)"]
    nf = sum(1 for s in xs if s[key])
    lines = [
        f"  {horizon}m: n={len(xs)} follow={nf}/{len(xs)}={100 * nf / len(xs):.1f}% "
        f"S={sum(1 for s in xs if s['side']=='S' and s[key])}/{sum(1 for s in xs if s['side']=='S')} "
        f"L={sum(1 for s in xs if s['side']=='L' and s[key])}/{sum(1 for s in xs if s['side']=='L')}"
    ]
    fol = [s for s in xs if s[key]]
    rev = [s for s in xs if not s[key]]

    def mean(arr, k):
        vs = [float(s[k]) for s in arr if s.get(k) is not None]
        return sum(vs) / len(vs) if vs else None

    lines.append(
        f"    |冻幅| F={mean(fol,'abs_r') and mean(fol,'abs_r')*100:.2f}% "
        f"R={mean(rev,'abs_r') and mean(rev,'abs_r')*100:.2f}%  "
        f"rank F={mean(fol,'rank'):.1f} R={mean(rev,'rank'):.1f}  "
        f"volM F={mean(fol,'vol') and mean(fol,'vol')/1e6:.0f} R={mean(rev,'vol') and mean(rev,'vol')/1e6:.0f}"
    )

    def rate(arr, pred):
        if not arr:
            return None
        return sum(1 for s in arr if pred(s)) / len(arr)

    for name, pred in [
        ("tail>=10", lambda s: s["rank"] >= 10),
        ("head<=3", lambda s: s["rank"] <= 3),
        ("|r|<2%", lambda s: s["abs_r"] < 0.02),
        ("|r|>=5%", lambda s: s["abs_r"] >= 0.05),
        ("stock", lambda s: s["stock"]),
        ("priorALIGN", lambda s: s["prior_aligned"] is True),
        ("priorAGAINST", lambda s: s["prior_aligned"] is False),
        ("hi_vol>=50M", lambda s: s["vol"] >= 50e6),
    ]:
        rf, rr = rate(fol, pred), rate(rev, pred)
        if rf is None or rr is None:
            continue
        # also P(follow|feat)
        feat = [s for s in xs if pred(s)]
        notf = [s for s in xs if not pred(s)]
        if len(feat) < 20 or len(notf) < 20:
            continue
        pf = sum(1 for s in feat if s[key]) / len(feat)
        pn = sum(1 for s in notf if s[key]) / len(notf)
        lines.append(
            f"    {name}: inFOL {rf*100:.0f}% inREV {rr*100:.0f}% | "
            f"P(F|feat)={pf*100:.0f}% vs {pn*100:.0f}% Δ{(pf-pn)*100:+.0f}pp nF={len(feat)}"
        )
    # early 5m → later horizons
    if horizon != 5:
        both = [s for s in xs if s.get("follow_5") is not None]
        if len(both) >= 40:
            pers = sum(1 for s in both if s["follow_5"] == s[key]) / len(both)
            eok = [s for s in both if s["follow_5"]]
            ebad = [s for s in both if not s["follow_5"]]
            lines.append(
                f"    from5m persist={pers*100:.0f}% "
                f"OK→F {sum(1 for s in eok if s[key])/max(1,len(eok))*100:.0f}% "
                f"REV→F {sum(1 for s in ebad if s[key])/max(1,len(ebad))*100:.0f}%"
            )
    return lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rank-h", type=int, default=6)
    ap.add_argument("--min-vol", type=float, default=2e6)
    ap.add_argument("--liquid-n", type=int, default=250)
    ap.add_argument("--top-n", type=int, default=20)
    ap.add_argument("--http-fill", action="store_true")
    ap.add_argument(
        "--months",
        default="feb,mar,apr,may,jun,jul,aug",
        help="comma labs",
    )
    ap.add_argument(
        "--out",
        default=str(ROOT / "runs" / "bt_flows" / "F_ledger_freeze_horizons.json"),
    )
    args = ap.parse_args()
    want = {x.strip().lower() for x in str(args.months).split(",") if x.strip()}

    t0 = time.time()
    print("loading 1H panel…", flush=True)
    panel = load_panel_wide()
    maps = _maps(panel)
    vol_idx = build_vol_prefix(maps)
    print(f"panel={len(panel)} load_sec={time.time()-t0:.1f} http_fill={args.http_fill}", flush=True)

    all_samples: list[dict] = []
    by_month_n: dict[str, int] = {}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    month_dir = out.with_suffix("").parent / (out.stem + "_months")
    month_dir.mkdir(parents=True, exist_ok=True)

    for lab, y, m in MONTHS:
        if lab not in want:
            continue
        ms, me = _month_range(y, m)
        # fine-bar window: month ± 1h
        win0, win1 = ms - HOUR_MS, me + HOUR_MS
        hours = sorted(
            {
                int(ts)
                for mp in maps.values()
                for ts in mp
                if ms <= int(ts) < me - HOUR_MS
            }
        )
        # densify with one pass count map
        hc: dict[int, int] = defaultdict(int)
        for mp in maps.values():
            for ts in mp:
                tsi = int(ts)
                if ms <= tsi < me - HOUR_MS:
                    hc[tsi] += 1
        hours = [h for h in hours if hc.get(h, 0) >= 80]
        bt = time.time()
        cache: dict[tuple[str, str], dict[int, float]] = {}
        samples: list[dict] = []
        miss = {5: 0, 15: 0, 30: 0}
        hit = {5: 0, 15: 0, 30: 0}
        for hi, hts in enumerate(hours):
            if hi and hi % 100 == 0:
                print(f"  {lab} hour {hi}/{len(hours)} n={len(samples)}", flush=True)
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
            hk = datetime.fromtimestamp(hts / 1000.0, tz=BJ).strftime("%Y-%m-%dT%H")
            for side, rows, want_down in (("S", shorts, True), ("L", longs, False)):
                for rank, (inst, rr) in enumerate(rows, start=1):
                    row = (maps.get(inst) or {}).get(hts)
                    if not row:
                        continue
                    try:
                        fo = float(row[1])
                    except Exception:
                        continue
                    if fo <= 0:
                        continue
                    prior = (maps.get(inst) or {}).get(hts - HOUR_MS)
                    prior_aligned = None
                    if prior:
                        try:
                            po, pc = float(prior[1]), float(prior[4])
                            if po > 0:
                                ph = pc / po - 1.0
                                prior_aligned = (ph < 0) if want_down else (ph > 0)
                        except Exception:
                            pass
                    base = inst.split("-")[0]
                    sample = {
                        "lab": lab,
                        "hk": hk,
                        "hts": hts,
                        "side": side,
                        "inst": inst,
                        "rank": rank,
                        "rr": float(rr),
                        "abs_r": abs(float(rr)),
                        "vol": float(vols.get(inst) or 0),
                        "stock": base in STOCK,
                        "prior_aligned": prior_aligned,
                    }
                    for hz in (5, 15, 30):
                        px = _close_at(
                            inst,
                            hts,
                            hz,
                            cache,
                            http_fill=bool(args.http_fill),
                            win0=win0,
                            win1=win1,
                        )
                        if px is None or px <= 0:
                            sample[f"follow_{hz}"] = None
                            sample[f"chg_{hz}"] = None
                            miss[hz] += 1
                            continue
                        chg = px / fo - 1.0
                        fol = (chg < 0) if want_down else (chg > 0)
                        sample[f"follow_{hz}"] = bool(fol)
                        sample[f"chg_{hz}"] = float(chg)
                        hit[hz] += 1
                    samples.append(sample)
        del cache
        by_month_n[lab] = len(samples)
        # slim kept samples: drop None-heavy keys already set; keep all for analysis
        all_samples.extend(samples)
        mpath = month_dir / f"{lab}.json"
        mpath.write_text(
            json.dumps(
                {
                    "lab": lab,
                    "n": len(samples),
                    "hit": hit,
                    "miss": miss,
                    "samples": samples,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        print(
            f"\n=== {lab}26 hours={len(hours)} samples={len(samples)} "
            f"sec={time.time()-bt:.1f} hit5/15/30={hit[5]}/{hit[15]}/{hit[30]} "
            f"miss={miss[5]}/{miss[15]}/{miss[30]} ===",
            flush=True,
        )
        for hz in (5, 15, 30):
            for line in _feat_rows(samples, hz):
                print(line, flush=True)
        print(f"wrote {mpath}", flush=True)
        print("--- CUM so far ---", flush=True)
        for hz in (5, 15, 30):
            for line in _feat_rows(all_samples, hz):
                print(line, flush=True)

    summary = {}
    for hz in (5, 15, 30):
        xs = [s for s in all_samples if s.get(f"follow_{hz}") is not None]
        if not xs:
            summary[f"{hz}m"] = {"n": 0}
            continue
        nf = sum(1 for s in xs if s[f"follow_{hz}"])
        summary[f"{hz}m"] = {
            "n": len(xs),
            "follow_rate": nf / len(xs),
            "follow_short": sum(1 for s in xs if s["side"] == "S" and s[f"follow_{hz}"])
            / max(1, sum(1 for s in xs if s["side"] == "S")),
            "follow_long": sum(1 for s in xs if s["side"] == "L" and s[f"follow_{hz}"])
            / max(1, sum(1 for s in xs if s["side"] == "L")),
        }
    payload = {
        "saved_bj": datetime.now(tz=BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "months": [lab for lab, _, _ in MONTHS if lab in want],
        "rank_h": args.rank_h,
        "http_fill": bool(args.http_fill),
        "n_samples": len(all_samples),
        "summary": summary,
        "by_month_n": by_month_n,
        "samples": all_samples,
    }
    out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"\nwrote {out} n={len(all_samples)}", flush=True)
    print("\n=== FINAL ===", flush=True)
    for hz in (5, 15, 30):
        for line in _feat_rows(all_samples, hz):
            print(line, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
