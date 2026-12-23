#!/usr/bin/env python3
import json
from pathlib import Path

d = json.loads(Path(r"D:/okxuai/runs/bt_flows/gainer_rule_mine.json").read_text(encoding="utf-8"))
print("stable_n", d["stable_n"])
rows = []
for x in d["stable"]:
    b = x["windows"]
    t = b["12m"]["trade"]
    rows.append((b["12m"]["end"], t, b["12m"]["dd"], b["1m"]["end"], b["3m"]["end"], b["6m"]["end"], x["cfg"], b["12m"]))
rows.sort(reverse=True)

def show(title, xs, n=12):
    print(title, "n=", len(xs))
    for end, t, dd, e1, e3, e6, c, b12 in xs[:n]:
        print(
            f"end={end:.1f} trades={t} dd={dd} 1m={e1:.1f} 3m={e3:.1f} 6m={e6:.1f} "
            f"win={b12['win']} sl={b12['sl_rate']} | {c['strategy']} H{c['hours']} "
            f"top{c['top_n']} {c['lever']}x SL={c['sl']} cool={c['cool']} "
            f"disp>={c['min_disp']} vol>={c['min_vol']/1e6:.0f}M abs={c['abs']} "
            f"btcUp={c['skip_btc_up']} btcDn={c['skip_btc_down']}"
        )

show("--- all stable top ---", rows, 8)
show("--- trades>=20 ---", [r for r in rows if r[1] >= 20])
show("--- trades>=40 ---", [r for r in rows if r[1] >= 40])
show("--- trades>=80 ---", [r for r in rows if r[1] >= 80])
# prefer configs where 12m end differs from 1m (actually traded longer)
dyn = [r for r in rows if abs(r[0] - r[3]) > 50 and r[1] >= 20]
show("--- dynamic path trades>=20 & |12m-1m|>50 ---", dyn)
