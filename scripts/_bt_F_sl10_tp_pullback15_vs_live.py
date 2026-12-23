#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10: 现网立刻再开 vs 止盈后同币回撤1.5%再开.

Windows: last-1y + random12 (seed 20260818). Compound eq*0.95/8.
Parity: recommend_F_sl10 (8slot TP3/SL10 hold18 melt17 displace deny min_age30).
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
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = 0.17
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS
COARSE = os.environ.get("BT_COARSE", "").strip().lower() in {"1", "true", "yes", "on"}
# Default last1y only (no random12 unless user sets BT_WINDOWS=both|r12)
_WIN = (os.environ.get("BT_WINDOWS") or "last1y").strip().lower()
RUN_LAST1Y = _WIN in {"both", "last1y", "1y", "last"}
RUN_R12 = _WIN in {"both", "r12", "random12", "random"}

FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = "F_sl10_tp_pullback15_vs_live_" + ("coarse" if COARSE else "intrabar") + f"_eq{int(EQ0)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

VARIANTS: list[tuple[str, dict]] = [
    ("live_immediate", {}),
    (
        "tp_pullback_1.5pct",
        {"tp_reentry": "pullback", "tp_pullback_pct": 0.015},
    ),
]

_WORKER: dict = {}


def _load_deny() -> set[str]:
    out: set[str] = set()
    if not DENY_PATH.exists():
        return out
    try:
        raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
        for x in raw.get("instruments") or []:
            s = str(x).strip()
            if s:
                out.add(s)
        for b in raw.get("bases") or []:
            b = str(b).strip().upper()
            if b and "-" not in b:
                out.add(f"{b}-USDT-SWAP")
    except Exception as e:
        print(f"deny load fail: {e}", flush=True)
    return out


def _init(keep_ms: int, last_ms: int, deny_list: list[str]) -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = None
    if not COARSE:
        from bt_intrabar import IntraBarResolver  # noqa: WPS433

        ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
        ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib
    _WORKER["deny"] = set(deny_list)


def _run(ov: dict, t0: int, t1: int) -> dict:
    maps = _WORKER["maps"]
    stamps = [t for t in _WORKER["stamps"] if t0 <= t < t1]
    ib = _WORKER["intrabar"]
    deny = _WORKER["deny"]
    gc.collect()
    if len(stamps) < 48:
        return {"pnl": 0.0, "dd": 0.0, "blew": True, "n_enter": 0, "error": "short"}
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": 0.03,
        "sl": 0.10,
        "max_slots": MAX_SLOTS,
        "max_hold_h": 18,
        "sl_cool_h": 1.0,
        "tp_reentry": "immediate",
        "tp_cool_h": 0.0,
        "tp_pullback_pct": 0.0,
        "entry_window_sec": 0,
        "entry_block_first_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": ib,
        "topup_floor": 0.0,
        "keep_trades": False,
        "eq0": EQ0,
        "consec_sl_cap": 3,
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": MELT,
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "board_displace_filter": True,
        "require_top_n_all_abs": False,
        "min_list_age_days": 30.0,
        "board_rank_h": 24,
        "board_refresh": "hour",
        "fullbook_loss_frac": 0.0,
        "stop_at_min_eq": True,
        "eod_flat": True,
    }
    kw.update(ov)
    r = a6.simulate_6slot(maps, stamps, set(deny), **kw)
    return {
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": r.get("ret_pct"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_refill_mid": r.get("n_refill_mid"),
        "n_skip_tp_reentry": r.get("n_skip_tp_reentry"),
        "n_day_melt": r.get("n_day_melt"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "tp_reentry": r.get("tp_reentry"),
        "tp_pullback_pct": r.get("tp_pullback_pct"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
    }


def _job(args: tuple) -> dict:
    kind, label, ov, t0, t1, idx = args
    row = _run(ov, t0, t1)
    row.update({"kind": kind, "label": label, "idx": idx, "overrides": ov})
    return row


def _workers(n_jobs: int) -> int:
    cpu = int(os.cpu_count() or 4)
    env = os.getenv("BT_WORKERS")
    if env:
        try:
            return max(1, min(int(env), n_jobs))
        except ValueError:
            pass
    return max(1, min(16, cpu - 2, n_jobs))


def _summ_r12(rows: list[dict]) -> dict:
    if not rows:
        return {}
    pnls = [float(r.get("pnl") or 0) for r in rows]
    eqs = [float(r.get("equity_end") or 0) for r in rows]
    dds = [float(r.get("dd") or 0) for r in rows]
    wins = sum(1 for p in pnls if p > 0)
    return {
        "n": len(rows),
        "win_n": wins,
        "win_pct": round(100.0 * wins / len(rows), 1),
        "med_pnl": round(median(pnls), 2),
        "med_eq": round(median(eqs), 2),
        "med_dd": round(median(dds), 2),
        "mean_pnl": round(sum(pnls) / len(pnls), 2),
        "min_pnl": round(min(pnls), 2),
        "max_pnl": round(max(pnls), 2),
        "sum_skip_tp_reentry": int(sum(int(r.get("n_skip_tp_reentry") or 0) for r in rows)),
    }


def main() -> int:
    deny = sorted(_load_deny())
    FLOW.mkdir(parents=True, exist_ok=True)

    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t_last1y = int(last - 365 * bt.DAY_MS)
    starts: list[int] = []
    if RUN_R12:
        cand = [t for t in stamps_all if stamps_all[0] <= t <= last - YEAR]
        cand_d = cand[::24] or cand
        starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))
    keep = (min(t_last1y, min(starts)) if starts else t_last1y) - bt.DAY_MS
    del maps, stamps_all
    gc.collect()

    jobs: list[tuple] = []
    if RUN_LAST1Y:
        for label, ov in VARIANTS:
            jobs.append(("last1y", label, ov, t_last1y, last + bt.HOUR_MS, 0))
    if RUN_R12:
        for label, ov in VARIANTS:
            for i, t0 in enumerate(starts, 1):
                jobs.append(("r12", label, ov, int(t0), int(t0) + YEAR, i))

    workers = _workers(len(jobs))
    rng1 = (
        f"{datetime.fromtimestamp(t_last1y / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    note = "coarse 1H SL-before-TP" if COARSE else "intrabar drill-down"
    print(
        f"jobs={len(jobs)} workers={workers} windows={_WIN} last1y={rng1} "
        f"r12_seed={SEED if RUN_R12 else '-'} deny={len(deny)} melt={MELT:.0%} {note}",
        flush=True,
    )
    print(
        "parity: F_sl10 compound eq*0.95/8; deny ON; min_age30; displace; "
        "last8m; hold18; SL cool1h; consecSL3→12h flat; exit_slip=limit0",
        flush=True,
    )
    for label, ov in VARIANTS:
        print(f"  {label}: {ov or '{immediate}'}", flush=True)

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(int(keep), int(last), deny),
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        done = 0
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            done += 1
            print(
                f"[{done}/{len(jobs)}] {row['kind']} {row['label']}"
                + (f"#{row['idx']}" if row["kind"] == "r12" else "")
                + f": eq={float(row.get('equity_end') or 0):.1f} "
                f"pnl={float(row.get('pnl') or 0):+.1f} dd={row.get('dd')}% "
                f"ent={row.get('n_enter')} tp={row.get('n_tp')} sl={row.get('n_sl')} "
                f"skipTP={row.get('n_skip_tp_reentry')}",
                flush=True,
            )

    by_label: dict[str, dict] = {}
    for label, ov in VARIANTS:
        last1y = next(
            (r for r in rows if r["kind"] == "last1y" and r["label"] == label),
            None,
        )
        r12 = [r for r in rows if r["kind"] == "r12" and r["label"] == label]
        r12.sort(key=lambda x: int(x.get("idx") or 0))
        block: dict = {"overrides": ov, "random12": _summ_r12(r12) if r12 else None}
        if last1y is not None:
            block["last1y"] = {
                k: last1y.get(k)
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
                    "n_skip_tp_reentry",
                    "win_exit_pct",
                    "blew",
                    "range",
                    "tp_reentry",
                    "tp_pullback_pct",
                )
            }
        by_label[label] = block

    base = by_label.get("live_immediate") or {}
    base_l1 = base.get("last1y") or {}
    base_r12 = base.get("random12") or {}
    vs: dict[str, dict] = {}
    for label, block in by_label.items():
        if label == "live_immediate":
            continue
        L = block.get("last1y") or {}
        R = block.get("random12") or {}
        vs[label] = {
            "last1y_pnl_delta": round(
                float(L.get("pnl") or 0) - float(base_l1.get("pnl") or 0), 2
            )
            if L and base_l1
            else None,
            "last1y_eq_delta": round(
                float(L.get("equity_end") or 0) - float(base_l1.get("equity_end") or 0),
                2,
            )
            if L and base_l1
            else None,
            "r12_med_pnl_delta": round(
                float(R.get("med_pnl") or 0) - float(base_r12.get("med_pnl") or 0), 2
            )
            if R and base_r12
            else None,
            "r12_win_delta": (
                int(R.get("win_n") or 0) - int(base_r12.get("win_n") or 0)
            )
            if R and base_r12
            else None,
        }

    report = {
        "tag": TAG,
        "parity": (
            "F_sl10 live pack; compound; deny; min_age30; displace; last8m; "
            "hold18; melt17 no_cross; SL cool1h; consecSL; limit exit_slip=0"
        ),
        "note": "short after TP: need last >= exit*(1+1.5%) before same-inst reentry",
        "eq0": EQ0,
        "coarse": COARSE,
        "last1y_range": rng1,
        "deny_n": len(deny),
        "by_label": by_label,
        "vs_live_immediate": vs,
        "jobs": rows,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== {TAG} ===",
        f"last1y: {rng1}",
        f"deny={len(deny)} eq0={EQ0} {note}",
        "",
        f"{'label':22} {'last1y_pnl':>12} {'eq':>12} {'dd%':>7} {'ent':>6} "
        f"{'skipTP':>7} {'r12_win':>8} {'r12_med':>12} {'r12_dd':>7}",
    ]
    for label, _ov in VARIANTS:
        b = by_label[label]
        L = b.get("last1y") or {}
        R = b.get("random12") or {}
        lines.append(
            f"{label:22} {float(L.get('pnl') or 0):+12.1f} "
            f"{float(L.get('equity_end') or 0):12.1f} "
            f"{float(L.get('dd') or 0):7.2f} "
            f"{int(L.get('n_enter') or 0):6d} "
            f"{int(L.get('n_skip_tp_reentry') or 0):7d} "
            f"{int(R.get('win_n') or 0):2d}/{int(R.get('n') or 0):<4d} "
            f"{float(R.get('med_pnl') or 0):+12.1f} "
            f"{float(R.get('med_dd') or 0):7.2f}"
        )
    def _fmt_delta(v) -> str:
        return f"{float(v):+}" if v is not None else "n/a"

    lines.append("")
    lines.append("vs live_immediate:")
    for lab, d in vs.items():
        lines.append(
            f"  {lab}: last1y_pnl {_fmt_delta(d.get('last1y_pnl_delta'))}  "
            f"eq {_fmt_delta(d.get('last1y_eq_delta'))}  "
            f"r12_med {_fmt_delta(d.get('r12_med_pnl_delta'))}  "
            f"r12_win {_fmt_delta(d.get('r12_win_delta'))}"
        )
    lines.append("")
    lines.append(f"json: {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
