# -*- coding: utf-8 -*-
"""Ultra-precise CT-like filters: W=0 preferred; require cut-better-than-hold on loses."""
from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta
from itertools import combinations
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
CAND = ROOT / "data" / "candles"
OUT = FLOW / "F_diag_ct_ultra_prec_oct25_sep26.json"

N = 30
PEAK_CAP = 0.01
STUCK_RC = 0.01
CLOSE_RC = 0.03
MIN_MAE = 0.03
WIN_DOWN = 15
WIN_NET = 0.01

cache: dict[str, dict[int, list]] = {}


def load_1m(inst: str) -> dict[int, list]:
    if inst in cache:
        return cache[inst]
    p = CAND / f"{inst.replace('-', '_')}_1m.json"
    if not p.exists():
        cache[inst] = {}
        return cache[inst]
    cache[inst] = {
        int(float(b[0])): b for b in json.loads(p.read_text(encoding="utf-8"))
    }
    return cache[inst]


def fire_row(inst: str, entry_ts: int, entry_px: float, exit_ts: int) -> dict | None:
    m = load_1m(inst)
    if not m or entry_px <= 0:
        return None
    t0 = int(entry_ts) // 60000 * 60000
    peak = mae = 0.0
    nr = st = 0
    closes: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    t = t0
    fire = None
    while t <= int(exit_ts) + 60000:
        b = m.get(t)
        if b is None:
            t += 60000
            continue
        if t + 59999 < int(entry_ts):
            t += 60000
            continue
        h, l, c = float(b[2]), float(b[3]), float(b[4])
        peak = max(peak, (h - entry_px) / entry_px)
        mae = max(mae, (entry_px - l) / entry_px)
        rc = (c - entry_px) / entry_px
        nr = 0 if c >= entry_px - 1e-15 else nr + 1
        st = (
            st + 1
            if (peak < PEAK_CAP - 1e-15 and rc <= -STUCK_RC + 1e-15)
            else 0
        )
        closes.append(c)
        highs.append(h)
        lows.append(l)
        hold = max(0, (t - t0) // 60000)
        if fire is None and (
            len(closes) >= N
            and peak < PEAK_CAP - 1e-15
            and nr >= N
            and st >= N
            and mae >= MIN_MAE - 1e-15
            and rc <= -CLOSE_RC + 1e-15
            and hold >= N
            and rc < -1e-8
        ):
            w = closes[-N:]
            hl = highs[-N:]
            llw = lows[-N:]
            c0 = float(w[0])
            if c0 > 1e-15:
                downs = sum(1 for i in range(1, N) if w[i] < w[i - 1] - 1e-15)
                ups = sum(1 for i in range(1, N) if w[i] > w[i - 1] + 1e-15)
                net = (c0 - float(w[-1])) / c0
                if downs >= WIN_DOWN and net >= WIN_NET - 1e-15:
                    bounce = sum(
                        1
                        for i in range(2, N)
                        if w[i] > w[i - 1] + 1e-15 and w[i - 1] < w[i - 2] - 1e-15
                    )
                    g = mg = 0
                    for i in range(1, N):
                        if w[i] < w[i - 1] - 1e-15:
                            g += 1
                            mg = max(mg, g)
                        else:
                            g = 0
                    w1, w2 = w[:15], w[15:]
                    nf = (w1[0] - w1[-1]) / w1[0] if w1[0] > 0 else 0
                    nl = (w2[0] - w2[-1]) / w2[0] if w2[0] > 0 else 0
                    ll = 0
                    cur_lo = w[0]
                    for cc in w[1:]:
                        if cc < cur_lo - 1e-15:
                            ll += 1
                            cur_lo = cc
                    below3 = sum(
                        1 for cc in w if (cc - entry_px) / entry_px <= -0.03 + 1e-15
                    )
                    below4 = sum(
                        1 for cc in w if (cc - entry_px) / entry_px <= -0.04 + 1e-15
                    )
                    touch_entry = sum(1 for hh in hl if hh >= entry_px - 1e-15)
                    # consecutive close red streak ending at fire
                    red_streak = 0
                    for i in range(len(w) - 1, 0, -1):
                        if w[i] < w[i - 1] - 1e-15:
                            red_streak += 1
                        else:
                            break
                    # never made new window high after first 5 bars (no late spike)
                    early_hi = max(hl[:5]) if len(hl) >= 5 else max(hl)
                    late_hi = max(hl[5:]) if len(hl) > 5 else early_hi
                    no_late_hi = late_hi <= early_hi + 1e-15
                    # window low made in last 10 bars (still making lows)
                    win_lo = min(llw)
                    lo_idx = next(i for i, x in enumerate(llw) if abs(x - win_lo) < 1e-15)
                    low_in_last10 = lo_idx >= N - 10
                    # close near window low
                    win_c_lo = min(w)
                    close_vs_winlo = (w[-1] - win_c_lo) / c0
                    bj = datetime.fromtimestamp(t / 1000.0, tz=BJ)
                    fire = {
                        "ts": t,
                        "hold_m": hold,
                        "rc": rc,
                        "mae": mae,
                        "peak": peak,
                        "mgn5x": rc * 5,
                        "downs": downs,
                        "ups": ups,
                        "net": net,
                        "bounce": bounce,
                        "max_grind": mg,
                        "close_range": (max(w) - min(w)) / c0,
                        "depth_vs_mae": (-rc / mae) if mae > 1e-12 else 0,
                        "net_first15": nf,
                        "net_last15": nl,
                        "accel": nl - nf,
                        "lower_lows": ll,
                        "below3": below3,
                        "below4": below4,
                        "touch_entry_h": touch_entry,
                        "mae_gap": mae - (-rc),
                        "red_streak": red_streak,
                        "no_late_hi": no_late_hi,
                        "low_in_last10": low_in_last10,
                        "close_vs_winlo": close_vs_winlo,
                        "bj_hour": bj.hour,
                        "bj_min": bj.minute,
                    }
        if t + 59999 >= int(exit_ts):
            break
        t += 60000
    return fire


def main() -> None:
    trades: list[dict] = []
    for f in sorted(FLOW.glob("F_trades_A_bj01_sm_diag_*.json")):
        trades.extend(json.loads(f.read_text(encoding="utf-8")))
    longs = [t for t in trades if str(t.get("side", "")).lower() == "long"]
    print(f"loaded trades={len(trades)} longs={len(longs)}", flush=True)

    rows: list[dict] = []
    for i, t in enumerate(longs):
        if i and i % 50 == 0:
            print(f"  fire walk {i}/{len(longs)} rows={len(rows)}", flush=True)
        fr = fire_row(
            t["inst"], int(t["entry_ts"]), float(t["entry_px"]), int(t["exit_ts"])
        )
        if fr is None or int(fr["ts"]) >= int(t["exit_ts"]):
            continue
        pnl = float(t.get("pnl") or 0)
        margin = float(t.get("margin") or 0) or 0
        fire_pnl = fr["mgn5x"] * margin if margin > 0 else None
        rows.append(
            {
                **fr,
                "pnl": pnl,
                "margin": margin,
                "fire_pnl": fire_pnl,
                "later_win": pnl > 0,
                "cut_better": (
                    fire_pnl is not None and fire_pnl > pnl
                ),
                "reason": t.get("reason"),
                "inst": t["inst"],
                "entry_bj": t.get("entry_bj"),
            }
        )

    wins = [r for r in rows if r["later_win"]]
    loses = [r for r in rows if not r["later_win"]]
    print(f"universe n={len(rows)} win={len(wins)} lose={len(loses)}", flush=True)

    # CT live path fingerprint (Oct15 2026) if candles exist
    ct_path = CAND / "CT_USDT_SWAP_1m.json"
    ct_hit_note = None
    if ct_path.exists():
        # find any long CT in trades around oct15; else synthesize from open if known
        ct_rows = [r for r in rows if "CT" in str(r.get("inst", ""))]
        ct_hit_note = f"ct_in_cutset={len(ct_rows)}"
        print(ct_hit_note, flush=True)

    preds: list[tuple[str, callable]] = [
        ("net_last15>=0.02", lambda r: r["net_last15"] >= 0.02),
        ("net_last15>=0.025", lambda r: r["net_last15"] >= 0.025),
        ("net_last15>=0.03", lambda r: r["net_last15"] >= 0.03),
        ("net>=0.025", lambda r: r["net"] >= 0.025),
        ("net>=0.03", lambda r: r["net"] >= 0.03),
        ("mae>=0.055", lambda r: r["mae"] >= 0.055),
        ("mae>=0.06", lambda r: r["mae"] >= 0.06),
        ("mae>=0.07", lambda r: r["mae"] >= 0.07),
        ("rc<=-0.045", lambda r: r["rc"] <= -0.045),
        ("rc<=-0.05", lambda r: r["rc"] <= -0.05),
        ("mgn<=-0.22", lambda r: r["mgn5x"] <= -0.22),
        ("mgn<=-0.25", lambda r: r["mgn5x"] <= -0.25),
        ("downs>=18", lambda r: r["downs"] >= 18),
        ("downs>=19", lambda r: r["downs"] >= 19),
        ("downs>=20", lambda r: r["downs"] >= 20),
        ("bounce<=4", lambda r: r["bounce"] <= 4),
        ("bounce<=3", lambda r: r["bounce"] <= 3),
        ("max_grind>=6", lambda r: r["max_grind"] >= 6),
        ("max_grind>=7", lambda r: r["max_grind"] >= 7),
        ("lower_lows>=12", lambda r: r["lower_lows"] >= 12),
        ("lower_lows>=14", lambda r: r["lower_lows"] >= 14),
        ("below3>=22", lambda r: r["below3"] >= 22),
        ("below4>=15", lambda r: r["below4"] >= 15),
        ("below4>=20", lambda r: r["below4"] >= 20),
        ("touch_entry_h==0", lambda r: r["touch_entry_h"] == 0),
        ("peak<=0.005", lambda r: r["peak"] <= 0.005),
        ("peak<=0.003", lambda r: r["peak"] <= 0.003),
        ("mae_gap<=0.01", lambda r: r["mae_gap"] <= 0.01),
        ("mae_gap<=0.015", lambda r: r["mae_gap"] <= 0.015),
        ("depth>=0.92", lambda r: r["depth_vs_mae"] >= 0.92),
        ("accel>=0.01", lambda r: r["accel"] >= 0.01),
        ("accel>=0.015", lambda r: r["accel"] >= 0.015),
        ("red_streak>=5", lambda r: r["red_streak"] >= 5),
        ("red_streak>=6", lambda r: r["red_streak"] >= 6),
        ("red_streak>=7", lambda r: r["red_streak"] >= 7),
        ("no_late_hi", lambda r: r["no_late_hi"]),
        ("low_in_last10", lambda r: r["low_in_last10"]),
        ("close_vs_winlo<=0.005", lambda r: r["close_vs_winlo"] <= 0.005),
        ("close_vs_winlo<=0.01", lambda r: r["close_vs_winlo"] <= 0.01),
        ("hold>=45", lambda r: r["hold_m"] >= 45),
        ("hold>=60", lambda r: r["hold_m"] >= 60),
        ("hold>=90", lambda r: r["hold_m"] >= 90),
        ("bj_h01", lambda r: r["bj_hour"] == 1),
        ("bj_h0or1", lambda r: r["bj_hour"] in (0, 1)),
    ]

    # hand fingerprints aiming CT: forever red + late dump + no wick reclaim + still making lows
    fps = [
        (
            "fpA_touch0_nl02_depth92",
            lambda r: r["touch_entry_h"] == 0
            and r["net_last15"] >= 0.02
            and r["depth_vs_mae"] >= 0.92,
        ),
        (
            "fpB_touch0_nl025_mae06",
            lambda r: r["touch_entry_h"] == 0
            and r["net_last15"] >= 0.025
            and r["mae"] >= 0.06,
        ),
        (
            "fpC_nolate_low10_nl02_peak005",
            lambda r: r["no_late_hi"]
            and r["low_in_last10"]
            and r["net_last15"] >= 0.02
            and r["peak"] <= 0.005,
        ),
        (
            "fpD_red7_nl02_touch0",
            lambda r: r["red_streak"] >= 7
            and r["net_last15"] >= 0.02
            and r["touch_entry_h"] == 0,
        ),
        (
            "fpE_below4_20_nl02_bounce3",
            lambda r: r["below4"] >= 20
            and r["net_last15"] >= 0.02
            and r["bounce"] <= 3,
        ),
        (
            "fpF_winlo_nl025_mae06_touch0",
            lambda r: r["close_vs_winlo"] <= 0.005
            and r["net_last15"] >= 0.025
            and r["mae"] >= 0.06
            and r["touch_entry_h"] == 0,
        ),
        (
            "fpG_ct_hour_nl02_mae055",
            lambda r: r["bj_hour"] == 1
            and r["net_last15"] >= 0.02
            and r["mae"] >= 0.055
            and r["touch_entry_h"] == 0,
        ),
        (
            "fpH_hold60_nl02_mae06_gap01",
            lambda r: r["hold_m"] >= 60
            and r["net_last15"] >= 0.02
            and r["mae"] >= 0.06
            and r["mae_gap"] <= 0.01,
        ),
        (
            "fpI_triple_nl015_gap015_net02",
            lambda r: r["net"] >= 0.02
            and r["mae_gap"] <= 0.015
            and r["net_last15"] >= 0.015,
        ),
        (
            "fpJ_ct_fp4",
            lambda r: r["touch_entry_h"] == 0
            and r["rc"] <= -0.04
            and r["mae"] >= 0.05
            and r["net_last15"] >= 0.015
            and r["downs"] >= 18,
        ),
        (
            "fpK_ultra_ct",
            lambda r: r["touch_entry_h"] == 0
            and r["peak"] <= 0.005
            and r["no_late_hi"]
            and r["low_in_last10"]
            and r["net_last15"] >= 0.02
            and r["mae"] >= 0.05
            and r["close_vs_winlo"] <= 0.01
            and r["bounce"] <= 4,
        ),
        (
            "fpL_dump_accel",
            lambda r: r["accel"] >= 0.015
            and r["net_last15"] >= 0.025
            and r["touch_entry_h"] == 0
            and r["mae"] >= 0.05,
        ),
    ]

    def eval_rule(name, pred):
        hit = [r for r in rows if pred(r)]
        ww = [r for r in hit if r["later_win"]]
        ll = [r for r in hit if not r["later_win"]]
        with_m = [r for r in hit if r["fire_pnl"] is not None]
        lose_m = [r for r in ll if r["fire_pnl"] is not None]
        cut_better = sum(1 for r in lose_m if r["fire_pnl"] > r["pnl"])
        cut_worse = sum(1 for r in lose_m if r["fire_pnl"] < r["pnl"])
        sum_fire = sum(r["fire_pnl"] for r in with_m)
        sum_hold = sum(r["pnl"] for r in with_m)
        return {
            "name": name,
            "n_win": len(ww),
            "n_lose": len(ll),
            "hit": len(hit),
            "precision_lose": round(len(ll) / max(len(hit), 1) * 100, 1),
            "cut_better": cut_better,
            "cut_worse": cut_worse,
            "sum_fire": round(sum_fire, 1),
            "sum_hold": round(sum_hold, 1),
            "delta_cut": round(sum_fire - sum_hold, 1),
            "win_pnl": round(sum(r["pnl"] for r in ww), 1),
            "lose_pnl": round(sum(r["pnl"] for r in ll), 1),
            "examples": [
                {
                    "inst": r["inst"],
                    "entry_bj": r.get("entry_bj"),
                    "pnl": round(r["pnl"], 1),
                    "fire_pnl": None
                    if r["fire_pnl"] is None
                    else round(r["fire_pnl"], 1),
                    "rc": round(r["rc"], 4),
                    "mae": round(r["mae"], 4),
                    "nl15": round(r["net_last15"], 4),
                    "hold_m": r["hold_m"],
                    "reason": r.get("reason"),
                }
                for r in sorted(hit, key=lambda x: x["pnl"])[:8]
            ],
        }

    results = [eval_rule(n, p) for n, p in fps]

    atom_eval = [eval_rule(n, p) for n, p in preds]
    promising = [
        p
        for p, e in zip(preds, atom_eval)
        if e["n_win"] <= 2 and e["n_lose"] >= 2
    ]
    triples = []
    names = [n for n, _ in promising][:12]
    name_to = {n: p for n, p in preds}
    print(f"triple search over {len(names)} atoms", flush=True)
    for comb in combinations(names, 3):
        ps = [name_to[n] for n in comb]
        pred = lambda r, a=ps[0], b=ps[1], c=ps[2]: a(r) and b(r) and c(r)
        e = eval_rule(f"{comb[0]} & {comb[1]} & {comb[2]}", pred)
        if e["hit"] >= 2 and e["n_win"] == 0:
            triples.append(e)
    triples.sort(key=lambda a: (-a["delta_cut"], -a["n_lose"]))
    quads: list[dict] = []

    results.sort(key=lambda a: (-(a["n_win"] == 0), -a["delta_cut"], -a["n_lose"]))
    zero_win = [a for a in results + triples + quads if a["n_win"] == 0 and a["hit"] >= 2]
    zero_win.sort(key=lambda a: (-a["delta_cut"], -a["n_lose"]))
    cut_pos = [a for a in zero_win if a["delta_cut"] > 0]

    out = {
        "note": "更窄CT类：优先 W=0 且 fire_pnl合计优于 hold（delta_cut>0）",
        "n": {"all": len(rows), "win": len(wins), "lose": len(loses)},
        "ct_hit_note": ct_hit_note,
        "fingerprints": results,
        "best_zero_win_delta_pos": cut_pos[:20],
        "best_zero_win_any_delta": zero_win[:20],
        "best_triples_w0": triples[:15],
        "best_quads_w0_delta_pos": quads[:15],
        "best_atomics": sorted(
            atom_eval, key=lambda a: (-(a["n_win"] == 0), -a["delta_cut"], -a["n_lose"])
        )[:15],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== fingerprints (sorted W=0 then delta_cut) ===", flush=True)
    for a in results:
        print(
            f"  {a['name']}: L{a['n_lose']} W{a['n_win']} "
            f"d_cut={a['delta_cut']:+.0f} better/worse={a['cut_better']}/{a['cut_worse']} "
            f"fire={a['sum_fire']:.0f} hold={a['sum_hold']:.0f}",
            flush=True,
        )
    print("=== ZERO_WIN & delta_cut>0 ===", flush=True)
    for a in cut_pos[:12]:
        print(
            f"  {a['name']}: L{a['n_lose']} d_cut={a['delta_cut']:+.0f} "
            f"b/w={a['cut_better']}/{a['cut_worse']}",
            flush=True,
        )
        for ex in a["examples"][:3]:
            print(
                f"    {ex['inst']} pnl={ex['pnl']} fire={ex['fire_pnl']} "
                f"nl={ex['nl15']} mae={ex['mae']}",
                flush=True,
            )
    if not cut_pos:
        print("  (none with delta_cut>0)", flush=True)
        print("=== best ZERO_WIN any delta ===", flush=True)
        for a in zero_win[:10]:
            print(
                f"  {a['name']}: L{a['n_lose']} d_cut={a['delta_cut']:+.0f} "
                f"b/w={a['cut_better']}/{a['cut_worse']}",
                flush=True,
            )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
