# -*- coding: utf-8 -*-
"""11 hits (dump>=5 fire>=80 no max): 拦 vs 不拦 PnL."""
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
SCREEN = FLOW / "F_probe_bj01_aixbt_exit_aaveseed_screen.json"
OUT = FLOW / "F_probe_bj01_aixbt_block_vs_base_11.json"
TAG = "A_bj01_sm_slv06_aave"
MIN = 60_000
HOUR = 3_600_000


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp() * 1000
    )


def main() -> None:
    all_hits = json.loads(SCREEN.read_text(encoding="utf-8"))["all_hits"]
    hits = [
        h
        for h in all_hits
        if int(h.get("dump_hold_m") or 0) >= 5
        and int(h.get("fire_hold_m") or 0) >= 80
    ]
    hits.sort(key=lambda h: int(h.get("fire_hold_m") or 0))
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    rows: list[dict] = []

    for h in hits:
        lab = h["lab"]
        inst = h["inst"]
        ebj = h["entry_bj"]
        trades = json.loads(
            (FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8")
        )
        t = next(
            x
            for x in trades
            if x.get("inst") == inst
            and x.get("entry_bj") == ebj
            and str(x.get("side")) == "short"
        )
        entry = float(t["entry_px"])
        margin = float(t["margin"])
        base_pnl = float(t["pnl"])
        exit_px = float(t["exit_px"])
        px_ret = float(t.get("px_ret") or ((entry - exit_px) / entry))

        fire_end = bj_ms(h["aixbt_fire_bj"])
        fire_bar = (fire_end - 59_999) // MIN * MIN
        href = (fire_bar // HOUR) * HOUR
        chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        close = None
        for r in chunk:
            if int(float(r[0])) == fire_bar:
                close = float(r[4])
                break
        if close is None or close <= 0:
            print("NO CLOSE", lab, inst, h["aixbt_fire_bj"], flush=True)
            continue

        # short: + when price down
        fire_ret = (entry - close) / entry
        scale = base_pnl / px_ret if abs(px_ret) > 1e-12 else margin
        block_pnl = scale * fire_ret
        f = int(h.get("fire_hold_m") or 0)
        rows.append(
            {
                "lab": lab,
                "sym": h["sym"],
                "dump_hold_m": h.get("dump_hold_m"),
                "fire_hold_m": f,
                "after_120": f > 120,
                "entry_bj": ebj,
                "aixbt_fire_bj": h["aixbt_fire_bj"],
                "base_exit_bj": t.get("exit_bj"),
                "base_reason": h["base_reason"],
                "tag": h["tag"],
                "base_pnl": round(base_pnl, 2),
                "block_pnl": round(block_pnl, 2),
                "delta": round(block_pnl - base_pnl, 2),
                "fire_ret_pct": round(fire_ret * 100, 3),
                "base_px_ret_pct": round(px_ret * 100, 3),
            }
        )

    sum_base = sum(r["base_pnl"] for r in rows)
    sum_block = sum(r["block_pnl"] for r in rows)
    in120 = [r for r in rows if not r["after_120"]]
    late = [r for r in rows if r["after_120"]]
    payload = {
        "note": (
            "aixbt dump>=5 fire>=80 无上限 11 笔：不拦=基线 pnl；"
            "拦=触发分钟收盘按 short px_ret 比例折算。"
        ),
        "n": len(rows),
        "n_miskill": sum(1 for r in rows if r["tag"] == "miskill"),
        "sum_no_block": round(sum_base, 2),
        "sum_block": round(sum_block, 2),
        "sum_delta": round(sum_block - sum_base, 2),
        "in120_sum_no_block": round(sum(r["base_pnl"] for r in in120), 2),
        "in120_sum_block": round(sum(r["block_pnl"] for r in in120), 2),
        "late_sum_no_block": round(sum(r["base_pnl"] for r in late), 2),
        "late_sum_block": round(sum(r["block_pnl"] for r in late), 2),
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"n={len(rows)} miskill={payload['n_miskill']}\n"
        f"全部  不拦={sum_base:+.1f}  拦={sum_block:+.1f}  Δ={sum_block-sum_base:+.1f}\n"
        f"≤120  不拦={payload['in120_sum_no_block']:+.1f}  "
        f"拦={payload['in120_sum_block']:+.1f}\n"
        f">120  不拦={payload['late_sum_no_block']:+.1f}  "
        f"拦={payload['late_sum_block']:+.1f}",
        flush=True,
    )
    print(
        f"{'lab':6} {'sym':10} {'f':>4} {'不拦':>8} {'拦':>8} {'Δ':>7} tag base",
        flush=True,
    )
    for r in rows:
        mark = " <<" if r["after_120"] else ""
        print(
            f"{r['lab']:6} {r['sym']:10} {r['fire_hold_m']:4} "
            f"{r['base_pnl']:+8.1f} {r['block_pnl']:+8.1f} {r['delta']:+7.1f} "
            f"{r['tag']:16} {r['base_reason']}{mark}",
            flush=True,
        )
    print(f"-> {OUT.name}", flush=True)


if __name__ == "__main__":
    main()
