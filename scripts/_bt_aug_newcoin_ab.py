#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Aug 2026 F_sl10 A/B: full universe vs exclude newly listed swaps."""
from __future__ import annotations

import gc
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
UNI = ROOT / "runs" / "universe_all_usdt_swap.json"
EQ0 = 500.0
BLOCK_FIRST = 180
MAX_SLOTS = 8
DAY0 = "2026-08-01"
DAY1 = "2026-08-31"


def bounds() -> tuple[int, int]:
    d0 = datetime.strptime(DAY0, "%Y-%m-%d").replace(tzinfo=BJ)
    d1 = datetime.strptime(DAY1, "%Y-%m-%d").replace(tzinfo=BJ) + timedelta(days=1)
    return int(d0.timestamp() * 1000), int(d1.timestamp() * 1000)


def list_times() -> dict[str, int]:
    raw = json.loads(UNI.read_text(encoding="utf-8"))
    return {it["instId"]: int(it.get("listTime") or 0) for it in raw.get("instruments") or []}


def run_one(tag: str, panel: dict) -> dict:
    t_lo, t_hi = bounds()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t_lo - 2 * bt.DAY_MS, t_hi)
    stamps = [t for t in ob._all_hour_stamps(maps) if t_lo <= t < t_hi]
    print(f"[{tag}] n_inst={len(maps)} hours={len(stamps)}", flush=True)
    ib = IntraBarResolver(offline=False, keep_from_ms=t_lo - bt.DAY_MS, http_workers=1)
    ib.drop_cache_daily = False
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
        entry_block_first_sec=BLOCK_FIRST,
        entry_block_last_sec=480,
        daily_path=FLOW / f"F_sl10_202608_eq500_first3m_{tag}_daily.csv",
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=True,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        board_rank_h=24,
        board_refresh="hour",
        fullbook_loss_frac=0.0,
        stop_at_min_eq=True,
        eod_flat=False,
    )
    try:
        ib.drop_cache()
    except Exception:
        pass
    by_inst: dict[str, float] = {}
    for t in r.get("trades") or []:
        by_inst[t["inst"]] = by_inst.get(t["inst"], 0.0) + float(t.get("pnl") or 0)
    for L in r.get("open_legs_end") or []:
        by_inst[L["inst"]] = by_inst.get(L["inst"], 0.0) + float(L.get("u_pnl") or 0)
    out = {
        "tag": tag,
        "n_inst": len(maps),
        "n_hours": len(stamps),
        "eq0": EQ0,
        "eq_end_mtm": round(float(r.get("equity_end_mtm") or r.get("equity") or 0), 2),
        "eq_end_realized": round(float(r.get("equity_end_realized") or r.get("equity") or 0), 2),
        "pnl_mtm": round(float(r.get("equity_end_mtm") or 0) - EQ0, 2),
        "ret_pct": round((float(r.get("equity_end_mtm") or 0) / EQ0 - 1) * 100, 2),
        "dd_pct": round(float(r.get("dd") or 0), 2),
        "n_enter": int(r.get("n_enter") or 0),
        "n_tp": int(r.get("n_tp") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_maxhold": int(r.get("n_maxhold") or 0),
        "n_day_melt": int(r.get("n_day_melt") or 0),
        "open_end": int(r.get("n_open_end") or len(r.get("open_legs_end") or [])),
        "top": sorted(by_inst.items(), key=lambda x: -x[1])[:8],
        "worst": sorted(by_inst.items(), key=lambda x: x[1])[:5],
    }
    path = FLOW / f"F_sl10_202608_eq500_first3m_{tag}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[{tag}] mtm={out['eq_end_mtm']} pnl={out['pnl_mtm']} "
        f"ret%={out['ret_pct']} dd%={out['dd_pct']} "
        f"ent={out['n_enter']} tp={out['n_tp']} sl={out['n_sl']} melt={out['n_day_melt']}",
        flush=True,
    )
    return out


def main() -> int:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    FLOW.mkdir(parents=True, exist_ok=True)

    lt = list_times()
    cut_aug = int(datetime(2026, 8, 1, tzinfo=BJ).timestamp() * 1000)
    cut_jun = int(datetime(2026, 6, 1, tzinfo=BJ).timestamp() * 1000)

    print("load panel...", flush=True)
    full = bt.load_panel_wide()
    print(f"full panel n={len(full)}", flush=True)

    # Reuse full-run numbers from prior artifact if present (avoid 2× long run)
    prior = FLOW / "F_sl10_20260801_20260831_eq500_first3m.json"
    results: list[dict] = []
    if prior.exists():
        d = json.loads(prior.read_text(encoding="utf-8"))
        results.append(
            {
                "tag": "full_with_new",
                "n_inst": len(full),
                "n_hours": int(d.get("n_hours") or 744),
                "eq0": EQ0,
                "eq_end_mtm": float(d.get("equity_end_mtm") or d.get("equity_end") or 0),
                "eq_end_realized": float(d.get("equity_end_realized") or 0),
                "pnl_mtm": float(d.get("pnl") or 0),
                "ret_pct": float(d.get("ret_pct") or 0),
                "dd_pct": float(d.get("dd") or 0),
                "n_enter": int(d.get("n_enter") or 0),
                "n_tp": int(d.get("n_tp") or 0),
                "n_sl": int(d.get("n_sl") or 0),
                "n_maxhold": int(d.get("n_maxhold") or 0),
                "n_day_melt": int(d.get("n_day_melt") or 0),
                "open_end": int(d.get("n_open_end") or 0),
                "note": "from prior full-month run",
            }
        )
        print(
            f"[full_with_new] reused prior mtm={results[-1]['eq_end_mtm']} "
            f"pnl={results[-1]['pnl_mtm']}",
            flush=True,
        )
    else:
        results.append(run_one("full_with_new", dict(full)))

    no_aug = {k: v for k, v in full.items() if lt.get(k, 0) < cut_aug}
    drop_aug = sorted(set(full) - set(no_aug))
    print(f"exclude listTime>=2026-08-01 drop={len(drop_aug)} keep={len(no_aug)}", flush=True)
    print(f"  dropped={drop_aug}", flush=True)
    results.append(run_one("no_aug_listed", no_aug))

    no_jun = {k: v for k, v in full.items() if lt.get(k, 0) < cut_jun}
    drop_jun = sorted(set(full) - set(no_jun))
    print(
        f"exclude listTime>=2026-06-01 drop={len(drop_jun)} keep={len(no_jun)}",
        flush=True,
    )
    results.append(run_one("no_jun_plus_listed", no_jun))

    summary = {
        "parity": (
            "F_sl10 compound eq*0.95/8; first3m; intrabar; displace; "
            "full local 1H vs exclude new listings by listTime"
        ),
        "window": f"{DAY0}..{DAY1}",
        "eq0": EQ0,
        "variants": results,
        "dropped_aug_listed": drop_aug,
        "dropped_jun_plus_n": len(drop_jun),
    }
    outp = FLOW / "F_sl10_202608_eq500_first3m_newcoin_ab.json"
    outp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== A/B summary ===", flush=True)
    for r in results:
        print(
            f"{r['tag']:22} mtm={r['eq_end_mtm']:.1f} pnl={r['pnl_mtm']:.1f} "
            f"ret%={r['ret_pct']:.1f} dd%={r['dd_pct']:.1f} "
            f"ent={r['n_enter']} tp={r['n_tp']} sl={r['n_sl']} melt={r.get('n_day_melt')}",
            flush=True,
        )
    print(f"wrote {outp}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
