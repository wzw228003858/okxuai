# -*- coding: utf-8 -*-
"""Drop VIRTUAL-fitted bands. Keep the shape only.

Fitted bands removed: mfe15 in [1.5, 2.5], giveback>=1.8pp,
under-high<=0.5%, c15<=-0.3%, after-15m wick<=+0.5%, mae60>=-3.5%.

Shape:
  prior up, first 15m goes green then closes red,
  optional: still not armed by 90m and did not make a higher high.
Exit at the 15m close, or at the 90m close when the grind is required.
cf = margin * that close vs entry. Local candles only.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from okxuai.history import load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "F_diag_virtual_shape_loose.json"
FLOW = ROOT / "runs" / "bt_flows"


def _idx(ts: list[int], t_ms: int) -> int:
    lo, hi = 0, len(ts)
    while lo < hi:
        mid = (lo + hi) // 2
        if ts[mid] + 59_999 < t_ms:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _load(inst: str, bar: str):
    raw = load_stored_candles(inst, bar) or []
    ts: list[int] = []
    ohlc: list[tuple[float, float, float, float]] = []
    by: dict[int, tuple[float, float, float, float]] = {}
    for r in raw:
        try:
            t = int(float(r[0]))
            o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
        except Exception:
            continue
        ts.append(t)
        ohlc.append((o, h, l, c))
        by[t] = (o, h, l, c)
    return ts, ohlc, by


def _open_at(by: dict, t_ms: int) -> float | None:
    for dt in range(0, 3):
        b = by.get(t_ms - dt * 60_000)
        if b:
            return b[0]
    return None


def _feat(by1: dict, t0: int, entry: float, ts15: list[int], ohlc15: list) -> dict | None:
    i = _idx(ts15, t0)
    if i >= len(ts15):
        return None
    if ts15[i] + 900_000 <= t0:
        i += 1
        if i >= len(ts15):
            return None
    _o, h15, _l15, c15b = ohlc15[i]
    mfe15 = (h15 - entry) / entry
    c15 = (c15b - entry) / entry
    pre = {}
    for mins in (60, 90):
        o = _open_at(by1, t0 - mins * 60_000)
        pre[mins] = None if o is None or o <= 0 else (entry - o) / o

    mfe = 0.0
    best_after = -9.0
    c90 = None
    armed = None
    for hold in range(0, 90):
        b = by1.get(t0 + hold * 60_000)
        if not b:
            continue
        _o, h, _l, c = b
        fav = (h - entry) / entry
        mfe = max(mfe, fav)
        if armed is None and mfe >= 0.03:
            armed = hold
        if hold >= 15:
            best_after = max(best_after, fav)
        if hold == 89:
            c90 = (c - entry) / entry
    return {
        "mfe15": mfe15,
        "c15": c15,
        "pre60": pre[60],
        "pre90": pre[90],
        "mfe90": mfe,
        "armed_min": armed,
        "best_after15": None if best_after < -8 else best_after,
        "c90": c90,
    }


def _cf(margin: float, ret: float | None, act: float) -> float:
    if margin > 0 and ret is not None:
        return margin * ret
    return act


def _pack(hits: list[dict]) -> dict:
    trails = [r for r in hits if r["reason"] == "trail"]
    sls = [r for r in hits if r["reason"] == "sl"]
    names = {(r["sym"], str(r["entry_bj"])) for r in hits}
    marks = {
        "VIRTUAL": ("VIRTUAL", "2025-01-07 00:00:00") in names,
        "RAVE": ("RAVE", "2025-12-25 00:00:00") in names,
        "BERA": ("BERA", "2026-02-12 00:00:00") in names,
    }
    worst = sorted(trails, key=lambda r: r["delta"])[:8]
    return {
        "n": len(hits),
        "delta": round(sum(r["delta"] for r in hits), 1),
        "n_trail": len(trails),
        "trail_delta": round(sum(r["delta"] for r in trails), 1),
        "n_sl": len(sls),
        "sl_delta": round(sum(r["delta"] for r in sls), 1),
        "marks": marks,
        "worst_trails": [
            {
                "sym": r["sym"],
                "entry_bj": r["entry_bj"],
                "act": round(r["pnl"], 1),
                "cf": round(r["cf"], 1),
                "delta": round(r["delta"], 1),
            }
            for r in worst
        ],
    }


def main() -> None:
    files = sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_ake_*.json"))
    trades: list[dict] = []
    for f in files:
        trades.extend(json.loads(f.read_text(encoding="utf-8")))
    longs = [t for t in trades if str(t.get("side") or "").lower() == "long"]
    print(f"longs={len(longs)} files={len(files)}", flush=True)
    by_inst: dict[str, list] = defaultdict(list)
    for t in longs:
        by_inst[str(t["inst"])].append(t)

    rows: list[dict] = []
    miss = 0
    for n, (inst, legs) in enumerate(sorted(by_inst.items()), 1):
        ts15, ohlc15, _ = _load(inst, "15m")
        _ts1, _ohlc1, by1 = _load(inst, "1m")
        if not ts15 or not by1:
            miss += len(legs)
            continue
        if n % 40 == 0:
            print(f"  {n}/{len(by_inst)} rows={len(rows)}", flush=True)
        for t in legs:
            entry = float(t["entry_px"])
            if entry <= 0:
                continue
            feat = _feat(by1, int(t["entry_ts"]), entry, ts15, ohlc15)
            if feat is None:
                miss += 1
                continue
            rows.append(
                {
                    "sym": inst.split("-")[0],
                    "entry_bj": t.get("entry_bj"),
                    "reason": str(t.get("reason") or ""),
                    "pnl": float(t["pnl"]),
                    "margin": float(t.get("margin") or 0),
                    **feat,
                }
            )
    print(f"rows={len(rows)} miss={miss}", flush=True)

    def prior_up(r):
        return (r["pre60"] is not None and r["pre60"] > 0) or (
            r["pre90"] is not None and r["pre90"] > 0
        )

    def prior_big(r):
        return (r["pre60"] is not None and r["pre60"] >= 0.05) or (
            r["pre90"] is not None and r["pre90"] >= 0.05
        )

    def turned_red(r):
        return r["mfe15"] > 0 and r["c15"] < 0

    def grind(r):
        return r["armed_min"] is None and r["mfe90"] < 0.03 and (
            r["best_after15"] is not None and r["best_after15"] <= r["mfe15"]
        )

    specs = {
        "up_then_red_exit15": (lambda r: prior_up(r) and turned_red(r), "c15"),
        "big_then_red_exit15": (lambda r: prior_big(r) and turned_red(r), "c15"),
        "big_red_grind90": (lambda r: prior_big(r) and turned_red(r) and grind(r), "c90"),
    }
    rules = {}
    for name, (pred, ek) in specs.items():
        hits = []
        for r in rows:
            if not pred(r):
                continue
            ret = r.get(ek)
            if ret is None:
                continue
            cf = _cf(r["margin"], ret, r["pnl"])
            hits.append({**r, "cf": cf, "delta": cf - r["pnl"]})
        rules[name] = _pack(hits)
        p = rules[name]
        print(
            f"{name}: n={p['n']} d={p['delta']} trail {p['n_trail']} d={p['trail_delta']} "
            f"sl {p['n_sl']} d={p['sl_delta']} marks={p['marks']}",
            flush=True,
        )
        for w in p["worst_trails"][:5]:
            print(
                f"  {w['entry_bj']} {w['sym']} act={w['act']} cf={w['cf']} d={w['delta']}",
                flush=True,
            )

    OUT.write_text(
        json.dumps({"rows": len(rows), "miss": miss, "rules": rules}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
