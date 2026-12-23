# -*- coding: utf-8 -*-
"""D 打板基线（bj01_dood）日收益：2026-11-01 → 今天（BJ）。

连续路径种子 500 + 保险柜 0.6；日线 CSV + 摘要 JSON。不改台账/实盘。
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

# 要对齐到「今天」tip，不跳宇宙同步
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
START = "2026-11-01"
TODAY = datetime.now(BJ).strftime("%Y-%m-%d")
# overnight 窗：end 为开区间下一日 00:00
END = (datetime.now(BJ).date() + timedelta(days=1)).strftime("%Y-%m-%d")
LAB = "nov26_to_today"
TAG = "A_bj01_sm_slv06_dood_nov"
FLOW = ROOT / "runs" / "bt_flows"
DAILY = FLOW / f"F_overnight_{TAG}_{LAB}_daily.csv"
OUT = FLOW / "F_probe_bj01_dood_nov26_to_today_daily.json"
FRAC = 0.6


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
            limit=80,
            tip_limit=72,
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
            if done % 80 == 0 or done == len(insts):
                print(
                    f"  tip {done}/{len(insts)} ok={ok} fail={fail} "
                    f"{time.time() - t0:.0f}s",
                    flush=True,
                )
    print(f"tip done {time.time() - t0:.0f}s ok={ok} fail={fail}", flush=True)


def _ov() -> dict:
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
    return ov


def _summarize_daily(path: Path) -> list[dict]:
    rows: list[dict] = []
    prev_eq: float | None = None
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            day = str(row.get("日期") or "")
            eq = float(row.get("已实现权益") or 0)
            trade = float(row.get("交易仓权益") or eq)
            vault = float(row.get("保险柜") or 0)
            dd = float(row.get("累计最大回撤%") or 0)
            day_pnl = None if prev_eq is None else round(eq - prev_eq, 2)
            day_ret = (
                None
                if prev_eq is None or prev_eq <= 0
                else round((eq / prev_eq - 1.0) * 100.0, 2)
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


def main() -> None:
    import _overnight_ac_opt_loop as ovn

    print(
        f"D dood baseline daily {START} .. {TODAY} (end exclusive {END}) "
        f"seed={ovn.EQ0} sleeve={FRAC}",
        flush=True,
    )
    _tip()
    ov = _ov()
    t0 = ovn._ms(START)
    t_end = ovn._ms(END)
    for p in (DAILY, FLOW / f"F_trades_{TAG}_{LAB}.json"):
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass

    print("init panel...", flush=True)
    ovn._init(t0 - ovn.bt.DAY_MS, t_end)
    stamps = [t for t in ovn._WORKER["stamps_all"] if t0 <= t < t_end]
    ovn._WORKER["stamps_all"] = stamps
    print(f"stamps={len(stamps)} jobs=1 workers=1", flush=True)

    real_win = ovn._win

    def _win(lab: str):
        if lab == LAB:
            return lab, START, END
        return real_win(lab)

    ovn._win = _win  # type: ignore
    r = ovn._run_one((TAG, "A", LAB, ov, "1m"))
    if r.get("error"):
        raise RuntimeError(str(r.get("error")))
    if not DAILY.exists():
        raise RuntimeError(f"missing daily csv {DAILY}")

    days = _summarize_daily(DAILY)
    # 只报到今天（若 CSV 含 end 日空行则裁）
    days = [d for d in days if d["date"] and d["date"] <= TODAY]
    payload = {
        "note": (
            f"D 打板基线 bj01_dood 日线 {START}→{TODAY}；"
            f"种子{ovn.EQ0}+保险柜{FRAC}；复利连续路径；未改台账/实盘。"
        ),
        "start": START,
        "end_inclusive": TODAY,
        "end_exclusive": END,
        "seed": ovn.EQ0,
        "sleeve_frac": FRAC,
        "n_enter": r.get("n_enter"),
        "n_sl": r.get("n_sl"),
        "n_trail": r.get("n_trail"),
        "eq_end": days[-1]["eq"] if days else None,
        "dd_pct": days[-1]["dd_pct"] if days else None,
        "daily_csv": str(DAILY),
        "days": days,
        "error": r.get("error"),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n日收益 {START} → {TODAY}", flush=True)
    print(
        f"{'日期':<12}{'权益':>10}{'日PnL':>10}{'日%':>8}{'回撤%':>8}",
        flush=True,
    )
    for d in days:
        pnl = "" if d["day_pnl"] is None else f"{d['day_pnl']:+.2f}"
        ret = "" if d["day_ret_pct"] is None else f"{d['day_ret_pct']:+.2f}"
        print(
            f"{d['date']:<12}{d['eq']:>10.2f}{pnl:>10}{ret:>8}{d['dd_pct']:>8.2f}",
            flush=True,
        )
    if days:
        print(
            f"\n期末 {days[-1]['eq']:.2f} 回撤 {days[-1]['dd_pct']:.2f}% "
            f"相对种子 {days[-1]['eq'] - ovn.EQ0:+.2f}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)
    print(f"csv {DAILY}", flush=True)


if __name__ == "__main__":
    main()
