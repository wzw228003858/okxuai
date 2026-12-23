#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jun/Jul 2026 F_sl10 A/B: full universe vs exclude newly listed swaps."""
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


def ms(y: int, m: int, d: int) -> int:
    return int(datetime(y, m, d, tzinfo=BJ).timestamp() * 1000)


def list_times() -> dict[str, int]:
    raw = json.loads(UNI.read_text(encoding="utf-8"))
    return {it["instId"]: int(it.get("listTime") or 0) for it in raw.get("instruments") or []}


def run_one(
    tag: str,
    panel: dict,
    *,
    day0: str,
    day1: str,
) -> dict:
    path = FLOW / f"F_sl10_{day0.replace('-','')}_{day1.replace('-','')}_eq500_first3m_{tag}.json"
    if path.exists():
        out = json.loads(path.read_text(encoding="utf-8"))
        print(
            f"[{tag}] reuse mtm={out.get('eq_end_mtm')} pnl={out.get('pnl_mtm')} "
            f"ret%={out.get('ret_pct')}",
            flush=True,
        )
        return out

    t_lo = ms(*map(int, day0.split("-")))
    t_hi = ms(*map(int, day1.split("-"))) + 86_400_000
    maps = bt._maps(panel)
    maps = h18._trim(maps, t_lo - 2 * bt.DAY_MS, t_hi)
    stamps = [t for t in ob._all_hour_stamps(maps) if t_lo <= t < t_hi]
    print(f"[{tag}] n_inst={len(maps)} hours={len(stamps)} {day0}..{day1}", flush=True)
    if len(stamps) < 24:
        raise RuntimeError(f"{tag}: too few stamps {len(stamps)}")
    ib = IntraBarResolver(offline=False, keep_from_ms=t_lo - bt.DAY_MS, http_workers=1)
    ib.drop_cache_daily = False
    daily = FLOW / f"F_sl10_{day0.replace('-','')}_{day1.replace('-','')}_eq500_first3m_{tag}_daily.csv"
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
        daily_path=daily,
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
        "window": f"{day0}..{day1}",
        "n_inst": len(maps),
        "n_hours": len(stamps),
        "eq0": EQ0,
        "eq_end_mtm": round(float(r.get("equity_end_mtm") or 0), 2),
        "eq_end_realized": round(float(r.get("equity_end_realized") or 0), 2),
        "pnl_mtm": round(float(r.get("equity_end_mtm") or 0) - EQ0, 2),
        "ret_pct": round((float(r.get("equity_end_mtm") or 0) / EQ0 - 1) * 100, 2),
        "dd_pct": round(float(r.get("dd") or 0), 2),
        "n_enter": int(r.get("n_enter") or 0),
        "n_tp": int(r.get("n_tp") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_maxhold": int(r.get("n_maxhold") or 0),
        "n_day_melt": int(r.get("n_day_melt") or 0),
        "open_end": int(r.get("n_open_end") or len(r.get("open_legs_end") or [])),
        "top": [[i, round(p, 2)] for i, p in sorted(by_inst.items(), key=lambda x: -x[1])[:8]],
        "worst": [[i, round(p, 2)] for i, p in sorted(by_inst.items(), key=lambda x: x[1])[:5]],
    }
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
    cut_jun = ms(2026, 6, 1)
    cut_jul = ms(2026, 7, 1)

    print("load panel...", flush=True)
    full = bt.load_panel_wide()
    print(f"full panel n={len(full)}", flush=True)

    months = [
        ("2026-06-01", "2026-06-30", cut_jun, "no_jun_listed"),
        ("2026-07-01", "2026-07-31", cut_jul, "no_jul_listed"),
    ]
    all_results: list[dict] = []

    for day0, day1, cut, excl_tag in months:
        label = day0[:7]
        print(f"\n===== {label} =====", flush=True)
        # full
        all_results.append(
            run_one(f"{label}_full", dict(full), day0=day0, day1=day1)
        )
        gc.collect()
        # exclude listed on/after month start
        kept = {k: v for k, v in full.items() if lt.get(k, 0) < cut}
        dropped = sorted(set(full) - set(kept))
        print(f"{excl_tag} drop={len(dropped)} keep={len(kept)}", flush=True)
        if len(dropped) <= 40:
            print(f"  dropped={dropped}", flush=True)
        all_results.append(
            run_one(f"{label}_{excl_tag}", kept, day0=day0, day1=day1)
        )
        gc.collect()
        # July also: exclude Jun+ (same cut as Aug A/B third leg)
        if day0.startswith("2026-07"):
            kept2 = {k: v for k, v in full.items() if lt.get(k, 0) < cut_jun}
            print(
                f"no_jun_plus drop={len(full)-len(kept2)} keep={len(kept2)}",
                flush=True,
            )
            all_results.append(
                run_one(f"{label}_no_jun_plus", kept2, day0=day0, day1=day1)
            )
            gc.collect()

    summary = {
        "parity": (
            "F_sl10 compound eq*0.95/8; first3m; intrabar; displace; "
            "Jun/Jul full vs exclude new listings by listTime"
        ),
        "eq0": EQ0,
        "variants": all_results,
    }
    outp = FLOW / "F_sl10_202606_202607_eq500_first3m_newcoin_ab.json"
    outp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== A/B summary Jun/Jul ===", flush=True)
    for r in all_results:
        print(
            f"{r['tag']:28} mtm={r['eq_end_mtm']:.1f} pnl={r['pnl_mtm']:.1f} "
            f"ret%={r['ret_pct']:.1f} dd%={r['dd_pct']:.1f} "
            f"ent={r['n_enter']} tp={r['n_tp']} sl={r['n_sl']} melt={r['n_day_melt']}",
            flush=True,
        )
    print(f"wrote {outp}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
