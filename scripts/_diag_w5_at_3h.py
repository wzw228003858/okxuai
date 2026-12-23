# -*- coding: utf-8 -*-
"""At hold=3h, compare the five later trails with the other same-tape hits."""
from __future__ import annotations

import json
from pathlib import Path

from okxuai.history import load_stored_candles

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
HOUR = 3_600_000


def _bars(inst):
    out = {}
    for r in load_stored_candles(inst, "1m"):
        try:
            out[int(float(r[0]))] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
        except Exception:
            continue
    return out


def _walk(bars, entry, t0, hours):
    t0m = (t0 // 60_000) * 60_000
    end = t0m + hours * HOUR
    closes = []
    peak = mae = 0.0
    peak_ts = t0m
    lo = None
    tt = t0m
    while tt < end:
        g = bars.get(tt)
        if g and g[3] > 0 and tt + 59_999 >= t0:
            _o, h, l, c = g
            fav = h / entry - 1.0
            adv = (entry - l) / entry
            if fav > peak:
                peak, peak_ts = fav, tt
            mae = max(mae, adv)
            lo = l if lo is None else min(lo, l)
            closes.append(c)
        tt += 60_000
    if not closes:
        return None
    rc = closes[-1] / entry - 1.0
    return {
        "rc": rc,
        "peak": peak,
        "pmin": (peak_ts - t0) / 60_000,
        "gb": peak - rc,
        "mae": mae,
        "off_low": (closes[-1] - lo) / entry if lo else None,
    }


def main():
    hits = json.loads((FLOW / "F_diag_park2_plus2_fp.json").read_text(encoding="utf-8"))["hits"]
    tapes = {}
    for p in FLOW.glob("F_trades_A_bj01_*.json"):
        for t in json.loads(p.read_text(encoding="utf-8")):
            tapes[(str(t.get("inst", "")).split("-")[0], str(t.get("entry_bj")))] = t
    cache = {}
    print(f"{'tag':1} {'inst':6} {'pnl':7} {'open3':5} {'rc3':8} {'pk3':8} {'pmin':6} {'gb3':8} {'mae3':8} {'newhi':5}")
    for h in sorted(hits, key=lambda x: -x["pnl"]):
        t = tapes[(h["inst"], h["entry"])]
        inst = t["inst"]
        cache.setdefault(inst, _bars(inst))
        entry = float(t["entry_px"])
        t0 = int(t["entry_ts"])
        t1 = int(t["exit_ts"])
        open3 = t1 > t0 + 3 * HOUR
        w2 = _walk(cache[inst], entry, t0, 2)
        w3 = _walk(cache[inst], entry, t0, 3) if open3 else None
        tag = "W" if h["pnl"] > 0 else "L"
        if not w3:
            print(f"{tag} {h['inst']:6} {h['pnl']:7.1f} {'no':5} exit_before_3h")
            continue
        newhi = w3["peak"] > w2["peak"] + 1e-12
        print(
            f"{tag} {h['inst']:6} {h['pnl']:7.1f} {'yes':5} "
            f"{w3['rc']:8.3f} {w3['peak']:8.3f} {w3['pmin']:6.0f} "
            f"{w3['gb']:8.3f} {w3['mae']:8.3f} {int(newhi):5}"
        )


if __name__ == "__main__":
    main()
