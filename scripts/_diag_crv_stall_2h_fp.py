# -*- coding: utf-8 -*-
"""False-kill check for the 2h CRV shape. Same tapes as the 3h scan. No book change."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from okxuai.history import load_stored_candles

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_crv_stall_2h_fp.json"
HOUR = 3_600_000
BJ = timezone(timedelta(hours=8))

FILES = {"jan25": FLOW / "F_trades_A_bj01_vh_jan25_diag_jan25.json"}
for p in sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_ake_*.json")):
    lab = p.stem.split("_")[-1]
    if lab == "jan25":
        continue
    FILES[lab] = p


def _fire(bars: dict[int, tuple[float, float]], entry: float, t0: int, t1: int) -> dict | None:
    """At hold=2h: early 30m high still the peak, and that peak is in [1%, 3%)."""
    deadline = t0 + 2 * HOUR
    if t1 <= deadline:
        return None
    early_end = t0 + 30 * 60_000
    peak = 0.0
    peak_ts = t0
    tt = (t0 // 60_000) * 60_000
    last_c = None
    while tt < deadline:
        got = bars.get(tt)
        if got and got[1] > 0:
            h, c = got
            fav = h / entry - 1.0
            if fav > peak:
                peak = fav
                peak_ts = tt
            last_c = c
        tt += 60_000
    if last_c is None or peak < 0.01 or peak >= 0.03 - 1e-15:
        return None
    if peak_ts > early_end:
        return None
    return {
        "fire_ts": deadline - 60_000,
        "peak": round(peak, 5),
        "peak_min": round((peak_ts - t0) / 60_000, 1),
        "rc": round(last_c / entry - 1.0, 5),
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
    hits = []
    missing = 0
    for inst, group in by_inst.items():
        bars: dict[int, tuple[float, float]] = {}
        for r in load_stored_candles(inst, "1m"):
            try:
                bars[int(float(r[0]))] = (float(r[2]), float(r[4]))
            except Exception:
                continue
        for t in group:
            entry = float(t.get("entry_px") or 0)
            if entry <= 0 or not bars:
                missing += 1
                continue
            fired = _fire(bars, entry, int(t["entry_ts"]), int(t["exit_ts"]))
            if not fired:
                continue
            fire_bj = datetime.fromtimestamp(fired["fire_ts"] / 1000, BJ).strftime("%Y-%m-%d %H:%M")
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
        "rule": "long, at hold 2h the max high is still the one printed in the first 30m, and that high is in [1%, 3%)",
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
        "winners": sorted(winners, key=lambda h: -float(h["actual_pnl"])),
        "hits": sorted(hits, key=lambda h: float(h["actual_pnl"])),
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"long={n_long} hit={len(hits)} winner={len(winners)} pnl={summary['winner_pnl']} "
        f"trail={len(trails)} loser={len(losers)} loser_pnl={summary['loser_pnl']}",
        flush=True,
    )
    for h in sorted(winners, key=lambda h: -float(h["actual_pnl"]))[:12]:
        print(
            f"  WIN {h['inst']} {h['entry']} peak={h['peak']} rc={h['rc']} "
            f"actual={h['actual_reason']} pnl={h['actual_pnl']}",
            flush=True,
        )
    crv = [h for h in hits if h["inst"] == "CRV" and str(h["entry"]).startswith("2025-01-20")]
    print("CRV", crv, flush=True)


if __name__ == "__main__":
    main()
