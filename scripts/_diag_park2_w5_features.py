# -*- coding: utf-8 -*-
"""Extra causal features at the 2h bar for park2_drop3 hits."""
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
            out[int(float(r[0]))] = (
                float(r[1]),
                float(r[2]),
                float(r[3]),
                float(r[4]),
            )
        except Exception:
            continue
    return out


def _close(bars, minute):
    for back in range(0, 3):
        g = bars.get(int(minute) - back * 60_000)
        if g and g[3] > 0:
            return g[3]
    return None


def _feat(bars, btc, entry, t0):
    t0m = (t0 // 60_000) * 60_000
    end = t0 + 2 * HOUR
    peak = mae = 0.0
    peak_ts = mae_ts = t0m
    last_c = None
    hi15 = []
    bucket = None
    bucket_until = t0m + 15 * 60_000
    red15 = 0
    prev_c = None
    down_run = max_down = 0
    h1_hi = h1_lo = None
    h2_hi = h2_lo = None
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
            last_c = c
            if tt >= bucket_until:
                if bucket is not None:
                    hi15.append(bucket)
                bucket = h
                bucket_until = tt + 15 * 60_000
            else:
                bucket = h if bucket is None else max(bucket, h)
            if c < o:
                red15 += 1
            if prev_c is not None and c < prev_c:
                down_run += 1
                max_down = max(max_down, down_run)
            else:
                down_run = 0
            prev_c = c
            if tt < t0m + HOUR:
                h1_hi = h if h1_hi is None else max(h1_hi, h)
                h1_lo = l if h1_lo is None else min(h1_lo, l)
            else:
                h2_hi = h if h2_hi is None else max(h2_hi, h)
                h2_lo = l if h2_lo is None else min(h2_lo, l)
        tt += 60_000
    if bucket is not None:
        hi15.append(bucket)
    lower = sum(1 for i in range(1, len(hi15)) if hi15[i] < hi15[i - 1] - 1e-12)

    def back_open(mins):
        tgt = t0m - mins * 60_000
        for dt in range(0, 3):
            g = bars.get(tgt - dt * 60_000)
            if g and g[0] > 0:
                return entry / g[0] - 1.0
        return None

    lo6 = hi6 = None
    last_o = last_hc = None
    tt = t0m - 6 * HOUR
    while tt < t0m:
        g = bars.get(tt)
        if g and g[3] > 0:
            hi6 = g[2] if hi6 is None else max(hi6, g[2])
            lo6 = g[3] if lo6 is None else min(lo6, g[3])
            if tt >= t0m - HOUR and last_o is None:
                last_o = g[0]
            last_hc = g[3]
        tt += 60_000
    b0 = _close(btc, t0m)
    b1 = _close(btc, end - 60_000)
    rc = last_c / entry - 1.0 if last_c else None
    return {
        "pre4h": back_open(240),
        "pre1h_body": (last_hc / last_o - 1.0) if last_o and last_hc else None,
        "bounce6": (entry / lo6 - 1.0) if lo6 else None,
        "under6": ((hi6 - entry) / entry) if hi6 else None,
        "lh15": lower,
        "red15": red15,
        "max_down_run": max_down,
        "mae_min": (mae_ts - t0) / 60_000,
        "h2_lower_high": bool(h1_hi and h2_hi and h2_hi < h1_hi),
        "h2_lower_low": bool(h1_lo and h2_lo and h2_lo < h1_lo),
        "btc2": (b1 / b0 - 1.0) if b0 and b1 else None,
        "rc": rc,
    }


def main():
    raw = json.loads((FLOW / "F_diag_park2_drop3_fp.json").read_text(encoding="utf-8"))
    hits = raw["hits"]
    by = {}
    for h in hits:
        by.setdefault(h["inst"], []).append(h)
    btc = _bars("BTC-USDT-SWAP")
    tapes = {}
    for p in FLOW.glob("F_trades_A_bj01_*.json"):
        for t in json.loads(p.read_text(encoding="utf-8")):
            key = (str(t.get("inst", "")).split("-")[0], str(t.get("entry_bj")))
            tapes[key] = t
    rows = []
    cache = {}
    for h in hits:
        t = tapes.get((h["inst"], h["entry"]))
        if not t:
            print("missing", h["inst"], h["entry"])
            continue
        inst = t["inst"]
        if inst not in cache:
            cache[inst] = _bars(inst)
        f = _feat(cache[inst], btc, float(t["entry_px"]), int(t["entry_ts"]))
        tag = "W" if float(h["actual_pnl"]) > 0 else "L"
        rows.append((tag, h["inst"], float(h["actual_pnl"]), f))
    keys = [
        "pre4h",
        "pre1h_body",
        "bounce6",
        "under6",
        "lh15",
        "red15",
        "max_down_run",
        "mae_min",
        "h2_lower_high",
        "h2_lower_low",
        "btc2",
        "rc",
    ]
    hdr = " ".join(f"{k:>8}" for k in keys)
    print(f"{'':1} {'inst':6} {'pnl':7} {hdr}")
    for tag, inst, pnl, f in sorted(rows, key=lambda x: -x[2]):
        vals = []
        for k in keys:
            v = f[k]
            if isinstance(v, bool):
                vals.append(f"{int(v):>8}")
            elif isinstance(v, int):
                vals.append(f"{v:>8}")
            elif v is None:
                vals.append(f"{'':>8}")
            else:
                vals.append(f"{v:8.3f}")
        print(f"{tag} {inst:6} {pnl:7.1f} {' '.join(vals)}")


if __name__ == "__main__":
    main()
