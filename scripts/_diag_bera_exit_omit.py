# -*- coding: utf-8 -*-
"""bera_exit v1 不过门 → 对照形状挖遗漏（禁止 thr 网格）。"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
SCREEN = FLOW / "F_probe_bj01_bera_exit_screen.json"
SHAPE = FLOW / "F_diag_bera_feb09_short_shape.json"
OUT = FLOW / "F_diag_bera_exit_omit_v1.json"


def main() -> None:
    d = json.loads(SCREEN.read_text(encoding="utf-8"))
    shape = json.loads(SHAPE.read_text(encoding="utf-8")) if SHAPE.is_file() else {}
    hits = d["hits"]
    saved = [h for h in hits if h["tag"] == "saved"]
    mis = [h for h in hits if h["tag"] == "miskill"]

    def bucket(xs: list[dict]) -> dict:
        holds = [h["hold_m_fire"] for h in xs]
        peaks = [h["peak_pct"] for h in xs]
        maes = [h["mae_pct"] for h in xs]
        rcs = [h["rc_pct"] for h in xs]
        holds_s = sorted(holds)
        peaks_s = sorted(peaks)
        maes_s = sorted(maes)
        rcs_s = sorted(rcs)
        n = len(xs) or 1
        return {
            "n": len(xs),
            "sum_delta": round(sum(h["delta"] for h in xs), 2),
            "by_reason": dict(Counter(h["base_reason"] for h in xs)),
            "hold_exact60": sum(1 for x in holds if x == 60),
            "hold_exact60_frac": round(sum(1 for x in holds if x == 60) / n, 3),
            "hold_p50": holds_s[len(holds_s) // 2] if holds_s else None,
            "hold_max": max(holds) if holds else None,
            "peak_p50": peaks_s[len(peaks_s) // 2] if peaks_s else None,
            "peak_mean": round(sum(peaks) / n, 3),
            "peak_eq0": sum(1 for x in peaks if x == 0),
            "peak_ge03": sum(1 for x in peaks if x >= 0.3),
            "mae_p50": maes_s[len(maes_s) // 2] if maes_s else None,
            "mae_mean": round(sum(maes) / n, 3),
            "rc_p50": rcs_s[len(rcs_s) // 2] if rcs_s else None,
            "rc_mean": round(sum(rcs) / n, 3),
            "rc_le_m3": sum(1 for x in rcs if x <= -3.0),
            "rc_le_m4": sum(1 for x in rcs if x <= -4.0),
        }

    # 误杀：基线 major_flat 小亏 / trail 赢 → 规则在 60m 就砍
    mf = [h for h in mis if h["base_reason"] == "major_flat"]
    tr = [h for h in mis if h["base_reason"] == "trail"]
    dv = [h for h in mis if "div" in str(h["base_reason"])]

    seed_hit = next((h for h in hits if "BERA" in h["inst"]), None)
    seed_final = (shape.get("final") or {}) if shape else {}
    seed_ft = (shape.get("first_touch") or {}) if shape else {}

    # 假设收紧：hold≥90 / hold≥120 / fire 时 rc≤−3 / fire 时 mae≥5 / 排除 base 会 major_flat 不可用(前视)
    # 可因果条件：hold_m / peak / mae / rc / h60
    def rescreen(pred) -> dict:
        keep = [h for h in hits if pred(h)]
        n = len(keep)
        n_mis = sum(1 for h in keep if h["tag"] == "miskill")
        n_sav = sum(1 for h in keep if h["tag"] == "saved")
        seed_ok = any("BERA" in h["inst"] for h in keep)
        rate = (n_mis / n) if n else 1.0
        return {
            "n_fire": n,
            "n_saved": n_sav,
            "n_miskill": n_mis,
            "miskill_rate": round(rate, 4),
            "seed_hit": seed_ok,
            "gate": n >= 5 and rate <= 0.20 + 1e-12 and seed_ok,
            "sum_delta": round(sum(h["delta"] for h in keep), 2),
        }

    candidates = {
        "v1_as_is": rescreen(lambda h: True),
        "hold_ge_90": rescreen(lambda h: h["hold_m_fire"] >= 90),
        "hold_ge_120": rescreen(lambda h: h["hold_m_fire"] >= 120),
        "rc_le_m3": rescreen(lambda h: h["rc_pct"] <= -3.0),
        "rc_le_m4": rescreen(lambda h: h["rc_pct"] <= -4.0),
        "mae_ge_5": rescreen(lambda h: h["mae_pct"] >= 5.0),
        "mae_ge_5_and_hold90": rescreen(
            lambda h: h["mae_pct"] >= 5.0 and h["hold_m_fire"] >= 90
        ),
        "rc_le_m3_and_hold90": rescreen(
            lambda h: h["rc_pct"] <= -3.0 and h["hold_m_fire"] >= 90
        ),
        "hold120_or_rc_m4": rescreen(
            lambda h: h["hold_m_fire"] >= 120 or h["rc_pct"] <= -4.0
        ),
        # 种子：首触 mae3% @42m，fire 实际 122m / mae3.18 / rc≈-2；峰火前仍 <0.5
        # 误杀多数 exact60 —— 要「磨」：60m 后仍红且再磨一段时间
        "hold_ge_90_rc_m2": rescreen(
            lambda h: h["hold_m_fire"] >= 90 and h["rc_pct"] <= -2.0
        ),
        "hold_ge_100": rescreen(lambda h: h["hold_m_fire"] >= 100),
        "peak_eq0_only": rescreen(lambda h: h["peak_pct"] == 0),
        "peak_lt_01": rescreen(lambda h: h["peak_pct"] < 0.1),
    }

    omit = {
        "seed_shape_notes": {
            "h60_mae_pct": seed_final.get("h60_mae_pct"),
            "final_peak_pct_late": seed_final.get("peak_pct"),
            "first_mae3": seed_ft.get("mae_3%"),
            "first_peak05": seed_ft.get("peak_0.5%"),
            "ease_after_mae3": seed_final.get("ease_after_mae3"),
            "reclaim_entry": seed_final.get("reclaim_entry"),
            "screen_fire": seed_hit,
            "note": (
                "种子首小时 mae 已≥3%，但峰 0.5% 要到 hold≈348m 才摸到；"
                "筛里 fire@122m（非 60m 整点）。"
                "ease_after_mae3=true / reclaim_entry=true 是路径后段特征，"
                "v1 规则未写「曾收复/ease」取消，也未要求 fire 晚于 60m 整点。"
            ),
        },
        "saved_vs_miskill": {
            "saved": bucket(saved),
            "miskill": bucket(mis),
            "miskill_major_flat": bucket(mf),
            "miskill_trail": bucket(tr),
            "miskill_div": bucket(dv),
        },
        "worst_miskills": sorted(mis, key=lambda h: h["delta"])[:12],
        "best_saves": sorted(saved, key=lambda h: -h["delta"])[:8],
        "paper_tighten_on_same_fires": candidates,
        "omit_findings": [
            {
                "id": "O1_exact60_vs_seed122",
                "finding": (
                    "误杀 hold_exact60 占比远高于救到；种子 fire@122m。"
                    "v1 在 hold≥60 且 rc≤−2 立刻平 → 把「60m 后仍红但随后被 major_flat/trail 救回」全砍掉。"
                ),
                "shape_fix": "require hold≥90 或 ≥120 再允许 fire（种子仍能打中 122）。",
            },
            {
                "id": "O2_major_flat_small_loss",
                "finding": (
                    f"major_flat 误杀 n={len(mf)} sumΔ={bucket(mf)['sum_delta']}："
                    "火点已深红，但基线 1–2h 内 major_flat 几乎打平；"
                    "规则无「是否曾 ease/收复到 −1% 内」取消条件。"
                ),
                "shape_fix": (
                    "可选：fire 前若收盘曾回到 rc>−1%（ease）则作废；"
                    "或要求 fire 时 mae 更深（≥5%）且 hold≥90。"
                ),
            },
            {
                "id": "O3_trail_winners",
                "finding": (
                    f"trail 误杀 n={len(tr)} sumΔ={bucket(tr)['sum_delta']}："
                    "早砍 −2% 后基线后来 trail 大赚（PUMP/JELLY 等）。"
                    "与种子「长期峰<0.5% 磨到 SL」同形表面，但这些腿后来有利方向起来了；"
                    "v1 无「摸 −2% 后再确认一段仍无收复」。"
                ),
                "shape_fix": (
                    "火点改为：首次 rc≤−2 后继续磨 ≥30–60m，且峰仍<0.5%、未收复到 −1%，再平。"
                ),
            },
            {
                "id": "O4_no_ease_cancel",
                "finding": (
                    "种子 shape 记 ease_after_mae3 / reclaim_entry；"
                    "v1 只写峰≥0.5% 作废，没收「曾收复」取消 → 误杀里大量无 ease 直冲后被 major_flat。"
                ),
                "shape_fix": "写入：自首次 mae≥3% 起，若收盘曾 rc>−1%（或曾优于 −2%）则本刀作废。",
            },
        ],
        "recommended_next_rule_draft": [
            "short only",
            "first 60m mae ≥ 3%",
            "peak always < 0.5% (cancel if ≥0.5%)",
            "自首次 mae≥3% 起，收盘若曾 rc > −1% → 作废（ease/收复）",
            "hold ≥ 90m（或 120m）",
            "首次满足 mae≥3% ∧ rc≤−2% 后，再磨 ≥30m 仍：峰<0.5%、未收复、rc≤−2% → 市价平",
        ],
    }
    OUT.write_text(json.dumps(omit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT)
    print("=== saved vs miskill ===")
    for k in ("saved", "miskill", "miskill_major_flat", "miskill_trail"):
        b = omit["saved_vs_miskill"][k]
        print(
            f"{k}: n={b['n']} sumΔ={b['sum_delta']} "
            f"exact60={b['hold_exact60']}/{b['n']} "
            f"hold_p50={b['hold_p50']} peak_p50={b['peak_p50']} "
            f"rc_p50={b['rc_p50']} reasons={b['by_reason']}"
        )
    print("=== paper tighten (same fire set filter) ===")
    for name, r in candidates.items():
        mark = " PASS" if r["gate"] else ""
        print(
            f"  {name:22} n={r['n_fire']:2} mis={r['n_miskill']:2} "
            f"rate={r['miskill_rate']:.0%} seed={r['seed_hit']} "
            f"sumΔ={r['sum_delta']:+.1f}{mark}"
        )
    print("=== omit ids ===")
    for o in omit["omit_findings"]:
        print(f"- {o['id']}: {o['finding'][:80]}...")


if __name__ == "__main__":
    main()
