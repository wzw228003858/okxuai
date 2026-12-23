# -*- coding: utf-8 -*-
from __future__ import annotations

import csv
from pathlib import Path

FLOW = Path(r"D:\okxuai\runs\bt_flows")
ME = {
    "jan26": "2026-01-31",
    "feb26": "2026-02-28",
    "mar26": "2026-03-31",
    "apr26": "2026-04-30",
    "may26": "2026-05-31",
    "jun26": "2026-06-30",
    "jul26": "2026-07-31",
    "aug26": "2026-08-31",
    "sep26": "2026-09-30",
}
D20 = "A_bj01_dom_d20"
P1X = "A_bj01_p1x_base"
DD6 = "A_bj01_dd6_dd6b"


def load(tag: str, lab: str) -> list[dict]:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> None:
    print("=== complete + vs d20/p1x ===")
    for lab in ME:
        for tag, name in ((D20, "d20"), (P1X, "p1x"), (DD6, "dd6b")):
            rows = load(tag, lab)
            last = rows[-1] if rows else {}
            end = last.get("日期")
            ok = str(end or "") == ME[lab]
            print(
                lab,
                name,
                "n",
                len(rows),
                "end",
                end,
                "eq",
                last.get("已实现权益"),
                "OK",
                ok,
            )
        a = load(D20, lab)
        b = load(P1X, lab)
        same_p1x = len(a) == len(b) and all(
            (x.get("日期"), x.get("已实现权益"))
            == (y.get("日期"), y.get("已实现权益"))
            for x, y in zip(a, b)
        )
        print("  d20==p1x", same_p1x)
        c = load(DD6, lab)
        div = None
        for x, y in zip(a, c):
            if x.get("已实现权益") != y.get("已实现权益") or x.get("当日盈亏") != y.get(
                "当日盈亏"
            ):
                div = (
                    x.get("日期"),
                    "d20eq",
                    x.get("已实现权益"),
                    "dd6eq",
                    y.get("已实现权益"),
                    "pnl",
                    x.get("当日盈亏"),
                    y.get("当日盈亏"),
                    "ent",
                    x.get("当日开仓"),
                    y.get("当日开仓"),
                )
                break
        print("  first_div", div)
        bya = {r["日期"]: r for r in a}
        byc = {r["日期"]: r for r in c}
        big = []
        for d, r in byc.items():
            if d not in bya:
                continue
            pa = float(bya[d].get("当日盈亏") or 0)
            pc = float(r.get("当日盈亏") or 0)
            if abs(pc - pa) >= 80:
                big.append(
                    (
                        d,
                        round(pa, 1),
                        round(pc, 1),
                        round(pc - pa, 1),
                        "ent",
                        bya[d].get("当日开仓"),
                        r.get("当日开仓"),
                        "sl",
                        bya[d].get("当日止损"),
                        r.get("当日止损"),
                        "tr",
                        bya[d].get("当日移动止损"),
                        r.get("当日移动止损"),
                    )
                )
        print("  big_days", len(big))
        for row in big[:10]:
            print("   ", row)


if __name__ == "__main__":
    main()
