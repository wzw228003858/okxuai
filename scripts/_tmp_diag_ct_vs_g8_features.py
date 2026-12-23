# -*- coding: utf-8 -*-
"""CT path features vs g8/soft8 overcut on sm08L keep_trades (long only)."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
CAND = ROOT / "data" / "candles"
cache: dict[str, dict[int, list]] = {}


def load_1m(inst: str) -> dict[int, list]:
    if inst in cache:
        return cache[inst]
    p = CAND / f"{inst.replace('-', '_')}_1m.json"
    if not p.exists():
        cache[inst] = {}
        return cache[inst]
    bars = json.loads(p.read_text(encoding="utf-8"))
    cache[inst] = {int(float(b[0])): b for b in bars}
    return cache[inst]


def path_feats(
    inst: str, entry_ts: int, entry_px: float, exit_ts: int, side: str = "long"
) -> dict | None:
    m = load_1m(inst)
    if not m or entry_px <= 0:
        return None
    t0 = int(entry_ts) // 60000 * 60000
    t_end = int(exit_ts)
    peak = 0.0
    mae = 0.0
    g8_t = None
    soft8_t = None
    noreclaim_t = {30: None, 45: None, 60: None, 90: None}
    stuck_m1 = {30: None, 45: None, 60: None, 90: None}
    first_red = False
    below_entry_run = 0
    stuck_run = 0
    prev_c = None
    grind = 0
    close_hist: list[float] = []
    t = t0
    while t <= t_end + 60000:
        b = m.get(t)
        t_bar_end = t + 59999
        if b is None:
            t += 60000
            continue
        if t_bar_end < int(entry_ts):
            t += 60000
            continue
        h, l, c = float(b[2]), float(b[3]), float(b[4])
        if side == "long":
            fav = (h - entry_px) / entry_px
            adv = (entry_px - l) / entry_px
            rc = (c - entry_px) / entry_px
            worse = prev_c is not None and c < prev_c - 1e-15
            reclaim = c >= entry_px - 1e-15

            def net_fn(w: list[float]) -> float:
                return (w[0] - w[-1]) / w[0] if w[0] > 0 else 0.0

            def down_fn(w: list[float]) -> int:
                return sum(1 for i in range(1, len(w)) if w[i] < w[i - 1] - 1e-15)

        else:
            fav = (entry_px - l) / entry_px
            adv = (h - entry_px) / entry_px
            rc = (entry_px - c) / entry_px
            worse = prev_c is not None and c > prev_c + 1e-15
            reclaim = c <= entry_px + 1e-15

            def net_fn(w: list[float]) -> float:
                return (w[-1] - w[0]) / w[0] if w[0] > 0 else 0.0

            def down_fn(w: list[float]) -> int:
                return sum(1 for i in range(1, len(w)) if w[i] > w[i - 1] + 1e-15)

        peak = max(peak, fav)
        mae = max(mae, adv)
        grind = grind + 1 if worse else 0
        prev_c = c
        close_hist.append(c)
        hold_m = max(0, (t - t0) // 60000)
        if g8_t is None and rc < -1e-8 and grind >= 8:
            g8_t = hold_m
        if soft8_t is None and rc < -1e-8 and len(close_hist) >= 8:
            w = close_hist[-8:]
            if down_fn(w) >= 5 and net_fn(w) >= 0.02 - 1e-15:
                soft8_t = hold_m
        if rc < -1e-8:
            first_red = True
        if first_red:
            if reclaim:
                below_entry_run = 0
                first_red = False
            else:
                below_entry_run += 1
                for nm in noreclaim_t:
                    if (
                        noreclaim_t[nm] is None
                        and below_entry_run >= nm
                        and peak < 0.01 - 1e-15
                    ):
                        noreclaim_t[nm] = hold_m
        if peak < 0.01 - 1e-15 and rc <= -0.01 + 1e-15:
            stuck_run += 1
            for nm in stuck_m1:
                if stuck_m1[nm] is None and stuck_run >= nm:
                    stuck_m1[nm] = hold_m
        else:
            stuck_run = 0
        if t_bar_end >= t_end:
            break
        t += 60000
    return {
        "peak": peak,
        "mae": mae,
        "g8": g8_t,
        "soft8": soft8_t,
        "nr30": noreclaim_t[30],
        "nr45": noreclaim_t[45],
        "nr60": noreclaim_t[60],
        "nr90": noreclaim_t[90],
        "st30": stuck_m1[30],
        "st45": stuck_m1[45],
        "st60": stuck_m1[60],
        "st90": stuck_m1[90],
    }


def summarize(name: str, rows: list[dict]) -> None:
    hits: dict[str, int] = defaultdict(int)
    n = 0
    miss = 0
    pnl_cut: dict[str, float] = defaultdict(float)
    for t in rows:
        feat = path_feats(
            t["inst"], int(t["entry_ts"]), float(t["entry_px"]), int(t["exit_ts"]), "long"
        )
        if feat is None or not load_1m(t["inst"]):
            miss += 1
            continue
        n += 1
        pnl = float(t.get("pnl") or 0)
        for k in (
            "g8",
            "soft8",
            "nr30",
            "nr45",
            "nr60",
            "nr90",
            "st30",
            "st45",
            "st60",
            "st90",
        ):
            if feat[k] is not None:
                hits[k] += 1
                # if feature fires before actual exit, cutting would remove this pnl
                if int(feat[k]) * 60000 + int(t["entry_ts"]) // 60000 * 60000 < int(
                    t["exit_ts"]
                ):
                    pnl_cut[k] += pnl
    print(f"== {name} n={n} miss_candle={miss}")
    if n == 0:
        return
    for k in (
        "g8",
        "soft8",
        "nr30",
        "nr45",
        "nr60",
        "nr90",
        "st30",
        "st45",
        "st60",
        "st90",
    ):
        print(
            f"  {k}: {hits[k]}/{n}={hits[k]/n*100:.1f}%  "
            f"pnl_of_hit_trades={pnl_cut[k]:+.0f}"
        )


def main() -> None:
    trades: list[dict] = []
    for f in sorted(FLOW.glob("F_trades_A_bj01_sm_diag_*.json")):
        for t in json.loads(f.read_text(encoding="utf-8")):
            trades.append(t)
    longs = [t for t in trades if str(t.get("side", "")).lower() == "long"]
    print("longs", len(longs), "files", 12)
    trail_w = [
        t
        for t in longs
        if t.get("reason") == "trail" and float(t.get("pnl") or 0) > 0
    ]
    lose_sm = [t for t in longs if t.get("reason") == "shallow_mae"]
    lose_sl = [
        t for t in longs if t.get("reason") == "sl" and float(t.get("pnl") or 0) < 0
    ]
    lose_div = [
        t
        for t in longs
        if t.get("reason") == "div_exit" and float(t.get("pnl") or 0) < 0
    ]
    summarize("trail_win", trail_w)
    summarize("shallow_mae", lose_sm)
    summarize("sl_lose", lose_sl)
    summarize("div_lose", lose_div)
    ct_ts = int(datetime(2026, 10, 15, 1, 0, tzinfo=BJ).timestamp() * 1000)
    ct_ex = int(datetime(2026, 10, 15, 4, 29, tzinfo=BJ).timestamp() * 1000)
    print("CT feats", path_feats("CT-USDT-SWAP", ct_ts, 0.40885, ct_ex))


if __name__ == "__main__":
    main()
