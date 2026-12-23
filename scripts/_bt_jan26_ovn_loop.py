#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jan26 resume after reboot: Nov-safe path to Jan>=400.

Gate: Jan>=400; Nov>=900 (vs slday 994); Sep>=900.
Base: slday. No tight unlock. Compound eq*0.95/8.
dsl2 now = day_sl flat *losing same-side only* (engine already patched).
"""
from __future__ import annotations

import gc
import json
import os
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ["BT_MIN_EQ"] = os.environ.get("BT_MIN_EQ") or "100"
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
LEVER = float(bt.LEVER)
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 100)
_cpu = os.cpu_count() or 8
WORKERS = int(os.environ.get("BT_WORKERS") or min(8, max(2, _cpu - 2)))
REC_PATH = ROOT / "runs" / "recommend_F_flip05_trail.json"
FLOW = ROOT / "runs" / "bt_flows"
DAILY_RESET_COOL = True
ROUND = str(os.environ.get("BT_ROUND") or "r5b")
TAG = f"F_flip05_sl10_jan26_ovn_{ROUND}_s8_eq{int(EQ0)}_min{int(MIN_EQ)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
LOG = FLOW / f"{TAG}.log"

WINDOWS = [
    ("jan26", "2026-01-01", "2026-02-01"),
    ("sep25", "2025-09-01", "2025-10-01"),
    ("nov25", "2025-11-01", "2025-12-01"),
]

BASE_SLDAY = {"short_sl_board_cool_bj_day": True}
DSL2 = {"daily_sl_cap": 2, "daily_sl_flat": True}

VARIANTS_ALL: list[tuple[str, dict]] = [
    ("slday", dict(BASE_SLDAY)),
    # trail-only (no dsl)
    ("a5g05", {**BASE_SLDAY, "trail_arm": 0.05, "trail_gap": 0.005}),
    ("a5g10", {**BASE_SLDAY, "trail_arm": 0.05, "trail_gap": 0.01}),
    ("a55g05", {**BASE_SLDAY, "trail_arm": 0.055, "trail_gap": 0.005}),
    ("a6g05", {**BASE_SLDAY, "trail_arm": 0.06, "trail_gap": 0.005}),
    ("a5g05_mfb10", {
        **BASE_SLDAY,
        "trail_arm": 0.05,
        "trail_gap": 0.005,
        "major_flat_min_btc": 0.01,
    }),
    # consec flat (softer than day cap)
    ("a5g05_cs2", {
        **BASE_SLDAY,
        "trail_arm": 0.05,
        "trail_gap": 0.005,
        "consec_sl_cap": 2,
        "consec_sl_cool_h": 1.0,
        "consec_sl_flat": True,
    }),
    ("a5g05_cs3", {
        **BASE_SLDAY,
        "trail_arm": 0.05,
        "trail_gap": 0.005,
        "consec_sl_cap": 3,
        "consec_sl_cool_h": 2.0,
        "consec_sl_flat": True,
    }),
    # dsl2 = now loss-only same-side (engine patch) — retest Nov
    ("dsl2", {**BASE_SLDAY, **DSL2}),
    ("a5g05_dsl2", {**BASE_SLDAY, **DSL2, "trail_arm": 0.05, "trail_gap": 0.005}),
]

_ONLY_V = {
    x.strip() for x in str(os.environ.get("BT_VARIANTS") or "").split(",") if x.strip()
}
_ONLY_W = {
    x.strip() for x in str(os.environ.get("BT_WINDOWS") or "").split(",") if x.strip()
}
VARIANTS = [v for v in VARIANTS_ALL if (not _ONLY_V or v[0] in _ONLY_V)]
WINS = [w for w in WINDOWS if (not _ONLY_W or w[0] in _ONLY_W)]
_WORKER: dict = {}


def _log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    FLOW.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _load_stack() -> dict:
    rec = json.loads(REC_PATH.read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    gates = dict(rec.get("gates") or {})
    stack.setdefault("skip_dd_6h", float(gates.get("skip_dd_6h") or 0.10))
    stack.setdefault("min_vol", 20_000_000.0)
    stack.setdefault("max_abs_ret", float(gates.get("max_abs_ret") or 0.0))
    return stack


def _init(keep_ms: int, last_ms: int, stack: dict) -> None:
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except Exception:
        pass
    bt.GATES.update(
        min_disp=0.08,
        min_vol=float(stack.get("min_vol") if stack.get("min_vol") is not None else 20e6),
        min_abs_ret=0.05,
        max_abs_ret=float(
            stack.get("max_abs_ret") if stack.get("max_abs_ret") is not None else 0.0
        ),
    )
    bt.TOP_N = 5
    bt.MIN_EQ = float(MIN_EQ)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps_all = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
    ib.drop_cache_daily = False
    _WORKER.update(maps=maps, stamps_all=stamps_all, intrabar=ib, stack=stack)


def _job(item: tuple) -> dict:
    vtag, overlay, label, start_day, end_day = item
    soft = 0.01
    maps = _WORKER["maps"]
    ib = _WORKER["intrabar"]
    base = _WORKER["stack"]
    t0 = _ms(start_day)
    last = _ms(end_day) - bt.HOUR_MS
    stamps = [t for t in _WORKER["stamps_all"] if t0 <= t <= last]
    key = f"{vtag}/{label}"
    if len(stamps) < 24:
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "error": "too_few",
            "equity_end": 0.0,
        }
    gc.collect()
    sl_v = 0.10
    daily_path = FLOW / f"{TAG}_{vtag}_{label}_daily.csv"
    print(f"\n===== START {key} =====", flush=True)
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.0,
        sl=sl_v,
        lever=float(LEVER),
        max_slots=8,
        max_hold_h=0,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=EQ0,
        consec_sl_cap=0,
        daily_loss_frac=0.0,
        daily_sl_cap=0,
        skip_major_up=0.0,
        skip_major_mode="either",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_short_cool_h=2.0,
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=float(soft),
        hedge_flip_free_slots=4,
        daily_reset_cool=bool(DAILY_RESET_COOL),
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=float(base.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(LEVER),
        allow_mid_refill=True,
        flat_all_bj_open=False,
        flat_loss_bj_open=True,
        div_exit_thr=0.02,
        div_entry_thr=0.02,
        div_entry_max_lead=0.05,
        div_exit_min_btc=0.008,
        div_exit_min_hold_sec=1800.0,
        div_cool_h=1.0,
        div_exit_keep_profit=True,
        div_lookback_h=2.0,
        div_keep_when_loose=False,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
        daily_path=daily_path,
        daily_print_tag=f"{vtag}/{label}",
        keep_trades=False,
    )
    kw.update(overlay or {})
    try:
        r = a6.simulate_6slot(**kw)
        try:
            ib.drop_cache()
        except Exception:
            pass
        gc.collect()
        eq = float(r.get("equity_end") or 0.0)
        out = {
            "key": key,
            "variant": vtag,
            "label": label,
            "equity_end": eq,
            "pnl": eq - EQ0,
            "n_enter": int(r.get("n_enter") or 0),
            "n_enter_long": int(r.get("n_enter_long") or 0),
            "n_sl_short": int(r.get("n_sl_short") or 0),
            "n_trail": int(r.get("n_trail") or 0),
            "n_day_sl_flat": int(r.get("n_day_sl_flat") or 0),
            "daily_path": str(daily_path),
            "overlay": dict(overlay or {}),
        }
        _log(
            f"OK {key} eq={eq:.1f} pnl={eq - EQ0:+.1f} "
            f"trail={out['n_trail']} sl_s={out['n_sl_short']} "
            f"dslflat={out['n_day_sl_flat']} long={out['n_enter_long']}"
        )
        print(f"===== END {key} eq={eq:.1f} =====\n", flush=True)
        return out
    except Exception as e:
        _log(f"FAIL {key}: {e}\n{traceback.format_exc()}")
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "error": str(e),
            "equity_end": 0.0,
        }


def main() -> None:
    FLOW.mkdir(parents=True, exist_ok=True)
    if LOG.exists():
        LOG.write_text("", encoding="utf-8")
    stack = _load_stack()
    jobs = [
        (vtag, overlay, lab, s, e)
        for vtag, overlay in VARIANTS
        for lab, s, e in WINS
    ]
    keep = min(_ms(w[1]) for w in WINS)
    last = max(_ms(w[2]) for w in WINS) - bt.HOUR_MS
    _log(
        f"START {TAG} jobs={len(jobs)} workers={WORKERS} "
        f"variants={[v[0] for v in VARIANTS]} wins={[w[0] for w in WINS]}"
    )
    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=WORKERS, initializer=_init, initargs=(keep, last, stack)
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            results.append(fut.result())
    results.sort(key=lambda r: (str(r.get("variant")), str(r.get("label"))))
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    months = [w[0] for w in WINS]
    lines = [
        TAG,
        "parity: slday ± trail/cs/dsl2(loss-only) | Jan>=400 Nov>=900",
        "",
    ]
    hdr = f"{'variant':<16}" + "".join(f"{m:>9}" for m in months) + f"{'sum':>9}  gate"
    lines.append(hdr)
    by_v: dict[str, dict[str, float]] = {}
    for r in results:
        by_v.setdefault(str(r.get("variant")), {})[str(r.get("label"))] = float(
            r.get("equity_end") or 0
        )
    for v in sorted(by_v, key=lambda x: -by_v[x].get("jan26", 0)):
        eqs = [by_v[v].get(m, 0.0) for m in months]
        jan = by_v[v].get("jan26", 0.0)
        sep = by_v[v].get("sep25", 0.0)
        nov = by_v[v].get("nov25", 0.0)
        gate = []
        if jan >= 500:
            gate.append("JAN500")
        elif jan >= 400:
            gate.append("JAN400")
        if sep >= 900:
            gate.append("SEP_OK")
        elif sep < 850:
            gate.append("SEP_FAIL")
        if nov >= 900:
            gate.append("NOV_OK")
        elif nov >= 800:
            gate.append("NOV_SOFT")
        else:
            gate.append("NOV_FAIL")
        lines.append(
            f"{v:<16}"
            + "".join(f"{e:9.1f}" for e in eqs)
            + f"{sum(eqs):9.1f}  {','.join(gate)}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _log(f"DONE {OUT}")
    print("\n".join(lines), flush=True)


if __name__ == "__main__":
    main()
