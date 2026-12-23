#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Strategy C — A-supplement book, **independent side engine**.

Role (portfolio): amplify / cover when A is in danger (crash months HELP vs A).
Engine (code): must NOT be A's hedge_day_open±thr03 / tight stack.
Live target: packaged as its own process alongside A and B
  (three programs, three seeds, concurrent).

Shared with A/B: only fill/TP/SL/board infra (`simulate_6slot`).
Forbidden as C primary: hedge_day_open*, hedge_band*, thr03 tight stacks
  (legacy `t03_a7g15` = paper REF only until indep C PASSes).

C indep modes lean long-seeking / dual (distinct pack tags from B):
  long_losers*, day_or_board, flip_day_and_hour, flip_both_majors, ma5, hgr.

Compound eq*0.95/8. Full USDT-SWAP. Seed EQ0=500.
"""
from __future__ import annotations

import csv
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
FLOW = ROOT / "runs" / "bt_flows"
ROUND = str(os.environ.get("BT_ROUND") or "cinv_indep")
TAG = f"F_stratC_{ROUND}_s8_eq500_min100"
OUT = FLOW / f"{TAG}.json"
LOG = FLOW / f"{TAG}.log"
LIVE_DAILY = FLOW / "F_stratC_LIVE_DAILY.log"
EQ0 = 500.0
LEVER = 10.0
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 200)
FAIL_EQ = float(os.environ.get("BT_FAIL_EQ") or 200)
WORKERS = max(1, int(os.environ.get("BT_WORKERS") or max(1, (os.cpu_count() or 4) - 2)))
EARLY_ELIM = str(os.environ.get("BT_EARLY_ELIM") or "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
DAILY_RESET_COOL = False

A_JUN = 152.84
A_AUG = 336.6
A_EQ = {"jun26": A_JUN, "aug26": A_AUG, "mar26": 548.6, "apr26": 545.6}
CRASH_MONTHS = {"jun26", "aug26"}
WIN_MONTHS = {"mar26", "apr26"}
DRAG_SOFT = 150.0
DRAG_HARD = 250.0
BE_CUT = EQ0
JUN_STRONG = EQ0 + (EQ0 - A_JUN)
AUG_STRONG = EQ0 + (EQ0 - A_AUG)

WINDOWS_ALL = [
    ("jun26", "2026-06-01", "2026-07-01"),
    ("aug26", "2026-08-01", "2026-09-01"),
    ("mar26", "2026-03-01", "2026-04-01"),
    ("apr26", "2026-04-01", "2026-05-01"),
]

# C core: independent; no A's flip hook / tight
C_CORE = {
    "trail_arm": 0.07,
    "trail_gap": 0.015,
    "majors_ref": "both",
    "day_regime_tight_block_entry": False,
    "major_up_flip_long": False,
    "major_flip_long_min_btc": 0.0,
    "flat_short_on_major_up": True,
    "major_flat_short_cool_h": 2.0,
    "flat_loss_bj_open": False,
    "short_sl_board_cool_bj_day": False,
    "consec_sl_cap": 0,
    "daily_sl_cap": 0,
}
DSL2 = {"daily_sl_cap": 2, "daily_sl_flat": True}
CS2 = {"consec_sl_cap": 2, "consec_sl_cool_h": 1.0, "consec_sl_flat": True}

# Distinct from B pack tags — C supplement lean (still indep modes)
PACKS: dict[str, list[tuple[str, dict]]] = {
    "cinv_indep": [
        ("c_ll_up", {**C_CORE, "day_flow_mode": "long_losers_up"}),
        ("c_ll_both", {**C_CORE, "day_flow_mode": "long_losers_both_up"}),
        ("c_day_or_board", {**C_CORE, "day_flow_mode": "day_or_board"}),
        ("c_flip_dh", {**C_CORE, "day_flow_mode": "flip_day_and_hour"}),
        ("c_flip_both", {**C_CORE, "day_flow_mode": "flip_both_majors"}),
        ("c_ma5", {**C_CORE, "day_flow_mode": "ma5_slope_side"}),
        ("c_hgr", {**C_CORE, "day_flow_mode": "hour_red_short_or_green_long_losers"}),
        ("c_hb", {**C_CORE, "day_flow_mode": "hour_board_count"}),
        ("c_both", {**C_CORE, "day_flow_mode": "both_sides"}),
        ("c_ll_cs2", {**C_CORE, "day_flow_mode": "long_losers_up", **CS2, **DSL2}),
        ("c_flip_dh_cs2", {**C_CORE, "day_flow_mode": "flip_day_and_hour", **CS2, **DSL2}),
        ("c_hgr_a9", {
            **C_CORE,
            "day_flow_mode": "hour_red_short_or_green_long_losers",
            "trail_arm": 0.09,
            "trail_gap": 0.02,
            **DSL2,
        }),
    ],
}

_ONLY_V = {
    x.strip() for x in str(os.environ.get("BT_VARIANTS") or "").split(",") if x.strip()
}
_ONLY_W = {
    x.strip() for x in str(os.environ.get("BT_WINDOWS") or "").split(",") if x.strip()
}
_CRASH_FIRST = ("jun26", "aug26")


def _order_wins(wins: list[tuple]) -> list[tuple]:
    head = [w for w in wins if w[0] in _CRASH_FIRST]
    head.sort(key=lambda w: _CRASH_FIRST.index(w[0]) if w[0] in _CRASH_FIRST else 99)
    return head + [w for w in wins if w[0] not in _CRASH_FIRST]


if str(os.environ.get("BT_WINDOWS") or "").strip().lower() == "all":
    WINS = _order_wins(list(WINDOWS_ALL))
elif _ONLY_W:
    WINS = _order_wins([w for w in WINDOWS_ALL if w[0] in _ONLY_W])
else:
    WINS = [w for w in WINDOWS_ALL if w[0] == "jun26"]

_WORKER: dict = {}


def _ms(day: str) -> int:
    y, m, d = map(int, day.split("-"))
    return int(datetime(y, m, d, tzinfo=BJ).timestamp() * 1000)


def _log(msg: str) -> None:
    line = f"[{datetime.now(BJ).strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _resolve_variants() -> list[tuple[str, dict]]:
    pack = FLOW / f"F_stratC_{ROUND}_pack.json"
    if pack.exists():
        raw = json.loads(pack.read_text(encoding="utf-8"))
        rows = raw if isinstance(raw, list) else raw.get("variants") or []
        out = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            tag = str(r.get("tag") or "").strip()
            ov = r.get("overlay") or {}
            if tag and isinstance(ov, dict):
                out.append((tag, dict(ov)))
        if out:
            return out
    base = PACKS.get(ROUND) or PACKS["cinv_indep"]
    return [v for v in base if (not _ONLY_V or v[0] in _ONLY_V)]


def _load_stack() -> dict:
    return {
        "min_vol": 20e6,
        "max_abs_ret": 0.0,
        "skip_dd_6h": 0.10,
    }


def _init_worker(keep_ms: int, last_ms: int, stack: dict) -> None:
    bt.FEE = 0.0005
    a6.FEE = 0.0005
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


def _month_gate(label: str, eq: float) -> str:
    short = label[:3].upper()
    a = A_EQ.get(label)
    if label in CRASH_MONTHS and a is not None:
        strong = JUN_STRONG if label == "jun26" else AUG_STRONG
        if eq >= strong - 1e-9:
            return f"{short}_STRONG"
        if eq > a + 1e-9:
            return f"{short}_HELP"
        return f"{short}_SYNC"
    if label in WIN_MONTHS:
        if eq >= BE_CUT - 1e-9:
            return f"{short}_BE"
        if eq >= EQ0 - DRAG_SOFT - 1e-9:
            return f"{short}_FLAT"
        if eq >= EQ0 - DRAG_HARD - 1e-9:
            return f"{short}_DRAG"
        return f"{short}_COST"
    return short


def _month_eliminates(label: str, eq: float, *, error: bool = False) -> tuple[bool, str]:
    if error:
        return True, "error"
    if eq < FAIL_EQ - 1e-9:
        return True, f"EQ_LT_{int(FAIL_EQ)}"
    if label in CRASH_MONTHS and label in A_EQ:
        if eq <= float(A_EQ[label]) + 1e-9:
            return True, f"{label[:3].upper()}_SYNC"
    if label in WIN_MONTHS and eq < EQ0 - DRAG_HARD - 1e-9:
        return True, f"{label[:3].upper()}_COST"
    return False, _month_gate(label, eq)


_AUG_WATCH = ("2026-08-18", "2026-08-19", "2026-08-22", "2026-08-23")


def _dump_dayeq(daily_path: Path, key: str, eq_end: float) -> None:
    if not daily_path.exists():
        return
    rows = []
    try:
        with daily_path.open(encoding="utf-8-sig", newline="") as f:
            rdr = csv.reader(f)
            next(rdr, None)
            for r in rdr:
                if len(r) < 12:
                    continue
                rows.append(
                    {
                        "day": r[0],
                        "eq": float(r[1]),
                        "mtm": float(r[2]),
                        "pnl": float(r[3]),
                        "ent": int(float(r[8])),
                        "trail": int(float(r[10])),
                        "sl": int(float(r[11])),
                    }
                )
    except Exception as e:
        print(f"  DAYEQ_READ_FAIL {key}: {e}", flush=True)
        return
    if not rows:
        return
    lines = [f"===== DAYEQ {key} end={eq_end:.1f} n_days={len(rows)} ====="]
    for r in rows:
        mark = ""
        if r["day"] in _AUG_WATCH:
            mark = " <<WATCH"
        if r["pnl"] <= -50 or r["sl"] >= 5:
            mark = f"{mark} <<BAD".strip()
        lines.append(
            f"  {r['day']} eq={r['eq']:.1f} mtm={r['mtm']:.1f} "
            f"pnl={r['pnl']:+.1f} ent={r['ent']} trail={r['trail']} sl={r['sl']}{mark}"
        )
    worst = sorted(rows, key=lambda x: x["pnl"])[:5]
    lines.append("  -- worst5 --")
    for r in worst:
        lines.append(
            f"  {r['day']} pnl={r['pnl']:+.1f} eq={r['eq']:.1f} sl={r['sl']} ent={r['ent']}"
        )
    lines.append(f"===== END DAYEQ {key} =====")
    block = "\n".join(lines)
    print(block, flush=True)
    try:
        with LIVE_DAILY.open("a", encoding="utf-8") as f:
            f.write(block + "\n\n")
    except Exception:
        pass


def _job(item: tuple) -> dict:
    vtag, overlay, label, start_day, end_day = item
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
        sl=0.10,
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
        short_sl_board_cool_bj_day=False,
        major_reclaim_day_open=True,
        major_up_flip_long=False,
        board_rank_h=6,
        day_flow_mode="long_losers_up",
        day_flow_btc_thr=0.0,
        hedge_flip_free_slots=4,
        daily_reset_cool=bool(DAILY_RESET_COOL),
        trail_arm=0.07,
        trail_gap=0.015,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=float(base.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=0.10 * float(LEVER),
        allow_mid_refill=True,
        flat_all_bj_open=False,
        flat_loss_bj_open=False,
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
        day_regime_tight_block_entry=False,
        day_green_trail_arm=0.05,
        day_green_trail_gap=0.015,
        day_regime_red_thr=0.01,
        day_regime_recover_thr=0.005,
        majors_ref="both",
        daily_path=daily_path,
        daily_print_tag=f"{vtag}/{label}",
        keep_trades=False,
        min_disp=0.08,
        min_vol=float(base.get("min_vol") or 20e6),
        min_abs_ret=0.05,
        max_abs_ret=0.0,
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
            "daily_path": str(daily_path),
            "overlay": dict(overlay or {}),
        }
        _dump_dayeq(daily_path, key, eq)
        gate = _month_gate(label, eq)
        _log(
            f"OK {key} eq={eq:.1f} pnl={eq - EQ0:+.1f} "
            f"long={out['n_enter_long']} trail={out['n_trail']} "
            f"sl_s={out['n_sl_short']} {gate}"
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
    LIVE_DAILY.write_text(
        f"# C LIVE day-equity  start={datetime.now(BJ).isoformat()}  round={ROUND}\n\n",
        encoding="utf-8",
    )
    stack = _load_stack()
    variants = _resolve_variants()
    jobs = [
        (vtag, overlay, lab, s, e)
        for vtag, overlay in variants
        for lab, s, e in WINS
    ]
    if not jobs:
        _log("no jobs")
        return
    keep = min(_ms(w[1]) for w in WINS)
    last = max(_ms(w[2]) for w in WINS) - bt.HOUR_MS
    _log(
        f"START {TAG} jobs={len(jobs)} workers={WORKERS} "
        f"variants={[v[0] for v in variants]} wins={[w[0] for w in WINS]} "
        f"early_elim={EARLY_ELIM} "
        f"goal: C indep supplement (crash HELP vs A); NOT thr03 A-clone"
    )
    rows: list[dict] = []
    eliminated: dict[str, str] = {}
    with ProcessPoolExecutor(
        max_workers=WORKERS,
        initializer=_init_worker,
        initargs=(keep, last, stack),
    ) as ex:
        if EARLY_ELIM:
            for lab, s, e in WINS:
                active = [(vt, ov) for vt, ov in variants if vt not in eliminated]
                if not active:
                    _log(f"WAVE {lab} skip — all eliminated")
                    break
                wave_jobs = [(vt, ov, lab, s, e) for vt, ov in active]
                _log(f"WAVE {lab} n={len(wave_jobs)} elim={len(eliminated)}")
                futs = {ex.submit(_job, j): j for j in wave_jobs}
                for fut in as_completed(futs):
                    r = fut.result()
                    rows.append(r)
                    v = str(r.get("variant") or "")
                    if not v or v in eliminated:
                        continue
                    if r.get("error"):
                        eliminated[v] = f"{lab}:error"
                        _log(f"ELIM {v} @{lab} error — skip later")
                        continue
                    eq = float(r.get("equity_end") or 0.0)
                    bad, why = _month_eliminates(lab, eq)
                    if bad:
                        eliminated[v] = f"{lab}:{why}:eq={eq:.1f}"
                        _log(f"ELIM {v} @{lab} {why} eq={eq:.1f} — skip later")
            done = {(str(r.get("variant")), str(r.get("label"))) for r in rows}
            for vt, _ov in variants:
                if vt not in eliminated:
                    continue
                for lab, _s, _e in WINS:
                    if (vt, lab) in done:
                        continue
                    rows.append(
                        {
                            "key": f"{vt}/{lab}",
                            "variant": vt,
                            "label": lab,
                            "equity_end": 0.0,
                            "error": f"skipped_elim:{eliminated[vt]}",
                            "eliminated": True,
                        }
                    )
            _log(f"EARLY_ELIM eliminated={len(eliminated)}/{len(variants)}")
        else:
            futs = [ex.submit(_job, j) for j in jobs]
            for fut in as_completed(futs):
                rows.append(fut.result())
    OUT.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _log(f"DONE {OUT}")


if __name__ == "__main__":
    main()
