# -*- coding: utf-8 -*-
"""h60 第一次进台账 11 笔：按种子+同类少亏验收。

样本：F_trades_A_bj01_sm_h60_*（oct25–sep26），与第一次换锚同一成交。
少亏：拦 pnl ≥ 不拦（触发后仅 SL10%+trail a3g05，最长 72h）。
种子：CT / 2026-10-15（设计参考；台账窗内无 CT 成交则记 seed_in_window=false）。
"""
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
from _tmp_special_exit_block_tables import (  # noqa: E402
    MAX_AHEAD_H,
    MIN,
    HOUR,
    bj,
    cf_continue,
    load_bars,
    peak_before_fire,
)

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_h60"
OUT = FLOW / "F_probe_bj01_h60_orig11_seed_similar.json"
MONTHS = (
    "oct25 nov25 dec25 jan26 feb26 mar26 apr26 may26 "
    "jun26 jul26 aug26 sep26"
).split()
SEED_SYM = "CT"
SEED_NOTE = "CT / 2026-10-15（设计参考；第一次台账窗 oct25–sep26 不含该日）"


def main() -> None:
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    rows: list[dict] = []
    seed_hits: list[dict] = []

    for lab in MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            continue
        trades = json.loads(p.read_text(encoding="utf-8"))
        for t in trades:
            if str(t.get("reason") or "") != "ct_shape":
                continue
            inst = str(t["inst"])
            sym = inst.split("-")[0]
            side = str(t.get("side") or "long")
            entry = float(t["entry_px"])
            margin = float(t["margin"])
            block_pnl = float(t["pnl"])
            em = int(t["entry_ts"])
            exit_ts = int(t["exit_ts"])
            fire_bar = (exit_ts // MIN) * MIN
            by = load_bars(ib, inst, em, em + (MAX_AHEAD_H + 8) * HOUR)
            peak0 = peak_before_fire(by, entry, side, em, fire_bar)
            cf_ret, cf_reason, cf_ts = cf_continue(by, entry, side, fire_bar, peak0)
            px_ret = float(t.get("px_ret") or 0)
            scale = block_pnl / px_ret if abs(px_ret) > 1e-12 else margin
            noblock_pnl = scale * cf_ret
            if block_pnl > noblock_pnl + 1e-9:
                tag = "saved"  # 提前拦少亏
            elif noblock_pnl > block_pnl + 1e-9:
                tag = "miskill"  # 拦不如不拦（含砍赢）
            else:
                tag = "tie"
            # 第一次脑库已知：ZEN/RAVE 不拦会 trail
            known_trail = sym in ("ZEN", "RAVE")
            row = {
                "lab": lab,
                "sym": sym,
                "side": side,
                "entry_bj": t.get("entry_bj"),
                "block_exit_bj": t.get("exit_bj"),
                "hold_h": t.get("hold_h"),
                "block_pnl": round(block_pnl, 2),
                "noblock_pnl": round(noblock_pnl, 2),
                "noblock_reason": cf_reason,
                "noblock_exit_bj": bj(cf_ts),
                "delta": round(block_pnl - noblock_pnl, 2),
                "tag": tag,
                "known_later_trail_at_promote": known_trail,
                "is_seed": sym == SEED_SYM,
            }
            rows.append(row)
            if sym == SEED_SYM:
                seed_hits.append(row)
            print(
                f"{lab} {sym:8} 拦={block_pnl:+7.1f} 不拦={noblock_pnl:+7.1f}"
                f"({cf_reason}) Δ={row['delta']:+7.1f} {tag}"
                + (" SEED" if sym == SEED_SYM else "")
                + (" known_trail" if known_trail else ""),
                flush=True,
            )

    sb = sum(r["block_pnl"] for r in rows)
    sn = sum(r["noblock_pnl"] for r in rows)
    saved = [r for r in rows if r["tag"] == "saved"]
    mis = [r for r in rows if r["tag"] == "miskill"]
    # 合格：种子在窗内命中 + 合计Δ≥0 + 无误杀（拦≥不拦）
    seed_in_window = any(r["is_seed"] for r in rows)
    pass_lose_less = (sb - sn) >= -1e-9 and len(mis) == 0
    verdict = "FAIL"
    reasons = []
    if not seed_in_window:
        reasons.append("台账窗内无种子 CT 命中（种子日在窗外）")
    if mis:
        reasons.append(
            f"误杀{len(mis)}笔（拦不如不拦）: "
            + ",".join(r["sym"] for r in mis)
        )
    if (sb - sn) < -1e-9:
        reasons.append(f"合计少亏失败 Δ={sb - sn:+.1f}")
    if seed_in_window and pass_lose_less:
        verdict = "PASS"
        reasons = ["种子命中且逐笔拦≥不拦"]

    payload = {
        "note": (
            "第一次进台账同批 11 笔；验收=种子命中+同类提前拦少亏。"
            "少亏=拦≥不拦（不拦=SL10%+trail a3g05）。"
        ),
        "tag": TAG,
        "seed": SEED_NOTE,
        "seed_in_window": seed_in_window,
        "n": len(rows),
        "n_saved": len(saved),
        "n_miskill": len(mis),
        "sum_block": round(sb, 2),
        "sum_noblock": round(sn, 2),
        "sum_delta": round(sb - sn, 2),
        "verdict": verdict,
        "fail_reasons": reasons,
        "saved_syms": [r["sym"] for r in saved],
        "miskill_syms": [r["sym"] for r in mis],
        "rows": rows,
        "seed_hits": seed_hits,
        "action_if_fail": "ct_shape_min=0 关 h60；recommend 恢复松 thr 字段仅作文档，min=0 关闭",
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("---", flush=True)
    print(
        f"n={len(rows)} saved={len(saved)} miskill={len(mis)} "
        f"Δ={payload['sum_delta']:+.1f} seed_in_window={seed_in_window} "
        f"verdict={verdict}",
        flush=True,
    )
    for r in reasons:
        print(f"  - {r}", flush=True)
    print(f"-> {OUT.name}", flush=True)


if __name__ == "__main__":
    main()
