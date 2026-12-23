# -*- coding: utf-8 -*-
from __future__ import annotations

import csv
from pathlib import Path

FLOW = Path(r"D:\okxuai\runs\bt_flows")


def load(p: Path):
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> None:
    b = load(FLOW / "F_overnight_A_bj01_dt_hold15_apr26_daily.csv")
    n = load(FLOW / "F_overnight_A_bj01_h15_nopad_apr26_daily.csv")
    print("days", len(b), len(n))
    print("base_end", b[-1]["已实现权益"], "nopad_end", n[-1]["已实现权益"])
    prev_b = 500.0
    prev_n = 500.0
    print(
        "date beq neq d_eq bpnl npnl bent nent btr ntr bsl nsl bchk nchk flags"
    )
    fat = []
    for x, y in zip(b, n):
        d = x["日期"]
        beq = float(x["已实现权益"])
        neq = float(y["已实现权益"])
        bpnl = float(x["当日盈亏"])
        npnl = float(y["当日盈亏"])
        bent = int(float(x["当日开仓"]))
        nent = int(float(y["当日开仓"]))
        btr = int(float(x["当日移动止损"]))
        ntr = int(float(y["当日移动止损"]))
        bsl = int(float(x["当日止损"]))
        nsl = int(float(y["当日止损"]))
        bchk = round(beq - (prev_b + bpnl), 2)
        nchk = round(neq - (prev_n + npnl), 2)
        deq = round(neq - beq, 1)
        flags = []
        if abs(bchk) > 0.05 or abs(nchk) > 0.05:
            flags.append("EQ_GAP")
        if abs(npnl) > 400 or abs(bpnl) > 400:
            flags.append("FAT_DAY")
        if abs(deq) > 200:
            flags.append("DIVERGE")
        print(
            d,
            round(beq, 1),
            round(neq, 1),
            deq,
            round(bpnl, 1),
            round(npnl, 1),
            bent,
            nent,
            btr,
            ntr,
            bsl,
            nsl,
            bchk,
            nchk,
            " ".join(flags),
        )
        if "FAT_DAY" in flags or "DIVERGE" in flags:
            fat.append((d, bpnl, npnl, deq, bent, nent))
        prev_b, prev_n = beq, neq
    print(
        "sum_pnl",
        round(sum(float(x["当日盈亏"]) for x in b), 1),
        round(sum(float(y["当日盈亏"]) for y in n), 1),
    )
    print(
        "sum_enter",
        sum(int(float(x["当日开仓"])) for x in b),
        sum(int(float(y["当日开仓"])) for y in n),
    )
    print(
        "sum_trail",
        sum(int(float(x["当日移动止损"])) for x in b),
        sum(int(float(y["当日移动止损"])) for y in n),
    )
    print(
        "sum_sl",
        sum(int(float(x["当日止损"])) for x in b),
        sum(int(float(y["当日止损"])) for y in n),
    )
    print("peak", b[-1]["权益峰值"], n[-1]["权益峰值"])
    print("dd", b[-1]["累计最大回撤%"], n[-1]["累计最大回撤%"])
    print("fat/diverge days", fat)


if __name__ == "__main__":
    main()
