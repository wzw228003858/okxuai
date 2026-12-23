import json
p = json.load(open("runs/bt_flows/F_diag_bj01_bare_loser_features_sep26.json", encoding="utf-8"))
print("loser_by_reason", p["loser_by_reason"])
print("loser_by_side", p["loser_by_side"])
print("--- screens entry ---")
for s in p["skip_screens_net"]:
    if s["rule"].startswith("exit ") or s["rule"].startswith("hold"):
        continue
    print(
        f"{s['rule']}: catchL {s['catch_losers_n']}({s['catch_losers_pnl']}) "
        f"falseW {s['false_skip_n']}({s['false_skip_pnl']}) net={s['net_if_skip']}"
    )
print("--- worst 8 ---")
for w in p["worst_losers"][:8]:
    print(w)
