#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import csv
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
DAY = "2025-09-18"


def main() -> int:
    files = sorted(FLOW.glob("F_sl10_ma5_4h_thr_sticky_noot_precise1m_eq500_last1y_*_daily.csv"))
    print("=== sticky_noot", DAY, "===")
    hdr = f"{'label':28} {'pnl':>10} {'ret%':>8} {'mtm':>8} {'ent':>5} {'tp':>4} {'sl':>4} {'eod':>4}"
    print(hdr)
    for f in files:
        lab = f.name.split("last1y_")[-1].replace("_daily.csv", "")
        rows = list(csv.DictReader(f.open(encoding="utf-8-sig")))
        hit = [r for r in rows if r.get("日期") == DAY]
        if not hit:
            print(f"{lab:28} NO_ROW")
            continue
        r = hit[0]
        pnl = float(r["当日盈亏"])
        ret = float(r["当日收益率%"])
        mtm = float(r["市值权益"])
        print(
            f"{lab:28} {pnl:10.1f} {ret:8.2f} {mtm:8.1f} "
            f"{r['当日开仓']:>5} {r['当日止盈']:>4} {r['当日止损']:>4} {r['日终持仓']:>4}"
        )

    print()
    print("=== surround 09-14..09-22 ===")
    for lab in [
        "base_live",
        "ma5_thr0",
        "ma5_thr0p05pct",
        "ma5_thr0p1pct",
        "ma5_thr0p2pct",
        "ma5_thr0p5pct",
    ]:
        f = FLOW / f"F_sl10_ma5_4h_thr_sticky_noot_precise1m_eq500_last1y_{lab}_daily.csv"
        if not f.exists():
            print(lab, "missing")
            continue
        rows = list(csv.DictReader(f.open(encoding="utf-8-sig")))
        print(f"-- {lab}")
        for r in rows:
            d = r["日期"]
            if d < "2025-09-14" or d > "2025-09-22":
                continue
            mark = " <<" if d == DAY else ""
            print(
                f"  {d} pnl={float(r['当日盈亏']):+.1f} ret={float(r['当日收益率%']):+.1f}% "
                f"ent={r['当日开仓']} tp={r['当日止盈']} sl={r['当日止损']} "
                f"eod={r['日终持仓']} mtm={float(r['市值权益']):.1f}{mark}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
