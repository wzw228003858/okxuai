# -*- coding: utf-8 -*-
"""A h24 base stack: keep_trades + pick_log for jun26/jul26.

Hour bucket PnL, dominate flips, thin_unreliable rate, exit buckets.
Does not change recommend/ledger.
"""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_A_bj01_h24_hour_jun_jul26.json"
TAG = "A_bj01_h24_diag"
MONTHS = ["jun26", "jul26"]
MAX_WORKERS = max(1, min(2, (os.cpu_count() or 4) - 2))


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov.update(
        {
            "bj01_entry_hours": tuple(range(24)),
            "bj01_wave_n": 8,
            "bj01_new_per_wave": 0,
            "max_slots": 8,
            "fixed_slot_frac": 0.9,
            "trail_1m_close": True,
            "min_abs_ret": 0.02,
            "major_up_policy": "",
            "major_up_thr_no_entry": False,
            "keep_trades": True,
            "stop_at_min_eq": False,
            "bj01_log_picks": True,
        }
    )
    return ov


def _entry_hour(t: dict) -> int | None:
    ts = t.get("entry_ts") or t.get("opened_ts")
    if ts is None:
        return None
    try:
        return int(
            datetime.fromtimestamp(int(ts) / 1000.0, tz=ovn.bt.BJ).strftime("%H")
        )
    except Exception:
        return None


def _analyze_month(lab: str, trades: list[dict], pick_log: list[dict], eq: float) -> dict:
    by_h: dict[int, dict] = defaultdict(
        lambda: {
            "n": 0,
            "pnl": 0.0,
            "n_sl": 0,
            "n_trail": 0,
            "n_div": 0,
            "n_shallow": 0,
            "n_carry": 0,
            "n_other": 0,
            "lose_pnl": 0.0,
            "win_pnl": 0.0,
        }
    )
    by_reason: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for t in trades:
        h = _entry_hour(t)
        if h is None:
            continue
        pnl = float(t.get("pnl") or 0)
        r = str(t.get("reason") or "?")
        row = by_h[h]
        row["n"] += 1
        row["pnl"] += pnl
        if pnl < 0:
            row["lose_pnl"] += pnl
        elif pnl > 0:
            row["win_pnl"] += pnl
        by_reason[r]["n"] += 1
        by_reason[r]["pnl"] += pnl
        if r == "sl":
            row["n_sl"] += 1
        elif r == "trail" or r.startswith("trail"):
            row["n_trail"] += 1
        elif r == "div_exit":
            row["n_div"] += 1
        elif r == "shallow_mae":
            row["n_shallow"] += 1
        elif "carry" in r:
            row["n_carry"] += 1
        else:
            row["n_other"] += 1

    flips = 0
    flip_days = 0
    thin_waves = 0
    thin_unreliable = 0
    by_day_side: dict[str, list[str]] = defaultdict(list)
    for row in pick_log or []:
        d = str(row.get("day") or "")
        dom = str(row.get("dominate") or "") or "mix"
        by_day_side[d].append(dom)
        bugs = list(row.get("bugs") or [])
        thin_waves += 1
        if any("thin_cut_unreliable" in str(b) for b in bugs):
            thin_unreliable += 1
    for d, sides in by_day_side.items():
        day_flips = 0
        prev = None
        for s in sides:
            if s not in ("long", "short"):
                continue
            if prev in ("long", "short") and s != prev:
                day_flips += 1
            prev = s
        if day_flips:
            flip_days += 1
            flips += day_flips

    hour_table = {
        str(h): {
            "n": v["n"],
            "pnl": round(v["pnl"], 1),
            "lose_pnl": round(v["lose_pnl"], 1),
            "win_pnl": round(v["win_pnl"], 1),
            "n_sl": v["n_sl"],
            "n_trail": v["n_trail"],
            "n_div": v["n_div"],
            "n_shallow": v["n_shallow"],
            "n_carry": v["n_carry"],
        }
        for h, v in sorted(by_h.items())
    }
    worst_hours = sorted(
        ((h, v["pnl"]) for h, v in by_h.items()), key=lambda x: x[1]
    )[:5]
    best_hours = sorted(
        ((h, v["pnl"]) for h, v in by_h.items()), key=lambda x: -x[1]
    )[:5]
    return {
        "eq": round(eq, 1),
        "n_trades": len(trades),
        "n_waves": thin_waves,
        "thin_unreliable_waves": thin_unreliable,
        "thin_unreliable_rate": round(thin_unreliable / thin_waves, 3) if thin_waves else 0.0,
        "dominate_flips": flips,
        "days_with_flip": flip_days,
        "by_reason": {
            k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
            for k, v in sorted(by_reason.items(), key=lambda x: x[1]["pnl"])
        },
        "by_entry_hour": hour_table,
        "worst_entry_hours": [{"h": h, "pnl": round(p, 1)} for h, p in worst_hours],
        "best_entry_hours": [{"h": h, "pnl": round(p, 1)} for h, p in best_hours],
    }


def main() -> None:
    ov = _ov()
    jobs = [(TAG, "A", lab, ov, "1m") for lab in MONTHS]
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={MAX_WORKERS} keep_trades=1 bj01_log_picks=1", flush=True)
    by: dict[str, dict] = {}
    with ProcessPoolExecutor(
        max_workers=MAX_WORKERS,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            _tag, _b, lab, _ovk, _p = futs[fut]
            try:
                r = fut.result()
                if r.get("error"):
                    raise RuntimeError(r["error"])
                tp = FLOW / f"F_trades_{TAG}_{lab}.json"
                trades = json.loads(tp.read_text(encoding="utf-8")) if tp.exists() else []
                # pick_log is in result; also dump for resume
                plog = list(r.get("bj01_pick_log") or [])
                (FLOW / f"F_picklog_{TAG}_{lab}.json").write_text(
                    json.dumps(plog, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                row = _analyze_month(
                    lab, trades, plog, float(r.get("equity_end") or 0)
                )
                by[lab] = row
                print(
                    f"  {lab} eq={row['eq']} n={row['n_trades']} "
                    f"flips={row['dominate_flips']} "
                    f"thin_unrel={row['thin_unreliable_rate']} "
                    f"worst={row['worst_entry_hours'][:3]}",
                    flush=True,
                )
            except Exception as e:
                by[lab] = {"error": str(e)}
                print(f"  FAIL {lab}: {e}", flush=True)

    OUT.write_text(
        json.dumps(
            {
                "note": "A h24 sm08L hour diagnosis jun/jul26",
                "tag": TAG,
                "months": MONTHS,
                "by": by,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
