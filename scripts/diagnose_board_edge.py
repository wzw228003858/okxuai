#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Find win/loss commonalities on BJ board strategies, kick losers, retest.

Uses cached 1H panel from prior board_bj_hour run. Backtest only.
"""
from __future__ import annotations

import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import backtest_midnight_board as base  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "diagnose_board_edge.json"
REC = ROOT / "runs" / "recommend_board_edge.json"
BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
LEVER = 2.0
FEE = base.FEE
MIN_DAY = 8_000_000.0

MEME = {
    "PEPE", "BONK", "SHIB", "DOGE", "FLOKI", "MEME", "BOME", "NEIRO",
    "HMSTR", "SATS", "PENGU", "PUMP", "MEW", "TURBO", "NOT", "PEOPLE",
}


def load_panel(max_names: int = 28) -> dict[str, list[list[str]]]:
    prev = ROOT / "runs" / "backtest_board_bj_hour.json"
    uni = []
    if prev.exists():
        uni = json.loads(prev.read_text(encoding="utf-8")).get("universe") or []
    panel = {}
    for inst in uni:
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= 3000:
            panel[inst] = rows
        if len(panel) >= max_names:
            break
    return panel


def leg_pnl(o, h, l, c, side: str, margin: float) -> float:
    notional = margin * LEVER
    fees = notional * FEE * 2
    if side == "buy":
        ret = (c - o) / o
    else:
        ret = (o - c) / o
    ret = max(-0.25, min(0.25, ret))
    return notional * ret - fees


def dump_trades(snaps: list[bj.Snap], kind: str, top_n: int) -> list[dict]:
    rows = []
    for s in snaps:
        legs = bj.pick_sides(s, kind, top_n)
        if not legs:
            continue
        btc_r = s.rets.get("BTC-USDT-SWAP")
        eth_r = s.rets.get("ETH-USDT-SWAP")
        dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
        rets = list(s.rets.values())
        disp = max(rets) - min(rets) if rets else 0.0
        margin = EQ0 / len(legs)
        day_pnl = 0.0
        leg_rows = []
        for inst, side in legs:
            if inst not in s.px:
                continue
            pnl = leg_pnl(s.px[inst], s.hi[inst], s.lo[inst], s.exit_px[inst], side, margin)
            day_pnl += pnl
            base_sym = inst.split("-")[0]
            rank_ret = s.rets.get(inst, 0.0)
            leg_rows.append(
                {
                    "inst": inst,
                    "side": side,
                    "rank_ret": rank_ret,
                    "abs_rank_ret": abs(rank_ret),
                    "vol": s.vols.get(inst, 0.0),
                    "pnl": pnl,
                    "is_meme": base_sym in MEME,
                    "is_major": base_sym in {"BTC", "ETH", "SOL", "XRP", "ADA", "DOGE"},
                }
            )
        # vol percentile of traded names among eligible
        vols = sorted(s.vols.values())
        for lr in leg_rows:
            if vols:
                lr["vol_pct"] = sum(1 for v in vols if v <= lr["vol"]) / len(vols)
            else:
                lr["vol_pct"] = 0.5
        rows.append(
            {
                "ts": s.ts,
                "day": dt.strftime("%Y-%m-%d"),
                "weekday": dt.weekday(),  # 0=Mon
                "kind": kind,
                "top_n": top_n,
                "btc_ret": btc_r,
                "eth_ret": eth_r,
                "dispersion": disp,
                "n_elig": len(s.rets),
                "day_pnl": day_pnl,
                "win": day_pnl > 0,
                "legs": leg_rows,
                "avg_abs_rank": statistics.mean(lr["abs_rank_ret"] for lr in leg_rows) if leg_rows else 0,
                "avg_vol": statistics.mean(lr["vol"] for lr in leg_rows) if leg_rows else 0,
                "meme_frac": sum(1 for lr in leg_rows if lr["is_meme"]) / max(len(leg_rows), 1),
                "major_frac": sum(1 for lr in leg_rows if lr["is_major"]) / max(len(leg_rows), 1),
            }
        )
    return rows


def bucket_report(trades: list[dict], key_fn, label: str) -> list[dict]:
    buckets: dict[str, list[float]] = defaultdict(list)
    for t in trades:
        buckets[key_fn(t)].append(t["day_pnl"])
    out = []
    for k, pnls in buckets.items():
        n = len(pnls)
        wins = sum(1 for p in pnls if p > 0)
        out.append(
            {
                "bucket": k,
                "n": n,
                "win": round(wins / n * 100, 1) if n else 0,
                "avg": round(sum(pnls) / n, 2) if n else 0,
                "sum": round(sum(pnls), 2),
            }
        )
    out.sort(key=lambda x: x["avg"], reverse=True)
    print(f"\n-- {label} --", flush=True)
    for r in out:
        print(
            f"  {str(r['bucket']):22s} n={r['n']:3d} win={r['win']:5.1f}% "
            f"avg={r['avg']:8.2f} sum={r['sum']:9.1f}",
            flush=True,
        )
    return out


def propose_filters(trades: list[dict]) -> list[dict]:
    """Heuristic filters: keep buckets with avg>0 and n>=12; drop opposite."""
    proposals = []

    # abs rank ret
    for lo, hi, name in [
        (0.0, 0.05, "abs_ret<5%"),
        (0.05, 0.10, "abs_ret_5_10"),
        (0.10, 0.20, "abs_ret_10_20"),
        (0.20, 9.0, "abs_ret>=20%"),
    ]:
        sub = [t for t in trades if lo <= t["avg_abs_rank"] < hi]
        if len(sub) >= 10:
            avg = sum(t["day_pnl"] for t in sub) / len(sub)
            proposals.append({"name": name, "avg": avg, "n": len(sub), "keep_if_avg_pos": avg > 0})

    # btc regime
    for name, fn in [
        ("btc_up", lambda t: (t["btc_ret"] or 0) > 0.01),
        ("btc_flat", lambda t: abs(t["btc_ret"] or 0) <= 0.01),
        ("btc_down", lambda t: (t["btc_ret"] or 0) < -0.01),
    ]:
        sub = [t for t in trades if fn(t)]
        if len(sub) >= 10:
            avg = sum(t["day_pnl"] for t in sub) / len(sub)
            proposals.append({"name": name, "avg": avg, "n": len(sub), "keep_if_avg_pos": avg > 0})

    # weekday: weekend vs weekday
    for name, fn in [
        ("weekend", lambda t: t["weekday"] >= 5),
        ("weekday", lambda t: t["weekday"] < 5),
    ]:
        sub = [t for t in trades if fn(t)]
        if len(sub) >= 8:
            avg = sum(t["day_pnl"] for t in sub) / len(sub)
            proposals.append({"name": name, "avg": avg, "n": len(sub), "keep_if_avg_pos": avg > 0})

    # meme frac
    for name, fn in [
        ("meme_heavy", lambda t: t["meme_frac"] >= 0.5),
        ("meme_light", lambda t: t["meme_frac"] < 0.5),
    ]:
        sub = [t for t in trades if fn(t)]
        if len(sub) >= 10:
            avg = sum(t["day_pnl"] for t in sub) / len(sub)
            proposals.append({"name": name, "avg": avg, "n": len(sub), "keep_if_avg_pos": avg > 0})

    # dispersion
    for lo, hi, name in [
        (0.0, 0.08, "disp<8%"),
        (0.08, 0.15, "disp_8_15"),
        (0.15, 9.0, "disp>=15%"),
    ]:
        sub = [t for t in trades if lo <= t["dispersion"] < hi]
        if len(sub) >= 10:
            avg = sum(t["day_pnl"] for t in sub) / len(sub)
            proposals.append({"name": name, "avg": avg, "n": len(sub), "keep_if_avg_pos": avg > 0})

    # volume of board names
    for lo, hi, name in [
        (0.0, 20e6, "vol<20m"),
        (20e6, 50e6, "vol_20_50m"),
        (50e6, 1e15, "vol>=50m"),
    ]:
        sub = [t for t in trades if lo <= t["avg_vol"] < hi]
        if len(sub) >= 10:
            avg = sum(t["day_pnl"] for t in sub) / len(sub)
            proposals.append({"name": name, "avg": avg, "n": len(sub), "keep_if_avg_pos": avg > 0})

    return proposals


def apply_gate(t: dict, gates: dict) -> bool:
    """Return True if trade kept."""
    if gates.get("skip_weekend") and t["weekday"] >= 5:
        return False
    if gates.get("skip_weekday") and t["weekday"] < 5:
        return False
    if gates.get("require_btc_down") and not ((t["btc_ret"] or 0) < -0.01):
        return False
    if gates.get("require_btc_up") and not ((t["btc_ret"] or 0) > 0.01):
        return False
    if gates.get("require_btc_flat") and not (abs(t["btc_ret"] or 0) <= 0.01):
        return False
    if gates.get("skip_btc_up") and (t["btc_ret"] or 0) > 0.01:
        return False
    if gates.get("skip_btc_down") and (t["btc_ret"] or 0) < -0.01:
        return False
    if gates.get("min_abs_ret") is not None and t["avg_abs_rank"] < gates["min_abs_ret"]:
        return False
    if gates.get("max_abs_ret") is not None and t["avg_abs_rank"] >= gates["max_abs_ret"]:
        return False
    if gates.get("min_disp") is not None and t["dispersion"] < gates["min_disp"]:
        return False
    if gates.get("max_disp") is not None and t["dispersion"] >= gates["max_disp"]:
        return False
    if gates.get("skip_meme_heavy") and t["meme_frac"] >= 0.5:
        return False
    if gates.get("require_meme_heavy") and t["meme_frac"] < 0.5:
        return False
    if gates.get("min_avg_vol") is not None and t["avg_vol"] < gates["min_avg_vol"]:
        return False
    if gates.get("max_avg_vol") is not None and t["avg_vol"] >= gates["max_avg_vol"]:
        return False
    return True


def run_gated(trades: list[dict], gates: dict) -> dict:
    eq = EQ0
    peak = eq
    max_dd = 0.0
    n = wins = 0
    skipped = 0
    for t in trades:
        if not apply_gate(t, gates):
            skipped += 1
            continue
        eq += t["day_pnl"]
        n += 1
        wins += int(t["day_pnl"] > 0)
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
    return {
        "n": n,
        "skipped": skipped,
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - EQ0, 2),
        "ret_pct": round((eq - EQ0) / EQ0 * 100, 2),
        "dd": round(max_dd, 2),
        "equity1": round(eq, 2),
        "per_day": round(n / max(len(trades), 1), 2),
    }


def window_trades(trades: list[dict], days: int) -> list[dict]:
    return trades if days >= len(trades) else trades[-days:]


def segs(trades: list[dict], gates: dict, n_seg: int = 6) -> dict:
    out = []
    goods = 0
    for s in range(n_seg):
        lo, hi = s * 30, (s + 1) * 30
        if hi > len(trades):
            break
        chunk = trades[-hi:] if lo == 0 else trades[-hi:-lo]
        r = run_gated(chunk, gates)
        out.append(r["pnl"])
        goods += int(r["pnl"] > 0)
    return {"green_segs": f"{goods}/{len(out)}", "seg_pnls": out}


def main() -> int:
    panel = load_panel()
    print(f"panel={len(panel)}", flush=True)
    report = {"panel_n": len(panel), "hours": {}, "filters_tested": [], "retest": []}

    # Focus on the two families that showed paper edge / interest
    targets = [
        ("crush_short_lose", 3),
        ("crush_short_lose", 1),
        ("fade_short_gain", 3),
        ("fade_short_gain", 5),
        ("ls_longgain_shortlose", 5),
    ]

    for hour in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=hour, min_day_vol=MIN_DAY)
        print(f"\n======== BJ {hour:02d}:00 snaps={len(snaps)} ========", flush=True)
        hour_block = {}
        for kind, top_n in targets:
            trades = dump_trades(snaps, kind, top_n)
            if len(trades) < 40:
                continue
            base_r = run_gated(trades, {})
            print(f"\n### {kind} n={top_n} baseline {base_r}", flush=True)

            buckets = {
                "abs_ret": bucket_report(
                    trades,
                    lambda t: (
                        "<5%"
                        if t["avg_abs_rank"] < 0.05
                        else "5-10%"
                        if t["avg_abs_rank"] < 0.10
                        else "10-20%"
                        if t["avg_abs_rank"] < 0.20
                        else ">=20%"
                    ),
                    f"{kind}/{top_n} abs_rank_ret",
                ),
                "btc": bucket_report(
                    trades,
                    lambda t: (
                        "btc_up"
                        if (t["btc_ret"] or 0) > 0.01
                        else "btc_down"
                        if (t["btc_ret"] or 0) < -0.01
                        else "btc_flat"
                    ),
                    f"{kind}/{top_n} btc_regime",
                ),
                "weekday": bucket_report(
                    trades,
                    lambda t: "weekend" if t["weekday"] >= 5 else "weekday",
                    f"{kind}/{top_n} session",
                ),
                "meme": bucket_report(
                    trades,
                    lambda t: "meme_heavy" if t["meme_frac"] >= 0.5 else "meme_light",
                    f"{kind}/{top_n} meme",
                ),
                "disp": bucket_report(
                    trades,
                    lambda t: (
                        "<8%"
                        if t["dispersion"] < 0.08
                        else "8-15%"
                        if t["dispersion"] < 0.15
                        else ">=15%"
                    ),
                    f"{kind}/{top_n} dispersion",
                ),
                "vol": bucket_report(
                    trades,
                    lambda t: (
                        "<20m"
                        if t["avg_vol"] < 20e6
                        else "20-50m"
                        if t["avg_vol"] < 50e6
                        else ">=50m"
                    ),
                    f"{kind}/{top_n} avg_vol",
                ),
            }

            # Build candidate gate sets from losing buckets (kick) / winning buckets (keep)
            cand_gates = []
            # from abs ret
            abs_map = {b["bucket"]: b for b in buckets["abs_ret"]}
            if abs_map.get("<5%", {}).get("avg", 0) < 0:
                cand_gates.append(("kick_small_move", {"min_abs_ret": 0.05}))
            if abs_map.get(">=20%", {}).get("avg", 0) < 0:
                cand_gates.append(("kick_huge_move", {"max_abs_ret": 0.20}))
            # btc
            btc_map = {b["bucket"]: b for b in buckets["btc"]}
            if btc_map.get("btc_up", {}).get("avg", 0) < 0 and btc_map.get("btc_down", {}).get("avg", 0) > 0:
                cand_gates.append(("only_btc_down", {"require_btc_down": True}))
            if btc_map.get("btc_down", {}).get("avg", 0) < 0 and btc_map.get("btc_up", {}).get("avg", 0) > 0:
                cand_gates.append(("only_btc_up", {"require_btc_up": True}))
            if btc_map.get("btc_up", {}).get("avg", 0) < 0:
                cand_gates.append(("skip_btc_up", {"skip_btc_up": True}))
            if btc_map.get("btc_down", {}).get("avg", 0) < 0:
                cand_gates.append(("skip_btc_down", {"skip_btc_down": True}))
            # weekend
            wd = {b["bucket"]: b for b in buckets["weekday"]}
            if wd.get("weekend", {}).get("avg", 0) < 0 <= wd.get("weekday", {}).get("avg", -1):
                cand_gates.append(("skip_weekend", {"skip_weekend": True}))
            if wd.get("weekday", {}).get("avg", 0) < 0 <= wd.get("weekend", {}).get("avg", -1):
                cand_gates.append(("only_weekend", {"skip_weekday": True}))
            # meme
            mm = {b["bucket"]: b for b in buckets["meme"]}
            if mm.get("meme_heavy", {}).get("avg", 0) < 0 <= mm.get("meme_light", {}).get("avg", -1):
                cand_gates.append(("skip_meme_heavy", {"skip_meme_heavy": True}))
            if mm.get("meme_light", {}).get("avg", 0) < 0 <= mm.get("meme_heavy", {}).get("avg", -1):
                cand_gates.append(("require_meme_heavy", {"require_meme_heavy": True}))
            # dispersion
            dm = {b["bucket"]: b for b in buckets["disp"]}
            if dm.get("<8%", {}).get("avg", 0) < 0:
                cand_gates.append(("min_disp_8", {"min_disp": 0.08}))
            if dm.get(">=15%", {}).get("avg", 0) < 0:
                cand_gates.append(("max_disp_15", {"max_disp": 0.15}))
            # vol
            vm = {b["bucket"]: b for b in buckets["vol"]}
            if vm.get("<20m", {}).get("avg", 0) < 0:
                cand_gates.append(("min_vol_20m", {"min_avg_vol": 20e6}))
            if vm.get(">=50m", {}).get("avg", 0) < 0:
                cand_gates.append(("max_vol_50m", {"max_avg_vol": 50e6}))

            # also combine top improving singles
            combos = list(cand_gates)
            # pairwise a few
            for i in range(len(cand_gates)):
                for j in range(i + 1, min(i + 3, len(cand_gates))):
                    n1, g1 = cand_gates[i]
                    n2, g2 = cand_gates[j]
                    g = {**g1, **g2}
                    combos.append((f"{n1}+{n2}", g))

            scored = []
            for name, gates in combos:
                # multi-window
                wins = {}
                ok = True
                for d in (30, 60, 90, 180):
                    r = run_gated(window_trades(trades, d), gates)
                    wins[f"{d}d"] = r
                    if d in (60, 180) and r["pnl"] <= 0:
                        ok = False
                # prefer beat baseline 180 and lower dd
                b180 = wins.get("180d", {})
                base180 = run_gated(window_trades(trades, 180), {})
                score = b180.get("pnl", -1e9) - 1.5 * b180.get("dd", 100)
                if b180.get("pnl", 0) > base180.get("pnl", 0):
                    score += 50
                if ok:
                    score += 80
                scored.append(
                    {
                        "filter": name,
                        "gates": gates,
                        "green_long": ok,
                        "windows": wins,
                        "segments": segs(trades, gates),
                        "score": round(score, 2),
                        "baseline_180": base180,
                    }
                )

            scored.sort(key=lambda x: x["score"], reverse=True)
            print("\nTop filters:", flush=True)
            for s in scored[:8]:
                w = s["windows"].get("180d", {})
                print(
                    f"  {s['filter'][:40]:40s} 180={w.get('pnl')} dd={w.get('dd')} "
                    f"win={w.get('win')} n={w.get('n')} skip={w.get('skipped')} "
                    f"gL={s['green_long']} segs={s['segments']['green_segs']}",
                    flush=True,
                )

            hour_block[f"{kind}_n{top_n}"] = {
                "baseline": base_r,
                "buckets": buckets,
                "top_filters": scored[:10],
                "best_filter": scored[0] if scored else None,
            }
            for s in scored[:5]:
                report["retest"].append(
                    {
                        "bj_hour": hour,
                        "kind": kind,
                        "top_n": top_n,
                        **s,
                    }
                )

        report["hours"][str(hour)] = hour_block

    # global best among retests: green_long + best score, dd capped preference
    ranked = sorted(
        report["retest"],
        key=lambda x: (
            1 if x.get("green_long") else 0,
            x.get("score", -1e9),
            -x.get("windows", {}).get("180d", {}).get("dd", 99),
        ),
        reverse=True,
    )
    best = ranked[0] if ranked else None
    # also pick best with dd180 < 40 if any
    stable = [
        x
        for x in ranked
        if x.get("green_long")
        and x.get("windows", {}).get("180d", {}).get("dd", 99) < 40
        and x.get("windows", {}).get("180d", {}).get("pnl", -1) > 0
    ]

    rec = {
        "name": "board_edge_filter_retest",
        "live": False,
        "question": "找出赢利点/踢出亏损点后重测",
        "best_overall": best,
        "best_stable_dd40": stable[0] if stable else None,
        "commons_note": [],
        "detail": str(OUT),
    }

    # distill commons from best few green_long
    gate_counts: dict[str, int] = defaultdict(int)
    for x in ranked[:20]:
        if not x.get("green_long"):
            continue
        for k, v in (x.get("gates") or {}).items():
            gate_counts[f"{k}={v}"] += 1
    rec["frequent_gates_in_green"] = dict(sorted(gate_counts.items(), key=lambda kv: -kv[1])[:12])

    if stable:
        rec["verdict"] = "found_filtered_edge"
        rec["commons_note"] = [
            "过滤后存在 60+180 双绿且 180dd<40 的配置",
            f"示例: BJ{stable[0]['bj_hour']:02d}:00 {stable[0]['kind']} n={stable[0]['top_n']} filters={stable[0]['filter']}",
        ]
    elif best and best.get("green_long"):
        rec["verdict"] = "filtered_improves_but_dd_high"
        rec["commons_note"] = [
            "过滤能改善纸面，但回撤仍偏高",
            f"最佳: BJ{best['bj_hour']:02d}:00 {best['kind']} n={best['top_n']} {best['filter']}",
        ]
    else:
        rec["verdict"] = "no_robust_filter"

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== VERDICT ===", rec["verdict"], flush=True)
    if stable:
        s = stable[0]
        print("STABLE", s["bj_hour"], s["kind"], s["top_n"], s["filter"], s["gates"], flush=True)
        print("windows", s["windows"], flush=True)
        print("segments", s["segments"], flush=True)
    elif best:
        print("BEST", best["bj_hour"], best["kind"], best["top_n"], best["filter"], best["gates"], flush=True)
        print("windows", best.get("windows"), flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
