# -*- coding: utf-8 -*-
"""Diagnose WHY double head-skip helps: features of true-bad heads only.

Counterfactual = bare (no head skip) keep_trades.
Double-skip filters ≈ side-pool rank 0 and 1 (pool skip + enter skip).
True-bad = those ranks with pnl<0; false-skip = pnl>0 (must NOT drive the rule).

Probe only — no ledger/live change.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
import retest_F_live_now as bt  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_bj01_double_skip_features.json"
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
WORKERS = max(1, min(9, int(os.environ.get("BT_WORKERS") or 8)))
BJ01_MIN_ABS = 0.02
BJ01_TURN_THR = 0.0
BJ01_SCAN_N = 80
RANK_H = 6


def _bare_ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_skip_h1_after_h0_long_div": False,
            "keep_trades": True,
            "stop_at_min_eq": False,
        }
    )
    return ov


def _run_bare_jobs() -> None:
    jobs = []
    for lab in MONTHS:
        tag = "A_bj01_bare_feat"
        tp = FLOW / f"F_trades_{tag}_{lab}.json"
        if tp.exists() and str(os.environ.get("BT_FORCE_REFILL") or "") not in (
            "1",
            "true",
            "yes",
        ):
            print(f"keep trades {tag}/{lab}", flush=True)
            continue
        jobs.append((tag, "A", lab, _bare_ov(), "1m"))
    if not jobs:
        print("all bare trade dumps present", flush=True)
        return
    wins = [ovn._win(j[2]) for j in jobs]
    keep = min(ovn._ms(w[1]) for w in wins)
    last = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
    print(f"bare jobs={len(jobs)} workers={min(WORKERS, len(jobs))}", flush=True)
    t0 = time.perf_counter()
    with ProcessPoolExecutor(
        max_workers=min(WORKERS, len(jobs)),
        initializer=ovn._init,
        initargs=(keep, last),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            j = futs[fut]
            try:
                r = fut.result()
            except Exception as e:
                print(f"FAIL {j[0]}/{j[2]} {e}", flush=True)
                continue
            print(
                f"done {j[0]}/{j[2]} eq={r.get('equity_end')} err={r.get('error')}",
                flush=True,
            )
    print(f"bare runs done in {time.perf_counter() - t0:.0f}s", flush=True)


def _hour_open_ret(maps: dict, inst: str, hour_ts: int, lookback_h: int) -> float | None:
    m1 = maps.get(inst) or {}
    row = m1.get(int(hour_ts))
    row_ref = m1.get(int(hour_ts) - int(lookback_h) * bt.HOUR_MS)
    if not row or not row_ref:
        return None
    try:
        o = float(row[1])
        o_ref = float(row_ref[1])
    except Exception:
        return None
    if o <= 0 or o_ref <= 0:
        return None
    return o / o_ref - 1.0


def _prior_swing(maps: dict, inst: str, hour_ts: int, *, want_pump: bool) -> bool:
    m1 = maps.get(inst) or {}
    row_now = m1.get(int(hour_ts))
    if not row_now:
        return False
    try:
        o_now = float(row_now[1])
    except Exception:
        return False
    if o_now <= 0:
        return False
    rh = max(2, int(RANK_H))
    xs: list[float] = []
    for k in range(1, rh + 1):
        row = m1.get(int(hour_ts) - k * bt.HOUR_MS)
        if not row:
            continue
        try:
            o = float(row[1])
        except Exception:
            continue
        if o > 0:
            xs.append(o)
    if not xs:
        return False
    if want_pump:
        hi = max(xs)
        return hi / o_now - 1.0 >= BJ01_MIN_ABS - 1e-15
    lo = min(xs)
    return o_now / lo - 1.0 >= BJ01_MIN_ABS - 1e-15


def _bj01_pool(
    maps: dict, hour_ts: int, *, long_board: bool, entry_side: str
) -> list[dict]:
    side = "long" if str(entry_side).lower() == "long" else "short"
    board = bt.board_open_nh(
        maps,
        int(hour_ts),
        vol_idx=None,
        rank_h=RANK_H,
        min_board_vol=float(bt.GATES.get("min_vol") or 2e6),
    )
    rets = dict(board.get("rets") or {})
    vols = dict(board.get("vols") or {})
    if len(rets) < 8:
        return []
    vals = list(rets.values())
    disp = (max(vals) - min(vals)) if vals else 0.0
    min_disp = min(float(bt.GATES.get("min_disp") or 0.08), 0.04)
    if disp < min_disp:
        return []
    ordered = sorted(rets.items(), key=lambda x: x[1], reverse=bool(long_board))
    min_vol = float(bt.GATES.get("min_vol") or 2e6)
    max_abs = bt.eff_max_abs_ret(bt.GATES.get("max_abs_ret"))
    scored: list[dict] = []
    for inst, rr in ordered:
        try:
            rr_f = float(rr)
        except Exception:
            continue
        ar = abs(rr_f)
        if ar >= max_abs:
            continue
        if float(vols.get(inst) or 0) < min_vol:
            continue
        if long_board and rr_f <= 0:
            continue
        if (not long_board) and rr_f >= 0:
            continue
        if ar < BJ01_MIN_ABS:
            continue
        turn = _hour_open_ret(maps, inst, int(hour_ts), 1)
        if turn is None:
            continue
        if side == "short":
            if turn >= -BJ01_TURN_THR - 1e-15:
                continue
            if not _prior_swing(maps, inst, int(hour_ts), want_pump=True):
                continue
        else:
            if turn <= BJ01_TURN_THR + 1e-15:
                continue
            if not _prior_swing(maps, inst, int(hour_ts), want_pump=False):
                continue
        score = ar * (1.0 + abs(float(turn)))
        scored.append(
            {
                "inst": inst,
                "side": side,
                "rr": rr_f,
                "ar": ar,
                "turn": float(turn),
                "turn_abs": abs(float(turn)),
                "score": score,
                "vol": float(vols.get(inst) or 0),
                "disp": disp,
            }
        )
        if len(scored) >= BJ01_SCAN_N:
            break
    scored.sort(key=lambda x: x["score"], reverse=True)
    if not scored:
        return []
    scores = [x["score"] for x in scored]
    ars = [x["ar"] for x in scored]
    turns = [x["turn_abs"] for x in scored]
    vols_l = [x["vol"] for x in scored]
    sum5 = sum(scores[:5]) or 1.0
    med_ar = median(ars)
    max_ar = max(ars)
    for i, row in enumerate(scored):
        row["pool_rank"] = i
        row["score_share5"] = row["score"] / sum5
        row["score_vs_next"] = (
            (row["score"] / scores[i + 1]) if i + 1 < len(scores) and scores[i + 1] > 0 else None
        )
        row["score_vs_leader"] = (
            (row["score"] / scores[0]) if scores[0] > 0 else None
        )
        row["ar_vs_med"] = row["ar"] / med_ar if med_ar > 0 else None
        row["ar_vs_max"] = row["ar"] / max_ar if max_ar > 0 else None
        row["turn_vs_med"] = (
            row["turn_abs"] / median(turns) if median(turns) > 0 else None
        )
        # domination: leader much stronger than #2
        if i == 0 and len(scores) > 1 and scores[1] > 0:
            row["leader_dom"] = scores[0] / scores[1]
        else:
            row["leader_dom"] = None
        row["vol_log"] = math.log10(max(row["vol"], 1.0))
        row["vol_rank"] = sorted(range(len(vols_l)), key=lambda j: -vols_l[j]).index(i)
    return scored


def _enrich_trades(maps: dict, trades: list[dict], lab: str) -> list[dict]:
    out = []
    pool_cache: dict[tuple[int, str], list[dict]] = {}
    for t in trades:
        eb = str(t.get("entry_bj") or "")
        if not eb:
            continue
        try:
            dt = datetime.strptime(eb, "%Y-%m-%d %H:%M:%S").replace(tzinfo=bt.BJ)
        except Exception:
            continue
        hour_ts = int(dt.timestamp() * 1000)
        hour_ts = (hour_ts // bt.HOUR_MS) * bt.HOUR_MS
        bj_h = int(dt.strftime("%H"))
        if bj_h not in (0, 1):
            continue
        side = str(t.get("side") or "").lower()
        inst = str(t.get("inst") or "")
        key = (hour_ts, side)
        if key not in pool_cache:
            pool_cache[key] = _bj01_pool(
                maps,
                hour_ts,
                long_board=(side == "long"),
                entry_side=side,
            )
        pool = pool_cache[key]
        feat = None
        for row in pool:
            if row["inst"] == inst:
                feat = dict(row)
                break
        if feat is None:
            continue
        pnl = float(t.get("pnl") or 0)
        px = float(t.get("px_ret") or 0)
        feat.update(
            {
                "lab": lab,
                "day": t.get("day"),
                "entry_bj": eb,
                "exit_bj": t.get("exit_bj"),
                "reason": t.get("reason"),
                "pnl": pnl,
                "px_ret": px,
                "hold_h": t.get("hold_h"),
                "bj_h": bj_h,
                "win": pnl > 0,
                "double_skip_target": int(feat["pool_rank"]) <= 1,
            }
        )
        out.append(feat)
    return out


def _bucket_stats(rows: list[dict], keys: list[str]) -> dict:
    if not rows:
        return {"n": 0}
    out: dict = {"n": len(rows), "pnl_sum": round(sum(r["pnl"] for r in rows), 1)}
    for k in keys:
        xs = [float(r[k]) for r in rows if r.get(k) is not None]
        if not xs:
            out[k] = None
            continue
        xs.sort()
        out[k] = {
            "mean": round(sum(xs) / len(xs), 4),
            "p50": round(xs[len(xs) // 2], 4),
            "p75": round(xs[int(len(xs) * 0.75)], 4),
            "p90": round(xs[int(len(xs) * 0.90)], 4),
        }
    return out


def _sep_report(true_bad: list[dict], false_skip: list[dict], keys: list[str]) -> list[dict]:
    """Which features separate true-bad from false-skip (higher in true-bad)."""
    rows = []
    for k in keys:
        a = [float(r[k]) for r in true_bad if r.get(k) is not None]
        b = [float(r[k]) for r in false_skip if r.get(k) is not None]
        if len(a) < 8 or len(b) < 8:
            continue
        a.sort()
        b.sort()
        ma = sum(a) / len(a)
        mb = sum(b) / len(b)
        # lift: share of true-bad above false-skip median
        med_b = b[len(b) // 2]
        hit = sum(1 for x in a if x >= med_b) / len(a)
        # false-skip hit rate at same threshold (want low)
        fp = sum(1 for x in b if x >= med_b) / len(b)
        rows.append(
            {
                "feat": k,
                "true_bad_mean": round(ma, 4),
                "false_skip_mean": round(mb, 4),
                "mean_gap": round(ma - mb, 4),
                "true_bad_ge_false_med": round(hit, 3),
                "false_skip_ge_own_med": round(fp, 3),
                "sep_score": round(hit - fp, 3),
            }
        )
    rows.sort(key=lambda x: -abs(x["mean_gap"]))
    return rows


def _rule_scan(heads: list[dict]) -> list[dict]:
    """Candidate skip rules: maximize true-bad catch, minimize false-skip hit."""
    true_bad = [r for r in heads if not r["win"]]
    false_skip = [r for r in heads if r["win"]]
    rules = []

    def add(name: str, pred) -> None:
        tb = sum(1 for r in true_bad if pred(r))
        fs = sum(1 for r in false_skip if pred(r))
        n_tb, n_fs = len(true_bad), len(false_skip)
        if n_tb == 0:
            return
        catch = tb / n_tb
        fp = fs / n_fs if n_fs else 0.0
        # precision among skipped-by-rule
        hit = tb + fs
        prec = tb / hit if hit else 0.0
        # expected pnl saved approx = -sum pnl of true_bad caught + -sum pnl of false_skip caught
        saved = -sum(r["pnl"] for r in true_bad if pred(r))
        lost = sum(r["pnl"] for r in false_skip if pred(r))
        rules.append(
            {
                "rule": name,
                "catch_true_bad": round(catch, 3),
                "hit_false_skip": round(fp, 3),
                "precision": round(prec, 3),
                "n_catch_tb": tb,
                "n_hit_fs": fs,
                "pnl_avoided_tb": round(saved, 1),
                "pnl_missed_fs": round(lost, 1),
                "net_pnl_if_skip": round(saved - lost, 1),
            }
        )

    # always skip rank0 / rank<=1 (current double-skip proxy)
    add("rank0", lambda r: r["pool_rank"] == 0)
    add("rank<=1 (double proxy)", lambda r: r["pool_rank"] <= 1)
    add("rank==1 only", lambda r: r["pool_rank"] == 1)

    for thr in (0.08, 0.10, 0.12, 0.15, 0.20):
        add(f"ar>={thr}", lambda r, t=thr: r["ar"] >= t)
    for thr in (0.03, 0.05, 0.08, 0.10):
        add(f"turn_abs>={thr}", lambda r, t=thr: r["turn_abs"] >= t)
    for thr in (1.3, 1.5, 2.0, 2.5, 3.0):
        add(
            f"leader_dom>={thr} & rank0",
            lambda r, t=thr: r["pool_rank"] == 0 and (r.get("leader_dom") or 0) >= t,
        )
    for thr in (0.35, 0.40, 0.45, 0.50):
        add(f"score_share5>={thr}", lambda r, t=thr: r["score_share5"] >= t)
    for thr in (1.5, 2.0, 2.5, 3.0):
        add(f"ar_vs_med>={thr}", lambda r, t=thr: (r.get("ar_vs_med") or 0) >= t)

    # combo: extreme chase = high ar + strong turn (already extended into entry hour)
    for ar_t, turn_t in ((0.08, 0.03), (0.10, 0.03), (0.10, 0.05), (0.12, 0.05)):
        add(
            f"ar>={ar_t} & turn>={turn_t}",
            lambda r, a=ar_t, u=turn_t: r["ar"] >= a and r["turn_abs"] >= u,
        )
    # combo: leader domination on extreme ar
    for ar_t, dom_t in ((0.08, 1.5), (0.10, 1.5), (0.10, 2.0), (0.12, 1.5)):
        add(
            f"rank0 & ar>={ar_t} & dom>={dom_t}",
            lambda r, a=ar_t, d=dom_t: r["pool_rank"] == 0
            and r["ar"] >= a
            and (r.get("leader_dom") or 0) >= d,
        )
    # soft: only skip rank0 when chase features; keep rank1 unless also extreme
    add(
        "smart: rank0&(ar>=0.10|dom>=2|share>=0.45) else rank1&ar>=0.12",
        lambda r: (
            (
                r["pool_rank"] == 0
                and (
                    r["ar"] >= 0.10
                    or (r.get("leader_dom") or 0) >= 2.0
                    or r["score_share5"] >= 0.45
                )
            )
            or (r["pool_rank"] == 1 and r["ar"] >= 0.12)
        ),
    )
    add(
        "smart2: (ar>=0.10 & turn>=0.03) | (rank0 & dom>=2)",
        lambda r: (r["ar"] >= 0.10 and r["turn_abs"] >= 0.03)
        or (r["pool_rank"] == 0 and (r.get("leader_dom") or 0) >= 2.0),
    )
    add(
        "smart3: ar>=0.10 & (turn>=0.04 | share>=0.4 | dom>=1.8)",
        lambda r: r["ar"] >= 0.10
        and (
            r["turn_abs"] >= 0.04
            or r["score_share5"] >= 0.40
            or (r.get("leader_dom") or 0) >= 1.8
        ),
    )

    rules.sort(key=lambda x: (-x["net_pnl_if_skip"], -x["precision"]))
    return rules


def analyze() -> dict:
    # load maps covering all months
    wins = [ovn._win(lab) for lab in MONTHS]
    keep = min(ovn._ms(w[1]) for w in wins)
    last = max(ovn._ms(w[2]) for w in wins) - ovn.bt.HOUR_MS
    ovn._init(keep, last)
    maps = ovn._WORKER["maps"]
    # honor GATE vol used in CORE runs
    bt.GATES["min_vol"] = float(bt.GATES.get("min_vol") or 2e6)

    all_rows: list[dict] = []
    for lab in MONTHS:
        tp = FLOW / f"F_trades_A_bj01_bare_feat_{lab}.json"
        if not tp.exists():
            print(f"missing {tp}", flush=True)
            continue
        trades = json.loads(tp.read_text(encoding="utf-8"))
        rows = _enrich_trades(maps, trades, lab)
        all_rows.extend(rows)
        print(f"{lab}: trades={len(trades)} enriched={len(rows)}", flush=True)

    heads = [r for r in all_rows if r["double_skip_target"]]
    nonheads = [r for r in all_rows if not r["double_skip_target"]]
    true_bad = [r for r in heads if not r["win"]]
    false_skip = [r for r in heads if r["win"]]

    feat_keys = [
        "ar",
        "turn_abs",
        "score",
        "score_share5",
        "score_vs_next",
        "leader_dom",
        "ar_vs_med",
        "ar_vs_max",
        "turn_vs_med",
        "vol_log",
        "pool_rank",
    ]

    by_lab = {}
    for lab in MONTHS:
        h = [r for r in heads if r["lab"] == lab]
        if not h:
            continue
        by_lab[lab] = {
            "n_head": len(h),
            "n_true_bad": sum(1 for r in h if not r["win"]),
            "n_false_skip": sum(1 for r in h if r["win"]),
            "pnl_true_bad": round(sum(r["pnl"] for r in h if not r["win"]), 1),
            "pnl_false_skip": round(sum(r["pnl"] for r in h if r["win"]), 1),
            "net_head_pnl": round(sum(r["pnl"] for r in h), 1),
        }

    # reason mix for true-bad vs false-skip
    def reason_mix(rows: list[dict]) -> dict:
        bag = defaultdict(lambda: {"n": 0, "pnl": 0.0})
        for r in rows:
            k = f"{r.get('reason')}|{r.get('side')}"
            bag[k]["n"] += 1
            bag[k]["pnl"] += r["pnl"]
        return {
            k: {"n": v["n"], "pnl": round(v["pnl"], 1)}
            for k, v in sorted(bag.items(), key=lambda x: x[1]["pnl"])
        }

    payload = {
        "note": (
            "bare counterfactual; double-skip target ≈ side-pool rank0+1; "
            "true-bad=would lose if opened; false-skip=would win (not feature)"
        ),
        "n_enriched": len(all_rows),
        "n_heads": len(heads),
        "n_nonheads": len(nonheads),
        "head_winrate": round(sum(1 for r in heads if r["win"]) / len(heads), 3)
        if heads
        else None,
        "nonhead_winrate": round(
            sum(1 for r in nonheads if r["win"]) / len(nonheads), 3
        )
        if nonheads
        else None,
        "head_pnl": round(sum(r["pnl"] for r in heads), 1),
        "nonhead_pnl": round(sum(r["pnl"] for r in nonheads), 1),
        "true_bad": _bucket_stats(true_bad, feat_keys),
        "false_skip": _bucket_stats(false_skip, feat_keys),
        "nonhead_winners": _bucket_stats([r for r in nonheads if r["win"]], feat_keys),
        "nonhead_losers": _bucket_stats([r for r in nonheads if not r["win"]], feat_keys),
        "sep_true_bad_vs_false_skip": _sep_report(true_bad, false_skip, feat_keys),
        "rule_scan": _rule_scan(heads)[:25],
        "by_lab": by_lab,
        "true_bad_reasons": reason_mix(true_bad),
        "false_skip_reasons": reason_mix(false_skip),
        "examples_true_bad": [
            {
                "lab": r["lab"],
                "entry_bj": r["entry_bj"],
                "inst": r["inst"],
                "side": r["side"],
                "rank": r["pool_rank"],
                "ar": round(r["ar"], 4),
                "turn": round(r["turn"], 4),
                "dom": None if r.get("leader_dom") is None else round(r["leader_dom"], 3),
                "share5": round(r["score_share5"], 3),
                "reason": r["reason"],
                "pnl": round(r["pnl"], 1),
            }
            for r in sorted(true_bad, key=lambda x: x["pnl"])[:15]
        ],
        "examples_false_skip": [
            {
                "lab": r["lab"],
                "entry_bj": r["entry_bj"],
                "inst": r["inst"],
                "side": r["side"],
                "rank": r["pool_rank"],
                "ar": round(r["ar"], 4),
                "turn": round(r["turn"], 4),
                "dom": None if r.get("leader_dom") is None else round(r["leader_dom"], 3),
                "share5": round(r["score_share5"], 3),
                "reason": r["reason"],
                "pnl": round(r["pnl"], 1),
            }
            for r in sorted(false_skip, key=lambda x: -x["pnl"])[:15]
        ],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)
    return payload


def main() -> None:
    _run_bare_jobs()
    payload = analyze()
    print("\n=== SUMMARY ===", flush=True)
    print(
        "heads",
        payload["n_heads"],
        "WR",
        payload["head_winrate"],
        "pnl",
        payload["head_pnl"],
        "| nonheads",
        payload["n_nonheads"],
        "WR",
        payload["nonhead_winrate"],
        "pnl",
        payload["nonhead_pnl"],
        flush=True,
    )
    print("top sep features:", flush=True)
    for row in (payload.get("sep_true_bad_vs_false_skip") or [])[:8]:
        print(row, flush=True)
    print("top rules by net_pnl_if_skip:", flush=True)
    for row in (payload.get("rule_scan") or [])[:10]:
        print(row, flush=True)


if __name__ == "__main__":
    main()
