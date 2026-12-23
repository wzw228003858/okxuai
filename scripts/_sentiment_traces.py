#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hunt panic / alt-FOMO traces around concentrated loss regimes."""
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

BJ = timezone(timedelta(hours=8))
OUT = ROOT / "runs" / "bt_flows" / "sentiment_traces.json"

# night board wipe cluster (from prior analysis)
REGIME = {
    "2025-07",  # partial
    "2025-09",
    "2025-10",
}
# control: strong period Aug 2025 + recent profitable window
CONTROL_MONTHS = {"2025-08", "2026-06", "2026-07"}


def quote_vol(row):
    # OKX 1H candle: ts,o,h,l,c,vol,volCcy,volCcyQuote,...
    try:
        return float(row[7] or 0)
    except Exception:
        return float(row[5] or 0) if len(row) > 5 else 0.0


def day_hour_ts(day: str, hour: int) -> int:
    dt = datetime.strptime(f"{day} {hour:02d}:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
    return int(dt.timestamp() * 1000)


def nearest_close(m: dict[int, float], ts: int):
    cur = None
    for t in sorted(m):
        if t <= ts:
            cur = t
        else:
            break
    if cur is None:
        return None, None
    return cur, m[cur]


def ret_back(m, ts, days):
    cur_t, c0 = nearest_close(m, ts)
    if cur_t is None or not c0:
        return None
    target = cur_t - days * 24 * 3600 * 1000
    prev_t, c1 = nearest_close(m, target)
    if prev_t is None or not c1:
        return None
    return c0 / c1 - 1.0


def snap_features(snaps):
    """Per-snap alt FOMO / panic proxies from cross-section."""
    rows = []
    for s in snaps:
        rets = dict(s.rets)
        if len(rets) < 8:
            continue
        dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
        day = dt.strftime("%Y-%m-%d")
        vals = list(rets.values())
        disp = max(vals) - min(vals)
        # exclude btc/eth for alt stats
        alts = {k: v for k, v in rets.items() if k not in ("BTC-USDT-SWAP", "ETH-USDT-SWAP")}
        if len(alts) < 6:
            continue
        av = list(alts.values())
        up = [x for x in av if x > 0]
        down = [x for x in av if x < 0]
        big_up = [x for x in av if x >= 0.08]
        big_down = [x for x in av if x <= -0.08]
        mega_up = [x for x in av if x >= 0.15]
        # volume concentration on winners
        vols = getattr(s, "vols", {}) or {}
        alt_vol = sum(vols.get(k, 0.0) for k in alts)
        up_vol = sum(vols.get(k, 0.0) for k, v in alts.items() if v > 0.03)
        down_vol = sum(vols.get(k, 0.0) for k, v in alts.items() if v < -0.03)
        btc = rets.get("BTC-USDT-SWAP")
        eth = rets.get("ETH-USDT-SWAP")
        # alt median vs btc (relative strength)
        alt_med = sorted(av)[len(av) // 2]
        rows.append(
            {
                "day": day,
                "hour": dt.hour,
                "n_alts": len(alts),
                "disp": disp,
                "alt_med": alt_med,
                "breadth_up": len(up) / len(av),
                "breadth_down": len(down) / len(av),
                "pct_big_up_8": len(big_up) / len(av),
                "pct_big_down_8": len(big_down) / len(av),
                "pct_mega_up_15": len(mega_up) / len(av),
                "max_alt": max(av),
                "min_alt": min(av),
                "btc": btc,
                "eth": eth,
                "alt_minus_btc": (alt_med - btc) if btc is not None else None,
                "up_vol_share": (up_vol / alt_vol) if alt_vol > 0 else None,
                "down_vol_share": (down_vol / alt_vol) if alt_vol > 0 else None,
                "alt_vol": alt_vol,
            }
        )
    return rows


def avg(xs, key):
    vals = [x[key] for x in xs if x.get(key) is not None]
    return round(sum(vals) / len(vals), 4) if vals else None


def bucket(rows, pred):
    return [r for r in rows if pred(r)]


def print_block(title, xs):
    print(f"\n=== {title} n={len(xs)} ===")
    if not xs:
        return
    keys = [
        "disp",
        "breadth_up",
        "breadth_down",
        "pct_big_up_8",
        "pct_big_down_8",
        "pct_mega_up_15",
        "max_alt",
        "min_alt",
        "alt_med",
        "btc",
        "eth",
        "alt_minus_btc",
        "up_vol_share",
        "down_vol_share",
    ]
    for k in keys:
        print(f"  {k:18s} {avg(xs, k)}")


def main() -> int:
    print("loading panel…", flush=True)
    panel = d.load_panel()

    # BTC/ETH daily-ish series at H00 for panic: sharp down days, then bounce
    btc_m = {int(r[0]): float(r[4]) for r in panel.get("BTC-USDT-SWAP", [])}
    eth_m = {int(r[0]): float(r[4]) for r in panel.get("ETH-USDT-SWAP", [])}

    print("building H00/H01/H12 snaps…", flush=True)
    all_snap_rows = []
    for h in (0, 1, 12, 13):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        all_snap_rows.extend(snap_features(snaps))

    # month buckets
    def in_months(r, months):
        return r["day"][:7] in months

    regime = bucket(all_snap_rows, lambda r: in_months(r, REGIME))
    control = bucket(all_snap_rows, lambda r: in_months(r, CONTROL_MONTHS))
    # FOMO-like days: high mega-up breadth
    fomo_days = bucket(all_snap_rows, lambda r: (r["pct_mega_up_15"] or 0) >= 0.08)
    panic_days = bucket(all_snap_rows, lambda r: (r["pct_big_down_8"] or 0) >= 0.15 and (r["btc"] or 0) < -0.02)

    print_block("REGIME months Jul/Sep/Oct 2025 (all H0/1/12/13)", regime)
    print_block("CONTROL months Aug2025 + Jun/Jul2026", control)
    print_block("FOMO snaps (mega_up>=8% of alts)", fomo_days)
    print_block("PANIC snaps (big_down>=15% & btc<-2%)", panic_days)

    # timeline around worst loss days
    focus_days = [
        "2025-07-10",
        "2025-07-26",
        "2025-09-10",
        "2025-09-12",
        "2025-09-18",
        "2025-09-28",
        "2025-10-12",
        "2025-10-27",
    ]
    print("\n=== Focus loss days: board cross-section + BTC/ETH path ===", flush=True)
    focus_report = []
    for day in focus_days:
        # prior path
        ts0 = day_hour_ts(day, 0)
        rec = {"day": day}
        for name, m in (("btc", btc_m), ("eth", eth_m)):
            rec[f"{name}_1d"] = ret_back(m, ts0, 1)
            rec[f"{name}_3d"] = ret_back(m, ts0, 3)
            rec[f"{name}_7d"] = ret_back(m, ts0, 7)
        # same-day H00 snap if any
        day_snaps = [r for r in all_snap_rows if r["day"] == day]
        if day_snaps:
            # average across hours that day
            for k in (
                "disp",
                "breadth_up",
                "pct_big_up_8",
                "pct_mega_up_15",
                "pct_big_down_8",
                "max_alt",
                "alt_minus_btc",
                "up_vol_share",
                "btc",
                "eth",
            ):
                rec[k] = avg(day_snaps, k)
            rec["hours"] = sorted({r["hour"] for r in day_snaps})
        # FOMO score / panic score
        rec["fomo_score"] = None
        rec["panic_score"] = None
        if day_snaps:
            # fomo: mega ups + up vol share + alt outperformance
            rec["fomo_score"] = round(
                (rec.get("pct_mega_up_15") or 0) * 2
                + (rec.get("pct_big_up_8") or 0)
                + max(0.0, rec.get("alt_minus_btc") or 0) * 2
                + max(0.0, (rec.get("up_vol_share") or 0.5) - 0.5),
                4,
            )
            rec["panic_score"] = round(
                (rec.get("pct_big_down_8") or 0)
                + max(0.0, -(rec.get("btc") or 0))
                + max(0.0, -(rec.get("eth") or 0))
                + max(0.0, (rec.get("breadth_down") if "breadth_down" in day_snaps[0] else 0) or 0) * 0,
                4,
            )
            # fix panic with breadth_down avg
            bd = avg(day_snaps, "breadth_down") or 0
            rec["panic_score"] = round(
                (rec.get("pct_big_down_8") or 0)
                + max(0.0, -(rec.get("btc_1d") or 0))
                + max(0.0, -(rec.get("eth_1d") or 0))
                + max(0.0, bd - 0.5),
                4,
            )
        focus_report.append(rec)
        print(
            f"{day} btc1d={rec.get('btc_1d')} btc3d={rec.get('btc_3d')} eth3d={rec.get('eth_3d')} | "
            f"disp={rec.get('disp')} bigUp8={rec.get('pct_big_up_8')} mega15={rec.get('pct_mega_up_15')} "
            f"bigDn8={rec.get('pct_big_down_8')} alt-btc={rec.get('alt_minus_btc')} "
            f"upVol={rec.get('up_vol_share')} | fomo={rec.get('fomo_score')} panic={rec.get('panic_score')}",
            flush=True,
        )

    # month aggregate FOMO/panic index
    print("\n=== Monthly alt-FOMO / panic proxies (H00 snaps only) ===", flush=True)
    h00 = [r for r in all_snap_rows if r["hour"] == 0]
    by_m = defaultdict(list)
    for r in h00:
        by_m[r["day"][:7]].append(r)
    month_rows = []
    for m in sorted(by_m):
        xs = by_m[m]
        row = {
            "month": m,
            "n": len(xs),
            "disp": avg(xs, "disp"),
            "pct_mega_up_15": avg(xs, "pct_mega_up_15"),
            "pct_big_up_8": avg(xs, "pct_big_up_8"),
            "pct_big_down_8": avg(xs, "pct_big_down_8"),
            "breadth_up": avg(xs, "breadth_up"),
            "alt_minus_btc": avg(xs, "alt_minus_btc"),
            "up_vol_share": avg(xs, "up_vol_share"),
            "btc": avg(xs, "btc"),
            "eth": avg(xs, "eth"),
        }
        # composite
        row["fomo_idx"] = round(
            (row["pct_mega_up_15"] or 0) * 3
            + (row["pct_big_up_8"] or 0)
            + max(0.0, row["alt_minus_btc"] or 0) * 2
            + max(0.0, (row["up_vol_share"] or 0.5) - 0.45),
            4,
        )
        row["panic_idx"] = round(
            (row["pct_big_down_8"] or 0) * 2
            + max(0.0, -(row["btc"] or 0)) * 2
            + max(0.0, 0.55 - (row["breadth_up"] or 0.5)),
            4,
        )
        month_rows.append(row)
        mark = " <<REGIME" if m in REGIME else (" <<CTRL" if m in CONTROL_MONTHS else "")
        print(
            f"{m} fomo={row['fomo_idx']:.3f} panic={row['panic_idx']:.3f} "
            f"mega15={row['pct_mega_up_15']} bigUp={row['pct_big_up_8']} bigDn={row['pct_big_down_8']} "
            f"alt-btc={row['alt_minus_btc']} upVol={row['up_vol_share']} "
            f"btc={row['btc']}{mark}",
            flush=True,
        )

    # leading signal: FOMO elevated BEFORE loss days?
    print("\n=== 3 days BEFORE focus loss days (lead) ===", flush=True)
    lead_rows = []
    for day in focus_days:
        dt = datetime.strptime(day, "%Y-%m-%d")
        prev_days = [(dt - timedelta(days=i)).strftime("%Y-%m-%d") for i in (1, 2, 3)]
        prev = [r for r in h00 if r["day"] in prev_days]
        if not prev:
            continue
        rec = {
            "loss_day": day,
            "lead_fomo": round(
                (avg(prev, "pct_mega_up_15") or 0) * 3
                + (avg(prev, "pct_big_up_8") or 0)
                + max(0.0, avg(prev, "alt_minus_btc") or 0) * 2,
                4,
            ),
            "lead_panic": round(
                (avg(prev, "pct_big_down_8") or 0) * 2 + max(0.0, -(avg(prev, "btc") or 0)) * 2,
                4,
            ),
            "lead_mega15": avg(prev, "pct_mega_up_15"),
            "lead_big_down": avg(prev, "pct_big_down_8"),
            "lead_btc": avg(prev, "btc"),
            "lead_alt_minus_btc": avg(prev, "alt_minus_btc"),
        }
        lead_rows.append(rec)
        print(rec, flush=True)

    # compare lead fomo on loss days vs random other days
    other_days = sorted({r["day"] for r in h00 if r["day"][:7] in CONTROL_MONTHS})
    ctrl_leads = []
    for day in other_days[::3][:30]:
        dt = datetime.strptime(day, "%Y-%m-%d")
        prev_days = [(dt - timedelta(days=i)).strftime("%Y-%m-%d") for i in (1, 2, 3)]
        prev = [r for r in h00 if r["day"] in prev_days]
        if len(prev) < 2:
            continue
        ctrl_leads.append(
            (avg(prev, "pct_mega_up_15") or 0) * 3
            + (avg(prev, "pct_big_up_8") or 0)
            + max(0.0, avg(prev, "alt_minus_btc") or 0) * 2
        )
    loss_leads = [x["lead_fomo"] for x in lead_rows]
    loss_avg = sum(loss_leads) / len(loss_leads) if loss_leads else float("nan")
    ctrl_avg = sum(ctrl_leads) / len(ctrl_leads) if ctrl_leads else float("nan")
    print(f"\nLead FOMO avg: loss_days={loss_avg:.3f} control={ctrl_avg:.3f}", flush=True)

    report = {
        "regime_vs_control": {
            "regime": {k: avg(regime, k) for k in regime[0]} if regime else {},
            "control": {k: avg(control, k) for k in control[0]} if control else {},
        },
        "focus_days": focus_report,
        "monthly": month_rows,
        "lead_before_loss": lead_rows,
        "lead_fomo_avg_loss": round(sum(loss_leads) / len(loss_leads), 4) if loss_leads else None,
        "lead_fomo_avg_control": round(sum(ctrl_leads) / len(ctrl_leads), 4) if ctrl_leads else None,
    }
    # clean non-serializable
    for block in (report["regime_vs_control"]["regime"], report["regime_vs_control"]["control"]):
        block.pop("day", None)
        block.pop("hour", None)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
