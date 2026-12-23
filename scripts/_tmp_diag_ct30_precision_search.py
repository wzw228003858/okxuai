# -*- coding: utf-8 -*-
"""Search high-precision causal filters on ct30 fire set (prefer lose, avoid win)."""
from __future__ import annotations

import json
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
CAND = ROOT / "data" / "candles"
OUT = FLOW / "F_diag_ct30_precision_search_oct25_sep26.json"
SPLIT = FLOW / "F_diag_ct30_fire_split_oct25_sep26.json"

# Recompute rows with full feature dict (same as fire_split) — load from
# regenerating via compact walk so we have per-trade rows, not just summaries.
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
                    # lower-low count in window (each close makes new window low)
                    ll = 0
                    cur_lo = w[0]
                    for cc in w[1:]:
                        if cc < cur_lo - 1e-15:
                            ll += 1
                            cur_lo = cc
                    # time below -3% within window
                    below3 = sum(
                        1 for cc in w if (cc - entry_px) / entry_px <= -0.03 + 1e-15
                    )
                    # never green wick through entry in window
                    touch_entry = sum(1 for hh in highs[-N:] if hh >= entry_px - 1e-15)
                    # close vs open of window first bar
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
                        "touch_entry_h": touch_entry,
                        "mae_minus_abs_rc": mae - (-rc),
                    }
        if t + 59999 >= int(exit_ts):
            break
        t += 60000
    return fire


def main() -> None:
    trades: list[dict] = []
    for f in sorted(FLOW.glob("F_trades_A_bj01_sm_diag_*.json")):
        trades.extend(json.loads(f.read_text(encoding="utf-8")))
    rows: list[dict] = []
    for t in trades:
        if str(t.get("side", "")).lower() != "long":
            continue
        f = fire_row(
            t["inst"], int(t["entry_ts"]), float(t["entry_px"]), int(t["exit_ts"])
        )
        if f is None or int(f["ts"]) >= int(t["exit_ts"]):
            continue
        pnl = float(t.get("pnl") or 0)
        rows.append(
            {
                **f,
                "pnl": pnl,
                "later_win": pnl > 0,
                "reason": t.get("reason"),
                "inst": t["inst"],
                "entry_bj": t.get("entry_bj"),
            }
        )
    wins = [r for r in rows if r["later_win"]]
    loses = [r for r in rows if not r["later_win"]]
    print(f"universe cutset n={len(rows)} win={len(wins)} lose={len(loses)}", flush=True)

    # atomic predicates
    preds: list[tuple[str, callable]] = [
        ("downs>=18", lambda r: r["downs"] >= 18),
        ("downs>=19", lambda r: r["downs"] >= 19),
        ("downs>=20", lambda r: r["downs"] >= 20),
        ("net>=0.02", lambda r: r["net"] >= 0.02),
        ("net>=0.025", lambda r: r["net"] >= 0.025),
        ("net>=0.03", lambda r: r["net"] >= 0.03),
        ("mae>=0.05", lambda r: r["mae"] >= 0.05),
        ("mae>=0.055", lambda r: r["mae"] >= 0.055),
        ("mae>=0.06", lambda r: r["mae"] >= 0.06),
        ("mgn<=-0.20", lambda r: r["mgn5x"] <= -0.20),
        ("mgn<=-0.22", lambda r: r["mgn5x"] <= -0.22),
        ("mgn<=-0.25", lambda r: r["mgn5x"] <= -0.25),
        ("rc<=-0.04", lambda r: r["rc"] <= -0.04),
        ("rc<=-0.045", lambda r: r["rc"] <= -0.045),
        ("accel>=0", lambda r: r["accel"] >= 0),
        ("accel>=0.01", lambda r: r["accel"] >= 0.01),
        ("accel>=0.015", lambda r: r["accel"] >= 0.015),
        ("net_last15>=0.015", lambda r: r["net_last15"] >= 0.015),
        ("net_last15>=0.02", lambda r: r["net_last15"] >= 0.02),
        ("max_grind>=6", lambda r: r["max_grind"] >= 6),
        ("max_grind>=7", lambda r: r["max_grind"] >= 7),
        ("bounce<=5", lambda r: r["bounce"] <= 5),
        ("bounce<=4", lambda r: r["bounce"] <= 4),
        ("lower_lows>=10", lambda r: r["lower_lows"] >= 10),
        ("lower_lows>=12", lambda r: r["lower_lows"] >= 12),
        ("below3>=20", lambda r: r["below3"] >= 20),
        ("below3>=25", lambda r: r["below3"] >= 25),
        ("touch_entry_h==0", lambda r: r["touch_entry_h"] == 0),
        ("touch_entry_h<=2", lambda r: r["touch_entry_h"] <= 2),
        ("peak<=0.005", lambda r: r["peak"] <= 0.005),
        ("peak<=0.003", lambda r: r["peak"] <= 0.003),
        ("depth_vs_mae>=0.9", lambda r: r["depth_vs_mae"] >= 0.9),
        ("hold>=60", lambda r: r["hold_m"] >= 60),
        ("hold>=90", lambda r: r["hold_m"] >= 90),
        ("mae_gap<=0.015", lambda r: r["mae_minus_abs_rc"] <= 0.015),
        ("mae_gap<=0.01", lambda r: r["mae_minus_abs_rc"] <= 0.01),
    ]

    def eval_pred(name_pred):
        name, pred = name_pred
        ww = [r for r in wins if pred(r)]
        ll = [r for r in loses if pred(r)]
        n_w, n_l = len(ww), len(ll)
        hit = n_w + n_l
        return {
            "name": name,
            "n_win": n_w,
            "n_lose": n_l,
            "hit": hit,
            "precision_lose": round(n_l / max(hit, 1) * 100, 1),
            "win_cap": round(n_w / max(len(wins), 1) * 100, 1),
            "lose_cap": round(n_l / max(len(loses), 1) * 100, 1),
            "win_pnl": round(sum(r["pnl"] for r in ww), 1),
            "lose_pnl": round(sum(r["pnl"] for r in ll), 1),
        }

    atomics = [eval_pred(p) for p in preds]
    # prefer: n_win <= 2, maximize n_lose; or precision_lose >= 90 with hit>=5
    precise = [
        a
        for a in atomics
        if a["n_win"] <= 2 and a["n_lose"] >= 3
    ]
    precise.sort(key=lambda a: (-a["n_lose"], a["n_win"], -a["precision_lose"]))

    # pairwise AND among promising atoms (n_win<=5 or lose_cap>=20)
    promising = [
        p
        for p in preds
        if eval_pred(p)["n_win"] <= 8 or eval_pred(p)["lose_cap"] >= 25
    ]
    pairs = []
    for (n1, p1), (n2, p2) in combinations(promising, 2):
        pred = lambda r, a=p1, b=p2: a(r) and b(r)
        e = eval_pred((f"{n1} & {n2}", pred))
        if e["hit"] >= 3 and e["n_win"] <= 2:
            pairs.append(e)
    pairs.sort(key=lambda a: (-a["n_lose"], a["n_win"], -a["precision_lose"]))

    # triples from top pair ingredients
    top_names = []
    for e in pairs[:25]:
        for part in e["name"].split(" & "):
            if part not in top_names:
                top_names.append(part)
    name_to_pred = {n: p for n, p in preds}
    triples = []
    for comb in combinations([n for n in top_names if n in name_to_pred][:12], 3):
        ps = [name_to_pred[n] for n in comb]
        pred = lambda r, a=ps[0], b=ps[1], c=ps[2]: a(r) and b(r) and c(r)
        e = eval_pred((f"{comb[0]} & {comb[1]} & {comb[2]}", pred))
        if e["hit"] >= 3 and e["n_win"] <= 1:
            triples.append(e)
    triples.sort(key=lambda a: (-a["n_lose"], a["n_win"], -a["precision_lose"]))

    # CT-day fingerprint style: peak very low + deep + no touch entry + late dump
    ct_like = [
        (
            "ct_fp1",
            lambda r: r["peak"] <= 0.008
            and r["touch_entry_h"] == 0
            and r["mae"] >= 0.04
            and r["rc"] <= -0.04
            and r["net_last15"] >= 0.01,
        ),
        (
            "ct_fp2",
            lambda r: r["peak"] <= 0.008
            and r["touch_entry_h"] <= 1
            and r["mgn5x"] <= -0.20
            and r["below3"] >= 20
            and r["accel"] >= 0,
        ),
        (
            "ct_fp3",
            lambda r: r["peak"] <= 0.005
            and r["touch_entry_h"] == 0
            and r["mae"] >= 0.045
            and r["downs"] >= 18
            and r["net"] >= 0.02,
        ),
        (
            "ct_fp4",
            lambda r: r["touch_entry_h"] == 0
            and r["rc"] <= -0.04
            and r["mae"] >= 0.05
            and r["net_last15"] >= 0.015
            and r["downs"] >= 18,
        ),
        (
            "ct_fp5",
            lambda r: r["touch_entry_h"] == 0
            and r["peak"] <= 0.008
            and r["mgn5x"] <= -0.22
            and r["lower_lows"] >= 10
            and r["max_grind"] >= 5,
        ),
        (
            "ct_fp6_ultra",
            lambda r: r["touch_entry_h"] == 0
            and r["peak"] <= 0.005
            and r["rc"] <= -0.045
            and r["mae"] >= 0.05
            and r["downs"] >= 19
            and r["net"] >= 0.025,
        ),
    ]
    fps = [eval_pred(p) for p in ct_like]
    fps.sort(key=lambda a: (-a["precision_lose"], -a["n_lose"], a["n_win"]))

    out = {
        "note": "ct30 火点上挖高精度（允许多漏，尽量 n_win≤1~2）",
        "n": {"all": len(rows), "win": len(wins), "lose": len(loses)},
        "best_atomics_nwin_le2": precise[:15],
        "best_pairs_nwin_le2": pairs[:20],
        "best_triples_nwin_le1": triples[:20],
        "ct_fingerprints": fps,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== best atomics (n_win<=2, n_lose>=3) ===", flush=True)
    for a in precise[:12]:
        print(
            f"  {a['name']}: L{a['n_lose']} W{a['n_win']} prec={a['precision_lose']}% "
            f"lose_cap={a['lose_cap']}% win_pnl={a['win_pnl']} lose_pnl={a['lose_pnl']}",
            flush=True,
        )
    print("=== best pairs ===", flush=True)
    for a in pairs[:12]:
        print(
            f"  {a['name']}: L{a['n_lose']} W{a['n_win']} prec={a['precision_lose']}% "
            f"lose_cap={a['lose_cap']}%",
            flush=True,
        )
    print("=== best triples n_win<=1 ===", flush=True)
    for a in triples[:12]:
        print(
            f"  {a['name']}: L{a['n_lose']} W{a['n_win']} prec={a['precision_lose']}% "
            f"lose_cap={a['lose_cap']}%",
            flush=True,
        )
    print("=== CT fingerprints ===", flush=True)
    for a in fps:
        print(
            f"  {a['name']}: L{a['n_lose']} W{a['n_win']} prec={a['precision_lose']}% "
            f"lose_cap={a['lose_cap']}% win_pnl={a['win_pnl']} lose_pnl={a['lose_pnl']}",
            flush=True,
        )
    # list survivors for best zero-win rules
    print("=== zero-win rules detail ===", flush=True)
    for a in (precise + pairs + triples + fps):
        if a["n_win"] == 0 and a["n_lose"] >= 3:
            print(
                f"  ZERO_WIN {a['name']}: L{a['n_lose']} prec=100% "
                f"lose_pnl={a['lose_pnl']}",
                flush=True,
            )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
