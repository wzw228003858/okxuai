# -*- coding: utf-8 -*-
"""Post-hoc: sleeve bank vs refill-to-peak-trade after losses.

Uses full-compound continuous daily path returns (same market path).
"""
from __future__ import annotations

import csv
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
DAILY = FLOW / "F_probe_bj01_sm08L_cont_oct25_sep26_daily.csv"
SEED = 500.0
FRAC = 0.6


def load_rets() -> list[tuple[str, float]]:
    rows = list(csv.DictReader(DAILY.open(encoding="utf-8-sig", newline="")))
    out = []
    prev = SEED
    for r in rows:
        eq = float(r["已实现权益"])
        day = str(r["日期"])
        ret = eq / prev - 1.0 if prev > 0 else 0.0
        out.append((day, ret))
        prev = eq
    return out


def sim(mode: str, rets: list[tuple[str, float]]) -> dict:
    """mode: target | peak_trade | peak_total_frac | no_refill"""
    trade, vault = SEED, 0.0
    peak_trade = SEED
    peak_tot = SEED
    max_dd = 0.0
    n_refill = 0
    refill_sum = 0.0

    for _day, ret in rets:
        # PnL hits trading sleeve only
        trade = max(0.0, trade * (1.0 + ret))
        tot = trade + vault

        # Bank excess above target (same for all modes that use sleeve)
        target = SEED + FRAC * max(0.0, tot - SEED)
        if trade > target + 1e-9:
            mv = trade - target
            trade -= mv
            vault += mv

        tot = trade + vault
        peak_trade = max(peak_trade, trade)
        peak_tot = max(peak_tot, tot)

        # Refill after down day (ret<0) or whenever below refill level
        want = None
        if mode == "target":
            want = SEED + FRAC * max(0.0, (trade + vault) - SEED)
        elif mode == "peak_trade":
            want = peak_trade
        elif mode == "peak_total_frac":
            # refill trade up to f-share of historical peak total
            want = SEED + FRAC * max(0.0, peak_tot - SEED)
        elif mode == "no_refill":
            want = None

        if want is not None and trade + 1e-9 < want and vault > 0:
            mv = min(vault, want - trade)
            if mv > 0:
                vault -= mv
                trade += mv
                n_refill += 1
                refill_sum += mv

        tot = trade + vault
        peak_tot = max(peak_tot, tot)
        peak_trade = max(peak_trade, trade)
        if peak_tot > 0:
            max_dd = max(max_dd, 1.0 - tot / peak_tot)

    return {
        "mode": mode,
        "total": round(trade + vault, 1),
        "trade": round(trade, 1),
        "vault": round(vault, 1),
        "dd_pct": round(100 * max_dd, 2),
        "n_refill": n_refill,
        "refill_sum": round(refill_sum, 1),
        "calmar": round(
            (trade + vault) / SEED - 1.0 / (max_dd + 1e-9), 2
        )
        if False
        else round(((trade + vault) / SEED - 1.0) / (max_dd + 1e-9), 2),
    }


def main() -> None:
    rets = load_rets()
    print("path=full_compound_cont daily rets; bank to target; refill modes differ")
    print(
        f"{'mode':<18} {'total':>9} {'trade':>9} {'vault':>9} "
        f"{'dd%':>7} {'refills':>7} {'refill$':>10} {'calmar':>8}"
    )
    for mode in ("target", "peak_trade", "peak_total_frac", "no_refill"):
        s = sim(mode, rets)
        print(
            f"{s['mode']:<18} {s['total']:9.1f} {s['trade']:9.1f} {s['vault']:9.1f} "
            f"{s['dd_pct']:7.2f} {s['n_refill']:7d} {s['refill_sum']:10.1f} {s['calmar']:8.2f}"
        )
    print()
    print("peak_trade = after loss, vault tops trade up to historical peak trade sleeve")
    print("target     = current live/BT rule (seed+f*(total-seed))")
    print("NOTE: post-hoc on fixed return path; true re-sim would change fills.")


if __name__ == "__main__":
    main()
