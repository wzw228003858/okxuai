#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Check live A vs A-star; live C vs C-star t03_a7g15. APIs must differ."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dotenv import dotenv_values  # noqa: E402
from okxuai.live_board_crush import config_from_recommend  # noqa: E402

A_PLAN = {
    "day_flow_mode": "hedge_day_open",
    "day_flow_btc_thr": 0.01,
    "majors_ref": "both",
    "trail_arm": 0.05,
    "trail_gap": 0.01,
    "max_slots": 8,
    "max_hold_sec": 0.0,
    "max_margin_usdt": 0.0,
    "lever": 5.0,
    "sl_pct": 0.10,
    "tp_pct": 0.0,
    "board_rank_h": 6,
    "short_sl_board_cool_bj_day": True,
    "flat_all_bj_open": False,
    "flat_loss_bj_open": False,
    "flat_bj_carry_1h": True,
    "flat_short_on_major_up": True,
    "major_reclaim_day_open": True,
    "major_flat_min_btc": 0.008,
    "major_flat_only_if_flow_long": False,
    "major_flat_short_cool_h": 2.0,
    "consec_sl_cap": 2,
    "consec_sl_cool_sec": 3600.0,
    "consec_sl_flat": True,
    "daily_sl_cap": 0,
    "daily_loss_frac": 0.0,
    "hedge_flip_free_slots": 4,
    "day_pnl_regime": True,
    "day_regime_tight_block_entry": True,
    "day_regime_red_thr": 0.01,
    "day_regime_recover_thr": 0.005,
    "day_green_trail_arm": 0.03,
    "day_green_trail_gap": 0.01,
    "div_exit_thr": 0.015,
    "div_entry_thr": 0.015,
    "div_lookback_h": 2.0,
}

# BT b-loop base + t03_a7g15 overlay
C_PLAN = {
    "day_flow_mode": "hedge_day_open",
    "day_flow_btc_thr": 0.003,
    "majors_ref": "both",
    "trail_arm": 0.05,
    "trail_gap": 0.015,
    "trail_wide_if_acct_green": True,
    "max_slots": 8,
    "max_hold_sec": 0.0,
    "max_margin_usdt": 0.0,
    "lever": 5.0,
    "sl_pct": 0.10,
    "tp_pct": 0.0,
    "board_rank_h": 6,
    "short_sl_board_cool_bj_day": True,
    "flat_all_bj_open": False,
    "flat_loss_bj_open": False,
    "flat_bj_carry_1h": True,
    "flat_short_on_major_up": True,
    "major_reclaim_day_open": True,
    "major_flat_min_btc": 0.0,
    "major_flat_only_if_flow_long": True,
    "major_flat_short_cool_h": 2.0,
    "consec_sl_cap": 0,
    "consec_sl_enabled": False,
    "daily_sl_cap": 0,
    "daily_loss_frac": 0.0,
    "hedge_flip_free_slots": 4,
    "day_pnl_regime": True,
    "day_regime_tight_block_entry": True,
    "day_regime_red_thr": 0.003,
    "day_regime_recover_thr": 0.0015,
    "day_green_trail_arm": 0.07,
    "day_green_trail_gap": 0.015,
    "div_exit_thr": 0.02,
    "div_lookback_h": 2.0,
}

REC = {
    "A": "recommend_F_A_a5g05_cs2_mfb10.json",
    "C": "recommend_F_C_t03_a7g15.json",
}
PLANS = {"A": A_PLAN, "C": C_PLAN}


def _cfg(book: str):
    os.environ["BOARD_RECOMMEND"] = str(ROOT / "runs" / REC[book])
    return config_from_recommend(account_id=book, book_id=book, max_margin_usdt=0.0)


def _check(book: str, cfg, plan: dict) -> list[str]:
    bad = []
    for k, want in plan.items():
        got = getattr(cfg, k, None)
        if isinstance(want, float):
            try:
                if abs(float(got) - float(want)) > 1e-12:
                    bad.append(f"{book}.{k}: got={got} want={want}")
            except Exception:
                bad.append(f"{book}.{k}: got={got} want={want}")
        elif got != want:
            bad.append(f"{book}.{k}: got={got} want={want}")
    return bad


def _key(path: Path) -> str:
    if not path.exists():
        return ""
    v = dict(dotenv_values(path))
    return str(v.get("OKX_LIVE_API_KEY") or v.get("OKX_API_KEY") or "").strip()


def main() -> int:
    print("=== live A vs a5g05_cs2_mfb10 | live C vs t03_a7g15 ===")
    errs: list[str] = []
    for book, plan in PLANS.items():
        rec = ROOT / "runs" / REC[book]
        if not rec.exists():
            errs.append(f"missing {rec}")
            continue
        raw = json.loads(rec.read_text(encoding="utf-8"))
        if raw.get("book") != book:
            errs.append(f"{book} recommend.book={raw.get('book')}")
        cfg = _cfg(book)
        bad = _check(book, cfg, plan)
        errs.extend(bad)
        print(
            f"[{book}] {rec.name} mode={cfg.day_flow_mode} thr={cfg.day_flow_btc_thr} "
            f"trail={cfg.trail_arm}/{cfg.trail_gap} tight={cfg.day_regime_tight_block_entry} "
            f"mff={cfg.major_flat_only_if_flow_long} cs={cfg.consec_sl_cap} "
            f"{'OK' if not bad else 'FAIL'}"
        )

    ka, kc = _key(ROOT / "accounts" / "A.env"), _key(ROOT / "accounts" / "C.env")
    print(f"[env] A_key={bool(ka)} C_key={bool(kc)}")
    if ka and kc and ka == kc:
        errs.append("API_COLLISION: A and C share OKX_API_KEY")
    elif ka and not kc:
        print("OK API: A filled; C empty (fill separately)")
    elif ka and kc:
        print("OK API: A and C differ")

    if errs:
        print("--- MISMATCHES ---")
        for e in errs:
            print(" ", e)
        return 2 if any("API" in e for e in errs) else 1
    print("PASS: A==A-star, C==t03_a7g15, APIs separated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
