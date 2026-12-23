#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Which coins drive big drawdowns in anytime 6-slot (deny OFF = live now)."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_6slot_dd_by_inst.json"
TXT = ROOT / "runs" / "bt_flows" / "live_6slot_dd_by_inst.txt"

TP = 0.03
SL = 0.10
MAX_SLOTS = 6
MAX_HOLD_H = 24


@dataclass
class Leg6x(a6.Leg6):
    peak_h: float = 0.0  # max high since entry (adverse for short)
    trough_l: float = 0.0


def simulate_logged(
    maps, stamps, deny, *, t0=None, t1=None, eq0=bt.EQ0, lever=bt.LEVER
) -> dict:
    if t0 is not None:
        stamps = [t for t in stamps if t >= t0]
    if t1 is not None:
        stamps = [t for t in stamps if t < t1]
    if not stamps:
        return {}

    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    open_legs: dict[str, Leg6x] = {}
    sl_hist: list[float] = []
    closes: list[dict] = []
    # equity samples at each close for dd attribution
    curve_peak = eq

    def mark_dd() -> None:
        nonlocal peak, min_eq, max_dd, curve_peak
        peak = max(peak, eq)
        curve_peak = peak
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)

    def close_one(leg: Leg6x, ret: float, reason: str, day: str, ts: int) -> None:
        nonlocal eq
        ret = max(-0.25, min(0.25, ret))
        notional = leg.margin * lever
        pnl = notional * ret - notional * bt.FEE * 2
        mae = max(0.0, (leg.peak_h - leg.o) / leg.o) if leg.o > 0 else 0.0
        mfe = max(0.0, (leg.o - leg.trough_l) / leg.o) if leg.o > 0 and leg.trough_l > 0 else 0.0
        dd_from_peak = (curve_peak - eq) / curve_peak * 100.0 if curve_peak > 0 else 0.0
        in_deep_dd = dd_from_peak >= 50.0  # already down >=50% from peak before this close
        eq += pnl
        closes.append(
            {
                "inst": leg.inst,
                "day": day,
                "ts": ts,
                "ret": round(ret, 4),
                "pnl": round(pnl, 2),
                "reason": reason,
                "mae": round(mae, 4),
                "mfe": round(mfe, 4),
                "margin": round(leg.margin, 2),
                "rank_ret": round(leg.rank_ret, 4),
                "eq_after": round(eq, 2),
                "dd_from_peak_before": round(dd_from_peak, 1),
                "in_deep_dd": in_deep_dd,
            }
        )
        if reason == "sl":
            sl_hist.append(1.0)
        else:
            sl_hist.append(0.0)
        sl_hist[:] = sl_hist[-80:]
        mark_dd()

    for ts in stamps:
        if eq <= 0:
            break
        day = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).strftime("%Y-%m-%d")

        to_close: list[tuple[str, float, str]] = []
        for inst, leg in open_legs.items():
            row = (maps.get(inst) or {}).get(ts)
            if not row:
                continue
            h_b, l_b = float(row[2]), float(row[3])
            if leg.peak_h <= 0:
                leg.peak_h = h_b
                leg.trough_l = l_b
            else:
                leg.peak_h = max(leg.peak_h, h_b)
                leg.trough_l = min(leg.trough_l, l_b)
            if h_b >= leg.o * (1.0 + SL):
                to_close.append((inst, -SL, "sl"))
                continue
            if l_b <= leg.o * (1.0 - TP):
                to_close.append((inst, TP, "tp"))
                continue
            if ts - leg.entry_ts >= MAX_HOLD_H * bt.HOUR_MS:
                o_x = float(row[1])
                if o_x > 0:
                    to_close.append((inst, (leg.o - o_x) / leg.o, "maxhold"))

        for inst, ret, reason in to_close:
            if inst not in open_legs:
                continue
            leg = open_legs.pop(inst)
            close_one(leg, ret, reason, day, ts)
            if eq <= 0:
                break
        if eq <= 0:
            break

        target = ob._target_picks(maps, ts, deny)
        target_set = {x[0] for x in target}
        target_map = {x[0]: x for x in target}
        cool_blocked = False
        if len(sl_hist) >= 5 and sum(sl_hist[-5:]) / 5.0 >= bt.COOL_PAST5:
            cool_blocked = True

        free_slots = max(0, MAX_SLOTS - len(open_legs))
        candidates = [i for i in target_set if i not in open_legs][:free_slots]
        if cool_blocked and candidates:
            n_sl_cf = 0
            for inst in candidates:
                _i, _rr, o, h, l = target_map[inst]
                if h >= o * (1.0 + SL):
                    n_sl_cf += 1
            sl_hist.append(n_sl_cf / max(len(candidates), 1))
            sl_hist[:] = sl_hist[-80:]
            candidates = []
        if eq < bt.MIN_EQ:
            candidates = []
        if candidates:
            locked = sum(L.margin for L in open_legs.values())
            free = max(0.0, eq - locked)
            slot_budget = eq * bt.EQUITY_FRAC / float(MAX_SLOTS)
            room = max(0.0, min(free * 0.90, slot_budget * len(candidates)))
            if room >= 1.0:
                margin_each = min(slot_budget, room / len(candidates))
                if margin_each >= 1.0:
                    for inst in candidates:
                        _i, rr, o, h, l = target_map[inst]
                        open_legs[inst] = Leg6x(
                            inst=inst,
                            entry_ts=ts,
                            o=o,
                            margin=margin_each,
                            rank_ret=rr,
                            peak_h=h,
                            trough_l=l,
                        )

    if open_legs and stamps:
        ts = stamps[-1]
        day = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).strftime("%Y-%m-%d")
        for inst, leg in list(open_legs.items()):
            row = (maps.get(inst) or {}).get(ts)
            if not row:
                continue
            o_x = float(row[1])
            if o_x > 0:
                close_one(leg, (leg.o - o_x) / leg.o, "eod", day, ts)
        open_legs.clear()

    return {
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "n_closes": len(closes),
        "closes": closes,
        "range": (
            f"{datetime.fromtimestamp(stamps[0]/1000, tz=bt.BJ).strftime('%Y-%m-%d')}"
            f"->{datetime.fromtimestamp(stamps[-1]/1000, tz=bt.BJ).strftime('%Y-%m-%d')}"
        ),
    }


def agg_inst(closes: list[dict]) -> list[dict]:
    by: dict[str, dict] = {}
    for c in closes:
        inst = c["inst"]
        st = by.setdefault(
            inst,
            {
                "inst": inst,
                "n": 0,
                "n_sl": 0,
                "n_tp": 0,
                "n_loss": 0,
                "pnl_sum": 0.0,
                "loss_sum": 0.0,
                "sl_pnl_sum": 0.0,
                "mae_sum": 0.0,
                "deep_dd_loss": 0.0,
                "deep_dd_n": 0,
            },
        )
        st["n"] += 1
        st["pnl_sum"] += c["pnl"]
        st["mae_sum"] += c["mae"]
        if c["reason"] == "sl":
            st["n_sl"] += 1
            st["sl_pnl_sum"] += c["pnl"]
        if c["reason"] == "tp":
            st["n_tp"] += 1
        if c["pnl"] < 0:
            st["n_loss"] += 1
            st["loss_sum"] += c["pnl"]
        if c.get("in_deep_dd") and c["pnl"] < 0:
            st["deep_dd_loss"] += c["pnl"]
            st["deep_dd_n"] += 1
    rows = []
    for st in by.values():
        n = max(st["n"], 1)
        rows.append(
            {
                **st,
                "pnl_sum": round(st["pnl_sum"], 1),
                "loss_sum": round(st["loss_sum"], 1),
                "sl_pnl_sum": round(st["sl_pnl_sum"], 1),
                "deep_dd_loss": round(st["deep_dd_loss"], 1),
                "avg_mae": round(st["mae_sum"] / n, 4),
                "sl_rate": round(st["n_sl"] / n, 3),
            }
        )
    rows.sort(key=lambda x: x["loss_sum"])  # most negative first
    return rows


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    deny: set[str] = set()  # live now: deny OFF
    print(f"deny OFF | insts={len(panel)} hours={len(stamps)}", flush=True)

    # last 1y
    t0 = last - 365 * bt.DAY_MS
    print("sim last 1y…", flush=True)
    r1 = simulate_logged(maps, stamps, deny, t0=t0, t1=last + 1)
    top = agg_inst(r1["closes"])[:25]
    worst_legs = sorted(r1["closes"], key=lambda x: x["pnl"])[:15]

    # worst DD window from prior study: 2024-06-18 (sample 7) dd=94.7%
    # find start near that day
    start_ts = None
    for ts in stamps:
        d = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).strftime("%Y-%m-%d")
        if d >= "2024-06-18":
            start_ts = ts
            break
    r_w = None
    top_w = []
    if start_ts:
        print("sim worst-dd window 2024-06-18 +1y…", flush=True)
        r_w = simulate_logged(
            maps, stamps, deny, t0=start_ts, t1=start_ts + 365 * bt.DAY_MS
        )
        top_w = agg_inst(r_w["closes"])[:25]

    report = {
        "deny": False,
        "last_1y": {
            "pnl": r1["pnl"],
            "dd": r1["dd"],
            "n_closes": r1["n_closes"],
            "range": r1["range"],
            "top_loss_insts": top,
            "worst_legs": worst_legs,
        },
        "window_20240618_1y": None
        if not r_w
        else {
            "pnl": r_w["pnl"],
            "dd": r_w["dd"],
            "n_closes": r_w["n_closes"],
            "range": r_w["range"],
            "top_loss_insts": top_w,
            "worst_legs": sorted(r_w["closes"], key=lambda x: x["pnl"])[:15],
        },
    }

    lines = [
        "回撤贡献币种 · 全天6仓 deny OFF TP3%/SL10%",
        f"近1年 pnl={r1['pnl']} dd={r1['dd']}% closes={r1['n_closes']} {r1['range']}",
        "",
        "## 近1年 亏损合计最多 Top15（loss_sum 最负）",
        f"{'inst':22s} {'n':>5} {'sl':>4} {'sl%':>5} {'pnl':>12} {'loss':>12} {'deepDD亏':>12} {'avgMAE':>7}",
    ]
    print(lines[-1], flush=True)
    for st in top[:15]:
        row = (
            f"{st['inst']:22s} {st['n']:5d} {st['n_sl']:4d} {st['sl_rate']:5.1%} "
            f"{st['pnl_sum']:+12.1f} {st['loss_sum']:+12.1f} "
            f"{st['deep_dd_loss']:+12.1f} {st['avg_mae']:6.1%}"
        )
        print(row, flush=True)
        lines.append(row)

    lines.append("")
    lines.append("## 近1年 单笔最亏 Top10")
    for c in worst_legs[:10]:
        row = (
            f"  {c['day']} {c['inst']} pnl={c['pnl']:+.1f} reason={c['reason']} "
            f"mae={c['mae']:.1%} dd_before={c['dd_from_peak_before']}%"
        )
        print(row, flush=True)
        lines.append(row)

    if r_w:
        lines.append("")
        lines.append(
            f"## 高回撤窗 {r_w['range']} pnl={r_w['pnl']} dd={r_w['dd']}% · 亏损币 Top10"
        )
        print(f"\nworst window dd={r_w['dd']}%", flush=True)
        for st in top_w[:10]:
            row = (
                f"{st['inst']:22s} n={st['n']} sl={st['n_sl']} "
                f"pnl={st['pnl_sum']:+.1f} loss={st['loss_sum']:+.1f} "
                f"deepDD={st['deep_dd_loss']:+.1f}"
            )
            print(row, flush=True)
            lines.append(row)

    # coins that appear in deny list historically? optional note
    deny_file = bt.load_deny()
    in_deny = [st["inst"] for st in top[:15] if st["inst"] in deny_file]
    lines.append("")
    lines.append(f"近1年Top15亏损币里，若开deny会被拦的: {in_deny or '无（不在当前deny文件）'}")
    print(lines[-1], flush=True)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
