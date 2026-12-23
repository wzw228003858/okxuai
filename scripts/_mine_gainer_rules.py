#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mine profitable 涨幅榜 rules across a wide parameter grid.

Live-parity compound: equity*0.95/n_win, fee 5bp RT, hold to next same hour.
"""
from __future__ import annotations

import itertools
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
FEE = 0.0005
OUT = ROOT / "runs" / "bt_flows" / "gainer_rule_mine.json"
TXT = ROOT / "runs" / "bt_flows" / "gainer_rule_mine.txt"

# hours to search (all + key duals)
HOUR_SETS = [(h,) for h in range(24)] + [
    (0, 1),
    (1, 2),
    (8, 9),
    (11, 12),
    (12, 13),
    (15, 16),
    (16, 17),
    (19, 20),
    (20, 21),
    (22, 23),
]


def windows(days):
    days = sorted(days)
    return {
        "1m": set(days[-30:] if len(days) > 30 else days),
        "3m": set(days[-90:] if len(days) > 90 else days),
        "6m": set(days[-180:] if len(days) > 180 else days),
        "12m": set(days[-365:] if len(days) > 365 else days),
    }


def raw_candidates(snaps, bj_hour: int, top_n: int = 8) -> list[dict]:
    """Loose candidates: top gainers with basic vol, keep fields for later filters."""
    rows = []
    for s in snaps:
        items = sorted(s.rets.items(), key=lambda x: x[1], reverse=True)
        if len(items) < 8:
            continue
        vals = list(s.rets.values())
        disp = max(vals) - min(vals)
        btc = s.rets.get("BTC-USDT-SWAP")
        eth = s.rets.get("ETH-USDT-SWAP")
        dt = datetime.fromtimestamp(s.ts / 1000.0, tz=BJ)
        for rank_i, (inst, rr) in enumerate(items[:top_n]):
            if inst not in s.px or inst not in s.exit_px:
                continue
            vol = s.vols.get(inst, 0.0)
            if vol < 5e6:  # hard floor
                continue
            o, h, l, c = s.px[inst], s.hi[inst], s.lo[inst], s.exit_px[inst]
            rows.append(
                {
                    "ts": s.ts,
                    "day": dt.strftime("%Y-%m-%d"),
                    "bj_hour": bj_hour,
                    "inst": inst,
                    "rank_i": rank_i,  # 0 = #1 gainer
                    "rank_ret": rr,
                    "vol": vol,
                    "dispersion": disp,
                    "btc": btc,
                    "eth": eth,
                    "o": o,
                    "h": h,
                    "l": l,
                    "c": c,
                }
            )
    return rows


def apply_gates(cands, *, top_n, min_disp, min_vol, min_abs, max_abs, skip_btc_up, skip_btc_down):
    by_ts = defaultdict(list)
    for x in cands:
        by_ts[x["ts"]].append(x)
    out = []
    for ts in sorted(by_ts):
        grp = sorted(by_ts[ts], key=lambda z: z["rank_i"])
        if not grp:
            continue
        disp = grp[0]["dispersion"]
        btc = grp[0]["btc"]
        if disp < min_disp:
            continue
        if skip_btc_up and btc is not None and btc > 0.01:
            continue
        if skip_btc_down and btc is not None and btc < -0.01:
            continue
        picked = []
        for x in grp:
            if x["rank_i"] >= top_n:
                continue
            ar = abs(float(x["rank_ret"]))
            if ar < min_abs or ar >= max_abs:
                continue
            if x["vol"] < min_vol:
                continue
            picked.append(x)
            if len(picked) >= top_n:
                break
        # only keep if we took from raw top_n pool (screenshot style: filter after topn may shrink)
        # alternative fill: already only iterating rank_i < top_n
        out.extend(picked)
    return out


def simulate(legs, *, side: str, lever: float, sl: float | None, n_win: int, use_cool: bool):
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    # chronological sessions for cool
    sessions = []
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        # precompute outcomes
        rets = []
        n_sl = 0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], side, sl)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
        sl_frac = n_sl / len(grp) if grp else 0
        sessions.append(
            {
                "ts": ts,
                "day": grp[0]["day"],
                "grp": grp,
                "rets": rets,
                "sl_frac": sl_frac,
            }
        )

    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    n_trade = n_skip = n_sl = wins = 0
    blew = False
    recent_sl = []
    for sess in sessions:
        past5 = (sum(recent_sl[-5:]) / 5) if len(recent_sl) >= 5 else None
        # cool always advances on counterfactual
        cool_block = use_cool and past5 is not None and past5 >= 0.4
        if cool_block:
            n_skip += 1
            recent_sl.append(sess["sl_frac"])
            continue
        if eq < 50 or not sess["grp"]:
            recent_sl.append(sess["sl_frac"])
            continue
        budget = eq * 0.95 / float(max(1, n_win))
        margin = budget / len(sess["grp"])
        pnl = 0.0
        for ret, reason_sl in zip(
            sess["rets"],
            [int(r < 0 and abs(r + (sl or 0)) < 1e-9) for r in sess["rets"]],  # unused
        ):
            pass
        # recompute with notional
        pnl = 0.0
        sess_sl = 0
        for x, ret in zip(sess["grp"], sess["rets"]):
            _, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], side, sl)
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            sess_sl += int(reason == "sl")
            n_sl += int(reason == "sl")
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        dd = (peak - eq) / peak * 100 if peak else 0
        max_dd = max(max_dd, dd)
        wins += int(pnl > 0)
        n_trade += 1
        recent_sl.append(sess["sl_frac"])
        if eq <= 0:
            blew = True
            eq = 0.0
            break
    n_legs = sum(len(s["grp"]) for s in sessions)
    return {
        "end": round(eq, 2),
        "ret": round((eq - EQ0) / EQ0 * 100, 1),
        "dd": round(max_dd, 1),
        "min": round(min_eq, 2),
        "trade": n_trade,
        "skip": n_skip,
        "sl_rate": round(100 * n_sl / n_legs, 1) if n_legs else 0,
        "win": round(100 * wins / n_trade, 1) if n_trade else 0,
        "blew": blew,
    }


def eval_legs(legs, *, side, lever, sl, n_win, cool):
    if not legs:
        return None
    days = {x["day"] for x in legs}
    wins = windows(days)
    block = {}
    for w, keepd in wins.items():
        wlegs = [x for x in legs if x["day"] in keepd]
        if len(wlegs) < 5:
            return None
        block[w] = simulate(wlegs, side=side, lever=lever, sl=sl, n_win=n_win, use_cool=cool)
    green = sum(1 for w in ("1m", "3m", "6m", "12m") if block[w]["end"] > EQ0 and not block[w]["blew"])
    b12 = block["12m"]
    alive = b12["end"] >= EQ0 * 0.9 and not b12["blew"]
    score = (
        1 if alive else 0,
        1 if b12["end"] > EQ0 else 0,
        green,
        -b12["dd"],
        b12["end"],
        block["3m"]["end"],
        block["1m"]["end"],
    )
    return {"block": block, "green": green, "score": score}


def main() -> int:
    print("loading snaps…", flush=True)
    panel = d.load_panel()
    snap_cache = {}
    for h in range(24):
        snap_cache[h] = bj.build_snaps(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        print(f"  H{h:02d} snaps={len(snap_cache[h])}", flush=True)

    # precompute loose candidates per hour
    cands_by_h = {h: raw_candidates(snap_cache[h], h, top_n=8) for h in range(24)}

    strategies = [("fade_short_gain", "sell"), ("mom_long_gain", "buy")]
    top_ns = [1, 2, 3, 5]
    levers = [1.0, 2.0, 3.0, 5.0]
    sls = [None, 0.05, 0.08, 0.10, 0.15]
    min_disps = [0.05, 0.08, 0.12, 0.15]
    min_vols = [10e6, 20e6, 40e6]
    abs_ranges = [(0.03, 0.15), (0.03, 0.20), (0.03, 0.30), (0.05, 0.20), (0.08, 0.25), (0.05, 0.12)]
    cools = [False, True]
    btc_filters = [
        (False, False),
        (True, False),  # skip btc up
        (False, True),  # skip btc down
    ]

    # Too many combos if full cartesian — use staged search
    hits = []
    tested = 0

    # Stage A: broad single-hour, fixed medium gates, vary lever/sl/side/topn
    print("\n=== Stage A: single hours × lever/sl/topn ===", flush=True)
    for side_name, side in strategies:
        for h in range(24):
            for top_n, lever, sl in itertools.product(top_ns, levers, sls):
                for min_disp, min_vol, (amin, amax) in itertools.product(
                    [0.08], [20e6], [(0.03, 0.30), (0.05, 0.20)]
                ):
                    for cool in cools:
                        for skip_up, skip_dn in ((False, False),):
                            legs = apply_gates(
                                cands_by_h[h],
                                top_n=top_n,
                                min_disp=min_disp,
                                min_vol=min_vol,
                                min_abs=amin,
                                max_abs=amax,
                                skip_btc_up=skip_up,
                                skip_btc_down=skip_dn,
                            )
                            tested += 1
                            ev = eval_legs(legs, side=side, lever=lever, sl=sl, n_win=1, cool=cool)
                            if not ev:
                                continue
                            if ev["green"] >= 2 or (ev["score"][0] and ev["score"][1]) or ev["block"]["12m"]["end"] > 200:
                                cfg = {
                                    "strategy": side_name,
                                    "hours": [h],
                                    "top_n": top_n,
                                    "lever": lever,
                                    "sl": sl,
                                    "min_disp": min_disp,
                                    "min_vol": min_vol,
                                    "abs": [amin, amax],
                                    "cool": cool,
                                    "skip_btc_up": skip_up,
                                    "skip_btc_down": skip_dn,
                                }
                                hits.append((ev["score"], cfg, ev))

    print(f"Stage A tested≈{tested} hits={len(hits)}", flush=True)

    # Stage B: refine top seeds with a tighter neighbor grid
    print("\n=== Stage B: refine promising seeds ===", flush=True)
    seeds = sorted(hits, key=lambda x: x[0], reverse=True)[:40]
    for h in (8, 9, 12, 13, 16, 19, 20, 21):
        for side_name, _side in strategies:
            for lever in (1.0, 2.0):
                for sl in (0.05, 0.08, 0.10, None):
                    seeds.append(
                        (
                            (0, 0, 0, 0, 0, 0, 0),
                            {
                                "strategy": side_name,
                                "hours": [h],
                                "top_n": 3,
                                "lever": lever,
                                "sl": sl,
                                "min_disp": 0.08,
                                "min_vol": 20e6,
                                "abs": [0.03, 0.30],
                                "cool": False,
                                "skip_btc_up": False,
                                "skip_btc_down": False,
                            },
                            {"block": {}, "green": 0, "score": (0, 0, 0, 0, 0, 0, 0)},
                        )
                    )

    refine_cfgs = []
    for _, cfg, _ in seeds:
        base_hours = cfg["hours"]
        hour_opts = [tuple(base_hours)]
        if len(base_hours) == 1:
            h = base_hours[0]
            hour_opts.append((h, (h + 1) % 24))
        for hours in hour_opts:
            for top_n in sorted({cfg["top_n"], 1, 2, 3}):
                for min_disp in (0.08, 0.12, 0.15):
                    for min_vol in (20e6, 40e6):
                        for amin, amax in ((0.03, 0.20), (0.05, 0.20), (0.05, 0.12), (0.08, 0.25)):
                            for cool in (False, True):
                                for skip_up, skip_dn in btc_filters:
                                    refine_cfgs.append(
                                        {
                                            **cfg,
                                            "hours": list(hours),
                                            "top_n": top_n,
                                            "min_disp": min_disp,
                                            "min_vol": min_vol,
                                            "abs": [amin, amax],
                                            "cool": cool,
                                            "skip_btc_up": skip_up,
                                            "skip_btc_down": skip_dn,
                                        }
                                    )

    # dedupe
    seen = set()
    uniq = []
    for c in refine_cfgs:
        key = json.dumps(c, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(c)
    print(f"Stage B unique configs={len(uniq)}", flush=True)

    hits2 = []
    for i, cfg in enumerate(uniq):
        if i % 500 == 0:
            print(f"  B {i}/{len(uniq)} hits2={len(hits2)}", flush=True)
        side = "sell" if cfg["strategy"] == "fade_short_gain" else "buy"
        cands = []
        for h in cfg["hours"]:
            cands.extend(cands_by_h[h])
        legs = apply_gates(
            cands,
            top_n=cfg["top_n"],
            min_disp=cfg["min_disp"],
            min_vol=cfg["min_vol"],
            min_abs=cfg["abs"][0],
            max_abs=cfg["abs"][1],
            skip_btc_up=cfg["skip_btc_up"],
            skip_btc_down=cfg["skip_btc_down"],
        )
        tested += 1
        ev = eval_legs(
            legs,
            side=side,
            lever=cfg["lever"],
            sl=cfg["sl"],
            n_win=len(cfg["hours"]),
            cool=cfg["cool"],
        )
        if not ev:
            continue
        if ev["green"] >= 3 or (ev["score"][0] and ev["green"] >= 2):
            hits2.append((ev["score"], cfg, ev))

    # Stage C: among green>=3, also try lever/sl neighbors
    print(f"\n=== Stage C: neighbor lever/sl on green>=3 ({sum(1 for s,_,e in hits2 if e['green']>=3)}) ===", flush=True)
    base_good = [c for s, c, e in hits2 if e["green"] >= 3][:40]
    hits3 = list(hits2)
    for cfg0 in base_good:
        for lever in levers:
            for sl in sls:
                cfg = {**cfg0, "lever": lever, "sl": sl}
                key = json.dumps(cfg, sort_keys=True)
                if key in seen:
                    continue
                seen.add(key)
                side = "sell" if cfg["strategy"] == "fade_short_gain" else "buy"
                cands = []
                for h in cfg["hours"]:
                    cands.extend(cands_by_h[h])
                legs = apply_gates(
                    cands,
                    top_n=cfg["top_n"],
                    min_disp=cfg["min_disp"],
                    min_vol=cfg["min_vol"],
                    min_abs=cfg["abs"][0],
                    max_abs=cfg["abs"][1],
                    skip_btc_up=cfg["skip_btc_up"],
                    skip_btc_down=cfg["skip_btc_down"],
                )
                tested += 1
                ev = eval_legs(
                    legs,
                    side=side,
                    lever=lever,
                    sl=sl,
                    n_win=len(cfg["hours"]),
                    cool=cfg["cool"],
                )
                if ev and ev["green"] >= 3:
                    hits3.append((ev["score"], cfg, ev))

    all_hits = hits + hits3
    all_hits.sort(key=lambda x: x[0], reverse=True)

    # stable = 4/4
    stable = [(s, c, e) for s, c, e in all_hits if e["green"] >= 4 and e["block"]["12m"]["end"] > EQ0]
    # almost = 3/4 with 12m alive
    almost = [
        (s, c, e)
        for s, c, e in all_hits
        if e["green"] >= 3 and e["block"]["12m"]["end"] > EQ0 and not e["block"]["12m"]["blew"]
    ]

    def fmt(cfg, ev):
        b = ev["block"]
        return (
            f"{cfg['strategy']} H{cfg['hours']} top{cfg['top_n']} {cfg['lever']}x "
            f"SL={cfg['sl']} disp≥{cfg['min_disp']} vol≥{cfg['min_vol']/1e6:.0f}M "
            f"abs{cfg['abs']} cool={cfg['cool']} btcUpSkip={cfg['skip_btc_up']} btcDnSkip={cfg['skip_btc_down']} | "
            f"g={ev['green']}/4 "
            f"1m={b['1m']['end']:.1f} 3m={b['3m']['end']:.1f} 6m={b['6m']['end']:.1f} "
            f"12m={b['12m']['end']:.1f} dd={b['12m']['dd']}% sl={b['12m']['sl_rate']}% win={b['12m']['win']}%"
        )

    lines = [
        "涨幅榜规则挖掘",
        f"tested≈{tested}  stable4/4={len(stable)}  almost3/4+12m>500={len(almost)}",
        "",
        "=== 稳定 4/4 全绿 ===",
    ]
    if not stable:
        lines.append("无")
    else:
        # dedupe display by cfg
        seen_c = set()
        for s, c, e in stable:
            k = json.dumps(c, sort_keys=True)
            if k in seen_c:
                continue
            seen_c.add(k)
            lines.append(fmt(c, e))
            if len(seen_c) >= 25:
                break

    lines.append("")
    lines.append("=== 接近：≥3/4 绿且 12m 盈利未爆 Top30 ===")
    seen_c = set()
    n = 0
    for s, c, e in sorted(almost, key=lambda x: x[0], reverse=True):
        k = json.dumps(c, sort_keys=True)
        if k in seen_c:
            continue
        seen_c.add(k)
        lines.append(fmt(c, e))
        n += 1
        if n >= 30:
            break
    if n == 0:
        lines.append("无")

    lines.append("")
    lines.append("=== 全局 Top20（含仅短窗好看的）===")
    seen_c = set()
    n = 0
    for s, c, e in all_hits:
        k = json.dumps(c, sort_keys=True)
        if k in seen_c:
            continue
        seen_c.add(k)
        lines.append(fmt(c, e))
        n += 1
        if n >= 20:
            break

    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def pack(triples, limit=40):
        out = []
        seen_c = set()
        for s, c, e in triples:
            k = json.dumps(c, sort_keys=True)
            if k in seen_c:
                continue
            seen_c.add(k)
            out.append({"cfg": c, "green": e["green"], "windows": e["block"]})
            if len(out) >= limit:
                break
        return out

    OUT.write_text(
        json.dumps(
            {
                "tested": tested,
                "stable_n": len(stable),
                "almost_n": len(almost),
                "stable": pack(stable),
                "almost": pack(sorted(almost, key=lambda x: x[0], reverse=True)),
                "top": pack(all_hits, 30),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n".join(lines), flush=True)
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
