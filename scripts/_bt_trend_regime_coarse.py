#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coarse screen: BTC BJ daily MA50/200 3-state trend gate on melt17% F pack.

FAST / non-parity: intrabar=None (1H SL-before-TP). Direction only.
Windows: last-1y + random12 (seed 20260818).

Actions per regime (new entries only; holds unchanged):
  full | half (margin×0.5) | block

Order: baseline → soft reduce → soft bull-only → hard bull+range half → hard bull.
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

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = 0.17
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS
# Need ~200 BJ days before window for MA200
TREND_PAD = 250 * bt.DAY_MS
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / f"live_melt17_trend_regime_coarse_eq{int(EQ0)}.json"
TXT = OUT.with_suffix(".txt")

# (label, bull, range, bear)
VARIANTS = (
    ("melt17%", "full", "full", "full"),
    ("soft_BR_half", "half", "half", "full"),  # step1: soft only
    ("soft_bull_half", "half", "full", "full"),
    ("hardB_rangeH", "block", "half", "full"),  # step3 combo
    ("hard_bull", "block", "full", "full"),
)

_WORKER: dict = {}


def _init(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - TREND_PAD, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps


def _run(bull: str, rng: str, bear: str, t0: int, t1: int) -> dict:
    maps = _WORKER["maps"]
    stamps = [t for t in _WORKER["stamps"] if t0 <= t < t1]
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
        intrabar=None,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        trend_bull=bull,
        trend_range=rng,
        trend_bear=bear,
    )
    return {
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_day_melt": r.get("n_day_melt"),
        "n_skip_trend": r.get("n_skip_trend"),
        "n_enter_trend_half": r.get("n_enter_trend_half"),
        "n_enter_by_regime": r.get("n_enter_by_regime"),
        "n_hours_by_regime": r.get("n_hours_by_regime"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def _job(args: tuple) -> dict:
    kind, label, bull, rng, bear, t0, t1, idx = args
    row = _run(bull, rng, bear, t0, t1)
    row.update(
        {
            "kind": kind,
            "label": label,
            "trend_bull": bull,
            "trend_range": rng,
            "trend_bear": bear,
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
    for label, bull, rng, bear in VARIANTS:
        jobs.append(("last1y", label, bull, rng, bear, t_last1y, last + bt.HOUR_MS, 0))
    for label, bull, rng, bear in VARIANTS:
        for i, t0 in enumerate(starts, 1):
            jobs.append(("r12", label, bull, rng, bear, int(t0), int(t0) + YEAR, i))

    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 8), 14, len(jobs)))
    rng1 = (
        f"{datetime.fromtimestamp(t_last1y / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    print(
        f"jobs={len(jobs)} workers={workers} last1y={rng1} "
        f"r12_seed={SEED} melt={MELT:.0%} coarse=no_intrabar",
        flush=True,
    )
    for label, bull, rng, bear in VARIANTS:
        print(f"  scheme {label}: bull={bull} range={rng} bear={bear}", flush=True)

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(int(keep), int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            hrs = row.get("n_hours_by_regime") or {}
            print(
                f"DONE {row['kind']} {row['label']}"
                + (f"#{row['idx']}" if row["kind"] == "r12" else "")
                + f": pnl={float(row.get('pnl') or 0):+.1f} dd={row.get('dd')}% "
                f"ent={row.get('n_enter')} skipT={row.get('n_skip_trend')} "
                f"hrsB/R/E={hrs.get('bull', 0)}/{hrs.get('range', 0)}/{hrs.get('bear', 0)}",
                flush=True,
            )

    by_label: dict[str, dict] = {}
    for label, bull, rng, bear in VARIANTS:
        last1y = next(r for r in rows if r["kind"] == "last1y" and r["label"] == label)
        r12 = [r for r in rows if r["kind"] == "r12" and r["label"] == label]
        r12.sort(key=lambda x: int(x.get("idx") or 0))
        by_label[label] = {
            "trend_bull": bull,
            "trend_range": rng,
            "trend_bear": bear,
            "last1y": last1y,
            "random12": _summ_r12(r12),
            "r12_samples": [
                {
                    "idx": r["idx"],
                    "range": r.get("range"),
                    "pnl": r.get("pnl"),
                    "dd": r.get("dd"),
                    "blew": r.get("blew"),
                    "n_skip_trend": r.get("n_skip_trend"),
                    "n_enter_trend_half": r.get("n_enter_trend_half"),
                }
                for r in r12
            ],
        }

    base = by_label["melt17%"]["last1y"]
    base_pnl = float(base.get("pnl") or 0)
    base_r12 = by_label["melt17%"]["random12"]["med_pnl"]
    for label, block in by_label.items():
        block["last1y"]["vs_melt17"] = round(
            float(block["last1y"].get("pnl") or 0) - base_pnl, 2
        )
        block["random12"]["vs_melt17_med"] = round(
            float(block["random12"]["med_pnl"]) - float(base_r12), 2
        )

    # Rank by r12 med_pnl then last1y (coarse pick)
    ranked = sorted(
        by_label.items(),
        key=lambda kv: (
            float(kv[1]["random12"]["med_pnl"]),
            float(kv[1]["last1y"].get("pnl") or 0),
        ),
        reverse=True,
    )
    best_label = ranked[0][0]

    report = {
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "parity": (
            "COARSE screen: melt17% 不跨日 block + live F pack; "
            "BTC BJ daily MA50/200 regime; no intrabar (1H SL-before-TP); "
            "last1y+r12 seed20260818 — NOT live-ready"
        ),
        "regime": "bull: c>MA50>MA200; bear: c<MA50<MA200; else range; prior BJ days only",
        "last1y_range": rng1,
        "best_coarse": best_label,
        "by_label": by_label,
    }
    FLOW.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== melt17% + BTC MA trend regime COARSE (eq0={EQ0}, no intrabar) ===",
        f"last1y: {rng1}",
        "regime: bull c>MA50>MA200 | bear c<MA50<MA200 | else range (prior BJ days)",
        "action: full | half(×0.5 margin) | block — new entries only",
        "",
        f"{'label':>16} {'B/R/E':>16} {'last1y_pnl':>12} {'dd%':>7} {'ent':>6} "
        f"{'skipT':>6} {'vs_m17':>10} | {'r12_pos':>7} {'r12_med':>10} {'r12_dd':>7} {'vs_med':>10}",
    ]
    for label, bull, rng, bear in VARIANTS:
        b = by_label[label]
        L = b["last1y"]
        R = b["random12"]
        mark = " <<" if label == best_label else ""
        lines.append(
            f"{label:>16} {f'{bull}/{rng}/{bear}':>16} "
            f"{float(L.get('pnl') or 0):+12.1f} {float(L.get('dd') or 0):7.1f} "
            f"{int(L.get('n_enter') or 0):6d} {int(L.get('n_skip_trend') or 0):6d} "
            f"{float(L.get('vs_melt17') or 0):+10.1f} | "
            f"{R['pos']:2d}/{R['n']:<4d} {R['med_pnl']:+10.1f} {R['med_dd']:7.1f} "
            f"{float(R.get('vs_melt17_med') or 0):+10.1f}{mark}"
        )
    lines.append("")
    lines.append(f"COARSE pick (r12 med then last1y): {best_label}")
    lines.append("Next: confirm finalist with full intrabar if better than baseline.")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
