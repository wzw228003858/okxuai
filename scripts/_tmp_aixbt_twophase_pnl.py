# -*- coding: utf-8 -*-
"""If fire at twophase rebreak only: block vs base for the 11."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402
from _tmp_aixbt_twophase import analyze, bj_ms  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_aave"
HOUR, MIN = 3_600_000, 60_000
BLOCK = json.loads(
    (FLOW / "F_probe_bj01_aixbt_block_vs_base_11.json").read_text(encoding="utf-8")
)
SCREEN = json.loads(
    (FLOW / "F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(encoding="utf-8")
)


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    rows = []
    for r in BLOCK["rows"]:
        hit = next(
            h
            for h in SCREEN["all_hits"]
            if h["lab"] == r["lab"]
            and h["sym"] == r["sym"]
            and int(h.get("fire_hold_m") or 0) == r["fire_hold_m"]
        )
        trades = json.loads(
            (FLOW / f"F_trades_{TAG}_{r['lab']}.json").read_text(encoding="utf-8")
        )
        t = next(
            x
            for x in trades
            if x.get("inst") == hit["inst"]
            and x.get("entry_bj") == hit["entry_bj"]
            and str(x.get("side")) == "short"
        )
        entry = float(t["entry_px"])
        em = int(t["entry_ts"]) if t.get("entry_ts") else bj_ms(str(t["entry_bj"]))
        exit_ms = int(t["exit_ts"]) if t.get("exit_ts") else bj_ms(str(t["exit_bj"]))
        a = analyze(ib, hit["inst"], entry, em, exit_ms)
        if not a.get("twophase") or a.get("rebreak") is None:
            rows.append(
                {
                    **r,
                    "twophase": False,
                    "rebreak": a.get("rebreak"),
                    "block2": None,
                    "delta2": None,
                    "note": "no_twophase_skip",
                }
            )
            continue
        # fire at rebreak minute close
        re_h = int(a["rebreak"])
        fire_bar = (em // MIN) * MIN + (re_h - 1) * MIN
        href = (fire_bar // HOUR) * HOUR
        chunk = ib._hour_rows(hit["inst"], "1m", int(href), fetch=True) or []
        close = None
        for row in chunk:
            if int(float(row[0])) == fire_bar:
                close = float(row[4])
                break
        if not close:
            rows.append({**r, "twophase": True, "note": "no_close"})
            continue
        px_ret = float(t.get("px_ret") or ((entry - float(t["exit_px"])) / entry))
        base_pnl = float(t["pnl"])
        fire_ret = (entry - close) / entry
        scale = base_pnl / px_ret if abs(px_ret) > 1e-12 else float(t["margin"])
        block2 = scale * fire_ret
        # peak_fav cancel?
        peak_ok = float(a.get("peak_fav_pct") or 0) < 0.5
        rows.append(
            {
                "lab": r["lab"],
                "sym": r["sym"],
                "base_pnl": round(base_pnl, 2),
                "old_block": r["block_pnl"],
                "old_delta": r["delta"],
                "rebreak": re_h,
                "block2": round(block2, 2),
                "delta2": round(block2 - base_pnl, 2),
                "peak_fav_pct": a.get("peak_fav_pct"),
                "peak_ok": peak_ok,
                "tag": r["tag"],
                "base_reason": r["base_reason"],
                "twophase": True,
            }
        )

    fired = [x for x in rows if x.get("block2") is not None and x.get("peak_ok", True)]
    print(
        f"twophase fires={len(fired)}  "
        f"不拦={sum(x['base_pnl'] for x in fired):+.1f}  "
        f"拦={sum(x['block2'] for x in fired):+.1f}  "
        f"Δ={sum(x['delta2'] for x in fired):+.1f}"
    )
    print(f"{'lab':6} {'sym':10} {'rebr':>4} {'不拦':>8} {'拦':>8} {'Δ':>7} peak% tag")
    for x in rows:
        if x.get("block2") is None:
            print(
                f"{x['lab']:6} {x['sym']:10} {'—':>4} {x['base_pnl']:+8.1f} "
                f"{'skip':>8} {'':>7}  — {x.get('note')} {x.get('base_reason','')}"
            )
            continue
        print(
            f"{x['lab']:6} {x['sym']:10} {x['rebreak']:4} "
            f"{x['base_pnl']:+8.1f} {x['block2']:+8.1f} {x['delta2']:+7.1f} "
            f"{x.get('peak_fav_pct')} {x['tag'][:4]} {x['base_reason']}"
        )


if __name__ == "__main__":
    main()
