# -*- coding: utf-8 -*-
"""At ct30 fire: compare later_win vs later_lose feature distributions."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
CAND = ROOT / "data" / "candles"
OUT = FLOW / "F_diag_ct30_fire_split_oct25_sep26.json"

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


def _pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    i = min(len(s) - 1, max(0, int(round((len(s) - 1) * p))))
    return float(s[i])


def _summ(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "p25": round(_pct(xs, 0.25) or 0, 6),
        "p50": round(_pct(xs, 0.50) or 0, 6),
        "p75": round(_pct(xs, 0.75) or 0, 6),
        "mean": round(sum(xs) / len(xs), 6),
    }


def fire_features(
    inst: str, entry_ts: int, entry_px: float, exit_ts: int
) -> dict | None:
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
        if c >= entry_px - 1e-15:
            nr = 0
        else:
            nr += 1
        if peak < PEAK_CAP - 1e-15 and rc <= -STUCK_RC + 1e-15:
            st += 1
        else:
            st = 0
        closes.append(c)
        highs.append(h)
        lows.append(l)
        hold_m = max(0, (t - t0) // 60000)
        if fire is None and (
            len(closes) >= N
            and peak < PEAK_CAP - 1e-15
            and nr >= N
            and st >= N
            and mae >= MIN_MAE - 1e-15
            and rc <= -CLOSE_RC + 1e-15
            and hold_m >= N
            and rc < -1e-8
        ):
            w = closes[-N:]
            c0 = float(w[0])
            if c0 > 1e-15:
                downs = sum(1 for i in range(1, N) if w[i] < w[i - 1] - 1e-15)
                ups = sum(1 for i in range(1, N) if w[i] > w[i - 1] + 1e-15)
                net = (c0 - float(w[-1])) / c0
                if downs >= WIN_DOWN and net >= WIN_NET - 1e-15:
                    # bounce count in window: up after down
                    bounce = 0
                    for i in range(1, N):
                        if w[i] > w[i - 1] + 1e-15 and i >= 2 and w[i - 1] < w[i - 2]:
                            bounce += 1
                    # max consecutive lower in window
                    g = mg = 0
                    for i in range(1, N):
                        if w[i] < w[i - 1] - 1e-15:
                            g += 1
                            mg = max(mg, g)
                        else:
                            g = 0
                    # range of last 30m closes
                    cmin, cmax = min(w), max(w)
                    close_range = (cmax - cmin) / c0 if c0 > 0 else 0
                    # how deep vs mae: close_rc / mae
                    depth_vs_mae = (-rc / mae) if mae > 1e-12 else 0
                    # minutes since peak (peak is always early for these)
                    # first time peak set approx first bar fav
                    # slope: net over first 15 vs last 15 of window
                    w1, w2 = w[:15], w[15:]
                    net_first = (w1[0] - w1[-1]) / w1[0] if w1[0] > 0 else 0
                    net_last = (w2[0] - w2[-1]) / w2[0] if w2[0] > 0 else 0
                    # green wicks in window (high > prior close) while red close
                    upper_wick = 0
                    for i, bb_c in enumerate(w):
                        idx = len(closes) - N + i
                        hh = highs[idx]
                        if (hh - bb_c) / entry_px >= 0.005:
                            upper_wick += 1
                    fire = {
                        "fire_ts": t,
                        "fire_bj": datetime.fromtimestamp(t / 1000, BJ).strftime(
                            "%Y-%m-%d %H:%M"
                        ),
                        "hold_m": int(hold_m),
                        "rc": rc,
                        "mae": mae,
                        "peak": peak,
                        "mgn5x": rc * 5,
                        "downs": downs,
                        "ups": ups,
                        "net": net,
                        "bounce": bounce,
                        "max_grind": mg,
                        "close_range": close_range,
                        "depth_vs_mae": depth_vs_mae,
                        "net_first15": net_first,
                        "net_last15": net_last,
                        "accel": net_last - net_first,  # >0 = dumping harder late
                        "upper_wick5": upper_wick,
                        "nr": nr,
                        "st": st,
                    }
        if t + 59999 >= int(exit_ts):
            break
        t += 60000
    if fire is None:
        return None
    # post-fire path until actual exit (did it reclaim entry? max MFE after fire?)
    post_mfe = 0.0
    post_mae = float(fire["mae"])
    reclaim = False
    t = int(fire["fire_ts"]) + 60000
    while t <= int(exit_ts) + 60000:
        b = m.get(t)
        if b is None:
            t += 60000
            continue
        h, l, c = float(b[2]), float(b[3]), float(b[4])
        post_mfe = max(post_mfe, (h - entry_px) / entry_px)
        post_mae = max(post_mae, (entry_px - l) / entry_px)
        if c >= entry_px - 1e-15:
            reclaim = True
        if t + 59999 >= int(exit_ts):
            break
        t += 60000
    fire["post_mfe"] = post_mfe
    fire["post_mae"] = post_mae
    fire["post_reclaim"] = reclaim
    fire["post_armed"] = post_mfe >= 0.03  # trail arm zone
    return fire


def main() -> None:
    trades: list[dict] = []
    for f in sorted(FLOW.glob("F_trades_A_bj01_sm_diag_*.json")):
        for t in json.loads(f.read_text(encoding="utf-8")):
            trades.append(t)
    rows_w: list[dict] = []
    rows_l: list[dict] = []
    for t in trades:
        if str(t.get("side", "")).lower() != "long":
            continue
        feat = fire_features(
            t["inst"], int(t["entry_ts"]), float(t["entry_px"]), int(t["exit_ts"])
        )
        if feat is None:
            continue
        fire_ts = int(feat["fire_ts"])
        if fire_ts >= int(t["exit_ts"]):
            continue
        pnl = float(t.get("pnl") or 0)
        row = {
            "inst": t["inst"],
            "entry_bj": t.get("entry_bj"),
            "reason": t.get("reason"),
            "pnl": round(pnl, 2),
            "hold_h": t.get("hold_h"),
            **{k: feat[k] for k in feat if k != "fire_ts"},
        }
        if pnl > 0:
            rows_w.append(row)
        else:
            rows_l.append(row)

    keys = [
        "hold_m",
        "rc",
        "mae",
        "peak",
        "mgn5x",
        "downs",
        "ups",
        "net",
        "bounce",
        "max_grind",
        "close_range",
        "depth_vs_mae",
        "net_first15",
        "net_last15",
        "accel",
        "upper_wick5",
        "post_mfe",
        "post_mae",
    ]
    split = {}
    for name, rows in (("later_win", rows_w), ("later_lose", rows_l)):
        split[name] = {
            "n": len(rows),
            "pnl": round(sum(float(r["pnl"]) for r in rows), 1),
            "post_reclaim_pct": round(
                sum(1 for r in rows if r["post_reclaim"]) / max(len(rows), 1) * 100, 1
            ),
            "post_armed_pct": round(
                sum(1 for r in rows if r["post_armed"]) / max(len(rows), 1) * 100, 1
            ),
            "by_reason": {},
            "feat": {},
        }
        br: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
        for r in rows:
            br[str(r["reason"])]["n"] += 1
            br[str(r["reason"])]["pnl"] += float(r["pnl"])
        split[name]["by_reason"] = {
            k: {"n": v["n"], "pnl": round(v["pnl"], 1)} for k, v in br.items()
        }
        for k in keys:
            split[name]["feat"][k] = _summ([float(r[k]) for r in rows])

    # separation: for each feat, p50 win - p50 lose
    sep = {}
    for k in keys:
        pw = split["later_win"]["feat"][k].get("p50")
        pl = split["later_lose"]["feat"][k].get("p50")
        if pw is None or pl is None:
            continue
        sep[k] = {
            "win_p50": pw,
            "lose_p50": pl,
            "delta_win_minus_lose": round(float(pw) - float(pl), 6),
        }

    # simple threshold screens: how many win/lose above thresholds
    screens = {}
    for label, pred in [
        ("mgn5x_le_-25pct", lambda r: r["mgn5x"] <= -0.25),
        ("mgn5x_le_-20pct", lambda r: r["mgn5x"] <= -0.20),
        ("mae_ge_05", lambda r: r["mae"] >= 0.05),
        ("mae_ge_04", lambda r: r["mae"] >= 0.04),
        ("net_ge_02", lambda r: r["net"] >= 0.02),
        ("accel_ge_0", lambda r: r["accel"] >= 0),
        ("accel_ge_001", lambda r: r["accel"] >= 0.01),
        ("downs_ge_18", lambda r: r["downs"] >= 18),
        ("bounce_le_2", lambda r: r["bounce"] <= 2),
        ("bounce_ge_4", lambda r: r["bounce"] >= 4),
        ("max_grind_ge_6", lambda r: r["max_grind"] >= 6),
        ("depth_vs_mae_ge_08", lambda r: r["depth_vs_mae"] >= 0.8),
        ("hold_ge_45", lambda r: r["hold_m"] >= 45),
        ("mae05_and_mgn20", lambda r: r["mae"] >= 0.05 and r["mgn5x"] <= -0.20),
        ("net02_and_accel0", lambda r: r["net"] >= 0.02 and r["accel"] >= 0),
        (
            "tight_ct",
            lambda r: r["mae"] >= 0.045
            and r["mgn5x"] <= -0.18
            and r["net"] >= 0.015
            and r["accel"] >= 0,
        ),
    ]:
        ww = sum(1 for r in rows_w if pred(r))
        ll = sum(1 for r in rows_l if pred(r))
        screens[label] = {
            "later_win_hit": ww,
            "later_win_n": len(rows_w),
            "later_lose_hit": ll,
            "later_lose_n": len(rows_l),
            "win_rate_among_hit": round(ww / max(ww + ll, 1) * 100, 1),
            "lose_capture": round(ll / max(len(rows_l), 1) * 100, 1),
            "win_capture": round(ww / max(len(rows_w), 1) * 100, 1),
        }

    out = {
        "note": "ct30 触发时刻特征：later_win vs later_lose（基线反事实）",
        "split": split,
        "p50_separation": sep,
        "extra_screen_on_fire": screens,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"later_win={len(rows_w)} later_lose={len(rows_l)} "
        f"reclaim% win={split['later_win']['post_reclaim_pct']} "
        f"lose={split['later_lose']['post_reclaim_pct']} "
        f"armed% win={split['later_win']['post_armed_pct']} "
        f"lose={split['later_lose']['post_armed_pct']}",
        flush=True,
    )
    print("--- p50 at fire (win | lose | Δ) ---", flush=True)
    for k, v in sorted(sep.items(), key=lambda kv: -abs(kv[1]["delta_win_minus_lose"])):
        print(
            f"  {k}: {v['win_p50']} | {v['lose_p50']} | Δ={v['delta_win_minus_lose']}",
            flush=True,
        )
    print("--- screens (lose_capture / win_capture / win% among hit) ---", flush=True)
    for k, v in screens.items():
        print(
            f"  {k}: lose_cap={v['lose_capture']}% win_cap={v['win_capture']}% "
            f"hit_is_win={v['win_rate_among_hit']}% ({v['later_win_hit']}+{v['later_lose_hit']})",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
