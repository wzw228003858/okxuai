#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Extra microstructure traces beyond breadth FOMO/panic (candle-only)."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

BJ = timezone(timedelta(hours=8))
SL = 0.10
OUT = ROOT / "runs" / "bt_flows" / "more_traces.json"
FOCUS = [
    "2025-07-10",
    "2025-07-26",
    "2025-09-10",
    "2025-09-12",
    "2025-09-18",
    "2025-09-28",
    "2025-10-12",
    "2025-10-27",
]


def avg(xs):
    return sum(xs) / len(xs) if xs else None


def nearest_row(m: dict, ts: int):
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
    if t1 is None:
        return None
    c0, c1 = float(r0[4]), float(r1[4])
    if c1 <= 0:
        return None
    return c0 / c1 - 1.0


def range_n(m, ts, hours):
    """max high / min low over prior N hours ending at ts (exclusive of future)."""
    t0, r0 = nearest_row(m, ts)
    if t0 is None:
        return None, None, None
    hi = float(r0[2])
    lo = float(r0[3])
    o = float(r0[1])
    t = t0 - (hours - 1) * 3600_000
    while t <= t0:
        row = m.get(t)
        if row:
            hi = max(hi, float(row[2]))
            lo = min(lo, float(row[3]))
        t += 3600_000
    if o <= 0 or lo <= 0:
        return None, None, None
    return hi / o - 1.0, lo / o - 1.0, (hi - lo) / o


def upper_wick_share(m, ts, hours):
    """Avg upper-wick / range over prior hours (squeeze residue)."""
    t0, _ = nearest_row(m, ts)
    if t0 is None:
        return None
    shares = []
    for i in range(hours):
        row = m.get(t0 - i * 3600_000)
        if not row:
            continue
        o, h, l, c = map(float, row[1:5])
        rng = h - l
        if rng <= 0:
            continue
        # upper wick from body top
        body_top = max(o, c)
        shares.append((h - body_top) / rng)
    return avg(shares)


def build_panel_maps(panel):
    maps = {}
    for inst, rows in panel.items():
        maps[inst] = {int(r[0]): r for r in rows}
    return maps


def session_extra(panel, hours=(0, 1)):
    maps = build_panel_maps(panel)
    legs = []
    snaps_by_h = {}
    for h in hours:
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        snaps_by_h[h] = {s.ts: s for s in snaps}
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))

    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)

    # track recent picks for re-pick
    recent_insts = []  # list of sets per session chrono
    rows = []
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0]["bj_hour"])
        snap = snaps_by_h[hour].get(ts)
        if not snap:
            continue

        # outcomes
        rets, n_sl, bounce = [], 0, []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            rets.append(max(-0.25, min(0.25, ret)))
            n_sl += int(reason == "sl")
            bounce.append(float(x["h"]) / float(x["o"]) - 1.0)
        sl_frac = n_sl / len(grp)
        sess_ret = sum(rets) / len(rets)

        # --- board structure (entry-time) ---
        alts = {k: v for k, v in snap.rets.items() if k not in ("BTC-USDT-SWAP", "ETH-USDT-SWAP")}
        av = list(alts.values())
        btc = snap.rets.get("BTC-USDT-SWAP")
        eth = snap.rets.get("ETH-USDT-SWAP")
        # sync with BTC
        if btc is not None and av:
            same = sum(1 for v in av if (v >= 0) == (btc >= 0)) / len(av)
            # correlation proxy: avg |alt - btc| vs dispersion
            mean_dev = avg([abs(v - btc) for v in av])
        else:
            same, mean_dev = None, None
        # BTC+ETH vol share (dominance)
        tot_vol = sum(snap.vols.values()) or 1.0
        btc_eth_vol = snap.vols.get("BTC-USDT-SWAP", 0) + snap.vols.get("ETH-USDT-SWAP", 0)
        # return concentration Herfindahl on |ret|
        abs_r = [abs(v) for v in av] or [1.0]
        sabs = sum(abs_r) or 1.0
        hhi = sum((x / sabs) ** 2 for x in abs_r)

        # --- leg-level pre-entry (knowable at open) ---
        stretch_3d, stretch_7d = [], []
        pre_bounce_6h, pre_bounce_24h = [], []
        pre_range_24h, pre_wick_6h = [], []
        leg_vol_rank, thin = [], []
        gap_1h = []  # open vs prior close
        # board vol ranks
        vol_items = sorted(snap.vols.items(), key=lambda x: x[1])
        vol_rank = {k: i / max(1, len(vol_items) - 1) for i, (k, _) in enumerate(vol_items)}

        for x in grp:
            inst = x["inst"]
            m = maps.get(inst) or {}
            # stretch: how much already dumped into board ret window end ≈ ts open
            # use close just before entry hour
            stretch_3d.append(ret_n(m, ts - 3600_000, 72))
            stretch_7d.append(ret_n(m, ts - 3600_000, 168))
            hb, _, _ = range_n(m, ts - 3600_000, 6)
            pre_bounce_6h.append(hb)
            hb24, lb24, rng24 = range_n(m, ts - 3600_000, 24)
            pre_bounce_24h.append(hb24)
            pre_range_24h.append(rng24)
            pre_wick_6h.append(upper_wick_share(m, ts - 3600_000, 6))
            vr = vol_rank.get(inst)
            leg_vol_rank.append(vr)
            if vr is not None:
                thin.append(int(vr <= 0.35))  # bottom 35% liquidity among board
            # gap: entry open vs previous hour close
            prev = m.get(ts - 3600_000)
            if prev and float(prev[4]) > 0:
                gap_1h.append(float(x["o"]) / float(prev[4]) - 1.0)

        # loser already mean-reverting into entry? board rank_ret very neg but pre6h bounce high
        already_bounce = []
        for x, hb in zip(grp, pre_bounce_6h):
            if hb is not None and float(x["rank_ret"]) < -0.05:
                already_bounce.append(hb)

        # re-pick vs last 1-2 sessions
        inst_set = {x["inst"] for x in grp}
        repick = 0
        if recent_insts:
            prev_union = set().union(*recent_insts[-2:])
            repick = len(inst_set & prev_union) / len(inst_set)
        recent_insts.append(inst_set)

        # first 3H adverse (outcome path — for diagnosis, not filter)
        first3_adv = []
        for x in grp:
            m = maps.get(x["inst"]) or {}
            o = float(x["o"])
            hi3 = o
            for i in range(3):
                row = m.get(ts + i * 3600_000)
                if row:
                    hi3 = max(hi3, float(row[2]))
            first3_adv.append(hi3 / o - 1.0 if o else None)

        rows.append(
            {
                "ts": ts,
                "day": day,
                "hour": hour,
                "n": len(grp),
                "sl_frac": sl_frac,
                "sess_ret": sess_ret,
                "avg_bounce": avg(bounce),  # outcome
                "max_bounce": max(bounce),
                "avg_abs_rank": avg([abs(float(x["rank_ret"])) for x in grp]),
                "btc_sync": same,
                "alt_btc_dev": mean_dev,
                "btc_eth_vol_share": btc_eth_vol / tot_vol,
                "ret_hhi": hhi,
                "btc": btc,
                "eth": eth,
                "stretch_3d": avg([v for v in stretch_3d if v is not None]),
                "stretch_7d": avg([v for v in stretch_7d if v is not None]),
                "pre_bounce_6h": avg([v for v in pre_bounce_6h if v is not None]),
                "pre_bounce_24h": avg([v for v in pre_bounce_24h if v is not None]),
                "pre_range_24h": avg([v for v in pre_range_24h if v is not None]),
                "pre_wick_6h": avg([v for v in pre_wick_6h if v is not None]),
                "leg_vol_pctile": avg([v for v in leg_vol_rank if v is not None]),
                "thin_share": avg(thin) if thin else None,
                "gap_1h": avg(gap_1h) if gap_1h else None,
                "already_bounce": avg(already_bounce) if already_bounce else None,
                "repick": repick,
                "first3_adv": avg([v for v in first3_adv if v is not None]),
                "insts": [x["inst"] for x in grp],
            }
        )
    return rows


KEYS = [
    "avg_abs_rank",
    "btc_sync",
    "alt_btc_dev",
    "btc_eth_vol_share",
    "ret_hhi",
    "stretch_3d",
    "stretch_7d",
    "pre_bounce_6h",
    "pre_bounce_24h",
    "pre_range_24h",
    "pre_wick_6h",
    "leg_vol_pctile",
    "thin_share",
    "gap_1h",
    "already_bounce",
    "repick",
    "btc",
    "eth",
    # outcome refs
    "avg_bounce",
    "first3_adv",
]


def summarize(xs, keys=KEYS):
    out = {"n": len(xs)}
    for k in keys:
        vals = [r[k] for r in xs if r.get(k) is not None]
        out[k] = round(avg(vals), 4) if vals else None
    return out


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    rows = session_extra(panel)
    print(f"sessions={len(rows)}", flush=True)

    bad = [r for r in rows if r["sl_frac"] >= 0.5]
    good = [r for r in rows if r["sl_frac"] == 0 and r["sess_ret"] > 0]
    mild = [r for r in rows if 0 < r["sl_frac"] < 0.5]

    print("\n=== BAD (sl_frac>=50%) vs GOOD (no SL & +ret) — entry-time traces ===", flush=True)
    sb, sg = summarize(bad), summarize(good)
    for k in KEYS:
        db, dg = sb.get(k), sg.get(k)
        if db is None or dg is None:
            print(f"  {k:20s} bad={db} good={dg}")
            continue
        delta = db - dg
        flag = ""
        if abs(delta) > 0.01 and k not in ("avg_bounce", "first3_adv"):
            flag = " <<" if abs(delta) >= 0.03 else " <"
        if k in ("avg_bounce", "first3_adv"):
            flag = " (outcome)"
        print(f"  {k:20s} bad={db:+.4f} good={dg:+.4f} d={delta:+.4f}{flag}", flush=True)

    # leading filters: which entry features separate?
    print("\n=== Simple avoid rules (entry-only) on 12m night board ===", flush=True)
    # rough compound like prior: equal margin not needed — session skip stats
    rules = {
        "pre_bounce_6h>=5%": lambda r: (r.get("pre_bounce_6h") or 0) >= 0.05,
        "pre_bounce_6h>=8%": lambda r: (r.get("pre_bounce_6h") or 0) >= 0.08,
        "pre_wick_6h>=0.45": lambda r: (r.get("pre_wick_6h") or 0) >= 0.45,
        "stretch_3d<=-25%": lambda r: (r.get("stretch_3d") or 0) <= -0.25,
        "stretch_3d<=-35%": lambda r: (r.get("stretch_3d") or 0) <= -0.35,
        "thin_share>=0.67": lambda r: (r.get("thin_share") or 0) >= 0.67,
        "btc_sync>=0.75": lambda r: (r.get("btc_sync") or 0) >= 0.75,
        "btc_eth_vol_share<=0.35": lambda r: (r.get("btc_eth_vol_share") or 1) <= 0.35,
        "gap_1h>=1.5%": lambda r: (r.get("gap_1h") or 0) >= 0.015,
        "repick>=0.67": lambda r: (r.get("repick") or 0) >= 0.67,
        "already_bounce>=5%": lambda r: (r.get("already_bounce") or 0) >= 0.05,
        "abs_rank>=15%": lambda r: (r.get("avg_abs_rank") or 0) >= 0.15,
        "combo: pre6h>=5% OR gap>=1.5%": lambda r: (r.get("pre_bounce_6h") or 0) >= 0.05
        or (r.get("gap_1h") or 0) >= 0.015,
        "combo: pre6h>=5% OR thin>=0.67": lambda r: (r.get("pre_bounce_6h") or 0) >= 0.05
        or (r.get("thin_share") or 0) >= 0.67,
    }

    def eval_rule(pred):
        skip = [r for r in rows if pred(r)]
        keep = [r for r in rows if not pred(r)]
        bad_skip = sum(1 for r in skip if r["sl_frac"] >= 0.5)
        bad_keep = sum(1 for r in keep if r["sl_frac"] >= 0.5)
        good_skip = sum(1 for r in skip if r["sl_frac"] == 0 and r["sess_ret"] > 0)
        # avg sess ret if keep
        return {
            "skip_n": len(skip),
            "bad_caught": bad_skip,
            "bad_total": sum(1 for r in rows if r["sl_frac"] >= 0.5),
            "bad_catch_rate": round(bad_skip / max(1, sum(1 for r in rows if r["sl_frac"] >= 0.5)), 3),
            "good_killed": good_skip,
            "good_total": sum(1 for r in rows if r["sl_frac"] == 0 and r["sess_ret"] > 0),
            "keep_avg_ret": round(avg([r["sess_ret"] for r in keep]) or 0, 4),
            "base_avg_ret": round(avg([r["sess_ret"] for r in rows]) or 0, 4),
            "keep_sl_rate": round(avg([r["sl_frac"] for r in keep]) or 0, 4),
            "base_sl_rate": round(avg([r["sl_frac"] for r in rows]) or 0, 4),
        }

    rule_stats = {}
    for name, pred in rules.items():
        st = eval_rule(pred)
        rule_stats[name] = st
        print(
            f"  {name:35s} catch_bad={st['bad_caught']}/{st['bad_total']}({st['bad_catch_rate']:.0%}) "
            f"kill_good={st['good_killed']}/{st['good_total']} "
            f"keep_ret={st['keep_avg_ret']:+.3f}(base {st['base_avg_ret']:+.3f}) "
            f"keep_sl={st['keep_sl_rate']:.2f}",
            flush=True,
        )

    print("\n=== Focus loss days — extra traces ===", flush=True)
    focus_out = []
    for day in FOCUS:
        xs = [r for r in rows if r["day"] == day]
        if not xs:
            print(f"  {day} (no session)", flush=True)
            continue
        s = summarize(xs)
        s["day"] = day
        focus_out.append(s)
        print(
            f"  {day} sl={avg([r['sl_frac'] for r in xs]):.2f} "
            f"pre6h={s['pre_bounce_6h']} wick={s['pre_wick_6h']} "
            f"stretch3d={s['stretch_3d']} thin={s['thin_share']} "
            f"gap={s['gap_1h']} sync={s['btc_sync']} "
            f"btcEthVol={s['btc_eth_vol_share']} repick={s['repick']} "
            f"first3={s['first3_adv']} bounce={s['avg_bounce']}",
            flush=True,
        )

    # separation score for entry features
    print("\n=== Separation |bad-good| (entry features only) ===", flush=True)
    seps = []
    for k in KEYS:
        if k in ("avg_bounce", "first3_adv"):
            continue
        if sb.get(k) is None or sg.get(k) is None:
            continue
        seps.append((abs(sb[k] - sg[k]), k, sb[k], sg[k]))
    seps.sort(reverse=True)
    for dlt, k, b, g in seps:
        print(f"  {k:20s} |d|={dlt:.4f}  bad={b:+.4f} good={g:+.4f}", flush=True)

    report = {
        "bad": sb,
        "good": sg,
        "mild": summarize(mild),
        "separation": [{"key": k, "abs_delta": round(d, 4), "bad": b, "good": g} for d, k, b, g in seps],
        "rules": rule_stats,
        "focus": focus_out,
        "note": "No local funding/OI history; all from 1H candles.",
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
