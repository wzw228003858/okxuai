# -*- coding: utf-8 -*-
"""Stack round, pre-set rules to find 2025-01-20 CRV. Thresholds are not CRV's prints."""
from __future__ import annotations

import json
from collections import defaultdict
from itertools import combinations
from pathlib import Path

from okxuai.history import load_stored_candles

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_crv_stack_prec.json"
HOUR = 3_600_000

FILES = {"jan25": FLOW / "F_trades_A_bj01_vh_jan25_diag_jan25.json"}
for p in sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_ake_*.json")):
    lab = p.stem.split("_")[-1]
    if lab != "jan25":
        FILES[lab] = p


def _bars(rows):
    out = {}
    for r in rows:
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


def _walk(bars, entry, t0, hours):
    end = t0 + hours * HOUR
    peak = mae = 0.0
    peak_ts = t0
    last_c = None
    highs = []
    tt = (t0 // 60_000) * 60_000
    bucket_hi = None
    bucket_until = tt + 15 * 60_000
    while tt < end:
        got = bars.get(tt)
        if got and got[3] > 0:
            _o, h, l, c = got
            fav = h / entry - 1.0
            if fav > peak:
                peak = fav
                peak_ts = tt
            mae = max(mae, (entry - l) / entry)
            last_c = c
            if tt >= bucket_until:
                if bucket_hi is not None:
                    highs.append(bucket_hi)
                bucket_hi = h
                bucket_until = tt + 15 * 60_000
            else:
                bucket_hi = h if bucket_hi is None else max(bucket_hi, h)
        tt += 60_000
    if bucket_hi is not None:
        highs.append(bucket_hi)
    if last_c is None:
        return None
    lower = sum(1 for i in range(1, len(highs)) if highs[i] < highs[i - 1])
    return {
        "peak": peak,
        "peak_min": (peak_ts - t0) / 60_000,
        "rc": last_c / entry - 1.0,
        "gb": peak - (last_c / entry - 1.0),
        "mae": mae,
        "lh": lower,
    }


def _ret_at(bars, t_from, t_to):
    c0 = c1 = None
    for dt in range(0, 3):
        g0 = bars.get((t_from // 60_000) * 60_000 - dt * 60_000)
        if g0 and g0[3] > 0 and c0 is None:
            c0 = g0[3]
        g1 = bars.get((t_to // 60_000) * 60_000 - 60_000 - dt * 60_000)
        if g1 and g1[3] > 0 and c1 is None:
            c1 = g1[3]
    if not c0 or not c1:
        return None
    return c1 / c0 - 1.0


def _prior(bars, entry, t0):
    xs_t = (t0 // 60_000) * 60_000

    def _open_back(mins):
        tgt = xs_t - mins * 60_000
        for dt in range(0, 3):
            g = bars.get(tgt - dt * 60_000)
            if g and g[0] > 0:
                return entry / g[0] - 1.0
        return None

    tt = xs_t - 6 * HOUR
    hi = lo = None
    last_o = last_c = None
    while tt < xs_t:
        g = bars.get(tt)
        if g and g[3] > 0:
            hi = g[2] if hi is None else max(hi, g[2])
            lo = g[3] if lo is None else min(lo, g[3])
            if tt >= xs_t - HOUR and last_o is None:
                last_o = g[0]
            last_c = g[3]
        tt += 60_000
    return {
        "pre240": _open_back(240),
        "bounce6": (entry / lo - 1.0) if lo else None,
        "under6h": ((hi - entry) / entry) if hi else None,
        "last60_body": (last_c / last_o - 1.0) if last_o and last_c else None,
    }


RULES = {
    "peak_1to3": lambda r: 0.01 <= r["p2"] < 0.03,
    "peak_first30m": lambda r: r["pmin2"] <= 30,
    "still_green_2h": lambda r: r["rc2"] > 0,
    "giveback_le_1pct": lambda r: r["gb2"] <= 0.01,
    "giveback_le_0p5": lambda r: r["gb2"] <= 0.005,
    "mae_le_1pct": lambda r: r["mae2"] <= 0.01,
    "lower_highs_ge4": lambda r: r["lh2"] >= 4,
    "eth_up_1pct": lambda r: r["eth2"] is not None and r["eth2"] >= 0.01,
    "btc_flat_or_up": lambda r: r["btc2"] is not None and r["btc2"] >= 0,
    "pre4h_up_8pct": lambda r: r["pre240"] is not None and r["pre240"] >= 0.08,
    "pre1h_flat": lambda r: r["body60"] is not None and abs(r["body60"]) <= 0.005,
    "bounce6_ge_8pct": lambda r: r["bounce6"] is not None and r["bounce6"] >= 0.08,
    "under_high_3pct": lambda r: r["under6h"] is not None and 0 <= r["under6h"] <= 0.03,
    "still_same_peak_4h": lambda r: r["open4"] and r["pmin4"] <= 30 and r["p4"] < 0.03,
    "mae4_le_2pct": lambda r: r["open4"] and r["mae4"] <= 0.02,
    "btc4_up_1pct": lambda r: r["open4"] and r["btc4"] is not None and r["btc4"] >= 0.01,
    "close_red_4h": lambda r: r["open4"] and r["rc4"] < 0,
}


def main() -> None:
    by_inst = defaultdict(list)
    for lab, path in FILES.items():
        for t in json.loads(path.read_text(encoding="utf-8")):
            if str(t.get("side") or "") != "long":
                continue
            row = dict(t)
            row["lab"] = lab
            by_inst[str(t["inst"])].append(row)
    btc = _bars(load_stored_candles("BTC-USDT-SWAP", "1m"))
    eth = _bars(load_stored_candles("ETH-USDT-SWAP", "1m"))
    rows = []
    for inst, group in by_inst.items():
        bars = _bars(load_stored_candles(inst, "1m"))
        for t in group:
            entry = float(t.get("entry_px") or 0)
            t0 = int(t["entry_ts"])
            t1 = int(t["exit_ts"])
            if entry <= 0 or t1 <= t0 + 2 * HOUR:
                continue
            w2 = _walk(bars, entry, t0, 2)
            if not w2:
                continue
            prior = _prior(bars, entry, t0)
            open4 = t1 > t0 + 4 * HOUR
            w4 = _walk(bars, entry, t0, 4) if open4 else None
            rows.append(
                {
                    "inst": inst.split("-")[0],
                    "entry": t.get("entry_bj"),
                    "pnl": float(t.get("pnl") or 0),
                    "crv": inst.startswith("CRV")
                    and str(t.get("entry_bj") or "").startswith("2025-01-20"),
                    "p2": w2["peak"],
                    "pmin2": w2["peak_min"],
                    "rc2": w2["rc"],
                    "gb2": w2["gb"],
                    "mae2": w2["mae"],
                    "lh2": w2["lh"],
                    "eth2": _ret_at(eth, t0, t0 + 2 * HOUR),
                    "btc2": _ret_at(btc, t0, t0 + 2 * HOUR),
                    "pre240": prior["pre240"],
                    "bounce6": prior["bounce6"],
                    "under6h": prior["under6h"],
                    "body60": prior["last60_body"],
                    "open4": bool(w4),
                    "p4": w4["peak"] if w4 else None,
                    "pmin4": w4["peak_min"] if w4 else None,
                    "rc4": w4["rc"] if w4 else None,
                    "mae4": w4["mae"] if w4 else None,
                    "btc4": _ret_at(btc, t0, t0 + 4 * HOUR) if w4 else None,
                }
            )
    crv = next(r for r in rows if r["crv"])
    flags = {name: [bool(fn(r)) for r in rows] for name, fn in RULES.items()}
    crv_on = {name for name, fn in RULES.items() if fn(crv)}
    names = list(RULES)
    found = []
    for k in (4, 5, 6):
        for comb in combinations(names, k):
            if not set(comb) <= crv_on:
                continue
            if "peak_1to3" not in comb or "peak_first30m" not in comb:
                continue
            hit_i = [i for i in range(len(rows)) if all(flags[n][i] for n in comb)]
            w = [rows[i] for i in hit_i if rows[i]["pnl"] > 0]
            l = [rows[i] for i in hit_i if rows[i]["pnl"] <= 0]
            found.append(
                {
                    "rules": list(comb),
                    "n": len(hit_i),
                    "W": len(w),
                    "L": len(l),
                    "win_pnl": round(sum(r["pnl"] for r in w), 1),
                    "lose_pnl": round(sum(r["pnl"] for r in l), 1),
                    "wins": [f"{r['inst']} {r['entry']} +{r['pnl']:.0f}" for r in w[:6]],
                }
            )
    found.sort(key=lambda a: (a["W"], -len(a["rules"]), a["win_pnl"]))
    zero = [a for a in found if a["W"] == 0]
    out = {
        "note": "Round gates fixed in advance. A stack counts only if CRV passes every leg and the stack includes peak 1-3% plus peak inside 30m.",
        "n_open_2h": len(rows),
        "crv_passes": sorted(crv_on),
        "crv_fails": sorted(set(names) - crv_on),
        "n_stacks": len(found),
        "n_zero_win": len(zero),
        "zero_win": zero[:30],
        "lowest_win": found[:15],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"open2h={len(rows)} stacks={len(found)} zeroW={len(zero)} crv_on={sorted(crv_on)}",
        flush=True,
    )
    print("CRV fails", sorted(set(names) - crv_on), flush=True)
    for a in zero[:12]:
        print(f"  W0 L{a['L']} n={a['n']} {' + '.join(a['rules'])}", flush=True)
    if not zero:
        for a in found[:8]:
            print(f"  W{a['W']} L{a['L']} {' + '.join(a['rules'])} {a['wins']}", flush=True)


if __name__ == "__main__":
    main()
