# -*- coding: utf-8 -*-
"""Screen AND-stack CT filter precision on sm_diag keep_trades."""
from __future__ import annotations

import json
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
    cache[inst] = {
        int(float(b[0])): b for b in json.loads(p.read_text(encoding="utf-8"))
    }
    return cache[inst]


def fire_min(
    inst: str,
    entry_ts: int,
    entry_px: float,
    exit_ts: int,
    n: int = 60,
    mae_min: float = 0.03,
) -> int | None:
    m = load_1m(inst)
    if not m or entry_px <= 0:
        return None
    t0 = int(entry_ts) // 60000 * 60000
    peak = mae = 0.0
    nr = st = 0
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
        if peak < 0.01 - 1e-15 and rc <= -0.01 + 1e-15:
            st += 1
        else:
            st = 0
        hold = (t - t0) // 60000
        if (
            peak < 0.01 - 1e-15
            and nr >= n
            and st >= n
            and mae >= mae_min - 1e-15
            and rc < -1e-8
        ):
            return int(hold)
        if t + 59999 >= int(exit_ts):
            break
        t += 60000
    return None


def main() -> None:
    trades: list[dict] = []
    for f in sorted(FLOW.glob("F_trades_A_bj01_sm_diag_*.json")):
        trades.extend(json.loads(f.read_text(encoding="utf-8")))
    longs = [t for t in trades if str(t.get("side", "")).lower() == "long"]
    buckets = {
        "trail_win": [
            t
            for t in longs
            if t.get("reason") == "trail" and float(t.get("pnl") or 0) > 0
        ],
        "sm": [t for t in longs if t.get("reason") == "shallow_mae"],
        "sl": [
            t for t in longs if t.get("reason") == "sl" and float(t.get("pnl") or 0) < 0
        ],
    }
    for n in (45, 60, 90):
        for mae_min in (0.02, 0.03, 0.05):
            print(f"--- N={n} mae>={mae_min} ---", flush=True)
            for name, rows in buckets.items():
                hit = 0
                pnl = 0.0
                n_ok = 0
                for t in rows:
                    if not load_1m(t["inst"]):
                        continue
                    n_ok += 1
                    fm = fire_min(
                        t["inst"],
                        int(t["entry_ts"]),
                        float(t["entry_px"]),
                        int(t["exit_ts"]),
                        n,
                        mae_min,
                    )
                    if fm is not None:
                        hit += 1
                        pnl += float(t.get("pnl") or 0)
                print(
                    f"  {name}: {hit}/{n_ok}={hit / max(n_ok, 1) * 100:.1f}% pnl={pnl:+.0f}",
                    flush=True,
                )
    ct_ts = int(datetime(2026, 10, 15, 1, 0, tzinfo=BJ).timestamp() * 1000)
    ct_ex = int(datetime(2026, 10, 15, 4, 29, tzinfo=BJ).timestamp() * 1000)
    for n in (45, 60, 90):
        for mae_min in (0.02, 0.03, 0.05):
            print(
                "CT",
                n,
                mae_min,
                fire_min("CT-USDT-SWAP", ct_ts, 0.40885, ct_ex, n, mae_min),
                flush=True,
            )


if __name__ == "__main__":
    main()
