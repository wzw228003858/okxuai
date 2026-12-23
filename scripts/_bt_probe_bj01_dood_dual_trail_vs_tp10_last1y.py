# -*- coding: utf-8 -*-
"""最近1年对照：双向(trail) vs 双向+固定TP10%（关trail/confirm）。

连续路径种子500+保险柜0.6；dood 栈。不改台账/实盘。
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

os.environ.pop("BT_SKIP_UNIVERSE_SYNC", None)
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"
os.environ.setdefault("BT_WORKERS", "4")

from okxuai.history import ensure_candles, ensure_missing_usdt_swap_1h  # noqa: E402

BJ = timezone(timedelta(hours=8))
TODAY = datetime.now(BJ).date()
START = (TODAY - timedelta(days=365)).strftime("%Y-%m-%d")
END = (TODAY + timedelta(days=1)).strftime("%Y-%m-%d")
TODAY_S = TODAY.strftime("%Y-%m-%d")
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_dood_dual_trail_vs_tp10_last1y.json"
FRAC = 0.6
TP = 0.10
SL = 0.10
LEVER = 5.0

ARMS = (
    {
        "key": "dual_trail",
        "lab": "last1y_dual_trail",
        "tag": "A_bj01_dood_dual_trail_1y",
        "tp10": False,
    },
    {
        "key": "dual_tp10",
        "lab": "last1y_dual_tp10",
        "tag": "A_bj01_dood_dual_tp10_1y",
        "tp10": True,
    },
)


def _insts() -> list[str]:
    cdir = ROOT / "data" / "candles"
    out: list[str] = []
    for p in cdir.glob("*_USDT_SWAP_1H.json"):
        stem = p.name[: -len("_1H.json")]
        parts = stem.split("_")
        if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
            continue
        base = "_".join(parts[:-2]).replace("_", "-")
        out.append(f"{base}-USDT-SWAP")
    return out


def _tip() -> None:
    print("universe sync...", flush=True)
    sync = ensure_missing_usdt_swap_1h(min_bars=1, once_per_process=False)
    print(
        f"sync exchange={sync.get('exchange_n')} new={sync.get('new_n')} "
        f"fail={sync.get('fail_n')}",
        flush=True,
    )
    insts = _insts()
    print(f"tip 1H n={len(insts)} workers=4", flush=True)
    t0 = time.time()
    ok = fail = 0

    def one(inst: str) -> None:
        ensure_candles(
            inst,
            "1H",
            limit=120,
            tip_limit=100,
            refresh_tip=True,
            min_bars=1,
            seed_months=0,
        )

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(one, i) for i in insts]
        done = 0
        for f in as_completed(futs):
            done += 1
            try:
                f.result()
                ok += 1
            except Exception as e:
                fail += 1
                if fail <= 6:
                    print(f"tip fail {e}", flush=True)
            if done % 100 == 0 or done == len(insts):
                print(
                    f"  tip {done}/{len(insts)} ok={ok} fail={fail} "
                    f"{time.time() - t0:.0f}s",
                    flush=True,
                )
    print(f"tip done {time.time() - t0:.0f}s ok={ok} fail={fail}", flush=True)


def _ov(*, tp10: bool) -> dict:
    import _overnight_ac_opt_loop as ovn
    from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL
    from _bt_probe_bj01_strip_ablation import CORE
    from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec

    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov["bj01_entry_hours"] = (0, 1)
    ov["bj01_clock_shift_h"] = 0
    ov["entry_refill_wait_sec"] = 0.0
    ov["dead_leg_min"] = 0.0
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    ov["eod_flat"] = False
    ov["risk_sleeve_frac"] = FRAC
    ov["risk_sleeve_seed"] = float(ovn.EQ0)
    ov["vh_exit"] = True
    ov["park4_exit"] = True
    ov["fade3_exit"] = True
    ov["act10_exit"] = True
    ov["wif_exit"] = True
    ov["aave_exit"] = True
    ov["aixbt_exit"] = True
    ov["pnut_exit"] = True
    ov["fart_exit"] = True
    ov["bera_exit"] = True
    ov["cap_exit"] = True
    ov["dood_exit"] = True
    ov["ct_shape_min_peak"] = 0.002
    ov["ct_shape_min_hold_min"] = 40.0
    ov["soft_peak_mae_thr"] = 0.0
    ov["entry_dual_opposite"] = True
    if tp10:
        ov["tp"] = TP
        ov["sl"] = SL
        ov["sl_book_margin"] = SL * LEVER
        ov["trail_arm"] = 0.0
        ov["trail_gap"] = 0.0
        ov["day_green_trail_arm"] = 0.0
        ov["day_green_trail_gap"] = 0.0
        ov["trail_confirm_sec"] = 0.0
        ov["trail_confirm_1m"] = 0
        ov["trail_1m_close"] = False
    return ov


def _summarize_daily(path: Path, seed: float) -> list[dict]:
    rows: list[dict] = []
    prev_eq: float | None = None
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            day = str(row.get("日期") or "")
            eq = float(row.get("已实现权益") or 0)
            trade = float(row.get("交易仓权益") or eq)
            vault = float(row.get("保险柜") or 0)
            dd = float(row.get("累计最大回撤%") or 0)
            if prev_eq is None:
                day_pnl = round(eq - seed, 2)
                day_ret = round((eq / seed - 1.0) * 100.0, 2) if seed > 0 else None
            else:
                day_pnl = round(eq - prev_eq, 2)
                day_ret = (
                    round((eq / prev_eq - 1.0) * 100.0, 2) if prev_eq > 0 else None
                )
            rows.append(
                {
                    "date": day,
                    "eq": round(eq, 2),
                    "eq_trade": round(trade, 2),
                    "vault": round(vault, 2),
                    "day_pnl": day_pnl,
                    "day_ret_pct": day_ret,
                    "dd_pct": round(dd, 2),
                }
            )
            prev_eq = eq
    return rows


def _monthly(days: list[dict], seed: float) -> list[dict]:
    by: dict[str, list[dict]] = {}
    for d in days:
        ym = str(d["date"])[:7]
        if len(ym) < 7:
            continue
        by.setdefault(ym, []).append(d)
    out: list[dict] = []
    prev_end = seed
    for ym in sorted(by):
        xs = by[ym]
        end_eq = float(xs[-1]["eq"])
        start_eq = prev_end
        pnl = round(end_eq - start_eq, 2)
        ret = round((end_eq / start_eq - 1.0) * 100.0, 2) if start_eq > 0 else None
        out.append(
            {
                "month": ym,
                "eq_end": end_eq,
                "month_pnl": pnl,
                "month_ret_pct": ret,
                "dd_pct": float(xs[-1]["dd_pct"]),
                "n_days": len(xs),
            }
        )
        prev_end = end_eq
    return out


def _trade_reasons(path: Path) -> dict:
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    tr = raw if isinstance(raw, list) else (raw.get("trades") or raw.get("rows") or [])
    c = Counter(str(t.get("reason") or "") for t in tr)
    return {
        "n": len(tr),
        "by_reason": dict(c.most_common()),
        "pnl_sum": round(sum(float(t.get("pnl") or 0) for t in tr), 2),
    }


def _run_arm(ovn, arm: dict, seed: float) -> dict:
    lab = arm["lab"]
    tag = arm["tag"]
    daily = FLOW / f"F_overnight_{tag}_{lab}_daily.csv"
    trades = FLOW / f"F_trades_{tag}_{lab}.json"
    for p in (daily, trades):
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    print(f"\n=== {arm['key']} ===", flush=True)
    r = ovn._run_one((tag, "A", lab, _ov(tp10=bool(arm["tp10"])), "1m"))
    if r.get("error"):
        raise RuntimeError(f"{arm['key']}: {r.get('error')}")
    if not daily.exists():
        raise RuntimeError(f"missing daily {daily}")
    days = [
        d
        for d in _summarize_daily(daily, seed)
        if d["date"] and d["date"] <= TODAY_S
    ]
    months = _monthly(days, seed)
    reasons = _trade_reasons(trades)
    return {
        "key": arm["key"],
        "tp10": bool(arm["tp10"]),
        "n_enter": r.get("n_enter"),
        "n_enter_long": r.get("n_enter_long"),
        "n_enter_dual_opp": r.get("n_enter_dual_opp"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_trail": r.get("n_trail"),
        "eq_end": days[-1]["eq"] if days else None,
        "dd_pct": days[-1]["dd_pct"] if days else None,
        "vs_seed": (days[-1]["eq"] - seed) if days else None,
        "trades": reasons,
        "months": months,
        "n_days": len(days),
        "daily_csv": str(daily),
        "days_tail": days[-7:] if days else [],
    }


def main() -> None:
    import _overnight_ac_opt_loop as ovn

    seed = float(ovn.EQ0)
    print(
        f"dual_trail vs dual_tp10 last1y {START} .. {TODAY_S} "
        f"(end exclusive {END}) seed={seed} sleeve={FRAC}",
        flush=True,
    )
    print("jobs=2 workers=1 (sequential)", flush=True)
    _tip()
    t0 = ovn._ms(START)
    t_end = ovn._ms(END)
    print("init panel...", flush=True)
    ovn._init(t0 - ovn.bt.DAY_MS, t_end)
    stamps = [t for t in ovn._WORKER["stamps_all"] if t0 <= t < t_end]
    ovn._WORKER["stamps_all"] = stamps
    print(f"stamps={len(stamps)}", flush=True)
    if len(stamps) < 24 * 200:
        raise RuntimeError(f"panel too short stamps={len(stamps)}")

    labs = {a["lab"] for a in ARMS}
    real_win = ovn._win

    def _win(lab: str):
        if lab in labs:
            return lab, START, END
        return real_win(lab)

    ovn._win = _win  # type: ignore

    results: dict[str, dict] = {}
    for arm in ARMS:
        results[arm["key"]] = _run_arm(ovn, arm, seed)

    trail = results["dual_trail"]
    tp10 = results["dual_tp10"]
    payload = {
        "note": (
            f"最近1年连续路径对照：双向(trail) vs 双向+固定TP{TP:.0%}（关trail/confirm）；"
            f"dood栈；种子{seed}+保险柜{FRAC}；未改台账/实盘。"
        ),
        "start": START,
        "end_inclusive": TODAY_S,
        "end_exclusive": END,
        "seed": seed,
        "sleeve_frac": FRAC,
        "dual_trail": trail,
        "dual_tp10": tp10,
        "delta_tp10_minus_trail": (
            round(float(tp10["eq_end"]) - float(trail["eq_end"]), 2)
            if trail.get("eq_end") is not None and tp10.get("eq_end") is not None
            else None
        ),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _print_months(title: str, arm: dict) -> None:
        print(f"\n{title}", flush=True)
        print(
            f"{'month':<10}{'eq_end':>10}{'pnl':>12}{'ret%':>8}{'dd%':>8}",
            flush=True,
        )
        for m in arm.get("months") or []:
            print(
                f"{m['month']:<10}{m['eq_end']:>10.2f}"
                f"{m['month_pnl']:>+12.2f}"
                f"{(m['month_ret_pct'] if m['month_ret_pct'] is not None else 0):>+8.2f}"
                f"{m['dd_pct']:>8.2f}",
                flush=True,
            )
        print(
            f"end={arm.get('eq_end')} dd={arm.get('dd_pct')} "
            f"enter={arm.get('n_enter')} dual={arm.get('n_enter_dual_opp')} "
            f"tp={arm.get('n_tp')} sl={arm.get('n_sl')} trail={arm.get('n_trail')} "
            f"reasons={((arm.get('trades') or {}).get('by_reason'))}",
            flush=True,
        )

    _print_months("DUAL TRAIL", trail)
    _print_months("DUAL TP10", tp10)
    if payload["delta_tp10_minus_trail"] is not None:
        print(
            f"\ndelta tp10-trail = {payload['delta_tp10_minus_trail']:+.2f}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
