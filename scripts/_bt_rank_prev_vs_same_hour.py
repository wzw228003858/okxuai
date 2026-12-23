#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare board rank timing: same-hour close (old BT) vs prev-hour close (no look-ahead).

Backtest only — does not change live.
Old: rank = close(H)/close(H-24h), enter open(H)   ← look-ahead within H
New: rank = close(H-1)/close(H-1-24h), enter open(H) ← 「上小时收盘定榜，整点开盘成交」
"""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "rank_prev_hour_vs_same_hour.json"
GATES = {
    "kinds_allow": ["crush_short_lose"],
    "bj_hour_allow": [0, 1],
    "min_disp": 0.08,
    "min_vol": 20e6,
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
    "skip_btc_up": False,
}
SL = 0.10
LEVER = 5.0
TOP_N = 3
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS


def build_snaps_rank_prev_hour(
    panel_1h: dict[str, list[list[str]]],
    *,
    bj_hour: int,
    min_day_vol: float,
) -> list[bj.Snap]:
    """Entry at BJ hour open; rank from previous completed 1H bar close."""
    maps: dict[str, dict[int, list[str]]] = {}
    for inst, rows in panel_1h.items():
        m = {}
        for r in rows:
            m[int(r[0])] = r
        maps[inst] = m

    snap_ts: set[int] = set()
    for m in maps.values():
        for ts in m:
            dt = bj.datetime.fromtimestamp(ts / 1000.0, tz=bj.BJ)
            if dt.hour == bj_hour and dt.minute == 0:
                snap_ts.add(ts)
    stamps = sorted(snap_ts)
    out: list[bj.Snap] = []

    for i in range(1, len(stamps)):
        ts = stamps[i]
        rank_ts = ts - HOUR_MS  # previous hour bar (completed at entry open)
        rank_prev = rank_ts - DAY_MS
        rets: dict[str, float] = {}
        px: dict[str, float] = {}
        vols: dict[str, float] = {}
        for inst, m in maps.items():
            if ts not in m or rank_ts not in m or rank_prev not in m:
                continue
            c_rank = float(m[rank_ts][4])
            c_prev = float(m[rank_prev][4])
            o_now = float(m[ts][1])
            if c_prev <= 0 or c_rank <= 0 or o_now <= 0:
                continue
            vol = 0.0
            t = rank_prev
            while t < rank_ts:
                row = m.get(t)
                if row:
                    vol += bj.quote_vol(row)
                t += HOUR_MS
            if vol < min_day_vol:
                continue
            rets[inst] = c_rank / c_prev - 1.0
            px[inst] = o_now
            vols[inst] = vol
        if len(rets) < 8:
            continue

        nxt = stamps[i + 1] if i + 1 < len(stamps) else None
        hi: dict[str, float] = {}
        lo: dict[str, float] = {}
        exit_px: dict[str, float] = {}
        for inst in rets:
            m = maps[inst]
            h = float(m[ts][2])
            l = float(m[ts][3])
            end = nxt if nxt is not None else ts + DAY_MS
            t = ts + HOUR_MS
            while t < end:
                row = m.get(t)
                if row:
                    h = max(h, float(row[2]))
                    l = min(l, float(row[3]))
                t += HOUR_MS
            hi[inst] = h
            lo[inst] = l
            if nxt is not None and nxt in m:
                exit_px[inst] = float(m[nxt][1])
            else:
                last_c = float(m[ts][4])
                t = ts
                while t < end:
                    if t in m:
                        last_c = float(m[t][4])
                    t += HOUR_MS
                exit_px[inst] = last_c
        out.append(
            bj.Snap(ts=ts, rets=rets, px=px, hi=hi, lo=lo, exit_px=exit_px, vols=vols)
        )
    return out


def build_snaps_rank_open24(
    panel_1h: dict[str, list[list[str]]],
    *,
    bj_hour: int,
    min_day_vol: float,
) -> list[bj.Snap]:
    """Entry at BJ hour open; rank = open(H)/open(H-24h) — known at entry, no look-ahead."""
    maps: dict[str, dict[int, list[str]]] = {}
    for inst, rows in panel_1h.items():
        m = {int(r[0]): r for r in rows}
        maps[inst] = m

    snap_ts: set[int] = set()
    for m in maps.values():
        for ts in m:
            dt = bj.datetime.fromtimestamp(ts / 1000.0, tz=bj.BJ)
            if dt.hour == bj_hour and dt.minute == 0:
                snap_ts.add(ts)
    stamps = sorted(snap_ts)
    out: list[bj.Snap] = []

    for i in range(1, len(stamps)):
        ts = stamps[i]
        prev = stamps[i - 1]
        # prefer exact 24h-back open
        ts_prev = ts - DAY_MS
        rets: dict[str, float] = {}
        px: dict[str, float] = {}
        vols: dict[str, float] = {}
        for inst, m in maps.items():
            if ts not in m:
                continue
            o_now = float(m[ts][1])
            row_prev = m.get(ts_prev) or m.get(prev)
            if not row_prev:
                continue
            o_prev = float(row_prev[1])
            if o_prev <= 0 or o_now <= 0:
                continue
            vol = 0.0
            t0 = int(row_prev[0])
            t = t0
            while t < ts:
                row = m.get(t)
                if row:
                    vol += bj.quote_vol(row)
                t += HOUR_MS
            if vol < min_day_vol:
                continue
            rets[inst] = o_now / o_prev - 1.0
            px[inst] = o_now
            vols[inst] = vol
        if len(rets) < 8:
            continue

        nxt = stamps[i + 1] if i + 1 < len(stamps) else None
        hi: dict[str, float] = {}
        lo: dict[str, float] = {}
        exit_px: dict[str, float] = {}
        for inst in rets:
            m = maps[inst]
            h = float(m[ts][2])
            l = float(m[ts][3])
            end = nxt if nxt is not None else ts + DAY_MS
            t = ts + HOUR_MS
            while t < end:
                row = m.get(t)
                if row:
                    h = max(h, float(row[2]))
                    l = min(l, float(row[3]))
                t += HOUR_MS
            hi[inst] = h
            lo[inst] = l
            if nxt is not None and nxt in m:
                exit_px[inst] = float(m[nxt][1])
            else:
                last_c = float(m[ts][4])
                t = ts
                while t < end:
                    if t in m:
                        last_c = float(m[t][4])
                    t += HOUR_MS
                exit_px[inst] = last_c
        out.append(
            bj.Snap(ts=ts, rets=rets, px=px, hi=hi, lo=lo, exit_px=exit_px, vols=vols)
        )
    return out


def eval_variant(name: str, build_fn, panel: dict) -> dict:
    legs = []
    for h in (0, 1):
        snaps = build_fn(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(d.crush_legs_from_snaps(snaps, h, top_n=TOP_N))
    days = d.day_pnls(legs, GATES, TOP_N, LEVER, sl=SL, mode="calendar")
    block = {"name": name, "n_days": len(days), "windows": {}}
    print(f"\n=== {name}  F H00+H01 Top3 SL10% @5x  days={len(days)} ===", flush=True)
    print(f"{'win':>4} {'eq':>10} {'pnl':>10} {'dd':>6} {'win%':>6} {'min':>8} blew  range", flush=True)
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
        w = days[-n:] if len(days) > n else days
        r = d.run_path(w)
        rng = f"{w[0]['day']}->{w[-1]['day']}" if w else "-"
        block["windows"][lab] = {**r, "range": rng, "n": len(w)}
        print(
            f"{lab:>4} {r['equity1']:10.1f} {r['pnl']:10.1f} "
            f"{r['dd']:6.2f} {r['win']:6.1f} {r['min_eq']:8.1f} {str(r['blew']):5s} {rng}",
            flush=True,
        )
    return block


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    panel = d.load_panel()
    print(f"panel insts={len(panel)}", flush=True)
    if len(panel) < 20:
        raise SystemExit("1H panel too small — need runs/backtest_board_bj_hour.json universe + candles")

    old = eval_variant("A same_hour_close (old BT, look-ahead)", bj.build_snaps, panel)
    new = eval_variant("B prev_hour_close (11点收盘定榜)", build_snaps_rank_prev_hour, panel)
    opn = eval_variant("C open24 open/open (整点已知)", build_snaps_rank_open24, panel)

    report = {
        "live": False,
        "note": (
            "A=old BT look-ahead close(H); B=prev hour close; C=open(H)/open(H-24h). "
            "F gates Top3 SL10% 5x H00+H01. No deny/cool/funding. panel≈25 names."
        ),
        "gates": GATES,
        "sl": SL,
        "lever": LEVER,
        "variants": [old, new, opn],
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
