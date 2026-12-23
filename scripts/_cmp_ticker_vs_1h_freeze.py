# -*- coding: utf-8 -*-
"""Tip-refresh 1H then compare live ticker freeze vs BT 1H open24 for a BJ hour."""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000


def _sym(inst: str) -> str:
    return str(inst).split("-")[0]


def main() -> int:
    hour_key = (os.environ.get("BT_HOUR") or "").strip()
    if not hour_key:
        now = datetime.now(BJ)
        hour_key = now.strftime("%Y-%m-%dT%H")
    hour_ts = int(
        datetime.strptime(hour_key, "%Y-%m-%dT%H").replace(tzinfo=BJ).timestamp() * 1000
    )
    print(f"BJ now {datetime.now(BJ):%Y-%m-%d %H:%M:%S} compare hour={hour_key}", flush=True)

    import _live_eq500_hourly_monitor as mon
    import retest_F_live_now as bt
    from okxuai.history import inst_too_young, load_inst_list_times
    from okxuai.live_board_regime import raw_board_top_n

    t0 = time.time()
    mon._tip_1h(tip_limit=48, workers=12)
    print(f"tip done sec={time.time()-t0:.1f}", flush=True)

    rec = mon._load_recommend()
    g = rec.get("gates") or {}
    top_n = max(1, int(rec.get("top_n") or 5))
    min_vol = float(g.get("min_vol") or 20e6)
    min_abs = float(g.get("min_abs_ret") or 0.05)
    max_abs = float(g.get("max_abs_ret") or 0.30)
    deny = mon._load_deny(rec)
    min_age = float(rec.get("min_list_age_days") or 30)
    list_times = load_inst_list_times() if min_age > 0 else {}
    now_ms = int(time.time() * 1000)

    def pool_top(rets: dict[str, float]) -> list[str]:
        out: list[str] = []
        for inst, rr in sorted(rets.items(), key=lambda x: x[1]):
            if inst in deny:
                continue
            if min_age > 0 and inst_too_young(
                inst, now_ms, min_list_age_days=min_age, list_times=list_times
            ):
                continue
            try:
                if abs(float(rr)) >= max_abs:
                    continue
            except Exception:
                continue
            out.append(inst)
            if len(out) >= top_n:
                break
        return out

    # Live ticker freeze (disk)
    fp = ROOT / "runs" / "board_freeze_cache" / f"{hour_key}_ticker.json"
    if not fp.exists():
        print(f"MISSING live freeze {fp}")
        return 1
    fr = json.loads(fp.read_text(encoding="utf-8"))
    trets = {str(k): float(v) for k, v in dict(fr.get("rets") or {}).items()}
    tvols = {str(k): float(v) for k, v in dict(fr.get("vols") or {}).items()}
    live_raw = list(raw_board_top_n(trets, top_n=top_n, long_board=False))
    live_pool = pool_top(trets)
    print(
        f"\nLIVE ticker freeze n_rets={len(trets)} src={fr.get('source')} "
        f"saved={fr.get('saved_bj')}"
    )
    print("  raw Top5:", [_sym(x) for x in live_raw])
    print("  pool Top5 (deny/新币/|r|≥max顺延):", [_sym(x) for x in live_pool])
    for i, inst in enumerate(live_pool, 1):
        print(
            f"   {i}. {_sym(inst):12s} ret={trets[inst]*100:+7.2f}% "
            f"vol={(tvols.get(inst) or 0)/1e6:.1f}M"
        )

    # BT 1H open24
    print("\nloading panel...", flush=True)
    panel = mon._load_panel()
    maps = bt._maps(panel)
    vol_idx = bt.build_vol_prefix(maps)
    board = bt.board_open24(
        maps, hour_ts, vol_idx=vol_idx, min_board_vol=min_vol
    )
    brets = {str(k): float(v) for k, v in dict(board.get("rets") or {}).items()}
    bvols = {str(k): float(v) for k, v in dict(board.get("vols") or {}).items()}
    bt_raw = list(raw_board_top_n(brets, top_n=top_n, long_board=False))
    bt_pool = pool_top(brets)
    print(f"BT 1H open24 n_rets={len(brets)} n_elig={board.get('n_ok') or len(brets)}")
    print("  raw Top5:", [_sym(x) for x in bt_raw])
    print("  pool Top5 (deny/新币/|r|≥max顺延):", [_sym(x) for x in bt_pool])
    for i, inst in enumerate(bt_pool, 1):
        print(
            f"   {i}. {_sym(inst):12s} ret={brets[inst]*100:+7.2f}% "
            f"vol={(bvols.get(inst) or 0)/1e6:.1f}M"
        )

    # Overlap
    ls, bs = set(live_pool), set(bt_pool)
    same = live_pool == bt_pool
    print("\n=== compare pool Top5 ===")
    print(f"identical order+set: {same}")
    print(f"overlap: {[_sym(x) for x in live_pool if x in bs]}")
    print(f"live only: {[_sym(x) for x in live_pool if x not in bs]}")
    print(f"BT only:   {[_sym(x) for x in bt_pool if x not in ls]}")

    # Side-by-side ret for union
    uni = []
    seen = set()
    for x in live_pool + bt_pool:
        if x not in seen:
            uni.append(x)
            seen.add(x)
    print("\n--- side-by-side (pool union) ---")
    print(f"{'inst':12s} {'live%':>8s} {'1H%':>8s} {'d_pp':>7s}")
    for inst in uni:
        lr = trets.get(inst)
        br = brets.get(inst)
        d = (None if lr is None or br is None else (br - lr) * 100)
        print(
            f"{_sym(inst):12s} "
            f"{('n/a' if lr is None else f'{lr*100:+7.2f}'):>8s} "
            f"{('n/a' if br is None else f'{br*100:+7.2f}'):>8s} "
            f"{('n/a' if d is None else f'{d:+6.2f}'):>7s}"
        )

    out = {
        "hour_key": hour_key,
        "live_pool": live_pool,
        "bt_pool": bt_pool,
        "identical": same,
        "overlap": [x for x in live_pool if x in bs],
    }
    op = ROOT / "runs" / "bt_flows" / "live_eq500_hourly" / f"freeze_cmp_{hour_key.replace(':','')}.json"
    op.parent.mkdir(parents=True, exist_ok=True)
    op.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {op}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
