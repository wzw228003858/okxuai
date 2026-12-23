#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Continuous board membership: enter when on Top3→gate, exit when off board.

No fixed BJ 00/01 window — every 1H bar:
  rank = open(H)/open(H-24h) (live-like, no look-ahead)
  target = raw Top3 losers that pass gates + deny
  hold anything in target; flatten anything no longer in target
  SL10% on path; compound eq*0.95 split across open+new legs
  cool+shadow on entry skips (past5 exit SL-frac)

Compare vs live fixed BJ00/01 ~24h hold.
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_now as bt  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_onboard_offboard.json"
TXT = ROOT / "runs" / "bt_flows" / "live_onboard_offboard.txt"


@dataclass
class Leg:
    inst: str
    entry_ts: int
    o: float
    h: float
    l: float
    margin: float
    rank_ret: float


def _all_hour_stamps(maps: dict[str, dict[int, list[str]]]) -> list[int]:
    stamps: set[int] = set()
    # use BTC if present else union
    ref = maps.get("BTC-USDT-SWAP") or next(iter(maps.values()))
    for ts in ref:
        stamps.add(ts)
    return sorted(stamps)


def _target_picks(
    maps, ts: int, deny: set[str]
) -> list[tuple[str, float, float, float, float]]:
    """Return [(inst, rank_ret, o, h, l), ...] for Top3→gate at open(ts)."""
    board = bt.board_open24(maps, ts)
    rets = board["rets"]
    vols = board["vols"]
    if len(rets) < 8:
        return []
    vals = list(rets.values())
    if max(vals) - min(vals) < bt.GATES["min_disp"]:
        return []
    btc = rets.get("BTC-USDT-SWAP")
    if bt.GATES["skip_btc_up"] and btc is not None and btc > 0.01:
        return []
    out = []
    for inst, rr in sorted(rets.items(), key=lambda x: x[1])[: bt.TOP_N]:
        if inst in deny:
            continue
        ar = abs(rr)
        if ar < bt.GATES["min_abs_ret"] or ar >= bt.GATES["max_abs_ret"]:
            continue
        if vols.get(inst, 0) < bt.GATES["min_vol"]:
            continue
        m = maps.get(inst) or {}
        if ts not in m:
            continue
        o = float(m[ts][1])
        h = float(m[ts][2])
        l = float(m[ts][3])
        if o <= 0:
            continue
        out.append((inst, rr, o, h, l))
    return out


def _realize_leg(
    leg: Leg, exit_o: float, exit_h: float, exit_l: float, exit_c: float, lever: float
) -> tuple[float, bool]:
    """PnL + whether SL."""
    # merge path high/low from entry through exit bar
    h = max(leg.h, exit_h)
    l = min(leg.l, exit_l)
    ret, reason = d.apply_sl_ret(leg.o, h, l, exit_c, "sell", bt.SL)
    ret = max(-0.25, min(0.25, ret))
    notional = leg.margin * lever
    pnl = notional * ret - notional * bt.FEE * 2
    return pnl, reason == "sl"


def simulate_onboard(
    maps: dict[str, dict[int, list[str]]],
    stamps: list[int],
    deny: set[str],
    *,
    eq0: float = bt.EQ0,
    lever: float = bt.LEVER,
    cool: bool = True,
    t0: int | None = None,
    t1: int | None = None,
) -> dict:
    if t0 is not None:
        stamps = [t for t in stamps if t >= t0]
    if t1 is not None:
        stamps = [t for t in stamps if t < t1]
    if not stamps:
        return {}

    eq = float(eq0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    blew = False
    blew_day = None
    open_legs: dict[str, Leg] = {}
    sl_hist: list[float] = []
    n_enter = n_exit = n_sl = n_skip_cool = 0
    wins = 0

    def mark_dd() -> None:
        nonlocal peak, min_eq, max_dd
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)

    for ts in stamps:
        if blew or eq <= 0:
            break
        dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
        day = dt.strftime("%Y-%m-%d")

        # 1) update path / SL check on open legs using this bar
        to_sl: list[str] = []
        for inst, leg in open_legs.items():
            row = (maps.get(inst) or {}).get(ts)
            if not row:
                continue
            o_b, h_b, l_b, c_b = (
                float(row[1]),
                float(row[2]),
                float(row[3]),
                float(row[4]),
            )
            leg.h = max(leg.h, h_b)
            leg.l = min(leg.l, l_b)
            # SL vs entry: short stops if high >= entry*(1+sl)
            if h_b >= leg.o * (1 + bt.SL):
                to_sl.append(inst)

        for inst in to_sl:
            leg = open_legs.pop(inst)
            row = (maps.get(inst) or {}).get(ts)
            if not row:
                continue
            # exit at SL price
            sl_px = leg.o * (1 + bt.SL)
            pnl, _ = _realize_leg(
                leg, float(row[1]), float(row[2]), float(row[3]), sl_px, lever
            )
            # force SL ret accounting
            ret = -bt.SL
            ret = max(-0.25, min(0.25, ret))
            notional = leg.margin * lever
            pnl = notional * ret - notional * bt.FEE * 2
            eq += pnl
            n_exit += 1
            n_sl += 1
            sl_hist.append(1.0)
            sl_hist = sl_hist[-80:]
            if pnl > 0:
                wins += 1
            mark_dd()
            if eq <= 0:
                blew = True
                blew_day = day
                eq = 0.0
                open_legs.clear()
                break
        if blew:
            break

        # 2) target board at this open
        target = _target_picks(maps, ts, deny)
        target_set = {x[0] for x in target}
        target_map = {x[0]: x for x in target}

        # 3) cool gate for NEW entries only
        cool_blocked = False
        if cool and len(sl_hist) >= 5:
            if sum(sl_hist[-5:]) / 5.0 >= bt.COOL_PAST5:
                cool_blocked = True

        # 4) exit off-board (at this hour open)
        off = [inst for inst in list(open_legs) if inst not in target_set]
        exit_sl_flags = []
        for inst in off:
            leg = open_legs.pop(inst)
            row = (maps.get(inst) or {}).get(ts)
            if not row:
                continue
            o_x, h_x, l_x = float(row[1]), float(row[2]), float(row[3])
            # exit fill = open of this bar
            c_x = o_x
            pnl, was_sl = _realize_leg(leg, o_x, h_x, l_x, c_x, lever)
            eq += pnl
            n_exit += 1
            exit_sl_flags.append(1.0 if was_sl else 0.0)
            if pnl > 0:
                wins += 1
            mark_dd()
            if eq <= 0:
                blew = True
                blew_day = day
                eq = 0.0
                open_legs.clear()
                break
        if blew:
            break
        if exit_sl_flags:
            sl_hist.append(sum(exit_sl_flags) / len(exit_sl_flags))
            sl_hist = sl_hist[-80:]

        # 5) enter new onboard names
        new_insts = [inst for inst in target_set if inst not in open_legs]
        if cool_blocked and new_insts:
            n_skip_cool += 1
            # shadow: counterfactual SL on would-be entries using this bar only
            n_sl_cf = 0
            for inst in new_insts:
                _inst, _rr, o, h, l = target_map[inst]
                if h >= o * (1 + bt.SL):
                    n_sl_cf += 1
            sl_hist.append(n_sl_cf / max(len(new_insts), 1))
            sl_hist = sl_hist[-80:]
            new_insts = []

        if eq < bt.MIN_EQ:
            new_insts = []

        if new_insts:
            locked = sum(L.margin for L in open_legs.values())
            free = max(0.0, eq - locked)
            # budget: fill up to eq*0.95 total margin across all legs
            target_total = eq * bt.EQUITY_FRAC
            room = max(0.0, min(free * 0.90, target_total - locked))
            if room >= 1.0:
                margin_each = room / len(new_insts)
                for inst in new_insts:
                    _i, rr, o, h, l = target_map[inst]
                    open_legs[inst] = Leg(
                        inst=inst,
                        entry_ts=ts,
                        o=o,
                        h=h,
                        l=l,
                        margin=margin_each,
                        rank_ret=rr,
                    )
                    n_enter += 1

    # flatten remainder at last stamp open
    if open_legs and stamps:
        ts = stamps[-1]
        day = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).strftime("%Y-%m-%d")
        for inst, leg in list(open_legs.items()):
            row = (maps.get(inst) or {}).get(ts)
            if not row:
                continue
            o_x = float(row[1])
            pnl, was_sl = _realize_leg(
                leg, o_x, float(row[2]), float(row[3]), o_x, lever
            )
            eq += pnl
            n_exit += 1
            if was_sl:
                n_sl += 1
            if pnl > 0:
                wins += 1
            mark_dd()
        open_legs.clear()
        if eq <= 0:
            blew = True
            blew_day = blew_day or day
            eq = 0.0

    return {
        "equity0": eq0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "ret_pct": round((eq - eq0) / eq0 * 100.0, 2) if eq0 else 0.0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "n_enter": n_enter,
        "n_exit": n_exit,
        "n_sl_exits": n_sl,
        "n_skip_cool": n_skip_cool,
        "win_exit_pct": round(wins / max(n_exit, 1) * 100.0, 1),
        "compound": True,
        "cool_shadow": True,
        "range": (
            f"{datetime.fromtimestamp(stamps[0]/1000, tz=bt.BJ).strftime('%Y-%m-%d')}"
            f"->{datetime.fromtimestamp(stamps[-1]/1000, tz=bt.BJ).strftime('%Y-%m-%d')}"
        )
        if stamps
        else "",
    }


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    maps = bt._maps(panel)
    stamps = _all_hour_stamps(maps)
    print(
        f"onboard/offboard hourly | COMPOUND | insts={len(panel)} deny={len(deny)} hours={len(stamps)}",
        flush=True,
    )

    last = stamps[-1]
    windows = [
        ("1m", 30),
        ("3m", 90),
        ("6m", 180),
        ("1y", 365),
    ]

    report = {
        "live": False,
        "name": "onboard_when_top3_offboard_exit",
        "sizing": "COMPOUND_ONLY",
        "rule": {
            "rank": "open(H)/open(H-24h) every hour",
            "enter": "when inst enters Top3→gate (deny skip)",
            "exit": "when inst leaves Top3→gate, or SL10%",
            "no_fixed_bj_window": True,
            "cool": "past5 exit SL-frac>=40% blocks new entries only",
        },
        "variants": {},
    }

    print(
        f"{'win':>4} {'eq':>10} {'pnl':>10} {'ret%':>8} {'dd':>6} {'min':>8} "
        f"{'ent':>5} {'exit':>5} cool blew",
        flush=True,
    )
    lines = [
        "上榜开 / 掉榜平（每小时 open24 Top3→gate，无固定 BJ 窗）",
        "COMPOUND cool-shadow 5x SL10%",
    ]

    block = {}
    for lab, days in windows:
        t0 = last - days * bt.DAY_MS
        r = simulate_onboard(maps, stamps, deny, cool=True, t0=t0, t1=last + 1)
        block[lab] = r
        print(
            f"{lab:>4} {r.get('equity_end', 0):10.1f} {r.get('pnl', 0):10.1f} "
            f"{r.get('ret_pct', 0):8.1f} {r.get('dd', 0):6.2f} {r.get('min_eq', 0):8.1f} "
            f"{r.get('n_enter', 0):5d} {r.get('n_exit', 0):5d} "
            f"{r.get('n_skip_cool', 0):4d} {r.get('blew')}",
            flush=True,
        )
        lines.append(
            f"{lab} eq={r.get('equity_end')} pnl={r.get('pnl')} ret={r.get('ret_pct')}% "
            f"dd={r.get('dd')} enter={r.get('n_enter')} exit={r.get('n_exit')} "
            f"cool={r.get('n_skip_cool')} blew={r.get('blew')} range={r.get('range')}"
        )

    report["variants"]["onboard_offboard+deny+cool"] = block

    # baseline: live fixed window from existing helper
    print("\nbaseline live BJ00/01 ~24h…", flush=True)
    import retest_F_approx123 as approx  # noqa: E402

    sess = approx.build_mode(panel, mode="A_open24", deny=deny)
    base = {}
    for lab, days in windows:
        base[lab] = bt.windowize(sess, days, cool=True)
    report["variants"]["live_BJ00_01_samehour"] = base
    print(
        f"{'win':>4} {'eq':>10} {'pnl':>10} {'ret%':>8} {'dd':>6} (live fixed window)",
        flush=True,
    )
    lines.append("\n## baseline live BJ00/01 ~24h")
    for lab, _ in windows:
        r = base[lab]
        print(
            f"{lab:>4} {r.get('equity_end', 0):10.1f} {r.get('pnl', 0):10.1f} "
            f"{r.get('ret_pct', 0):8.1f} {r.get('dd', 0):6.2f}",
            flush=True,
        )
        lines.append(
            f"{lab} eq={r.get('equity_end')} pnl={r.get('pnl')} ret={r.get('ret_pct')}% "
            f"dd={r.get('dd')} tr={r.get('n_trade_sessions')}"
        )

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
