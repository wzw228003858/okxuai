#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""No fixed TP — trailing stop locks profit (eq-max).

tp=0; hard SL until trail arms; then floor = max(0, peak - gap).
Dual book both_sides = opportunistic |ret| fill, max_slots=8 (no fixed L/S split).
"""
from __future__ import annotations

import csv
import gc
import json
import os
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

EQ0 = float(os.environ.get("BT_EQ0") or 500)
UNTIL_DAY = str(os.environ.get("BT_UNTIL_DAY") or "2025-10-31").strip()
LEVER = float(bt.LEVER)
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_opt_trailmax_precise1m_eq{int(EQ0)}_until{UNTIL_DAY.replace('-', '')}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

_RC = dict(
    daily_sl_cap=1,
    major_reclaim_day_open=True,
    flat_short_on_major_up=True,
    major_up_sticky_day=True,
    skip_major_up=0.015,
    tp=0.03,
    sl=0.10,
    board_rank_h=24,
    day_flow_mode="off",
    trail_arm=0.0,
    trail_gap=0.01,
    trail_sl_init=0.0,
    trail_cool_h=0.0,
)


def _c(**kw):
    d = dict(_RC)
    d.update(kw)
    return d


def _book(sl: float) -> float:
    return float(sl) * float(LEVER)


# tp=0 → no fixed take-profit; trail locks runners.
_NOTP = dict(tp=0.0)

VARIANTS = [
    # baselines (fixed TP)
    ("rc_tp3", _c()),
    ("rc_r6_tp3", _c(board_rank_h=6)),
    # short-only noTP trail
    ("s_a2g05", _c(**_NOTP, board_rank_h=6, trail_arm=0.02, trail_gap=0.005, trail_cool_h=4.0)),
    ("s_a2g1", _c(**_NOTP, board_rank_h=6, trail_arm=0.02, trail_gap=0.01, trail_cool_h=4.0)),
    ("s_a3g05", _c(**_NOTP, board_rank_h=6, trail_arm=0.03, trail_gap=0.005, trail_cool_h=4.0)),
    ("s_a3g1", _c(**_NOTP, board_rank_h=6, trail_arm=0.03, trail_gap=0.01, trail_cool_h=4.0)),
    ("s_a4g1", _c(**_NOTP, board_rank_h=6, trail_arm=0.04, trail_gap=0.01, trail_cool_h=4.0)),
    ("s_a5g15", _c(**_NOTP, board_rank_h=6, trail_arm=0.05, trail_gap=0.015, trail_cool_h=4.0)),
    # early tighter SL until armed
    ("s_a2g05_e7", _c(
        **_NOTP, board_rank_h=6, trail_arm=0.02, trail_gap=0.005,
        trail_sl_init=0.07, trail_cool_h=4.0,
    )),
    ("s_a3g05_e7", _c(
        **_NOTP, board_rank_h=6, trail_arm=0.03, trail_gap=0.005,
        trail_sl_init=0.07, trail_cool_h=4.0,
    )),
    # dual opportunistic + noTP trail
    ("both_a2g05", _c(
        **_NOTP, day_flow_mode="both_sides", board_rank_h=6,
        trail_arm=0.02, trail_gap=0.005, trail_cool_h=4.0,
    )),
    ("both_a2g1", _c(
        **_NOTP, day_flow_mode="both_sides", board_rank_h=6,
        trail_arm=0.02, trail_gap=0.01, trail_cool_h=4.0,
    )),
    ("both_a3g05", _c(
        **_NOTP, day_flow_mode="both_sides", board_rank_h=6,
        trail_arm=0.03, trail_gap=0.005, trail_cool_h=4.0,
    )),
    ("both_a3g1", _c(
        **_NOTP, day_flow_mode="both_sides", board_rank_h=6,
        trail_arm=0.03, trail_gap=0.01, trail_cool_h=4.0,
    )),
    ("both_a4g1", _c(
        **_NOTP, day_flow_mode="both_sides", board_rank_h=6,
        trail_arm=0.04, trail_gap=0.01, trail_cool_h=4.0,
    )),
    ("bothh_a2g05", _c(
        **_NOTP, day_flow_mode="both_sides_hour", board_rank_h=6,
        trail_arm=0.02, trail_gap=0.005, trail_cool_h=4.0,
    )),
    # dual + early SL
    ("both_a2g05_e7", _c(
        **_NOTP, day_flow_mode="both_sides", board_rank_h=6,
        trail_arm=0.02, trail_gap=0.005, trail_sl_init=0.07, trail_cool_h=4.0,
    )),
    # wider rank window
    ("both_r12_a2g05", _c(
        **_NOTP, day_flow_mode="both_sides", board_rank_h=12,
        trail_arm=0.02, trail_gap=0.005, trail_cool_h=4.0,
    )),
]

_WORKER: dict = {}


def _load_deny() -> set[str]:
    out: set[str] = set()
    if not DENY_PATH.exists():
        return out
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    for x in raw.get("instruments") or []:
        if str(x).strip():
            out.add(str(x).strip())
    for b in raw.get("bases") or []:
        b = str(b).strip().upper()
        if b and "-" not in b:
            out.add(f"{b}-USDT-SWAP")
    return out


def _init(keep_ms: int, last_ms: int, deny_list: list[str]) -> None:
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.30)
    bt.TOP_N = 5
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER.update(maps=maps, stamps=stamps, intrabar=ib, deny=set(deny_list))


def _run_one(label: str, ov: dict) -> dict:
    maps, stamps, ib, deny = (
        _WORKER["maps"],
        _WORKER["stamps"],
        _WORKER["intrabar"],
        _WORKER["deny"],
    )
    gc.collect()
    daily_path = FLOW / f"{TAG}_{label}_daily.csv"
    tp = float(ov.get("tp", 0.03))
    sl = float(ov.get("sl", 0.10))
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": tp,
        "sl": sl,
        "lever": LEVER,
        "max_slots": 8,
        "max_hold_h": 18,
        "sl_cool_h": 1.0,
        "tp_reentry": "immediate",
        "entry_window_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": ib,
        "eq0": EQ0,
        "consec_sl_cap": 3,
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": 0.17,
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "daily_sl_cap": int(ov.get("daily_sl_cap", 1) or 0),
        "skip_major_up": float(ov.get("skip_major_up", 0) or 0),
        "skip_major_mode": "btc",
        "major_up_ref": "day_open",
        "flat_short_on_major_up": bool(ov.get("flat_short_on_major_up", False)),
        "major_up_sticky_day": bool(ov.get("major_up_sticky_day", False)),
        "major_reclaim_day_open": bool(ov.get("major_reclaim_day_open", False)),
        "board_rank_h": int(ov.get("board_rank_h", 24) or 24),
        "day_flow_mode": str(ov.get("day_flow_mode", "off") or "off"),
        "day_flow_btc_thr": 0.0,
        "trail_arm": float(ov.get("trail_arm", 0) or 0),
        "trail_gap": float(ov.get("trail_gap", 0.01) or 0.01),
        "trail_sl_init": float(ov.get("trail_sl_init", 0) or 0),
        "trail_cool_h": float(ov.get("trail_cool_h", 0) or 0),
        "board_displace_filter": True,
        "min_list_age_days": 30.0,
        "stop_at_min_eq": True,
        "eod_flat": True,
        "exit_slip": float(a6.SLIP),
        "sl_book_margin": _book(sl),
        "allow_mid_refill": True,
        "flat_all_bj_open": True,
        "daily_path": daily_path,
        "keep_trades": False,
    }
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    day_pnl = {}
    if daily_path.exists():
        for row in csv.DictReader(daily_path.open(encoding="utf-8-sig")):
            day_pnl[str(row.get("日期") or "")] = float(row.get("当日盈亏") or 0)
    n_tp = int(r.get("n_tp") or 0)
    n_sl = int(r.get("n_sl") or 0)
    n_trail = int(r.get("n_trail") or 0)
    n_win = n_tp + n_trail
    wr = (n_win / (n_win + n_sl) * 100.0) if (n_win + n_sl) else 0.0
    return {
        "label": label,
        "equity_end": float(r.get("equity_end") or 0),
        "dd": float(r.get("dd") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "n_enter_long": int(r.get("n_enter_long") or 0),
        "n_enter_day_flow_long": int(r.get("n_enter_day_flow_long") or 0),
        "n_tp": n_tp,
        "n_sl": n_sl,
        "n_trail": n_trail,
        "wr": round(wr, 1),
        "tp": tp,
        "sl": sl,
        "trail_arm": float(ov.get("trail_arm", 0) or 0),
        "trail_gap": float(ov.get("trail_gap", 0) or 0),
        "rank_h": int(ov.get("board_rank_h", 24) or 24),
        "day_flow": str(ov.get("day_flow_mode", "off")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "day_pnl": day_pnl,
        "error": None,
    }


def _job(item):
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {
            "label": lab,
            "error": (str(e) or type(e).__name__) + " | " + traceback.format_exc(limit=6),
            "equity_end": 0.0,
            "day_pnl": {},
        }


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    deny = _load_deny()
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps0)
    last = int(stamps_all[-1])
    t0 = int(last - 365 * bt.DAY_MS)
    dt_u = datetime.strptime(UNTIL_DAY, "%Y-%m-%d").replace(tzinfo=bt.BJ)
    last = min(last, int(dt_u.timestamp() * 1000) + bt.DAY_MS - bt.HOUR_MS)
    del maps0, stamps_all
    gc.collect()

    n = len(VARIANTS)
    workers = min(int(os.environ.get("BT_WORKERS") or 6), n)
    print(f"OPT trailmax | until={UNTIL_DAY} jobs={n} workers={workers}", flush=True)

    rows = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, last, list(deny))
    ) as ex:
        futs = {ex.submit(_job, it): it[0] for it in VARIANTS}
        done = 0
        for fut in as_completed(futs):
            done += 1
            lab = futs[fut]
            row = fut.result()
            rows.append(row)
            print(
                f"[{done}/{n}] {lab}: eq={row.get('equity_end')} "
                f"trail={row.get('n_trail')} long={row.get('n_enter_day_flow_long')} "
                f"stop={row.get('stopped_min_eq_day')} err={row.get('error')}",
                flush=True,
            )

    ok = [r for r in rows if not r.get("error")]
    ok.sort(key=lambda r: float(r.get("equity_end") or 0), reverse=True)
    base = next((r for r in rows if r.get("label") == "rc_tp3"), {})
    be = float(base.get("equity_end") or 0)

    lines = [
        f"=== {TAG} ===",
        f"until={UNTIL_DAY} objective=equity_end tp=0 + trailing stop",
        f"base rc_tp3 eq={be}",
        "",
        f"{'rk':3} {'label':18} {'eq':>8} {'dd':>6} {'wr':>5} {'tr':>5} "
        f"{'arm':>4} {'gap':>4} {'vs':>8}",
    ]
    for i, r in enumerate(ok, 1):
        eq = float(r.get("equity_end") or 0)
        lines.append(
            f"{i:<3} {str(r.get('label'))[:18]:18} {eq:8.1f} "
            f"{float(r.get('dd') or 0):6.1f} {float(r.get('wr') or 0):5.1f} "
            f"{int(r.get('n_trail') or 0):5d} "
            f"{float(r.get('trail_arm') or 0)*100:4.1f} "
            f"{float(r.get('trail_gap') or 0)*100:4.1f} "
            f"{eq - be:+8.1f}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT.write_text(
        json.dumps({"tag": TAG, "rows": ok}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
