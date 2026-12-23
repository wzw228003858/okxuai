# -*- coding: utf-8 -*-
"""Same-tape false kills for park2 minus green / giveback / MAE.

Kept: first-30m high in [1%, 3%), still that high at 2h, ETH 1m close ≥ +1%.
No book change.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from okxuai.history import load_stored_candles

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_park2_drop3_fp.json"
HOUR = 3_600_000
BJ = timezone(timedelta(hours=8))

FILES = {"jan25": FLOW / "F_trades_A_bj01_vh_jan25_diag_jan25.json"}
for p in sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_ake_*.json")):
    lab = p.stem.split("_")[-1]
    if lab != "jan25":
        FILES[lab] = p


def _bars_ohlc(rows):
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


def _close_at(bars, minute_open: int) -> float | None:
    for back in range(0, 3):
        g = bars.get(int(minute_open) - back * 60_000)
        if g and g[3] > 0:
            return g[3]
    return None


def _fire(bars, eth, entry: float, t0: int, t1: int) -> dict | None:
    deadline = t0 + 2 * HOUR
    if t1 <= deadline:
        return None
    t0m = (t0 // 60_000) * 60_000
    early_end = t0m + 30 * 60_000
    decide = deadline - 60_000
    peak = 0.0
    peak_ts = t0m
    last_c = None
    mae = 0.0
    tt = t0m
    while tt < deadline:
        got = bars.get(tt)
        if got and got[3] > 0 and tt + 59_999 >= t0:
            _o, h, l, c = got
            fav = h / entry - 1.0
            if fav > peak:
                peak = fav
                peak_ts = tt
            mae = max(mae, (entry - l) / entry)
            last_c = c
        tt += 60_000
    if last_c is None or peak < 0.01 - 1e-15 or peak >= 0.03 - 1e-15:
        return None
    if peak_ts > early_end:
        return None
    eth0 = _close_at(eth, t0m)
    eth1 = _close_at(eth, decide)
    if eth0 is None or eth1 is None or eth1 / eth0 - 1.0 < 0.01 - 1e-15:
        return None
    rc = last_c / entry - 1.0
    return {
        "fire_ts": decide,
        "peak": round(peak, 5),
        "peak_min": round((peak_ts - t0) / 60_000, 1),
        "rc": round(rc, 5),
        "gb": round(peak - rc, 5),
        "mae": round(mae, 5),
        "eth2": round(eth1 / eth0 - 1.0, 5),
    }


def main() -> None:
    by_inst: dict[str, list[dict]] = defaultdict(list)
    n_long = 0
    for lab, path in FILES.items():
        for t in json.loads(path.read_text(encoding="utf-8")):
            if str(t.get("side") or "") != "long":
                continue
            n_long += 1
            row = dict(t)
            row["lab"] = lab
            by_inst[str(t["inst"])].append(row)
    eth = _bars_ohlc(load_stored_candles("ETH-USDT-SWAP", "1m"))
    hits = []
    missing = 0
    for inst, group in by_inst.items():
        bars = _bars_ohlc(load_stored_candles(inst, "1m"))
        if not bars:
            missing += len(group)
            continue
        for t in group:
            entry = float(t.get("entry_px") or 0)
            if entry <= 0:
                missing += 1
                continue
            fired = _fire(bars, eth, entry, int(t["entry_ts"]), int(t["exit_ts"]))
            if not fired:
                continue
            fire_bj = datetime.fromtimestamp(fired["fire_ts"] / 1000, BJ).strftime(
                "%Y-%m-%d %H:%M"
            )
            hits.append(
                {
                    "lab": t["lab"],
                    "inst": inst.split("-")[0],
                    "day": t.get("day"),
                    "entry": t.get("entry_bj"),
                    "fire_bj": fire_bj,
                    "actual_exit": t.get("exit_bj"),
                    "actual_reason": t.get("reason"),
                    "actual_pnl": t.get("pnl"),
                    **fired,
                }
            )
    winners = [h for h in hits if float(h["actual_pnl"] or 0) > 0]
    trails = [h for h in hits if str(h["actual_reason"]) == "trail"]
    losers = [h for h in hits if float(h["actual_pnl"] or 0) <= 0]
    summary = {
        "rule": (
            "long @ hold 2h: first-30m high in [1%,3%), still that high, "
            "ETH 1m close ≥ +1%. Dropped: still green / giveback≤1% / MAE≤1%."
        ),
        "months": sorted(FILES),
        "n_long": n_long,
        "missing_bars": missing,
        "n_hit": len(hits),
        "n_actual_winner": len(winners),
        "winner_pnl": round(sum(float(h["actual_pnl"]) for h in winners), 1),
        "n_actual_trail": len(trails),
        "trail_pnl": round(sum(float(h["actual_pnl"]) for h in trails), 1),
        "n_actual_loser": len(losers),
        "loser_pnl": round(sum(float(h["actual_pnl"]) for h in losers), 1),
        "winners": sorted(winners, key=lambda h: -float(h["actual_pnl"]))[:30],
        "losers": sorted(losers, key=lambda h: float(h["actual_pnl"]))[:30],
        "hits": sorted(hits, key=lambda h: float(h["actual_pnl"])),
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"long={n_long} hit={len(hits)} winner={len(winners)} pnl={summary['winner_pnl']} "
        f"trail={len(trails)} trail_pnl={summary['trail_pnl']} "
        f"loser={len(losers)} loser_pnl={summary['loser_pnl']} months={len(FILES)}",
        flush=True,
    )
    for h in summary["winners"][:8]:
        print(
            f"  W {h['inst']} {h['entry']} {h['actual_reason']} "
            f"{float(h['actual_pnl']):+.1f} rc={h['rc']} gb={h['gb']} mae={h['mae']}",
            flush=True,
        )
    for h in summary["losers"][:5]:
        print(
            f"  L {h['inst']} {h['entry']} {h['actual_reason']} "
            f"{float(h['actual_pnl']):+.1f}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
