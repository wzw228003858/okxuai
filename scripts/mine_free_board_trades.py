#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""随意开单 → 挖赚钱/亏钱单共性 → 过滤后重测。Backtest only.

Generates many leg-level trades across board styles at BJ 00/01, mines
feature gates, keeps win patterns / kicks loss patterns, retests.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_board_edge as diag  # noqa: E402

OUT = ROOT / "runs" / "mine_free_board_trades.json"
REC = ROOT / "runs" / "recommend_free_trade_edge.json"
BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
LEVER = 3.0  # user wanted higher lever; mine at 3x
FEE = 0.0005
MIN_DAY = 8_000_000.0
MEME = diag.MEME


def leg_fwd_pnl(o, h, l, c, side: str, margin: float) -> tuple[float, float]:
    notional = margin * LEVER
    fees = notional * FEE * 2
    if side == "buy":
        ret = (c - o) / o
    else:
        ret = (o - c) / o
    ret = max(-0.25, min(0.25, ret))
    return notional * ret - fees, ret


def free_legs(snaps: list[bj.Snap], bj_hour: int) -> list[dict]:
    """很多种随意开法：涨跌榜多空、Top1/3/5、只多只空、主流/土狗。"""
    kinds = [
        ("mom_long_gain", "buy", "gainer"),
        ("fade_short_gain", "sell", "gainer"),
        ("bounce_long_lose", "buy", "loser"),
        ("crush_short_lose", "sell", "loser"),
    ]
    rows = []
    for s in snaps:
        items = sorted(s.rets.items(), key=lambda x: x[1], reverse=True)
        if len(items) < 6:
            continue
        dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
        btc = s.rets.get("BTC-USDT-SWAP")
        eth = s.rets.get("ETH-USDT-SWAP")
        rets = list(s.rets.values())
        disp = max(rets) - min(rets)
        gainers = [i for i, _ in items]
        losers = [i for i, _ in reversed(items)]
        # rank index maps
        rank_pos = {inst: i + 1 for i, (inst, _) in enumerate(items)}  # 1=top gainer

        for top_n in (1, 3, 5):
            for kind, side, which in kinds:
                pool = gainers[:top_n] if which == "gainer" else losers[:top_n]
                # equal margin among this recipe's legs only
                margin = EQ0 / max(len(pool), 1)
                for inst in pool:
                    if inst not in s.px:
                        continue
                    pnl, fwd = leg_fwd_pnl(
                        s.px[inst], s.hi[inst], s.lo[inst], s.exit_px[inst], side, margin
                    )
                    sym = inst.split("-")[0]
                    rr = s.rets[inst]
                    rows.append(
                        {
                            "ts": s.ts,
                            "day": dt.strftime("%Y-%m-%d"),
                            "bj_hour": bj_hour,
                            "weekday": dt.weekday(),
                            "kind": kind,
                            "top_n": top_n,
                            "inst": inst,
                            "side": side,
                            "rank_ret": rr,
                            "abs_rank_ret": abs(rr),
                            "rank_pos": rank_pos.get(inst, 99),
                            "vol": s.vols.get(inst, 0.0),
                            "btc_ret": btc,
                            "eth_ret": eth,
                            "dispersion": disp,
                            "n_elig": len(s.rets),
                            "is_meme": sym in MEME,
                            "is_major": sym in {"BTC", "ETH", "SOL", "XRP", "ADA", "DOGE"},
                            "pnl": pnl,
                            "fwd_ret": fwd,
                            "win": pnl > 0,
                        }
                    )
        # 额外：多空对冲腿（涨多+跌空）top3/5 — 分别记腿
        for top_n in (3, 5):
            pool = [(i, "buy") for i in gainers[:top_n]] + [(i, "sell") for i in losers[:top_n]]
            margin = EQ0 / max(len(pool), 1)
            for inst, side in pool:
                if inst not in s.px:
                    continue
                pnl, fwd = leg_fwd_pnl(
                    s.px[inst], s.hi[inst], s.lo[inst], s.exit_px[inst], side, margin
                )
                sym = inst.split("-")[0]
                rr = s.rets[inst]
                rows.append(
                    {
                        "ts": s.ts,
                        "day": dt.strftime("%Y-%m-%d"),
                        "bj_hour": bj_hour,
                        "weekday": dt.weekday(),
                        "kind": "ls_hedge",
                        "top_n": top_n,
                        "inst": inst,
                        "side": side,
                        "rank_ret": rr,
                        "abs_rank_ret": abs(rr),
                        "rank_pos": rank_pos.get(inst, 99),
                        "vol": s.vols.get(inst, 0.0),
                        "btc_ret": btc,
                        "eth_ret": eth,
                        "dispersion": disp,
                        "n_elig": len(s.rets),
                        "is_meme": sym in MEME,
                        "is_major": sym in {"BTC", "ETH", "SOL", "XRP", "ADA", "DOGE"},
                        "pnl": pnl,
                        "fwd_ret": fwd,
                        "win": pnl > 0,
                    }
                )
    return rows


def summarize(legs: list[dict]) -> dict:
    if not legs:
        return {"n": 0, "win": 0, "avg": 0, "sum": 0}
    n = len(legs)
    wins = sum(1 for x in legs if x["win"])
    s = sum(x["pnl"] for x in legs)
    return {"n": n, "win": round(wins / n * 100, 1), "avg": round(s / n, 3), "sum": round(s, 1)}


def slice_report(legs: list[dict], key_fn, title: str) -> list[dict]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for x in legs:
        buckets[key_fn(x)].append(x)
    out = []
    for k, xs in buckets.items():
        r = summarize(xs)
        r["bucket"] = k
        out.append(r)
    out.sort(key=lambda z: z["avg"], reverse=True)
    print(f"\n-- {title} --", flush=True)
    for r in out[:12]:
        mark = "KEEP" if r["avg"] > 0.15 and r["n"] >= 40 else ("KICK" if r["avg"] < -0.15 and r["n"] >= 40 else "....")
        print(
            f"  {mark} {str(r['bucket']):28s} n={r['n']:5d} win={r['win']:5.1f}% "
            f"avg={r['avg']:7.3f} sum={r['sum']:9.1f}",
            flush=True,
        )
    return out


def mine_gates(legs: list[dict]) -> tuple[list[str], list[str], dict]:
    """From bucket avgs, propose keep/kick textual + executable gate dict."""
    keep_notes, kick_notes = [], []
    gates: dict = {}

    def avg_of(pred):
        xs = [x for x in legs if pred(x)]
        if len(xs) < 40:
            return None, 0
        return sum(x["pnl"] for x in xs) / len(xs), len(xs)

    # side
    for side in ("buy", "sell"):
        a, n = avg_of(lambda x, s=side: x["side"] == s)
        if a is not None:
            if a > 0.2:
                keep_notes.append(f"side={side} avg={a:.2f} n={n}")
            if a < -0.2:
                kick_notes.append(f"side={side} avg={a:.2f} n={n}")

    # kind
    kind_avgs = {}
    for k in sorted({x["kind"] for x in legs}):
        a, n = avg_of(lambda x, kk=k: x["kind"] == kk)
        if a is not None:
            kind_avgs[k] = (a, n)
            if a > 0.2:
                keep_notes.append(f"kind={k} avg={a:.2f}")
            if a < -0.2:
                kick_notes.append(f"kind={k} avg={a:.2f}")

    # prefer kinds with positive avg
    good_kinds = [k for k, (a, n) in kind_avgs.items() if a > 0.05 and n >= 80]
    bad_kinds = [k for k, (a, n) in kind_avgs.items() if a < -0.05 and n >= 80]
    if good_kinds:
        gates["kinds_allow"] = good_kinds
    if bad_kinds:
        gates["kinds_deny"] = bad_kinds

    # abs ret
    bands = [("<3%", 0, 0.03), ("3-8%", 0.03, 0.08), ("8-15%", 0.08, 0.15), (">=15%", 0.15, 9)]
    bad_small = False
    bad_huge = False
    for name, lo, hi in bands:
        a, n = avg_of(lambda x, lo=lo, hi=hi: lo <= x["abs_rank_ret"] < hi)
        if a is None:
            continue
        if name in ("<3%",) and a < 0:
            bad_small = True
            kick_notes.append(f"abs_ret{name} avg={a:.2f}")
        if name == ">=15%" and a < 0:
            bad_huge = True
            kick_notes.append(f"abs_ret{name} avg={a:.2f}")
        if a > 0.2:
            keep_notes.append(f"abs_ret{name} avg={a:.2f}")
    if bad_small:
        gates["min_abs_ret"] = 0.03
    if bad_huge:
        gates["max_abs_ret"] = 0.15

    # btc
    for name, pred in [
        ("btc_up", lambda x: (x["btc_ret"] or 0) > 0.01),
        ("btc_down", lambda x: (x["btc_ret"] or 0) < -0.01),
        ("btc_flat", lambda x: abs(x["btc_ret"] or 0) <= 0.01),
    ]:
        a, n = avg_of(pred)
        if a is None:
            continue
        if a < -0.15:
            kick_notes.append(f"{name} avg={a:.2f}")
            if name == "btc_up":
                gates["skip_btc_up"] = True
            if name == "btc_down":
                gates["skip_btc_down"] = True
        if a > 0.2:
            keep_notes.append(f"{name} avg={a:.2f}")

    # weekend
    a_we, n_we = avg_of(lambda x: x["weekday"] >= 5)
    a_wd, n_wd = avg_of(lambda x: x["weekday"] < 5)
    if a_we is not None and a_wd is not None:
        if a_we < -0.1 and a_wd > 0:
            gates["skip_weekend"] = True
            kick_notes.append(f"weekend avg={a_we:.2f}")
            keep_notes.append(f"weekday avg={a_wd:.2f}")
        if a_wd < -0.1 and a_we > 0:
            gates["only_weekend"] = True
            kick_notes.append(f"weekday avg={a_wd:.2f}")

    # meme
    a_m, n_m = avg_of(lambda x: x["is_meme"])
    a_nm, n_nm = avg_of(lambda x: not x["is_meme"])
    if a_m is not None and a_m < -0.15:
        gates["skip_meme"] = True
        kick_notes.append(f"meme avg={a_m:.2f}")
    if a_nm is not None and a_nm > 0.15:
        keep_notes.append(f"non_meme avg={a_nm:.2f}")

    # major
    a_maj, _ = avg_of(lambda x: x["is_major"])
    if a_maj is not None and a_maj < -0.15:
        gates["skip_major"] = True
        kick_notes.append(f"major avg={a_maj:.2f}")

    # dispersion
    a_lo, _ = avg_of(lambda x: x["dispersion"] < 0.08)
    a_hi, _ = avg_of(lambda x: x["dispersion"] >= 0.08)
    if a_lo is not None and a_lo < 0 and a_hi is not None and a_hi > 0:
        gates["min_disp"] = 0.08
        kick_notes.append(f"disp<8% avg={a_lo:.2f}")
        keep_notes.append(f"disp>=8% avg={a_hi:.2f}")

    # volume
    a_lv, _ = avg_of(lambda x: x["vol"] < 20e6)
    a_hv, _ = avg_of(lambda x: x["vol"] >= 20e6)
    if a_lv is not None and a_lv < 0 and a_hv is not None and a_hv > a_lv:
        gates["min_vol"] = 20e6
        kick_notes.append(f"vol<20m avg={a_lv:.2f}")

    # hour
    for h in (0, 1):
        a, n = avg_of(lambda x, hh=h: x["bj_hour"] == hh)
        if a is not None:
            if a > 0.15:
                keep_notes.append(f"bj{h:02d} avg={a:.2f}")
            if a < -0.15:
                kick_notes.append(f"bj{h:02d} avg={a:.2f}")

    # prefer better hour if clear
    a0, _ = avg_of(lambda x: x["bj_hour"] == 0)
    a1, _ = avg_of(lambda x: x["bj_hour"] == 1)
    if a0 is not None and a1 is not None:
        if a1 > a0 + 0.1:
            gates["bj_hour_allow"] = [1]
        elif a0 > a1 + 0.1:
            gates["bj_hour_allow"] = [0]

    return keep_notes, kick_notes, gates


def pass_gate(x: dict, gates: dict) -> bool:
    if gates.get("bj_hour_allow") is not None and x["bj_hour"] not in gates["bj_hour_allow"]:
        return False
    if gates.get("kinds_allow") and x["kind"] not in gates["kinds_allow"]:
        return False
    if gates.get("kinds_deny") and x["kind"] in gates["kinds_deny"]:
        return False
    if gates.get("skip_weekend") and x["weekday"] >= 5:
        return False
    if gates.get("only_weekend") and x["weekday"] < 5:
        return False
    if gates.get("skip_btc_up") and (x["btc_ret"] or 0) > 0.01:
        return False
    if gates.get("skip_btc_down") and (x["btc_ret"] or 0) < -0.01:
        return False
    if gates.get("skip_meme") and x["is_meme"]:
        return False
    if gates.get("skip_major") and x["is_major"]:
        return False
    if gates.get("min_abs_ret") is not None and x["abs_rank_ret"] < gates["min_abs_ret"]:
        return False
    if gates.get("max_abs_ret") is not None and x["abs_rank_ret"] >= gates["max_abs_ret"]:
        return False
    if gates.get("min_disp") is not None and x["dispersion"] < gates["min_disp"]:
        return False
    if gates.get("min_vol") is not None and x["vol"] < gates["min_vol"]:
        return False
    return True


def day_aggregate(legs: list[dict], gates: dict) -> list[dict]:
    """Sum kept legs per (day, bj_hour, kind, top_n) as one 'recipe trade' with equal prior margin already in pnl."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for x in legs:
        if not pass_gate(x, gates):
            continue
        key = (x["ts"], x["bj_hour"], x["kind"], x["top_n"])
        groups[key].append(x)
    days = []
    for (ts, hour, kind, top_n), xs in groups.items():
        # re-scale: original pnl assumed margin=EQ0/n_pool; keep as-is (already recipe-sized)
        pnl = sum(x["pnl"] for x in xs)
        days.append(
            {
                "ts": ts,
                "bj_hour": hour,
                "kind": kind,
                "top_n": top_n,
                "day_pnl": pnl,
                "n_legs": len(xs),
                "weekday": xs[0]["weekday"],
            }
        )
    days.sort(key=lambda z: (z["ts"], z["kind"], z["top_n"]))
    return days


def run_days(days: list[dict]) -> dict:
    eq = EQ0
    peak = eq
    max_dd = 0.0
    n = wins = 0
    for d in days:
        eq += d["day_pnl"]
        n += 1
        wins += int(d["day_pnl"] > 0)
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
    return {
        "n": n,
        "win": round(wins / n * 100, 2) if n else 0,
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 2),
        "equity1": round(eq, 2),
    }


def unique_timeline(days: list[dict], prefer_kind: str | None = None) -> list[dict]:
    """One trade per timestamp: pick best expected kind or prefer_kind."""
    by_ts: dict[int, list[dict]] = defaultdict(list)
    for d in days:
        by_ts[d["ts"]].append(d)
    out = []
    for ts in sorted(by_ts):
        cands = by_ts[ts]
        if prefer_kind:
            cands2 = [c for c in cands if c["kind"] == prefer_kind]
            if cands2:
                cands = cands2
        # pick top_n=5 if present else any
        cands.sort(key=lambda z: (0 if z["top_n"] == 5 else 1, -z["day_pnl"]))
        out.append(cands[0])
    return out


def window_days(days: list[dict], n: int) -> list[dict]:
    # unique by ts order
    ts = sorted({d["ts"] for d in days})
    if len(ts) <= n:
        keep = set(ts)
    else:
        keep = set(ts[-n:])
    return [d for d in days if d["ts"] in keep]


def segs_days(days: list[dict], n_seg: int = 6) -> dict:
    ts = sorted({d["ts"] for d in days})
    out = []
    goods = 0
    for s in range(n_seg):
        lo, hi = s * 30, (s + 1) * 30
        if hi > len(ts):
            break
        use = set(ts[-hi:] if lo == 0 else ts[-hi:-lo])
        chunk = [d for d in days if d["ts"] in use]
        r = run_days(chunk)
        out.append(r["pnl"])
        goods += int(r["pnl"] > 0)
    return {"green_segs": f"{goods}/{len(out)}", "seg_pnls": out}


def main() -> int:
    panel = diag.load_panel()
    print(f"panel={len(panel)} lever={LEVER}", flush=True)
    all_legs: list[dict] = []
    for hour in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=hour, min_day_vol=MIN_DAY)
        legs = free_legs(snaps, hour)
        print(f"BJ{hour:02d} snaps={len(snaps)} legs={len(legs)}", flush=True)
        all_legs.extend(legs)

    print(f"\nTOTAL legs={len(all_legs)} baseline {summarize(all_legs)}", flush=True)

    buckets = {
        "kind": slice_report(all_legs, lambda x: x["kind"], "kind"),
        "side": slice_report(all_legs, lambda x: x["side"], "side"),
        "hour": slice_report(all_legs, lambda x: f"bj{x['bj_hour']:02d}", "hour"),
        "abs_ret": slice_report(
            all_legs,
            lambda x: (
                "<3%"
                if x["abs_rank_ret"] < 0.03
                else "3-8%"
                if x["abs_rank_ret"] < 0.08
                else "8-15%"
                if x["abs_rank_ret"] < 0.15
                else ">=15%"
            ),
            "abs_rank_ret",
        ),
        "btc": slice_report(
            all_legs,
            lambda x: (
                "btc_up"
                if (x["btc_ret"] or 0) > 0.01
                else "btc_down"
                if (x["btc_ret"] or 0) < -0.01
                else "btc_flat"
            ),
            "btc",
        ),
        "session": slice_report(
            all_legs, lambda x: "weekend" if x["weekday"] >= 5 else "weekday", "session"
        ),
        "meme": slice_report(all_legs, lambda x: "meme" if x["is_meme"] else "non_meme", "meme"),
        "disp": slice_report(
            all_legs,
            lambda x: "<8%" if x["dispersion"] < 0.08 else ">=8%",
            "dispersion",
        ),
        "vol": slice_report(
            all_legs,
            lambda x: "<20m" if x["vol"] < 20e6 else ">=20m",
            "vol",
        ),
        "top_n": slice_report(all_legs, lambda x: f"top{x['top_n']}", "top_n"),
    }

    keep_notes, kick_notes, gates = mine_gates(all_legs)
    print("\nKEEP:", *keep_notes[:12], sep="\n  ", flush=True)
    print("\nKICK:", *kick_notes[:12], sep="\n  ", flush=True)
    print("\nGATES:", gates, flush=True)

    # Also try a few hand-composed gate sets from strongest signals
    candidates = [("auto", gates)]
    # force combinations often useful
    extras = [
        ("ls_hedge_only+skip_btc_up+disp", {
            "kinds_allow": ["ls_hedge"],
            "skip_btc_up": True,
            "min_disp": 0.08,
            "bj_hour_allow": [1],
            "min_vol": 20e6,
        }),
        ("crush_only+disp+vol", {
            "kinds_allow": ["crush_short_lose"],
            "min_disp": 0.08,
            "min_vol": 20e6,
            "max_abs_ret": 0.20,
            "bj_hour_allow": [1],
        }),
        ("fade_weekday+vol+skip_weekend", {
            "kinds_allow": ["fade_short_gain"],
            "skip_weekend": True,
            "min_vol": 20e6,
            "bj_hour_allow": [0, 1],
        }),
        ("auto+skip_meme+min_vol", {**gates, "skip_meme": True, "min_vol": 20e6}),
    ]
    candidates.extend(extras)

    retests = []
    for name, g in candidates:
        days_all = day_aggregate(all_legs, g)
        # evaluate each kind/top separately then also timeline of prefer ls_hedge
        by_recipe: dict[str, list[dict]] = defaultdict(list)
        for d in days_all:
            by_recipe[f"{d['kind']}_n{d['top_n']}_h{d['bj_hour']}"].append(d)

        # timeline: one per day preferring ls_hedge n5 h1
        tl = unique_timeline(days_all, prefer_kind="ls_hedge")
        # filter tl to hour if gate says
        if g.get("bj_hour_allow"):
            tl = [d for d in tl if d["bj_hour"] in g["bj_hour_allow"]]
        # prefer top5
        tl5 = []
        by_ts = defaultdict(list)
        for d in tl:
            by_ts[d["ts"]].append(d)
        for ts in sorted(by_ts):
            cands = sorted(by_ts[ts], key=lambda z: (0 if z["top_n"] == 5 else 1))
            tl5.append(cands[0])

        windows = {}
        for d in (30, 60, 90, 180):
            wdays = window_days(tl5, d)
            # collapse to one pnl per ts
            one = []
            seen = set()
            for x in sorted(wdays, key=lambda z: z["ts"]):
                if x["ts"] in seen:
                    continue
                seen.add(x["ts"])
                one.append(x)
            windows[f"{d}d"] = run_days(one)
        seg = segs_days(tl5)
        g60 = windows.get("60d", {}).get("pnl", -1) > 0
        g180 = windows.get("180d", {}).get("pnl", -1) > 0
        row = {
            "name": name,
            "gates": g,
            "timeline_kind": "prefer_ls_hedge_else_any",
            "windows": windows,
            "segments": seg,
            "green_long": g60 and g180,
            "n_days_total": len({d["ts"] for d in tl5}),
        }
        # score
        w = windows.get("180d") or {}
        row["score"] = w.get("pnl", -1e9) - 1.8 * w.get("dd", 100) + (100 if row["green_long"] else 0)
        retests.append(row)
        print(
            f"\nRETTEST {name}: 180={w.get('pnl')} dd={w.get('dd')} win={w.get('win')} "
            f"n={w.get('n')} segs={seg['green_segs']} gL={row['green_long']}",
            flush=True,
        )

        # also pure single-recipe scores
        for rk, ds in by_recipe.items():
            ds = sorted(ds, key=lambda z: z["ts"])
            ww = {f"{d}d": run_days(window_days(ds, d)) for d in (30, 60, 90, 180)}
            if ww.get("180d", {}).get("n", 0) < 40:
                continue
            gl = ww["60d"]["pnl"] > 0 and ww["180d"]["pnl"] > 0
            retests.append(
                {
                    "name": f"{name}::{rk}",
                    "gates": g,
                    "timeline_kind": rk,
                    "windows": ww,
                    "segments": segs_days(ds),
                    "green_long": gl,
                    "n_days_total": len(ds),
                    "score": ww["180d"]["pnl"] - 1.8 * ww["180d"]["dd"] + (100 if gl else 0),
                }
            )

    retests.sort(key=lambda x: x["score"], reverse=True)
    stable = [
        r
        for r in retests
        if r.get("green_long")
        and r["windows"]["180d"]["dd"] <= 40
        and r["windows"]["180d"]["pnl"] > 100
        and r["segments"]["green_segs"].split("/")[0]
        == r["segments"]["green_segs"].split("/")[1]
    ]
    best = stable[0] if stable else (retests[0] if retests else None)

    print("\n=== TOP 10 ===", flush=True)
    for r in retests[:10]:
        w = r["windows"]["180d"]
        print(
            f"{r['name'][:50]:50s} 180={w['pnl']:8.1f} dd={w['dd']:6.2f} "
            f"segs={r['segments']['green_segs']} gL={r['green_long']}",
            flush=True,
        )

    report = {
        "lever": LEVER,
        "equity0": EQ0,
        "n_legs": len(all_legs),
        "baseline_legs": summarize(all_legs),
        "buckets": buckets,
        "keep_notes": keep_notes,
        "kick_notes": kick_notes,
        "auto_gates": gates,
        "retests_top": retests[:25],
        "best_stable": best,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    rec = {
        "name": "free_trade_mine_edge",
        "live": False,
        "lever": LEVER,
        "question": "随意开单，保留赚钱共性、踢出亏钱共性后重测",
        "keep": keep_notes[:15],
        "kick": kick_notes[:15],
        "gates": best.get("gates") if best else gates,
        "best": best,
        "verdict": "found_filtered_edge" if stable else "improved_but_not_fully_stable",
        "detail": str(OUT),
    }
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nVERDICT", rec["verdict"], flush=True)
    if best:
        print("BEST", best["name"], best["gates"], flush=True)
        print("windows", best["windows"], flush=True)
        print("segments", best["segments"], flush=True)
    print("wrote", OUT, REC, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
