# -*- coding: utf-8 -*-
"""Compare 冻幅: live ticker freeze vs BT 1H open24 for T00."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import _live_eq500_hourly_monitor as mon
import retest_F_live_now as bt

BJ = timezone(timedelta(hours=8))
HOUR = "2026-09-13T00"


def main() -> int:
    hour_ts = int(
        datetime.strptime(HOUR, "%Y-%m-%dT%H").replace(tzinfo=BJ).timestamp() * 1000
    )
    fr = json.loads(
        (ROOT / "runs" / "board_freeze_cache" / f"{HOUR}_ticker.json").read_text(
            encoding="utf-8"
        )
    )
    trets = {str(k): float(v) for k, v in dict(fr.get("rets") or {}).items()}
    rec = mon._load_recommend()
    min_vol = float((rec.get("gates") or {}).get("min_vol") or 20e6)
    panel = mon._load_panel()
    maps = bt._maps(panel)
    vol_idx = bt.build_vol_prefix(maps)
    board = bt.board_open24(maps, hour_ts, vol_idx=vol_idx, min_board_vol=min_vol)
    brets = {str(k): float(v) for k, v in dict(board.get("rets") or {}).items()}

    both = sorted(set(trets) & set(brets), key=lambda i: trets[i])
    diffs = []
    print(f"hour={HOUR} overlap_n={len(both)} live_n={len(trets)} 1h_n={len(brets)}")
    print(f"{'inst':12s} {'live冻幅':>9s} {'1H冻幅':>9s} {'差(pp)':>8s}")
    for inst in both:
        lr, br = trets[inst], brets[inst]
        dpp = (br - lr) * 100
        diffs.append(abs(dpp))
        print(
            f"{inst.split('-')[0]:12s} {lr*100:+8.2f}% {br*100:+8.2f}% {dpp:+7.2f}"
        )

    if diffs:
        diffs_s = sorted(diffs)
        print(
            f"\n|差| 中位={diffs_s[len(diffs_s)//2]:.2f}pp  "
            f"均值={sum(diffs)/len(diffs):.2f}pp  "
            f"最大={max(diffs):.2f}pp  "
            f"≥1pp={sum(1 for x in diffs if x>=1)}/{len(diffs)}  "
            f"≥2pp={sum(1 for x in diffs if x>=2)}/{len(diffs)}"
        )

    # Top5 focus
    live_top = [i for i, _ in sorted(trets.items(), key=lambda x: x[1])[:5]]
    h1_top = [i for i, _ in sorted(brets.items(), key=lambda x: x[1])[:5]]
    print("\n--- Top5 冻幅 ---")
    print(f"{'rank':4s} {'live':12s} {'%':>8s}  {'1H':12s} {'%':>8s}")
    for i in range(5):
        li = live_top[i] if i < len(live_top) else None
        hi = h1_top[i] if i < len(h1_top) else None
        ls = li.split("-")[0] if li else "—"
        hs = hi.split("-")[0] if hi else "—"
        lp = f"{trets[li]*100:+.2f}%" if li else "—"
        hp = f"{brets[hi]*100:+.2f}%" if hi else "—"
        print(f"{i+1:4d} {ls:12s} {lp:>8s}  {hs:12s} {hp:>8s}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
