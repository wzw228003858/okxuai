# -*- coding: utf-8 -*-
from __future__ import annotations

import re
from pathlib import Path

log = Path(r"D:\okxuai\runs\live_board_D.log")
day = "2026-10-18"
CT = 1.0  # TIA-USDT-SWAP: margin≈sz*entry/5 ⇒ ctVal=1

# sz → account (from margin match)
acct_by_sz = {
    1696.0: "D_czd",
    1230.0: "D_dl",
    5510.0: "D_wl",
    1199.0: "D_ry",
    4045.0: "D_wzwzh",
}

fills: dict[str, dict] = {}
pat = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d+)\s+\[INFO\]\s+(.*)$"
)
for line in log.open(encoding="utf-8", errors="replace"):
    if not line.startswith(day):
        continue
    m = pat.match(line)
    if not m:
        continue
    msg = m.group(3)
    if msg.startswith("SHORT TIA-USDT-SWAP"):
        mm = re.search(r"sz=([0-9.]+) entry=([0-9.eE+-]+)", msg)
        if not mm:
            continue
        sz, entry = float(mm.group(1)), float(mm.group(2))
        key = min(acct_by_sz, key=lambda k: abs(k - sz))
        if abs(key - sz) < 1:
            fills[acct_by_sz[key]] = {
                "sz": sz,
                "entry": entry,
                "open_t": m.group(1)[11:],
            }

# exit last from trail through floor lines (order: czd first, then 4)
exits = {
    "D_czd": {"t": "05:35:03", "last": 0.6647},
    "D_wl": {"t": "06:48:20", "last": 0.6468},
    "D_dl": {"t": "06:48:20", "last": 0.6468},
    "D_wzwzh": {"t": "06:48:20", "last": 0.6468},
    "D_ry": {"t": "06:48:20", "last": 0.6468},
}

# Prefer 1m close near exit as more reliable than suspicious 0.6647
# 05:35 c=0.6402; 06:48 c=0.6455; log last 06:48=0.6468
alt_exit = {"D_czd": 0.6402, "D_wl": 0.6468, "D_dl": 0.6468, "D_wzwzh": 0.6468, "D_ry": 0.6468}

eq_snaps: list[tuple[str, str, int, float]] = []
tick_re = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*tick book=D account=(D_\w+) "
    r"action=\S+ open=(\d+) eq=([0-9.]+)"
)
for line in log.open(encoding="utf-8", errors="replace"):
    if not line.startswith(day):
        continue
    m = tick_re.match(line)
    if m:
        eq_snaps.append(
            (m.group(1)[11:], m.group(2), int(m.group(3)), float(m.group(4)))
        )


def nearest_eq(acct: str, t: str, *, before: bool) -> tuple | None:
    rows = [e for e in eq_snaps if e[1] == acct]
    if before:
        cand = [e for e in rows if e[0] < t]
        return cand[-1] if cand else None
    cand = [e for e in rows if e[0] >= t]
    return cand[0] if cand else None


print("TIA short PnL (gross ≈ (entry-exit)*sz*ctVal, ctVal=1; fee not subtracted)")
print()
rows = []
for acct in ["D_czd", "D_dl", "D_wl", "D_ry", "D_wzwzh"]:
    f = fills[acct]
    ex_log = exits[acct]["last"]
    ex_1m = alt_exit[acct]
    entry, sz = f["entry"], f["sz"]
    pnl_log = (entry - ex_log) * sz * CT
    pnl_1m = (entry - ex_1m) * sz * CT
    t = exits[acct]["t"]
    pre = nearest_eq(acct, t, before=True)
    post = nearest_eq(acct, t, before=False)
    eq_d = (post[3] - pre[3]) if pre and post else None
    rows.append((acct, pnl_log, pnl_1m, eq_d, entry, sz, t, ex_log, ex_1m, pre, post))
    print(f"{acct}  exit@{t}  sz={sz:.0f}  entry={entry:.6f}")
    print(f"  用日志 last={ex_log}: 毛利约 {pnl_log:+.2f}U")
    print(f"  用1m/更可信价 {ex_1m}: 毛利约 {pnl_1m:+.2f}U")
    if pre and post:
        print(
            f"  账户权益 tick: {pre[0]} eq={pre[3]:.2f} → {post[0]} eq={post[3]:.2f}  "
            f"Δeq={post[3]-pre[3]:+.2f} (含其它仓浮盈)"
        )
    print()

print("--- 汇总（建议看「可信价」；05:35 日志 last=0.6647 明显偏离当时1m）---")
print(f"{'账号':<10} {'出场':<10} {'可信毛利':>10} {'日志last毛利':>12} {'Δeq(混)':>10}")
for acct, pnl_log, pnl_1m, eq_d, *_ in rows:
    t = exits[acct]["t"]
    ed = f"{eq_d:+.2f}" if eq_d is not None else "-"
    print(f"{acct:<10} {t:<10} {pnl_1m:>+10.2f} {pnl_log:>+12.2f} {ed:>10}")

early = next(r for r in rows if r[0] == "D_czd")
late = [r for r in rows if r[0] != "D_czd"]
print()
print(f"先平 D_czd 可信毛利: {early[2]:+.2f}U")
print(f"晚平四号合计可信毛利: {sum(r[2] for r in late):+.2f}U")
print(f"晚平四号各自: " + ", ".join(f"{r[0]}={r[2]:+.2f}" for r in late))
