#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnose remaining loss streaks on s2_m10_ls5 daily CSV."""
from __future__ import annotations

import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = ROOT / "runs/bt_flows/live_s2_m10_ls5_2021now_coarse_eq500_daily.csv"
rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
keys = list(rows[0].keys())


def g(r: dict, *cs: str):
    for k in keys:
        kl = k.lower()
        for c in cs:
            if c.lower() in kl or c in k:
                return r[k]
    return None


ser = []
for r in rows:
    day = g(r, "日期", "day") or list(r.values())[0]

    def f(*cs, default=0.0):
        v = g(r, *cs)
        try:
            return float(v)
        except Exception:
            return float(default)

    ser.append(
        {
            "day": str(day),
            "pnl": f("当日盈亏", "day_pnl"),
            "ret": f("当日收益率", "day_ret"),
            "mtm": f("市值权益", "mtm"),
            "ent": int(f("当日开仓", "n_enter")),
            "tp": int(f("当日止盈", "n_tp")),
            "sl": int(f("当日止损", "n_sl")),
            "mh": int(f("当日超时", "n_maxhold")),
            "open_n": int(f("收盘持仓", "open")),
        }
    )

print("cols", keys)
print("n_days", len(ser), "loss_days", sum(1 for x in ser if x["pnl"] < 0))

streaks = []
i = 0
while i < len(ser):
    if ser[i]["pnl"] >= 0:
        i += 1
        continue
    j = i
    loss = 0.0
    ents = sls = tps = mhs = zero_ent = 0
    while j < len(ser) and ser[j]["pnl"] < 0:
        loss += ser[j]["pnl"]
        ents += ser[j]["ent"]
        sls += ser[j]["sl"]
        tps += ser[j]["tp"]
        mhs += ser[j]["mh"]
        if ser[j]["ent"] == 0:
            zero_ent += 1
        j += 1
    n = j - i
    if n >= 4:
        detail = [
            (
                ser[k]["day"],
                ser[k]["pnl"],
                ser[k]["ent"],
                ser[k]["sl"],
                ser[k]["tp"],
                ser[k]["open_n"],
                ser[k]["ret"],
            )
            for k in range(i, j)
        ]
        streaks.append(
            (
                n,
                loss,
                ser[i]["day"],
                ser[j - 1]["day"],
                ents,
                sls,
                tps,
                mhs,
                zero_ent,
                detail,
                ser[i]["mtm"],
                ser[j - 1]["mtm"],
            )
        )
    i = j

streaks.sort(reverse=True)
print(
    "n_streak>=4",
    len(streaks),
    ">=5",
    sum(1 for s in streaks if s[0] >= 5),
    ">=6",
    sum(1 for s in streaks if s[0] >= 6),
)
print("TOP detail:")
for s in streaks[:10]:
    print(
        f"{s[0]}d loss={s[1]:+.0f} {s[2]}..{s[3]} ent={s[4]} sl={s[5]} tp={s[6]} "
        f"mh={s[7]} zero_ent_days={s[8]} mtm {s[10]:.0f}->{s[11]:.0f}"
    )
    for d, pnl, ent, sl, tp, op, ret in s[9]:
        tag = "  [no-new]" if ent == 0 else ""
        print(
            f"  {d} pnl={pnl:+.1f} ret={ret:+.2f}% ent={ent} sl={sl} tp={tp} open={op}{tag}"
        )

loss_d1_5 = 0.0
loss_d6p = 0.0
days_d6p = 0
loss_on_zero_ent = 0.0
i = 0
while i < len(ser):
    if ser[i]["pnl"] >= 0:
        i += 1
        continue
    j = i
    while j < len(ser) and ser[j]["pnl"] < 0:
        idx = j - i + 1
        if idx >= 6:
            loss_d6p += ser[j]["pnl"]
            days_d6p += 1
        else:
            loss_d1_5 += ser[j]["pnl"]
        if ser[j]["ent"] == 0:
            loss_on_zero_ent += ser[j]["pnl"]
        j += 1
    i = j

print("loss streak-days1-5", round(loss_d1_5, 1))
print("loss streak-days>=6", round(loss_d6p, 1), "n", days_d6p)
print("loss on zero-enter days (any)", round(loss_on_zero_ent, 1))

# within streaks >=5, share of loss on days with ent>0 vs 0 after day 5
for thr in (5, 6):
    a = b = 0.0
    for s in streaks:
        if s[0] < thr:
            continue
        for k, row in enumerate(s[9], 1):
            if k < thr:
                continue
            pnl = row[1]
            if row[2] == 0:
                b += pnl
            else:
                a += pnl
    print(f"in streaks>={thr}: loss day>={thr} with_ent={a:.1f} no_ent={b:.1f}")

print("worst single days:")
for x in sorted(ser, key=lambda z: z["pnl"])[:8]:
    print(
        f"  {x['day']} pnl={x['pnl']:+.0f} ret={x['ret']:+.1f}% "
        f"sl={x['sl']} tp={x['tp']} ent={x['ent']} open={x['open_n']}"
    )
