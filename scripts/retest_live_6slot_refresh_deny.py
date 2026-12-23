#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild walk-forward deny from anytime-6slot live-parity trains, then test.

Causal:
  live file  = stats on ALL history up to now (no future vs today)
  last-1y ON = deny from history BEFORE that year only
  each r12   = deny from the 1y immediately BEFORE that window

Parity: deny OFF while training; test ON vs cached OFF (same seed 20260818).
anytime6 coolskipOFF fundingOFF TP3%/SL10% SL-inst-cool 1h TP-reentry immediate
intrabar dual-touch 30m→1m; compound eq*0.95/6.

Does NOT enable deny in recommend (live still BOARD_DENY=0 until you say so).
"""
from __future__ import annotations

import json
import os
import random
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

DENY_JSON = ROOT / "runs" / "universe_wf_deny.json"
DENY_BAK = ROOT / "runs" / "universe_wf_deny.prev.json"
OUT = ROOT / "runs" / "bt_flows" / "live_6slot_refresh_deny.json"
TXT = ROOT / "runs" / "bt_flows" / "live_6slot_refresh_deny.txt"

BJ = timezone(timedelta(hours=8))
SEED = 20260818
N_RAND = 12
YEAR = 365 * bt.DAY_MS
MIN_N = 5
DENY_SL = 0.45
EMPTY: set[str] = set()

_WORKER: dict = {}


def _live_kw():
    return dict(
        cool=False,
        tp=0.03,
        sl=0.10,
        max_slots=6,
        max_hold_h=24,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        intrabar=_WORKER["intrabar"],
    )


def _init_worker() -> None:
    panel = bt.load_panel_wide()
    _WORKER["maps"] = bt._maps(panel)
    _WORKER["stamps"] = ob._all_hour_stamps(_WORKER["maps"])
    _WORKER["intrabar"] = IntraBarResolver(pause=0.02, http_workers=4)


def pick_deny(stats: dict, *, min_n: int = MIN_N, sl_ge: float = DENY_SL) -> list[str]:
    out: list[str] = []
    for inst, r in (stats or {}).items():
        n = int(r.get("n") or 0)
        if n < min_n:
            continue
        sl_rate = float(r.get("n_sl") or 0) / n
        pnl = float(r.get("pnl") or 0)
        if pnl < 0 or sl_rate >= sl_ge:
            out.append(str(inst))
    return sorted(out)


def _run_sim(deny: list[str], t0: int, t1: int, tag: str) -> tuple:
    r = a6.simulate_6slot(
        _WORKER["maps"],
        _WORKER["stamps"],
        set(deny),
        t0=t0,
        t1=t1,
        **_live_kw(),
    )
    stats = r.pop("inst_stats", {}) or {}
    slim = {
        "pnl": r.get("pnl"),
        "dd": r.get("dd"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "blew": r.get("blew"),
        "min_eq": r.get("min_eq"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
    }
    if tag.startswith("train"):
        return tag, t0, slim, pick_deny(stats), stats
    return tag, t0, slim, None, None


def _workers() -> int:
    cpu = int(os.cpu_count() or 4)
    env = os.getenv("BT_WORKERS")
    if env:
        try:
            return max(1, int(env))
        except ValueError:
            pass
    return max(1, min(16, cpu - 2))


def _pack_stats(stats: dict, insts: list[str]) -> list[dict]:
    rows = []
    for i in insts:
        r = stats.get(i) or {}
        n = int(r.get("n") or 0)
        rows.append(
            {
                "inst": i,
                "n": n,
                "n_sl": int(r.get("n_sl") or 0),
                "n_tp": int(r.get("n_tp") or 0),
                "sl_rate": round((r.get("n_sl") or 0) / n, 3) if n else 0,
                "pnl": round(float(r.get("pnl") or 0), 1),
            }
        )
    rows.sort(key=lambda x: x["pnl"])
    return rows


def main() -> int:
    n_workers = _workers()
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    t_min = stamps[0]
    cut1y = last - YEAR
    cand = [t for t in stamps if t_min <= t <= last - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND, len(cand_d))))

    jobs = []
    jobs.append(([], t_min, last + 1, "train_live"))
    jobs.append(([], t_min, cut1y, "train_pre1y"))
    for i, t0 in enumerate(starts):
        look0 = max(t_min, t0 - YEAR)
        jobs.append(([], look0, t0, f"train_r12_{i}"))

    parity = (
        "parity: anytime6 coolskipOFF fundingOFF TP3%/SL10% SL-cool1h TP-reentry=immediate "
        "open24 | WF deny min_n=5 sl>=45% or pnl<0 | intrabar dual-touch | eq*0.95/6"
    )
    print(parity, flush=True)
    print(
        f"refresh deny | train jobs={len(jobs)} workers={n_workers} "
        f"insts={len(panel)} r12={len(starts)} seed={SEED}",
        flush=True,
    )

    trains: dict[str, tuple] = {}
    with ProcessPoolExecutor(max_workers=n_workers, initializer=_init_worker) as ex:
        futs = [ex.submit(_run_sim, *j) for j in jobs]
        done = 0
        for fut in as_completed(futs):
            tag, t0, slim, deny, stats = fut.result()
            trains[tag] = (t0, slim, deny, stats)
            done += 1
            n_d = len(deny or [])
            print(f"  train {done}/{len(jobs)} {tag} deny={n_d} ent={slim.get('n_enter')}", flush=True)

    live_deny = trains["train_live"][2] or []
    pre1y_deny = trains["train_pre1y"][2] or []
    r12_denies = [trains[f"train_r12_{i}"][2] or [] for i in range(len(starts))]

    print(f"live deny n={len(live_deny)}  pre1y deny n={len(pre1y_deny)}", flush=True)

    test_jobs = []
    test_jobs.append((pre1y_deny, cut1y, last + 1, "test_1y_on"))
    for i, t0 in enumerate(starts):
        test_jobs.append((r12_denies[i], t0, t0 + YEAR, f"test_r12_{i}"))

    tests: dict[str, dict] = {}
    print(f"test jobs={len(test_jobs)}", flush=True)
    with ProcessPoolExecutor(max_workers=n_workers, initializer=_init_worker) as ex:
        futs = [ex.submit(_run_sim, *j) for j in test_jobs]
        done = 0
        for fut in as_completed(futs):
            tag, t0, slim, _d, _s = fut.result()
            tests[tag] = slim
            done += 1
            if done % 3 == 0 or done == len(test_jobs):
                print(f"  test {done}/{len(test_jobs)} {tag} pnl={slim.get('pnl')}", flush=True)

    r12_pnls = [tests[f"test_r12_{i}"]["pnl"] for i in range(len(starts))]
    r12_dds = [tests[f"test_r12_{i}"]["dd"] for i in range(len(starts))]
    r12 = {
        "n": len(r12_pnls),
        "pos": sum(1 for p in r12_pnls if p > 0),
        "blew": sum(1 for i in range(len(starts)) if tests[f"test_r12_{i}"].get("blew")),
        "med": round(sorted(r12_pnls)[len(r12_pnls) // 2], 1),
        "mean": round(sum(r12_pnls) / len(r12_pnls), 1),
        "min": round(min(r12_pnls), 1),
        "max": round(max(r12_pnls), 1),
        "dd_max": round(max(r12_dds), 1),
        "dd_med": round(sorted(r12_dds)[len(r12_dds) // 2], 1),
        "deny_n_med": int(sorted(len(x) for x in r12_denies)[len(r12_denies) // 2]),
    }
    y = tests["test_1y_on"]

    # Cached deny-OFF from sl-inst-cool 1h sweep (same seed / same engine flags)
    off_ref = {
        "source": "live_6slot_sl_inst_cool_sweep.json level 1h",
        "last_1y_pnl": 231721737378.57,
        "last_1y_dd": 78.35,
        "r12_pos": 11,
        "r12_med": 981068.1,
        "r12_dd_med": 92.3,
    }

    if DENY_JSON.exists():
        shutil.copy2(DENY_JSON, DENY_BAK)
    live_stats = trains["train_live"][3] or {}
    payload = {
        "generated": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S%z"),
        "method": "live_6slot_refresh_deny::wf_prewindow",
        "note": (
            "Causal WF: live list = full history to now; last1y/r12 tests used "
            "only pre-window stats. Criteria: n>=5 and (pnl<0 or sl_rate>=0.45). "
            "Live recommend still deny OFF until explicitly enabled."
        ),
        "criteria": {"min_n": MIN_N, "deny_sl_ge": DENY_SL, "also": "pnl<0"},
        "parity": parity,
        "n": len(live_deny),
        "instruments": live_deny,
        "score_causal_test": {
            "last_1y": y,
            "last_1y_deny_n": len(pre1y_deny),
            "random12": r12,
        },
    }
    DENY_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    hdr = (
        f"{'set':>10} {'1y_pnl':>14} {'1y_dd':>7} {'ent':>6} "
        f"{'r12+':>6} {'r12_med':>12} {'r12_ddmed':>9} {'deny_n':>7}"
    )
    print(hdr, flush=True)
    row_on = (
        f"{'WF-ON':>10} {y['pnl']:+14.1f} {y['dd']:7.1f} {y['n_enter']:6d} "
        f"{r12['pos']:2d}/{r12['n']} {r12['med']:+12.1f} {r12['dd_med']:8.1f}% "
        f"{len(pre1y_deny):7d}"
    )
    row_off = (
        f"{'OFF-ref':>10} {off_ref['last_1y_pnl']:+14.1f} {off_ref['last_1y_dd']:7.1f} {'—':>6} "
        f"{off_ref['r12_pos']:2d}/12 {off_ref['r12_med']:+12.1f} {off_ref['r12_dd_med']:8.1f}% "
        f"{0:7d}"
    )
    print(row_off, flush=True)
    print(row_on, flush=True)
    print(f"wrote live deny n={len(live_deny)} -> {DENY_JSON}", flush=True)

    lines = [
        "更新黑名单（因果 WF）后回测 · 现网 6 仓规则",
        parity,
        "last1y/r12 的 ON 只用窗口之前的统计；写入 live 的名单用截至今天的全历史",
        hdr,
        "",
        row_off,
        row_on,
        "",
        f"live file n={len(live_deny)} (full hist)  last1y-test deny n={len(pre1y_deny)}",
        f"r12 deny_n median={r12['deny_n_med']}",
        f"backup {DENY_BAK.name}",
    ]
    report = {
        "parity": parity,
        "live_deny_n": len(live_deny),
        "pre1y_deny_n": len(pre1y_deny),
        "last_1y_on": y,
        "random12_on": r12,
        "deny_off_ref": off_ref,
        "live_deny_top_loss": _pack_stats(live_stats, live_deny)[:25],
        "wrote": str(DENY_JSON),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
