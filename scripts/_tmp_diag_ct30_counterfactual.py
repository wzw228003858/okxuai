# -*- coding: utf-8 -*-
"""Counterfactual: trades ct30 would cut — eventual baseline outcome if held."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
CAND = ROOT / "data" / "candles"
OUT = FLOW / "F_diag_ct30_counterfactual_oct25_sep26.json"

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


def ct30_fire(
    inst: str, entry_ts: int, entry_px: float, exit_ts: int, side: str = "long"
) -> dict | None:
    if side != "long" or entry_px <= 0:
        return None
    m = load_1m(inst)
    if not m:
        return None
    t0 = int(entry_ts) // 60000 * 60000
    peak = mae = 0.0
    nr = st = 0
    closes: list[float] = []
    t = t0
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
        hold_m = max(0, (t - t0) // 60000)
        if (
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
                net = (c0 - float(w[-1])) / c0
                if downs >= WIN_DOWN and net >= WIN_NET - 1e-15:
                    bj = datetime.fromtimestamp(t / 1000, BJ).strftime(
                        "%Y-%m-%d %H:%M"
                    )
                    return {
                        "fire_bj": bj,
                        "hold_m": int(hold_m),
                        "rc": round(rc, 6),
                        "mae": round(mae, 6),
                        "peak": round(peak, 6),
                        "downs": downs,
                        "net": round(net, 6),
                        "mgn5x": round(rc * 5, 6),
                    }
        if t + 59999 >= int(exit_ts):
            break
        t += 60000
    return None


def main() -> None:
    trades: list[dict] = []
    for f in sorted(FLOW.glob("F_trades_A_bj01_sm_diag_*.json")):
        for t in json.loads(f.read_text(encoding="utf-8")):
            t["_src"] = f.stem
            trades.append(t)
    longs = [t for t in trades if str(t.get("side", "")).lower() == "long"]
    cut: list[dict] = []
    for t in longs:
        fire = ct30_fire(
            t["inst"],
            int(t["entry_ts"]),
            float(t["entry_px"]),
            int(t["exit_ts"]),
            "long",
        )
        if fire is None:
            continue
        # only if fire before actual exit
        fire_ts = int(
            datetime.strptime(fire["fire_bj"], "%Y-%m-%d %H:%M")
            .replace(tzinfo=BJ)
            .timestamp()
            * 1000
        )
        if fire_ts >= int(t["exit_ts"]):
            continue
        pnl = float(t.get("pnl") or 0)
        cut.append(
            {
                "inst": t["inst"],
                "entry_bj": t.get("entry_bj"),
                "exit_bj": t.get("exit_bj"),
                "reason": t.get("reason"),
                "pnl": round(pnl, 2),
                "hold_h": t.get("hold_h"),
                "px_ret": t.get("px_ret"),
                "later_win": pnl > 0,
                **fire,
            }
        )

    later_win = [x for x in cut if x["later_win"]]
    later_lose = [x for x in cut if not x["later_win"]]
    by_reason: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for x in cut:
        by_reason[str(x["reason"])]["n"] += 1
        by_reason[str(x["reason"])]["pnl"] += float(x["pnl"])
    by_reason = {
        k: {"n": v["n"], "pnl": round(v["pnl"], 1)} for k, v in by_reason.items()
    }

    # top later winners / losers by |pnl|
    later_win_s = sorted(later_win, key=lambda x: -float(x["pnl"]))[:15]
    later_lose_s = sorted(later_lose, key=lambda x: float(x["pnl"]))[:15]

    out = {
        "note": "基线 keep_trades 反事实：ct30(1-7,N=30) 会先砍的多单，若不平看最终出场",
        "n_cut": len(cut),
        "later_win": {
            "n": len(later_win),
            "pnl": round(sum(float(x["pnl"]) for x in later_win), 1),
            "pct": round(len(later_win) / max(len(cut), 1) * 100, 1),
        },
        "later_lose": {
            "n": len(later_lose),
            "pnl": round(sum(float(x["pnl"]) for x in later_lose), 1),
            "pct": round(len(later_lose) / max(len(cut), 1) * 100, 1),
        },
        "by_eventual_reason": by_reason,
        "at_fire_mgn5x_p50": None,
        "top_later_winners": later_win_s,
        "top_later_losers": later_lose_s,
    }
    if cut:
        mgns = sorted(float(x["mgn5x"]) for x in cut)
        out["at_fire_mgn5x_p50"] = round(mgns[len(mgns) // 2], 4)

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"cut={len(cut)} later_win={len(later_win)}({out['later_win']['pct']}%) "
        f"pnl=+{out['later_win']['pnl']} | later_lose={len(later_lose)} "
        f"pnl={out['later_lose']['pnl']} | by_reason={by_reason}",
        flush=True,
    )
    print("top later winners:", flush=True)
    for x in later_win_s[:8]:
        print(
            f"  {x['entry_bj']} {x['inst']} fire@{x['fire_bj']} "
            f"mgn5x={x['mgn5x']*100:.1f}% -> {x['reason']} pnl={x['pnl']:+.1f} "
            f"hold_h={x['hold_h']}",
            flush=True,
        )
    print("top later losers:", flush=True)
    for x in later_lose_s[:8]:
        print(
            f"  {x['entry_bj']} {x['inst']} fire@{x['fire_bj']} "
            f"mgn5x={x['mgn5x']*100:.1f}% -> {x['reason']} pnl={x['pnl']:+.1f}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
