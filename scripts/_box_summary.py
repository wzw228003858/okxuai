import json
from pathlib import Path

s = json.loads(Path(r"D:\okxuai\runs\box_swing_1H_summary.json").read_text(encoding="utf-8"))
print("REC", json.dumps(s["cross_window"]["recommendation"], indent=2))
print("--- top8 ---")
for x in s["cross_window"]["top10"][:8]:
    p = x["params"]
    print(
        f"ret={x['avg_ret_pct']:.1f}% dd={x['avg_max_dd_pct']:.1f}% min={x['min_ret_pct']:.1f}% "
        f"lb={p['lookback']} w={p['max_width_pct']} zone={p['entry_zone']} "
        f"lev={p['lever']} atr={p['max_atr_ratio']}"
    )
# prefer 2x for safer deploy
two = [x for x in s["cross_window"]["top10"] if x["params"]["lever"] == 2.0]
one = [x for x in s["cross_window"]["top10"] if x["params"]["lever"] == 1.0]
pick = two[0] if two else (one[0] if one else s["cross_window"]["recommendation"])
pick["note"] = "preferred_deploy_2x_or_best_available"
Path(r"D:\okxuai\runs\recommend_box_swing.json").write_text(
    json.dumps(pick, indent=2), encoding="utf-8"
)
print("DEPLOY", json.dumps(pick, indent=2))
for w, b in s["windows"].items():
    x = b["best_score"]
    p = x["params"]
    print(
        w,
        f"ret={x['ret_pct']}% dd={x['max_dd_pct']}% trades={x['trades']} "
        f"boxes={x['boxes_seen']} lev={p['lever']} lb={p['lookback']}",
    )
