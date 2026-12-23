# -*- coding: utf-8 -*-
"""Pin down why MET is on 1H board but not ticker freeze T00."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import backtest_board_bj_hour as bj
import _live_eq500_hourly_monitor as mon
import retest_F_live_now as bt
from okxuai.client import OkxClient
from okxuai.live_board_crush import _ticker_quote_vol_usdt

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
INST = "MET-USDT-SWAP"
HOUR = "2026-09-13T00"


def main() -> int:
    hour_ts = int(
        datetime.strptime(HOUR, "%Y-%m-%dT%H").replace(tzinfo=BJ).timestamp() * 1000
    )
    min_vol = 20e6
    fr = json.loads(
        (ROOT / "runs" / "board_freeze_cache" / f"{HOUR}_ticker.json").read_text(
            encoding="utf-8"
        )
    )
    snap = json.loads(
        (ROOT / "runs" / "accounts" / "wzwzh" / "hour_snaps" / f"{HOUR}.json").read_text(
            encoding="utf-8"
        )
    )
    print("freeze saved_bj", fr.get("saved_bj"), "n", fr.get("n_rets"))
    print("snap keys", sorted(snap.keys())[:30])
    bf = snap.get("board_freeze") or {}
    print("snap freeze n", bf.get("n_rets"), "has MET", INST in dict(bf.get("rets") or {}))

    # BT 1H vol breakdown
    panel = mon._load_panel()
    rows = panel.get(INST) or []
    by_ts = {int(r[0]): r for r in rows}
    vol_from = hour_ts - DAY_MS
    parts = []
    total = 0.0
    t = vol_from
    while t < hour_ts:
        row = by_ts.get(t)
        if row:
            q = bj.quote_vol(row)
            total += q
            parts.append((t, q, row))
        t += HOUR_MS
    parts_nz = [(a, b, c) for a, b, c in parts if b > 0]
    print(f"\nBT window [{vol_from},{hour_ts}) exclusive end = T00 open")
    print(f"MET 1H quote_vol sum = {total:.2f} ({total/1e6:.3f}M) gate={min_vol/1e6:.0f}M pass={total>=min_vol}")
    print(f"hours with quote>0: {len(parts_nz)} / {len(parts)}")
    parts_nz.sort(key=lambda x: -x[1])
    print("top contributing hours:")
    for ts, q, row in parts_nz[:8]:
        dt = datetime.fromtimestamp(ts / 1000, BJ)
        print(
            f"  {dt:%m-%d %H}: quote={q/1e6:.3f}M "
            f"vol={row[5]} volCcy={row[6] if len(row)>6 else '?'} "
            f"volCcyQuote={row[7] if len(row)>7 else '?'} o={row[1]}"
        )

    # Live ticker NOW (proxy — not exact freeze-time)
    c = OkxClient(api_key="x", api_secret="x", passphrase="x", demo=False)
    data = c.request(
        "GET", "/api/v5/market/ticker", {"instId": INST}, auth=False, retries=2
    )
    tk = (data.get("data") or [{}])[0]
    last = float(tk.get("last") or 0)
    open24 = float(tk.get("open24h") or 0)
    vol_ccy = float(tk.get("volCcy24h") or 0)
    vol_ccy24 = float(tk.get("volCcy24h") or 0)
    vol24 = float(tk.get("vol24h") or 0)
    q_now = _ticker_quote_vol_usdt(tk)
    print("\nOKX ticker NOW (not freeze instant):")
    print(
        f"  last={last} open24h={open24} vol24h={vol24} volCcy24h={vol_ccy24} "
        f"quote≈volCcy24h*last={q_now:.2f} ({q_now/1e6:.3f}M) pass={q_now>=min_vol}"
    )
    print("  raw ticker keys sample:", {k: tk.get(k) for k in ('last','open24h','vol24h','volCcy24h','volCcyQuote24h','sodUtc8') if k in tk or True})

    # Compare freeze universe: lowest vols
    tvols = {str(k): float(v) for k, v in dict(fr.get("vols") or {}).items()}
    ranked = sorted(tvols.items(), key=lambda x: x[1])
    print(f"\nTicker freeze liquid n={len(tvols)} (all >=min_vol)")
    print("  lowest 5 vols in freeze:")
    for k, v in ranked[:5]:
        print(f"    {k.split('-')[0]:12s} {v/1e6:.3f}M")
    print("  MET absent => at freeze, ticker quote vol < 20M OR filtered before vol map")

    # How close is BT vol to gate
    print(f"\nDELTA: BT_1H_vol - min_vol = {total - min_vol:.2f} USDT ({(total-min_vol)/1e6:+.3f}M)")
    print(f"DELTA: freeze_min_vol_member - BT_MET = {ranked[0][1] - total:.2f} ({(ranked[0][1]-total)/1e6:+.3f}M)")

    # open24 ret check
    prev = hour_ts - 24 * HOUR_MS
    r0 = by_ts.get(hour_ts)
    r1 = by_ts.get(prev)
    if r0 and r1:
        ret = float(r0[1]) / float(r1[1]) - 1.0
        print(f"\n1H open24 ret: open(T00)={r0[1]} / open(T-24h)={r1[1]} => {ret*100:.2f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
