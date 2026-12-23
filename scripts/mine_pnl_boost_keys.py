#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Widen entries, mine winning-leg commons, search PnL-boost recipes. Backtest only."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_board_edge as diag  # noqa: E402
import mine_free_board_trades as mine  # noqa: E402

OUT = ROOT / "runs" / "mine_pnl_boost_keys.json"
REC = ROOT / "runs" / "recommend_pnl_boost.json"
BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
FEE = 0.0005
# wider universe than prior free mine
MIN_DAY = 5_000_000.0
BASELINE = {
    "kinds_allow": ["crush_short_lose"],
    "bj_hour_allow": [1],
    "min_disp": 0.08,
    "min_vol": 20e6,
    "max_abs_ret": 0.20,
    "min_abs_ret": 0.03,
    "skip_btc_up": True,
}
BASE_TOP = 5


def widen_legs(snaps: list[bj.Snap], bj_hour: int) -> list[dict]:
    """Broader than free_legs: Top1/3/5/8/10 + sell-only ls + both hours."""
    kinds = [
        ("mom_long_gain", "buy", "gainer"),
        ("fade_short_gain", "sell", "gainer"),
        ("bounce_long_lose", "buy", "loser"),
        ("crush_short_lose", "sell", "loser"),
    ]
    rows = []
    for s in snaps:
        items = sorted(s.rets.items(), key=lambda x: x[1], reverse=True)
        if len(items) < 8:
            continue
        dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
        btc = s.rets.get("BTC-USDT-SWAP")
        eth = s.rets.get("ETH-USDT-SWAP")
        rets = list(s.rets.values())
        disp = max(rets) - min(rets)
        gainers = [i for i, _ in items]
        losers = [i for i, _ in reversed(items)]
        rank_pos = {inst: i + 1 for i, (inst, _) in enumerate(items)}
        # breadth features
        up_n = sum(1 for r in rets if r > 0)
        down_n = len(rets) - up_n
        breadth = (up_n - down_n) / max(len(rets), 1)

        for top_n in (1, 3, 5, 8, 10):
            for kind, side, which in kinds:
                pool = gainers[:top_n] if which == "gainer" else losers[:top_n]
                margin = EQ0 / max(len(pool), 1)
                for inst in pool:
                    if inst not in s.px:
                        continue
                    pnl, fwd = mine.leg_fwd_pnl(
                        s.px[inst], s.hi[inst], s.lo[inst], s.exit_px[inst], side, margin
                    )
                    # override lever via mine.LEVER already set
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
                            "breadth": breadth,
                            "n_elig": len(s.rets),
                            "is_meme": sym in diag.MEME,
                            "is_major": sym in {"BTC", "ETH", "SOL", "XRP", "ADA", "DOGE"},
                            "pnl": pnl,
                            "fwd_ret": fwd,
                            "win": pnl > 0,
                        }
                    )
        # ls sell-only hedge legs (widen: top3/5/8)
        for top_n in (3, 5, 8):
            pool = [(i, "sell") for i in losers[:top_n]] + [(i, "buy") for i in gainers[:top_n]]
            margin = EQ0 / max(len(pool), 1)
            for inst, side in pool:
                if inst not in s.px:
                    continue
                pnl, fwd = mine.leg_fwd_pnl(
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
                        "breadth": breadth,
                        "n_elig": len(s.rets),
                        "is_meme": sym in diag.MEME,
                        "is_major": sym in {"BTC", "ETH", "SOL", "XRP", "ADA", "DOGE"},
                        "pnl": pnl,
                        "fwd_ret": fwd,
                        "win": pnl > 0,
                    }
                )
    return rows


def feature_tags(x: dict) -> list[str]:
    tags = [
        f"kind={x['kind']}",
        f"side={x['side']}",
        f"top={x['top_n']}",
        f"bj={x['bj_hour']}",
        f"wd={['Mon','Tue','Wed','Thu','Fri','Sat','Sun'][x['weekday']]}",
        "weekend" if x["weekday"] >= 5 else "weekday",
        "meme" if x["is_meme"] else "non_meme",
        "major" if x["is_major"] else "non_major",
    ]
    ar = x["abs_rank_ret"]
    if ar < 0.02:
        tags.append("abs<2%")
    elif ar < 0.05:
        tags.append("abs2-5%")
    elif ar < 0.08:
        tags.append("abs5-8%")
    elif ar < 0.12:
        tags.append("abs8-12%")
    elif ar < 0.20:
        tags.append("abs12-20%")
    else:
        tags.append("abs>=20%")
    v = x["vol"]
    if v < 5e6:
        tags.append("vol<5m")
    elif v < 10e6:
        tags.append("vol5-10m")
    elif v < 20e6:
        tags.append("vol10-20m")
    elif v < 40e6:
        tags.append("vol20-40m")
    else:
        tags.append("vol>=40m")
    d = x["dispersion"]
    if d < 0.05:
        tags.append("disp<5%")
    elif d < 0.08:
        tags.append("disp5-8%")
    elif d < 0.12:
        tags.append("disp8-12%")
    else:
        tags.append("disp>=12%")
    br = x.get("btc_ret") or 0
    if br > 0.01:
        tags.append("btc_up")
    elif br < -0.01:
        tags.append("btc_down")
    else:
        tags.append("btc_flat")
    er = x.get("eth_ret") or 0
    if er > 0.015:
        tags.append("eth_up")
    elif er < -0.015:
        tags.append("eth_down")
    else:
        tags.append("eth_flat")
    bd = x.get("breadth") or 0
    if bd > 0.2:
        tags.append("breadth_risk_on")
    elif bd < -0.2:
        tags.append("breadth_risk_off")
    else:
        tags.append("breadth_mixed")
    # rank within board
    if x["rank_pos"] <= 3:
        tags.append("rank_top3")
    elif x["rank_pos"] <= 5:
        tags.append("rank_4_5")
    else:
        tags.append("rank_deep")
    return tags


def mine_win_commons(legs: list[dict], min_n: int = 200) -> list[dict]:
    """Lift of feature among wins vs all; also among top-quartile pnl."""
    n_all = len(legs)
    if n_all < min_n:
        return []
    wins = [x for x in legs if x["win"]]
    losses = [x for x in legs if not x["win"]]
    # top quartile by pnl
    pnls = sorted(x["pnl"] for x in legs)
    q3 = pnls[int(len(pnls) * 0.75)]
    big = [x for x in legs if x["pnl"] >= q3]

    def rates(xs):
        c: dict[str, int] = defaultdict(int)
        for x in xs:
            for t in feature_tags(x):
                c[t] += 1
        return {k: v / len(xs) for k, v in c.items()} if xs else {}

    r_all = rates(legs)
    r_win = rates(wins)
    r_big = rates(big)
    r_loss = rates(losses)
    keys = set(r_all) | set(r_win) | set(r_big)
    rows = []
    for k in keys:
        n_tag = sum(1 for x in legs if k in feature_tags(x))
        if n_tag < min_n:
            continue
        # avg pnl of tag
        xs = [x for x in legs if k in feature_tags(x)]
        avg = sum(x["pnl"] for x in xs) / len(xs)
        win_rate = sum(1 for x in xs if x["win"]) / len(xs)
        lift_win = (r_win.get(k, 0) / r_all.get(k, 1e-9)) if r_all.get(k) else 0
        lift_big = (r_big.get(k, 0) / r_all.get(k, 1e-9)) if r_all.get(k) else 0
        lift_vs_loss = r_win.get(k, 0) - r_loss.get(k, 0)
        rows.append(
            {
                "tag": k,
                "n": n_tag,
                "avg_pnl": round(avg, 4),
                "win": round(win_rate * 100, 1),
                "p_all": round(r_all.get(k, 0), 3),
                "p_win": round(r_win.get(k, 0), 3),
                "p_big": round(r_big.get(k, 0), 3),
                "lift_win": round(lift_win, 3),
                "lift_big": round(lift_big, 3),
                "win_minus_loss_rate": round(lift_vs_loss, 3),
                "score": round(avg * 10 + (lift_big - 1) * 5 + (win_rate - 0.5) * 20, 3),
            }
        )
    rows.sort(key=lambda z: z["score"], reverse=True)
    return rows


def pass_gate_ext(x: dict, gates: dict) -> bool:
    if not mine.pass_gate(x, gates):
        return False
    if gates.get("side_allow") and x["side"] not in gates["side_allow"]:
        return False
    if gates.get("skip_meme") and x["is_meme"]:
        return False
    if gates.get("only_meme") and not x["is_meme"]:
        return False
    if gates.get("skip_major") and x["is_major"]:
        return False
    if gates.get("require_btc_flat") and abs(x.get("btc_ret") or 0) > 0.01:
        return False
    if gates.get("require_btc_down") and not ((x.get("btc_ret") or 0) < -0.01):
        return False
    if gates.get("require_breadth_off") and (x.get("breadth") or 0) > -0.1:
        return False
    if gates.get("max_disp") is not None and x["dispersion"] >= gates["max_disp"]:
        return False
    if gates.get("max_vol") is not None and x["vol"] >= gates["max_vol"]:
        return False
    if gates.get("min_rank_pos") is not None and x["rank_pos"] < gates["min_rank_pos"]:
        return False
    if gates.get("max_rank_pos") is not None and x["rank_pos"] > gates["max_rank_pos"]:
        return False
    if gates.get("skip_weekend") and x["weekday"] >= 5:
        return False
    if gates.get("only_weekend") and x["weekday"] < 5:
        return False
    return True


def day_pnl_from_legs(legs: list[dict], gates: dict, top_n: int, lever: float) -> list[dict]:
    """One day trade: all kept legs that day with equal margin resplit."""
    xs = [x for x in legs if x["top_n"] == top_n and pass_gate_ext(x, gates)]
    by_ts: dict[int, list[dict]] = defaultdict(list)
    for x in xs:
        by_ts[x["ts"]].append(x)
    days = []
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        margin = EQ0 / max(len(grp), 1)
        pnl = 0.0
        for x in grp:
            notional = margin * lever
            fees = notional * FEE * 2
            pnl += notional * x["fwd_ret"] - fees
        days.append(
            {
                "ts": ts,
                "day_pnl": pnl,
                "weekday": grp[0]["weekday"],
                "n_legs": len(grp),
            }
        )
    return days


def eval_days(days: list[dict]) -> dict:
    windows = {f"{d}d": mine.run_days(mine.window_days(days, d)) for d in (30, 60, 90, 180)}
    seg = mine.segs_days(days, n_seg=3)
    w180 = windows["180d"]
    green = windows["60d"]["pnl"] > 0 and w180["pnl"] > 0
    segs_ok = seg["green_segs"].split("/")[0] == seg["green_segs"].split("/")[1]
    return {
        "windows": windows,
        "segments": seg,
        "green_long": green,
        "segs_full_green": segs_ok,
        "n": len(days),
    }


def main() -> int:
    lever = 2.0
    mine.LEVER = lever
    mine.EQ0 = EQ0
    mine.MIN_DAY = MIN_DAY

    panel = diag.load_panel()
    legs: list[dict] = []
    for hour in (0, 1):
        snaps = bj.build_snaps(panel, bj_hour=hour, min_day_vol=MIN_DAY)
        legs.extend(widen_legs(snaps, hour))
    print(f"wide legs={len(legs)} min_day={MIN_DAY/1e6:.0f}m lever={lever}", flush=True)

    # --- win commons on loose crush+sell universe ---
    loose = [
        x
        for x in legs
        if x["side"] == "sell"
        and x["kind"] in ("crush_short_lose", "ls_hedge", "fade_short_gain")
        and x["abs_rank_ret"] >= 0.02
        and x["vol"] >= 5e6
    ]
    commons = mine_win_commons(loose, min_n=150)
    print("\n=== TOP WIN/BIG-PNL COMMONS (sell universe) ===", flush=True)
    for r in commons[:25]:
        print(
            f"  {r['tag']:22s} n={r['n']:5d} win={r['win']:5.1f}% avg={r['avg_pnl']:7.3f} "
            f"lift_big={r['lift_big']:.2f} score={r['score']:.2f}",
            flush=True,
        )
    keep_tags = [r for r in commons if r["avg_pnl"] > 0.05 and r["lift_big"] >= 1.05 and r["n"] >= 200][:20]
    kick_tags = sorted(
        [r for r in commons if r["avg_pnl"] < -0.05 and r["n"] >= 200],
        key=lambda z: z["avg_pnl"],
    )[:15]
    print("\nKEEP tags:", [t["tag"] for t in keep_tags], flush=True)
    print("KICK tags:", [t["tag"] for t in kick_tags], flush=True)

    # --- recipe grid: relax vs baseline, chase 180 pnl ---
    recipes = []
    # baseline
    recipes.append(("baseline_crush", dict(BASELINE), BASE_TOP))

    # relax axes
    kinds_opts = [
        ["crush_short_lose"],
        ["crush_short_lose", "fade_short_gain"],
        ["crush_short_lose", "ls_hedge"],
        ["crush_short_lose", "fade_short_gain", "ls_hedge"],
    ]
    hour_opts = [[1], [0, 1], [0]]
    top_opts = [3, 5, 8, 10]
    disp_opts = [0.05, 0.06, 0.08]
    vol_opts = [5e6, 10e6, 15e6, 20e6]
    abs_min_opts = [0.02, 0.03]
    abs_max_opts = [0.20, 0.25, 0.30]
    btc_opts = [True, False]  # skip_btc_up
    side_opts = [None, ["sell"]]  # force sell for ls_hedge mixes

    # smart subsample: not full cartesian (too big) — prioritize widen
    for kinds, hours, top_n, disp, vol, amin, amax, skip_up, side in product(
        kinds_opts, hour_opts, top_opts, disp_opts, vol_opts, abs_min_opts, abs_max_opts, btc_opts, side_opts
    ):
        # prune nonsense
        if "ls_hedge" in kinds and side is None:
            # without sell-only, ls includes buys — allow both but prefer sell-only variants
            pass
        if hours == [0] and kinds == ["crush_short_lose"] and top_n == 5 and disp == 0.08 and vol == 20e6:
            pass
        g = {
            "kinds_allow": kinds,
            "bj_hour_allow": hours,
            "min_disp": disp,
            "min_vol": vol,
            "min_abs_ret": amin,
            "max_abs_ret": amax,
            "skip_btc_up": skip_up,
        }
        if side:
            g["side_allow"] = side
        # name
        name = (
            f"{'+'.join(k[:5] for k in kinds)}_h{''.join(map(str,hours))}_t{top_n}"
            f"_d{int(disp*100)}_v{int(vol/1e6)}_a{int(amin*100)}-{int(amax*100)}"
            f"{'_skipUp' if skip_up else '_allowUp'}{'_sell' if side else ''}"
        )
        recipes.append((name, g, top_n))

    # also add feature-driven recipes from commons
    extra_recipes = [
        (
            "crush_widen_vol10_disp5",
            {
                "kinds_allow": ["crush_short_lose"],
                "bj_hour_allow": [1],
                "min_disp": 0.05,
                "min_vol": 10e6,
                "min_abs_ret": 0.02,
                "max_abs_ret": 0.25,
                "skip_btc_up": True,
            },
            5,
        ),
        (
            "crush_t8_widen",
            {
                "kinds_allow": ["crush_short_lose"],
                "bj_hour_allow": [1],
                "min_disp": 0.05,
                "min_vol": 10e6,
                "min_abs_ret": 0.02,
                "max_abs_ret": 0.25,
                "skip_btc_up": True,
            },
            8,
        ),
        (
            "crush_both_hours_widen",
            {
                "kinds_allow": ["crush_short_lose"],
                "bj_hour_allow": [0, 1],
                "min_disp": 0.05,
                "min_vol": 10e6,
                "min_abs_ret": 0.02,
                "max_abs_ret": 0.25,
                "skip_btc_up": True,
            },
            5,
        ),
        (
            "crush+fade_sell_widen",
            {
                "kinds_allow": ["crush_short_lose", "fade_short_gain"],
                "bj_hour_allow": [1],
                "min_disp": 0.05,
                "min_vol": 10e6,
                "min_abs_ret": 0.02,
                "max_abs_ret": 0.25,
                "skip_btc_up": True,
                "side_allow": ["sell"],
            },
            5,
        ),
        (
            "crush_allow_btc_up",
            {
                "kinds_allow": ["crush_short_lose"],
                "bj_hour_allow": [1],
                "min_disp": 0.08,
                "min_vol": 20e6,
                "min_abs_ret": 0.03,
                "max_abs_ret": 0.20,
                "skip_btc_up": False,
            },
            5,
        ),
        (
            "crush_riskoff_breadth",
            {
                "kinds_allow": ["crush_short_lose"],
                "bj_hour_allow": [1],
                "min_disp": 0.05,
                "min_vol": 10e6,
                "min_abs_ret": 0.02,
                "max_abs_ret": 0.25,
                "skip_btc_up": True,
                "require_breadth_off": True,
            },
            5,
        ),
        (
            "crush_non_meme_widen",
            {
                "kinds_allow": ["crush_short_lose"],
                "bj_hour_allow": [1],
                "min_disp": 0.05,
                "min_vol": 10e6,
                "min_abs_ret": 0.02,
                "max_abs_ret": 0.25,
                "skip_btc_up": True,
                "skip_meme": True,
            },
            5,
        ),
        (
            "crush_rank_deep_widen",
            {
                "kinds_allow": ["crush_short_lose"],
                "bj_hour_allow": [1],
                "min_disp": 0.05,
                "min_vol": 10e6,
                "min_abs_ret": 0.02,
                "max_abs_ret": 0.25,
                "skip_btc_up": True,
                "min_rank_pos": 1,
                "max_rank_pos": 10,
            },
            10,
        ),
    ]
    recipes.extend(extra_recipes)

    # dedupe by (frozen gates, top_n)
    seen = set()
    uniq = []
    for name, g, top_n in recipes:
        key = (json.dumps(g, sort_keys=True), top_n)
        if key in seen:
            continue
        seen.add(key)
        uniq.append((name, g, top_n))
    recipes = uniq
    print(f"\nEvaluating {len(recipes)} recipes...", flush=True)

    results = []
    base_pnl = None
    for i, (name, gates, top_n) in enumerate(recipes):
        days = day_pnl_from_legs(legs, gates, top_n, lever)
        if len(days) < 20:
            continue
        ev = eval_days(days)
        w = ev["windows"]["180d"]
        if name == "baseline_crush":
            base_pnl = w["pnl"]
            base_dd = w["dd"]
        row = {
            "name": name,
            "gates": gates,
            "top_n": top_n,
            **ev,
            "pnl_180": w["pnl"],
            "dd_180": w["dd"],
            "win_180": w["win"],
        }
        results.append(row)
        if (i + 1) % 200 == 0:
            print(f"  ... {i+1}/{len(recipes)}", flush=True)

    if base_pnl is None:
        # compute baseline explicitly
        days = day_pnl_from_legs(legs, BASELINE, BASE_TOP, lever)
        ev = eval_days(days)
        base_pnl = ev["windows"]["180d"]["pnl"]
        base_dd = ev["windows"]["180d"]["dd"]
        results.insert(
            0,
            {
                "name": "baseline_crush",
                "gates": BASELINE,
                "top_n": BASE_TOP,
                **ev,
                "pnl_180": base_pnl,
                "dd_180": base_dd,
                "win_180": ev["windows"]["180d"]["win"],
            },
        )

    for r in results:
        r["Δpnl"] = round(r["pnl_180"] - base_pnl, 2)
        r["Δdd"] = round(r["dd_180"] - base_dd, 2)
        # boost score: prioritize pnl lift, soft-penalize huge dd
        r["boost_score"] = round(
            r["pnl_180"]
            - 1.2 * max(0, r["dd_180"] - 40)
            + (80 if r["green_long"] else 0)
            + (40 if r["segs_full_green"] else 0)
            + (50 if r["Δpnl"] > 0 else 0),
            2,
        )

    # rank by pnl boost among green
    boosters = [r for r in results if r["Δpnl"] > 0 and r["green_long"]]
    boosters.sort(key=lambda z: (-z["pnl_180"], z["dd_180"]))
    all_by_pnl = sorted(results, key=lambda z: -z["pnl_180"])
    all_by_boost = sorted(results, key=lambda z: -z["boost_score"])

    print("\n=== TOP PnL BOOST (Δpnl>0, 60&180 green) ===", flush=True)
    print(
        f"{'name':48s} {'180pnl':>8} {'dd':>6} {'Δpnl':>8} {'Δdd':>7} {'win':>5} {'n':>4} segs",
        flush=True,
    )
    for r in boosters[:20]:
        print(
            f"{r['name'][:48]:48s} {r['pnl_180']:8.1f} {r['dd_180']:6.2f} "
            f"{r['Δpnl']:+8.1f} {r['Δdd']:+7.2f} {r['win_180']:5.1f} {r['n']:4d} "
            f"{r['segments']['green_segs']}",
            flush=True,
        )
    if not boosters:
        print("  (none with Δpnl>0) — showing top absolute pnl", flush=True)
        for r in all_by_pnl[:15]:
            print(
                f"{r['name'][:48]:48s} {r['pnl_180']:8.1f} {r['dd_180']:6.2f} "
                f"{r['Δpnl']:+8.1f} {r['Δdd']:+7.2f} {r['win_180']:5.1f} {r['n']:4d} "
                f"{r['segments']['green_segs']}",
                flush=True,
            )

    print("\n=== TOP BOOST SCORE ===", flush=True)
    for r in all_by_boost[:12]:
        print(
            f"{r['name'][:48]:48s} pnl={r['pnl_180']:8.1f} dd={r['dd_180']:5.2f} "
            f"Δ={r['Δpnl']:+.1f} score={r['boost_score']:.1f} segs={r['segments']['green_segs']}",
            flush=True,
        )

    best = boosters[0] if boosters else all_by_boost[0]
    # also best among segs fully green
    stable_boost = [r for r in boosters if r["segs_full_green"] and r["dd_180"] <= 55]
    best_stable = stable_boost[0] if stable_boost else best

    report = {
        "live": False,
        "equity0": EQ0,
        "lever": lever,
        "min_day_vol": MIN_DAY,
        "n_legs": len(legs),
        "n_loose_sell": len(loose),
        "baseline_180": {"pnl": base_pnl, "dd": base_dd},
        "win_commons_top": commons[:40],
        "keep_tags": keep_tags,
        "kick_tags": kick_tags,
        "n_recipes_eval": len(results),
        "top_boosters": [
            {
                "name": r["name"],
                "gates": r["gates"],
                "top_n": r["top_n"],
                "windows": r["windows"],
                "segments": r["segments"],
                "Δpnl": r["Δpnl"],
                "Δdd": r["Δdd"],
                "n": r["n"],
            }
            for r in (boosters[:15] if boosters else all_by_pnl[:15])
        ],
        "recommend": {
            "name": best_stable["name"],
            "gates": best_stable["gates"],
            "top_n": best_stable["top_n"],
            "windows": best_stable["windows"],
            "segments": best_stable["segments"],
            "Δpnl": best_stable["Δpnl"],
            "Δdd": best_stable["Δdd"],
            "note": "best Δpnl>0 with green segs (dd<=55 if available)",
        },
        "recommend_max_pnl": {
            "name": best["name"],
            "gates": best["gates"],
            "top_n": best["top_n"],
            "windows": best["windows"],
            "segments": best["segments"],
            "Δpnl": best["Δpnl"],
            "Δdd": best["Δdd"],
        },
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REC.write_text(json.dumps(report["recommend"], ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== RECOMMEND (stable boost) ===", flush=True)
    print(json.dumps(report["recommend"], ensure_ascii=False, indent=2), flush=True)
    print(f"wrote {OUT} {REC}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
