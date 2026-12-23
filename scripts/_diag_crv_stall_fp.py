# -*- coding: utf-8 -*-
"""Same-tape check: CRV stall rule vs later outcome. Does not change the book."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from okxuai.history import load_stored_candles

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_crv_stall_fp.json"
HOUR = 3_600_000

# jan25 uses the vh baseline tape. Other months use the sleeve tape (vh rarely fires).
FILES = {
    "jan25": FLOW / "F_trades_A_bj01_vh_jan25_diag_jan25.json",
}
for p in sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_ake_*.json")):
    lab = p.stem.split("_")[-1]
    if lab == "jan25":
        continue
    FILES[lab] = p


def _fire(bars: list[tuple[int, float, float]], entry: float, exit_ts: int) -> dict | None:
    peak = 0.0
    peak_ts = bars[0][0] if bars else 0
    for t, h, c in bars:
        if t >= exit_ts:
            break
        fav = h / entry - 1.0
        if fav > peak:
            peak = fav
            peak_ts = t
        if peak < 0.01 or peak >= 0.03 - 1e-15:
            continue
        if t - peak_ts < 3 * HOUR:
            continue
        if c >= entry:
            continue
        return {
            "fire_ts": t,
            "peak": round(peak, 5),
            "stale_h": round((t - peak_ts) / HOUR, 2),
            "rc": round(c / entry - 1.0, 5),
        }
    return None


def main() -> None:
    by_inst: dict[str, list[dict]] = defaultdict(list)
    n_long = 0
    for lab, path in FILES.items():
        trades = json.loads(path.read_text(encoding="utf-8"))
        for t in trades:
            if str(t.get("side") or "") != "long":
                continue
            n_long += 1
            t = dict(t)
            t["lab"] = lab
            by_inst[str(t["inst"])].append(t)
    hits = []
    missing = 0
    for inst, group in by_inst.items():
        rows = load_stored_candles(inst, "1m")
        by = {}
        for r in rows:
            try:
                by[int(float(r[0]))] = (float(r[2]), float(r[4]))
            except Exception:
                continue
        for t in group:
            entry = float(t.get("entry_px") or 0)
            t0 = int(t["entry_ts"])
            t1 = int(t["exit_ts"])
            if entry <= 0:
                missing += 1
                continue
            bars = []
            tt = (t0 // 60_000) * 60_000
            while tt < t1:
                got = by.get(tt)
                if got and got[1] > 0:
                    bars.append((tt, got[0], got[1]))
                tt += 60_000
            if not bars:
                missing += 1
                continue
            fired = _fire(bars, entry, t1)
            if not fired:
                continue
            hits.append(
                {
                    "lab": t["lab"],
                    "inst": inst.split("-")[0],
                    "day": t.get("day"),
                    "entry": t.get("entry_bj"),
                    "actual_exit": t.get("exit_bj"),
                    "actual_reason": t.get("reason"),
                    "actual_pnl": t.get("pnl"),
                    "hold_h": t.get("hold_h"),
                    **fired,
                }
            )
    winners = [h for h in hits if float(h["actual_pnl"] or 0) > 0]
    trails = [h for h in hits if str(h["actual_reason"]) == "trail"]
    losers = [h for h in hits if float(h["actual_pnl"] or 0) <= 0]
    summary = {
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
        f"long={n_long} hit={len(hits)} winner={len(winners)} "
        f"trail={len(trails)} trail_pnl={summary['trail_pnl']} "
        f"loser={len(losers)} loser_pnl={summary['loser_pnl']} missing={missing}",
        flush=True,
    )
    for h in winners:
        print(
            f"  WIN {h['lab']} {h['inst']} {h['entry']} fire_rc={h['rc']} "
            f"actual={h['actual_reason']} pnl={h['actual_pnl']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
