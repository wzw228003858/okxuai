# -*- coding: utf-8 -*-
"""4h shape hits: features other than an MAE cap."""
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


def _close(bars, minute):
    for back in range(0, 3):
        g = bars.get(minute - back * 60_000)
        if g and g[3] > 0:
            return g[3]
    return None


def _feat(bars, btc, entry, t0):
    t0m = (t0 // 60_000) * 60_000
    end = t0m + 4 * HOUR
    closes = []
    peak = 0.0
    lo = None
    tt = t0m
    while tt < end:
        g = bars.get(tt)
        if g and g[3] > 0 and tt + 59_999 >= t0:
            _o, h, l, c = g
            peak = max(peak, h / entry - 1.0)
            lo = l if lo is None else min(lo, l)
            closes.append(c)
        tt += 60_000
    rc = closes[-1] / entry - 1.0
    last = closes[-60:]
    net_last_h = (last[0] - last[-1]) / last[0] if last else None
    red_last = sum(1 for i in range(1, len(last)) if last[i] < last[i - 1])
    off = (closes[-1] - lo) / entry if lo else None
    # prior hour body
    o0 = c0 = None
    tt = t0m - HOUR
    while tt < t0m:
        g = bars.get(tt)
        if g and g[3] > 0:
            if o0 is None:
                o0 = g[0]
            c0 = g[3]
        tt += 60_000
    body = (c0 / o0 - 1.0) if o0 and c0 else None
    b0 = _close(btc, t0m)
    b1 = _close(btc, end - 60_000)
    btc4 = (b1 / b0 - 1.0) if b0 and b1 else None
    return {
        "gb": peak - rc,
        "off": off,
        "last_h": net_last_h,
        "red60": red_last,
        "body": body,
        "btc4": btc4,
    }


def main():
    hits = json.loads((FLOW / "F_diag_crv_4h_fp.json").read_text(encoding="utf-8"))["hits"]
    tapes = {}
    for p in FLOW.glob("F_trades_A_bj01_*.json"):
        for t in json.loads(p.read_text(encoding="utf-8")):
            tapes[(str(t.get("inst", "")).split("-")[0], str(t.get("entry_bj")))] = t
    btc = _bars("BTC-USDT-SWAP")
    cache = {}
    rows = []
    for h in hits:
        t = tapes[(h["inst"], h["entry"])]
        inst = t["inst"]
        cache.setdefault(inst, _bars(inst))
        f = _feat(cache[inst], btc, float(t["entry_px"]), int(t["entry_ts"]))
        rows.append({**h, **f})
    # CRV row
    crv = next(r for r in rows if r["inst"] == "CRV" and str(r["entry"]).startswith("2025-01-20"))
    print(
        "CRV",
        {k: round(crv[k], 4) if isinstance(crv[k], float) else crv[k]
         for k in ("rc", "gb", "mae", "eth4", "off", "last_h", "red60", "body", "btc4")},
    )
    # Round gates that CRV passes, not an MAE cap. Report W/L.
    gates = {
        "rc<0": lambda r: r["rc"] < 0,
        "rc>-1%": lambda r: r["rc"] > -0.01,
        "gb<=3%": lambda r: r["gb"] <= 0.03,
        "gb<=2.5%": lambda r: r["gb"] <= 0.025 + 1e-9,
        "last_h flat <=0.5%": lambda r: r["last_h"] is not None and abs(r["last_h"]) <= 0.005,
        "last_h not down >1%": lambda r: r["last_h"] is not None and r["last_h"] <= 0.01,
        "body<=0.5%": lambda r: r["body"] is not None and r["body"] <= 0.005,
        "btc4>=0": lambda r: r["btc4"] is not None and r["btc4"] >= 0,
        "btc4>=1%": lambda r: r["btc4"] is not None and r["btc4"] >= 0.01,
        "eth4>=0": lambda r: r["eth4"] is not None and r["eth4"] >= 0,
        "eth4>=0.5%": lambda r: r["eth4"] is not None and r["eth4"] >= 0.005,
        "off<=1%": lambda r: r["off"] is not None and r["off"] <= 0.01,
        "red60>=30": lambda r: r["red60"] >= 30,
    }
    print("gate                         n   W   Wpnl   L")
    for name, fn in gates.items():
        if not fn(crv):
            print(f"{name:28} CRV fails")
            continue
        xs = [r for r in rows if fn(r)]
        w = [r for r in xs if r["pnl"] > 0]
        print(
            f"{name:28} {len(xs):3} {len(w):3} {sum(r['pnl'] for r in w):7.1f} {len(xs)-len(w):3}"
        )
    # stacks of gates CRV passes, size 2-3, skip mae
    names = [n for n, fn in gates.items() if fn(crv)]
    print("--- names ---")
    for title, pred in (
        ("eth>=0 and red60>=30", lambda r: r["eth4"] is not None and r["eth4"] >= 0 and r["red60"] >= 30),
        ("eth>=0.5% and red60>=30", lambda r: r["eth4"] is not None and r["eth4"] >= 0.005 and r["red60"] >= 30),
        ("body<=0.5% and eth>=0", lambda r: r["body"] is not None and r["body"] <= 0.005 and r["eth4"] is not None and r["eth4"] >= 0),
        ("rc -1%..0 and off<=1%", lambda r: -0.01 < r["rc"] < 0 and r["off"] is not None and r["off"] <= 0.01),
    ):
        xs = [r for r in rows if pred(r)]
        print(title)
        for r in sorted(xs, key=lambda x: x["pnl"]):
            print(
                f"  {r['inst']:8} {r['pnl']:+8.1f} rc={r['rc']:+.3f} eth={r['eth4']:+.3f} "
                f"red60={r['red60']} body={r['body']:+.3f} off={r['off']:.3f} gb={r['gb']:.3f}"
            )
    from itertools import combinations
    shown = 0
    for k in (2, 3):
        for combo in combinations(names, k):
            xs = [r for r in rows if all(gates[n](r) for n in combo)]
            w = [r for r in xs if r["pnl"] > 0]
            if w:
                continue
            if len(xs) > 8:
                continue
            print(f"  {len(xs):2} L {combo}")
            shown += 1
            if shown > 25:
                return


if __name__ == "__main__":
    main()
