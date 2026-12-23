#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Until-day: early SL + trailing stop + trail cool (user path).

Wrong → early SL (trail_sl_init). Right → arm trail, ratchet floor (BE then lock).
After trail exit → same-inst cool (price rising, not yet at TP).

Stack vs dslcap1. Watch greens + 9/24 regress; alt days 9/16, 9/26.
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
UNTIL_DAY = str(os.environ.get("BT_UNTIL_DAY") or "2025-09-27").strip()
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_opt_trail2_precise1m_eq{int(EQ0)}_until{UNTIL_DAY.replace('-', '')}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

WATCH_GREEN = ["2025-09-14", "2025-09-15", "2025-09-19", "2025-09-22"]
WATCH_LOSS = ["2025-09-16", "2025-09-18", "2025-09-24", "2025-09-26", "2025-09-27"]

_BASE = {
    "flat_all_bj_open": True,
    "daily_sl_cap": 1,
    "max_hold_h": 18,
    "tp_reentry": "immediate",
    "allow_mid_refill": True,
    "trail_arm": 0.0,
    "trail_gap": 0.01,
    "trail_sl_init": 0.0,
    "trail_cool_h": 0.0,
}


def _c(**kw):
    d = dict(_BASE)
    d.update(kw)
    return d


VARIANTS = [
    ("dslcap1", _c()),
    # Soft trail: arm near TP so BE-lock doesn't kill 3% TP winners
    ("tr_a2g1_c4", _c(trail_arm=0.02, trail_gap=0.01, trail_sl_init=0.0, trail_cool_h=4.0)),
    ("tr_a25g1_c4", _c(trail_arm=0.025, trail_gap=0.01, trail_sl_init=0.0, trail_cool_h=4.0)),
    ("tr_a25g05_c4", _c(trail_arm=0.025, trail_gap=0.005, trail_sl_init=0.0, trail_cool_h=4.0)),
    ("tr_a2g1_c6", _c(trail_arm=0.02, trail_gap=0.01, trail_sl_init=0.0, trail_cool_h=6.0)),
    # mild early 7% + soft arm
    ("tr_a25g1_e7_c4", _c(trail_arm=0.025, trail_gap=0.01, trail_sl_init=0.07, trail_cool_h=4.0)),
    ("tr_a2g1_e7_c4", _c(trail_arm=0.02, trail_gap=0.01, trail_sl_init=0.07, trail_cool_h=4.0)),
    # prior least-bad from round1
    ("tr_a1g1_noearly_c4", _c(trail_arm=0.01, trail_gap=0.01, trail_sl_init=0.0, trail_cool_h=4.0)),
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
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": 0.03,
        "sl": 0.10,
        "lever": float(bt.LEVER),
        "max_slots": 8,
        "max_hold_h": int(ov.get("max_hold_h", 18)),
        "sl_cool_h": 1.0,
        "tp_reentry": str(ov.get("tp_reentry", "immediate")),
        "tp_cool_h": float(ov.get("tp_cool_h", 0) or 0),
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
        "board_displace_filter": True,
        "min_list_age_days": 30.0,
        "stop_at_min_eq": True,
        "eod_flat": True,
        "exit_slip": float(a6.SLIP),
        "sl_book_margin": float(a6.SL_BOOK_MARGIN),
        "allow_mid_refill": bool(ov.get("allow_mid_refill", True)),
        "flat_all_bj_open": True,
        "trail_arm": float(ov.get("trail_arm", 0) or 0),
        "trail_gap": float(ov.get("trail_gap", 0.01) or 0),
        "trail_sl_init": float(ov.get("trail_sl_init", 0) or 0),
        "trail_cool_h": float(ov.get("trail_cool_h", 0) or 0),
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
    return {
        "label": label,
        "equity_end": float(r.get("equity_end") or 0),
        "dd": float(r.get("dd") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "n_trail": int(r.get("n_trail") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_tp": int(r.get("n_tp") or 0),
        "n_skip_trail_cool": int(r.get("n_skip_trail_cool") or 0),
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
    print(f"OPT trail | until={UNTIL_DAY} jobs={n} workers={workers}", flush=True)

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
                f"trail={row.get('n_trail')} sl={row.get('n_sl')} err={row.get('error')}",
                flush=True,
            )

    # stable column order
    order = [v[0] for v in VARIANTS]
    rows.sort(key=lambda r: order.index(r["label"]) if r.get("label") in order else 99)
    base = next((r for r in rows if r.get("label") == "dslcap1"), {})
    bp = base.get("day_pnl") or {}
    gre = [d for d in WATCH_GREEN if any(d in (r.get("day_pnl") or {}) for r in rows)]
    los = [d for d in WATCH_LOSS if any(d in (r.get("day_pnl") or {}) for r in rows)]
    lines = [f"=== {TAG} ===", f"until={UNTIL_DAY} base=dslcap1"]
    hdr = f"{'day':12}" + "".join(f"{str(r.get('label'))[:12]:>13}" for r in rows)
    lines += ["", hdr]
    for d in gre + (["---"] if gre and los else []) + los:
        if d == "---":
            lines.append("-" * len(hdr))
            continue
        line = f"{d:12}"
        for r in rows:
            dp = (r.get("day_pnl") or {}).get(d)
            line += f"{('—' if dp is None else f'{dp:+.0f}'):>13}"
        lines.append(line)
    lines.append("")
    for r in rows:
        fails, helped = [], []
        for d in gre + ["2025-09-24"]:
            a = (r.get("day_pnl") or {}).get(d)
            b = bp.get(d)
            if a is not None and b is not None and a - b < -15:
                fails.append(f"{d}:{a - b:+.0f}")
        for d in ["2025-09-16", "2025-09-18", "2025-09-26", "2025-09-27"]:
            a = (r.get("day_pnl") or {}).get(d)
            b = bp.get(d)
            if a is not None and b is not None and a - b > 15:
                helped.append(f"{d}:{a - b:+.0f}")
        lines.append(
            f"{r.get('label')}: eq={r.get('equity_end')} "
            f"n_trail={r.get('n_trail')} n_sl={r.get('n_sl')} "
            f"regress={fails or 'none'} helped={helped or 'none'} err={r.get('error')}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT.write_text(json.dumps({"tag": TAG, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
