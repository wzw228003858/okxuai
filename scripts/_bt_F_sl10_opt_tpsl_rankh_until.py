#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TP/SL R:R grid + short-horizon board rank (early weakness vs 24h crush).

Base: dsl1_reclaim1p5. until default 2025-10-05.
sl_book_margin scales with sl*lever so book SL matches price SL.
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
UNTIL_DAY = str(os.environ.get("BT_UNTIL_DAY") or "2025-10-05").strip()
LEVER = float(bt.LEVER)
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_opt_tpsl_rankh_precise1m_eq{int(EQ0)}_until{UNTIL_DAY.replace('-', '')}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

WATCH_GREEN = ["2025-09-14", "2025-09-15", "2025-09-19", "2025-09-22"]
WATCH_LOSS = [
    "2025-09-16",
    "2025-09-18",
    "2025-09-24",
    "2025-09-26",
    "2025-10-01",
    "2025-10-05",
]

_RC = dict(
    daily_sl_cap=1,
    major_reclaim_day_open=True,
    flat_short_on_major_up=True,
    major_up_sticky_day=True,
    skip_major_up=0.015,
    tp=0.03,
    sl=0.10,
    board_rank_h=24,
)


def _c(**kw):
    d = dict(_RC)
    d.update(kw)
    return d


def _book(sl: float) -> float:
    """Margin fraction booked on SL ≈ |px_ret| * lever (5x→10% px = 50% margin)."""
    return float(sl) * float(LEVER)


VARIANTS = [
    # --- R:R ---
    ("rc_tp3_sl10", _c()),  # live-like
    ("rc_tp5_sl5", _c(tp=0.05, sl=0.05)),
    ("rc_tp5_sl8", _c(tp=0.05, sl=0.08)),
    ("rc_tp4_sl6", _c(tp=0.04, sl=0.06)),
    ("rc_tp3_sl5", _c(tp=0.03, sl=0.05)),
    ("rc_tp5_sl10", _c(tp=0.05, sl=0.10)),
    ("rc_tp6_sl6", _c(tp=0.06, sl=0.06)),
    ("rc_tp4_sl4", _c(tp=0.04, sl=0.04)),
    # --- early-weak board (short rank window) ---
    ("rc_rank4", _c(board_rank_h=4)),
    ("rc_rank6", _c(board_rank_h=6)),
    ("rc_rank8", _c(board_rank_h=8)),
    ("rc_rank12", _c(board_rank_h=12)),
    # --- combine best guesses ---
    ("rc_tp5sl5_r4", _c(tp=0.05, sl=0.05, board_rank_h=4)),
    ("rc_tp5sl5_r6", _c(tp=0.05, sl=0.05, board_rank_h=6)),
    ("rc_tp5sl5_r8", _c(tp=0.05, sl=0.05, board_rank_h=8)),
    ("rc_tp3sl10_r6", _c(board_rank_h=6)),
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
    wr = (n_tp / (n_tp + n_sl) * 100.0) if (n_tp + n_sl) > 0 else 0.0
    return {
        "label": label,
        "equity_end": float(r.get("equity_end") or 0),
        "tp": tp,
        "sl": sl,
        "rank_h": int(ov.get("board_rank_h", 24) or 24),
        "n_tp": n_tp,
        "n_sl": n_sl,
        "wr_tp_sl": round(wr, 1),
        "n_enter": int(r.get("n_enter") or 0),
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
    print(f"OPT tpsl+rankh | until={UNTIL_DAY} jobs={n} workers={workers}", flush=True)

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
                f"wr={row.get('wr_tp_sl')} tp/sl={row.get('n_tp')}/{row.get('n_sl')} "
                f"err={row.get('error')}",
                flush=True,
            )

    order = [v[0] for v in VARIANTS]
    rows.sort(key=lambda r: order.index(r["label"]) if r.get("label") in order else 99)
    base = next((r for r in rows if r.get("label") == "rc_tp3_sl10"), {})
    bp = base.get("day_pnl") or {}
    gre = [d for d in WATCH_GREEN if any(d in (r.get("day_pnl") or {}) for r in rows)]
    los = [d for d in WATCH_LOSS if any(d in (r.get("day_pnl") or {}) for r in rows)]
    lines = [f"=== {TAG} ===", f"until={UNTIL_DAY} base=rc_tp3_sl10"]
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
        for d in ["2025-09-16", "2025-09-18", "2025-09-26", "2025-10-01", "2025-10-05"]:
            a = (r.get("day_pnl") or {}).get(d)
            b = bp.get(d)
            if a is not None and b is not None and a - b > 15:
                helped.append(f"{d}:{a - b:+.0f}")
        be = float(r.get("sl") or 0.1) / max(float(r.get("tp") or 0.03), 1e-9)
        lines.append(
            f"{r.get('label')}: eq={r.get('equity_end')} "
            f"tp/sl={r.get('tp')}/{r.get('sl')} be={be:.2f} "
            f"rank_h={r.get('rank_h')} wr={r.get('wr_tp_sl')}% "
            f"n={r.get('n_tp')}/{r.get('n_sl')} "
            f"regress={fails or 'none'} helped={helped or 'none'} err={r.get('error')}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT.write_text(
        json.dumps({"tag": TAG, "rows": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
