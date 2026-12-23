# -*- coding: utf-8 -*-
import json
from pathlib import Path

trades = json.loads(
    Path(r"D:/okxuai/runs/bt_flows/F_trades_A_bj01_head1_sepdiag_sep26.json").read_text(
        encoding="utf-8"
    )
)
print("=== worst 15 ===")
for t in sorted(trades, key=lambda x: float(x.get("pnl") or 0))[:15]:
    print(
        t.get("day"),
        t.get("inst"),
        t.get("side"),
        t.get("reason"),
        "hold",
        t.get("hold_h"),
        "px",
        t.get("px_ret"),
        "pnl",
        t.get("pnl"),
        "in",
        t.get("entry_bj"),
        "out",
        t.get("exit_bj"),
    )
print("\n=== carry longs ===")
for t in trades:
    if t.get("reason") == "bj_carry_1h_flat" and t.get("side") == "long":
        print(
            t.get("day"),
            t.get("inst"),
            "hold",
            t.get("hold_h"),
            "px",
            t.get("px_ret"),
            "pnl",
            t.get("pnl"),
            "in",
            t.get("entry_bj"),
            "out",
            t.get("exit_bj"),
        )
print("\n=== div longs ===")
for t in trades:
    if t.get("reason") == "div_exit" and t.get("side") == "long":
        print(
            t.get("day"),
            t.get("inst"),
            "hold",
            t.get("hold_h"),
            "px",
            t.get("px_ret"),
            "pnl",
            t.get("pnl"),
            "in",
            t.get("entry_bj"),
            "out",
            t.get("exit_bj"),
        )
print("\n=== SLs ===")
for t in trades:
    if t.get("reason") == "sl":
        print(
            t.get("day"),
            t.get("inst"),
            t.get("side"),
            "hold",
            t.get("hold_h"),
            "px",
            t.get("px_ret"),
            "pnl",
            t.get("pnl"),
            "in",
            t.get("entry_bj"),
            "out",
            t.get("exit_bj"),
        )
print(
    "n long",
    sum(1 for t in trades if t.get("side") == "long"),
    "short",
    sum(1 for t in trades if t.get("side") == "short"),
)
print(
    "long pnl",
    round(sum(float(t.get("pnl") or 0) for t in trades if t.get("side") == "long"), 1),
)
print(
    "short pnl",
    round(sum(float(t.get("pnl") or 0) for t in trades if t.get("side") == "short"), 1),
)
print(
    "trail pnl",
    round(sum(float(t.get("pnl") or 0) for t in trades if t.get("reason") == "trail"), 1),
)
print(
    "loss pnl",
    round(
        sum(float(t.get("pnl") or 0) for t in trades if float(t.get("pnl") or 0) < 0),
        1,
    ),
)
