#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Synthesize avoid/soft-risk filters from loss-regime + FOMO/panic traces,
backtest live-parity compound (5x SL10% H00+H01) across 1m/3m/6m/12m.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import OrderedDict, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
OUT_DIR = ROOT / "runs" / "bt_flows"


def avg(xs):
    return sum(xs) / len(xs) if xs else None


def build_maps(panel):
    return {inst: {int(r[0]): r for r in rows} for inst, rows in panel.items()}


def nearest_row(m, ts):
    cur = None
    for t in sorted(m):
        if t <= ts:
            cur = t
        else:
            break
    return (cur, m[cur]) if cur is not None else (None, None)


def ret_n(m, ts, hours):
    t0, r0 = nearest_row(m, ts)
    if t0 is None:
        return None
    t1, r1 = nearest_row(m, t0 - hours * 3600_000)
    if t1 is None or float(r1[4]) <= 0:
        return None
    return float(r0[4]) / float(r1[4]) - 1.0


def range_bounce(m, ts, hours):
    t0, r0 = nearest_row(m, ts)
    if t0 is None:
        return None, None
    o = float(r0[1])
    hi = float(r0[2])
    lo = float(r0[3])
    t = t0 - (hours - 1) * 3600_000
    while t <= t0:
        row = m.get(t)
        if row:
            hi = max(hi, float(row[2]))
            lo = min(lo, float(row[3]))
        t += 3600_000
    if o <= 0:
        return None, None
    return hi / o - 1.0, (hi - lo) / o


def build_legs(panel, hours):
    legs = []
    snaps_by_h = {}
    for h in hours:
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        snaps_by_h[h] = {s.ts: s for s in snaps}
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs, snaps_by_h


def enrich_sessions(panel, legs, snaps_by_h):
    maps = build_maps(panel)
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)

    rows = []
    recent_sl = []
    recent_ret = []
    recent_insts = []

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0]["bj_hour"])
        snap = snaps_by_h[hour].get(ts)
        if not snap:
            continue

        rets, n_sl, bounce = [], 0, []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            rets.append(max(-0.25, min(0.25, ret)))
            n_sl += int(reason == "sl")
            bounce.append(float(x["h"]) / float(x["o"]) - 1.0)
        sl_frac = n_sl / len(grp)
        sess_ret = sum(rets) / len(rets)

        alts = {k: v for k, v in snap.rets.items() if k not in ("BTC-USDT-SWAP", "ETH-USDT-SWAP")}
        av = list(alts.values())
        mega = sum(1 for v in av if v >= 0.15) / len(av) if av else 0.0
        big_up = sum(1 for v in av if v >= 0.08) / len(av) if av else 0.0
        big_dn = sum(1 for v in av if v <= -0.08) / len(av) if av else 0.0
        btc = snap.rets.get("BTC-USDT-SWAP")
        eth = snap.rets.get("ETH-USDT-SWAP")
        alt_vol = sum(snap.vols.get(k, 0.0) for k in alts) or 1.0
        up_vol = sum(snap.vols.get(k, 0.0) for k, v in alts.items() if v > 0.03)
        up_vol_share = up_vol / alt_vol

        stretch_7d, pre6, pre24, pre_rng = [], [], [], []
        for x in grp:
            m = maps.get(x["inst"]) or {}
            stretch_7d.append(ret_n(m, ts - 3600_000, 168))
            b6, _ = range_bounce(m, ts - 3600_000, 6)
            b24, r24 = range_bounce(m, ts - 3600_000, 24)
            pre6.append(b6)
            pre24.append(b24)
            pre_rng.append(r24)

        inst_set = {x["inst"] for x in grp}
        repick = 0.0
        if recent_insts:
            prev_union = set().union(*recent_insts[-2:])
            repick = len(inst_set & prev_union) / len(inst_set)

        # BTC path
        btc_m = maps.get("BTC-USDT-SWAP") or {}
        eth_m = maps.get("ETH-USDT-SWAP") or {}
        btc_1d = ret_n(btc_m, ts, 24)
        btc_3d = ret_n(btc_m, ts, 72)
        eth_3d = ret_n(eth_m, ts, 72)

        past5_sl = (sum(recent_sl[-5:]) / 5) if len(recent_sl) >= 5 else None
        past5_bad = sum(1 for x in recent_sl[-5:] if x >= 0.5) if len(recent_sl) >= 5 else None
        past5_ret = (sum(recent_ret[-5:]) / 5) if len(recent_ret) >= 5 else None

        row = {
            "ts": ts,
            "day": day,
            "hour": hour,
            "n": len(grp),
            "sl_frac": sl_frac,
            "sess_ret": sess_ret,
            "avg_bounce": avg(bounce),
            "avg_abs_rank": avg([abs(float(x["rank_ret"])) for x in grp]),
            "past5_sl_rate": past5_sl,
            "past5_bad_ge50": past5_bad,
            "past5_avg_sess_ret": past5_ret,
            "pre_bounce_6h": avg([v for v in pre6 if v is not None]),
            "pre_bounce_24h": avg([v for v in pre24 if v is not None]),
            "pre_range_24h": avg([v for v in pre_rng if v is not None]),
            "stretch_7d": avg([v for v in stretch_7d if v is not None]),
            "pct_mega_up_15": mega,
            "pct_big_up_8": big_up,
            "pct_big_down_8": big_dn,
            "up_vol_share": up_vol_share,
            "btc": btc,
            "eth": eth,
            "btc_1d": btc_1d,
            "btc_3d": btc_3d,
            "eth_3d": eth_3d,
            "repick": repick,
            "insts": [x["inst"] for x in grp],
        }
        rows.append(row)
        recent_sl.append(sl_frac)
        recent_ret.append(sess_ret)
        recent_insts.append(inst_set)
    return rows, by_ts


def simulate(legs_by_ts, enriched_by_ts, keep_pred, *, lever=LEVER, size_mult=1.0, risk_pred=None, risk_mult=0.5):
    """
    keep_pred(er)->bool : trade session
    risk_pred(er)->bool : if True, multiply size by risk_mult (soft)
    """
    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    n_trade = n_skip = n_soft = n_sl = wins = 0
    sessions = []
    blew = False
    for ts in sorted(legs_by_ts):
        grp = legs_by_ts[ts]
        er = enriched_by_ts.get(ts)
        if er is None:
            continue
        day = er["day"]
        hour = er["hour"]
        if not keep_pred(er):
            n_skip += 1
            sessions.append(
                {
                    "day": day,
                    "hour": hour,
                    "n_legs": 0,
                    "n_sl": 0,
                    "eq_before": round(eq, 2),
                    "session_pnl": 0.0,
                    "eq_after": round(eq, 2),
                    "action": "skip",
                }
            )
            continue
        if eq < 50 or not grp:
            continue
        mult = float(size_mult)
        if risk_pred is not None and risk_pred(er):
            mult *= float(risk_mult)
            n_soft += 1
        budget = eq * FRAC / float(N_WIN) * mult
        margin = budget / len(grp)
        pnl = 0.0
        sess_sl = 0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            sess_sl += int(reason == "sl")
            n_sl += int(reason == "sl")
        eq_before = eq
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        dd = (peak - eq) / peak * 100 if peak else 0
        max_dd = max(max_dd, dd)
        wins += int(pnl > 0)
        n_trade += 1
        sessions.append(
            {
                "day": day,
                "hour": hour,
                "n_legs": len(grp),
                "n_sl": sess_sl,
                "eq_before": round(eq_before, 2),
                "session_pnl": round(pnl, 2),
                "eq_after": round(eq, 2),
                "action": "soft" if (risk_pred and risk_pred(er)) else "trade",
            }
        )
        if eq <= 0:
            blew = True
            eq = 0.0
            break
    traded_legs = sum(s["n_legs"] for s in sessions if s["action"] != "skip")
    return {
        "end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "ret": round((eq - EQ0) / EQ0 * 100, 1),
        "dd": round(max_dd, 1),
        "min": round(min_eq, 2),
        "trade": n_trade,
        "skip": n_skip,
        "soft": n_soft,
        "sl": n_sl,
        "sl_rate": round(100 * n_sl / traded_legs, 1) if traded_legs else 0,
        "win": round(100 * wins / n_trade, 1) if n_trade else 0,
        "blew": blew,
        "sessions": sessions,
    }


def daily_from_sessions(sessions):
    by_day = OrderedDict()
    for r in sessions:
        day = r["day"]
        if day not in by_day:
            by_day[day] = {"day": day, "eq_open": r["eq_before"], "day_pnl": 0.0, "n_sl": 0, "actions": []}
        by_day[day]["day_pnl"] += r["session_pnl"]
        by_day[day]["n_sl"] += r["n_sl"]
        by_day[day]["eq_close"] = r["eq_after"]
        by_day[day]["actions"].append(r["action"])
    return list(by_day.values())


def windows_from_days(days):
    days = sorted(days)
    return {
        "1m": set(days[-30:] if len(days) > 30 else days),
        "3m": set(days[-90:] if len(days) > 90 else days),
        "6m": set(days[-180:] if len(days) > 180 else days),
        "12m": set(days[-365:] if len(days) > 365 else days),
    }


def filter_legs(legs, keep_days):
    return [x for x in legs if x["day"] in keep_days]


def main() -> int:
    print("loading panel…", flush=True)
    panel = d.load_panel()

    configs = [
        ("night_5x", (0, 1), 5.0),
        ("noon_5x", (12, 13), 5.0),
        ("night_3x", (0, 1), 3.0),
    ]

    # predicates: True = KEEP trading
    always = lambda r: True  # noqa: E731

    strategies = {
        "baseline": {
            "keep": always,
            "risk": None,
            "risk_mult": 1.0,
        },
        # previously best cool-off
        "cool_past5sl>=40%": {
            "keep": lambda r: not (r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4),
            "risk": None,
            "risk_mult": 1.0,
        },
        # squeeze-into-entry
        "skip_pre6h>=8%": {
            "keep": lambda r: not ((r.get("pre_bounce_6h") or 0) >= 0.08),
            "risk": None,
            "risk_mult": 1.0,
        },
        "skip_pre24h>=25%": {
            "keep": lambda r: not ((r.get("pre_bounce_24h") or 0) >= 0.25),
            "risk": None,
            "risk_mult": 1.0,
        },
        # FOMO residual: weekly still hot
        "skip_stretch7d>=20%": {
            "keep": lambda r: not ((r.get("stretch_7d") or 0) >= 0.20),
            "risk": None,
            "risk_mult": 1.0,
        },
        # board FOMO
        "skip_board_fomo": {
            "keep": lambda r: not (
                ((r.get("pct_mega_up_15") or 0) >= 0.08 and (r.get("up_vol_share") or 0) >= 0.45)
                or ((r.get("pct_big_up_8") or 0) >= 0.18)
            ),
            "risk": None,
            "risk_mult": 1.0,
        },
        # board panic dump (alts + btc)
        "skip_board_panic": {
            "keep": lambda r: not (
                ((r.get("pct_big_down_8") or 0) >= 0.15 and (r.get("btc_1d") or 0) <= -0.02)
                or ((r.get("btc_3d") or 0) <= -0.06)
            ),
            "risk": None,
            "risk_mult": 1.0,
        },
        # === synthesized candidates ===
        "A_cool+pre6h": {
            "keep": lambda r: not (
                (r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4)
                or ((r.get("pre_bounce_6h") or 0) >= 0.08)
            ),
            "risk": None,
            "risk_mult": 1.0,
        },
        "B_cool+pre6h+fomo": {
            "keep": lambda r: not (
                (r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4)
                or ((r.get("pre_bounce_6h") or 0) >= 0.08)
                or (
                    ((r.get("pct_mega_up_15") or 0) >= 0.08 and (r.get("up_vol_share") or 0) >= 0.45)
                    or ((r.get("pct_big_up_8") or 0) >= 0.18)
                )
            ),
            "risk": None,
            "risk_mult": 1.0,
        },
        "C_cool+pre6h+stretch": {
            "keep": lambda r: not (
                (r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4)
                or ((r.get("pre_bounce_6h") or 0) >= 0.08)
                or ((r.get("stretch_7d") or 0) >= 0.20)
            ),
            "risk": None,
            "risk_mult": 1.0,
        },
        "D_cool+pre6h+panic": {
            "keep": lambda r: not (
                (r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4)
                or ((r.get("pre_bounce_6h") or 0) >= 0.08)
                or ((r.get("pct_big_down_8") or 0) >= 0.15 and (r.get("btc_1d") or 0) <= -0.02)
                or ((r.get("btc_3d") or 0) <= -0.06)
            ),
            "risk": None,
            "risk_mult": 1.0,
        },
        "E_full_hard": {
            # cool + prebounce + fomo + panic
            "keep": lambda r: not (
                (r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4)
                or ((r.get("pre_bounce_6h") or 0) >= 0.08)
                or (
                    ((r.get("pct_mega_up_15") or 0) >= 0.08 and (r.get("up_vol_share") or 0) >= 0.45)
                    or ((r.get("pct_big_up_8") or 0) >= 0.18)
                )
                or ((r.get("pct_big_down_8") or 0) >= 0.15 and (r.get("btc_1d") or 0) <= -0.02)
                or ((r.get("btc_3d") or 0) <= -0.06)
            ),
            "risk": None,
            "risk_mult": 1.0,
        },
        "F_cool_hard + soft_half": {
            # hard cool-off; soft-halve on prebounce/fomo/panic
            "keep": lambda r: not (r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4),
            "risk": lambda r: (
                ((r.get("pre_bounce_6h") or 0) >= 0.08)
                or (
                    ((r.get("pct_mega_up_15") or 0) >= 0.08 and (r.get("up_vol_share") or 0) >= 0.45)
                    or ((r.get("pct_big_up_8") or 0) >= 0.18)
                )
                or ((r.get("pct_big_down_8") or 0) >= 0.15 and (r.get("btc_1d") or 0) <= -0.02)
                or ((r.get("btc_3d") or 0) <= -0.06)
                or ((r.get("stretch_7d") or 0) >= 0.20)
            ),
            "risk_mult": 0.5,
        },
        "G_soft_only_half": {
            "keep": always,
            "risk": lambda r: (
                (r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4)
                or ((r.get("pre_bounce_6h") or 0) >= 0.08)
                or (
                    ((r.get("pct_mega_up_15") or 0) >= 0.08 and (r.get("up_vol_share") or 0) >= 0.45)
                    or ((r.get("pct_big_up_8") or 0) >= 0.18)
                )
                or ((r.get("pct_big_down_8") or 0) >= 0.15 and (r.get("btc_1d") or 0) <= -0.02)
                or ((r.get("btc_3d") or 0) <= -0.06)
            ),
            "risk_mult": 0.5,
        },
    }

    all_results = {}
    best_lines = []

    for cfg_name, hours, lever in configs:
        print(f"\n######## {cfg_name} hours={hours} lever={lever}x SL10% ########", flush=True)
        legs, snaps_by_h = build_legs(panel, hours)
        enriched, legs_by_ts_all = enrich_sessions(panel, legs, snaps_by_h)
        enriched_by_ts = {r["ts"]: r for r in enriched}
        days = sorted({x["day"] for x in legs})
        wins = windows_from_days(days)

        print(
            f"{'strategy':28s} {'1m_end':>10} {'1m_dd':>6} {'3m_end':>10} {'3m_dd':>6} "
            f"{'6m_end':>10} {'6m_dd':>6} {'12m_end':>10} {'12m_dd':>6} {'12m_skip%':>9} {'12m_sl%':>7}",
            flush=True,
        )
        cfg_block = {}
        for sname, spec in strategies.items():
            block = {}
            for wname, keepd in wins.items():
                # rebuild by_ts for window
                wlegs = filter_legs(legs, keepd)
                by_ts = defaultdict(list)
                for x in wlegs:
                    by_ts[x["ts"]].append(x)
                # re-enrich past5 ONLY inside window? Use global enriched (causal from full history
                # is slightly optimistic for early window days; acceptable for comparison.
                # For fair window start, recompute past5 within window:
                w_enriched = [enriched_by_ts[ts] for ts in sorted(by_ts) if ts in enriched_by_ts]
                # recompute past5 within window for causality inside window
                recent_sl = []
                local = {}
                for er0 in w_enriched:
                    er = dict(er0)
                    er["past5_sl_rate"] = (sum(recent_sl[-5:]) / 5) if len(recent_sl) >= 5 else None
                    er["past5_bad_ge50"] = (
                        sum(1 for x in recent_sl[-5:] if x >= 0.5) if len(recent_sl) >= 5 else None
                    )
                    local[er["ts"]] = er
                    recent_sl.append(er0["sl_frac"])
                r = simulate(
                    by_ts,
                    local,
                    spec["keep"],
                    lever=lever,
                    risk_pred=spec["risk"],
                    risk_mult=spec["risk_mult"],
                )
                block[wname] = {k: v for k, v in r.items() if k != "sessions"}
                block[wname]["_sessions"] = r["sessions"]
            cfg_block[sname] = block
            b1, b3, b6, b12 = block["1m"], block["3m"], block["6m"], block["12m"]
            skip_pct = 100 * b12["skip"] / max(1, b12["skip"] + b12["trade"])
            print(
                f"{sname[:28]:28s} {b1['end']:10.1f} {b1['dd']:6.1f} {b3['end']:10.1f} {b3['dd']:6.1f} "
                f"{b6['end']:10.1f} {b6['dd']:6.1f} {b12['end']:10.1f} {b12['dd']:6.1f} "
                f"{skip_pct:8.1f}% {b12['sl_rate']:6.1f}%",
                flush=True,
            )
        all_results[cfg_name] = cfg_block

        # pick best by: 12m survives (end>eq0*0.5), then max 12m end, then lower dd
        ranked = []
        for sname, block in cfg_block.items():
            b12 = block["12m"]
            score = (
                1 if b12["end"] >= 250 else 0,
                b12["end"],
                -b12["dd"],
                block["3m"]["end"],
            )
            ranked.append((score, sname))
        ranked.sort(reverse=True)
        best = ranked[0][1]
        best_lines.append((cfg_name, best, cfg_block[best]["12m"]))

        # dump daily for best of this cfg
        best_sess = cfg_block[best]["12m"]["_sessions"]
        daily = daily_from_sessions(best_sess)
        csv_path = OUT_DIR / f"soft_filter_{cfg_name}_best12m_daily.csv"
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(
                f,
                fieldnames=["day", "eq_open", "day_pnl", "eq_close", "n_sl", "actions"],
            )
            w.writeheader()
            for row in daily:
                w.writerow(
                    {
                        "day": row["day"],
                        "eq_open": round(row["eq_open"], 2),
                        "day_pnl": round(row["day_pnl"], 2),
                        "eq_close": round(row.get("eq_close", row["eq_open"]), 2),
                        "n_sl": row["n_sl"],
                        "actions": "|".join(row["actions"]),
                    }
                )
        print(f"best@{cfg_name}: {best} → {csv_path.name}", flush=True)

    # clean sessions from json
    def strip(obj):
        if isinstance(obj, dict):
            return {k: strip(v) for k, v in obj.items() if k != "_sessions"}
        return obj

    out = {
        "equity0": EQ0,
        "sl": SL,
        "note": "Live-parity sizing equity*0.95/2; filters causal within each window.",
        "best_per_config": {
            cfg: {"strategy": s, "12m": {k: v for k, v in b.items() if not k.startswith("_")}}
            for cfg, s, b in best_lines
        },
        "results": strip(all_results),
    }
    out_path = OUT_DIR / "soft_filter_bt.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    # human summary txt
    txt = OUT_DIR / "soft_filter_bt.txt"
    lines = [
        "Soft-filter / risk-size backtest (compound live-parity)",
        f"eq0={EQ0} SL={SL} sizing=equity*0.95/n_win",
        "",
    ]
    for cfg_name, sname, b in best_lines:
        lines.append(
            f"[{cfg_name}] best={sname} 12m_end={b['end']} dd={b['dd']}% "
            f"min={b['min']} trade={b['trade']} skip={b['skip']} soft={b['soft']} "
            f"sl_rate={b['sl_rate']}% blew={b['blew']}"
        )
    lines.append("")
    lines.append("Full table in soft_filter_bt.json")
    txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {out_path}", flush=True)
    print(txt.read_text(encoding="utf-8"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
