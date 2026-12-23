#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strategy B — insurance book concurrent with Strategy A.

B must be a **new, A-independent strategy** (may *reference* A's failure modes,
never clone A's day_flow / thr / tight stack). Shared code is only the fill
engine (`simulate_6slot`); side selection must not be hedge_day_open±thr.

Goals (2026-09-22+):

  - A-win months: B may flat/slight loss; eq>=500 NOT required.
  - A-loss crash months: B_eq > A_eq (HELP). Full cover = STRONG only.
  - Desync valued; crash SYNC = fake insurance.
  - thr03 / hedge_day_open / tight_block family = **A-family** (not B, not live C).
  - Legacy t03 paper numbers may sit on C ledger as REF only.
  - B primary modes: hour_board / long_losers / both_sides / ma5 / hour_btc /
    green-long-losers — long-seeking insurance, not A-knob antifalse.
  - Live target: A/B/C = three independent programs.

Both books seed EQ0. Compound eq*0.95/8. Full USDT-SWAP.
"""
from __future__ import annotations

import csv
import gc
import json
import os
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ["BT_MIN_EQ"] = os.environ.get("BT_MIN_EQ") or "200"
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
LEVER = float(bt.LEVER)
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 200)
# Intra-run ruin + month-end floor: equity < FAIL_EQ → fail / early-elim.
FAIL_EQ = float(os.environ.get("BT_FAIL_EQ") or 200)
_cpu = os.cpu_count() or 8
WORKERS = int(os.environ.get("BT_WORKERS") or min(8, max(2, _cpu - 2)))
# Any single failing month (crash SYNC / earn COST / error) → skip later months.
EARLY_ELIM = str(os.environ.get("BT_EARLY_ELIM") or "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
# C-lift: month-end strictly below C star (t03_a7g15) → elim + skip later months.
# Default on for c_t03* rounds; override with BT_ELIM_BELOW_C=0/1.
_ELIM_BELOW_C_DEFAULT = "1" if str(os.environ.get("BT_ROUND") or "").startswith("c_t03") else "0"
ELIM_BELOW_C = str(
    os.environ.get("BT_ELIM_BELOW_C") or _ELIM_BELOW_C_DEFAULT
).strip().lower() not in {"0", "false", "no", "off"}
REC_PATH = ROOT / "runs" / "recommend_F_flip05_trail.json"
FLOW = ROOT / "runs" / "bt_flows"
DAILY_RESET_COOL = True
ROUND = str(os.environ.get("BT_ROUND") or "b1")
TAG = f"F_stratB_{ROUND}_s8_eq{int(EQ0)}_min{int(MIN_EQ)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
LOG = FLOW / f"{TAG}.log"

# A month ends (stars a5g05_cs2_mfb10) → B insurance contrast
A_EQ = {
    "feb26": float(os.environ.get("BT_A_FEB_EQ") or 3717.3),
    "mar26": float(os.environ.get("BT_A_MAR_EQ") or 548.6),
    "apr26": float(os.environ.get("BT_A_APR_EQ") or 545.6),
    "jun26": float(os.environ.get("BT_A_JUN_EQ") or 152.84),
    "aug26": float(os.environ.get("BT_A_AUG_EQ") or 336.6),  # A 亏月
}
# A+C combined PnL (each seed 500): (A−500)+(C−500). Negative = 合亏月.
# Sources: A=a5g05_cs2_mfb10, C=t03_a7g15 ledgers. Priority: may24/apr25/sep24/feb24.
AC_COMBO_PNL = {
    "may24": -641.5,  # A206.9 + C151.6
    "apr25": -488.0,  # A308.0 + C204.0
    "sep24": -428.7,  # A334.8 + C236.5
    "feb24": -323.8,  # A346.6 + C329.6
    "aug25": -209.1,  # A475.1 + C315.8
    "aug26": -204.8,  # A336.6 + C458.6
    "may26": -185.7,  # A243.5 + C570.8
    "nov24": -184.8,  # A617.5 + C197.7
    "jul25": -122.2,  # A513.8 + C364.0
    "apr26": -116.1,  # A545.6 + C338.3
    "mar26": -38.7,  # A548.6 + C412.7
}
# Gate mode: ac_combo = cover A+C 合亏 (2026-09-23+); a_crash = legacy B>A on jun/aug.
GATE_MODE = str(os.environ.get("BT_GATE_MODE") or "ac_combo").strip().lower()
AC_LOSS_MONTHS = tuple(
    k for k, v in AC_COMBO_PNL.items() if v < -1e-9
)
# C paper star t03_a7g15 (F_C_STARS_LEDGER) — lift must not lose vs this month-end
C_STAR_EQ = {
    "jan25": 457.0,
    "feb25": 2058.0,
    "mar25": 982.2,
    "apr25": 204.0,
    "may25": 671.2,
    "jun25": 951.2,
    "jul25": 364.0,
    "aug25": 315.8,
    "sep25": 593.0,
    "oct25": 3480.9,
    "nov25": 600.4,
    "dec25": 431.0,
    "jan26": 657.9,
    "feb26": 7923.7,
    "mar26": 412.7,
    "apr26": 338.3,
    "jun26": 944.5,
    "jul26": 756.7,
    "aug26": 458.6,
}
A_JUN_EQ = A_EQ["jun26"]
A_JUN_LOSS = EQ0 - A_JUN_EQ  # ≈347.16
# STRONG reference only (legacy full cover) — not hard PASS
JUN_STRONG = float(os.environ.get("BT_JUN_CUT") or (EQ0 + A_JUN_LOSS))  # ≈847.2
AUG_STRONG = float(os.environ.get("BT_AUG_CUT") or (EQ0 + (EQ0 - A_EQ["aug26"])))
BE_CUT = float(os.environ.get("BT_BE_CUT") or EQ0)  # optional badge
DRAG_SOFT = float(os.environ.get("BT_DRAG_SOFT") or 150.0)
DRAG_HARD = float(os.environ.get("BT_DRAG_HARD") or 250.0)
CRASH_MONTHS = ("jun26", "aug26")
WIN_MONTHS = ("feb26", "mar26", "apr26")
# aliases for older pack comments
JUN_CUT = JUN_STRONG
AUG_CUT = AUG_STRONG
FEB_CUT = BE_CUT
MAR_CUT = BE_CUT
APR_CUT = BE_CUT
MAR_SOFT = MAR_CUT
APR_SOFT = APR_CUT

WINDOWS_ALL = [
    ("jan24", "2024-01-01", "2024-02-01"),
    ("feb24", "2024-02-01", "2024-03-01"),
    ("mar24", "2024-03-01", "2024-04-01"),
    ("apr24", "2024-04-01", "2024-05-01"),
    ("may24", "2024-05-01", "2024-06-01"),
    ("jun24", "2024-06-01", "2024-07-01"),
    ("jul24", "2024-07-01", "2024-08-01"),
    ("aug24", "2024-08-01", "2024-09-01"),
    ("sep24", "2024-09-01", "2024-10-01"),
    ("oct24", "2024-10-01", "2024-11-01"),
    ("nov24", "2024-11-01", "2024-12-01"),
    ("dec24", "2024-12-01", "2025-01-01"),
    ("jan25", "2025-01-01", "2025-02-01"),
    ("feb25", "2025-02-01", "2025-03-01"),
    ("mar25", "2025-03-01", "2025-04-01"),
    ("apr25", "2025-04-01", "2025-05-01"),
    ("may25", "2025-05-01", "2025-06-01"),
    ("jun25", "2025-06-01", "2025-07-01"),
    ("jul25", "2025-07-01", "2025-08-01"),
    ("aug25", "2025-08-01", "2025-09-01"),
    ("sep25", "2025-09-01", "2025-10-01"),
    ("oct25", "2025-10-01", "2025-11-01"),
    ("nov25", "2025-11-01", "2025-12-01"),
    ("dec25", "2025-12-01", "2026-01-01"),
    ("jan26", "2026-01-01", "2026-02-01"),
    ("feb26", "2026-02-01", "2026-03-01"),
    ("mar26", "2026-03-01", "2026-04-01"),
    ("apr26", "2026-04-01", "2026-05-01"),
    ("may26", "2026-05-01", "2026-06-01"),
    ("jun26", "2026-06-01", "2026-07-01"),
    ("jul26", "2026-07-01", "2026-08-01"),
    ("aug26", "2026-08-01", "2026-09-01"),
]

# B shared risk: trail wider than A's a3; allow longs (no tight_block)
B_CORE = {
    "trail_arm": 0.05,
    "trail_gap": 0.01,
    "majors_ref": "avg",
    "day_regime_tight_block_entry": False,
    "major_up_flip_long": True,
    "flat_short_on_major_up": True,
    "major_flat_short_cool_h": 2.0,
    "flat_loss_bj_open": False,
    "short_sl_board_cool_bj_day": False,
    "consec_sl_cap": 0,
    "daily_sl_cap": 0,
}

PACKS: dict[str, list[tuple[str, dict]]] = {
    # Round 1: long-seeking structures (Jun first)
    "b1": [
        ("hb_count", {
            **B_CORE,
            "day_flow_mode": "hour_board_count",
            "day_flow_btc_thr": 0.0,
        }),
        ("hb_keep", {
            **B_CORE,
            "day_flow_mode": "hour_board_count_keep",
        }),
        ("hour_green_ll", {
            **B_CORE,
            "day_flow_mode": "hour_red_short_or_green_long_losers",
        }),
        ("hour_btc05", {
            **B_CORE,
            "day_flow_mode": "hour_btc_ret",
            "day_flow_btc_thr": 0.005,
        }),
        ("hour_btc0", {
            **B_CORE,
            "day_flow_mode": "hour_btc_ret",
            "day_flow_btc_thr": 0.0,
        }),
        ("band_s03", {
            **B_CORE,
            "day_flow_mode": "hedge_band_day_open",
            "day_flow_btc_thr": 0.003,
            "day_flow_btc_hard_thr": 0.006,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
        }),
        ("band_hs_s03", {
            **B_CORE,
            "day_flow_mode": "hedge_band_day_open_hs",
            "day_flow_btc_thr": 0.003,
            "day_flow_btc_hard_thr": 0.006,
        }),
        ("flip_prior0", {
            **B_CORE,
            "day_flow_mode": "flip_long_up",
            "day_flow_btc_thr": 0.0,
        }),
        ("hedge_avg_t03", {
            **B_CORE,
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
        }),
        ("split_t05", {
            **B_CORE,
            "day_flow_mode": "hedge_split_day_open",
            "day_flow_btc_thr": 0.005,
        }),
        # reference: known A-family ceiling (~708) — expect FAIL gate
        ("ref_thr03_flong", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
        }),
    ],
    # Round B0: amplify thr03 Jun toward 847; lift Mar/Apr toward 保本 500
    "b0": [
        ("t03", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        # widen trail — grow Jun winners (need +347 vs current +208)
        ("t03_a5g10", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.05,
            "trail_gap": 0.01,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        ("t03_a5g15", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.05,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        ("t03_a7g15", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        # drop overnight flat-loss / slday — keep Jun legs longer
        ("t03_nfl", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "short_sl_board_cool_bj_day": False,
            "flat_loss_bj_open": False,
            "major_flat_short_cool_h": 2.0,
        }),
        ("t03_a5g10_nfl", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.05,
            "trail_gap": 0.01,
            "short_sl_board_cool_bj_day": False,
            "flat_loss_bj_open": False,
            "major_flat_short_cool_h": 2.0,
        }),
        # softer side confirm — try Mar lift without killing Jun
        ("t03_avg", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "avg",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        ("t03_notight", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": False,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        ("t02_a5g10", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.002,
            "day_regime_red_thr": 0.002,
            "day_regime_recover_thr": 0.001,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.05,
            "trail_gap": 0.01,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        ("t04_a5g10", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.004,
            "day_regime_red_thr": 0.004,
            "day_regime_recover_thr": 0.002,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.05,
            "trail_gap": 0.01,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        # combo: wide trail + nfl + avg (max amplify / soften)
        ("t03_a5g15_nfl_avg", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "avg",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.05,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": False,
            "flat_loss_bj_open": False,
            "major_flat_short_cool_h": 2.0,
        }),
    ],
    # jmar thr03 family (A probes kept as B refs)
    "jmar": [
        ("thr03_flong", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "short_sl_board_cool_bj_day": True,
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
            "major_flat_min_btc": 0.01,
        }),
        ("thr03_flong_mfb10", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "major_flat_min_btc": 0.01,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "short_sl_board_cool_bj_day": True,
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
        }),
        ("thr03_flong_a5g10", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "trail_arm": 0.05,
            "trail_gap": 0.01,
            "short_sl_board_cool_bj_day": True,
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
            "major_flat_min_btc": 0.01,
        }),
        ("thr03_flong_dsl2", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "short_sl_board_cool_bj_day": True,
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
            "major_flat_min_btc": 0.01,
        }),
        ("thr03_flong_nomf", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "flat_short_on_major_up": False,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "short_sl_board_cool_bj_day": True,
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
            "major_flat_min_btc": 0.01,
        }),
        ("thr03_flong_nfc", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "major_flat_short_cool_h": 0.0,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
            "short_sl_board_cool_bj_day": True,
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
            "major_flat_min_btc": 0.01,
        }),
    ],
    # Aug26 对冲：底座 t03_a7g15（Jun944）；杀手日 8/23 sl=5/−186
    # 门：Aug≥663.4；回看 Jun≥847（禁止回吐）
    "baug": [
        ("a7g15", {  # control
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        ("a7g15_dsl2", {  # 当日第2次 SL 平剩余 — 治 8/23 连环
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("a7g15_dsl1", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
            "daily_sl_cap": 1,
            "daily_sl_flat": True,
        }),
        ("a7g15_cs2", {  # consec SL cool+flat
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
            "consec_sl_cap": 2,
            "consec_sl_cool_h": 1.0,
            "consec_sl_flat": True,
        }),
        ("a7g15_thr05", {  # 少假开，躲 8/23 前噪音
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        ("a7g15_avg", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "avg",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        ("a7g15_nfl", {  # 关隔夜平亏 — Jun 曾靠长持
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": False,
            "major_flat_short_cool_h": 2.0,
        }),
        ("a7g15_dsl2_nfl", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": False,
            "major_flat_short_cool_h": 2.0,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("a9g20", {  # 更宽 trail 放大赢单
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.09,
            "trail_gap": 0.02,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
        }),
        ("a7g15_dsl2_thr05", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
            "major_flat_only_if_flow_long": True,
            "majors_ref": "both",
            "day_regime_tight_block_entry": True,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": True,
            "major_flat_short_cool_h": 2.0,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
    ],
    # b2：独立结构（不绑 a7g15）。Aug 要躲/翻多扛 8/23 挤空；Jun≥847 回看
    "b2": [
        ("flip0", {
            **B_CORE,
            "day_flow_mode": "flip_long_up",
            "day_flow_btc_thr": 0.0,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("flip05", {
            **B_CORE,
            "day_flow_mode": "flip_long_up",
            "day_flow_btc_thr": 0.005,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("block_su0", {
            **B_CORE,
            "day_flow_mode": "block_short_up",
            "day_flow_btc_thr": 0.0,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("block_su05", {
            **B_CORE,
            "day_flow_mode": "block_short_up",
            "day_flow_btc_thr": 0.005,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("hour_green", {
            **B_CORE,
            "day_flow_mode": "hour_red_short_or_green_long_losers",
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("hour_btc05", {
            **B_CORE,
            "day_flow_mode": "hour_btc_ret",
            "day_flow_btc_thr": 0.005,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("hb_count", {
            **B_CORE,
            "day_flow_mode": "hour_board_count",
            "day_flow_btc_thr": 0.0,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("band_s03", {
            **B_CORE,
            "day_flow_mode": "hedge_band_day_open",
            "day_flow_btc_thr": 0.003,
            "day_flow_btc_hard_thr": 0.006,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("band_hs", {
            **B_CORE,
            "day_flow_mode": "hedge_band_day_open_hs",
            "day_flow_btc_thr": 0.003,
            "day_flow_btc_hard_thr": 0.006,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("split05", {
            **B_CORE,
            "day_flow_mode": "hedge_split_day_open",
            "day_flow_btc_thr": 0.005,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        # 默认真空，但允许 majors 翻多 / 脱钩平空（相对 a7g15 关 tight）
        ("soft_flip", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "majors_ref": "avg",
            "day_regime_tight_block_entry": False,
            "major_up_flip_long": True,
            "flat_short_on_major_up": True,
            "major_flat_short_cool_h": 2.0,
            "major_flat_only_if_flow_long": False,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": False,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
        ("soft_flip_both", {
            "day_flow_mode": "hedge_day_open",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "majors_ref": "both",
            "day_regime_tight_block_entry": False,
            "major_up_flip_long": True,
            "flat_short_on_major_up": True,
            "major_flat_short_cool_h": 2.0,
            "trail_arm": 0.07,
            "trail_gap": 0.015,
            "short_sl_board_cool_bj_day": True,
            "flat_loss_bj_open": False,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
        }),
    ],
}

# stars = 在册 B 星（b0+b1+jmar 去重，踢掉 KICKED）
def _stars_pack() -> list[tuple[str, dict]]:
    try:
        from _rebuild_b_stars_ledger import ACTIVE_B_STARS, KICKED  # noqa: WPS433
    except Exception:
        ACTIVE_B_STARS = []  # type: ignore[assignment]
        KICKED = []  # type: ignore[assignment]
    kicked = set(KICKED)
    want = [s for s in ACTIVE_B_STARS if s not in kicked]
    # also drop auto-kick names that may still be in ACTIVE_B_STARS list
    # (build() applies jun/apr cuts; here use ledger kicked if present)
    try:
        import json as _json
        from pathlib import Path as _P

        led = _P(__file__).resolve().parents[1] / "runs" / "bt_flows" / "F_B_STARS_LEDGER.json"
        if led.exists():
            raw = _json.loads(led.read_text(encoding="utf-8"))
            if raw.get("active"):
                want = list(raw["active"])
    except Exception:
        pass
    catalog: dict[str, dict] = {}
    for pack in ("b0", "b1", "jmar"):
        for tag, ov in PACKS.get(pack) or []:
            catalog.setdefault(tag, ov)
    out: list[tuple[str, dict]] = []
    missing: list[str] = []
    for tag in want:
        if tag in catalog:
            out.append((tag, catalog[tag]))
        else:
            missing.append(tag)
    if missing:
        print(f"WARN stars pack missing overlays: {missing}", flush=True)
    return out


PACKS["stars"] = _stars_pack()
# fill = single-star month fill (reuse b0 catalog) — legacy C star
PACKS["a7fill"] = [
    (tag, ov) for tag, ov in (PACKS.get("b0") or []) if tag == "t03_a7g15"
]
PACKS["a7fill24"] = list(PACKS["a7fill"])  # 2024 month fill; distinct OUT tag
PACKS["a7fill_may26"] = list(PACKS["a7fill"])  # may26 fill; distinct OUT tag

# C paper REF lift: t03_a7g15 base — short brakes / major-flat ungated.
# Do NOT turn off tight_block (kills Jun). Windows: weak+regression.
_T03 = {
    "day_flow_mode": "hedge_day_open",
    "day_flow_btc_thr": 0.003,
    "day_regime_red_thr": 0.003,
    "day_regime_recover_thr": 0.0015,
    "major_flat_only_if_flow_long": True,
    "majors_ref": "both",
    "day_regime_tight_block_entry": True,
    "trail_arm": 0.07,
    "trail_gap": 0.015,
    "short_sl_board_cool_bj_day": True,
    "flat_loss_bj_open": True,
    "major_flat_short_cool_h": 2.0,
    "major_up_flip_long": True,
}
_T03_CS2 = {
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
}
_T03_DSL2 = {"daily_sl_cap": 2, "daily_sl_flat": True}
PACKS["c_t03_lift"] = [
    ("t03_ctl", {**_T03}),
    ("t03_cs2", {**_T03, **_T03_CS2}),
    ("t03_dsl2", {**_T03, **_T03_DSL2}),
    ("t03_cs2_dsl2", {**_T03, **_T03_CS2, **_T03_DSL2}),
    # squeeze months: allow major-up flat shorts even if flow still short
    ("t03_mff0", {**_T03, "major_flat_only_if_flow_long": False}),
    ("t03_mff0_cs2", {**_T03, "major_flat_only_if_flow_long": False, **_T03_CS2}),
    ("t03_mff0_dsl2", {**_T03, "major_flat_only_if_flow_long": False, **_T03_DSL2}),
    # gated flip stricter (control already flip on); combo with mff0
    ("t03_mff0_gf05", {
        **_T03,
        "major_flat_only_if_flow_long": False,
        "major_flip_long_min_btc": 0.005,
    }),
    ("t03_mff0_gf10", {
        **_T03,
        "major_flat_only_if_flow_long": False,
        "major_flip_long_min_btc": 0.01,
    }),
    ("t03_mff0_cs2_dsl2", {
        **_T03,
        "major_flat_only_if_flow_long": False,
        **_T03_CS2,
        **_T03_DSL2,
    }),
]

# ---- True inverse B: A-INDEPENDENT side engines (not hedge/thr03 knobs) ----
# Shared with A: simulate_6slot fills/TP/SL/board only.
# Forbidden as B primary: hedge_band*, thr03, tight_block, prior-day flip_long_up.
# Allowed side-anchor fix (side_lag): hedge_day_open* / hour confirm / gated flip.
INV_CORE = {
    "trail_arm": 0.07,
    "trail_gap": 0.015,
    "majors_ref": "both",
    "day_regime_tight_block_entry": False,
    "major_up_flip_long": False,  # default off; sidefix pack turns on gated
    "major_flip_long_min_btc": 0.0,
    "flat_short_on_major_up": True,
    "major_flat_short_cool_h": 2.0,
    "flat_loss_bj_open": False,
    "short_sl_board_cool_bj_day": False,
    "consec_sl_cap": 0,
    "daily_sl_cap": 0,
    "major_flat_only_if_flow_long": False,
}
DSL2_INV = {"daily_sl_cap": 2, "daily_sl_flat": True}
CS2_INV = {
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
}
# Mild trail only (no a9g20 chase) for side-anchor pack
_SF_TRAIL = {"trail_arm": 0.05, "trail_gap": 0.01}

# Independent long-seeking / dual-side modes (engine already has these)
PACKS["binv_indep"] = [
    ("id_hb_count", {
        **INV_CORE,
        "day_flow_mode": "hour_board_count",
        "day_flow_btc_thr": 0.0,
    }),
    ("id_hb_keep", {
        **INV_CORE,
        "day_flow_mode": "hour_board_count_keep",
    }),
    ("id_hgr", {
        **INV_CORE,
        "day_flow_mode": "hour_red_short_or_green_long_losers",
    }),
    ("id_ll_up", {
        **INV_CORE,
        "day_flow_mode": "long_losers_up",
        "day_flow_btc_thr": 0.0,
    }),
    ("id_ll_both", {
        **INV_CORE,
        "day_flow_mode": "long_losers_both_up",
        "day_flow_btc_thr": 0.0,
    }),
    ("id_both", {
        **INV_CORE,
        "day_flow_mode": "both_sides",
    }),
    ("id_both_h", {
        **INV_CORE,
        "day_flow_mode": "both_sides_hour",
    }),
    ("id_ma5", {
        **INV_CORE,
        "day_flow_mode": "ma5_slope_side",
    }),
    ("id_hbtc0", {
        **INV_CORE,
        "day_flow_mode": "hour_btc_ret",
        "day_flow_btc_thr": 0.0,
    }),
    ("id_hbtc5", {
        **INV_CORE,
        "day_flow_mode": "hour_btc_ret",
        "day_flow_btc_thr": 0.005,
    }),
    ("id_ll_up_cs2", {
        **INV_CORE,
        "day_flow_mode": "long_losers_up",
        **CS2_INV,
        **DSL2_INV,
    }),
    ("id_hgr_cs2", {
        **INV_CORE,
        "day_flow_mode": "hour_red_short_or_green_long_losers",
        **CS2_INV,
        **DSL2_INV,
    }),
]

# side_lag fix: change side anchor (day-open / hour confirm / gated flip).
# Not trail widen. Not "open more". Band/thr03/tight still C-only.
PACKS["binv_sidefix"] = [
    # --- BJ day-open → now (causal, no prior-day lag) ---
    ("sf_do05", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "hedge_day_open",
        "day_flow_btc_thr": 0.005,
    }),
    ("sf_do10", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "hedge_day_open",
        "day_flow_btc_thr": 0.01,
    }),
    ("sf_dop05", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "hedge_day_open_prior",
        "day_flow_btc_thr": 0.005,
    }),
    ("sf_do05_cs2", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "hedge_day_open",
        "day_flow_btc_thr": 0.005,
        **CS2_INV,
    }),
    # --- hour confirm (stricter than thr0 noise) ---
    ("sf_hbtc5", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "hour_btc_ret",
        "day_flow_btc_thr": 0.005,
    }),
    ("sf_hbtc10", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "hour_btc_ret",
        "day_flow_btc_thr": 0.01,
    }),
    ("sf_hgr", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "hour_red_short_or_green_long_losers",
    }),
    # --- gated flip: day_open majors confirm overrides lagging day_flow ---
    ("sf_ll_gf05", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "long_losers_up",
        "day_flow_btc_thr": 0.0,
        "major_up_flip_long": True,
        "major_flip_long_min_btc": 0.005,
    }),
    ("sf_ll_gf10", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "long_losers_up",
        "day_flow_btc_thr": 0.0,
        "major_up_flip_long": True,
        "major_flip_long_min_btc": 0.01,
    }),
    ("sf_ll_gf05_cs2", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "long_losers_up",
        "day_flow_btc_thr": 0.0,
        "major_up_flip_long": True,
        "major_flip_long_min_btc": 0.005,
        **CS2_INV,
    }),
    ("sf_hgr_gf05", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "hour_red_short_or_green_long_losers",
        "major_up_flip_long": True,
        "major_flip_long_min_btc": 0.005,
    }),
    ("sf_ma5_gf05", {
        **INV_CORE,
        **_SF_TRAIL,
        "day_flow_mode": "ma5_slope_side",
        "major_up_flip_long": True,
        "major_flip_long_min_btc": 0.005,
    }),
]

# Asymmetric day-open (next knife after sidefix):
# - dual thr: long thr vs short thr (causal, live-ready)
# - overlay_by_label: crash vs chop month different thr (BT ceiling test)
# No gated flip / no *_prior / no trail chase.
_AS_BASE = {
    **INV_CORE,
    **_SF_TRAIL,
    "day_flow_mode": "hedge_day_open",
    "major_up_flip_long": False,
}
PACKS["binv_asym"] = [
    # controls from sidefix
    ("as_do10", {**_AS_BASE, "day_flow_btc_thr": 0.01}),
    ("as_do05", {**_AS_BASE, "day_flow_btc_thr": 0.005}),
    # causal dual-thr: hard long / easy short (insurance bias)
    ("as_hl_es", {
        **_AS_BASE,
        "day_flow_btc_thr": 0.01,
        "day_flow_btc_thr_short": 0.005,
    }),
    # causal dual-thr: easy long / hard short (Aug-seeking)
    ("as_el_hs", {
        **_AS_BASE,
        "day_flow_btc_thr": 0.005,
        "day_flow_btc_thr_short": 0.01,
    }),
    ("as_el03_hs10", {
        **_AS_BASE,
        "day_flow_btc_thr": 0.003,
        "day_flow_btc_thr_short": 0.01,
    }),
    # calendar asym (BT): Jun hard-long, Aug easy-long — tests ceiling
    (
        "as_cal_j10_a03",
        {**_AS_BASE, "day_flow_btc_thr": 0.01},
        {
            "jun26": {"day_flow_btc_thr": 0.01, "day_flow_btc_thr_short": 0.005},
            "aug26": {"day_flow_btc_thr": 0.003, "day_flow_btc_thr_short": 0.01},
            "mar26": {"day_flow_btc_thr": 0.005, "day_flow_btc_thr_short": 0.01},
            "apr26": {"day_flow_btc_thr": 0.005, "day_flow_btc_thr_short": 0.01},
        },
    ),
    (
        "as_cal_j10_a05",
        {**_AS_BASE, "day_flow_btc_thr": 0.01},
        {
            "jun26": {"day_flow_btc_thr": 0.01, "day_flow_btc_thr_short": 0.005},
            "aug26": {"day_flow_btc_thr": 0.005, "day_flow_btc_thr_short": 0.01},
            "mar26": {"day_flow_btc_thr": 0.005, "day_flow_btc_thr_short": 0.008},
            "apr26": {"day_flow_btc_thr": 0.005, "day_flow_btc_thr_short": 0.008},
        },
    ),
    (
        "as_cal_j10_a03_cs2",
        {
            **_AS_BASE,
            "day_flow_btc_thr": 0.01,
            **CS2_INV,
        },
        {
            "jun26": {"day_flow_btc_thr": 0.01, "day_flow_btc_thr_short": 0.005},
            "aug26": {"day_flow_btc_thr": 0.003, "day_flow_btc_thr_short": 0.01},
            "mar26": {"day_flow_btc_thr": 0.005, "day_flow_btc_thr_short": 0.01},
            "apr26": {"day_flow_btc_thr": 0.005, "day_flow_btc_thr_short": 0.01},
        },
    ),
    # easy-long global + mild cs (no calendar)
    ("as_el03_hs10_cs2", {
        **_AS_BASE,
        "day_flow_btc_thr": 0.003,
        "day_flow_btc_thr_short": 0.01,
        **CS2_INV,
    }),
    ("as_el05_hs10_cs2", {
        **_AS_BASE,
        "day_flow_btc_thr": 0.005,
        "day_flow_btc_thr_short": 0.01,
        **CS2_INV,
    }),
    # soft long 0.3% both sides (aggressive Aug) — expect Jun pain
    ("as_do03", {**_AS_BASE, "day_flow_btc_thr": 0.003}),
    # hard short bias only (symmetric 1% was best Jun in sidefix)
    ("as_hl_es_cs2", {
        **_AS_BASE,
        "day_flow_btc_thr": 0.01,
        "day_flow_btc_thr_short": 0.005,
        **CS2_INV,
    }),
]

# Legacy dual-track seeds (A-adjacent) — kept for history; do not seed overnight
PACKS["binv_state"] = [
    ("st_reclaim_either", {
        **INV_CORE,
        "day_flow_mode": "hedge_day_open",
        "day_flow_btc_thr": 0.003,
        "day_regime_red_thr": 0.003,
        "day_regime_recover_thr": 0.0015,
        "majors_ref": "either",
        "major_up_flip_long": True,
    }),
]
PACKS["binv_long"] = list(PACKS["binv_indep"])  # alias → indep
PACKS["binv_mix"] = [
    ("mx_ll_cs2", {**PACKS["binv_indep"][3][1]}),
    ("mx_hgr_cs2", {**PACKS["binv_indep"][11][1]}),
    ("mx_hb_a9", {
        **PACKS["binv_indep"][0][1],
        "trail_arm": 0.09,
        "trail_gap": 0.02,
        **DSL2_INV,
    }),
    ("mx_both_cs2", {**PACKS["binv_indep"][5][1], **CS2_INV, **DSL2_INV}),
]
PACKS["binv1"] = list(PACKS["binv_indep"])
PACKS["binv2"] = list(PACKS["binv_mix"])
PACKS["binv3"] = [
    ("inv_ll_a9", {
        **INV_CORE,
        "day_flow_mode": "long_losers_up",
        "trail_arm": 0.09,
        "trail_gap": 0.02,
        **DSL2_INV,
        **CS2_INV,
    }),
    ("inv_hgr_a9", {
        **INV_CORE,
        "day_flow_mode": "hour_red_short_or_green_long_losers",
        "trail_arm": 0.09,
        "trail_gap": 0.02,
        **DSL2_INV,
    }),
]

# Deprecated A-knob antifalse pack (kept name for old logs; redirects to indep)
PACKS["binv_augfix"] = list(PACKS["binv_indep"])

_ONLY_V = {
    x.strip() for x in str(os.environ.get("BT_VARIANTS") or "").split(",") if x.strip()
}
_ONLY_W = {
    x.strip() for x in str(os.environ.get("BT_WINDOWS") or "").split(",") if x.strip()
}
# Crash months first so Aug/Jun day-equity hits the log early for course-correct.
# BT_WIN_ORDER=listed → keep BT_WINDOWS comma order (e.g. weak months first).
_CRASH_FIRST = ("jun26", "aug26")
_WIN_ORDER = str(os.environ.get("BT_WIN_ORDER") or "crash_first").strip().lower()


def _order_wins(wins: list[tuple]) -> list[tuple]:
    if _WIN_ORDER in {"listed", "as_listed", "env", "keep"}:
        # Preserve BT_WINDOWS order
        order = [
            x.strip()
            for x in str(os.environ.get("BT_WINDOWS") or "").split(",")
            if x.strip()
        ]
        if order:
            rank = {lab: i for i, lab in enumerate(order)}
            return sorted(wins, key=lambda w: rank.get(w[0], 999))
        return list(wins)
    head = [w for w in wins if w[0] in _CRASH_FIRST]
    head.sort(key=lambda w: _CRASH_FIRST.index(w[0]) if w[0] in _CRASH_FIRST else 99)
    tail = [w for w in wins if w[0] not in _CRASH_FIRST]
    return head + tail


if str(os.environ.get("BT_WINDOWS") or "").strip().lower() == "all":
    WINS = _order_wins(list(WINDOWS_ALL))
elif _ONLY_W:
    WINS = _order_wins([w for w in WINDOWS_ALL if w[0] in _ONLY_W])
else:
    # default: Jun first
    WINS = [w for w in WINDOWS_ALL if w[0] == "jun26"]

VARIANTS_ALL = PACKS.get(ROUND) or PACKS["b1"]
VARIANTS = [v for v in VARIANTS_ALL if (not _ONLY_V or v[0] in _ONLY_V)]
_WORKER: dict = {}


def _load_pack_json(round_id: str) -> list[tuple[str, dict, dict]] | None:
    """Dynamic packs: F_stratB_{round}_pack.json

    Format: [{"tag", "overlay", "overlay_by_label"?}, ...]
    overlay_by_label merges on top of overlay per window label (BT asym test).
    """
    p = FLOW / f"F_stratB_{round_id}_pack.json"
    if not p.exists():
        return None
    raw = json.loads(p.read_text(encoding="utf-8"))
    rows = raw if isinstance(raw, list) else raw.get("variants") or []
    out: list[tuple[str, dict, dict]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        tag = str(r.get("tag") or r.get("variant") or "").strip()
        ov = r.get("overlay") or r.get("kw") or {}
        if not tag or not isinstance(ov, dict):
            continue
        by = r.get("overlay_by_label") or {}
        if not isinstance(by, dict):
            by = {}
        out.append((tag, dict(ov), dict(by)))
    return out or None


def _norm_variant(item: tuple) -> tuple[str, dict, dict]:
    if len(item) >= 3:
        return str(item[0]), dict(item[1] or {}), dict(item[2] or {})
    return str(item[0]), dict(item[1] or {}), {}


def _ov_for(base: dict, by_label: dict, lab: str) -> dict:
    ov = dict(base)
    extra = by_label.get(lab) if by_label else None
    if isinstance(extra, dict) and extra:
        ov.update(extra)
    return ov


def _resolve_variants() -> list[tuple[str, dict, dict]]:
    dyn = _load_pack_json(ROUND)
    if dyn is not None:
        base: list = list(dyn)
    else:
        base = list(PACKS.get(ROUND) or PACKS.get("binv1") or [])
    out = [_norm_variant(v) for v in base]
    if _ONLY_V:
        out = [v for v in out if v[0] in _ONLY_V]
    return out



def _log(msg: str) -> None:
    line = f"[{datetime.now(BJ).strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


LIVE_DAILY = FLOW / "F_stratB_LIVE_DAILY.log"
# Killer Aug days for antifalse watch (false flip wash, not only 8/23).
_AUG_WATCH = ("2026-08-18", "2026-08-19", "2026-08-22", "2026-08-23")


def _dump_dayeq(daily_path: Path, key: str, eq_end: float) -> None:
    """Print full day-equity path + append to live log for course-correct."""
    if not daily_path.exists():
        return
    rows: list[dict] = []
    try:
        with daily_path.open(encoding="utf-8-sig", newline="") as f:
            rdr = csv.reader(f)
            next(rdr, None)
            for r in rdr:
                if len(r) < 12:
                    continue
                rows.append(
                    {
                        "day": r[0],
                        "eq": float(r[1]),
                        "mtm": float(r[2]),
                        "pnl": float(r[3]),
                        "ent": int(float(r[8])),
                        "trail": int(float(r[10])),
                        "sl": int(float(r[11])),
                    }
                )
    except Exception as e:
        print(f"  DAYEQ_READ_FAIL {key}: {e}", flush=True)
        return
    if not rows:
        return
    lines = [f"===== DAYEQ {key} end={eq_end:.1f} n_days={len(rows)} ====="]
    for r in rows:
        mark = ""
        if r["day"] in _AUG_WATCH:
            mark = " <<WATCH"
        if r["pnl"] <= -50 or r["sl"] >= 5:
            mark = f"{mark} <<BAD".strip()
        lines.append(
            f"  {r['day']} eq={r['eq']:.1f} mtm={r['mtm']:.1f} "
            f"pnl={r['pnl']:+.1f} ent={r['ent']} trail={r['trail']} sl={r['sl']}{mark}"
        )
    worst = sorted(rows, key=lambda x: x["pnl"])[:5]
    lines.append("  -- worst5 --")
    for r in worst:
        lines.append(
            f"  {r['day']} pnl={r['pnl']:+.1f} eq={r['eq']:.1f} sl={r['sl']} ent={r['ent']}"
        )
    lines.append(f"===== END DAYEQ {key} =====")
    block = "\n".join(lines)
    print(block, flush=True)
    try:
        with LIVE_DAILY.open("a", encoding="utf-8") as f:
            f.write(block + "\n\n")
            f.flush()
    except Exception:
        pass


def _ac_cover_cuts(label: str) -> tuple[float, float] | None:
    """Return (help_eq, strong_eq) for A+C 合亏月, else None."""
    pnl = AC_COMBO_PNL.get(label)
    if pnl is None or pnl >= -1e-9:
        return None
    need = abs(pnl)
    return EQ0 + 0.5 * need, EQ0 + need


def _month_gate(label: str, eq: float) -> str:
    """Insurance labels for one month result."""
    short = label[:3].upper()
    if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}:
        cuts = _ac_cover_cuts(label)
        if cuts is not None:
            help_eq, strong_eq = cuts
            if eq >= strong_eq - 1e-9:
                return f"{short}_STRONG"
            if eq >= help_eq - 1e-9:
                return f"{short}_HELP"
            if eq >= EQ0 - 1e-9:
                return f"{short}_WEAK"  # green but < half-cover
            return f"{short}_SYNC"  # same-sign loss as A+C
        # non-loss month under ac_combo: soft drag only
        if eq >= BE_CUT - 1e-9:
            return f"{short}_BE"
        if eq >= EQ0 - DRAG_SOFT - 1e-9:
            return f"{short}_FLAT"
        if eq >= EQ0 - DRAG_HARD - 1e-9:
            return f"{short}_DRAG"
        return f"{short}_COST"
    a = A_EQ.get(label)
    if label in CRASH_MONTHS and a is not None:
        strong = JUN_STRONG if label == "jun26" else AUG_STRONG
        if eq >= strong - 1e-9:
            return f"{short}_STRONG"
        if eq > a + 1e-9:
            return f"{short}_HELP"
        return f"{short}_SYNC"
    if label in WIN_MONTHS:
        if eq >= BE_CUT - 1e-9:
            return f"{short}_BE"
        if eq >= EQ0 - DRAG_SOFT - 1e-9:
            return f"{short}_FLAT"
        if eq >= EQ0 - DRAG_HARD - 1e-9:
            return f"{short}_DRAG"
        return f"{short}_COST"
    return short


def _insurance_pass(eqs: dict[str, float], months: list[str]) -> tuple[bool, list[str]]:
    """PASS: ac_combo → all 合亏月 ≥ HELP; legacy → crash HELP + earn not COST."""
    flags: list[str] = []
    ok = True
    for lab in months:
        eq = float(eqs.get(lab, 0) or 0)
        g = _month_gate(lab, eq)
        flags.append(g)
        if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}:
            cuts = _ac_cover_cuts(lab)
            if cuts is not None and eq < cuts[0] - 1e-9:
                ok = False
            continue
        if lab in CRASH_MONTHS and lab in A_EQ:
            if eq <= float(A_EQ[lab]) + 1e-9:
                ok = False
        if lab in WIN_MONTHS and eq < EQ0 - DRAG_HARD - 1e-9:
            ok = False
    return ok, flags


def _month_eliminates(label: str, eq: float, *, error: bool = False) -> tuple[bool, str]:
    """True if this month alone makes the variant dead for PASS → skip later months."""
    if error:
        return True, "error"
    if eq < FAIL_EQ - 1e-9:
        return True, f"EQ_LT_{int(FAIL_EQ)}"
    if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}:
        # 合亏月 B 同号再亏 = SYNC → kick; WEAK (profit but < half) keeps searching
        if label in AC_LOSS_MONTHS and eq < EQ0 - 1e-9:
            return True, f"{label[:3].upper()}_SYNC"
        if label not in AC_LOSS_MONTHS and eq < EQ0 - DRAG_HARD - 1e-9:
            return True, f"{label[:3].upper()}_COST"
        return False, _month_gate(label, eq)
    if label in CRASH_MONTHS and label in A_EQ:
        if eq <= float(A_EQ[label]) + 1e-9:
            return True, f"{label[:3].upper()}_SYNC"
    if label in WIN_MONTHS and eq < EQ0 - DRAG_HARD - 1e-9:
        return True, f"{label[:3].upper()}_COST"
    # C-lift: strictly below C star same month → no point continuing
    if ELIM_BELOW_C and label in C_STAR_EQ:
        c_eq = float(C_STAR_EQ[label])
        if eq < c_eq - 1e-9:
            return True, f"BELOW_C:{c_eq:.1f}"
    return False, _month_gate(label, eq)


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _load_stack() -> dict:
    rec = json.loads(REC_PATH.read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    gates = dict(rec.get("gates") or {})
    stack.setdefault("skip_dd_6h", float(gates.get("skip_dd_6h") or 0.10))
    stack.setdefault("min_vol", 20_000_000.0)
    stack.setdefault("max_abs_ret", float(gates.get("max_abs_ret") or 0.0))
    return stack


def _init(keep_ms: int, last_ms: int, stack: dict) -> None:
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except Exception:
        pass
    bt.GATES.update(
        min_disp=0.08,
        min_vol=float(stack.get("min_vol") if stack.get("min_vol") is not None else 20e6),
        min_abs_ret=0.05,
        max_abs_ret=float(
            stack.get("max_abs_ret") if stack.get("max_abs_ret") is not None else 0.0
        ),
    )
    bt.TOP_N = 5
    bt.MIN_EQ = float(MIN_EQ)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps_all = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
    ib.drop_cache_daily = False
    _WORKER.update(maps=maps, stamps_all=stamps_all, intrabar=ib, stack=stack)


def _job(item: tuple) -> dict:
    vtag, overlay, label, start_day, end_day = item
    maps = _WORKER["maps"]
    ib = _WORKER["intrabar"]
    base = _WORKER["stack"]
    t0 = _ms(start_day)
    last = _ms(end_day) - bt.HOUR_MS
    stamps = [t for t in _WORKER["stamps_all"] if t0 <= t <= last]
    key = f"{vtag}/{label}"
    if len(stamps) < 24:
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "error": "too_few",
            "equity_end": 0.0,
        }
    gc.collect()
    sl_v = 0.10
    soft = 0.01
    daily_path = FLOW / f"{TAG}_{vtag}_{label}_daily.csv"
    print(f"\n===== START {key} =====", flush=True)
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.0,
        sl=sl_v,
        lever=float(LEVER),
        max_slots=8,
        max_hold_h=0,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=EQ0,
        consec_sl_cap=0,
        daily_loss_frac=0.0,
        daily_sl_cap=0,
        skip_major_up=0.0,
        skip_major_mode="either",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_short_cool_h=2.0,
        short_sl_board_cool_bj_day=False,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hour_board_count",
        day_flow_btc_thr=0.0,
        hedge_flip_free_slots=4,
        daily_reset_cool=bool(DAILY_RESET_COOL),
        trail_arm=0.05,
        trail_gap=0.01,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=float(base.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(LEVER),
        allow_mid_refill=True,
        flat_all_bj_open=False,
        flat_loss_bj_open=False,
        div_exit_thr=0.02,
        div_entry_thr=0.02,
        div_entry_max_lead=0.05,
        div_exit_min_btc=0.008,
        div_exit_min_hold_sec=1800.0,
        div_cool_h=1.0,
        div_exit_keep_profit=True,
        div_lookback_h=2.0,
        div_keep_when_loose=False,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=False,
        day_green_trail_arm=0.05,
        day_green_trail_gap=0.015,
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="avg",
        daily_path=daily_path,
        daily_print_tag=f"{vtag}/{label}",
        keep_trades=False,
    )
    kw.update(overlay or {})
    try:
        r = a6.simulate_6slot(**kw)
        try:
            ib.drop_cache()
        except Exception:
            pass
        gc.collect()
        eq = float(r.get("equity_end") or 0.0)
        out = {
            "key": key,
            "variant": vtag,
            "label": label,
            "equity_end": eq,
            "pnl": eq - EQ0,
            "n_enter": int(r.get("n_enter") or 0),
            "n_enter_long": int(r.get("n_enter_long") or 0),
            "n_sl_short": int(r.get("n_sl_short") or 0),
            "n_trail": int(r.get("n_trail") or 0),
            "n_major_flat": int(r.get("n_major_flat") or 0),
            "daily_path": str(daily_path),
            "overlay": dict(overlay or {}),
        }
        gate = _month_gate(label, eq)
        _dump_dayeq(daily_path, key, eq)
        _log(
            f"OK {key} eq={eq:.1f} pnl={eq - EQ0:+.1f} "
            f"long={out['n_enter_long']} trail={out['n_trail']} "
            f"sl_s={out['n_sl_short']} {gate} "
            f"(ins: crash B>A; drag soft={DRAG_SOFT:.0f}/hard={DRAG_HARD:.0f})"
        )
        print(f"===== END {key} eq={eq:.1f} =====\n", flush=True)
        return out
    except Exception as e:
        _log(f"FAIL {key}: {e}\n{traceback.format_exc()}")
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "error": str(e),
            "equity_end": 0.0,
        }


def main() -> None:
    FLOW.mkdir(parents=True, exist_ok=True)
    if LOG.exists():
        LOG.write_text("", encoding="utf-8")
    # fresh live day-equity watch file each round
    LIVE_DAILY.write_text(
        f"# B LIVE day-equity  start={datetime.now(BJ).isoformat()}  round={ROUND}\n\n",
        encoding="utf-8",
    )
    stack = _load_stack()
    variants = _resolve_variants()
    jobs = [
        (vtag, _ov_for(overlay, by_lab, lab), lab, s, e)
        for vtag, overlay, by_lab in variants
        for lab, s, e in WINS
    ]
    if not jobs:
        _log("no jobs")
        return
    keep = min(_ms(w[1]) for w in WINS)
    last = max(_ms(w[2]) for w in WINS) - bt.HOUR_MS
    if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}:
        goal_txt = (
            f"gate=ac_combo HELP=0.5*|AC_combo|; SYNC if B<{EQ0:.0f} on 合亏月"
        )
    else:
        goal_txt = (
            f"gate=a_crash B>A; earn drag<{DRAG_HARD:.0f}U "
            f"(STRONG jun>={JUN_STRONG:.0f}/aug>={AUG_STRONG:.0f} optional)"
        )
    _log(
        f"START {TAG} jobs={len(jobs)} workers={WORKERS} "
        f"variants={[v[0] for v in variants]} wins={[w[0] for w in WINS]} "
        f"early_elim={EARLY_ELIM} elim_below_c={ELIM_BELOW_C} {goal_txt}"
    )
    results: list[dict] = []
    eliminated: dict[str, str] = {}  # variant -> reason
    with ProcessPoolExecutor(
        max_workers=WORKERS,
        initializer=_init,
        initargs=(keep, last, stack),
    ) as ex:
        if EARLY_ELIM:
            # Wave by month (crash-first). Eliminated variants skip later waves.
            # One job per variant per wave → no in-flight later-month to cancel.
            for lab, s, e in WINS:
                active = [
                    (vt, ov, by)
                    for vt, ov, by in variants
                    if vt not in eliminated
                ]
                if not active:
                    _log(f"WAVE {lab} skip — all variants eliminated")
                    break
                wave_jobs = [
                    (vt, _ov_for(ov, by, lab), lab, s, e) for vt, ov, by in active
                ]
                _log(
                    f"WAVE {lab} n={len(wave_jobs)} "
                    f"elim_so_far={len(eliminated)} {list(eliminated)[:6]}"
                )
                futs = {ex.submit(_job, j): j for j in wave_jobs}
                for fut in as_completed(futs):
                    r = fut.result()
                    results.append(r)
                    v = str(r.get("variant") or "")
                    if not v or v in eliminated:
                        continue
                    if r.get("error"):
                        eliminated[v] = f"{lab}:error:{r.get('error')}"
                        _log(f"ELIM {v} @{lab} error — skip later months")
                        continue
                    eq = float(r.get("equity_end") or 0.0)
                    bad, why = _month_eliminates(lab, eq)
                    if bad:
                        eliminated[v] = f"{lab}:{why}:eq={eq:.1f}"
                        _log(
                            f"ELIM {v} @{lab} {why} eq={eq:.1f} — skip later months"
                        )
            # stubs for skipped (variant, month) so JSON/autopsy see elim
            done = {(str(r.get("variant")), str(r.get("label"))) for r in results}
            for vt, _ov, _by in variants:
                if vt not in eliminated:
                    continue
                for lab, _s, _e in WINS:
                    if (vt, lab) in done:
                        continue
                    results.append(
                        {
                            "key": f"{vt}/{lab}",
                            "variant": vt,
                            "label": lab,
                            "equity_end": 0.0,
                            "error": f"skipped_elim:{eliminated[vt]}",
                            "eliminated": True,
                        }
                    )
                    done.add((vt, lab))
            _log(
                f"EARLY_ELIM done eliminated={len(eliminated)}/{len(variants)} "
                f"{eliminated}"
            )
        else:
            futs = {ex.submit(_job, j): j for j in jobs}
            for fut in as_completed(futs):
                results.append(fut.result())

    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    by: dict[str, dict[str, float]] = {}
    longs: dict[str, dict[str, int]] = {}
    for r in results:
        if r.get("error"):
            continue
        by.setdefault(str(r["variant"]), {})[str(r["label"])] = float(
            r.get("equity_end") or 0
        )
        longs.setdefault(str(r["variant"]), {})[str(r["label"])] = int(
            r.get("n_enter_long") or 0
        )
    months = [w[0] for w in WINS]
    if GATE_MODE in {"ac_combo", "ac", "combo", "acloss"}:
        goal = (
            "goal: A+C 合亏月 B_pnl>=0.5*|combo|=HELP / full=STRONG; "
            "合亏月 B<500=SYNC kick; gate_mode=ac_combo"
        )
        anchors = "AC combo pnl " + " ".join(
            f"{m}={AC_COMBO_PNL[m]:.0f}" for m in months if m in AC_COMBO_PNL
        )
    else:
        goal = (
            f"goal: crash B>A (HELP); earn not COST (drag>={DRAG_HARD:.0f}U fail); "
            f"BE/STRONG optional"
        )
        anchors = (
            "A anchors feb/mar/apr/jun/aug = "
            f"{A_EQ['feb26']:.0f}/{A_EQ['mar26']:.0f}/{A_EQ['apr26']:.0f}/"
            f"{A_EQ['jun26']:.0f}/{A_EQ['aug26']:.0f}"
        )
    lines = [
        TAG,
        f"parity: Strategy B insurance | seed {EQ0} | compound | full USDT-SWAP",
        goal,
        anchors,
        "",
        f"{'variant':<22} "
        + " ".join(f"{m:>8}" for m in months)
        + "  long0  gate",
    ]
    ranked = sorted(
        by.items(),
        key=lambda kv: -kv[1].get(months[0] if months else "jun26", 0),
    )
    passes = []
    for v, eqs in ranked:
        ok, flags = _insurance_pass(eqs, months)
        g = ",".join(flags) if flags else "OK"
        lj = longs.get(v, {}).get(months[0] if months else "may24", 0)
        row = f"{v:<22} " + " ".join(f"{eqs.get(m, 0):8.1f}" for m in months)
        row += f"  {lj:5d}  {g}"
        lines.append(row)
        if ok:
            passes.append(v)
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _log(f"DONE {OUT}")
    print("\n".join(lines), flush=True)
    if passes:
        _log(f"PASS B insurance: {passes}")
    else:
        best = ranked[0][0] if ranked else ""
        be = ranked[0][1].get("jun26", 0) if ranked else 0
        _log(
            f"no PASS; best={best} jun={be:.2f} "
            f"need crash HELP (B>A) + earn not COST"
        )
    try:
        import _rebuild_b_stars_ledger as bled  # noqa: E402

        bled.main()
        _log("B stars ledger rebuilt")
    except Exception as e:
        _log(f"B stars ledger rebuild skip: {e}")


if __name__ == "__main__":
    main()
