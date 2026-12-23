#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y skip-major-up sweep — concurrent, memory-capped.

Live pack: 8slot/hold18/SLcool1h denyOFF compound eq*0.95/8.
Workers default 2 (BT_WORKERS); each worker loads panel once.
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

OUT = ROOT / "runs" / "bt_flows" / "live_skip_major_up_last1y_compound.json"
TXT = ROOT / "runs" / "bt_flows" / "live_skip_major_up_last1y_compound.txt"
CKPT = ROOT / "runs" / "bt_flows" / "live_skip_major_up_last1y_compound.ckpt.json"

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
    import retest_F_live_now as bt
    import retest_live_onboard_offboard as ob
    from bt_intrabar import IntraBarResolver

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
    _WORKER["bt"] = bt


def _job(args: tuple) -> dict:
    mode, thr, t0, t1 = args
    import retest_live_6slot_anytime as a6

    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    intrabar = _WORKER["intrabar"]
    try:
        intrabar.drop_cache()
    except Exception:
        pass
    gc.collect()
    r = a6.simulate_6slot(
        maps,
        stamps,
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
        intrabar=intrabar,
        topup_floor=0.0,
        skip_major_up=float(thr),
        skip_major_mode=str(mode),
        keep_trades=False,
    )
    try:
        intrabar.drop_cache()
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
        "blew": r.get("blew"),
        "blew_day": r.get("blew_day"),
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
    CKPT.write_text(json.dumps({"rows": done}, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_report(rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda x: (x["mode"], x["thr"]))
    base = next(r for r in rows if r["thr"] == 0.0)
    base_pnl = float(base["pnl"] or 0)
    best = max(rows, key=lambda x: float(x["pnl"] or -1e18))
    report = {
        "parity": (
            "last1y 8slot hold18 SLcool1h denyOFF COMPOUND eq*0.95/8; "
            "skip when BTC&ETH open24>thr; workers concurrent + intrabar LRU"
        ),
        "baseline_pnl": base_pnl,
        "best": best,
        "rows": rows,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "=== skip major-up last1y COMPOUND (8slot/hold18) ===",
        f"baseline pnl={base_pnl:+.1f} end={base.get('equity_end')} blew={base.get('blew')}",
        f"best: mode={best['mode']} thr={best['thr_pct']}% "
        f"pnl={best['pnl']:+.1f} (Δ {float(best['pnl']) - base_pnl:+.1f})",
        "",
        f"{'mode':6} {'thr%':>6} {'pnl':>12} {'Δ':>10} {'dd':>6} "
        f"{'ent':>6} {'skipH':>6} {'blew':>5}",
    ]
    for r in rows:
        dlt = float(r["pnl"] or 0) - base_pnl
        lines.append(
            f"{r['mode']:6} {r['thr_pct']:6.1f} {float(r['pnl']):+12.1f} "
            f"{dlt:+10.1f} {float(r['dd'] or 0):6.1f} "
            f"{int(r['n_enter'] or 0):6d} {int(r['n_skip_major'] or 0):6d} "
            f"{str(bool(r.get('blew'))):>5}"
        )
    lines.append("")
    lines.append(f"wrote {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)


def main() -> int:
    import retest_F_live_now as bt
    import retest_live_onboard_offboard as ob

    fresh = "--fresh" in sys.argv
    if fresh and CKPT.exists():
        CKPT.unlink()
        print("cleared checkpoint", flush=True)

    done = _load_ckpt()
    # stamps bounds from a light load in parent
    print("probe stamps…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = last - 365 * bt.DAY_MS
    del maps
    gc.collect()

    jobs = []
    for m in MODES:
        for thr in THRS:
            if thr == 0.0 and m != "both":
                continue
            jobs.append((m, float(thr), int(t0), int(last) + bt.HOUR_MS))
    pending = [j for j in jobs if _key(j[0], j[1]) not in done]

    cpu = os.cpu_count() or 8
    workers = int(os.environ.get("BT_WORKERS") or 2)
    workers = max(1, min(workers, 2, cpu - 2, max(1, len(pending))))
    print(
        f"jobs_total={len(jobs)} done={len(done)} pending={len(pending)} "
        f"workers={workers} (cap 2 for RAM)",
        flush=True,
    )
    if not pending:
        _write_report(list(done.values()))
        return 0

    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(int(t0), int(last)),
    ) as ex:
        futs = {ex.submit(_job, j): j for j in pending}
        for fut in as_completed(futs):
            j = futs[fut]
            row = fut.result()
            done[_key(row["mode"], row["thr"])] = row
            _save_ckpt(done)
            print(
                f"  done {row['mode']} thr={row['thr_pct']}% "
                f"pnl={row['pnl']:+.0f} ent={row['n_enter']} "
                f"skip={row['n_skip_major']} blew={row.get('blew')}",
                flush=True,
            )

    _write_report(list(done.values()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
