#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Allow-list F_sl10 · whitelist-only · default Sep2025 month.

Full-universe open24 board + gates; deny = everything except ALLOW.
Compound eq*0.95/6; min_abs=2%; max_hold=24h; SL book 50% + exit_slip.
"""
from __future__ import annotations

import gc
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_SKIP_TIP", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "32")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = int(float(os.environ.get("BT_MAX_SLOTS") or 6))
MAX_HOLD_H = float(os.environ.get("BT_MAX_HOLD_H") or 24)
MELT = 0.17
COARSE = os.environ.get("BT_COARSE", "").strip().lower() in {"1", "true", "yes", "on"}
EOD_FLAT = os.environ.get("BT_EOD_FLAT", "1").strip().lower() in {"1", "true", "yes", "on"}
MIN_VOL = float(os.environ.get("BT_MIN_VOL") or 20e6)
MIN_ABS = float(os.environ.get("BT_MIN_ABS") or 0.02)
SL_BOOK_M = float(os.environ.get("BT_SL_BOOK_MARGIN") or a6.SL_BOOK_MARGIN)
_EXIT_RAW = os.environ.get("BT_EXIT_SLIP")
EXIT_SLIP = float(_EXIT_RAW) if _EXIT_RAW not in (None, "") else float(a6.SLIP)

START = (os.environ.get("BT_START") or "2025-09-01").strip()
END = (os.environ.get("BT_END") or "2025-09-30").strip()

ALLOW = {
    "RLS-USDT-SWAP",
    "DASH-USDT-SWAP",
    "SPACE-USDT-SWAP",
    "LAYER-USDT-SWAP",
    "ZKP-USDT-SWAP",
    "BILL-USDT-SWAP",
    "CHIP-USDT-SWAP",
    "APT-USDT-SWAP",
}

FLOW = ROOT / "runs" / "bt_flows"
TAG = (
    f"F_sl10_allow8_s{MAX_SLOTS}h{int(MAX_HOLD_H)}_abs{int(round(MIN_ABS * 100))}_"
    f"{START.replace('-', '')}_{END.replace('-', '')}_"
    + ("coarse" if COARSE else "intrabar")
)
OUT = FLOW / f"{TAG}_eq{int(round(EQ0))}.json"
TXT = FLOW / f"{TAG}_eq{int(round(EQ0))}.txt"
DAILY = FLOW / f"{TAG}_eq{int(round(EQ0))}_daily.csv"


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)

    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = MIN_VOL
    bt.GATES["min_abs_ret"] = MIN_ABS
    bt.GATES["max_abs_ret"] = 0.30

    mode = "coarse 1H SL-before-TP" if COARSE else "intrabar dual-touch drill"
    print(
        f"parity: live F_sl10 {START}→{END} | {mode} | "
        f"aligned=[full universe board, compound eq*0.95/{MAX_SLOTS}, "
        f"min_vol={MIN_VOL:g}, min_abs={MIN_ABS}, max_hold={MAX_HOLD_H:g}h, "
        f"ALLOW-only n={len(ALLOW)}, melt{MELT:.0%}, consecSL3→12h, "
        f"entry_block_last=480, sl_book={SL_BOOK_M:.0%}+exit_slip={EXIT_SLIP}] "
        f"approx=[BT board=1H open24; whitelist via deny=universe\\ALLOW; "
        f"fix123=fill_px/low24/force-intrabar]",
        flush=True,
    )
    print("allow:", " ".join(sorted(ALLOW)), flush=True)
    print("loading panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()

    present = sorted(ALLOW & set(maps.keys()))
    missing = sorted(ALLOW - set(maps.keys()))
    print(f"allow present={len(present)} missing={missing or 'none'}", flush=True)
    if not present:
        print("ERROR: none of allow-list in local 1H cache", flush=True)
        return 2

    # Full board ranking; only ALLOW can fill (others free-skip / 顺延).
    deny = set(maps.keys()) - ALLOW

    t0 = int(datetime.strptime(START, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)
    last = int(
        (
            datetime.strptime(END, "%Y-%m-%d").replace(tzinfo=BJ) + timedelta(hours=23)
        ).timestamp()
        * 1000
    )
    maps = h18._trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    if len(stamps) < 48:
        print(f"ERROR: too few hours={len(stamps)}", flush=True)
        return 3

    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(
        f"hours={len(stamps)} insts={len(maps)} deny={len(deny)} "
        f"range={rng} eq0={EQ0} daily→{DAILY.name}",
        flush=True,
    )

    # Issue#3: never run this pack coarse — dual-touch must drill; refill needs 1m.
    if COARSE:
        print("ERROR: BT_COARSE forbidden for allow8 (intrabar required)", flush=True)
        return 4
    from bt_intrabar import IntraBarResolver  # noqa: WPS433

    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
    ib.drop_cache_daily = True

    r = a6.simulate_6slot(
        maps,
        stamps,
        deny,
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=MAX_SLOTS,
        max_hold_h=MAX_HOLD_H,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        daily_path=DAILY,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=True,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        min_list_age_days=30.0,
        board_rank_h=24,
        board_refresh="hour",
        stop_at_min_eq=True,
        eod_flat=EOD_FLAT,
        exit_slip=EXIT_SLIP,
        sl_book_margin=SL_BOOK_M,
    )
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()

    # Per-allow coin attribution from trades if present
    by_inst: dict[str, dict] = {}
    for tr in r.get("trades") or r.get("legs") or []:
        inst = str(tr.get("inst") or tr.get("inst_id") or "")
        if not inst:
            continue
        st = by_inst.setdefault(
            inst, {"n": 0, "n_tp": 0, "n_sl": 0, "pnl": 0.0}
        )
        st["n"] += 1
        reason = str(tr.get("reason") or tr.get("exit") or "")
        if reason == "tp":
            st["n_tp"] += 1
        elif reason in ("sl", "liq"):
            st["n_sl"] += 1
        try:
            st["pnl"] += float(tr.get("pnl") or 0)
        except Exception:
            pass

    # Prefer inst_stats from engine
    ist = r.get("inst_stats") or {}
    coin_rows = []
    for inst in sorted(ALLOW):
        st = ist.get(inst) or by_inst.get(inst) or {}
        coin_rows.append(
            {
                "inst": inst,
                "n": int(st.get("n") or 0),
                "n_tp": int(st.get("n_tp") or 0),
                "n_sl": int(st.get("n_sl") or 0),
                "pnl": round(float(st.get("pnl") or 0), 2),
            }
        )

    summary = {
        "label": TAG,
        "pack": "recommend_F_sl10 live-aligned + ALLOW whitelist",
        "window": f"{START}→{END}",
        "range": r.get("range") or rng,
        "eq0": EQ0,
        "allow": sorted(ALLOW),
        "allow_present": present,
        "allow_missing": missing,
        "deny_n": len(deny),
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "gates": {
            "min_vol": MIN_VOL,
            "min_abs_ret": MIN_ABS,
            "min_disp": 0.08,
            "max_abs_ret": 0.30,
        },
        "sl_book_margin": SL_BOOK_M,
        "exit_slip": EXIT_SLIP,
        "coarse": COARSE,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": r.get("ret_pct"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_refill_mid": r.get("n_refill_mid"),
        "n_day_melt": r.get("n_day_melt"),
        "blew": r.get("blew"),
        "by_coin": coin_rows,
        "daily_csv": str(DAILY),
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== {TAG} COMPOUND eq0={EQ0:g} ===",
        f"range={summary['range']}",
        f"end={summary.get('equity_end')} pnl={summary.get('pnl')} "
        f"ret={summary.get('ret_pct')}% dd={summary.get('dd')}%",
        f"enter={summary.get('n_enter')} tp={summary.get('n_tp')} "
        f"sl={summary.get('n_sl')} maxhold={summary.get('n_maxhold')} "
        f"melt_days={summary.get('n_day_melt')} blew={summary.get('blew')}",
        f"allow={' '.join(sorted(x.split('-')[0] for x in ALLOW))}",
        "",
        "=== by coin ===",
    ]
    for row in coin_rows:
        lines.append(
            f"{row['inst'].split('-')[0]:8s} n={row['n']:4d} "
            f"tp={row['n_tp']:3d} sl={row['n_sl']:3d} pnl={row['pnl']:+.2f}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"\nwrote {OUT}", flush=True)
    print(f"daily {DAILY}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
