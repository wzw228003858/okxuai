#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Overall-eq optimization (no green-day protect).

Stack reclaim + best R:R / short-horizon rank / path filters.
Score = equity_end (then fewer stops). until default 2025-10-31.
"""
from __future__ import annotations

import csv
import gc
import json
import os
import sys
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
TAG = f"F_sl10_opt_eqmax_precise1m_eq{int(EQ0)}_until{UNTIL_DAY.replace('-', '')}"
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
    short_still_worsening=False,
    skip_if_up_move_24h=0.0,
    trail_arm=0.0,
    trail_gap=0.01,
    trail_cool_h=0.0,
)


def _c(**kw):
    d = dict(_RC)
    d.update(kw)
    return d


def _book(sl: float) -> float:
    return float(sl) * float(LEVER)


VARIANTS = [
    # baselines
    ("rc", _c()),
    ("dslcap1", _c(major_reclaim_day_open=False, flat_short_on_major_up=False, major_up_sticky_day=False, skip_major_up=0.0)),
    # prior strong by eq
    ("rc_rank6", _c(board_rank_h=6)),
    ("rc_rank8", _c(board_rank_h=8)),
    ("rc_rank12", _c(board_rank_h=12)),
    ("rc_tp5_sl5", _c(tp=0.05, sl=0.05)),
    ("rc_tp5_sl8", _c(tp=0.05, sl=0.08)),
    ("rc_tp6_sl6", _c(tp=0.06, sl=0.06)),
    ("rc_worsen_up08", _c(short_still_worsening=True, skip_if_up_move_24h=0.08)),
    # stacks for overall eq
    ("rc_r6_tp5sl5", _c(board_rank_h=6, tp=0.05, sl=0.05)),
    ("rc_r8_tp5sl5", _c(board_rank_h=8, tp=0.05, sl=0.05)),
    ("rc_r12_tp5sl5", _c(board_rank_h=12, tp=0.05, sl=0.05)),
    ("rc_r6_tp5sl8", _c(board_rank_h=6, tp=0.05, sl=0.08)),
    ("rc_r8_tp5sl8", _c(board_rank_h=8, tp=0.05, sl=0.08)),
    ("rc_r6_up08", _c(board_rank_h=6, skip_if_up_move_24h=0.08)),
    ("rc_r8_up08", _c(board_rank_h=8, skip_if_up_move_24h=0.08)),
    ("rc_r6_worsen_up08", _c(board_rank_h=6, short_still_worsening=True, skip_if_up_move_24h=0.08)),
    ("rc_r12_tp5sl5_up08", _c(board_rank_h=12, tp=0.05, sl=0.05, skip_if_up_move_24h=0.08)),
    ("rc_r6_trail_a2g05", _c(board_rank_h=6, trail_arm=0.02, trail_gap=0.005, trail_cool_h=4.0)),
    ("rc_r8_tp6sl6", _c(board_rank_h=8, tp=0.06, sl=0.06)),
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
        "short_still_worsening": bool(ov.get("short_still_worsening", False)),
        "skip_if_up_move_24h": float(ov.get("skip_if_up_move_24h", 0) or 0),
        "trail_arm": float(ov.get("trail_arm", 0) or 0),
        "trail_gap": float(ov.get("trail_gap", 0.01) or 0),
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
    wr = (n_tp / (n_tp + n_sl) * 100.0) if (n_tp + n_sl) else 0.0
    return {
        "label": label,
        "equity_end": float(r.get("equity_end") or 0),
        "dd": float(r.get("dd") or 0),
        "ret_pct": float(r.get("ret_pct") or 0),
        "tp": tp,
        "sl": sl,
        "rank_h": int(ov.get("board_rank_h", 24) or 24),
        "n_tp": n_tp,
        "n_sl": n_sl,
        "wr": round(wr, 1),
        "n_enter": int(r.get("n_enter") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "day_pnl": day_pnl,
        "error": None,
    }


def _job(item):
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {"label": lab, "error": str(e), "equity_end": 0.0, "day_pnl": {}}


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
    workers = min(int(os.environ.get("BT_WORKERS") or 8), n)
    print(f"OPT eqmax | until={UNTIL_DAY} jobs={n} workers={workers}", flush=True)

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
                f"stop={row.get('stopped_min_eq_day')} wr={row.get('wr')} "
                f"err={row.get('error')}",
                flush=True,
            )

    # rank by equity (objective)
    ok = [r for r in rows if not r.get("error")]
    ok.sort(key=lambda r: float(r.get("equity_end") or 0), reverse=True)
    base = next((r for r in rows if r.get("label") == "rc"), {})
    be = float(base.get("equity_end") or 0)

    lines = [
        f"=== {TAG} ===",
        f"until={UNTIL_DAY} objective=equity_end (no green protect)",
        f"base rc eq={be}",
        "",
        f"{'rank':4} {'label':22} {'eq':>8} {'dd':>6} {'wr':>5} {'stop':12} {'vs_rc':>8}",
    ]
    for i, r in enumerate(ok, 1):
        eq = float(r.get("equity_end") or 0)
        lines.append(
            f"{i:<4} {str(r.get('label'))[:22]:22} {eq:8.1f} "
            f"{float(r.get('dd') or 0):6.1f} {float(r.get('wr') or 0):5.1f} "
            f"{str(r.get('stopped_min_eq_day') or '—'):12} "
            f"{eq - be:+8.1f}"
        )
    # monthly pnl sum Sep+Oct for top5
    lines.append("")
    lines.append("--- top5 Sep+Oct pnl sum ---")
    for r in ok[:5]:
        dp = r.get("day_pnl") or {}
        s = sum(v for d, v in dp.items() if d.startswith("2025-09-") or d.startswith("2025-10-"))
        lines.append(f"{r.get('label')}: sep+oct_pnl={s:+.0f} eq={r.get('equity_end')}")

    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT.write_text(
        json.dumps({"tag": TAG, "objective": "equity_end", "rows": ok}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
