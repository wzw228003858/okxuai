#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现网 F_sl10 · 最近1年 · 复利权益 + 每日权益 CSV.

Align recommend_F_sl10.json: anytime 8slot TP3/SL10 hold18, melt17%,
consecSL 3→12h flat, SL cool 1h, deny ON, min_list_age 30d, min_vol=20e6,
min_abs=5%, entry_block_last 480, displace ON, compound eq*0.95/8 seed 500.
Window: last 1y only (no r12).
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

# Tip/sync unless explicitly skipped by caller
os.environ.pop("BT_SKIP_TIP", None)
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = 0.17
COARSE = os.environ.get("BT_COARSE", "").strip().lower() in {"1", "true", "yes", "on"}
EOD_FLAT = os.environ.get("BT_EOD_FLAT", "1").strip().lower() in {"1", "true", "yes", "on"}
MIN_VOL = float(os.environ.get("BT_MIN_VOL") or 20e6)
MIN_ABS = float(os.environ.get("BT_MIN_ABS") or 0.05)
# SL: price 10% ≈ 50% margin @5x; book 50% + market exit slip (not 60% lump).
SL_BOOK_M = float(os.environ.get("BT_SL_BOOK_MARGIN") or a6.SL_BOOK_MARGIN)
_EXIT_RAW = os.environ.get("BT_EXIT_SLIP")
EXIT_SLIP = float(_EXIT_RAW) if _EXIT_RAW not in (None, "") else float(a6.SLIP)
_BT_START = (os.environ.get("BT_START") or "").strip()
_BT_END = (os.environ.get("BT_END") or "").strip()

FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"


def _run_tag() -> str:
    mode = "coarse" if COARSE else "intrabar"
    if _BT_START and _BT_END:
        a = _BT_START.replace("-", "")
        b = _BT_END.replace("-", "")
        return f"F_sl10_live_{a}_{b}_{mode}"
    return f"F_sl10_live_last1y_{mode}"


TAG = _run_tag()
OUT = FLOW / f"{TAG}_eq{int(round(EQ0))}.json"
TXT = FLOW / f"{TAG}_eq{int(round(EQ0))}.txt"
DAILY = FLOW / f"{TAG}_eq{int(round(EQ0))}_daily.csv"


def _load_deny() -> set[str]:
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    insts = list(raw.get("instruments") or [])
    if not insts:
        for b in raw.get("bases") or []:
            insts.append(f"{str(b).upper()}-USDT-SWAP")
    return set(str(x) for x in insts if x)


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    deny = _load_deny()

    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = MIN_VOL
    bt.GATES["min_abs_ret"] = MIN_ABS
    bt.GATES["max_abs_ret"] = 0.30

    mode = "coarse 1H SL-before-TP" if COARSE else "intrabar dual-touch drill"
    win_label = (
        f"{_BT_START}→{_BT_END}" if (_BT_START and _BT_END) else "last1y"
    )
    print(
        f"parity: live F_sl10 {win_label} | {mode} | "
        f"aligned=[full universe, compound eq*0.95/{MAX_SLOTS}, "
        f"min_vol={MIN_VOL:g}, min_abs={MIN_ABS}, deny n={len(deny)}, "
        f"melt{MELT:.0%}, consecSL3→12h, entry_block_last=480, "
        f"sl_book={SL_BOOK_M:.0%}+exit_slip={EXIT_SLIP}] "
        f"approx=[BT board=1H open24 not live ticker freeze; no hist Top250]",
        flush=True,
    )
    print("loading panel (universe sync unless BT_SKIP_UNIVERSE_SYNC=1)…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()

    stamps_all = ob._all_hour_stamps(maps)
    if _BT_START and _BT_END:
        t0 = int(
            datetime.strptime(_BT_START, "%Y-%m-%d")
            .replace(tzinfo=BJ)
            .timestamp()
            * 1000
        )
        last = int(
            (
                datetime.strptime(_BT_END, "%Y-%m-%d").replace(tzinfo=BJ)
                + timedelta(hours=23)
            ).timestamp()
            * 1000
        )
    else:
        last = int(stamps_all[-1])
        t0 = int(last - 365 * bt.DAY_MS)
    maps = h18._trim(maps, t0 - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= last]
    del stamps_all
    gc.collect()

    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d}"
    )
    print(
        f"hours={len(stamps)} insts={len(maps)} range={rng} eq0={EQ0} "
        f"daily→{DAILY.name}",
        flush=True,
    )

    ib = None
    if not COARSE:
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
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        daily_path=DAILY,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=bool(_BT_START and _BT_END),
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

    daily = list(r.get("daily") or [])
    summary = {
        "label": TAG,
        "pack": "recommend_F_sl10 live-aligned",
        "window": win_label,
        "range": r.get("range") or rng,
        "eq0": EQ0,
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "gates": {
            "min_vol": MIN_VOL,
            "min_abs_ret": MIN_ABS,
            "min_disp": 0.08,
            "max_abs_ret": 0.30,
        },
        "deny_n": len(deny),
        "deny_file": DENY_PATH.name,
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
        "n_skip_displace": r.get("n_skip_displace"),
        "n_day_melt": r.get("n_day_melt"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "blew": r.get("blew"),
        "n_days": len(daily),
        "daily_csv": str(DAILY),
        "trades": r.get("trades") or [],
        "parity": {
            "aligned": [
                "full USDT-SWAP 1H panel",
                "compound eq*0.95/8",
                "deny + min_list_age 30d 顺延",
                "melt17% / consecSL / SL cool 1h / entry_block_last 480",
                f"min_vol={MIN_VOL:g} (live recommend)",
            ],
            "approx": [
                "BT board=1H open24 (live=ticker freeze)",
                "no hist Top250 snapshots",
                *(
                    ["coarse 1H dual-touch → SL before TP"]
                    if COARSE
                    else ["intrabar offline drill"]
                ),
            ],
        },
    }
    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # Compact daily peek: first 5 / last 5 / worst 10 / best 10
    by_pnl = sorted(daily, key=lambda d: float(d.get("day_pnl") or 0))
    worst10 = by_pnl[:10]
    best10 = list(reversed(by_pnl[-10:]))

    def _row(d: dict) -> str:
        return (
            f"{d.get('day')} eq={float(d.get('mtm') or d.get('eq') or 0):.1f} "
            f"pnl={float(d.get('day_pnl') or 0):+.1f} "
            f"ret={float(d.get('day_ret_pct') or 0):+.2f}% "
            f"ent={int(d.get('n_enter') or 0)} "
            f"tp={int(d.get('n_tp') or 0)} sl={int(d.get('n_sl') or 0)}"
        )

    lines = [
        f"=== {TAG} last1y COMPOUND eq0={EQ0:g} ===",
        f"range={summary['range']}",
        f"end={summary['equity_end']} pnl={float(summary['pnl'] or 0):+.1f} "
        f"ret={float(summary.get('ret_pct') or 0):+.1f}% "
        f"dd={summary['dd']}% min={summary['min_eq']}",
        f"enter={summary['n_enter']} tp={summary['n_tp']} sl={summary['n_sl']} "
        f"maxhold={summary['n_maxhold']} win_exit%={summary['win_exit_pct']} "
        f"melt_days={summary['n_day_melt']} blew={summary['blew']}",
        f"deny_n={len(deny)} min_vol={MIN_VOL:g} min_abs={MIN_ABS} coarse={COARSE}",
        f"daily_days={len(daily)} → {DAILY}",
        "",
        "=== first 5 days ===",
        *[_row(d) for d in daily[:5]],
        "",
        "=== last 5 days ===",
        *[_row(d) for d in daily[-5:]],
        "",
        "=== worst 10 day_pnl ===",
        *[_row(d) for d in worst10],
        "",
        "=== best 10 day_pnl ===",
        *[_row(d) for d in best10],
        "",
        f"wrote {OUT}",
        f"daily {DAILY}",
    ]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
