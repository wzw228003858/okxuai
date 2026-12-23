# -*- coding: utf-8 -*-
"""Post-hoc vault/banking policies on continuous sm08L daily equity path.

Approximate: daily pnl fractions from the continuous run are replayed; does NOT
re-simulate fills. Useful for ranking capital rules on this realized path.
"""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
DAILY = FLOW / "F_probe_bj01_sm08L_cont_oct25_sep26_daily.csv"
SEED = 500.0


@dataclass
class PathStat:
    name: str
    end_trade: float
    end_vault: float
    end_total: float
    max_dd_trade: float
    max_dd_total: float
    min_trade: float
    min_total: float
    n_bank: int
    n_refill: int
    vault_peak: float


def load_days() -> list[tuple[str, float, float]]:
    """Return (day, eq_end, day_ret_frac) using realized equity path."""
    rows: list[dict] = []
    with DAILY.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out: list[tuple[str, float, float]] = []
    prev = SEED
    for r in rows:
        eq = float(r["已实现权益"])
        # Prefer path-implied return (handles mtm/realized quirks)
        ret = eq / prev - 1.0 if prev > 0 else 0.0
        out.append((str(r["日期"]), eq, ret))
        prev = eq
    return out


def _dd(peak: float, x: float) -> float:
    if peak <= 0:
        return 0.0
    return max(0.0, 1.0 - x / peak)


def run_policy(name: str, days: list[tuple[str, float, float]], step) -> PathStat:
    trade = SEED
    vault = 0.0
    peak_t = trade
    peak_tot = trade
    max_dd_t = 0.0
    max_dd_tot = 0.0
    min_t = trade
    min_tot = trade
    n_bank = 0
    n_refill = 0
    vault_peak = 0.0
    for day, _eq, ret in days:
        # Apply market return to trading sleeve only
        before = trade
        trade = max(0.0, trade * (1.0 + ret))
        pnl = trade - before
        trade, vault, b, r = step(trade, vault, pnl, before, ret, day)
        n_bank += b
        n_refill += r
        vault_peak = max(vault_peak, vault)
        tot = trade + vault
        peak_t = max(peak_t, trade)
        peak_tot = max(peak_tot, tot)
        max_dd_t = max(max_dd_t, _dd(peak_t, trade))
        max_dd_tot = max(max_dd_tot, _dd(peak_tot, tot))
        min_t = min(min_t, trade)
        min_tot = min(min_tot, tot)
    return PathStat(
        name=name,
        end_trade=round(trade, 1),
        end_vault=round(vault, 1),
        end_total=round(trade + vault, 1),
        max_dd_trade=round(100 * max_dd_t, 2),
        max_dd_total=round(100 * max_dd_tot, 2),
        min_trade=round(min_t, 1),
        min_total=round(min_tot, 1),
        n_bank=n_bank,
        n_refill=n_refill,
        vault_peak=round(vault_peak, 1),
    )


def main() -> None:
    days = load_days()
    # Sanity: full compound should match file end
    full_end = days[-1][1]

    def full(trade, vault, pnl, before, ret, day):
        return trade, vault, 0, 0

    def bank_half_win_refill_loss(trade, vault, pnl, before, ret, day):
        """User idea: bank 50% of daily profit; on loss day, refill from vault."""
        b = r = 0
        if pnl > 0:
            move = 0.5 * pnl
            trade -= move
            vault += move
            b = 1
        elif pnl < 0 and vault > 0:
            need = -pnl
            move = min(vault, need)
            vault -= move
            trade += move
            r = 1
        return trade, vault, b, r

    def bank_half_win_no_refill(trade, vault, pnl, before, ret, day):
        b = 0
        if pnl > 0:
            move = 0.5 * pnl
            trade -= move
            vault += move
            b = 1
        return trade, vault, b, 0

    def bank_half_win_refill_to_seed(trade, vault, pnl, before, ret, day):
        """Bank 50% wins; refill only up toward SEED (floor), not full loss."""
        b = r = 0
        if pnl > 0:
            move = 0.5 * pnl
            trade -= move
            vault += move
            b = 1
        if trade < SEED and vault > 0:
            move = min(vault, SEED - trade)
            vault -= move
            trade += move
            r = 1
        return trade, vault, b, r

    def cap_trade(cap: float):
        def step(trade, vault, pnl, before, ret, day):
            b = r = 0
            if trade > cap:
                move = trade - cap
                trade -= move
                vault += move
                b = 1
            elif trade < cap and vault > 0:
                # optional soft refill toward cap after losses (not above cap)
                move = min(vault, cap - trade)
                # only refill if below cap after a down day
                if ret < 0:
                    vault -= move
                    trade += move
                    r = 1
            return trade, vault, b, r

        return step

    def bank_frac_above_hwm(frac: float):
        """Bank `frac` of profit only when trade equity makes new high vs HWM vault rule.

        Simpler: after up day, if trade > hwm, bank frac of (trade-hwm); hwm tracks
        post-bank trade peak. Refill losses from vault dollar-for-dollar.
        """
        state = {"hwm": SEED}

        def step(trade, vault, pnl, before, ret, day):
            b = r = 0
            if trade > state["hwm"] and pnl > 0:
                excess = trade - state["hwm"]
                move = frac * excess
                trade -= move
                vault += move
                b = 1
            state["hwm"] = max(state["hwm"], trade)
            if pnl < 0 and vault > 0:
                move = min(vault, -pnl)
                vault -= move
                trade += move
                r = 1
                state["hwm"] = max(state["hwm"], trade)
            return trade, vault, b, r

        return step

    def vol_target(target_daily_abs: float = 0.02, bank_rest: bool = True):
        """Scale: keep trade sleeve such that |ret|*trade ≈ target fraction of total.

        Implemented as: after each day, set trade = min(trade, total * k) where
        k chosen so typical |ret|~historical — too vague.

        Practical proxy used here: cap trading sleeve at multiple of SEED that
        grows only with vault-smoothed wealth: trade_target = SEED + 0.5*(total-SEED)
        i.e. only half of lifetime gains stay in risk sleeve (rest vault),
        refill toward that target on down days.
        """

        def step(trade, vault, pnl, before, ret, day):
            tot = trade + vault
            target = SEED + 0.5 * max(0.0, tot - SEED)
            b = r = 0
            if trade > target:
                move = trade - target
                trade -= move
                vault += move
                b = 1
            elif trade < target and vault > 0:
                move = min(vault, target - trade)
                vault -= move
                trade += move
                r = 1
            return trade, vault, b, r

        return step

    def ratchet_floor(lock_frac: float = 0.5):
        """After each up day, raise irreversible floor = lock_frac * peak_total;
        vault holds (total - floor working?). 

        Working capital = total - locked. Locked never returns to trading
        (stricter than user). On down day, trading takes the hit within working.
        """
        state = {"locked": 0.0, "peak_tot": SEED}

        def step(trade, vault, pnl, before, ret, day):
            # vault here = locked profits (never refill)
            tot = trade + vault
            state["peak_tot"] = max(state["peak_tot"], tot)
            want_locked = lock_frac * max(0.0, state["peak_tot"] - SEED)
            # move from trade into vault to reach want_locked
            b = r = 0
            if vault < want_locked and trade > SEED * 0.5:
                move = min(trade - SEED * 0.5, want_locked - vault)
                if move > 0:
                    trade -= move
                    vault += move
                    b = 1
            return trade, vault, b, 0

        return step

    policies = [
        ("0_full_compound", full),
        ("1_user_bank50_refill_loss", bank_half_win_refill_loss),
        ("2_bank50_no_refill", bank_half_win_no_refill),
        ("3_bank50_refill_to_seed", bank_half_win_refill_to_seed),
        ("4_cap_trade_2000_refill", cap_trade(2000.0)),
        ("5_cap_trade_5000_refill", cap_trade(5000.0)),
        ("6_cap_trade_10000_refill", cap_trade(10000.0)),
        ("7_hwm_bank50_refill", bank_frac_above_hwm(0.5)),
        ("8_half_gains_in_risk_sleeve", vol_target()),
        ("9_ratchet_lock50_no_refill", ratchet_floor(0.5)),
    ]

    stats = [run_policy(n, days, s) for n, s in policies]
    # Score: prefer high end_total, low max_dd_total; secondary low max_dd_trade
    def score(s: PathStat) -> tuple:
        # Calmar-like on total; penalize trade wipe risk
        calmar = (s.end_total / SEED - 1.0) / (s.max_dd_total / 100.0 + 1e-6)
        return (calmar, s.end_total, -s.max_dd_total, -s.max_dd_trade)

    ranked = sorted(stats, key=score, reverse=True)

    print(f"path_days={len(days)} file_end_eq={full_end:.1f} (full compound target)")
    print()
    print(
        f"{'policy':<32} {'total':>9} {'trade':>9} {'vault':>9} "
        f"{'ddTot%':>7} {'ddTr%':>7} {'minTot':>8} {'bank':>5} {'refill':>6} {'score':>8}"
    )
    for s in ranked:
        sc = score(s)[0]
        print(
            f"{s.name:<32} {s.end_total:9.1f} {s.end_trade:9.1f} {s.end_vault:9.1f} "
            f"{s.max_dd_total:7.2f} {s.max_dd_trade:7.2f} {s.min_total:8.1f} "
            f"{s.n_bank:5d} {s.n_refill:6d} {sc:8.2f}"
        )

    best = ranked[0]
    print()
    print("BEST_BY_CALMAR_TOTAL:", best.name)
    print(
        f"  total={best.end_total} dd_total={best.max_dd_total}% "
        f"trade={best.end_trade} vault={best.end_vault}"
    )

    # Explain gap vs user idea
    by = {s.name: s for s in stats}
    u = by["1_user_bank50_refill_loss"]
    f0 = by["0_full_compound"]
    print()
    print("vs full compound:")
    print(
        f"  user50+refill: total {u.end_total} (Δ{u.end_total-f0.end_total:+.1f}) "
        f"ddTot {u.max_dd_total}% vs {f0.max_dd_total}%"
    )


if __name__ == "__main__":
    main()
