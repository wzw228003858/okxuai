# -*- coding: utf-8 -*-
"""Replace fitted 15m band with: first 15m close < entry.

Other gates unchanged:
  pre60 or pre90 >= 5%, under that window high <= 0.5%,
  not armed by 90m (peak < 3%), best wick after 15m <= +0.5%,
  hour-0 body < 0 and hour-1 close < hour-0 close.
Exit at hour-1 close if the leg is still open. cf = margin * that close vs entry.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "F_diag_virtual_c15_below.json"
FLOW = ROOT / "runs" / "bt_flows"
HOUR = 3_600_000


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

    hits = []
    miss = 0
    marks = []
    for n, (inst, legs) in enumerate(sorted(by_inst.items()), 1):
        ts15, ohlc15, _ = _load(inst, "15m")
        _ts1, _o1, by1 = _load(inst, "1m")
        _tsh, _oh, byh = _load(inst, "1H")
        if not ts15 or not by1 or not byh:
            miss += len(legs)
            continue
        if n % 40 == 0:
            print(f"  {n}/{len(by_inst)} hits={len(hits)}", flush=True)
        sym = inst.split("-")[0]
        for t in legs:
            entry = float(t["entry_px"])
            t0 = int(t["entry_ts"])
            if entry <= 0:
                continue
            i = _idx(ts15, t0)
            if i >= len(ts15):
                miss += 1
                continue
            if ts15[i] + 900_000 <= t0:
                i += 1
                if i >= len(ts15):
                    miss += 1
                    continue
            c15 = (ohlc15[i][3] - entry) / entry
            pre = {}
            near = {}
            for mins in (60, 90):
                t_pre = t0 - mins * 60_000
                o = _open_at(by1, t_pre)
                if o is None or o <= 0:
                    pre[mins] = None
                    near[mins] = None
                    continue
                pre[mins] = (entry - o) / o
                hi = entry
                tt = t_pre
                while tt < t0:
                    b = by1.get(tt)
                    if b:
                        hi = max(hi, b[1])
                    tt += 60_000
                near[mins] = (hi - entry) / entry
            g_pre = (pre[60] is not None and pre[60] >= 0.05) or (
                pre[90] is not None and pre[90] >= 0.05
            )
            g_near = False
            if pre[60] is not None and pre[60] >= 0.05 and near[60] is not None:
                g_near = g_near or (0 <= near[60] <= 0.005)
            if pre[90] is not None and pre[90] >= 0.05 and near[90] is not None:
                g_near = g_near or (0 <= near[90] <= 0.005)
            g_c15 = c15 < 0
            mfe = 0.0
            armed = None
            best_after = -9.0
            for hold in range(0, 90):
                b = by1.get(t0 + hold * 60_000)
                if not b:
                    continue
                fav = (b[1] - entry) / entry
                mfe = max(mfe, fav)
                if armed is None and mfe >= 0.03:
                    armed = hold
                if hold >= 15:
                    best_after = max(best_after, fav)
            g_noarm = armed is None and mfe < 0.03
            g_wick = best_after > -8 and best_after <= 0.005
            t0h = t0 - (t0 % HOUR)
            h0 = byh.get(t0h)
            h1 = byh.get(t0h + HOUR)
            g_h = False
            ret1 = None
            body0 = None
            if h0 and h1 and h0[0] > 0:
                body0 = h0[3] / h0[0] - 1.0
                g_h = body0 < 0 and h1[3] < h0[3]
                ret1 = h1[3] / entry - 1.0
            row_mark = sym in ("VIRTUAL", "RAVE", "BERA") and str(t.get("entry_bj")) in (
                "2025-01-07 00:00:00",
                "2025-12-25 00:00:00",
                "2026-02-12 00:00:00",
            )
            if row_mark:
                marks.append(
                    {
                        "sym": sym,
                        "entry_bj": t.get("entry_bj"),
                        "c15": round(c15 * 100, 2),
                        "pre": g_pre,
                        "near": g_near,
                        "c15_neg": g_c15,
                        "noarm": g_noarm,
                        "wick": g_wick,
                        "hour": g_h,
                        "body0": None if body0 is None else round(body0 * 100, 2),
                    }
                )
            if not (g_pre and g_near and g_c15 and g_noarm and g_wick and g_h):
                continue
            decide = t0h + 2 * HOUR
            if int(t["exit_ts"]) < decide or ret1 is None:
                continue
            margin = float(t.get("margin") or 0)
            pnl = float(t["pnl"])
            cf = margin * ret1 if margin > 0 else pnl
            hits.append(
                {
                    "sym": sym,
                    "entry_bj": t.get("entry_bj"),
                    "reason": str(t.get("reason") or ""),
                    "pnl": round(pnl, 1),
                    "cf": round(cf, 1),
                    "delta": round(cf - pnl, 1),
                    "c15": round(c15 * 100, 2),
                    "body0": round(body0 * 100, 2),
                }
            )

    trails = [r for r in hits if r["reason"] == "trail"]
    sls = [r for r in hits if r["reason"] == "sl"]
    summary = {
        "rows_miss": miss,
        "n": len(hits),
        "delta": round(sum(r["delta"] for r in hits), 1),
        "n_trail": len(trails),
        "trail_delta": round(sum(r["delta"] for r in trails), 1),
        "n_sl": len(sls),
        "sl_delta": round(sum(r["delta"] for r in sls), 1),
        "marks": marks,
        "hits": sorted(hits, key=lambda r: r["delta"]),
    }
    print(
        f"n={summary['n']} d={summary['delta']} trail {summary['n_trail']} d={summary['trail_delta']} "
        f"sl {summary['n_sl']} d={summary['sl_delta']} miss={miss}",
        flush=True,
    )
    for m in marks:
        print(" mark", m, flush=True)
    for r in summary["hits"]:
        print(
            f"  {r['entry_bj']} {r['sym']} {r['reason']} act={r['pnl']} cf={r['cf']} d={r['delta']} c15={r['c15']} body0={r['body0']}",
            flush=True,
        )
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
