# -*- coding: utf-8 -*-
"""Fill bare+carry+h1div jan–sep26 (unfiltered board) then loser-feature diag.

workers=min(jobs, 6). Analysis only — does not change D baseline/recommend.
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from statistics import median

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
import retest_F_live_now as bt  # noqa: E402
from _bt_diag_bj01_double_skip_features import _enrich_trades  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_c1h1_bare"
OUT = FLOW / "F_diag_bj01_bare_loser_features_jan_sep26.json"
MAX_WORKERS = 6
MONTHS = [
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


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "bj01_thin_mode": "",
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "bj01_skip_h1_after_h0_long_div": True,
            "keep_trades": True,
            "stop_at_min_eq": False,
            "bj01_log_picks": False,
        }
    )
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


def _analyze(all_trades: list[dict], maps) -> dict:
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.02, max_abs_ret=0.0)
    rows = _enrich_trades(maps, all_trades, "jan_sep26")
    losers = [r for r in rows if float(r["pnl"]) < 0]
    winners = [r for r in rows if float(r["pnl"]) >= 0]
    feat_keys = [
        "ar",
        "turn_abs",
        "score",
        "vol",
        "vol_log",
        "pool_rank",
        "vol_rank",
        "score_share5",
        "ar_vs_med",
        "ar_vs_max",
        "turn_vs_med",
        "hold_h",
    ]

    def contrast(key: str) -> dict:
        return {
            "loser": _summ([float(r[key]) for r in losers if r.get(key) is not None]),
            "winner": _summ([float(r[key]) for r in winners if r.get(key) is not None]),
        }

    by_rank: dict[str, list] = defaultdict(lambda: [0, 0.0, 0])
    for r in rows:
        k = f"r{int(r['pool_rank'])}"
        by_rank[k][0] += 1
        by_rank[k][1] += float(r["pnl"])
        by_rank[k][2] += int(float(r["pnl"]) < 0)

    def by_cat(group: list[dict], key: str) -> dict:
        d: dict[str, list] = defaultdict(lambda: [0, 0.0])
        for r in group:
            kk = str(r.get(key) or "?")
            d[kk][0] += 1
            d[kk][1] += float(r["pnl"])
        return {
            k: {"n": v[0], "pnl": round(v[1], 1)}
            for k, v in sorted(d.items(), key=lambda x: x[1][1])
        }

    def by_month(group: list[dict]) -> dict:
        d: dict[str, list] = defaultdict(lambda: [0, 0.0])
        for r in group:
            day = str(r.get("day") or "")
            m = day[:7] if len(day) >= 7 else "?"
            d[m][0] += 1
            d[m][1] += float(r["pnl"])
        return {
            k: {"n": v[0], "pnl": round(v[1], 1)}
            for k, v in sorted(d.items())
        }

    vols = [float(r["vol"]) for r in rows if r.get("vol")]
    vol_med = median(vols) if vols else 0.0
    ar_med = median([float(r["ar"]) for r in rows]) if rows else 0.0

    def screen(name: str, pred) -> dict:
        tb = [r for r in losers if pred(r)]
        fs = [r for r in winners if pred(r)]
        return {
            "rule": name,
            "catch_losers_n": len(tb),
            "catch_losers_pnl": round(sum(r["pnl"] for r in tb), 1),
            "false_skip_n": len(fs),
            "false_skip_pnl": round(sum(r["pnl"] for r in fs), 1),
            "net_if_skip": round(-sum(r["pnl"] for r in tb) - sum(r["pnl"] for r in fs), 1),
        }

    screens = [
        screen("pool_rank==0", lambda r: int(r["pool_rank"]) == 0),
        screen("pool_rank<=1", lambda r: int(r["pool_rank"]) <= 1),
        screen("pool_rank==1", lambda r: int(r["pool_rank"]) == 1),
        screen("pool_rank>=2", lambda r: int(r["pool_rank"]) >= 2),
        screen("ar>=0.15", lambda r: float(r["ar"]) >= 0.15),
        screen("ar>=0.10", lambda r: float(r["ar"]) >= 0.10),
        screen("ar<0.05", lambda r: float(r["ar"]) < 0.05),
        screen("ar<med", lambda r: float(r["ar"]) < ar_med),
        screen("vol<med", lambda r: float(r["vol"]) < vol_med),
        screen("vol_rank>=10", lambda r: int(r["vol_rank"]) >= 10),
        screen("vol_rank>=20", lambda r: int(r["vol_rank"]) >= 20),
        screen("score_share5<0.15", lambda r: float(r.get("score_share5") or 0) < 0.15),
        screen("turn_abs<0.01", lambda r: float(r["turn_abs"]) < 0.01),
        screen("long", lambda r: str(r["side"]) == "long"),
        screen("short", lambda r: str(r["side"]) == "short"),
        screen("bj_h==0", lambda r: int(r.get("bj_h") or -1) == 0),
        screen("bj_h==1", lambda r: int(r.get("bj_h") or -1) == 1),
        screen("exit sl", lambda r: str(r["reason"]) == "sl"),
        screen("exit div", lambda r: str(r["reason"]) == "div_exit"),
        screen("exit carry", lambda r: str(r["reason"]) == "bj_carry_1h_flat"),
        screen("hold>=2h", lambda r: float(r.get("hold_h") or 0) >= 2),
        screen("hold<0.5h", lambda r: float(r.get("hold_h") or 0) < 0.5),
    ]

    worst = sorted(losers, key=lambda r: r["pnl"])[:30]
    return {
        "n_trades_raw": len(all_trades),
        "n_enriched": len(rows),
        "n_losers": len(losers),
        "n_winners": len(winners),
        "pnl_losers": round(sum(r["pnl"] for r in losers), 1),
        "pnl_winners": round(sum(r["pnl"] for r in winners), 1),
        "vol_med": round(vol_med, 0),
        "ar_med": round(ar_med, 4),
        "loser_by_reason": by_cat(losers, "reason"),
        "loser_by_side": by_cat(losers, "side"),
        "loser_by_month": by_month(losers),
        "winner_by_month": by_month(winners),
        "feature_contrast": {k: contrast(k) for k in feat_keys},
        "pool_rank_ladder": {
            k: {
                "n": v[0],
                "pnl": round(v[1], 1),
                "n_loss": v[2],
                "wr": round(1 - v[2] / max(1, v[0]), 3),
            }
            for k, v in sorted(by_rank.items(), key=lambda x: int(x[0][1:]))
        },
        "skip_screens_net": sorted(screens, key=lambda x: -x["net_if_skip"]),
        "worst_losers": [
            {
                "day": r.get("day"),
                "inst": r["inst"],
                "side": r["side"],
                "reason": r["reason"],
                "pnl": round(r["pnl"], 1),
                "ar": round(r["ar"], 4),
                "turn": round(r["turn"], 4),
                "vol": round(r["vol"], 0),
                "pool_rank": r["pool_rank"],
                "vol_rank": r["vol_rank"],
                "hold_h": r.get("hold_h"),
                "bj_h": r.get("bj_h"),
            }
            for r in worst
        ],
    }


def main() -> None:
    months = [
        m.strip()
        for m in os.environ.get("BT_MONTHS", ",".join(MONTHS)).split(",")
        if m.strip()
    ]
    ov = _ov()
    jobs = [(TAG, "A", lab, dict(ov), "1m") for lab in months]
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    wins = [ovn._win(lab) for lab in months]
    keep_ms = min(ovn._ms(w[1]) for w in wins)
    last_ms = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers} stack=bare+carry+h1div", flush=True)

    # reuse existing sep trades if present; re-run missing / force all
    force = os.environ.get("BT_FORCE", "0") == "1"
    need = []
    for lab in months:
        tp = FLOW / f"F_trades_{TAG}_{lab}.json"
        if force or (not tp.exists()):
            need.append(lab)
        else:
            print(f"reuse trades {lab}", flush=True)

    if need:
        need_jobs = [(TAG, "A", lab, dict(ov), "1m") for lab in need]
        w2 = max(1, min(MAX_WORKERS, len(need_jobs)))
        print(f"fill missing jobs={len(need_jobs)} workers={w2} {need}", flush=True)
        for lab in need:
            for p in (
                FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
                FLOW / f"F_trades_{TAG}_{lab}.json",
            ):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
        with ProcessPoolExecutor(
            max_workers=w2,
            initializer=ovn._init,
            initargs=(keep_ms, last_ms),
        ) as ex:
            futs = {ex.submit(ovn._run_one, j): j[2] for j in need_jobs}
            for fut in as_completed(futs):
                lab = futs[fut]
                r = fut.result() or {}
                print(
                    f"DONE {lab} eq={r.get('equity_end')} err={r.get('error')} "
                    f"ent={r.get('n_enter')}",
                    flush=True,
                )

    all_trades: list[dict] = []
    month_eq: dict[str, float] = {}
    for lab in months:
        tp = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not tp.exists():
            print(f"MISSING trades {lab}", flush=True)
            continue
        ts = json.loads(tp.read_text(encoding="utf-8"))
        all_trades.extend(ts)
        dp = FLOW / f"F_overnight_{TAG}_{lab}_daily.csv"
        if dp.exists():
            import csv

            last = None
            with dp.open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    last = row
            if last:
                month_eq[lab] = round(float(last["已实现权益"]), 1)

    print(f"load panel for enrich n_trades={len(all_trades)}…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    diag = _analyze(all_trades, maps)
    payload = {
        "note": (
            "UNFILTERED board jan–sep26: bare+carry+h1div trades; "
            "features from full side-pool. Analysis only (baseline remains mild_thin+c1h1)."
        ),
        "tag": TAG,
        "months": months,
        "month_eq": month_eq,
        **diag,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("month_eq", month_eq, flush=True)
    print(
        f"enriched={diag['n_enriched']} losers={diag['n_losers']} "
        f"L={diag['pnl_losers']} W={diag['pnl_winners']}",
        flush=True,
    )
    print("contrast p50 L/W:", flush=True)
    for k, v in diag["feature_contrast"].items():
        print(f"  {k}: {v['loser'].get('p50')} / {v['winner'].get('p50')}", flush=True)
    print("pool_rank ladder:", flush=True)
    for k, v in list(diag["pool_rank_ladder"].items())[:8]:
        print(f"  {k}: n={v['n']} pnl={v['pnl']} wr={v['wr']}", flush=True)
    print("top entry screens:", flush=True)
    n = 0
    for s in diag["skip_screens_net"]:
        if s["rule"].startswith("exit ") or s["rule"].startswith("hold"):
            continue
        print(s, flush=True)
        n += 1
        if n >= 12:
            break
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
