# -*- coding: utf-8 -*-
"""At hold=4h: early peak in [1%, 3%) still unbroken. Same tape, count false kills."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from okxuai.history import load_stored_candles

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_crv_4h_fp.json"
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


def _close(bars, minute):
    for back in range(0, 3):
        g = bars.get(int(minute) - back * 60_000)
        if g and g[3] > 0:
            return g[3]
    return None


def _scan(bars, eth, entry, t0, t1):
    if t1 <= t0 + 4 * HOUR:
        return None
    t0m = (t0 // 60_000) * 60_000
    end = t0m + 4 * HOUR
    peak = mae = 0.0
    peak_ts = t0m
    last_c = None
    tt = t0m
    while tt < end:
        g = bars.get(tt)
        if g and g[3] > 0 and tt + 59_999 >= t0:
            _o, h, l, c = g
            fav = h / entry - 1.0
            if fav > peak:
                peak, peak_ts = fav, tt
            mae = max(mae, (entry - l) / entry)
            last_c = c
        tt += 60_000
    if last_c is None:
        return None
    rc = last_c / entry - 1.0
    eth0 = _close(eth, t0m)
    eth1 = _close(eth, end - 60_000)
    eth4 = (eth1 / eth0 - 1.0) if eth0 and eth1 else None
    shape = (
        0.01 - 1e-15 <= peak < 0.03 - 1e-15
        and 0 <= peak_ts - t0m <= 30 * 60_000
    )
    return {
        "shape": shape,
        "peak": round(peak, 5),
        "pmin": round((peak_ts - t0) / 60_000, 1),
        "rc": round(rc, 5),
        "gb": round(peak - rc, 5),
        "mae": round(mae, 5),
        "eth4": None if eth4 is None else round(eth4, 5),
    }


def main() -> None:
    by_inst = defaultdict(list)
    n_long = 0
    for lab, path in FILES.items():
        for t in json.loads(path.read_text(encoding="utf-8")):
            if str(t.get("side") or "") != "long":
                continue
            n_long += 1
            row = dict(t)
            row["lab"] = lab
            by_inst[str(t["inst"])].append(row)
    eth = _bars(load_stored_candles("ETH-USDT-SWAP", "1m"))
    hits = []
    open4 = 0
    for inst, group in by_inst.items():
        bars = _bars(load_stored_candles(inst, "1m"))
        for t in group:
            entry = float(t.get("entry_px") or 0)
            if entry <= 0 or not bars:
                continue
            got = _scan(bars, eth, entry, int(t["entry_ts"]), int(t["exit_ts"]))
            if got is None:
                continue
            open4 += 1
            if not got["shape"]:
                continue
            hits.append(
                {
                    "inst": inst.split("-")[0],
                    "entry": t.get("entry_bj"),
                    "reason": t.get("reason"),
                    "pnl": round(float(t.get("pnl") or 0), 1),
                    **{k: v for k, v in got.items() if k != "shape"},
                }
            )
    winners = [h for h in hits if h["pnl"] > 0]
    losers = [h for h in hits if h["pnl"] <= 0]
    summary = {
        "rule": "at 4h the max high is still the first-30m high, and that high is in [1%, 3%)",
        "n_long": n_long,
        "n_open_4h": open4,
        "n_hit": len(hits),
        "n_winner": len(winners),
        "winner_pnl": round(sum(h["pnl"] for h in winners), 1),
        "n_loser": len(losers),
        "loser_pnl": round(sum(h["pnl"] for h in losers), 1),
        "hits": sorted(hits, key=lambda h: h["pnl"]),
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"long={n_long} open4h={open4} hit={len(hits)} "
        f"W={len(winners)} {summary['winner_pnl']} "
        f"L={len(losers)} {summary['loser_pnl']}",
        flush=True,
    )
    for h in sorted(hits, key=lambda x: -x["pnl"]):
        mark = "W" if h["pnl"] > 0 else "L"
        print(
            f"  {mark} {h['inst']:6} {h['entry']} {h['reason']:16} {h['pnl']:+8.1f} "
            f"rc={h['rc']:+.3f} pk={h['peak']:.3f} gb={h['gb']:.3f} "
            f"mae={h['mae']:.3f} eth={h['eth4']}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
