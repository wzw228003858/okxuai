#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Find common features of concentrated loss regimes; test avoid filters."""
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
EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
OUT = ROOT / "runs" / "bt_flows" / "loss_regime_analysis.json"


def build_legs(panel, hours=(0, 1)):
    legs = []
    for h in hours:
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, la.GATES))
    return legs


def session_rows(legs):
    """Per-session features + outcome (path-independent equal margin for feature study)."""
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    rows = []
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        day = grp[0]["day"]
        hour = int(grp[0].get("bj_hour") or 0)
        # entry features (known at open)
        abs_ranks = [abs(float(x["rank_ret"])) for x in grp]
        vols = [float(x["vol"]) for x in grp]
        disps = [float(x["dispersion"]) for x in grp]
        # outcomes
        rets = []
        n_sl = 0
        bounce = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
            bounce.append(float(x["h"]) / float(x["o"]) - 1.0)
        # equal-weight session ret (avg leg ret)
        sess_ret = sum(rets) / len(rets)
        rows.append(
            {
                "ts": ts,
                "day": day,
                "hour": hour,
                "n": len(grp),
                "n_sl": n_sl,
                "sl_frac": n_sl / len(grp),
                "sess_ret": sess_ret,
                "avg_abs_rank": sum(abs_ranks) / len(abs_ranks),
                "min_abs_rank": min(abs_ranks),
                "max_abs_rank": max(abs_ranks),
                "avg_vol": sum(vols) / len(vols),
                "min_vol": min(vols),
                "disp": sum(disps) / len(disps),
                "avg_bounce": sum(bounce) / len(bounce),
                "max_bounce": max(bounce),
                "insts": [x["inst"] for x in grp],
            }
        )
    return rows


def btc_eth_context(panel, day: str, hour: int):
    """Prior 1d/3d/7d BTC&ETH returns ending at board hour (approx from 1H closes)."""
    out = {}
    for inst, key in (("BTC-USDT-SWAP", "btc"), ("ETH-USDT-SWAP", "eth")):
        rows = panel.get(inst) or []
        # map ts->close
        m = {int(r[0]): float(r[4]) for r in rows}
        # target ts: day hour BJ
        dt = datetime.strptime(f"{day} {hour:02d}:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
        ts = int(dt.timestamp() * 1000)
        # find nearest existing <= ts
        keys = sorted(m)
        # binary-ish
        cur = None
        for t in keys:
            if t <= ts:
                cur = t
            else:
                break
        if cur is None:
            out[f"{key}_1d"] = None
            out[f"{key}_3d"] = None
            out[f"{key}_7d"] = None
            continue
        c0 = m[cur]

        def ret_back(days):
            target = cur - days * 24 * 3600 * 1000
            prev = None
            for t in keys:
                if t <= target:
                    prev = t
                else:
                    break
            if prev is None or m[prev] <= 0:
                return None
            return c0 / m[prev] - 1.0

        out[f"{key}_1d"] = ret_back(1)
        out[f"{key}_3d"] = ret_back(3)
        out[f"{key}_7d"] = ret_back(7)
    return out


def enrich(rows, panel):
    out = []
    # rolling 5-session SL rate / avg bounce (past only)
    recent_sl = []
    recent_ret = []
    for r in rows:
        ctx = btc_eth_context(panel, r["day"], r["hour"])
        past_sl_rate = (sum(recent_sl[-10:]) / len(recent_sl[-10:])) if recent_sl else None
        past5_sl = (sum(recent_sl[-5:]) / len(recent_sl[-5:])) if len(recent_sl) >= 5 else None
        past5_ret = (sum(recent_ret[-5:]) / 5) if len(recent_ret) >= 5 else None
        # breadth: how many of last 5 sessions had sl_frac>=0.5
        past5_bad = None
        if len(recent_sl) >= 5:
            # store sl_frac in parallel
            pass
        er = {
            **r,
            **ctx,
            "past10_sl_rate": past_sl_rate,
            "past5_sl_rate": past5_sl,
            "past5_avg_sess_ret": past5_ret,
        }
        out.append(er)
        recent_sl.append(r["sl_frac"])
        recent_ret.append(r["sess_ret"])
    # second pass for past5_bad_sessions
    sl_fracs = [r["sl_frac"] for r in rows]
    for i, er in enumerate(out):
        if i >= 5:
            window = sl_fracs[i - 5 : i]
            er["past5_bad_ge50"] = sum(1 for x in window if x >= 0.5)
            er["past5_any_full_sl"] = sum(1 for x in window if x >= 0.99)
        else:
            er["past5_bad_ge50"] = None
            er["past5_any_full_sl"] = None
    return out


def summarize(label, xs):
    if not xs:
        return {"n": 0}
    def avg(key):
        vals = [x[key] for x in xs if x.get(key) is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    return {
        "n": len(xs),
        "avg_sess_ret": avg("sess_ret"),
        "avg_sl_frac": avg("sl_frac"),
        "avg_abs_rank": avg("avg_abs_rank"),
        "avg_vol": avg("avg_vol"),
        "avg_disp": avg("disp"),
        "avg_bounce": avg("avg_bounce"),
        "btc_1d": avg("btc_1d"),
        "btc_3d": avg("btc_3d"),
        "btc_7d": avg("btc_7d"),
        "eth_1d": avg("eth_1d"),
        "eth_3d": avg("eth_3d"),
        "past5_sl_rate": avg("past5_sl_rate"),
        "past10_sl_rate": avg("past10_sl_rate"),
        "past5_avg_sess_ret": avg("past5_avg_sess_ret"),
        "pct_sl_frac_ge_0.5": round(
            100 * sum(1 for x in xs if x["sl_frac"] >= 0.5) / len(xs), 1
        ),
    }


def simulate_filtered(legs, keep_pred, panel_rows_by_ts):
    """Compound sim; skip sessions where keep_pred(enriched_row) is False."""
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    n_sess = n_skip = n_sl = 0
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        er = panel_rows_by_ts.get(ts)
        if er is None or not keep_pred(er):
            n_skip += 1
            continue
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC / float(N_WIN)
        margin = budget / len(grp)
        pnl = 0.0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * LEVER
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
        eq += pnl
        n_sess += 1
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        if eq <= 0:
            eq = 0.0
            break
    return {
        "end": round(eq, 1),
        "pnl": round(eq - EQ0, 1),
        "ret": round((eq - EQ0) / EQ0 * 100, 1),
        "dd": round(max_dd, 1),
        "min": round(min_eq, 1),
        "sess": n_sess,
        "skip": n_skip,
        "sl": n_sl,
    }


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    legs = build_legs(panel, (0, 1))
    rows = enrich(session_rows(legs), panel)
    by_ts = {r["ts"]: r for r in rows}

    # define loss regime by calendar (from prior analysis) + by outcome
    regime_days = {
        d
        for d in (
            # night wipe cluster
            *[f"2025-07-{i:02d}" for i in range(6, 32)],
            *[f"2025-09-{i:02d}" for i in range(1, 31)],
            *[f"2025-10-{i:02d}" for i in range(1, 28)],
        )
    }
    # tighter: days where session chg badly - use outcome labels
    bad_out = [r for r in rows if r["sess_ret"] <= -0.08 or r["sl_frac"] >= 0.5]
    good_out = [r for r in rows if r["sess_ret"] > 0 and r["sl_frac"] == 0]
    in_regime = [r for r in rows if r["day"] in regime_days]
    out_regime = [r for r in rows if r["day"] not in regime_days]

    print("\n=== Feature means: BAD outcome vs GOOD outcome ===", flush=True)
    sb, sg = summarize("bad", bad_out), summarize("good", good_out)
    for k in sb:
        if k == "n":
            print(f"n bad={sb['n']} good={sg['n']}")
            continue
        print(f"{k:22s}  bad={sb[k]}  good={sg[k]}")

    print("\n=== Feature means: Jul/Sep/Oct-2025 regime vs other ===", flush=True)
    sr, so = summarize("regime", in_regime), summarize("other", out_regime)
    for k in sr:
        if k == "n":
            print(f"n regime={sr['n']} other={so['n']}")
            continue
        print(f"{k:22s}  regime={sr[k]}  other={so[k]}")

    # candidate avoid rules (pre-trade / past-only)
    filters = {
        "baseline": lambda r: True,
        "skip_if_past5_sl_rate>=0.4": lambda r: not (
            r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4
        ),
        "skip_if_past5_sl_rate>=0.5": lambda r: not (
            r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.5
        ),
        "skip_if_past5_bad_ge2": lambda r: not (
            r.get("past5_bad_ge50") is not None and r["past5_bad_ge50"] >= 2
        ),
        "skip_if_past5_avg_ret<=-3%": lambda r: not (
            r.get("past5_avg_sess_ret") is not None and r["past5_avg_sess_ret"] <= -0.03
        ),
        "skip_if_btc_3d>+5%": lambda r: not (
            r.get("btc_3d") is not None and r["btc_3d"] > 0.05
        ),
        "skip_if_btc_3d>+3%": lambda r: not (
            r.get("btc_3d") is not None and r["btc_3d"] > 0.03
        ),
        "skip_if_btc_1d>+2%": lambda r: not (
            r.get("btc_1d") is not None and r["btc_1d"] > 0.02
        ),
        "skip_if_eth_3d>+8%": lambda r: not (
            r.get("eth_3d") is not None and r["eth_3d"] > 0.08
        ),
        "skip_if_avg_abs_rank<8%": lambda r: r["avg_abs_rank"] >= 0.08,
        "skip_if_min_vol<40M": lambda r: r["min_vol"] >= 40e6,
        "combo_past5sl>=0.4 OR btc3d>+5%": lambda r: not (
            (r.get("past5_sl_rate") is not None and r["past5_sl_rate"] >= 0.4)
            or (r.get("btc_3d") is not None and r["btc_3d"] > 0.05)
        ),
        "combo_past5bad>=2 OR btc3d>+3%": lambda r: not (
            (r.get("past5_bad_ge50") is not None and r["past5_bad_ge50"] >= 2)
            or (r.get("btc_3d") is not None and r["btc_3d"] > 0.03)
        ),
    }

    days = sorted({x["day"] for x in legs})
    windows = {
        "full": set(days),
        "3m": set(days[-90:] if len(days) > 90 else days),
        "6m": set(days[-180:] if len(days) > 180 else days),
        "12m": set(days[-365:] if len(days) > 365 else days),
    }

    print("\n=== Avoid-filter backtests (5x SL10% H00+01) ===", flush=True)
    print(
        f"{'filter':40s} {'full_end':>10} {'full_dd':>7} {'3m_end':>10} {'6m_end':>10} "
        f"{'12m_end':>10} {'12m_dd':>7} {'skip%':>6}",
        flush=True,
    )
    results = {}
    for name, pred in filters.items():
        block = {}
        for wname, keepd in windows.items():
            wlegs = [x for x in legs if x["day"] in keepd]
            # filter enriched by ts belonging to wlegs
            # simulate with skips
            r = simulate_filtered(wlegs, pred, by_ts)
            block[wname] = r
        results[name] = block
        # skip rate on full
        total = len(rows)
        skipped = sum(1 for r in rows if not pred(r))
        print(
            f"{name[:40]:40s} {block['full']['end']:10.1f} {block['full']['dd']:7.1f} "
            f"{block['3m']['end']:10.1f} {block['6m']['end']:10.1f} "
            f"{block['12m']['end']:10.1f} {block['12m']['dd']:7.1f} "
            f"{100*skipped/total:5.1f}%",
            flush=True,
        )

    # how many regime bad sessions each filter would skip
    print("\n=== Regime coverage: % of Jul/Sep/Oct sessions skipped ===", flush=True)
    for name, pred in filters.items():
        if name == "baseline":
            continue
        reg = [r for r in rows if r["day"] in regime_days]
        sk = sum(1 for r in reg if not pred(r))
        # also % of bad outcomes skipped outside
        bad = [r for r in rows if r["sess_ret"] <= -0.08]
        sk_bad = sum(1 for r in bad if not pred(r))
        good = [r for r in rows if r["sess_ret"] > 0]
        sk_good = sum(1 for r in good if not pred(r))
        print(
            f"{name[:40]:40s} regime_skip={100*sk/len(reg):5.1f}% "
            f"bad_skip={100*sk_bad/len(bad):5.1f}% good_skip={100*sk_good/len(good):5.1f}%",
            flush=True,
        )

    report = {
        "bad_vs_good": {"bad": sb, "good": sg},
        "regime_vs_other": {"regime": sr, "other": so},
        "filters": results,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
