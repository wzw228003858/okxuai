#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare board crush: WITH 8min-style hour lock vs NO window (same-hour refill).

1H approximation:
  - no_window: after TP/SL same bar, freed slots can refill immediately (current anytime BT)
  - with_window: only fill slots that were free *before* this bar's exits
    (TP mid-hour cannot re-enter until next hour ≈ live session_done + 8min gate)
"""
from __future__ import annotations

import json
import random
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "compare_window_vs_no_window.json"
REC = ROOT / "runs" / "recommend_window_vs_no_window.json"
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS
MAX_SLOTS = 6


@dataclass
class Leg:
    inst: str
    entry_ts: int
    o: float
    margin: float
    rank_ret: float


def simulate(
    maps,
    stamps,
    deny,
    *,
    allow_same_hour_refill: bool,
    eq0: float = bt.EQ0,
    lever: float = bt.LEVER,
    cool: bool = True,
    t0: int | None = None,
    t1: int | None = None,
    max_slots: int = MAX_SLOTS,
    tp: float = a6.TP,
    sl: float = a6.SL,
    max_hold_h: int = a6.MAX_HOLD_H,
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
    n_enter = n_exit = n_tp = n_sl = n_maxhold = n_skip_cool = 0
    wins = 0

    def mark_dd() -> None:
        nonlocal peak, min_eq, max_dd
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)

    def close_leg(leg: Leg, ret: float, reason: str, day: str) -> bool:
        nonlocal eq, blew, blew_day, n_exit, n_tp, n_sl, n_maxhold, wins
        ret = max(-0.25, min(0.25, ret))
        notional = leg.margin * lever
        pnl = notional * ret - notional * bt.FEE * 2
        eq += pnl
        n_exit += 1
        if reason == "tp":
            n_tp += 1
        elif reason == "sl":
            n_sl += 1
            sl_hist.append(1.0)
        elif reason == "maxhold":
            n_maxhold += 1
            sl_hist.append(0.0)
        else:
            sl_hist.append(0.0)
        sl_hist[:] = sl_hist[-80:]
        if pnl > 0:
            wins += 1
        mark_dd()
        if eq <= 0:
            blew = True
            blew_day = blew_day or day
            eq = 0.0
            open_legs.clear()
            return True
        return False

    for ts in stamps:
        if blew or eq <= 0:
            break
        day = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).strftime("%Y-%m-%d")
        free_at_open = max(0, max_slots - len(open_legs))

        to_close: list[tuple[str, float, str]] = []
        for inst, leg in open_legs.items():
            row = (maps.get(inst) or {}).get(ts)
            if not row:
                continue
            h_b, l_b = float(row[2]), float(row[3])
            if h_b >= leg.o * (1.0 + sl):
                to_close.append((inst, -sl, "sl"))
                continue
            if tp > 0 and l_b <= leg.o * (1.0 - tp):
                to_close.append((inst, tp, "tp"))
                continue
            if ts - leg.entry_ts >= max_hold_h * bt.HOUR_MS:
                o_x = float(row[1])
                if o_x > 0:
                    to_close.append((inst, (leg.o - o_x) / leg.o, "maxhold"))

        for inst, ret, reason in to_close:
            if inst not in open_legs:
                continue
            leg = open_legs.pop(inst)
            if close_leg(leg, ret, reason, day):
                break
        if blew:
            break

        target = ob._target_picks(maps, ts, deny)
        target_set = {x[0] for x in target}
        target_map = {x[0]: x for x in target}

        cool_blocked = False
        if cool and len(sl_hist) >= 5:
            if sum(sl_hist[-5:]) / 5.0 >= bt.COOL_PAST5:
                cool_blocked = True

        # refill budget
        if allow_same_hour_refill:
            free_slots = max(0, max_slots - len(open_legs))
        else:
            # with window / session_done: cannot use slots freed by this bar's exits
            free_slots = free_at_open

        candidates = [i for i in target_set if i not in open_legs][:free_slots]

        if cool_blocked and candidates:
            n_skip_cool += 1
            n_sl_cf = 0
            for inst in candidates:
                _i, _rr, o, h, l = target_map[inst]
                if h >= o * (1.0 + sl):
                    n_sl_cf += 1
            sl_hist.append(n_sl_cf / max(len(candidates), 1))
            sl_hist[:] = sl_hist[-80:]
            candidates = []

        if eq < bt.MIN_EQ:
            candidates = []

        if candidates:
            locked = sum(L.margin for L in open_legs.values())
            free = max(0.0, eq - locked)
            slot_budget = eq * bt.EQUITY_FRAC / float(max_slots)
            room = max(0.0, min(free * 0.90, slot_budget * len(candidates)))
            if room >= 1.0:
                margin_each = min(slot_budget, room / len(candidates))
                if margin_each >= 1.0:
                    for inst in candidates:
                        _i, rr, o, h, l = target_map[inst]
                        open_legs[inst] = Leg(
                            inst=inst,
                            entry_ts=ts,
                            o=o,
                            margin=margin_each,
                            rank_ret=rr,
                        )
                        n_enter += 1

    if open_legs and stamps:
        ts = stamps[-1]
        day = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).strftime("%Y-%m-%d")
        for inst, leg in list(open_legs.items()):
            row = (maps.get(inst) or {}).get(ts)
            if not row:
                continue
            o_x = float(row[1])
            if o_x <= 0:
                continue
            close_leg(leg, (leg.o - o_x) / leg.o, "eod", day)
        open_legs.clear()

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
        "n_tp": n_tp,
        "n_sl": n_sl,
        "n_maxhold": n_maxhold,
        "n_skip_cool": n_skip_cool,
        "win_exit_pct": round(wins / max(n_exit, 1) * 100.0, 1),
        "max_slots": max_slots,
        "allow_same_hour_refill": allow_same_hour_refill,
        "range": (
            f"{datetime.fromtimestamp(stamps[0]/1000, tz=bt.BJ).strftime('%Y-%m-%d')}"
            f"->{datetime.fromtimestamp(stamps[-1]/1000, tz=bt.BJ).strftime('%Y-%m-%d')}"
        )
        if stamps
        else "",
    }


def summarize(samples: list[dict]) -> dict:
    pnls = [s["pnl"] for s in samples]
    dds = [s["dd"] for s in samples]
    return {
        "n": len(samples),
        "pos": sum(1 for p in pnls if p > 0),
        "blew": sum(1 for s in samples if s.get("blew")),
        "med_pnl": round(sorted(pnls)[len(pnls) // 2], 1),
        "mean_pnl": round(sum(pnls) / len(pnls), 1),
        "min_pnl": round(min(pnls), 1),
        "max_pnl": round(max(pnls), 1),
        "med_dd": round(sorted(dds)[len(dds) // 2], 1),
        "max_dd": round(max(dds), 1),
    }


def main() -> int:
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    t_min, t_max = stamps[0], stamps[-1]
    cand = [t for t in stamps if t_min <= t <= t_max - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))

    print(
        f"compare WITH-window vs NO-window | 6 slots | random{N_RAND}×1y + last1y | seed={SEED}",
        flush=True,
    )

    modes = {
        "with_window": False,  # no same-hour refill ≈ 8min/session_done
        "no_window": True,  # refill after TP same hour
    }

    report: dict = {
        "approx": {
            "with_window": "本小时止盈空出的仓位，要等下一小时才能再开（贴近现网8分钟窗+session_done）",
            "no_window": "同一小时止盈后若仍在榜且有空位，可马上再开",
        },
        "fixed_last": {},
        "random12": {},
    }

    # fixed last 1y / 6m / 3m / 1m
    for lab, days in [("1m", 30), ("3m", 90), ("6m", 180), ("1y", 365)]:
        t0 = last - days * bt.DAY_MS
        row = {}
        for name, refill in modes.items():
            row[name] = simulate(
                maps, stamps, deny, allow_same_hour_refill=refill, t0=t0, t1=last + 1
            )
        report["fixed_last"][lab] = row
        w = row["with_window"]
        n = row["no_window"]
        print(
            f"{lab:>3}  with_window pnl={w['pnl']:+12.1f} dd={w['dd']:5.1f} ent={w['n_enter']:4d}  |  "
            f"no_window pnl={n['pnl']:+12.1f} dd={n['dd']:5.1f} ent={n['n_enter']:4d}  |  "
            f"Δpnl={n['pnl']-w['pnl']:+.1f}",
            flush=True,
        )

    # random 12
    print("\nrandom 12×1y …", flush=True)
    for name, refill in modes.items():
        samples = []
        for i, t0 in enumerate(starts, 1):
            rr = simulate(
                maps, stamps, deny, allow_same_hour_refill=refill, t0=t0, t1=t0 + YEAR
            )
            samples.append(rr)
            print(
                f"  {name:12s} {i:2d} {rr['range']} pnl={rr['pnl']:+12.1f} dd={rr['dd']:5.1f}",
                flush=True,
            )
        report["random12"][name] = {"summary": summarize(samples), "samples": samples}

    sw = report["random12"]["with_window"]["summary"]
    sn = report["random12"]["no_window"]["summary"]
    print("\nRANDOM12 SUMMARY", flush=True)
    print(f"  with_window  pos={sw['pos']}/{sw['n']} med={sw['med_pnl']} mean={sw['mean_pnl']} min={sw['min_pnl']} max={sw['max_pnl']} med_dd={sw['med_dd']}", flush=True)
    print(f"  no_window    pos={sn['pos']}/{sn['n']} med={sn['med_pnl']} mean={sn['mean_pnl']} min={sn['min_pnl']} max={sn['max_pnl']} med_dd={sn['med_dd']}", flush=True)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(
        json.dumps(
            {
                "name": "window_vs_no_window",
                "live": False,
                "fixed_last_1y": {
                    "with_window": report["fixed_last"]["1y"]["with_window"],
                    "no_window": report["fixed_last"]["1y"]["no_window"],
                },
                "random12_summary": {
                    "with_window": sw,
                    "no_window": sn,
                },
                "verdict": (
                    f"最近1年 no_window相对with_window Δpnl="
                    f"{report['fixed_last']['1y']['no_window']['pnl']-report['fixed_last']['1y']['with_window']['pnl']:+.1f}; "
                    f"random12 med {sw['med_pnl']}→{sn['med_pnl']}"
                ),
                "detail": str(OUT),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
