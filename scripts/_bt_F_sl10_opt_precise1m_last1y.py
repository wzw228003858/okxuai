#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 last1y optimize under NEW precise intrabar (cascade→1m, no 5m truncate).

Goal: raise compound equity / cut DD vs live baseline melt17 min_vol20M.
Uses full offline 30m→1m drill (same as today's live-parity timing fixes).
Window: last1y only. Compound eq*0.95/8 seed 500. No fixed-book.

  BT_SKIP_UNIVERSE_SYNC=1  (default)
  BT_WORKERS=N             default min(12, cpu-2)
  BT_ONLY=lab1,lab2        subset
"""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")
# Force full cascade to 1m — never research 5m truncate for this run.
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_opt2_precise1m_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

# Round 2: structural risk (still precise 1m). Round1 small knobs all hit MIN_EQ.
VARIANTS: list[tuple[str, dict]] = [
    ("r2_base", {}),
    ("r2_slots4_melt08", {"max_slots": 4, "daily_loss_frac": 0.08}),
    ("r2_slots3_melt08_v50", {"max_slots": 3, "daily_loss_frac": 0.08, "min_vol": 50e6}),
    ("r2_slots4_v100", {"max_slots": 4, "min_vol": 100e6, "daily_loss_frac": 0.10}),
    (
        "r2_slots4_melt08_tpcool_v50",
        {
            "max_slots": 4,
            "daily_loss_frac": 0.08,
            "min_vol": 50e6,
            "tp_reentry": "cool",
            "tp_cool_h": 1.0,
            "consec_sl_cap": 2,
        },
    ),
    (
        "r2_tp5_sl8_slots4",
        {"tp": 0.05, "sl": 0.08, "max_slots": 4, "daily_loss_frac": 0.10},
    ),
    (
        "r2_tp2_sl5_slots4",
        {"tp": 0.02, "sl": 0.05, "max_slots": 4, "daily_loss_frac": 0.08},
    ),
    (
        "r2_hold8_slots4_melt08",
        {"max_hold_h": 8, "max_slots": 4, "daily_loss_frac": 0.08, "min_vol": 50e6},
    ),
    (
        "r2_abs8_slots4_v50",
        {
            "max_slots": 4,
            "min_vol": 50e6,
            "min_abs_ret": 0.08,
            "daily_loss_frac": 0.08,
            "tp_reentry": "cool",
            "tp_cool_h": 1.0,
        },
    ),
    (
        "r2_top3_slots3_melt08_v50",
        {
            "max_slots": 3,
            "top_n": 3,
            "min_vol": 50e6,
            "daily_loss_frac": 0.08,
            "consec_sl_cap": 2,
            "tp_reentry": "cool",
            "tp_cool_h": 1.0,
        },
    ),
]

_only = {x.strip() for x in (os.environ.get("BT_ONLY") or "").split(",") if x.strip()}
if _only:
    VARIANTS = [(a, b) for a, b in VARIANTS if a in _only]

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
    from bt_intrabar import IntraBarResolver  # noqa: WPS433

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib
    _WORKER["deny"] = set(deny_list)


def _run_one(label: str, ov: dict) -> dict:
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    deny = _WORKER["deny"]
    gc.collect()
    min_vol = float(ov.get("min_vol", 20e6))
    bt.GATES["min_vol"] = min_vol
    if "min_abs_ret" in ov:
        bt.GATES["min_abs_ret"] = float(ov["min_abs_ret"])
    else:
        bt.GATES["min_abs_ret"] = 0.05
    if "top_n" in ov:
        bt.TOP_N = int(ov["top_n"])
    else:
        bt.TOP_N = 5
    max_slots = int(ov.get("max_slots", 8))
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": float(ov.get("tp", 0.03)),
        "sl": float(ov.get("sl", 0.10)),
        "max_slots": max_slots,
        "max_hold_h": int(ov.get("max_hold_h", 18)),
        "sl_cool_h": float(ov.get("sl_cool_h", 1.0)),
        "tp_reentry": str(ov.get("tp_reentry", "immediate")),
        "tp_cool_h": float(ov.get("tp_cool_h", 0.0)),
        "tp_pullback_pct": float(ov.get("tp_pullback_pct", 0.0)),
        "tp_burst_cap": int(ov.get("tp_burst_cap", 0) or 0),
        "tp_burst_win_sec": float(ov.get("tp_burst_win_sec", 0) or 0),
        "tp_burst_cool_sec": float(ov.get("tp_burst_cool_sec", 0) or 0),
        "max_bounce_from_low24": float(ov.get("max_bounce_from_low24", 0) or 0),
        "entry_window_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": ib,
        "topup_floor": 0.0,
        "keep_trades": False,
        "eq0": EQ0,
        "consec_sl_cap": int(ov.get("consec_sl_cap", 3)),
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": float(ov.get("daily_loss_frac", 0.17)),
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "board_displace_filter": True,
        "require_top_n_all_abs": False,
        "min_list_age_days": 30.0,
        "board_rank_h": 24,
        "board_refresh": "hour",
        "stop_at_min_eq": True,
        "stop_at_max_dd": float(os.environ.get("BT_STOP_MAX_DD") or 80.0),
        "eod_flat": True,
        "exit_slip": float(a6.SLIP),
        "sl_book_margin": float(a6.SL_BOOK_MARGIN),
        "daily_path": FLOW / f"{TAG}_{label}_daily.csv",
    }
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()
    eq = float(r.get("equity_end") or 0)
    return {
        "label": label,
        "ov": ov,
        "equity_end": eq,
        "pnl": float(r.get("pnl") or 0),
        "ret_pct": float(r.get("ret_pct") or 0),
        "dd": float(r.get("dd") or 0),
        "min_eq": float(r.get("min_eq") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "n_tp": int(r.get("n_tp") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_day_melt": int(r.get("n_day_melt") or 0),
        "blew": bool(r.get("blew")),
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "n_intrabar": int(r.get("n_intrabar") or 0),
        "n_intrabar_fallback": int(r.get("n_intrabar_fallback") or 0),
        "range": r.get("range"),
        "win_exit_pct": r.get("win_exit_pct"),
    }


def _job(item: tuple[str, dict]) -> dict:
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {"label": lab, "ov": ov, "error": str(e), "equity_end": 0.0, "dd": 99.0, "blew": True}


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    deny = _load_deny()
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps0)
    last = int(stamps_all[-1])
    t0 = int(last - 365 * bt.DAY_MS)
    del maps0, stamps_all
    gc.collect()

    n = len(VARIANTS)
    cpu = os.cpu_count() or 4
    workers = int(os.environ.get("BT_WORKERS") or min(12, max(1, cpu - 2)))
    workers = min(workers, n)
    print(
        f"OPT precise1m last1y | jobs={n} workers={workers} eq0={EQ0} deny={len(deny)} "
        f"cascade=1m offline | BT_INTRA_CASCADE={os.environ.get('BT_INTRA_CASCADE')}",
        flush=True,
    )
    print(f"window tip→-365d last_ms={last} t0={t0}", flush=True)

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, last, list(deny)),
    ) as ex:
        futs = {ex.submit(_job, item): item[0] for item in VARIANTS}
        done = 0
        for fut in as_completed(futs):
            done += 1
            lab = futs[fut]
            row = fut.result()
            rows.append(row)
            eq = row.get("equity_end")
            dd = row.get("dd")
            stop = row.get("stopped_min_eq_day")
            err = row.get("error")
            print(
                f"[{done}/{n}] {lab}: eq={eq} dd={dd} stop={stop} err={err}",
                flush=True,
            )

    rows.sort(key=lambda r: (-float(r.get("equity_end") or 0), float(r.get("dd") or 99)))
    base = next((r for r in rows if r.get("label") in ("r2_base", "base_melt17_v20")), None)

    def _score(r: dict) -> float:
        # Prefer survival + equity; penalize DD and early stop.
        eq = float(r.get("equity_end") or 0)
        dd = float(r.get("dd") or 100)
        pen = 0.0
        if r.get("stopped_min_eq") or r.get("blew") or eq < EQ0:
            pen += 1e6
        return eq - 50.0 * dd - pen

    ranked = sorted(rows, key=_score, reverse=True)
    best = ranked[0] if ranked else None

    payload = {
        "tag": TAG,
        "parity": {
            "timing": "precise cascade→1m + post-TP bar-close refill (2026-09-14 fixes)",
            "no_5m_truncate": True,
            "window": "last1y",
            "sizing": f"compound eq*0.95/n seed{EQ0:g}",
        },
        "baseline": base,
        "best": best,
        "rows": rows,
        "ranked_labels": [r.get("label") for r in ranked],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== {TAG} ===",
        "precise intrabar cascade→1m (NO 5m truncate) | last1y compound",
        "",
        f"{'label':<28} {'eq':>10} {'ret%':>9} {'dd%':>7} {'ent':>6} {'stop':>12}",
        "-" * 78,
    ]
    for r in ranked:
        lines.append(
            f"{str(r.get('label')):<28} "
            f"{float(r.get('equity_end') or 0):10.1f} "
            f"{float(r.get('ret_pct') or 0):9.1f} "
            f"{float(r.get('dd') or 0):7.1f} "
            f"{int(r.get('n_enter') or 0):6d} "
            f"{str(r.get('stopped_min_eq_day') or ('blew' if r.get('blew') else '-')):>12}"
        )
    lines.append("")
    if best:
        lines.append(
            f"BEST {best.get('label')} eq={best.get('equity_end')} "
            f"dd={best.get('dd')} ov={best.get('ov')}"
        )
    if base:
        lines.append(
            f"BASE {base.get('label')} eq={base.get('equity_end')} "
            f"dd={base.get('dd')} stop={base.get('stopped_min_eq_day')}"
        )
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
