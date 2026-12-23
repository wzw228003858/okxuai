#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Precise1m chase: reopen density from r5_abs8 toward old ~1.1M regime.

Old baseline (PRE timing-fix intrabar): min_vol20M live F_sl10 → eq≈1.12M, ~9k entries.
New timing (cascade→1m): base dies; abs8 pack finished ≈347U.

This round: keep short_if_down core, gradually restore trade density / size.
Survivor = finished year without min_eq stop AND eq>=200 (BT_MIN_EQ).
Rank by equity_end (chase old returns).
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
os.environ.setdefault("BT_MIN_EQ", "200")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

EQ0 = float(os.environ.get("BT_EQ0") or 500)
MIN_EQ_SURV = float(os.environ.get("BT_MIN_EQ") or 200)
OLD_TARGET = 1_116_458.0  # pre-timing min_vol20M last1y
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_chase_precise1m_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

# Confirmed precise survivor core
_CORE = {
    "day_flow_mode": "short_if_down",
    "day_flow_btc_thr": 0.01,
    "allow_mid_refill": False,
    "require_top_n_all_abs": True,
    "short_still_worsening": True,
    "tp_pullback_ladder": [0.0, 0.01, 0.015],
    "profit_lock_frac": 0.10,
    "max_slots": 4,
    "daily_loss_frac": 0.10,
    "min_vol": 50e6,
    "min_abs_ret": 0.08,
}


def _c(**kw):
    d = dict(_CORE)
    d.update(kw)
    return d


VARIANTS: list[tuple[str, dict]] = [
    # controls
    ("p_base_live", {}),  # expect die
    ("p_abs8_confirm", _c()),  # expect ~347
    # reopen density
    ("p_abs8_mid", _c(allow_mid_refill=True)),
    ("p_abs8_slots6", _c(max_slots=6)),
    ("p_abs8_slots8", _c(max_slots=8)),
    ("p_abs8_melt17", _c(daily_loss_frac=0.17)),
    ("p_abs8_no_plock", _c(profit_lock_frac=0.0)),
    ("p_abs8_no_ladder", _c(tp_pullback_ladder=None)),
    ("p_abs8_no_worsen", _c(short_still_worsening=False)),
    ("p_abs8_no_top5", _c(require_top_n_all_abs=False)),
    ("p_abs8_thr005", _c(day_flow_btc_thr=0.005)),
    ("p_abs8_thr0", _c(day_flow_btc_thr=0.0)),
    ("p_abs6", _c(min_abs_ret=0.06)),
    ("p_abs5", _c(min_abs_ret=0.05)),
    ("p_vol20", _c(min_vol=20e6)),
    # density packs aiming compound
    (
        "p_dense1",
        _c(
            allow_mid_refill=True,
            max_slots=6,
            daily_loss_frac=0.17,
            profit_lock_frac=0.0,
            min_abs_ret=0.06,
            day_flow_btc_thr=0.005,
        ),
    ),
    (
        "p_dense2",
        _c(
            allow_mid_refill=True,
            max_slots=8,
            daily_loss_frac=0.17,
            profit_lock_frac=0.0,
            tp_pullback_ladder=None,
            short_still_worsening=False,
            require_top_n_all_abs=False,
            min_abs_ret=0.05,
            min_vol=20e6,
            day_flow_btc_thr=0.005,
        ),
    ),
    (
        "p_dense3_sid_only",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.005,
            "allow_mid_refill": True,
            "max_slots": 8,
            "daily_loss_frac": 0.17,
            "min_vol": 20e6,
            "min_abs_ret": 0.05,
        },
    ),
    (
        "p_dense4_sid0",
        {
            "day_flow_mode": "short_if_down",
            "day_flow_btc_thr": 0.0,
            "allow_mid_refill": True,
            "max_slots": 8,
            "daily_loss_frac": 0.17,
            "min_vol": 20e6,
            "min_abs_ret": 0.05,
        },
    ),
    (
        "p_abs8_slots8_mid_melt17",
        _c(
            allow_mid_refill=True,
            max_slots=8,
            daily_loss_frac=0.17,
            profit_lock_frac=0.0,
        ),
    ),
    (
        "p_abs8_grow",
        _c(
            allow_mid_refill=True,
            max_slots=6,
            daily_loss_frac=0.12,
            profit_lock_frac=0.0,
            min_abs_ret=0.07,
            day_flow_btc_thr=0.008,
            tp_pullback_ladder=[0.0, 0.008, 0.012],
        ),
    ),
    # both-down selective but denser size
    (
        "p_both_abs8_s6",
        _c(
            day_flow_mode="short_if_both_down",
            day_flow_btc_thr=0.005,
            max_slots=6,
            allow_mid_refill=True,
            profit_lock_frac=0.0,
            daily_loss_frac=0.12,
        ),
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
        if str(x).strip():
            out.add(str(x).strip())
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
    maps, stamps, ib, deny = (
        _WORKER["maps"],
        _WORKER["stamps"],
        _WORKER["intrabar"],
        _WORKER["deny"],
    )
    gc.collect()
    bt.GATES["min_vol"] = float(ov.get("min_vol", 20e6))
    bt.GATES["min_abs_ret"] = float(ov.get("min_abs_ret", 0.05))
    bt.TOP_N = 5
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
        "daily_path": FLOW / f"{TAG}_{label}_daily.csv",
    }
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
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
        "ret_pct": float(r.get("ret_pct") or 0),
        "dd": float(r.get("dd") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "n_tp": int(r.get("n_tp") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "vs_old_pct": round(100.0 * eq / OLD_TARGET, 4) if OLD_TARGET else None,
        "blew": bool(r.get("blew")),
    }


def _job(item):
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {
            "label": lab,
            "ov": ov,
            "error": str(e),
            "equity_end": 0.0,
            "dd": 99.0,
            "blew": True,
            "stopped_min_eq": True,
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
    del maps0, stamps_all
    gc.collect()

    n = len(VARIANTS)
    workers = min(int(os.environ.get("BT_WORKERS") or 4), n)
    print(
        f"CHASE precise1m | jobs={n} workers={workers} eq0={EQ0} "
        f"old_target={OLD_TARGET:,.0f} cascade=1m",
        flush=True,
    )

    rows: list[dict] = []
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
                f"[{done}/{n}] {lab}: eq={row.get('equity_end')} dd={row.get('dd')} "
                f"ent={row.get('n_enter')} stop={row.get('stopped_min_eq_day')} "
                f"vs_old={row.get('vs_old_pct')}% err={row.get('error')}",
                flush=True,
            )

    def alive(r: dict) -> bool:
        return (
            not r.get("stopped_min_eq")
            and not r.get("blew")
            and float(r.get("equity_end") or 0) >= MIN_EQ_SURV
        )

    ranked = sorted(rows, key=lambda r: float(r.get("equity_end") or 0), reverse=True)
    survivors = [r for r in ranked if alive(r)]
    best = survivors[0] if survivors else (ranked[0] if ranked else None)
    payload = {
        "tag": TAG,
        "old_target_equity": OLD_TARGET,
        "old_note": "F_sl10 min_vol20M last1y under PRE timing-fix intrabar ≈1.12M",
        "parity": {"timing": "precise cascade→1m", "window": "last1y", "sizing": "compound"},
        "survivors": survivors,
        "best": best,
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"=== {TAG} ===",
        f"precise cascade→1m | chase old ≈{OLD_TARGET:,.0f}U | survivor=eq>={int(MIN_EQ_SURV)} & finished",
        "",
        f"{'label':<28} {'eq':>10} {'vsOld%':>8} {'dd%':>7} {'ent':>6} {'stop':>12}",
        "-" * 80,
    ]
    for r in ranked:
        stop = r.get("stopped_min_eq_day") or ("OK" if alive(r) else "-")
        lines.append(
            f"{str(r.get('label')):<28} "
            f"{float(r.get('equity_end') or 0):10.1f} "
            f"{float(r.get('vs_old_pct') or 0):8.4f} "
            f"{float(r.get('dd') or 0):7.1f} "
            f"{int(r.get('n_enter') or 0):6d} "
            f"{str(stop):>12}"
        )
    lines.append("")
    lines.append(f"survivors={len(survivors)} {[r.get('label') for r in survivors]}")
    if best:
        lines.append(
            f"BEST {best.get('label')} eq={best.get('equity_end')} "
            f"vs_old={best.get('vs_old_pct')}% ov={best.get('ov')}"
        )
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)

    # status note
    st = FLOW / "_overnight_opt_STATUS.md"
    note = (
        f"\n## Chase precise ({TAG})\n"
        f"old_target≈{OLD_TARGET:,.0f}\n"
        f"survivors={len(survivors)}\n"
        f"best={None if not best else best.get('label')} eq={None if not best else best.get('equity_end')}\n"
    )
    if st.exists():
        st.write_text(st.read_text(encoding="utf-8") + note, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
