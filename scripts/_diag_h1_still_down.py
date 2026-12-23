# -*- coding: utf-8 -*-
"""Hour-0 body vs hour-1 still falling. Sleeve06 ake longs. Local 1H only."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
HOUR = 3_600_000


def _load_1h(inst: str) -> dict[int, tuple[float, float, float, float]]:
    raw = load_stored_candles(inst, "1H") or []
    out: dict[int, tuple[float, float, float, float]] = {}
    for r in raw:
        try:
            t = int(float(r[0]))
            out[t] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
        except Exception:
            continue
    return out


def main() -> None:
    trades: list[dict] = []
    for f in sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_ake_*.json")):
        trades.extend(json.loads(f.read_text(encoding="utf-8")))
    longs = [t for t in trades if str(t.get("side") or "").lower() == "long"]
    by_inst: dict[str, list] = defaultdict(list)
    for t in longs:
        by_inst[str(t["inst"])].append(t)

    rows = []
    miss = 0
    early = 0
    for inst, legs in by_inst.items():
        bars = _load_1h(inst)
        if not bars:
            miss += len(legs)
            continue
        for t in legs:
            t0 = int(t["entry_ts"])
            # snap to hour open
            t0h = t0 - (t0 % HOUR)
            h0 = bars.get(t0h)
            h1 = bars.get(t0h + HOUR)
            if not h0 or not h1:
                miss += 1
                continue
            exit_ts = int(t["exit_ts"])
            # decision is the close of the next hour
            decide = t0h + 2 * HOUR
            if exit_ts < decide:
                early += 1
                continue
            o0, _, _, c0 = h0
            o1, _, _, c1 = h1
            entry = float(t["entry_px"])
            body0 = (c0 / o0 - 1.0) if o0 else 0.0
            body1 = (c1 / o1 - 1.0) if o1 else 0.0
            still = c1 < c0
            rows.append(
                {
                    "sym": inst.split("-")[0],
                    "entry_bj": t.get("entry_bj"),
                    "reason": str(t.get("reason") or ""),
                    "pnl": float(t["pnl"]),
                    "margin": float(t.get("margin") or 0),
                    "body0": body0,
                    "body1": body1,
                    "c0": (c0 / entry - 1.0) if entry else 0.0,
                    "c1": (c1 / entry - 1.0) if entry else 0.0,
                    "still": still,
                }
            )

    def report(name: str, pred) -> None:
        hit = [r for r in rows if pred(r)]
        trail = [r for r in hit if r["reason"] == "trail"]
        sl = [r for r in hit if r["reason"] == "sl"]

        def delta(r):
            cf = r["margin"] * r["c1"] if r["margin"] else r["pnl"]
            return cf - r["pnl"], cf

        d_all = sum(delta(r)[0] for r in hit)
        d_tr = sum(delta(r)[0] for r in trail)
        d_sl = sum(delta(r)[0] for r in sl)
        print(
            f"{name}: n={len(hit)} Δ={d_all:+.1f} "
            f"trail n={len(trail)} Δ={d_tr:+.1f} sl n={len(sl)} Δ={d_sl:+.1f}"
        )
        show = sorted(hit, key=lambda r: delta(r)[0])
        for r in show[:8]:
            d, cf = delta(r)
            print(
                f"  {r['entry_bj']} {r['sym']:10} {r['reason']:12} "
                f"act={r['pnl']:+.1f} cf={cf:+.1f} Δ={d:+.1f} "
                f"body0={r['body0']*100:+.2f} body1={r['body1']*100:+.2f} "
                f"c0={r['c0']*100:+.2f} c1={r['c1']*100:+.2f}"
            )
        if len(show) > 8:
            print(f"  ... {len(show)-8} more")

    print(f"held_through_h1={len(rows)} early_exit={early} miss={miss}")
    names = {"VIRTUAL", "RAVE", "BERA"}
    print("--- the three ---")
    for r in rows:
        if r["sym"] in names and (
            str(r["entry_bj"]).startswith("2025-01-07")
            or str(r["entry_bj"]).startswith("2025-12-25")
            or str(r["entry_bj"]).startswith("2026-02-12")
        ):
            print(
                f"  {r['entry_bj']} {r['sym']} {r['reason']} pnl={r['pnl']:+.1f} "
                f"body0={r['body0']*100:+.2f} body1={r['body1']*100:+.2f} "
                f"still_down={r['still']} c0={r['c0']*100:+.2f} c1={r['c1']*100:+.2f}"
            )
    print("--- rules: exit at hour-1 close if matched ---")
    report("H1 still down (no body filter)", lambda r: r["still"])
    report("body0<=-4% AND H1 still down", lambda r: r["body0"] <= -0.04 and r["still"])
    report("body0<=-4.5% AND H1 still down", lambda r: r["body0"] <= -0.045 and r["still"])
    report("body0 -6..-4 AND H1 still down", lambda r: -0.06 <= r["body0"] <= -0.04 and r["still"])
    report("body0<=-4% AND H1 up (keep)", lambda r: r["body0"] <= -0.04 and not r["still"])


if __name__ == "__main__":
    main()
