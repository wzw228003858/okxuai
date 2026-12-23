# -*- coding: utf-8 -*-
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from pathlib import Path

from okxuai.history import ensure_candles, load_stored_candles

BJ = timezone(timedelta(hours=8))
INST = "WIF-USDT-SWAP"
ENTRY_TS = 1735664400000
EXIT_TS = 1735723379999
ENTRY = 1.92183473


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, BJ).strftime("%m-%d %H:%M")


def main() -> None:
    ensure_candles(INST, "1m", limit=2000, refresh_tip=True, min_bars=1, seed_months=0)
    rows = load_stored_candles(INST, "1m") or []
    path = []
    for r in rows:
        t = int(float(r[0]))
        if t < ENTRY_TS or t > EXIT_TS:
            continue
        o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
        path.append((t, o, h, l, c))
    print(f"bars={len(path)} entry={ENTRY} {bj(ENTRY_TS)} -> {bj(EXIT_TS)}")
    if not path:
        # maybe need seed more history
        ensure_candles(INST, "1m", limit=30000, refresh_tip=False, min_bars=1, seed_months=24)
        rows = load_stored_candles(INST, "1m") or []
        for r in rows:
            t = int(float(r[0]))
            if t < ENTRY_TS or t > EXIT_TS:
                continue
            o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
            path.append((t, o, h, l, c))
        print(f"retry bars={len(path)}")
    if not path:
        raise SystemExit("no 1m bars")

    peak = mae = 0.0
    peak_t = mae_t = ENTRY_TS
    first_red_t = None
    first_mae1 = first_mae3 = first_mae5 = first_mae8 = None
    armed_like = False  # peak>=3%
    for t, o, h, l, c in path:
        fav = h / ENTRY - 1.0
        adv = (ENTRY - l) / ENTRY
        rc = c / ENTRY - 1.0
        if fav > peak:
            peak = fav
            peak_t = t
        if adv > mae:
            mae = adv
            mae_t = t
        if first_red_t is None and rc < -1e-8:
            first_red_t = t
        if first_mae1 is None and adv >= 0.01:
            first_mae1 = t
        if first_mae3 is None and adv >= 0.03:
            first_mae3 = t
        if first_mae5 is None and adv >= 0.05:
            first_mae5 = t
        if first_mae8 is None and adv >= 0.08:
            first_mae8 = t
        if peak >= 0.03 - 1e-15:
            armed_like = True

    # hourly closes from entry
    print(f"peak={peak*100:.2f}% @{bj(peak_t)}")
    print(f"mae={mae*100:.2f}% @{bj(mae_t)}")
    print(f"exit_px_ret={(path[-1][4]/ENTRY-1)*100:.2f}% close={path[-1][4]}")
    print(f"first_red @{bj(first_red_t) if first_red_t else '-'}")
    print(
        "mae milestones:",
        f"1%@{bj(first_mae1) if first_mae1 else '-'}",
        f"3%@{bj(first_mae3) if first_mae3 else '-'}",
        f"5%@{bj(first_mae5) if first_mae5 else '-'}",
        f"8%@{bj(first_mae8) if first_mae8 else '-'}",
    )
    print(f"ever_peak>=3%={armed_like}")

    # snapshot every hour and key mins
    print("--- path snapshots (close ret / running peak / running mae) ---")
    peak_r = mae_r = 0.0
    marks = {0, 15, 30, 60, 120, 180, 240, 360, 480, 600, 720, 900, 980}
    for i, (t, o, h, l, c) in enumerate(path):
        peak_r = max(peak_r, h / ENTRY - 1.0)
        mae_r = max(mae_r, (ENTRY - l) / ENTRY)
        mins = (t - ENTRY_TS) // 60_000
        if mins in marks or i == len(path) - 1:
            print(
                f"  +{mins:4d}m {bj(t)} c={c/ENTRY-1:+.2%} peak={peak_r:+.2%} mae={mae_r:.2%}"
            )

    # first 60m minute-by-minute extremes summary
    print("--- first 60m ---")
    sub = path[:60]
    if sub:
        hi = max(x[2] for x in sub)
        lo = min(x[3] for x in sub)
        print(
            f"  H={hi/ENTRY-1:+.2%} L={lo/ENTRY-1:+.2%} last_c={sub[-1][4]/ENTRY-1:+.2%}"
        )


if __name__ == "__main__":
    main()
