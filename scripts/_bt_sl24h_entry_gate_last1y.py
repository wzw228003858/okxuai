#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y: before entry, if rolling-24h SL count >= 4 → skip (no timed cool).

Live pack: 8slot hold18 no_window min_abs=0.10, compound eq*0.95/8, eq0=3000.
"""
from __future__ import annotations

import gc
import json
import os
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
CAP = int(os.environ.get("BT_BURST_SL_CAP") or 4)
JOBS = (
    (0, "baseline"),
    (CAP, "gate24h"),
)
OUT = ROOT / "runs" / "bt_flows" / f"live_sl24h_gate_last1y_eq{int(round(EQ0))}.json"
TXT = ROOT / "runs" / "bt_flows" / f"live_sl24h_gate_last1y_eq{int(round(EQ0))}.txt"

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


def _job(args: tuple) -> dict:
    cap, label = args
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    bt.GATES["min_abs_ret"] = 0.10
    daily = (
        ROOT
        / "runs"
        / "bt_flows"
        / f"live_sl24h_{label}_eq{int(round(EQ0))}_daily.csv"
    )
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        burst_sl_cap=int(cap),
        burst_sl_cool_h=0.0,  # gate only: no timed cool
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "sl_24h_cap": int(cap),
        "mode": "entry_gate_rolling_24h" if cap else "off",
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
        "n_skip_burst": r.get("n_skip_burst"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def main() -> int:
    print(
        f"rule: before entry, if SL count in rolling 24h >= {CAP} -> skip "
        f"(no timed cool); eq0={EQ0}",
        flush=True,
    )
    print("probe stamps…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = stamps_all[-1]
    t0 = int(last - 365 * bt.DAY_MS)
    rng = (
        f"{datetime.fromtimestamp(t0 / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    del maps, stamps_all
    gc.collect()

    workers = max(1, min(int(os.environ.get("BT_WORKERS") or 2), len(JOBS)))
    print(
        f"jobs={len(JOBS)} workers={workers} range={rng} "
        f"min_abs=10% pack=8slot/hold18",
        flush=True,
    )

    rows = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, int(last))
    ) as ex:
        futs = {ex.submit(_job, j): j for j in JOBS}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            print(
                f"DONE {row['label']}: pnl={row['pnl']:+.1f} end={row['equity_end']} "
                f"dd={row['dd']} ent={row['n_enter']} skip={row['n_skip_burst']}",
                flush=True,
            )

    rows.sort(key=lambda x: 0 if x["label"] == "baseline" else 1)
    base = rows[0]
    gate = rows[1] if len(rows) > 1 else rows[0]
    delta = {
        "pnl": round(float(gate["pnl"] or 0) - float(base["pnl"] or 0), 2),
        "dd_pp": round(float(gate["dd"] or 0) - float(base["dd"] or 0), 2),
        "n_enter": int(gate["n_enter"] or 0) - int(base["n_enter"] or 0),
    }
    report = {
        "rule": f"entry blocked while rolling-24h SL count >= {CAP}",
        "equity0": EQ0,
        "min_abs_ret": 0.10,
        "range": rng,
        "variants": rows,
        "delta_gate_minus_baseline": delta,
        "verdict": (
            "gate 提升纸面收益"
            if delta["pnl"] > 0
            else "gate 降低纸面收益（或持平）"
        ),
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "=== last1y SL-24h entry gate (min_abs>=10%, eq3000) ===",
        f"rule: open only if rolling-24h SL < {CAP}",
        f"range={rng}",
        f"{'label':>10} {'pnl':>12} {'end':>12} {'dd':>7} {'ent':>6} "
        f"{'sl':>5} {'skip':>8}",
    ]
    for r in rows:
        lines.append(
            f"{r['label']:>10} {float(r['pnl'] or 0):+12.1f} "
            f"{float(r['equity_end'] or 0):12.1f} {float(r['dd'] or 0):7.1f} "
            f"{int(r['n_enter'] or 0):6d} {int(r['n_sl'] or 0):5d} "
            f"{int(r.get('n_skip_burst') or 0):8d}"
        )
    lines += [
        f"delta pnl={delta['pnl']:+.1f} dd_pp={delta['dd_pp']:+.1f} "
        f"ent={delta['n_enter']:+d}",
        f"VERDICT: {report['verdict']}",
        f"wrote {OUT}",
    ]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        print("\n".join(lines), flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8", errors="replace"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
