# -*- coding: utf-8 -*-
"""Sweep risk-sleeve fraction / hard caps on continuous daily path."""
from __future__ import annotations

import csv
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
DAILY = FLOW / "F_probe_bj01_sm08L_cont_oct25_sep26_daily.csv"
SEED = 500.0


def load_rets() -> list[float]:
    rows = list(csv.DictReader(DAILY.open(encoding="utf-8-sig", newline="")))
    prev = SEED
    rets = []
    for r in rows:
        eq = float(r["已实现权益"])
        rets.append(eq / prev - 1.0 if prev > 0 else 0.0)
        prev = eq
    return rets


def sim_risk_frac(rets: list[float], frac: float, refill: bool) -> tuple[float, float, float]:
    """Keep trade ≈ SEED + frac*(total-SEED). Excess to vault; optional refill to target."""
    trade, vault = SEED, 0.0
    peak_tot = SEED
    max_dd = 0.0
    for ret in rets:
        trade = max(0.0, trade * (1.0 + ret))
        tot = trade + vault
        target = SEED + frac * max(0.0, tot - SEED)
        if trade > target:
            vault += trade - target
            trade = target
        elif refill and trade < target and vault > 0:
            mv = min(vault, target - trade)
            vault -= mv
            trade += mv
        tot = trade + vault
        peak_tot = max(peak_tot, tot)
        max_dd = max(max_dd, 1.0 - tot / peak_tot if peak_tot else 0.0)
    return trade + vault, trade, max_dd * 100


def sim_cap(rets: list[float], cap: float, refill: bool) -> tuple[float, float, float]:
    trade, vault = SEED, 0.0
    peak_tot = SEED
    max_dd = 0.0
    for ret in rets:
        trade = max(0.0, trade * (1.0 + ret))
        if trade > cap:
            vault += trade - cap
            trade = cap
        elif refill and trade < cap and vault > 0 and ret < 0:
            mv = min(vault, cap - trade)
            vault -= mv
            trade += mv
        tot = trade + vault
        peak_tot = max(peak_tot, tot)
        max_dd = max(max_dd, 1.0 - tot / peak_tot if peak_tot else 0.0)
    return trade + vault, trade, max_dd * 100


def sim_user(rets: list[float], bank: float, refill_mode: str) -> tuple[float, float, float, float]:
    """bank in (0,1]: fraction of positive day pnl to vault.
    refill_mode: none | full_loss | to_target_frac
    """
    trade, vault = SEED, 0.0
    peak_tot = SEED
    max_dd = 0.0
    for ret in rets:
        before = trade
        trade = max(0.0, trade * (1.0 + ret))
        pnl = trade - before
        if pnl > 0 and bank > 0:
            mv = bank * pnl
            trade -= mv
            vault += mv
        if pnl < 0 and vault > 0:
            if refill_mode == "full_loss":
                mv = min(vault, -pnl)
                vault -= mv
                trade += mv
            elif refill_mode == "to_seed":
                if trade < SEED:
                    mv = min(vault, SEED - trade)
                    vault -= mv
                    trade += mv
        tot = trade + vault
        peak_tot = max(peak_tot, tot)
        max_dd = max(max_dd, 1.0 - tot / peak_tot if peak_tot else 0.0)
    return trade + vault, trade, vault, max_dd * 100


def main() -> None:
    rets = load_rets()
    print("=== risk fraction of lifetime gains in trading sleeve (rest vault, refill to target) ===")
    print(f"{'frac':>6} {'total':>10} {'trade':>10} {'dd%':>8} {'calmar':>8}")
    best = None
    for frac in [0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 1.0]:
        tot, tr, dd = sim_risk_frac(rets, frac, refill=True)
        cal = (tot / SEED - 1) / (dd / 100 + 1e-9)
        print(f"{frac:6.2f} {tot:10.1f} {tr:10.1f} {dd:8.2f} {cal:8.2f}")
        best = max(best or (cal, frac, tot, dd), (cal, frac, tot, dd))
    print("best frac", best)

    print()
    print("=== hard cap on trade sleeve (refill toward cap after down day) ===")
    print(f"{'cap':>8} {'total':>10} {'trade':>10} {'dd%':>8} {'calmar':>8}")
    bestc = None
    for cap in [1000, 2000, 3000, 5000, 8000, 10000, 12000, 15000, 20000]:
        tot, tr, dd = sim_cap(rets, float(cap), refill=True)
        cal = (tot / SEED - 1) / (dd / 100 + 1e-9)
        print(f"{cap:8d} {tot:10.1f} {tr:10.1f} {dd:8.2f} {cal:8.2f}")
        bestc = max(bestc or (cal, cap, tot, dd), (cal, cap, tot, dd))
    print("best cap", bestc)

    print()
    print("=== user-style bank% + refill mode ===")
    print(f"{'bank':>6} {'refill':<12} {'total':>10} {'trade':>10} {'vault':>10} {'dd%':>8}")
    for bank in [0.25, 0.5, 0.75]:
        for mode in ("none", "full_loss", "to_seed"):
            tot, tr, v, dd = sim_user(rets, bank, mode)
            print(f"{bank:6.2f} {mode:<12} {tot:10.1f} {tr:10.1f} {v:10.1f} {dd:8.2f}")


if __name__ == "__main__":
    main()
