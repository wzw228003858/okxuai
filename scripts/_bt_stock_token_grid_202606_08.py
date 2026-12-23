#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 grid: Jun+Jul+Aug 2026 x with stock tokens vs exclude (6 jobs parallel).

exclude: deny |= all OKX instCategory=3 USDT-SWAP (美股代币).
with:    base deny only — stock tokens in full universe if they pass gate.

Compound eq*0.95/8 · seed 500 · full-universe open24 · displace ON · last-8m block.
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

os.environ.setdefault("BT_INTRA_MAX_MEM", "1500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "16")

import requests  # noqa: E402
import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
PUBLIC = (os.getenv("OKX_BASE_URL") or "https://www.okx.com").rstrip("/")
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = float(os.environ.get("BT_DAY_MELT") or 0.17)
COARSE = os.environ.get("BT_COARSE", "").strip() in {"1", "true", "yes"}
MONTHS = ((2026, 6), (2026, 7), (2026, 8))
# (year, month, exclude_stock)
JOBS: list[tuple[int, int, bool]] = [
    (y, m, excl) for y, m in MONTHS for excl in (False, True)
]

FLOW = ROOT / "runs" / "bt_flows"
TAG = "F_sl10_20260608_stock_token_grid" + ("_coarse" if COARSE else "")
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

_WORKER: dict = {}


def fetch_stock_usdt_swaps() -> set[str]:
    r = requests.get(
        f"{PUBLIC}/api/v5/public/instruments",
        params={"instType": "SWAP"},
        timeout=20,
    )
    r.raise_for_status()
    out: set[str] = set()
    for row in r.json().get("data") or []:
        if str(row.get("instCategory") or "") != "3":
            continue
        inst = str(row.get("instId") or "")
        if inst.endswith("-USDT-SWAP"):
            out.add(inst)
    return out


def _month_bounds(y: int, m: int) -> tuple[int, int]:
    t0 = datetime(y, m, 1, 0, 0, tzinfo=BJ)
    if m == 12:
        t1 = datetime(y + 1, 1, 1, 0, 0, tzinfo=BJ)
    else:
        t1 = datetime(y, m + 1, 1, 0, 0, tzinfo=BJ)
    return int(t0.timestamp() * 1000), int(t1.timestamp() * 1000)


def _stock_pnl(inst_stats: dict, stock: set[str]) -> dict:
    rows = []
    for inst, st in (inst_stats or {}).items():
        if inst not in stock:
            continue
        n = int(st.get("n") or 0)
        if n <= 0:
            continue
        rows.append(
            {
                "inst": inst,
                "n": n,
                "pnl": round(float(st.get("pnl") or 0), 2),
                "n_tp": int(st.get("n_tp") or 0),
                "n_sl": int(st.get("n_sl") or 0),
            }
        )
    pnl = sum(x["pnl"] for x in rows)
    return {
        "n_instruments": len(rows),
        "n_trades": sum(x["n"] for x in rows),
        "pnl_sum": round(pnl, 2),
        "top3": sorted(rows, key=lambda x: -x["pnl"])[:3],
        "worst3": sorted(rows, key=lambda x: x["pnl"])[:3],
    }


def _init(span0_ms: int, span1_ms: int, stock_list: list[str]) -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, span0_ms - bt.DAY_MS, span1_ms)
    stamps_all = ob._all_hour_stamps(maps)
    ib = None
    if not COARSE:
        ib = IntraBarResolver(offline=False, keep_from_ms=span0_ms, http_workers=1)
        ib.drop_cache_daily = False
    stock = set(stock_list)
    _WORKER["maps"] = maps
    _WORKER["stamps_all"] = stamps_all
    _WORKER["intrabar"] = ib
    _WORKER["stock"] = stock
    _WORKER["base_deny"] = set(bt.load_deny())


def _job(spec: tuple[int, int, bool]) -> dict:
    y, m, exclude_stock = spec
    maps = _WORKER["maps"]
    stamps_all = _WORKER["stamps_all"]
    ib = _WORKER["intrabar"]
    stock = _WORKER["stock"]
    deny = set(_WORKER["base_deny"])
    if exclude_stock:
        deny |= stock
    t_lo, t_hi = _month_bounds(y, m)
    stamps = [t for t in stamps_all if t_lo <= t < t_hi]
    if len(stamps) < 24:
        return {
            "ok": False,
            "year": y,
            "month": m,
            "exclude_stock": exclude_stock,
            "error": f"too_few_stamps={len(stamps)}",
        }
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()

    variant = "no_stock" if exclude_stock else "with_stock"
    name = f"{y}{m:02d}_{variant}"
    daily = FLOW / f"{TAG}_{name}_daily.csv"
    print(f"[{name}] start hours={len(stamps)} exclude_stock={exclude_stock}", flush=True)
    r = a6.simulate_6slot(
        maps,
        stamps,
        deny,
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
        entry_block_last_sec=480,
        daily_path=daily,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        board_rank_h=24,
        board_refresh="hour",
        fullbook_loss_frac=0.0,
        stop_at_min_eq=True,
    )
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass

    slim = {
        "ok": True,
        "year": y,
        "month": m,
        "ym": f"{y}-{m:02d}",
        "exclude_stock": bool(exclude_stock),
        "variant": variant,
        "label": f"{y}-{m:02d} {'exclude stock' if exclude_stock else 'with stock'}",
        "n_hours": len(stamps),
        "range": (
            f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d %H:%M}"
            f"->{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d %H:%M}"
        ),
        "daily_csv": str(daily),
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "n_deny": len(deny),
        "stock_pnl_in_run": _stock_pnl(r.get("inst_stats") or {}, stock)
        if not exclude_stock
        else None,
    }
    for k in (
        "pnl",
        "equity_end",
        "ret_pct",
        "dd",
        "min_eq",
        "n_enter",
        "n_tp",
        "n_sl",
        "n_maxhold",
        "n_refill_mid",
        "win_exit_pct",
        "n_day_melt",
        "n_skip_displace",
        "blew",
    ):
        slim[k] = r.get(k)
    print(
        f"[{name}] done ret={slim.get('ret_pct')}% pnl={slim.get('pnl')} "
        f"dd={slim.get('dd')}% enter={slim.get('n_enter')}",
        flush=True,
    )
    return slim


def main() -> int:
    span0, _ = _month_bounds(2026, 6)
    _, span1_cap = _month_bounds(2026, 8)

    print("fetch OKX stock tokens (instCategory=3)...", flush=True)
    stock = sorted(fetch_stock_usdt_swaps())
    print(f"stock_n={len(stock)}", flush=True)

    print("probe stamps...", flush=True)
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    stock_in_panel = sorted(set(stock) & set(maps0.keys()))
    stamps_all = ob._all_hour_stamps(maps0)
    del panel, maps0
    gc.collect()
    if not stamps_all:
        print("no stamps", flush=True)
        return 2
    last = stamps_all[-1]
    span1 = min(span1_cap, last + bt.HOUR_MS)

    n_jobs = len(JOBS)
    workers = min(n_jobs, max(1, (os.cpu_count() or 4) - 2), 6)
    if os.environ.get("BT_WORKERS"):
        try:
            workers = max(1, min(n_jobs, int(os.environ["BT_WORKERS"])))
        except ValueError:
            pass
    print(
        f"span={datetime.fromtimestamp(span0/1000,BJ):%Y-%m-%d}"
        f"->{datetime.fromtimestamp((span1-1)/1000,BJ):%Y-%m-%d} "
        f"eq0={EQ0} coarse={COARSE} stock_in_panel={len(stock_in_panel)}",
        flush=True,
    )
    print("rule=with stock vs exclude stock (deny instCategory=3); F_sl10 compound", flush=True)
    print(f"jobs={n_jobs} workers={workers}", flush=True)

    FLOW.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(span0, span1, stock),
    ) as pool:
        futs = {pool.submit(_job, j): j for j in JOBS}
        for fut in as_completed(futs):
            results.append(fut.result())

    key = {(r.get("year"), r.get("month"), r.get("exclude_stock")): r for r in results}
    ordered = [
        key.get(
            (y, m, excl),
            {"ok": False, "year": y, "month": m, "exclude_stock": excl},
        )
        for y, m, excl in JOBS
    ]

    payload = {
        "tag": TAG,
        "question": "Jun+Jul+Aug 2026: with stock tokens vs exclude (6 combos)",
        "stock_okx_n": len(stock),
        "stock_in_panel_n": len(stock_in_panel),
        "stock_in_panel": stock_in_panel,
        "parity": {
            "aligned": [
                "full universe load_panel_wide",
                "open24 Top250 + F gates",
                "compound eq*0.95/8",
                "displace ON",
                "TP3/SL10 hold18",
                "melt17",
                "entry_block_last_sec=480",
            ],
            "diff_under_test": (
                "exclude_stock=False vs True (deny all instCategory=3 USDT-SWAP) "
                "x months 2026-06,07,08"
            ),
        },
        "workers": workers,
        "results": ordered,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# {TAG}",
        f"workers={workers} coarse={COARSE} sizing=COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        f"stock_okx={len(stock)} stock_in_panel={len(stock_in_panel)}",
        "rule=with_stock vs exclude_stock (deny instCategory=3)",
        "",
        "| ym | variant | ret% | pnl | eq_end | dd% | enter | tp | sl | stock_trades | stock_pnl |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in ordered:
        if not r.get("ok", True) and r.get("error"):
            lines.append(
                f"| {r.get('year')}-{int(r.get('month') or 0):02d} | "
                f"{'no_stock' if r.get('exclude_stock') else 'with_stock'} | ERR | | | | | | | | |"
            )
            continue
        sp = r.get("stock_pnl_in_run") or {}
        lines.append(
            f"| {r.get('ym')} | {r.get('variant')} | "
            f"{r.get('ret_pct')} | {r.get('pnl')} | {r.get('equity_end')} | "
            f"{r.get('dd')} | {r.get('n_enter')} | {r.get('n_tp')} | "
            f"{r.get('n_sl')} | {sp.get('n_trades', '-')} | {sp.get('pnl_sum', '-')} |"
        )

    lines += ["", "## delta (exclude - with) per month", ""]
    for y, m in MONTHS:
        a = key.get((y, m, False)) or {}
        b = key.get((y, m, True)) or {}
        if not a.get("ok") or not b.get("ok"):
            lines.append(f"- {y}-{m:02d}: missing")
            continue
        try:
            d_ret = float(b.get("ret_pct") or 0) - float(a.get("ret_pct") or 0)
            d_pnl = float(b.get("pnl") or 0) - float(a.get("pnl") or 0)
            d_dd = float(b.get("dd") or 0) - float(a.get("dd") or 0)
        except Exception:
            lines.append(f"- {y}-{m:02d}: parse_err")
            continue
        sp = a.get("stock_pnl_in_run") or {}
        lines.append(
            f"- {y}-{m:02d}: dRet={d_ret:+.2f}pp dPnl={d_pnl:+.0f}U dDd={d_dd:+.2f}pp "
            f"| stock_in_with_run: trades={sp.get('n_trades')} pnl={sp.get('pnl_sum')}"
        )

    lines += ["", f"json={OUT}"]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        print("\n" + "\n".join(lines), flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write(
            ("\n" + "\n".join(lines) + "\n").encode("utf-8", errors="replace")
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
