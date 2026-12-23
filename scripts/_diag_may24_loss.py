#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]


def by_day(path: Path) -> dict:
    rows = json.loads(path.read_text(encoding="utf-8"))
    d: dict = {}
    for r in rows:
        ts = int(float(r[0]))
        dt = datetime.fromtimestamp(ts / 1000, BJ)
        if dt.year != 2024 or dt.month != 5:
            continue
        day = dt.strftime("%Y-%m-%d")
        o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
        if day not in d:
            d[day] = {"o": o, "h": h, "l": l, "c": c}
        else:
            d[day]["h"] = max(d[day]["h"], h)
            d[day]["l"] = min(d[day]["l"], l)
            d[day]["c"] = c
    return d


def load_daily(path: Path):
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    keys = list(rows[0].keys())
    # positional schema used by a6 daily csv
    return rows, keys


def main() -> None:
    bd = by_day(ROOT / "data/candles/BTC_USDT_SWAP_1H.json")
    ed = by_day(ROOT / "data/candles/ETH_USDT_SWAP_1H.json")
    path = (
        ROOT
        / "runs/bt_flows/F_flip05_sl10_ac_nochase_may24_s8_eq500_min100_A_a5g05_cs2_mfb10_may24_daily.csv"
    )
    rows, keys = load_daily(path)
    # indices: 0 day, 1 eq, 3 pnl, 8 ent, 10 trail, 11 sl, 14 flat
    print("A may24 killer days (pnl<-20) vs majors day-open->close")
    print(
        f"{'day':12} {'pnl':>8} {'eq':>8} {'ent':>4} {'tr':>3} {'sl':>3} {'flat':>4} "
        f"{'BTC%':>7} {'ETH%':>7}  tag"
    )
    killers = []
    for r in rows:
        day = r[keys[0]]
        pnl = float(r[keys[3]])
        if pnl > -15:
            continue
        b, e = bd.get(day), ed.get(day)
        br = (b["c"] / b["o"] - 1) * 100 if b else 0.0
        er = (e["c"] / e["o"] - 1) * 100 if e else 0.0
        ent = int(float(r[keys[8]]))
        trail = int(float(r[keys[10]]))
        sl = int(float(r[keys[11]]))
        flat = int(float(r[keys[14]]))
        eq = float(r[keys[1]])
        tags = []
        if sl:
            tags.append("SL")
        if trail and pnl < 0:
            tags.append("trail")
        if flat and not sl and not trail:
            tags.append("rule_flat")
        if br > 1.0:
            tags.append("BTC_up")
        if br < -1.0:
            tags.append("BTC_dn")
        if ent >= 8:
            tags.append("dense")
        tag = "+".join(tags) or "-"
        print(
            f"{day:12} {pnl:8.1f} {eq:8.1f} {ent:4d} {trail:3d} {sl:3d} {flat:4d} "
            f"{br:7.2f} {er:7.2f}  {tag}"
        )
        killers.append(pnl)

    print()
    print(f"killers sum pnl={sum(killers):.1f} / month={float(rows[-1][keys[1]])-500:.1f}")
    print(
        f"month: ent={sum(int(float(r[keys[8]])) for r in rows)} "
        f"trail={sum(int(float(r[keys[10]])) for r in rows)} "
        f"sl={sum(int(float(r[keys[11]])) for r in rows)} tp=0"
    )
    # peak to trough
    peak = max(float(r[keys[6]]) for r in rows)
    print(f"peak_eq={peak:.1f} end={float(rows[-1][keys[1]]):.1f} dd_from_peak={(1-float(rows[-1][keys[1]])/peak)*100:.1f}%")

    # full path summary every day pnl
    print("\nfull day pnl path:")
    for r in rows:
        pnl = float(r[keys[3]])
        if abs(pnl) < 5:
            continue
        print(f"  {r[keys[0]]} {pnl:+7.1f} eq={float(r[keys[1]]):.1f}")


if __name__ == "__main__":
    main()
