import json
from collections import defaultdict
from pathlib import Path
p=Path(r"D:\okxuai\runs\bt_flows\F_trades_A_bj01_sm_slv06_act10p70_jan25.json")
trades=json.loads(p.read_text(encoding="utf-8"))
by=defaultdict(lambda: {"n":0,"pnl":0.0})
for t in trades:
    key=f"{t.get('reason')}|{t.get('side')}"
    by[key]["n"]+=1
    by[key]["pnl"]+=float(t.get("pnl") or 0)
print("n", len(trades))
for k,v in sorted(by.items(), key=lambda x: x[1]["pnl"]):
    print(f"{k:32} n={v['n']:3} pnl={v['pnl']:+8.1f}")
win=sum(float(t.get("pnl") or 0) for t in trades if float(t.get("pnl") or 0)>0)
lose=sum(float(t.get("pnl") or 0) for t in trades if float(t.get("pnl") or 0)<=0)
print(f"win={win:+.1f} lose={lose:+.1f} net={win+lose:+.1f}")
day=defaultdict(float)
for t in trades:
    day[str(t.get("day") or "")]+=float(t.get("pnl") or 0)
print("worst days:")
for d,p in sorted(day.items(), key=lambda x:x[1])[:6]:
    print(d, f"{p:+.1f}")
print("top losers:")
for t in sorted(trades, key=lambda x: float(x.get("pnl") or 0))[:10]:
    print(t.get("day"), t.get("side"), str(t.get("inst") or "").split("-")[0], t.get("reason"), f"{float(t.get('pnl') or 0):+.1f}")
act=[t for t in trades if "act10" in str(t.get("reason") or "")]
print("act10 n", len(act), "pnl", sum(float(t.get("pnl") or 0) for t in act))
