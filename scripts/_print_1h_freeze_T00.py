# -*- coding: utf-8 -*-
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _live_eq500_hourly_monitor as mon
import retest_F_live_now as bt

BJ = timezone(timedelta(hours=8))
hour_key = "2026-09-13T00"
hour_ts = int(
    datetime.strptime(hour_key, "%Y-%m-%dT%H").replace(tzinfo=BJ).timestamp() * 1000
)
rec = mon._load_recommend()
min_vol = float((rec.get("gates") or {}).get("min_vol") or 20e6)
panel = mon._load_panel()
maps = bt._maps(panel)
vol_idx = bt.build_vol_prefix(maps)
board = bt.board_open24(maps, hour_ts, vol_idx=vol_idx, min_board_vol=min_vol)
rets = {str(k): float(v) for k, v in dict(board.get("rets") or {}).items()}
vols = {str(k): float(v) for k, v in dict(board.get("vols") or {}).items()}
ranked = sorted(rets.items(), key=lambda x: x[1])
print(f"hour={hour_key} n={len(rets)} 1H open24 冻幅")
for i, (inst, r) in enumerate(ranked[:25], 1):
    sym = inst.split("-")[0]
    print(f"{i:2d} {sym:12s} {r*100:+7.2f}%  vol={(vols.get(inst) or 0)/1e6:7.1f}M")
