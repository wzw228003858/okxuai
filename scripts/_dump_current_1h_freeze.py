#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dump current BJ-hour 1H open24 freeze board (live-parity path) for server compare."""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient  # noqa: E402
from okxuai.live_board_crush import (  # noqa: E402
    HOUR_MS,
    LiveBoardCrushTrader,
    _bj_hour_open_ms,
    config_from_recommend,
)
from okxuai.live_board_regime import raw_board_top_n  # noqa: E402

BJ = timezone(timedelta(hours=8))


def main() -> int:
    hour_key, hour_ts = _bj_hour_open_ms()
    now = datetime.now(BJ)
    print(f"BJ now {now:%Y-%m-%d %H:%M:%S}")
    print(f"freeze hour_key={hour_key} hour_ts={hour_ts}")
    print("building 1H open24 freeze (live path)...", flush=True)

    cfg = config_from_recommend()
    cfg.dry_run = True
    cfg.board_rank_1h = True
    cfg.board_freeze_hour = True
    client = OkxClient(api_key="x", api_secret="x", passphrase="x", demo=False)
    tr = LiveBoardCrushTrader(client, cfg)

    t0 = time.time()
    built = tr._rank_open_nh_1h_at(hour_ts)
    sec = time.time() - t0
    rets = dict(built.get("rets") or {})
    vols = dict(built.get("vols") or {})
    print(
        f"rank done sec={sec:.1f} n_scan={built.get('n_scan')} "
        f"n_ok={built.get('n_ok')} n_rets={len(rets)}",
        flush=True,
    )

    vals = list(rets.values())
    disp = (max(vals) - min(vals)) if vals else 0.0
    print(
        f"disp={disp * 100:.2f}% min_disp={cfg.min_disp * 100:.0f}% "
        f"gate_ok_disp={disp >= cfg.min_disp}"
    )

    prev_ts = hour_ts - HOUR_MS
    prev = tr._rank_open_nh_1h_peek(prev_ts)
    if prev is None or not (prev.get("rets")):
        print("building prev hour for displace...", flush=True)
        prev = tr._rank_open_nh_1h_at(prev_ts)
    prev_rets = dict((prev or {}).get("rets") or {})
    prev_top = list(
        raw_board_top_n(prev_rets, top_n=cfg.top_n, long_board=False)
    )
    print("prev_hour Top5", [x.split("-")[0] for x in prev_top])

    ranked = sorted(rets.items(), key=lambda x: x[1])
    print("--- liquid Top15 losers (open24) ---")
    for i, (inst, r) in enumerate(ranked[:15], 1):
        print(
            f"{i:2d} {inst:22s} ret={r * 100:+7.2f}% "
            f"vol={(vols.get(inst) or 0) / 1e6:8.1f}M"
        )

    top5 = list(raw_board_top_n(rets, top_n=cfg.top_n, long_board=False))
    print("--- raw Top5 ---")
    for i, inst in enumerate(top5, 1):
        print(f"{i} {inst} ret={rets[inst] * 100:+.2f}%")

    print("--- Top5 after gates + displace vs prev ---")
    picks: list[str] = []
    for inst in top5:
        r = rets[inst]
        ar = abs(r)
        reasons: list[str] = []
        if ar < cfg.min_abs_ret or ar >= cfg.max_abs_ret:
            reasons.append(f"abs={ar * 100:.2f}")
        if (vols.get(inst) or 0) < cfg.min_vol:
            reasons.append("vol")
        if cfg.board_displace_filter and inst in prev_top:
            reasons.append("displace")
        if disp < cfg.min_disp:
            reasons.append("disp")
        ok = not reasons
        tag = "PASS" if ok else "FAIL:" + ",".join(reasons)
        print(f"  {inst:22s} {rets[inst] * 100:+7.2f}%  {tag}")
        if ok:
            picks.append(inst)
    print("picks", [x.split("-")[0] for x in picks] or "-")

    out = {
        "hour_key": hour_key,
        "hour_ts": hour_ts,
        "bj": now.strftime("%Y-%m-%d %H:%M:%S"),
        "build_sec": round(sec, 1),
        "n_scan": built.get("n_scan"),
        "n_ok": built.get("n_ok"),
        "disp": round(disp, 6),
        "top15": [
            {"inst": i, "ret": rets[i], "vol": vols.get(i)} for i, _ in ranked[:15]
        ],
        "top5_raw": top5,
        "prev_top5": prev_top,
        "picks": picks,
        "gates": {
            "min_disp": cfg.min_disp,
            "min_vol": cfg.min_vol,
            "min_abs_ret": cfg.min_abs_ret,
            "max_abs_ret": cfg.max_abs_ret,
            "displace": bool(cfg.board_displace_filter),
            "top_n": cfg.top_n,
        },
    }
    path = (
        ROOT
        / "runs"
        / "bt_flows"
        / f"freeze_snap_{hour_key.replace(':', '')}.json"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
