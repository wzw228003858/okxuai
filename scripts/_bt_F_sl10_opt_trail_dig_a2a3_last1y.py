#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trail dig focused on post-fix s_a2g05 / s_a3g05 neighborhood.

Memory-safe: default workers=2. last1y window. short-only.
"""
from __future__ import annotations

import csv
import gc
import json
import os
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

EQ0 = float(os.environ.get("BT_EQ0") or 500)
UNTIL_DAY = str(os.environ.get("BT_UNTIL_DAY") or "").strip()  # empty = full last1y
LEVER = float(bt.LEVER)
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
_win = f"until{UNTIL_DAY.replace('-', '')}" if UNTIL_DAY else "last1y"
TAG = f"F_sl10_trail_dig_a2a3_precise1m_eq{int(EQ0)}_{_win}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

_RC = dict(
    daily_sl_cap=1,
    major_reclaim_day_open=True,
    flat_short_on_major_up=True,
    major_up_sticky_day=True,
    skip_major_up=0.015,
    tp=0.0,
    sl=0.10,
    board_rank_h=6,
    day_flow_mode="off",
    trail_arm=0.02,
    trail_gap=0.005,
    trail_sl_init=0.0,
    trail_cool_h=4.0,
)


def _c(**kw):
    d = dict(_RC)
    d.update(kw)
    return d


def _book(sl: float) -> float:
    return float(sl) * float(LEVER)


# Seeds: s_a2g05 (arm2/gap0.5) and s_a3g05 (arm3/gap0.5) from last1y rerun.
VARIANTS = [
    # anchors (same as finishing rerun)
    ("a2g05", _c(trail_arm=0.02, trail_gap=0.005)),
    ("a3g05", _c(trail_arm=0.03, trail_gap=0.005)),
    # gap around a2
    ("a2g03", _c(trail_arm=0.02, trail_gap=0.003)),
    ("a2g08", _c(trail_arm=0.02, trail_gap=0.008)),
    ("a2g1", _c(trail_arm=0.02, trail_gap=0.01)),
    # gap around a3
    ("a3g03", _c(trail_arm=0.03, trail_gap=0.003)),
    ("a3g08", _c(trail_arm=0.03, trail_gap=0.008)),
    ("a3g1", _c(trail_arm=0.03, trail_gap=0.01)),
    # arm neighbors @ gap0.5
    ("a18g05", _c(trail_arm=0.018, trail_gap=0.005)),
    ("a22g05", _c(trail_arm=0.022, trail_gap=0.005)),
    ("a28g05", _c(trail_arm=0.028, trail_gap=0.005)),
    ("a35g05", _c(trail_arm=0.035, trail_gap=0.005)),
    # rank around both
    ("a2g05_r4", _c(trail_arm=0.02, trail_gap=0.005, board_rank_h=4)),
    ("a2g05_r8", _c(trail_arm=0.02, trail_gap=0.005, board_rank_h=8)),
    ("a3g05_r4", _c(trail_arm=0.03, trail_gap=0.005, board_rank_h=4)),
    ("a3g05_r8", _c(trail_arm=0.03, trail_gap=0.005, board_rank_h=8)),
    ("a3g05_r12", _c(trail_arm=0.03, trail_gap=0.005, board_rank_h=12)),
    # early SL / cool
    ("a2g05_e7", _c(trail_arm=0.02, trail_gap=0.005, trail_sl_init=0.07)),
    ("a3g05_e7", _c(trail_arm=0.03, trail_gap=0.005, trail_sl_init=0.07)),
    ("a3g05_c2", _c(trail_arm=0.03, trail_gap=0.005, trail_cool_h=2.0)),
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
    tp = float(ov.get("tp", 0.0))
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
        "board_rank_h": int(ov.get("board_rank_h", 6) or 6),
        "day_flow_mode": "off",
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
        "n_tp": n_tp,
        "n_sl": n_sl,
        "n_trail": n_trail,
        "wr": round(wr, 1),
        "trail_arm": float(ov.get("trail_arm", 0) or 0),
        "trail_gap": float(ov.get("trail_gap", 0) or 0),
        "rank_h": int(ov.get("board_rank_h", 6) or 6),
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
    if UNTIL_DAY:
        from datetime import datetime

        dt_u = datetime.strptime(UNTIL_DAY, "%Y-%m-%d").replace(tzinfo=bt.BJ)
        last = min(last, int(dt_u.timestamp() * 1000) + bt.DAY_MS - bt.HOUR_MS)
        t0 = int(last - 365 * bt.DAY_MS)
    del maps0, stamps_all
    gc.collect()

    n = len(VARIANTS)
    workers = min(int(os.environ.get("BT_WORKERS") or 2), n)
    print(
        f"OPT trail dig a2/a3 | win={_win} jobs={n} workers={workers} (mem-safe)",
        flush=True,
    )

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
                f"tr={row.get('n_trail')} stop={row.get('stopped_min_eq_day')} "
                f"err={row.get('error')}",
                flush=True,
            )

    ok = [r for r in rows if not r.get("error")]
    ok.sort(key=lambda r: float(r.get("equity_end") or 0), reverse=True)
    a2 = next((r for r in rows if r.get("label") == "a2g05"), {})
    a3 = next((r for r in rows if r.get("label") == "a3g05"), {})
    a2e = float(a2.get("equity_end") or 0)
    a3e = float(a3.get("equity_end") or 0)

    lines = [
        f"=== {TAG} ===",
        "focus neighborhood of s_a2g05 / s_a3g05; post-fix trail; last1y",
        f"anchors a2g05={a2e} a3g05={a3e}",
        "",
        f"{'rk':3} {'label':14} {'eq':>8} {'dd':>6} {'wr':>5} {'tr':>5} "
        f"{'arm':>4} {'gap':>4} {'rH':>3}",
    ]
    for i, r in enumerate(ok, 1):
        lines.append(
            f"{i:<3} {str(r.get('label'))[:14]:14} "
            f"{float(r.get('equity_end') or 0):8.1f} "
            f"{float(r.get('dd') or 0):6.1f} {float(r.get('wr') or 0):5.1f} "
            f"{int(r.get('n_trail') or 0):5d} "
            f"{float(r.get('trail_arm') or 0)*100:4.1f} "
            f"{float(r.get('trail_gap') or 0)*100:4.1f} "
            f"{int(r.get('rank_h') or 0):3d}"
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
