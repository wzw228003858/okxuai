#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Overnight Jun26 rescue probes.

Goal: jun26 end eq >= 400 with base star stack (a5g05_cs2_mfb10), without crushing
Mar/Apr (and later Feb/Jan/Sep if candidate).

No tight×flip unlock. Compound eq*0.95/8. Full USDT-SWAP.
"""
from __future__ import annotations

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
os.environ["BT_MIN_EQ"] = os.environ.get("BT_MIN_EQ") or "100"
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
LEVER = float(bt.LEVER)
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 100)
_cpu = os.cpu_count() or 8
WORKERS = int(os.environ.get("BT_WORKERS") or min(8, max(2, _cpu - 2)))
REC_PATH = ROOT / "runs" / "recommend_F_flip05_trail.json"
FLOW = ROOT / "runs" / "bt_flows"
DAILY_RESET_COOL = True
ROUND = str(os.environ.get("BT_ROUND") or "j1")
TAG = f"F_flip05_sl10_jun26_ovn_{ROUND}_s8_eq{int(EQ0)}_min{int(MIN_EQ)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
LOG = FLOW / f"{TAG}.log"

# Gate: Jun rescue; Mar/Apr don't collapse vs living *mfb* (~530/545)
JUN_CUT = float(os.environ.get("BT_JUN_CUT") or 400)
MAR_CUT = float(os.environ.get("BT_MAR_CUT") or 480)
APR_CUT = float(os.environ.get("BT_APR_CUT") or 480)

WINDOWS_ALL = [
    ("jun26", "2026-06-01", "2026-07-01"),
    ("mar26", "2026-03-01", "2026-04-01"),
    ("apr26", "2026-04-01", "2026-05-01"),
    ("feb26", "2026-02-01", "2026-03-01"),
    ("jan26", "2026-01-01", "2026-02-01"),
    ("sep25", "2025-09-01", "2025-10-01"),
]

# Living best-Jun star stack
BASE = {
    "short_sl_board_cool_bj_day": True,
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
    "major_flat_min_btc": 0.01,
    "trail_arm": 0.05,
    "trail_gap": 0.005,
}

# Round packs (env BT_ROUND=j1|j2|j3|j4)
PACKS: dict[str, list[tuple[str, dict]]] = {
    "j1": [
        ("base", dict(BASE)),
        ("mfb15", {**BASE, "major_flat_min_btc": 0.015}),
        ("mfb20", {**BASE, "major_flat_min_btc": 0.02}),
        ("mfb25", {**BASE, "major_flat_min_btc": 0.025}),
        ("mfb30", {**BASE, "major_flat_min_btc": 0.03}),
        ("nfl", {**BASE, "flat_loss_bj_open": False}),
        ("nomf", {**BASE, "flat_short_on_major_up": False}),
        ("flong", {**BASE, "major_flat_only_if_flow_long": True}),
        ("mfb20_nfl", {**BASE, "major_flat_min_btc": 0.02, "flat_loss_bj_open": False}),
        ("flong_mfb20", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "major_flat_min_btc": 0.02,
        }),
        ("flong_nfl", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "flat_loss_bj_open": False,
        }),
        ("dx03", {**BASE, "div_exit_thr": 0.03, "div_entry_thr": 0.03}),
    ],
    "j2": [
        ("flong_mfb20_nfl", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "major_flat_min_btc": 0.02,
            "flat_loss_bj_open": False,
        }),
        ("flong_mfb25", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "major_flat_min_btc": 0.025,
        }),
        ("flong_fc4", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "major_flat_short_cool_h": 4.0,
        }),
        ("nomf_nfl", {**BASE, "flat_short_on_major_up": False, "flat_loss_bj_open": False}),
        ("mfb30_nfl", {**BASE, "major_flat_min_btc": 0.03, "flat_loss_bj_open": False}),
        ("nocs_flong", {
            **BASE,
            "consec_sl_cap": 0,
            "consec_sl_flat": False,
            "major_flat_only_if_flow_long": True,
        }),
        ("flong_dx03", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "div_exit_thr": 0.03,
            "div_entry_thr": 0.03,
        }),
        ("dsl2_flong_mfb20", {
            "short_sl_board_cool_bj_day": True,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
            "major_flat_min_btc": 0.02,
            "major_flat_only_if_flow_long": True,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
        }),
        ("a5g05_mfb_flong", {
            "short_sl_board_cool_bj_day": True,
            "major_flat_min_btc": 0.01,
            "major_flat_only_if_flow_long": True,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
        }),
        ("a5g05_mfb20_flong_nfl", {
            "short_sl_board_cool_bj_day": True,
            "major_flat_min_btc": 0.02,
            "major_flat_only_if_flow_long": True,
            "flat_loss_bj_open": False,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
        }),
    ],
    "j3": [
        # widen trail a bit on best structural flags (fill after j1/j2)
        ("flong_a5g10", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "trail_gap": 0.01,
        }),
        ("flong_mfb20_a5g10", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "major_flat_min_btc": 0.02,
            "trail_gap": 0.01,
        }),
        ("flong_mfb20_nfl_a5g10", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "major_flat_min_btc": 0.02,
            "flat_loss_bj_open": False,
            "trail_gap": 0.01,
        }),
        ("nomf_a5g10", {
            **BASE,
            "flat_short_on_major_up": False,
            "trail_gap": 0.01,
        }),
        ("flong_mfb15_nfl", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "major_flat_min_btc": 0.015,
            "flat_loss_bj_open": False,
        }),
        ("flong_bjflcool2", {
            **BASE,
            "major_flat_only_if_flow_long": True,
            "bj_flat_loss_short_cool_h": 2.0,
        }),
    ],
    # Contrast: skip-new-short signals (躲亏类，非主动方向)
    "jh1": [
        ("base", dict(BASE)),
        ("h1_1pct", {**BASE, "skip_short_after_btc_h1_thr": 0.01}),
        ("h1_05pct", {**BASE, "skip_short_after_btc_h1_thr": 0.005}),
        ("day_1pct", {**BASE, "skip_short_btc_day_ret": 0.01}),
        ("day_05pct", {**BASE, "skip_short_btc_day_ret": 0.005}),
        ("h1_1_flong", {
            **BASE,
            "skip_short_after_btc_h1_thr": 0.01,
            "major_flat_only_if_flow_long": True,
        }),
        ("day_1_flong", {
            **BASE,
            "skip_short_btc_day_ret": 0.01,
            "major_flat_only_if_flow_long": True,
        }),
        ("h1_1_nomf", {
            **BASE,
            "skip_short_after_btc_h1_thr": 0.01,
            "flat_short_on_major_up": False,
        }),
    ],
    # Direction: lower day_flow thr so hedge side actually flips long
    # (not unlock tight×flip while flow stays short — that crushed Sep)
    "jdir": [
        ("base", dict(BASE)),
        ("thr05", {
            **BASE,
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
        }),
        ("thr03", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
        }),
        ("thr02", {
            **BASE,
            "day_flow_btc_thr": 0.002,
            "day_regime_red_thr": 0.002,
            "day_regime_recover_thr": 0.001,
        }),
        ("thr05_flong", {
            **BASE,
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
            "major_flat_only_if_flow_long": True,
        }),
        ("thr03_flong", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
        }),
        ("thr03_band", {
            **BASE,
            "day_flow_mode": "hedge_band_day_open",
            "day_flow_btc_thr": 0.003,
            "day_flow_btc_hard_thr": 0.006,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
        }),
    ],
    # Direction round 2: break flip_long early-return deadlock; majors avg; noflip
    "jdir2": [
        ("base", dict(BASE)),
        ("noflip", {**BASE, "major_up_flip_long": False}),
        ("avg", {**BASE, "majors_ref": "avg"}),
        ("avg_thr05", {
            **BASE,
            "majors_ref": "avg",
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
        }),
        ("avg_thr03", {
            **BASE,
            "majors_ref": "avg",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
        }),
        ("noflip_thr05", {
            **BASE,
            "major_up_flip_long": False,
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
        }),
        ("noflip_avg_thr05", {
            **BASE,
            "major_up_flip_long": False,
            "majors_ref": "avg",
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
        }),
        ("noflip_avg_thr03", {
            **BASE,
            "major_up_flip_long": False,
            "majors_ref": "avg",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
        }),
        ("btc_thr05", {
            **BASE,
            "majors_ref": "btc",
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
        }),
        ("noflip_avg_thr05_flong", {
            **BASE,
            "major_up_flip_long": False,
            "majors_ref": "avg",
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
            "major_flat_only_if_flow_long": True,
        }),
    ],
    # Direction round 3: hour board side, band, split, trail on best dir flags
    "jdir3": [
        ("hour_board", {
            **BASE,
            "day_flow_mode": "hour_board_count",
            "major_up_flip_long": False,
            "majors_ref": "avg",
        }),
        ("hour_board_keep", {
            **BASE,
            "day_flow_mode": "hour_board_count_keep",
            "major_up_flip_long": False,
            "majors_ref": "avg",
        }),
        ("hour_btc_ret05", {
            **BASE,
            "day_flow_mode": "hour_btc_ret",
            "day_flow_btc_thr": 0.005,
            "major_up_flip_long": False,
            "majors_ref": "avg",
        }),
        ("hour_green_long", {
            **BASE,
            "day_flow_mode": "hour_red_short_or_green_long_losers",
            "major_up_flip_long": False,
            "majors_ref": "avg",
        }),
        ("avg_thr05_a5g10", {
            **BASE,
            "majors_ref": "avg",
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
            "major_up_flip_long": False,
            "trail_arm": 0.05,
            "trail_gap": 0.01,
        }),
        ("avg_thr03_a5g10_flong", {
            **BASE,
            "majors_ref": "avg",
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_up_flip_long": False,
            "major_flat_only_if_flow_long": True,
            "trail_arm": 0.05,
            "trail_gap": 0.01,
        }),
        ("band_soft05", {
            **BASE,
            "day_flow_mode": "hedge_band_day_open",
            "day_flow_btc_thr": 0.005,
            "day_flow_btc_hard_thr": 0.01,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
            "majors_ref": "avg",
            "major_up_flip_long": False,
        }),
        ("band_soft03_hs", {
            **BASE,
            "day_flow_mode": "hedge_band_day_open_hs",
            "day_flow_btc_thr": 0.003,
            "day_flow_btc_hard_thr": 0.006,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "majors_ref": "avg",
            "major_up_flip_long": False,
        }),
        ("split_thr05", {
            **BASE,
            "day_flow_mode": "hedge_split_day_open",
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
            "majors_ref": "avg",
            "major_up_flip_long": False,
        }),
        ("split_flat_thr05", {
            **BASE,
            "day_flow_mode": "hedge_split_day_open_flat",
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
            "majors_ref": "avg",
            "major_up_flip_long": False,
        }),
    ],
    # Mar-protect around thr03_flong (Jun708 proven, Mar/Apr crushed; keep long=0 path)
    "jmar": [
        ("thr03_flong", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
        }),
        ("thr04_flong", {
            **BASE,
            "day_flow_btc_thr": 0.004,
            "day_regime_red_thr": 0.004,
            "day_regime_recover_thr": 0.002,
            "major_flat_only_if_flow_long": True,
        }),
        ("thr05_flong", {
            **BASE,
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.005,
            "day_regime_recover_thr": 0.0025,
            "major_flat_only_if_flow_long": True,
        }),
        ("thr03_flong_mfb10", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "major_flat_min_btc": 0.01,
        }),
        ("thr03_flong_a5g10", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "trail_arm": 0.05,
            "trail_gap": 0.01,
        }),
        ("thr04_flong_a5g10", {
            **BASE,
            "day_flow_btc_thr": 0.004,
            "day_regime_red_thr": 0.004,
            "day_regime_recover_thr": 0.002,
            "major_flat_only_if_flow_long": True,
            "trail_arm": 0.05,
            "trail_gap": 0.01,
        }),
        ("thr03_flong_dsl2", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "daily_sl_cap": 2,
            "daily_sl_flat": True,
            "trail_arm": 0.05,
            "trail_gap": 0.005,
        }),
        ("thr03_only", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
        }),
        ("thr03_flong_nomf", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "flat_short_on_major_up": False,
        }),
        ("thr03_flong_nfc", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.003,
            "day_regime_recover_thr": 0.0015,
            "major_flat_only_if_flow_long": True,
            "major_flat_short_cool_h": 0.0,
        }),
    ],
    # Decouple: thr↓ for day_flow only; keep regime 1%; or soft skip_major block
    "jreg": [
        ("thr03f_reg01", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.01,
            "day_regime_recover_thr": 0.005,
            "major_flat_only_if_flow_long": True,
        }),
        ("thr04f_reg01", {
            **BASE,
            "day_flow_btc_thr": 0.004,
            "day_regime_red_thr": 0.01,
            "day_regime_recover_thr": 0.005,
            "major_flat_only_if_flow_long": True,
        }),
        ("thr05f_reg01", {
            **BASE,
            "day_flow_btc_thr": 0.005,
            "day_regime_red_thr": 0.01,
            "day_regime_recover_thr": 0.005,
            "major_flat_only_if_flow_long": True,
        }),
        ("blk03", {
            **BASE,
            "skip_major_up": 0.003,
            "major_up_flip_long": False,
        }),
        ("blk05", {
            **BASE,
            "skip_major_up": 0.005,
            "major_up_flip_long": False,
        }),
        ("blk03_flong", {
            **BASE,
            "skip_major_up": 0.003,
            "major_up_flip_long": False,
            "major_flat_only_if_flow_long": True,
        }),
        ("thr03f_reg01_a5g10", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.01,
            "day_regime_recover_thr": 0.005,
            "major_flat_only_if_flow_long": True,
            "trail_arm": 0.05,
            "trail_gap": 0.01,
        }),
        ("hour_board_flong", {
            **BASE,
            "day_flow_mode": "hour_board_count",
            "major_flat_only_if_flow_long": True,
            "major_up_flip_long": False,
        }),
        ("hour_btc05_flong", {
            **BASE,
            "day_flow_mode": "hour_btc_ret",
            "day_flow_btc_thr": 0.005,
            "major_flat_only_if_flow_long": True,
            "major_up_flip_long": False,
        }),
        ("thr03f_reg01_blk03", {
            **BASE,
            "day_flow_btc_thr": 0.003,
            "day_regime_red_thr": 0.01,
            "day_regime_recover_thr": 0.005,
            "skip_major_up": 0.003,
            "major_up_flip_long": False,
            "major_flat_only_if_flow_long": True,
        }),
    ],
}

_ONLY_V = {
    x.strip() for x in str(os.environ.get("BT_VARIANTS") or "").split(",") if x.strip()
}
_ONLY_W = {
    x.strip() for x in str(os.environ.get("BT_WINDOWS") or "").split(",") if x.strip()
}
# default windows: jun+mar+apr; set BT_WINDOWS=all for 6w
if str(os.environ.get("BT_WINDOWS") or "").strip().lower() == "all":
    WINS = list(WINDOWS_ALL)
elif _ONLY_W:
    WINS = [w for w in WINDOWS_ALL if w[0] in _ONLY_W]
else:
    WINS = [w for w in WINDOWS_ALL if w[0] in ("jun26", "mar26", "apr26")]

VARIANTS_ALL = PACKS.get(ROUND) or PACKS["j1"]
VARIANTS = [v for v in VARIANTS_ALL if (not _ONLY_V or v[0] in _ONLY_V)]
_WORKER: dict = {}


def _log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    FLOW.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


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
    soft = 0.01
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
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=float(soft),
        hedge_flip_free_slots=4,
        daily_reset_cool=bool(DAILY_RESET_COOL),
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=float(base.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(LEVER),
        allow_mid_refill=True,
        flat_all_bj_open=False,
        flat_loss_bj_open=True,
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
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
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
            "n_day_sl_flat": int(r.get("n_day_sl_flat") or 0),
            "n_major_flat": int(r.get("n_major_flat") or 0),
            "daily_path": str(daily_path),
            "overlay": dict(overlay or {}),
        }
        _log(
            f"OK {key} eq={eq:.1f} pnl={eq - EQ0:+.1f} "
            f"trail={out['n_trail']} sl_s={out['n_sl_short']} "
            f"mflat={out['n_major_flat']} long={out['n_enter_long']}"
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
    stack = _load_stack()
    jobs = [
        (vtag, overlay, lab, s, e)
        for vtag, overlay in VARIANTS
        for lab, s, e in WINS
    ]
    keep = min(_ms(w[1]) for w in WINS)
    last = max(_ms(w[2]) for w in WINS) - bt.HOUR_MS
    _log(
        f"START {TAG} jobs={len(jobs)} workers={WORKERS} "
        f"variants={[v[0] for v in VARIANTS]} wins={[w[0] for w in WINS]} "
        f"gate jun>={JUN_CUT} mar>={MAR_CUT} apr>={APR_CUT}"
    )
    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=WORKERS, initializer=_init, initargs=(keep, last, stack)
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            results.append(fut.result())
    results.sort(key=lambda r: (str(r.get("variant")), str(r.get("label"))))
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    months = [w[0] for w in WINS]
    lines = [
        TAG,
        f"parity: cs2_mfb10 base ± probes | Jun>={JUN_CUT} Mar>={MAR_CUT} Apr>={APR_CUT}",
        "",
    ]
    hdr = f"{'variant':<22}" + "".join(f"{m:>9}" for m in months) + "  gate"
    lines.append(hdr)
    by_v: dict[str, dict[str, float]] = {}
    for r in results:
        by_v.setdefault(str(r.get("variant")), {})[str(r.get("label"))] = float(
            r.get("equity_end") or 0
        )
    ranked = sorted(
        by_v.items(),
        key=lambda kv: (-kv[1].get("jun26", 0), -kv[1].get("mar26", 0)),
    )
    for v, eqs in ranked:
        cells = "".join(f"{eqs.get(m, 0.0):9.1f}" for m in months)
        gate = []
        jun = eqs.get("jun26", 0.0)
        mar = eqs.get("mar26", 0.0)
        apr = eqs.get("apr26", 0.0)
        if jun >= JUN_CUT:
            gate.append("JUN_OK")
        else:
            gate.append("JUN_FAIL")
        if "mar26" in eqs:
            gate.append("MAR_OK" if mar >= MAR_CUT else "MAR_FAIL")
        if "apr26" in eqs:
            gate.append("APR_OK" if apr >= APR_CUT else "APR_FAIL")
        if (
            jun >= JUN_CUT
            and ("mar26" not in eqs or mar >= MAR_CUT)
            and ("apr26" not in eqs or apr >= APR_CUT)
        ):
            gate.append("PASS")
        lines.append(f"{v:<22}{cells}  {','.join(gate)}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _log(f"DONE {OUT}")
    print("\n".join(lines), flush=True)

    # hint next round
    passes = [
        v
        for v, eqs in by_v.items()
        if eqs.get("jun26", 0) >= JUN_CUT
        and eqs.get("mar26", 0) >= MAR_CUT
        and eqs.get("apr26", 0) >= APR_CUT
    ]
    if passes:
        _log(f"PASS variants={passes} → run BT_WINDOWS=all for regression")
    else:
        best = ranked[0][0] if ranked else None
        _log(f"no PASS; best_jun={best} jun={by_v.get(best or '', {}).get('jun26')}")


if __name__ == "__main__":
    main()
