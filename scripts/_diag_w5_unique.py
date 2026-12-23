# -*- coding: utf-8 -*-
"""Which features separate the five later trails from the other park2 hits."""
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


def _feat(bars, btc, eth, entry, t0):
    t0m = (t0 // 60_000) * 60_000
    end = t0m + 2 * HOUR
    closes = []
    peak = mae = 0.0
    peak_ts = mae_ts = t0m
    lo = hi = None
    tt = t0m
    while tt < end:
        g = bars.get(tt)
        if g and g[3] > 0 and tt + 59_999 >= t0:
            o, h, l, c = g
            fav = h / entry - 1.0
            adv = (entry - l) / entry
            if fav > peak:
                peak, peak_ts = fav, tt
            if adv > mae:
                mae, mae_ts = adv, tt
            lo = l if lo is None else min(lo, l)
            hi = h if hi is None else max(hi, h)
            closes.append(c)
        tt += 60_000
    rc = closes[-1] / entry - 1.0
    win = closes[-30:]
    downs = sum(1 for i in range(1, len(win)) if win[i] < win[i - 1])
    net30 = (win[0] - win[-1]) / win[0]
    off_low = (closes[-1] - lo) / entry
    reclaim = off_low / mae if mae > 1e-9 else None
    last_o = last_c = None
    tt = t0m - HOUR
    while tt < t0m:
        g = bars.get(tt)
        if g and g[3] > 0:
            if last_o is None:
                last_o = g[0]
            last_c = g[3]
        tt += 60_000
    body = (last_c / last_o - 1.0) if last_o and last_c else None

    def cret(src):
        c0 = c1 = None
        for back in range(0, 3):
            g0 = src.get(t0m - back * 60_000)
            g1 = src.get(end - 60_000 - back * 60_000)
            if g0 and g0[3] > 0 and c0 is None:
                c0 = g0[3]
            if g1 and g1[3] > 0 and c1 is None:
                c1 = g1[3]
        if not c0 or not c1:
            return None
        return c1 / c0 - 1.0

    return {
        "rc": rc,
        "gb": peak - rc,
        "mae": mae,
        "off_low": off_low,
        "reclaim": reclaim,
        "net30": net30,
        "d30": downs,
        "body": body,
        "btc": cret(btc),
        "eth": cret(eth),
        "pmin": (peak_ts - t0) / 60_000,
        "mmin": (mae_ts - t0) / 60_000,
    }


def main():
    hits = json.loads((FLOW / "F_diag_park2_plus2_fp.json").read_text(encoding="utf-8"))["hits"]
    tapes = {}
    for p in (FLOW).glob("F_trades_A_bj01_*.json"):
        for t in json.loads(p.read_text(encoding="utf-8")):
            tapes[(str(t.get("inst", "")).split("-")[0], str(t.get("entry_bj")))] = t
    btc = _bars("BTC-USDT-SWAP")
    eth = _bars("ETH-USDT-SWAP")
    cache = {}
    rows = []
    for h in hits:
        t = tapes[(h["inst"], h["entry"])]
        inst = t["inst"]
        cache.setdefault(inst, _bars(inst))
        f = _feat(cache[inst], btc, eth, float(t["entry_px"]), int(t["entry_ts"]))
        rows.append((h["pnl"] > 0, h["inst"], h["pnl"], f))
    keys = list(rows[0][3])
    print("tag inst pnl " + " ".join(f"{k:>8}" for k in keys))
    for win, inst, pnl, f in sorted(rows, key=lambda x: -x[2]):
        vals = []
        for k in keys:
            v = f[k]
            vals.append(f"{v:8.3f}" if isinstance(v, float) else f"{v:8}")
        print(("W" if win else "L"), f"{inst:6}", f"{pnl:7.1f}", " ".join(vals))
    print("--- gaps (winners entirely on one side of every loser) ---")
    wins = [r[3] for r in rows if r[0]]
    loses = [r[3] for r in rows if not r[0]]
    for k in keys:
        wv = [r[k] for r in wins if r[k] is not None]
        lv = [r[k] for r in loses if r[k] is not None]
        if not wv or not lv:
            continue
        if min(wv) > max(lv):
            print(f"  {k}: winners > {min(wv):.4f}  losers <= {max(lv):.4f}")
        elif max(wv) < min(lv):
            print(f"  {k}: winners < {max(wv):.4f}  losers >= {min(lv):.4f}")


if __name__ == "__main__":
    main()
