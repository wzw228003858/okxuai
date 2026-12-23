#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Explain calendar days with no board-crush entries in backtest windows."""
from __future__ import annotations

import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402

BJ = timezone(timedelta(hours=8))
GATES = la.GATES
OUT = ROOT / "runs" / "bt_flows" / "gap_days_reason.json"


def classify_snap(s, bj_hour: int) -> dict:
    items = sorted(s.rets.items(), key=lambda x: x[1])
    dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
    day = dt.strftime("%Y-%m-%d")
    if len(items) < 8:
        return {
            "day": day,
            "hour": bj_hour,
            "reason": "universe_lt_8",
            "n_rets": len(items),
            "detail": f"rets={len(items)}<8, board skipped",
        }
    vals = list(s.rets.values())
    disp = max(vals) - min(vals)
    btc = s.rets.get("BTC-USDT-SWAP")
    top3 = items[:3]
    fails = []
    passes = []
    for inst, rr in top3:
        reasons = []
        if inst not in s.px or inst not in s.exit_px:
            reasons.append("no_path_ohlc")
        vol = s.vols.get(inst, 0.0)
        if disp < GATES["min_disp"]:
            reasons.append(f"disp<{GATES['min_disp']}({disp:.4f})")
        ar = abs(rr)
        if ar < GATES["min_abs_ret"]:
            reasons.append(f"|ret|<{GATES['min_abs_ret']}({ar:.4f})")
        if ar >= GATES["max_abs_ret"]:
            reasons.append(f"|ret|>={GATES['max_abs_ret']}({ar:.4f})")
        if vol < GATES["min_vol"]:
            reasons.append(f"vol<{GATES['min_vol']:.0f}({vol:.0f})")
        if reasons:
            fails.append({"inst": inst, "rank_ret": round(rr, 4), "why": reasons})
        else:
            passes.append(inst)
    if passes:
        return {
            "day": day,
            "hour": bj_hour,
            "reason": "would_trade",
            "n_pass": len(passes),
            "passes": passes,
            "disp": round(disp, 4),
        }
    # dominant fail reason among top3
    why_c = Counter()
    for f in fails:
        for w in f["why"]:
            why_c[w.split("(")[0]] += 1
    primary = why_c.most_common(1)[0][0] if why_c else "unknown"
    return {
        "day": day,
        "hour": bj_hour,
        "reason": f"top3_filtered:{primary}",
        "disp": round(disp, 4),
        "btc_ret": None if btc is None else round(btc, 4),
        "top3_fails": fails,
    }


def main() -> int:
    print("loading…", flush=True)
    panel = d.load_panel()
    snap_by_day_hour: dict[tuple[str, int], object] = {}
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        for s in snaps:
            dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
            snap_by_day_hour[(dt.strftime("%Y-%m-%d"), h)] = s
    print(f"snaps={len(snap_by_day_hour)}", flush=True)

    # all trade days from legs
    trade_days = set()
    legs = []
    for h in (0, 1):
        snaps = [snap_by_day_hour[(d, h)] for d, hh in snap_by_day_hour if hh == h]
        # rebuild properly
    legs = []
    for h in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        legs.extend(la.legs_topn_then_filter(snaps, h, 3, GATES))
    for x in legs:
        trade_days.add(x["day"])

    report = {"gates": GATES, "windows": {}}
    for lab, n in (("1m", 30), ("3m", 90), ("6m", 180), ("12m", 365)):
        path = ROOT / "runs" / "bt_flows" / f"daily_equity_5x_{lab}.csv"
        days = []
        with path.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                days.append(r["day"])
        start = datetime.strptime(days[0], "%Y-%m-%d")
        end = datetime.strptime(days[-1], "%Y-%m-%d")
        have = set(days)
        gaps = []
        cur = start
        while cur <= end:
            s = cur.strftime("%Y-%m-%d")
            if s not in have:
                gaps.append(s)
            cur += timedelta(days=1)

        # for 12m also note post stop
        eq_stop_gaps = []
        if lab == "12m" and days[-1] < "2026-08-09":
            # after last trade day until sample end of window intent
            pass

        classified = []
        reason_counts = Counter()
        for day in gaps:
            hour_info = []
            day_reasons = []
            for h in (0, 1):
                key = (day, h)
                if key not in snap_by_day_hour:
                    info = {
                        "day": day,
                        "hour": h,
                        "reason": "no_snap",
                        "detail": "no board snapshot (universe/vol/path incomplete)",
                    }
                else:
                    info = classify_snap(snap_by_day_hour[key], h)
                hour_info.append(info)
                day_reasons.append(info["reason"])
            # day-level primary
            if all(r == "no_snap" for r in day_reasons):
                primary = "no_snap_both_hours"
            elif all(r.startswith("top3_filtered") or r == "universe_lt_8" for r in day_reasons):
                # pick most common filter
                primary = Counter(day_reasons).most_common(1)[0][0]
            elif any(r == "would_trade" for r in day_reasons):
                primary = "BUG_would_trade_but_missing"
            else:
                primary = "+".join(sorted(set(day_reasons)))
            reason_counts[primary] += 1
            classified.append({"day": day, "primary": primary, "hours": hour_info})

        report["windows"][lab] = {
            "range": f"{days[0]}->{days[-1]}",
            "traded_days": len(days),
            "gap_days": len(gaps),
            "reason_counts": dict(reason_counts),
            "gaps": classified,
        }
        print(f"\n=== {lab} gaps={len(gaps)} ===", flush=True)
        for k, v in reason_counts.most_common():
            print(f"  {v:3d}  {k}", flush=True)
        # show a few examples per reason
        shown = set()
        for g in classified:
            if g["primary"] in shown:
                continue
            shown.add(g["primary"])
            print(f"  eg {g['day']}: {g['primary']}", flush=True)
            for h in g["hours"]:
                if h.get("top3_fails"):
                    print(f"    H{h['hour']}: disp={h.get('disp')} fails={h['top3_fails']}", flush=True)
                else:
                    print(f"    H{h['hour']}: {h.get('reason')} {h.get('detail','')}", flush=True)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
