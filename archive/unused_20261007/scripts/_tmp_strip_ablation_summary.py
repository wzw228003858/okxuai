# -*- coding: utf-8 -*-
"""Summarize strip ablation CSVs into probe JSON."""
from __future__ import annotations

import csv
import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_strip_ablation_jan_sep26.json"
MONTHS = [
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]
TAGS = {
    "bare": "A_bj01_strip_bare",
    "head1": "A_bj01_strip_head1",
    "ps60": "A_bj01_strip_ps60",
    "full": "A_bj01_ps60_h1div",
}
MONTH_END = {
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


def last_eq(tag: str, lab: str) -> tuple[float, float, str]:
    p = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    last = None
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    assert last
    return (
        float(last["已实现权益"]),
        float(last.get("累计最大回撤%") or 0),
        str(last.get("日期") or ""),
    )


def main() -> None:
    got: dict = {}
    sums = {k: 0.0 for k in TAGS}
    print(
        f"{'month':8}{'bare':>10}{'head1':>10}{'ps60':>10}{'full':>10}"
        f"{'d_head':>10}{'d_ps60':>10}{'d_h1':>10}"
    )
    for lab in MONTHS:
        eqs: dict[str, float] = {}
        row: dict = {}
        for name, tag in TAGS.items():
            eq, dd, end = last_eq(tag, lab)
            eqs[name] = eq
            sums[name] += eq
            row[name] = {
                "eq": round(eq, 1),
                "dd": round(dd, 2),
                "end": end,
                "complete": end == MONTH_END[lab],
                "early_stop": end != MONTH_END[lab],
                "tag": tag,
            }
        dh = eqs["head1"] - eqs["bare"]
        dp = eqs["ps60"] - eqs["head1"]
        d1 = eqs["full"] - eqs["ps60"]
        got[lab] = {
            **row,
            "delta_head1": round(dh, 1),
            "delta_ps60": round(dp, 1),
            "delta_h1div": round(d1, 1),
        }
        print(
            f"{lab:8}{eqs['bare']:10.1f}{eqs['head1']:10.1f}"
            f"{eqs['ps60']:10.1f}{eqs['full']:10.1f}"
            f"{dh:10.1f}{dp:10.1f}{d1:10.1f}"
        )
    print(
        f"{'SUM':8}{sums['bare']:10.1f}{sums['head1']:10.1f}"
        f"{sums['ps60']:10.1f}{sums['full']:10.1f}"
        f"{sums['head1'] - sums['bare']:10.1f}"
        f"{sums['ps60'] - sums['head1']:10.1f}"
        f"{sums['full'] - sums['ps60']:10.1f}"
    )
    payload = {
        "as_of": "2026-10-02",
        "note": "clean-engine strip bare→head1→ps60→h1div after trail peak fix; jan early-stop=wipe",
        "hold_gate": "1m",
        "knives": list(TAGS),
        "tags": TAGS,
        "months": got,
        "sum": {k: round(v, 1) for k, v in sums.items()},
        "sum_delta": {
            "head1_vs_bare": round(sums["head1"] - sums["bare"], 1),
            "ps60_vs_head1": round(sums["ps60"] - sums["head1"], 1),
            "h1div_vs_ps60": round(sums["full"] - sums["ps60"], 1),
            "full_vs_bare": round(sums["full"] - sums["bare"], 1),
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT)
    print("sum_delta", payload["sum_delta"])


if __name__ == "__main__":
    main()
