#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y + random12: 6-slot vs 8-slot under current live pack.

Pack: anytime, TP3/SL10, hold18, no window, min_abs>=10%, deny/cool OFF,
SL inst cool 1h, compound eq*0.95/n_slots, full 1H universe + intrabar.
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")
os.environ.setdefault("BT_INTRA_MAX_FILES", "20")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 3000)
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS
SLOTS = (6, 8)
OUT = ROOT / "runs" / "bt_flows" / f"live_slots_6_vs_8_last1y_eq{int(round(EQ0))}.json"
TXT = ROOT / "runs" / "bt_flows" / f"live_slots_6_vs_8_last1y_eq{int(round(EQ0))}.txt"

_WORKER: dict = {}


def _trim(maps: dict, lo: int, hi: int) -> dict:
    out = {}
    for inst, m in maps.items():
        nm = {t: r for t, r in m.items() if lo <= int(t) <= hi}
        if nm:
            out[inst] = nm
    return out


def _init(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = _trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib
    _WORKER["t0"] = keep_ms
    _WORKER["t1"] = last_ms


def _run(max_slots: int, t0: int, t1: int, *, daily: Path | None = None) -> dict:
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    bt.GATES["min_abs_ret"] = 0.10
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        eq0=EQ0,
        t0=int(t0),
        t1=int(t1) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=int(max_slots),
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return r


def _job(job: dict) -> dict:
    kind = str(job["kind"])
    slots = int(job["slots"])
    if kind == "last1y":
        daily = (
            ROOT
            / "runs"
            / "bt_flows"
            / f"live_{slots}slot_hold18_last1y_eq{int(round(EQ0))}_minabs10_daily.csv"
        )
        r = _run(slots, _WORKER["t0"], _WORKER["t1"], daily=daily)
        return {
            "kind": kind,
            "slots": slots,
            "pnl": r.get("pnl"),
            "equity_end": r.get("equity_end"),
            "ret_pct": r.get("ret_pct"),
            "dd": r.get("dd"),
            "min_eq": r.get("min_eq"),
            "n_enter": r.get("n_enter"),
            "n_tp": r.get("n_tp"),
            "n_sl": r.get("n_sl"),
            "n_maxhold": r.get("n_maxhold"),
            "win_exit_pct": r.get("win_exit_pct"),
            "blew": r.get("blew"),
            "range": r.get("range"),
            "daily": str(daily),
        }
    t0 = int(job["t0"])
    r = _run(slots, t0, t0 + YEAR)
    return {
        "kind": kind,
        "slots": slots,
        "t0": t0,
        "range": r.get("range"),
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "blew": r.get("blew"),
    }


def _summ(samples: list[dict]) -> dict:
    pnls = [float(s["pnl"]) for s in samples]
    dds = [float(s["dd"]) for s in samples]
    pnls.sort()
    dds.sort()
    n = len(pnls)
    return {
        "n": n,
        "pos": sum(1 for p in pnls if p > 0),
        "blew": sum(1 for s in samples if s.get("blew")),
        "med": round(pnls[n // 2], 1) if n else 0,
        "mean": round(sum(pnls) / n, 1) if n else 0,
        "min": round(pnls[0], 1) if n else 0,
        "max": round(pnls[-1], 1) if n else 0,
        "dd_med": round(dds[n // 2], 1) if n else 0,
        "dd_max": round(dds[-1], 1) if n else 0,
    }


def main() -> int:
    print("probe stamps…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    del maps
    gc.collect()
    last = stamps_all[-1]
    t0 = int(last - YEAR)
    rng = (
        f"{datetime.fromtimestamp(t0 / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    cand = [t for t in stamps_all if t0 <= t <= last - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))

    jobs: list[dict] = []
    for slots in SLOTS:
        jobs.append({"kind": "last1y", "slots": slots})
    for slots in SLOTS:
        for t in starts:
            jobs.append({"kind": "r12", "slots": slots, "t0": int(t)})

    cpu = os.cpu_count() or 8
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or min(6, cpu - 2)), len(jobs)))
    print(
        f"jobs={len(jobs)} workers={workers} range={rng} eq0={EQ0} slots={list(SLOTS)}",
        flush=True,
    )
    print(
        "parity: full 1H universe; min_abs>=10%; TP3/SL10/hold18/no_window; "
        "SL cool 1h; deny/cool OFF; compound eq*0.95/n; intrabar",
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, last),
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            j = futs[fut]
            r = fut.result()
            rows.append(r)
            if r["kind"] == "last1y":
                print(
                    f"DONE last1y {r['slots']}slot: pnl={r['pnl']:+.1f} "
                    f"end={r['equity_end']:.1f} dd={r['dd']:.1f} ent={r['n_enter']}",
                    flush=True,
                )

    by_slots: dict[int, dict] = {}
    for slots in SLOTS:
        last1y = next(x for x in rows if x["kind"] == "last1y" and x["slots"] == slots)
        r12 = [x for x in rows if x["kind"] == "r12" and x["slots"] == slots]
        r12.sort(key=lambda x: int(x["t0"]))
        by_slots[slots] = {"last1y": last1y, "random12": _summ(r12), "r12_samples": r12}

    best_last = max(SLOTS, key=lambda s: float(by_slots[s]["last1y"]["pnl"] or 0))
    best_r12 = max(
        SLOTS,
        key=lambda s: (
            by_slots[s]["random12"]["pos"],
            by_slots[s]["random12"]["med"],
        ),
    )

    report = {
        "eq0": EQ0,
        "range": rng,
        "seed_r12": SEED,
        "pack": {
            "min_abs_ret": 0.10,
            "tp": 0.03,
            "sl": 0.10,
            "max_hold_h": 18,
            "sl_cool_h": 1.0,
            "entry_window_sec": 0,
            "deny_cool": "OFF",
            "sizing": "eq*0.95/n_slots compound",
        },
        "variants": {str(k): v for k, v in by_slots.items()},
        "best_last1y_slots": best_last,
        "best_random12_slots": best_r12,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== 6-slot vs 8-slot (min_abs>=10%, eq{int(round(EQ0))} compound) ===",
        f"range={rng}",
        "",
        f"{'slots':>6} {'last1y_pnl':>14} {'dd':>7} {'ent':>6} | "
        f"{'r12_pos':>7} {'r12_med':>12} {'r12_ddmed':>9}",
    ]
    for slots in SLOTS:
        v = by_slots[slots]
        y = v["last1y"]
        s = v["random12"]
        lines.append(
            f"{slots:>6} {float(y['pnl']):+14.1f} {float(y['dd']):7.1f} "
            f"{int(y['n_enter']):6d} | {s['pos']}/{s['n']:>2} "
            f"{s['med']:+12.1f} {s['dd_med']:9.1f}"
        )
    lines.append("")
    lines.append(
        f"BEST last1y: {best_last}slot | BEST random12 (pos,med): {best_r12}slot"
    )
    text = "\n".join(lines)
    TXT.write_text(text + "\n", encoding="utf-8")
    print("\n" + text, flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
