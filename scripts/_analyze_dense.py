import json
from pathlib import Path

full = json.loads(Path(r"D:\okxuai\runs\backtest_1m_dense_full.json").read_text(encoding="utf-8"))
for w, rows in full.items():
    pos = [r for r in rows if r["ret_pct"] > 0]
    rows_sorted = sorted(rows, key=lambda r: r["ret_pct"], reverse=True)[:8]
    print("====", w, "n", len(rows), "profitable", len(pos))
    show = pos[:8] if pos else rows_sorted
    for r in show:
        p = r["params"]
        hours = max(r.get("hours") or 1, 1)
        print(
            f"  ret={r['ret_pct']:.3f}% dd={r['max_dd_pct']:.2f}% "
            f"fph={r['fills']/hours:.1f} lb={p['lookback_bars']} "
            f"band={p['range_band']} g={p['grid_num']} lev={p['lever']} "
            f"fee={r['fee_paid']:.2f}"
        )

# find absolute best density among least-loss
all_rows = []
for w, rows in full.items():
    for r in rows:
        r2 = dict(r)
        r2["w"] = w
        all_rows.append(r2)
best = max(all_rows, key=lambda r: r["ret_pct"])
print("GLOBAL_BEST_RET", best["w"], best["ret_pct"], best["params"])
