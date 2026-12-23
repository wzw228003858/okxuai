#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""melt17% 不跨日 + day-SL soft half-margin (new entries only).

After BJ-day SL count >= N, new-entry margin *= 0.5; open legs unchanged.
Windows: last-1y + random12 (seed 20260818). Compare N=0 / 2 / 3.
"""
from __future__ import annotations

import gc
import json
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")
os.environ.setdefault("BT_INTRA_MAX_FILES", "20")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = 0.17
SOFT_MULT = 0.5
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"live_melt17_day_sl_soft_half_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

VARIANTS = (
    (0, "melt17%"),
    (2, "melt17%+softSL2_half"),
    (3, "melt17%+softSL3_half"),
)

_WORKER: dict = {}


def _init(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib


def _run(soft_cap: int, t0: int, t1: int) -> dict:
    maps = _WORKER["maps"]
    stamps = [t for t in _WORKER["stamps"] if t0 <= t < t1]
    ib = _WORKER["intrabar"]
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    if len(stamps) < 48:
        return {"pnl": 0.0, "dd": 0.0, "blew": True, "n_enter": 0, "error": "short"}
    bt.GATES["min_abs_ret"] = 0.10
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=MAX_SLOTS,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        daily_sl_soft_cap=int(soft_cap),
        daily_sl_soft_mult=SOFT_MULT,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_day_melt": r.get("n_day_melt"),
        "n_day_sl_soft": r.get("n_day_sl_soft"),
        "n_enter_soft": r.get("n_enter_soft"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def _job(args: tuple) -> dict:
    kind, soft_cap, label, t0, t1, idx = args
    row = _run(soft_cap, t0, t1)
    row.update(
        {
            "kind": kind,
            "label": label,
            "soft_cap": int(soft_cap),
            "idx": idx,
        }
    )
    return row


def _summ_r12(rows: list[dict]) -> dict:
    pnls = [float(r.get("pnl") or 0) for r in rows]
    dds = [float(r.get("dd") or 0) for r in rows]
    pos = sum(1 for p in pnls if p > 0)
    return {
        "n": len(rows),
        "pos": pos,
        "neg": len(rows) - pos,
        "med_pnl": round(median(pnls), 2) if pnls else 0.0,
        "mean_pnl": round(sum(pnls) / max(1, len(pnls)), 2),
        "med_dd": round(median(dds), 2) if dds else 0.0,
        "max_dd": round(max(dds), 2) if dds else 0.0,
        "blew_n": sum(1 for r in rows if r.get("blew")),
    }


def main() -> int:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t_last1y = int(last - 365 * bt.DAY_MS)
    cand = [t for t in stamps_all if stamps_all[0] <= t <= last - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))
    keep = min(t_last1y, min(starts)) - bt.DAY_MS
    del maps, stamps_all
    gc.collect()

    jobs: list[tuple] = []
    for soft, label in VARIANTS:
        jobs.append(("last1y", soft, label, t_last1y, last + bt.HOUR_MS, 0))
    for soft, label in VARIANTS:
        for i, t0 in enumerate(starts, 1):
            jobs.append(("r12", soft, label, int(t0), int(t0) + YEAR, i))

    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 6), 12, len(jobs)))
    rng1 = (
        f"{datetime.fromtimestamp(t_last1y/1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last/1000, BJ):%Y-%m-%d}"
    )
    print(
        f"jobs={len(jobs)} workers={workers} last1y={rng1} "
        f"r12_seed={SEED} soft_mult={SOFT_MULT} melt={MELT:.0%}",
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(int(keep), int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            print(
                f"DONE {row['kind']} {row['label']}"
                + (f"#{row['idx']}" if row["kind"] == "r12" else "")
                + f": pnl={float(row.get('pnl') or 0):+.1f} dd={row.get('dd')}% "
                f"softDays={row.get('n_day_sl_soft')} softEnt={row.get('n_enter_soft')}",
                flush=True,
            )

    by_label: dict[str, dict] = {}
    for soft, label in VARIANTS:
        last1y = next(r for r in rows if r["kind"] == "last1y" and r["label"] == label)
        r12 = [r for r in rows if r["kind"] == "r12" and r["label"] == label]
        r12.sort(key=lambda x: int(x.get("idx") or 0))
        by_label[label] = {
            "soft_cap": soft,
            "last1y": last1y,
            "random12": _summ_r12(r12),
            "r12_samples": [
                {
                    "idx": r["idx"],
                    "range": r.get("range"),
                    "pnl": r.get("pnl"),
                    "dd": r.get("dd"),
                    "blew": r.get("blew"),
                    "n_day_sl_soft": r.get("n_day_sl_soft"),
                    "n_enter_soft": r.get("n_enter_soft"),
                }
                for r in r12
            ],
        }

    base = by_label["melt17%"]["last1y"]
    base_pnl = float(base.get("pnl") or 0)
    for label, block in by_label.items():
        block["last1y"]["vs_melt17"] = round(
            float(block["last1y"].get("pnl") or 0) - base_pnl, 2
        )

    report = {
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "parity": (
            "live pack + melt17% 不跨日 block; soft: BJ-day SL>=N → new margin×0.5; "
            "holds unchanged; last1y+r12 seed20260818; intrabar"
        ),
        "soft_mult": SOFT_MULT,
        "last1y_range": rng1,
        "by_label": by_label,
    }
    FLOW.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== melt17% + day-SL soft half-margin (eq0={EQ0}) ===",
        f"last1y: {rng1}",
        f"rule: BJ-day SL>=N → new entry margin×{SOFT_MULT} (open legs untouched)",
        "",
        f"{'label':>22} {'softN':>5} {'last1y_pnl':>12} {'dd%':>7} {'softD':>6} "
        f"{'softE':>6} {'vs_m17':>10} | {'r12_pos':>7} {'r12_med':>10} {'r12_dd':>7}",
    ]
    for soft, label in VARIANTS:
        b = by_label[label]
        L = b["last1y"]
        R = b["random12"]
        lines.append(
            f"{label:>22} {soft:5d} "
            f"{float(L.get('pnl') or 0):+12.1f} {float(L.get('dd') or 0):7.1f} "
            f"{int(L.get('n_day_sl_soft') or 0):6d} {int(L.get('n_enter_soft') or 0):6d} "
            f"{float(L.get('vs_melt17') or 0):+10.1f} | "
            f"{R['pos']:2d}/{R['n']:<4d} {R['med_pnl']:+10.1f} {R['med_dd']:7.1f}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
