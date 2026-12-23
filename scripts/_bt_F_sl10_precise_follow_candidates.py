#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Precise1m follow-up for candidate ovs from coarse dig.

  BT_CANDIDATES_JSON=path  BT_FOLLOW_OUT=path  BT_WORKERS=4  BT_INTRA_CASCADE=1m
"""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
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
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
CANDS = Path(os.environ.get("BT_CANDIDATES_JSON") or "")
OUT = Path(os.environ.get("BT_FOLLOW_OUT") or (FLOW / "precise_follow.json"))
TAG = OUT.stem

_WORKER: dict = {}


def _load_deny() -> set[str]:
    out: set[str] = set()
    if not DENY_PATH.exists():
        return out
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    for x in raw.get("instruments") or []:
        s = str(x).strip()
        if s:
            out.add(s)
    for b in raw.get("bases") or []:
        b = str(b).strip().upper()
        if b and "-" not in b:
            out.add(f"{b}-USDT-SWAP")
    return out


def _init(keep_ms: int, last_ms: int, deny_list: list[str]) -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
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
    maps, stamps, ib, deny = _WORKER["maps"], _WORKER["stamps"], _WORKER["intrabar"], _WORKER["deny"]
    gc.collect()
    bt.GATES["min_vol"] = float(ov.get("min_vol", 20e6))
    bt.GATES["min_abs_ret"] = float(ov.get("min_abs_ret", 0.05))
    bt.TOP_N = int(ov.get("top_n", 5))
    ladder = ov.get("tp_pullback_ladder")
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": float(ov.get("tp", 0.03)),
        "sl": float(ov.get("sl", 0.10)),
        "lever": float(ov.get("lever", bt.LEVER)),
        "max_slots": int(ov.get("max_slots", 8)),
        "max_hold_h": int(ov.get("max_hold_h", 18)),
        "sl_cool_h": 1.0,
        "tp_reentry": "immediate",
        "tp_pullback_ladder": list(ladder) if ladder else None,
        "tp_burst_cap": int(ov.get("tp_burst_cap", 0) or 0),
        "tp_burst_win_sec": float(ov.get("tp_burst_win_sec", 0) or 0),
        "tp_burst_cool_sec": float(ov.get("tp_burst_cool_sec", 0) or 0),
        "entry_window_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": ib,
        "eq0": EQ0,
        "consec_sl_cap": 3,
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": float(ov.get("daily_loss_frac", 0.17)),
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "daily_sl_cap": int(ov.get("daily_sl_cap", 0) or 0),
        "board_displace_filter": True,
        "require_top_n_all_abs": bool(ov.get("require_top_n_all_abs", False)),
        "min_list_age_days": 30.0,
        "stop_at_min_eq": True,
        "stop_at_max_dd": 0.0,
        "eod_flat": True,
        "exit_slip": float(a6.SLIP),
        "sl_book_margin": float(a6.SL_BOOK_MARGIN),
        "day_flow_mode": str(ov.get("day_flow_mode", "off")),
        "day_flow_btc_thr": float(ov.get("day_flow_btc_thr", 0) or 0),
        "allow_mid_refill": bool(ov.get("allow_mid_refill", True)),
        "short_still_worsening": bool(ov.get("short_still_worsening", False)),
        "profit_lock_frac": float(ov.get("profit_lock_frac", 0) or 0),
        "loss_day_streak_cap": int(ov.get("loss_day_streak_cap", 0) or 0),
        "loss_day_streak_flat": bool(ov.get("loss_day_streak_flat", False)),
        "max_bounce_from_low24": float(ov.get("max_bounce_from_low24", 0) or 0),
        "skip_if_up_move_24h": float(ov.get("skip_if_up_move_24h", 0) or 0),
        "daily_path": FLOW / f"{TAG}_{label}_daily.csv",
    }
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "ov": ov,
        "equity_end": float(r.get("equity_end") or 0),
        "ret_pct": float(r.get("ret_pct") or 0),
        "dd": float(r.get("dd") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "n_enter_long": int(r.get("n_enter_long") or 0),
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "blew": bool(r.get("blew")),
        "n_skip_up24": int(r.get("n_skip_up24") or 0),
    }


def _job(item):
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {"label": lab, "ov": ov, "error": str(e), "equity_end": 0.0, "dd": 99.0, "blew": True}


def main() -> int:
    if not CANDS.exists():
        print(f"missing candidates {CANDS}", flush=True)
        return 2
    raw = json.loads(CANDS.read_text(encoding="utf-8"))
    cands = [(c["label"], c["ov"]) for c in (raw.get("candidates") or []) if c.get("ov") is not None]
    if not cands:
        print("no candidates", flush=True)
        return 1
    deny = _load_deny()
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps0)
    last = int(stamps_all[-1])
    t0 = int(last - 365 * bt.DAY_MS)
    del maps0, stamps_all
    gc.collect()

    n = len(cands)
    workers = min(int(os.environ.get("BT_WORKERS") or 4), n)
    print(f"PRECISE follow | jobs={n} workers={workers} cascade=1m out={OUT}", flush=True)
    rows = []
    with ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(t0, last, list(deny))) as ex:
        futs = {ex.submit(_job, item): item[0] for item in cands}
        done = 0
        for fut in as_completed(futs):
            done += 1
            lab = futs[fut]
            row = fut.result()
            rows.append(row)
            print(
                f"[{done}/{n}] {lab}: eq={row.get('equity_end')} dd={row.get('dd')} "
                f"stop={row.get('stopped_min_eq_day')} err={row.get('error')}",
                flush=True,
            )
    rows.sort(key=lambda r: (float(r.get("equity_end") or 0), -float(r.get("dd") or 99)), reverse=True)
    surv = [r for r in rows if not r.get("stopped_min_eq") and float(r.get("equity_end") or 0) >= EQ0]
    payload = {"tag": TAG, "precise": True, "survivors": surv, "rows": rows, "best": rows[0] if rows else None}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    txt = OUT.with_suffix(".txt")
    lines = [f"=== {TAG} precise1m ===", f"survivors={len(surv)}"]
    for r in rows:
        lines.append(
            f"{r.get('label')}: eq={r.get('equity_end')} dd={r.get('dd')} stop={r.get('stopped_min_eq_day')}"
        )
    txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
