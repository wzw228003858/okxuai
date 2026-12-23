#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10: post-TP refill guards — same-inst cool / bounce / TP-burst pause.

Windows: last-1y + random12 (seed 20260818).
BT_COARSE=1 → intrabar=None (1H SL-before-TP, marked coarse).
Else → offline intrabar drill-down.

Parity pack (recommend_F_sl10): 8slot TP3/SL10 hold18 melt17% displace ON
consec SL 3→12h flat, SL cool 1h, entry_block_last=480, compound eq*0.95/8.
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

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")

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
COARSE = os.environ.get("BT_COARSE", "").strip().lower() in {"1", "true", "yes", "on"}
# Optional: comma labels to run subset (for intrabar confirm)
ONLY = {
    x.strip()
    for x in (os.environ.get("BT_ONLY_LABELS") or "").split(",")
    if x.strip()
}
# last1y | r12 | both (default both = random12 + last1y)
_WIN = (os.environ.get("BT_WINDOWS") or "both").strip().lower()
RUN_LAST1Y = _WIN in {"both", "last1y", "1y", "last"}
RUN_R12 = _WIN in {"both", "r12", "random12", "random"}

FLOW = ROOT / "runs" / "bt_flows"
TAG = "F_sl10_post_tp_refill_guard_" + ("coarse" if COARSE else "intrabar") + f"_eq{int(EQ0)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

# (label, kwargs overrides vs baseline)
# baseline = immediate TP reentry, bounce off, tp_burst off
VARIANTS: list[tuple[str, dict]] = [
    ("baseline", {}),
    # A: same-inst TP cool
    ("A_cool_15m", {"tp_reentry": "cool", "tp_cool_h": 0.25}),
    ("A_cool_30m", {"tp_reentry": "cool", "tp_cool_h": 0.5}),
    ("A_cool_1h", {"tp_reentry": "cool", "tp_cool_h": 1.0}),
    ("A_hour", {"tp_reentry": "hour", "tp_cool_h": 0.0}),
    # B: bounce from low24
    ("B_bounce10", {"max_bounce_from_low24": 0.10}),
    ("B_bounce15", {"max_bounce_from_low24": 0.15}),
    ("B_bounce20", {"max_bounce_from_low24": 0.20}),
    ("B_bounce25", {"max_bounce_from_low24": 0.25}),
    # C: TP burst pause
    (
        "C_3@10m_p30m",
        {"tp_burst_cap": 3, "tp_burst_win_sec": 600.0, "tp_burst_cool_sec": 1800.0},
    ),
    (
        "C_3@15m_p60m",
        {"tp_burst_cap": 3, "tp_burst_win_sec": 900.0, "tp_burst_cool_sec": 3600.0},
    ),
    (
        "C_4@15m_p30m",
        {"tp_burst_cap": 4, "tp_burst_win_sec": 900.0, "tp_burst_cool_sec": 1800.0},
    ),
    (
        "C_5@30m_p60m",
        {"tp_burst_cap": 5, "tp_burst_win_sec": 1800.0, "tp_burst_cool_sec": 3600.0},
    ),
]

_WORKER: dict = {}


def _init(keep_ms: int, last_ms: int) -> None:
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
    ib = None
    if not COARSE:
        from bt_intrabar import IntraBarResolver  # noqa: WPS433

        ib = IntraBarResolver(
            offline=False, keep_from_ms=keep_ms, http_workers=1
        )
        ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib


def _run(ov: dict, t0: int, t1: int) -> dict:
    maps = _WORKER["maps"]
    stamps = [t for t in _WORKER["stamps"] if t0 <= t < t1]
    ib = _WORKER["intrabar"]
    gc.collect()
    if len(stamps) < 48:
        return {"pnl": 0.0, "dd": 0.0, "blew": True, "n_enter": 0, "error": "short"}
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": 0.03,
        "sl": 0.10,
        "max_slots": MAX_SLOTS,
        "max_hold_h": 18,
        "sl_cool_h": 1.0,
        "tp_reentry": "immediate",
        "tp_cool_h": 0.0,
        "tp_burst_cap": 0,
        "tp_burst_win_sec": 0.0,
        "tp_burst_cool_sec": 0.0,
        "entry_window_sec": 0,
        "entry_block_first_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": ib,
        "topup_floor": 0.0,
        "keep_trades": False,
        "eq0": EQ0,
        "consec_sl_cap": 3,
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": MELT,
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "board_displace_filter": True,
        "require_top_n_all_abs": False,
        "board_rank_h": 24,
        "board_refresh": "hour",
        "fullbook_loss_frac": 0.0,
        "max_bounce_from_low24": 0.0,
        "stop_at_min_eq": True,
        "eod_flat": True,
    }
    kw.update(ov)
    r = a6.simulate_6slot(maps, stamps, set(), **kw)
    return {
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": r.get("ret_pct"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_refill_mid": r.get("n_refill_mid"),
        "n_skip_tp_reentry": r.get("n_skip_tp_reentry"),
        "n_skip_bounce": r.get("n_skip_bounce"),
        "n_skip_tp_burst": r.get("n_skip_tp_burst"),
        "n_day_melt": r.get("n_day_melt"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "tp_reentry": r.get("tp_reentry"),
        "tp_cool_h": r.get("tp_cool_h"),
        "max_bounce_from_low24": r.get("max_bounce_from_low24"),
        "tp_burst_cap": r.get("tp_burst_cap"),
        "tp_burst_win_sec": r.get("tp_burst_win_sec"),
        "tp_burst_cool_sec": r.get("tp_burst_cool_sec"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
    }


def _job(args: tuple) -> dict:
    kind, label, ov, t0, t1, idx = args
    row = _run(ov, t0, t1)
    row.update({"kind": kind, "label": label, "idx": idx, "overrides": ov})
    return row


def _summ_r12(rows: list[dict]) -> dict:
    eqs = [float(r.get("equity_end") or 0) for r in rows]
    pnls = [float(r.get("pnl") or 0) for r in rows]
    dds = [float(r.get("dd") or 0) for r in rows]
    pos = sum(1 for p in pnls if p > 0)
    return {
        "n": len(rows),
        "pos": pos,
        "neg": len(rows) - pos,
        "med_eq": round(median(eqs), 2) if eqs else 0.0,
        "med_pnl": round(median(pnls), 2) if pnls else 0.0,
        "mean_pnl": round(sum(pnls) / max(1, len(pnls)), 2),
        "med_dd": round(median(dds), 2) if dds else 0.0,
        "max_dd": round(max(dds), 2) if dds else 0.0,
        "blew_n": sum(1 for r in rows if r.get("blew")),
        "med_skip_tp": round(
            median([float(r.get("n_skip_tp_reentry") or 0) for r in rows]), 1
        )
        if rows
        else 0.0,
        "med_skip_bounce": round(
            median([float(r.get("n_skip_bounce") or 0) for r in rows]), 1
        )
        if rows
        else 0.0,
        "med_skip_burst": round(
            median([float(r.get("n_skip_tp_burst") or 0) for r in rows]), 1
        )
        if rows
        else 0.0,
    }


def _workers(n_jobs: int) -> int:
    cpu = int(os.cpu_count() or 4)
    env = os.getenv("BT_WORKERS")
    if env:
        try:
            return max(1, min(int(env), n_jobs))
        except ValueError:
            pass
    return max(1, min(16, cpu - 2, n_jobs))


def main() -> int:
    variants = [v for v in VARIANTS if not ONLY or v[0] in ONLY]
    if not variants:
        raise SystemExit(f"BT_ONLY_LABELS matched nothing: {ONLY}")

    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t_last1y = int(last - 365 * bt.DAY_MS)
    starts: list[int] = []
    if RUN_R12:
        cand = [t for t in stamps_all if stamps_all[0] <= t <= last - YEAR]
        cand_d = cand[::24] or cand
        starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))
    keep = (min(t_last1y, min(starts)) if starts else t_last1y) - bt.DAY_MS
    del maps, stamps_all
    gc.collect()

    jobs: list[tuple] = []
    if RUN_LAST1Y:
        for label, ov in variants:
            jobs.append(("last1y", label, ov, t_last1y, last + bt.HOUR_MS, 0))
    if RUN_R12:
        for label, ov in variants:
            for i, t0 in enumerate(starts, 1):
                jobs.append(("r12", label, ov, int(t0), int(t0) + YEAR, i))
    if not jobs:
        raise SystemExit(f"BT_WINDOWS={_WIN!r} produced no jobs")

    workers = _workers(len(jobs))
    rng1 = (
        f"{datetime.fromtimestamp(t_last1y / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    note = "coarse 1H SL-before-TP" if COARSE else "intrabar drill-down"
    print(
        f"jobs={len(jobs)} workers={workers} windows={_WIN} last1y={rng1} "
        f"r12_seed={SEED if RUN_R12 else '-'} melt={MELT:.0%} {note} "
        f"variants={len(variants)}",
        flush=True,
    )
    for label, ov in variants:
        print(f"  {label}: {ov or '{}'}", flush=True)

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
                + f": eq={float(row.get('equity_end') or 0):.1f} "
                f"pnl={float(row.get('pnl') or 0):+.1f} dd={row.get('dd')}% "
                f"ent={row.get('n_enter')} "
                f"skipTP={row.get('n_skip_tp_reentry')} "
                f"skipB={row.get('n_skip_bounce')} "
                f"skipBurst={row.get('n_skip_tp_burst')}",
                flush=True,
            )

    by_label: dict[str, dict] = {}
    for label, ov in variants:
        last1y = next(
            (r for r in rows if r["kind"] == "last1y" and r["label"] == label),
            None,
        )
        r12 = [r for r in rows if r["kind"] == "r12" and r["label"] == label]
        r12.sort(key=lambda x: int(x.get("idx") or 0))
        block: dict = {
            "overrides": ov,
            "random12": _summ_r12(r12) if r12 else None,
            "r12_samples": [
                {
                    "idx": r.get("idx"),
                    "pnl": r.get("pnl"),
                    "equity_end": r.get("equity_end"),
                    "dd": r.get("dd"),
                    "n_enter": r.get("n_enter"),
                }
                for r in r12
            ],
        }
        if last1y is not None:
            block["last1y"] = {
                k: last1y.get(k)
                for k in (
                    "pnl",
                    "equity_end",
                    "ret_pct",
                    "dd",
                    "min_eq",
                    "n_enter",
                    "n_tp",
                    "n_sl",
                    "n_skip_tp_reentry",
                    "n_skip_bounce",
                    "n_skip_tp_burst",
                    "blew",
                    "range",
                )
            }
        by_label[label] = block

    base = by_label.get("baseline") or next(iter(by_label.values()))
    if RUN_R12 and base.get("random12"):
        base_med = float(base["random12"]["med_eq"])
        base_pos = int(base["random12"]["pos"])
        base_dd = float(base["random12"]["med_dd"])
        for label, block in by_label.items():
            r12 = block["random12"] or _summ_r12([])
            block["vs_baseline"] = {
                "r12_med_eq_delta": round(float(r12["med_eq"]) - base_med, 2),
                "r12_pos_delta": int(r12["pos"]) - base_pos,
                "r12_med_eq_ratio": round(float(r12["med_eq"]) / base_med, 4)
                if base_med
                else None,
            }
            med_ok = float(r12["med_eq"]) >= base_med * 0.90
            pos_ok = int(r12["pos"]) >= base_pos
            dd_better = float(r12["med_dd"]) + 5.0 < base_dd
            eq_close = float(r12["med_eq"]) >= base_med * 0.85
            block["coarse_survivor"] = bool(
                label == "baseline" or (pos_ok and med_ok) or (dd_better and eq_close)
            )
    else:
        base_eq = float((base.get("last1y") or {}).get("equity_end") or 0)
        for label, block in by_label.items():
            L = block.get("last1y") or {}
            eq = float(L.get("equity_end") or 0)
            block["vs_baseline"] = {
                "last1y_eq_delta": round(eq - base_eq, 2),
                "last1y_eq_ratio": round(eq / base_eq, 4) if base_eq else None,
            }
            block["coarse_survivor"] = None

    payload = {
        "tag": TAG,
        "coarse": COARSE,
        "windows": _WIN,
        "note": note
        + ("; 细周期缺失→保守近似" if COARSE else ""),
        "parity": (
            "F_sl10 8slot TP3/SL10 hold18 melt17 no_cross_day displace ON "
            "consecSL3→12h flat SLcool1h block_last480 compound eq*0.95/8 "
            "full-universe open24 min_abs5%"
        ),
        "eq0": EQ0,
        "seed": SEED if RUN_R12 else None,
        "last1y_range": rng1,
        "r12_starts": [
            datetime.fromtimestamp(t / 1000, BJ).strftime("%Y-%m-%d") for t in starts
        ],
        "by_label": by_label,
        "rows": rows,
    }
    FLOW.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== {TAG} ===",
        f"parity: {payload['parity']}",
        f"note: {payload['note']}",
        f"windows: {_WIN}  last1y: {rng1}"
        + (f"  r12_seed={SEED}" if RUN_R12 else "  (no r12)"),
        "",
    ]
    order = [v[0] for v in variants]
    if RUN_R12:
        lines.append(
            f"{'label':<16} {'r12+':>5} {'med_eq':>12} {'med_dd':>7} "
            f"{'vs_eq':>12} {'posΔ':>5} {'1y_eq':>12} {'1y_dd':>7} "
            f"{'skTP':>6} {'skB':>6} {'skBu':>6} {'surv':>5}"
        )
        for label in order:
            b = by_label[label]
            R = b["random12"] or _summ_r12([])
            L = b.get("last1y") or {}
            vs = b["vs_baseline"]
            lines.append(
                f"{label:<16} {R['pos']:>2}/{R['n']:<2} {R['med_eq']:12.1f} {R['med_dd']:6.1f}% "
                f"{vs['r12_med_eq_delta']:+12.1f} {vs['r12_pos_delta']:+5d} "
                f"{float(L.get('equity_end') or 0):12.1f} {float(L.get('dd') or 0):6.1f}% "
                f"{R['med_skip_tp']:6.0f} {R['med_skip_bounce']:6.0f} {R['med_skip_burst']:6.0f} "
                f"{'Y' if b['coarse_survivor'] else 'N':>5}"
            )
        surv = [
            lab
            for lab in order
            if by_label[lab].get("coarse_survivor") and lab != "baseline"
        ]
        lines.append("")
        lines.append(
            "coarse_survivors (excl baseline): " + (", ".join(surv) if surv else "(none)")
        )
        lines.append(
            "live gate: intrabar r12 pos>=baseline AND med_eq>=baseline AND last1y not blown"
        )
    else:
        lines.append(
            f"{'label':<16} {'1y_eq':>12} {'1y_pnl':>12} {'1y_dd':>7} "
            f"{'vs_eq':>12} {'ent':>7} {'tp':>7} {'sl':>6} {'skTP':>6}"
        )
        for label in order:
            b = by_label[label]
            L = b.get("last1y") or {}
            vs = b["vs_baseline"]
            lines.append(
                f"{label:<16} {float(L.get('equity_end') or 0):12.1f} "
                f"{float(L.get('pnl') or 0):+12.1f} {float(L.get('dd') or 0):6.1f}% "
                f"{float(vs.get('last1y_eq_delta') or 0):+12.1f} "
                f"{int(L.get('n_enter') or 0):7d} {int(L.get('n_tp') or 0):7d} "
                f"{int(L.get('n_sl') or 0):6d} {int(L.get('n_skip_tp_reentry') or 0):6d}"
            )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"\nwrote {OUT}", flush=True)
    print(f"wrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
