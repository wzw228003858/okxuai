# -*- coding: utf-8 -*-
"""Diag: long hold≥2h peak<1% losers vs long trail winners (sm08L).

1) Fill keep_trades for oct25–dec25 (jan–sep already on A_bj01_sm_diag).
2) Enrich entry features; mark peak from 1H path during hold.
3) Screen whether entry features separate dead longs from trail longs.
Workers=2. Does not patch ledger/recommend.
"""
from __future__ import annotations

import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from itertools import combinations
from pathlib import Path
from statistics import median

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"
os.environ["BT_WORKERS"] = "2"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
import retest_F_live_now as bt  # noqa: E402
from _bt_diag_bj01_double_skip_features import _enrich_trades  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_bj01_sm08L_dead_long_oct25_sep26.json"
TAG = "A_bj01_sm_diag"
FILL_MONTHS = ["oct25", "nov25", "dec25"]
ALL_MONTHS = [
    "oct25",
    "nov25",
    "dec25",
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]
PEAK_CAP = 0.01
HOLD_MIN_H = 2.0
WORKERS = 2


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    ov["entry_refill_wait_sec"] = 0.0
    return ov


def _pct(xs: list[float], q: float) -> float:
    ys = sorted(xs)
    if not ys:
        return float("nan")
    if len(ys) == 1:
        return ys[0]
    i = (len(ys) - 1) * q
    lo, hi = int(math.floor(i)), int(math.ceil(i))
    if lo == hi:
        return ys[lo]
    t = i - lo
    return ys[lo] * (1 - t) + ys[hi] * t


def _summ(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "mean": round(sum(xs) / len(xs), 4),
        "p25": round(_pct(xs, 0.25), 4),
        "p50": round(_pct(xs, 0.5), 4),
        "p75": round(_pct(xs, 0.75), 4),
    }


def _fill_missing_trades() -> None:
    need = []
    for lab in FILL_MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists() or p.stat().st_size < 50:
            need.append(lab)
    if not need:
        print("fill: oct25–dec25 trades already present", flush=True)
        return
    ov = _ov()
    jobs = [(TAG, "A", lab, ov, "1m") for lab in need]
    keep_ms = ovn._ms(ovn._win(need[0])[1])
    last_ms = ovn._ms(ovn._win(need[-1])[2]) - ovn.bt.HOUR_MS
    print(f"fill jobs={len(jobs)} workers={WORKERS} months={need}", flush=True)
    with ProcessPoolExecutor(
        max_workers=WORKERS,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            _tag, _b, lab, _ovk, _p = futs[fut]
            r = fut.result()
            if r.get("error"):
                print(f"  FAIL {lab}: {r['error']}", flush=True)
            else:
                print(
                    f"  filled {lab} eq={r.get('equity_end')} "
                    f"ent={r.get('n_enter')} trail={r.get('n_trail')}",
                    flush=True,
                )


def _peak_1h(
    maps: dict, inst: str, entry_ts: int, exit_ts: int, side: str, entry_px: float
) -> float | None:
    if entry_px <= 0:
        return None
    m = maps.get(inst) or {}
    t0 = (int(entry_ts) // bt.HOUR_MS) * bt.HOUR_MS
    t1 = (int(exit_ts) // bt.HOUR_MS) * bt.HOUR_MS
    if t1 < t0:
        return None
    peak = 0.0
    ts = t0
    while ts <= t1:
        row = m.get(ts)
        if row:
            try:
                h = float(row[2])
                lo = float(row[3])
            except Exception:
                ts += bt.HOUR_MS
                continue
            if side == "long" and h > 0:
                peak = max(peak, h / entry_px - 1.0)
            elif side != "long" and lo > 0:
                peak = max(peak, entry_px / lo - 1.0)
        ts += bt.HOUR_MS
    return float(peak)


def _load_raw() -> list[dict]:
    out: list[dict] = []
    for lab in ALL_MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            print(f"missing trades {lab}", flush=True)
            continue
        for t in json.loads(p.read_text(encoding="utf-8")):
            t = dict(t)
            t["_lab"] = lab
            out.append(t)
    return out


def _screen(name: str, losers: list, winners: list, pred) -> dict:
    tb = [r for r in losers if pred(r)]
    fs = [r for r in winners if pred(r)]
    catch_pnl = sum(float(r["pnl"]) for r in tb)
    false_pnl = sum(float(r["pnl"]) for r in fs)
    return {
        "rule": name,
        "catch_losers_n": len(tb),
        "catch_losers_pnl": round(catch_pnl, 1),
        "false_skip_n": len(fs),
        "false_skip_pnl": round(false_pnl, 1),
        "net_if_skip": round(-catch_pnl - false_pnl, 1),
        "precision_n": round(len(tb) / max(1, len(tb) + len(fs)), 3),
        "recall_losers": round(len(tb) / max(1, len(losers)), 3),
    }


def main() -> None:
    _fill_missing_trades()
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.02, max_abs_ret=0.0)
    raw = _load_raw()
    print(f"raw trades n={len(raw)} load panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel

    # enrich per month label for pool features
    by_lab: dict[str, list] = {}
    for t in raw:
        by_lab.setdefault(str(t.get("_lab") or ""), []).append(t)
    enriched: list[dict] = []
    for lab, tr in by_lab.items():
        rows = _enrich_trades(maps, tr, lab)
        # attach peak / entry_px from raw by (inst, entry_ts)
        idx = {
            (str(t.get("inst")), int(t.get("entry_ts") or 0)): t for t in tr
        }
        for r in rows:
            key = (str(r.get("inst")), None)
            # enrich uses entry_bj; match via entry_bj
            eb = str(r.get("entry_bj") or "")
            src = None
            for t in tr:
                if str(t.get("entry_bj") or "") == eb and str(t.get("inst")) == str(
                    r.get("inst")
                ):
                    src = t
                    break
            if src is None:
                continue
            et = int(src.get("entry_ts") or 0)
            xt = int(src.get("exit_ts") or 0)
            px = float(src.get("entry_px") or 0)
            side = str(src.get("side") or "").lower()
            peak = _peak_1h(maps, str(src.get("inst")), et, xt, side, px)
            r["peak_1h"] = peak
            r["entry_px"] = px
            r["reason"] = src.get("reason")
            r["pnl"] = float(src.get("pnl") or 0)
            r["hold_h"] = float(src.get("hold_h") or 0)
            r["side"] = side
            r["_lab"] = lab
            enriched.append(r)
        print(f"  enrich {lab}: {len(rows)} rows", flush=True)

    longs = [r for r in enriched if str(r.get("side")) == "long"]
    dead = [
        r
        for r in longs
        if float(r.get("pnl") or 0) < 0
        and float(r.get("hold_h") or 0) >= HOLD_MIN_H
        and r.get("peak_1h") is not None
        and float(r["peak_1h"]) < PEAK_CAP
    ]
    trail_w = [
        r
        for r in longs
        if float(r.get("pnl") or 0) > 0
        and str(r.get("reason")) == "trail"
        and float(r.get("hold_h") or 0) >= HOLD_MIN_H
    ]
    # also trail winners that DID arm (peak>=3% typical) for contrast
    trail_armed = [r for r in trail_w if float(r.get("peak_1h") or 0) >= 0.03]

    print(
        f"long enriched={len(longs)} dead(hold≥2h peak<1%)={len(dead)} "
        f"pnl={sum(r['pnl'] for r in dead):.1f} "
        f"trail_w hold≥2h={len(trail_w)} armed≥3%={len(trail_armed)}",
        flush=True,
    )

    feat_keys = [
        "ar",
        "turn_abs",
        "score",
        "vol",
        "score_share5",
        "ar_vs_med",
        "ar_vs_max",
        "turn_vs_med",
        "pool_rank",
        "vol_rank",
        "hold_h",
        "peak_1h",
        "bj_h",
    ]

    def contrast(a: list, b: list) -> dict:
        out = {}
        for k in feat_keys:
            out[k] = {
                "dead": _summ([float(r[k]) for r in a if r.get(k) is not None]),
                "trail": _summ([float(r[k]) for r in b if r.get(k) is not None]),
            }
        return out

    ar_med = median([float(r["ar"]) for r in longs]) if longs else 0.0
    vol_med = median([float(r["vol"]) for r in longs]) if longs else 0.0
    turn_med = median([float(r["turn_abs"]) for r in longs]) if longs else 0.0
    share_med = (
        median([float(r.get("score_share5") or 0) for r in longs]) if longs else 0.0
    )

    atoms = {
        "ar<med": lambda r: float(r["ar"]) < ar_med,
        "ar<p25": lambda r: float(r["ar"]) < _pct([float(x["ar"]) for x in longs], 0.25),
        "ar>=p75": lambda r: float(r["ar"]) >= _pct([float(x["ar"]) for x in longs], 0.75),
        "vol<med": lambda r: float(r["vol"]) < vol_med,
        "vol<p25": lambda r: float(r["vol"]) < _pct([float(x["vol"]) for x in longs], 0.25),
        "turn<med": lambda r: float(r["turn_abs"]) < turn_med,
        "share<med": lambda r: float(r.get("score_share5") or 0) < share_med,
        "share<0.15": lambda r: float(r.get("score_share5") or 0) < 0.15,
        "ar_vs_max<0.7": lambda r: float(r.get("ar_vs_max") or 1) < 0.7,
        "ar_vs_max<0.5": lambda r: float(r.get("ar_vs_max") or 1) < 0.5,
        "bj_h==0": lambda r: int(r.get("bj_h") or -1) == 0,
        "bj_h==1": lambda r: int(r.get("bj_h") or -1) == 1,
        "pool_rank==0": lambda r: int(r.get("pool_rank") or -1) == 0,
        "pool_rank>=2": lambda r: int(r.get("pool_rank") or -1) >= 2,
    }
    single = [_screen(n, dead, trail_w, p) for n, p in atoms.items()]
    single.sort(key=lambda x: -x["net_if_skip"])

    combos: list[dict] = []
    names = list(atoms.keys())
    for r in (2, 3):
        for ns in combinations(names, r):
            preds = [atoms[n] for n in ns]

            def pred(row, _ps=preds):
                return all(p(row) for p in _ps)

            s = _screen("+".join(ns), dead, trail_w, pred)
            if s["catch_losers_n"] >= 8 and s["false_skip_n"] >= 5:
                combos.append(s)
    combos.sort(key=lambda x: -x["net_if_skip"])

    by_reason = {}
    for r in dead:
        k = str(r.get("reason") or "?")
        by_reason.setdefault(k, {"n": 0, "pnl": 0.0})
        by_reason[k]["n"] += 1
        by_reason[k]["pnl"] += float(r["pnl"])
    for k in by_reason:
        by_reason[k]["pnl"] = round(by_reason[k]["pnl"], 1)

    payload = {
        "note": (
            "sm08L 多头：持仓≥2h 且 1H 路径峰值<1% 的亏单 vs 持仓≥2h 的追踪赢单。"
            "峰值用持仓期 1H 高低近似（开仓当小时含开仓前影线，略宽）。"
            "入场特征分不开则不宜再叠简单过滤。"
        ),
        "peak_cap": PEAK_CAP,
        "hold_min_h": HOLD_MIN_H,
        "n_long_enriched": len(longs),
        "dead_long": {
            "n": len(dead),
            "pnl": round(sum(r["pnl"] for r in dead), 1),
            "by_reason": by_reason,
        },
        "trail_long_hold2h": {
            "n": len(trail_w),
            "pnl": round(sum(r["pnl"] for r in trail_w), 1),
            "n_peak_ge_3pct": len(trail_armed),
        },
        "feature_contrast_dead_vs_trail": contrast(dead, trail_w),
        "screens_single": single[:20],
        "screens_combo_top": combos[:25],
        "best_net_if_skip": (combos[0] if combos else (single[0] if single else None)),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    print("top single screens:", flush=True)
    for s in single[:8]:
        print(
            f"  {s['rule']} catch={s['catch_losers_n']}({s['catch_losers_pnl']}) "
            f"false={s['false_skip_n']}({s['false_skip_pnl']}) "
            f"net={s['net_if_skip']} prec={s['precision_n']}",
            flush=True,
        )
    print("top combos:", flush=True)
    for s in combos[:8]:
        print(
            f"  {s['rule']} catch={s['catch_losers_n']}({s['catch_losers_pnl']}) "
            f"false={s['false_skip_n']}({s['false_skip_pnl']}) "
            f"net={s['net_if_skip']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
