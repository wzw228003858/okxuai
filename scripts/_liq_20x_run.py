import json
import sys
from pathlib import Path

sys.path.insert(0, r"D:\okxuai\src")
sys.path.insert(0, r"D:\okxuai\scripts")
import liq_stress_10x as ls

candles = ls.load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
margin = 300.0
lever = 20.0
configs = [
    {"lookback": 24, "max_width_pct": 2.5, "step": 1.0, "max_lots": 10, "max_atr_ratio": 0.95},
    {"lookback": 24, "max_width_pct": 3.0, "step": 1.0, "max_lots": 10, "max_atr_ratio": 0.95},
    {"lookback": 24, "max_width_pct": 2.5, "step": 1.0, "max_lots": 20, "max_atr_ratio": 0.95},
    {"lookback": 24, "max_width_pct": 2.5, "step": 1.0, "max_lots": 40, "max_atr_ratio": 0.95},
    {"lookback": 48, "max_width_pct": 2.5, "step": 1.0, "max_lots": 10, "max_atr_ratio": 0.85},
    {"lookback": 24, "max_width_pct": 2.5, "step": 2.0, "max_lots": 10, "max_atr_ratio": 0.95},
    {"lookback": 24, "max_width_pct": 2.5, "step": 1.0, "max_lots": 10, "max_atr_ratio": 0.95, "break_buffer_pct": 0.0},
]
windows = [1, 3, 6, 12]
mmrs = [0.005, 0.01, 0.02]
rows = []
for cfg in configs:
    for months in windows:
        for mmr in mmrs:
            sliced = ls.slice_months(candles, months)
            kwargs = dict(cfg)
            br = kwargs.pop("break_buffer_pct", 0.02)
            r = ls.run_liq_stress(
                sliced,
                margin=margin,
                lever=lever,
                take_profit=6.0,
                mmr=mmr,
                break_buffer_pct=br,
                **kwargs,
            )
            r["window"] = f"{months}m"
            r["break_buffer_pct"] = br
            rows.append(r)
            if r["liquidated"]:
                print(
                    "LIQ",
                    r["window"],
                    "mmr",
                    mmr,
                    "lots",
                    cfg.get("max_lots"),
                    "minEq",
                    r["min_equity"],
                    r["liq_reason"],
                )

liqs = [r for r in rows if r["liquidated"]]
worst = sorted(rows, key=lambda r: r["min_equity_pct_of_margin"])[:10]
summary = {
    "margin": margin,
    "lever": 20,
    "n_tests": len(rows),
    "n_liquidated": len(liqs),
    "liquidated_cases": liqs,
    "worst_min_equity": worst,
}
out = Path(r"D:\okxuai\runs\liq_stress_20x_300u.json")
out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
print("==== SUMMARY 20X ====")
print("tests", len(rows), "liquidated", len(liqs))
w = worst[0]
print(
    "worst minEq=",
    w["min_equity"],
    "U (",
    w["min_equity_pct_of_margin"],
    "% of start) dd=",
    w["max_dd_pct"],
    "% window=",
    w["window"],
    "lots=",
    w["params"]["max_lots"],
)
print("approx wipe distance one-way full ~", round(100 / lever, 2), "pct")
print("full notional", margin * lever)
print("wrote", out)
