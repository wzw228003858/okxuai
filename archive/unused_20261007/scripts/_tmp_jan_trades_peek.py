# -*- coding: utf-8 -*-
import json
from pathlib import Path
from collections import defaultdict

p = Path(r"D:/okxuai/runs/bt_flows/F_trades_A_bj01_ps60_h1div_jan26.json")
trades = json.load(p.open(encoding="utf-8"))
# normalize fields
keys = set()
for t in trades[:3]:
    keys |= set(t.keys())
print("sample keys:", sorted(keys)[:40])

def day_of(t):
    for k in ("exit_day", "day", "bj_day", "date", "exit_ts", "t_exit", "exit_time"):
        if k in t and t[k] is not None:
            v = str(t[k])
            if len(v) >= 10 and v[4] == "-":
                return v[:10]
            # ms
            try:
                import datetime as dt
                ms = int(float(v))
                return dt.datetime.utcfromtimestamp(ms / 1000).strftime("%Y-%m-%d")
            except Exception:
                pass
    # entry
    for k in ("entry_day", "entry_ts", "t_entry", "entry_time", "open_ts"):
        if k in t and t[k] is not None:
            v = str(t[k])
            if len(v) >= 10 and v[4] == "-":
                return v[:10]
            try:
                import datetime as dt
                ms = int(float(v))
                return (dt.datetime.utcfromtimestamp(ms / 1000) + dt.timedelta(hours=8)).strftime("%Y-%m-%d")
            except Exception:
                pass
    return "?"

# print first trade
print("first trade:", {k: trades[0].get(k) for k in list(trades[0].keys())[:25]})

# group by exit day BJ
import datetime as dt

def bj_day_from_ms(ms):
    return (dt.datetime.utcfromtimestamp(int(ms) / 1000) + dt.timedelta(hours=8)).strftime("%Y-%m-%d")

# find ts fields
t0 = trades[0]
ts_keys = [k for k in t0 if "ts" in k.lower() or "time" in k.lower() or k in ("hit", "t_hit", "exit_ms", "entry_ms")]
print("ts-like", ts_keys)

def get_ms(t, *cands):
    for c in cands:
        if c in t and t[c] is not None:
            try:
                return int(float(t[c]))
            except Exception:
                pass
    return None

# bucket by BJ exit day
by = defaultdict(list)
for t in trades:
    ms = get_ms(t, "exit_ts", "t_exit", "hit_ts", "t_hit", "close_ts", "exit_ms", "hit")
    if ms is None:
        ms = get_ms(t, "entry_ts", "t_entry", "open_ts", "entry_ms")
    d = bj_day_from_ms(ms) if ms else "?"
    by[d].append(t)

for d in ["2026-01-01", "2026-01-15", "2026-01-22"]:
    xs = by.get(d, [])
    print(f"\n=== exit/hit {d} n={len(xs)} ===")
    for t in xs:
        inst = t.get("inst") or t.get("instId") or t.get("symbol")
        side = t.get("side") or t.get("pos_side") or t.get("entry_side")
        reason = t.get("reason") or t.get("exit_reason") or t.get("how")
        pnl = t.get("pnl") or t.get("pnl_u") or t.get("realized")
        ret = t.get("ret") or t.get("pnl_pct")
        print(f"  {inst} {side} {reason} pnl={pnl} ret={ret}")
