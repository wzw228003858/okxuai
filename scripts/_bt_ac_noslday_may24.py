#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A/C 2024 monthly probe: slday (board cool) vs only cool the SL'd coin.

Baseline keeps short_sl_board_cool_bj_day=True.
inst_only: short_sl_board_cool_bj_day=False; still sl_cool_bj_day=True.
Default: all 2024 months. BT_WINDOWS=may24,jun24 to subset. BT_MIN_EQ default 200.

  python scripts/_bt_ac_noslday_may24.py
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
os.environ["BT_MIN_EQ"] = os.environ.get("BT_MIN_EQ") or "200"
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
LEVER = float(bt.LEVER)
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 200)
_cpu = os.cpu_count() or 8
WORKERS = int(os.environ.get("BT_WORKERS") or min(8, max(2, _cpu - 2)))
REC_PATH = ROOT / "runs" / "recommend_F_flip05_trail.json"
FLOW = ROOT / "runs" / "bt_flows"
ROUND = "ac_noslday_y24"
TAG = f"F_flip05_sl10_{ROUND}_s8_eq{int(EQ0)}_min{int(MIN_EQ)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
LOG = FLOW / f"{TAG}.log"

WINDOWS = [
    ("jan24", "2024-01-01", "2024-02-01"),
    ("feb24", "2024-02-01", "2024-03-01"),
    ("mar24", "2024-03-01", "2024-04-01"),
    ("apr24", "2024-04-01", "2024-05-01"),
    ("may24", "2024-05-01", "2024-06-01"),
    ("jun24", "2024-06-01", "2024-07-01"),
    ("jul24", "2024-07-01", "2024-08-01"),
    ("aug24", "2024-08-01", "2024-09-01"),
    ("sep24", "2024-09-01", "2024-10-01"),
    ("oct24", "2024-10-01", "2024-11-01"),
    ("nov24", "2024-11-01", "2024-12-01"),
    ("dec24", "2024-12-01", "2025-01-01"),
]
_ONLY_W = {
    x.strip() for x in str(os.environ.get("BT_WINDOWS") or "").split(",") if x.strip()
}
if _ONLY_W:
    WINDOWS = [w for w in WINDOWS if w[0] in _ONLY_W]
    if not WINDOWS:
        raise SystemExit(f"BT_WINDOWS matched nothing: {_ONLY_W}")

BASE_A = {
    "short_sl_board_cool_bj_day": True,
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
    "major_flat_min_btc": 0.01,
    "trail_arm": 0.05,
    "trail_gap": 0.005,
    "day_flow_btc_thr": 0.01,
    "day_regime_red_thr": 0.01,
    "day_regime_recover_thr": 0.005,
    "day_regime_tight_block_entry": True,
    "flat_loss_bj_open": True,
    "majors_ref": "both",
    "day_green_trail_arm": 0.03,
    "day_green_trail_gap": 0.01,
}
BASE_C = {
    "day_flow_mode": "hedge_day_open",
    "day_flow_btc_thr": 0.003,
    "day_regime_red_thr": 0.003,
    "day_regime_recover_thr": 0.0015,
    "major_flat_only_if_flow_long": True,
    "majors_ref": "both",
    "day_regime_tight_block_entry": True,
    "trail_arm": 0.07,
    "trail_gap": 0.015,
    "short_sl_board_cool_bj_day": True,
    "flat_loss_bj_open": True,
    "major_flat_short_cool_h": 2.0,
    "day_green_trail_arm": 0.05,
    "day_green_trail_gap": 0.015,
}

VARIANTS: list[tuple[str, dict]] = [
    # baseline = A/C ledger (slday ON); only measure inst_only
    ("A_inst_only", {**BASE_A, "short_sl_board_cool_bj_day": False}),
    ("C_inst_only", {**BASE_C, "short_sl_board_cool_bj_day": False}),
]

LEDGER_A = ROOT / "runs" / "bt_flows" / "F_STARS_LEDGER.json"
LEDGER_C = ROOT / "runs" / "bt_flows" / "F_C_STARS_LEDGER.json"
STAR_A = "a5g05_cs2_mfb10"
STAR_C = "t03_a7g15"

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
    soft = float(overlay.get("day_flow_btc_thr") or 0.01)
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
        daily_reset_cool=True,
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
            "n_div_exit": int(r.get("n_div_exit") or 0),
            "n_skip_major_flat_cool": int(r.get("n_skip_major_flat_cool") or 0),
            "n_short_sl_dump_cool": int(r.get("n_short_sl_dump_cool") or 0),
            "short_sl_board_cool_bj_day": bool(kw.get("short_sl_board_cool_bj_day")),
            "daily_path": str(daily_path),
            "overlay": dict(overlay or {}),
        }
        _log(
            f"OK {key} eq={eq:.1f} pnl={eq - EQ0:+.1f} "
            f"ent={out['n_enter']} sl_s={out['n_sl_short']} trail={out['n_trail']} "
            f"board_cool_skip={out['n_skip_major_flat_cool']} "
            f"slday_arm={out['n_short_sl_dump_cool']} "
            f"slday={out['short_sl_board_cool_bj_day']}"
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


def _ledger_baselines() -> tuple[dict[str, float], dict[str, float]]:
    """A/C plan ledger month-end eq (slday stacks)."""
    a = json.loads(LEDGER_A.read_text(encoding="utf-8"))
    c = json.loads(LEDGER_C.read_text(encoding="utf-8"))
    ad = (a.get("data") or {}).get(STAR_A) or {}
    cool = "" if "" in ad else (next(iter(ad.keys())) if ad else "")
    a_row = ad.get(cool) or {}
    a_eq: dict[str, float] = {}
    for lab, _, _ in WINDOWS:
        cell = a_row.get(lab) or {}
        if isinstance(cell, dict) and cell.get("eq") is not None:
            a_eq[lab] = float(cell["eq"])
    c_eq: dict[str, float] = {}
    mat = c.get("matrix") or []
    months_c: dict = {}
    if isinstance(mat, list):
        for row in mat:
            if str(row.get("star") or "") == STAR_C:
                months_c = dict(row.get("months") or {})
                break
    elif isinstance(mat, dict):
        months_c = dict((mat.get(STAR_C) or {}).get("months") or mat.get(STAR_C) or {})
    for lab, _, _ in WINDOWS:
        cell = months_c.get(lab) or {}
        if isinstance(cell, dict) and cell.get("eq") is not None:
            c_eq[lab] = float(cell["eq"])
        elif isinstance(cell, (int, float)):
            c_eq[lab] = float(cell)
    return a_eq, c_eq


def main() -> None:
    FLOW.mkdir(parents=True, exist_ok=True)
    if LOG.exists():
        LOG.write_text("", encoding="utf-8")
    stack = _load_stack()
    a_base, c_base = _ledger_baselines()
    jobs = [
        (vtag, overlay, lab, s, e)
        for vtag, overlay in VARIANTS
        for lab, s, e in WINDOWS
    ]
    keep = min(_ms(w[1]) for w in WINDOWS)
    last = max(_ms(w[2]) for w in WINDOWS) - bt.HOUR_MS
    _log(
        f"START {TAG} jobs={len(jobs)} workers={WORKERS} "
        f"variants={[v[0] for v in VARIANTS]} wins={[w[0] for w in WINDOWS]} "
        f"(inst_only only; slday baseline from A/C ledgers)"
    )
    _log(
        f"ledger A months={len(a_base)} C months={len(c_base)} "
        f"missing A={[w[0] for w in WINDOWS if w[0] not in a_base]} "
        f"missing C={[w[0] for w in WINDOWS if w[0] not in c_base]}"
    )
    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=WORKERS, initializer=_init, initargs=(keep, last, stack)
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            results.append(fut.result())
    results.sort(
        key=lambda r: (
            str(r.get("label") or ""),
            str(r.get("variant") or ""),
        )
    )
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    by_vl: dict[tuple[str, str], dict] = {}
    for r in results:
        by_vl[(str(r.get("variant") or ""), str(r.get("label") or ""))] = r

    months = [w[0] for w in WINDOWS]
    lines = [
        f"# {TAG}",
        "parity: compound eq*0.95/8; full USDT-SWAP 1H; min200;",
        "A/C_slday = plan ledger; A/C_inst = this run (slday OFF, sl_cool_bj_day ON).",
        "",
        f"{'month':8} {'A_slday':>9} {'A_inst':>9} {'dA':>8} "
        f"{'C_slday':>9} {'C_inst':>9} {'dC':>8}",
        "-" * 68,
    ]
    sum_a_b = sum_a_n = sum_c_b = sum_c_n = 0.0
    n_ok = a_win = c_win = 0
    for lab in months:
        an = by_vl.get(("A_inst_only", lab)) or {}
        cn = by_vl.get(("C_inst_only", lab)) or {}
        if an.get("error") or cn.get("error"):
            err = an.get("error") or cn.get("error")
            lines.append(f"{lab:8} ERR {err}")
            continue
        if lab not in a_base or lab not in c_base:
            lines.append(f"{lab:8} ERR missing ledger baseline")
            continue
        ea_b, ea_n = a_base[lab], float(an.get("equity_end") or 0)
        ec_b, ec_n = c_base[lab], float(cn.get("equity_end") or 0)
        da, dc = ea_n - ea_b, ec_n - ec_b
        sum_a_b += ea_b
        sum_a_n += ea_n
        sum_c_b += ec_b
        sum_c_n += ec_n
        n_ok += 1
        if ea_n > ea_b:
            a_win += 1
        if ec_n > ec_b:
            c_win += 1
        lines.append(
            f"{lab:8} {ea_b:9.1f} {ea_n:9.1f} {da:+8.1f} "
            f"{ec_b:9.1f} {ec_n:9.1f} {dc:+8.1f}"
        )
    lines.append("-" * 68)
    if n_ok:
        lines.append(
            f"{'SUM':8} {sum_a_b:9.1f} {sum_a_n:9.1f} {sum_a_n - sum_a_b:+8.1f} "
            f"{sum_c_b:9.1f} {sum_c_n:9.1f} {sum_c_n - sum_c_b:+8.1f}"
        )
        lines.append(f"inst_only months ahead: A {a_win}/{n_ok}  C {c_win}/{n_ok}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _log(f"DONE -> {OUT}")
    try:
        print("\n".join(lines), flush=True)
    except UnicodeEncodeError:
        print(
            "\n".join(lines).encode("utf-8", "replace").decode("ascii", "replace"),
            flush=True,
        )


if __name__ == "__main__":
    main()
