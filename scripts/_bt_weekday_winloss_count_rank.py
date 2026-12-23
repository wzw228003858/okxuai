#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 weekday_rank_bj.json 生成盈亏次数排名。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "runs" / "bt_flows" / "weekday_rank_bj.json"
OUT = ROOT / "runs" / "bt_flows" / "weekday_winloss_count_rank.txt"


def main() -> int:
    d = json.loads(SRC.read_text(encoding="utf-8"))
    rows = []
    for r in d["rank_1y"]:
        wins = int(round(r["n_tr"] * r["win_pct"] / 100.0))
        losses = int(r["n_tr"] - wins)
        rows.append(
            {
                "cn": r["cn"],
                "green": r["green_days"],
                "red": r["red_days"],
                "net_day": r["green_days"] - r["red_days"],
                "day_wr": round(100.0 * r["green_days"] / r["n_days"], 1) if r["n_days"] else 0.0,
                "n_days": r["n_days"],
                "win_sess": wins,
                "loss_sess": losses,
                "net_sess": wins - losses,
                "sess_wr": r["win_pct"],
                "n_tr": r["n_tr"],
            }
        )

    header = (
        f"{'名次':>4} {'星期':4s} {'盈日':>4} {'亏日':>4} {'净日':>4} {'日胜率':>6} "
        f"{'盈会话':>6} {'亏会话':>6} {'净会话':>6} {'会话胜率':>7}"
    )

    def block(title: str, key: str, secondary: str) -> list[str]:
        lines = [f"=== {title} ===", header]
        rs = sorted(rows, key=lambda x: (-x[key], -x[secondary], -x["net_sess"]))
        for i, r in enumerate(rs, 1):
            lines.append(
                f"{i:>4d} {r['cn']:4s} {r['green']:>4d} {r['red']:>4d} {r['net_day']:>+4d} "
                f"{r['day_wr']:>5.1f}% {r['win_sess']:>6d} {r['loss_sess']:>6d} "
                f"{r['net_sess']:>+6d} {r['sess_wr']:>6.1f}%"
            )
        lines.append("")
        return lines

    w = d["window_1y"]
    lines = [
        "北京时间 周一～周日 盈亏次数排名 · 近1年固定500",
        f"窗口 {w['start']} → {w['end']}",
        "盈日/亏日=当日合计pnl>0/<0；会话=BJ00/01 单板",
        "",
    ]
    for title, key, sec in [
        ("按盈利日次数", "green", "net_day"),
        ("按净盈利日(盈日-亏日)", "net_day", "green"),
        ("按日胜率", "day_wr", "net_day"),
        ("按盈利会话次数", "win_sess", "net_sess"),
        ("按净盈利会话(盈会话-亏会话)", "net_sess", "win_sess"),
        ("按会话胜率", "sess_wr", "net_sess"),
    ]:
        lines.extend(block(title, key, sec))

    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
