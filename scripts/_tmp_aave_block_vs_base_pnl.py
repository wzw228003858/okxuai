# -*- coding: utf-8 -*-
"""Compare 拦(aave fire close) vs 不拦(baseline exit) PnL on soft8 hits."""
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

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
TIGHT = FLOW / "F_probe_bj01_aave_exit_wifseed_screen_tight.json"
OUT = FLOW / "F_probe_bj01_aave_block_vs_base_pnl.json"
MIN = 60_000
HOUR = 3_600_000


def bj_ms(s: str) -> int:
    dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
    return int(dt.timestamp() * 1000)


def main() -> None:
    tight = json.loads(TIGHT.read_text(encoding="utf-8"))
    hits = tight["all_hits"]
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    rows: list[dict] = []

    for h in hits:
        lab = h["lab"]
        inst = h["inst"]
        ebj = h["entry_bj"]
        trades = json.loads(
            (FLOW / f"F_trades_A_bj01_sm_slv06_wifseed_{lab}.json").read_text(
                encoding="utf-8"
            )
        )
        t = next(
            x
            for x in trades
            if x.get("inst") == inst
            and x.get("entry_bj") == ebj
            and str(x.get("side")) == "long"
        )
        entry = float(t["entry_px"])
        margin = float(t["margin"])
        base_pnl = float(t["pnl"])
        exit_px = float(t["exit_px"])
        px_ret = float(t.get("px_ret") or (exit_px / entry - 1.0))

        fire_end = bj_ms(h["aave_fire_bj"])
        fire_bar = (fire_end - 59_999) // MIN * MIN
        href = (fire_bar // HOUR) * HOUR
        chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        close = None
        for r in chunk:
            if int(float(r[0])) == fire_bar:
                close = float(r[4])
                break
        if close is None or close <= 0:
            print("NO CLOSE", lab, inst, h["aave_fire_bj"], flush=True)
            continue

        fire_ret = close / entry - 1.0
        scale = base_pnl / px_ret if abs(px_ret) > 1e-12 else margin
        fire_pnl = scale * fire_ret
        rows.append(
            {
                "lab": lab,
                "inst": inst,
                "sym": inst.split("-")[0],
                "entry_bj": ebj,
                "aave_fire_bj": h["aave_fire_bj"],
                "base_exit_bj": h["base_exit_bj"],
                "base_reason": h["base_reason"],
                "tag": h["tag"],
                "rc_pct": h["rc_pct"],
                "margin": round(margin, 2),
                "base_pnl": round(base_pnl, 2),
                "block_pnl": round(fire_pnl, 2),
                "delta": round(fire_pnl - base_pnl, 2),
                "fire_ret_pct": round(fire_ret * 100, 3),
                "base_px_ret_pct": round(px_ret * 100, 3),
                "scale_vs_margin": round(scale / margin, 4) if margin else None,
            }
        )

    sum_base = sum(r["base_pnl"] for r in rows)
    sum_block = sum(r["block_pnl"] for r in rows)
    payload = {
        "note": (
            "soft8 aave hits: 不拦=基线出场 pnl；拦=触发分钟收盘价按同笔 "
            "pnl/px_ret 比例折算。MISKILL=0。"
        ),
        "n": len(rows),
        "n_miskill": sum(1 for r in rows if r["tag"] == "MISKILL"),
        "sum_no_block": round(sum_base, 2),
        "sum_block": round(sum_block, 2),
        "sum_delta_block_minus_noblock": round(sum_block - sum_base, 2),
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"miskill={payload['n_miskill']} n={len(rows)}\n"
        f"不拦 sum={sum_base:.2f}\n"
        f"拦   sum={sum_block:.2f}\n"
        f"Δ(拦-不拦)={sum_block - sum_base:.2f}",
        flush=True,
    )
    for r in rows:
        print(
            f"  {r['lab']:5s} {r['sym']:8s} {r['base_reason']:12s} "
            f"不拦={r['base_pnl']:+8.2f} 拦={r['block_pnl']:+8.2f} "
            f"Δ={r['delta']:+7.2f}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
