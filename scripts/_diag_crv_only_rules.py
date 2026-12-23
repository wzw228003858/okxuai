# -*- coding: utf-8 -*-
"""Find rules that match 2025-01-20 CRV long and as few other longs as possible.

Same tapes as the stall scan (vh jan25, ake other months). Does not change the book.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from okxuai.history import load_stored_candles

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_crv_only_rules.json"
HOUR = 3_600_000

FILES = {"jan25": FLOW / "F_trades_A_bj01_vh_jan25_diag_jan25.json"}
for p in sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_ake_*.json")):
    lab = p.stem.split("_")[-1]
    if lab != "jan25":
        FILES[lab] = p


def _bars(rows: list) -> dict[int, tuple[float, float, float, float]]:
    out = {}
    for r in rows:
        try:
            out[int(float(r[0]))] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
        except Exception:
            continue
    return out


def _slice(bars: dict, t0: int, t1: int) -> list[tuple[int, float, float, float, float]]:
    tt = (t0 // 60_000) * 60_000
    xs = []
    while tt < t1:
        got = bars.get(tt)
        if got and got[3] > 0:
            xs.append((tt, *got))
        tt += 60_000
    return xs


def _feat(xs: list, entry: float, t0: int, maj: dict[str, dict]) -> dict | None:
    if not xs or entry <= 0:
        return None
    peak = mae = 0.0
    peak_ts = xs[0][0]
    hi = entry
    lo = entry
    for t, _o, h, l, _c in xs:
        fav = h / entry - 1.0
        adv = (entry - l) / entry
        if fav > peak:
            peak = fav
            peak_ts = t
        mae = max(mae, adv)
        hi = max(hi, h)
        lo = min(lo, l)
    last_c = xs[-1][4]
    rc = last_c / entry - 1.0
    # 15m highs
    highs = []
    t = (t0 // 60_000) * 60_000
    end = xs[-1][0] + 60_000
    while t < end:
        chunk = [x for x in xs if t <= x[0] < t + 15 * 60_000]
        if chunk:
            highs.append(max(x[2] for x in chunk))
        t += 15 * 60_000
    lower = 0
    for i in range(1, len(highs)):
        if highs[i] < highs[i - 1]:
            lower += 1
    pre = _slice  # silence linters
    del pre
    out = {
        "peak": peak,
        "peak_min": (peak_ts - t0) / 60_000,
        "rc": rc,
        "mae": mae,
        "giveback": peak - rc,
        "range": (hi - lo) / entry,
        "lower_highs": float(lower),
        "n15": float(len(highs)),
    }
    for name, mb in maj.items():
        c0 = c1 = None
        for dt in range(0, 3):
            g0 = mb.get(((t0 // 60_000) * 60_000) - dt * 60_000)
            if g0 and g0[3] > 0 and c0 is None:
                c0 = g0[3]
            g1 = mb.get(xs[-1][0] - dt * 60_000)
            if g1 and g1[3] > 0 and c1 is None:
                c1 = g1[3]
        out[f"{name}_ret"] = (c1 / c0 - 1.0) if c0 and c1 else None
    return out


def _prior(bars: dict, entry: float, t0: int) -> dict:
    xs = _slice(bars, t0 - 6 * HOUR, t0)
    out = {
        "pre60": None,
        "pre240": None,
        "bounce6": None,
        "dump6": None,
        "under6h": None,
        "last60_body": None,
    }
    if not xs:
        return out
    # pre returns from close-to-close using opens of the lookback minute
    def _ret(mins: int) -> float | None:
        tgt = t0 - mins * 60_000
        for dt in range(0, 3):
            g = bars.get(tgt - dt * 60_000)
            if g and g[0] > 0:
                return entry / g[0] - 1.0
        return None

    out["pre60"] = _ret(60)
    out["pre240"] = _ret(240)
    hi = max(x[2] for x in xs)
    lo = min(x[3] for x in xs)
    if lo > 0:
        out["bounce6"] = entry / lo - 1.0
    if hi > 0:
        out["dump6"] = hi / entry - 1.0
        out["under6h"] = (hi - entry) / entry
    last = [x for x in xs if x[0] >= t0 - HOUR]
    if last and last[0][1] > 0:
        out["last60_body"] = last[-1][4] / last[0][1] - 1.0
    return out


def main() -> None:
    trades = []
    for lab, path in FILES.items():
        for t in json.loads(path.read_text(encoding="utf-8")):
            if str(t.get("side") or "") != "long":
                continue
            row = dict(t)
            row["lab"] = lab
            trades.append(row)
    by_inst: dict[str, list] = defaultdict(list)
    for t in trades:
        by_inst[str(t["inst"])].append(t)
    maj = {
        "btc": _bars(load_stored_candles("BTC-USDT-SWAP", "1m")),
        "eth": _bars(load_stored_candles("ETH-USDT-SWAP", "1m")),
        "sol": _bars(load_stored_candles("SOL-USDT-SWAP", "1m")),
    }
    rows_by_h: dict[int, list[dict]] = {2: [], 3: [], 4: []}
    crv_key = None
    for inst, group in by_inst.items():
        bars = _bars(load_stored_candles(inst, "1m"))
        for t in group:
            entry = float(t.get("entry_px") or 0)
            t0 = int(t["entry_ts"])
            t1 = int(t["exit_ts"])
            if entry <= 0:
                continue
            prior = _prior(bars, entry, t0)
            base = {
                "lab": t["lab"],
                "inst": inst.split("-")[0],
                "entry": t.get("entry_bj"),
                "pnl": float(t.get("pnl") or 0),
                "reason": t.get("reason"),
                "rank": float(t.get("rank_ret") or 0),
                **prior,
            }
            is_crv = base["inst"] == "CRV" and str(base["entry"]).startswith("2025-01-20")
            for h in (2, 3, 4):
                if t1 <= t0 + h * HOUR:
                    continue
                xs = _slice(bars, t0, t0 + h * HOUR)
                feat = _feat(xs, entry, t0, maj)
                if not feat:
                    continue
                # 2h shape gate used as the parent: early peak in [1%, 3%)
                early = feat["peak_min"] <= 30 and 0.01 <= feat["peak"] < 0.03
                row = {**base, **feat, "shape2h": early}
                if is_crv:
                    crv_key = (h, len(rows_by_h[h]))
                rows_by_h[h].append(row)
    assert crv_key, "CRV row missing"
    keys = [
        "peak", "peak_min", "rc", "mae", "giveback", "range", "lower_highs",
        "btc_ret", "eth_ret", "sol_ret", "pre60", "pre240", "bounce6", "dump6",
        "under6h", "last60_body", "rank",
    ]
    solos = []
    near = []
    for h, rows in rows_by_h.items():
        crv = rows[crv_key[1]] if h == crv_key[0] else next(
            r for r in rows if r["inst"] == "CRV" and str(r["entry"]).startswith("2025-01-20")
        )
        pool = [r for r in rows if r is not crv and r.get("shape2h")]
        # also search inside the shape only; CRV must be in the shape
        if not crv.get("shape2h") and h == 2:
            pool = [r for r in rows if r is not crv]
        for key in keys:
            v = crv.get(key)
            if v is None:
                continue
            for side, pred in (
                ("<=", lambda x, bound=v: x is not None and x <= bound + 1e-12),
                (">=", lambda x, bound=v: x is not None and x >= bound - 1e-12),
            ):
                hit = [r for r in pool if pred(r.get(key))]
                rec = {
                    "h": h,
                    "rule": f"at {h}h, {key} {side} {round(float(v), 5)}",
                    "n_other": len(hit),
                    "other_winner": sum(1 for r in hit if r["pnl"] > 0),
                    "names": [f"{r['inst']} {r['entry']} pnl={r['pnl']:.1f}" for r in hit[:8]],
                }
                if len(hit) == 0:
                    solos.append(rec)
                elif len(hit) <= 3:
                    near.append(rec)
        # pairs among selective single gates (n_other<=12) on the shape pool
        selective = []
        for key in keys:
            v = crv.get(key)
            if v is None:
                continue
            for side in ("<=", ">="):
                def _ok(r, key=key, side=side, v=v):
                    x = r.get(key)
                    if x is None:
                        return False
                    return x <= v + 1e-12 if side == "<=" else x >= v - 1e-12
                n = sum(1 for r in pool if _ok(r))
                if n <= 12:
                    selective.append((key, side, float(v), _ok, n))
        for i in range(len(selective)):
            for j in range(i + 1, len(selective)):
                a, b = selective[i], selective[j]
                if a[0] == b[0]:
                    continue
                hit = [r for r in pool if a[3](r) and b[3](r)]
                if len(hit) > 0:
                    continue
                solos.append(
                    {
                        "h": h,
                        "rule": (
                            f"at {h}h, {a[0]} {a[1]} {round(a[2], 5)} "
                            f"AND {b[0]} {b[1]} {round(b[2], 5)}"
                        ),
                        "n_other": 0,
                        "other_winner": 0,
                        "names": [],
                    }
                )
    # de-dup pair explosion: keep pairs whose parts are not themselves solos
    solo_txt = {s["rule"] for s in solos}
    summary = {
        "n_long": len(trades),
        "months": sorted(FILES),
        "note": "Parent set is longs still open, early 30m peak in [1%, 3%). Bounds are CRV's own value. In-sample, one trade.",
        "crv": {
            str(h): next(
                r for r in rows_by_h[h]
                if r["inst"] == "CRV" and str(r["entry"]).startswith("2025-01-20")
            )
            for h in (2, 3, 4)
        },
        "solo": solos,
        "near": sorted(near, key=lambda r: (r["n_other"], r["h"])),
    }
    # drop huge pair list noise: if a single key is already solo, drop pairs that contain it
    single_solos = [s for s in solos if " AND " not in s["rule"]]
    single_bits = {s["rule"].split(", ", 1)[-1] for s in single_solos}
    kept_pairs = []
    for s in solos:
        if " AND " not in s["rule"]:
            continue
        body = s["rule"].split(", ", 1)[-1]
        parts = body.split(" AND ")
        if any(p in single_bits for p in parts):
            continue
        kept_pairs.append(s)
    summary["solo"] = single_solos + kept_pairs[:40]
    summary["n_solo_single"] = len(single_solos)
    summary["n_solo_pairs_raw"] = sum(1 for s in solos if " AND " in s["rule"])
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"solos_single={len(single_solos)} pairs_kept={len(kept_pairs)} near={len(near)}", flush=True)
    for s in single_solos:
        print(" SOLO", s["rule"], flush=True)
    for s in summary["near"][:15]:
        print(f" NEAR n={s['n_other']}", s["rule"], s["names"], flush=True)


if __name__ == "__main__":
    main()
