#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y skip-major-up sweep — concurrent, memory-capped.

Live pack: 8slot / hold18 / SLcool1h / denyOFF + day-end topup500.
Windows spawn: each worker loads panel once; default workers=4.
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

os.environ.setdefault("BT_INTRA_MAX_MEM", "2000")
os.environ.setdefault("BT_INTRA_MAX_FILES", "20")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_skip_major_up_last1y_topup500.json"
TXT = ROOT / "runs" / "bt_flows" / "live_skip_major_up_last1y_topup500.txt"
CKPT = ROOT / "runs" / "bt_flows" / "live_skip_major_up_last1y_topup500.ckpt.json"
TOPUP = 500.0

THRS = (0.0, 0.005, 0.01, 0.015, 0.02, 0.03, 0.05)
MODES = ("both",)

_WORKER: dict = {}


def _trim(maps: dict, lo: int, hi: int) -> dict:
    out = {}
    for inst, m in maps.items():
        nm = {t: r for t, r in m.items() if lo <= int(t) <= hi}
        if nm:
            out[inst] = nm
    return out


def _key(mode: str, thr: float) -> str:
    return f"{mode}|{thr:.4f}"


def _init(keep_ms: int, last_ms: int) -> None:
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = _trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    intrabar = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    intrabar.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = intrabar


def _job(args: tuple) -> dict:
    mode, thr, t0, t1 = args
    ib = _WORKER["intrabar"]
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    r = a6.simulate_6slot(
        _WORKER["maps"],
        _WORKER["stamps"],
        set(),
        cool=False,
        t0=t0,
        t1=t1,
        tp=0.03,
        sl=0.10,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        intrabar=ib,
        topup_floor=TOPUP,
        skip_major_up=float(thr),
        skip_major_mode=str(mode),
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "mode": mode,
        "thr": float(thr),
        "thr_pct": round(float(thr) * 100, 2),
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_skip_major": r.get("n_skip_major"),
        "win_exit_pct": r.get("win_exit_pct"),
        "topup_sum": r.get("topup_sum"),
        "range": r.get("range"),
    }


def _load_ckpt() -> dict:
    if not CKPT.exists():
        return {}
    try:
        return dict(json.loads(CKPT.read_text(encoding="utf-8")).get("rows") or {})
    except Exception:
        return {}


def _save_ckpt(done: dict) -> None:
    CKPT.parent.mkdir(parents=True, exist_ok=True)
    CKPT.write_text(
        json.dumps({"rows": done}, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _write_report(rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda x: (x["mode"], x["thr"]))
    base = next(r for r in rows if r["thr"] == 0.0)
    base_pnl = float(base["pnl"] or 0)
    best = max(rows, key=lambda x: float(x["pnl"] or -1e18))
    report = {
        "parity": (
            "last1y 8slot hold18 SLcool1h denyOFF topup500; "
            "skip major open24>thr; workers concurrent + intrabar LRU"
        ),
        "baseline_pnl": base_pnl,
        "best": best,
        "rows": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "=== skip major-up filter last1y topup500 (8slot/hold18) ===",
        f"baseline pnl={base_pnl:+.1f} end={base.get('equity_end')}",
        f"best: mode={best['mode']} thr={best['thr_pct']}% "
        f"pnl={best['pnl']:+.1f} (Δ {float(best['pnl']) - base_pnl:+.1f})",
        "",
        f"{'mode':6} {'thr%':>6} {'pnl':>12} {'Δ':>10} {'dd':>6} "
        f"{'ent':>6} {'skipH':>6} {'sl':>5} {'tp':>5}",
    ]
    for r in rows:
        dlt = float(r["pnl"] or 0) - base_pnl
        lines.append(
            f"{r['mode']:6} {r['thr_pct']:6.1f} {float(r['pnl']):+12.1f} "
            f"{dlt:+10.1f} {float(r['dd'] or 0):6.1f} "
            f"{int(r['n_enter'] or 0):6d} {int(r['n_skip_major'] or 0):6d} "
            f"{int(r['n_sl'] or 0):5d} {int(r['n_tp'] or 0):5d}"
        )
    lines.append("")
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)


def main() -> int:
    fresh = "--fresh" in sys.argv
    done = {} if fresh else _load_ckpt()
    if fresh and CKPT.exists():
        CKPT.unlink()

    # stamp range from a light pass in parent (no full maps kept)
    print("probe stamps…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = int(last - 365 * bt.DAY_MS)
    t1 = int(last) + bt.HOUR_MS
    del maps, stamps_all
    gc.collect()

    jobs = []
    for m in MODES:
        for thr in THRS:
            if _key(m, float(thr)) in done:
                continue
            jobs.append((m, float(thr), t0, t1))

    cpu = os.cpu_count() or 8
    workers = int(os.environ.get("BT_WORKERS") or 4)
    workers = max(1, min(workers, 4, cpu - 2, max(1, len(jobs))))
    print(
        f"jobs={len(jobs)} done={len(done)} workers={workers} "
        f"(default/cap=4; BT_WORKERS override)",
        flush=True,
    )
    if not jobs:
        _write_report(list(done.values()))
        return 0

    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(t0, int(last)),
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            j = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                print(f"FAIL {j[0]} thr={j[1]}: {e}", flush=True)
                raise
            done[_key(row["mode"], row["thr"])] = row
            _save_ckpt(done)
            print(
                f"  {row['mode']:6} thr={row['thr_pct']:4.1f}% "
                f"pnl={row['pnl']:+.0f} dd={row['dd']} "
                f"ent={row['n_enter']} skip_major={row['n_skip_major']}",
                flush=True,
            )

    _write_report(list(done.values()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
