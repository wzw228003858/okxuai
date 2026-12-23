# -*- coding: utf-8 -*-
"""ACT 1/13：按用户目视路径量化 → 特殊出场候选（约 10 点判定）。

用户描述：开仓后阴跌 → ~8:45 反抽到开仓附近 → 再阴跌 → ~9:45 跌回起涨
→ 约 10 点可判平。起涨 = 开仓前 60m 的 1m open（对标 ticker 前推）。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_HOLD_GATE"] = "1m"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_act_bounce_launch10.json"
INST = "ACT-USDT-SWAP"
ENTRY_TS = 1736697600000
ENTRY_PX = 0.27715155
HOUR_MS = 3_600_000
MIN_MS = 60_000


def main() -> None:
    ib = IntraBarResolver(
        offline=False,
        keep_from_ms=ENTRY_TS - 3 * HOUR_MS,
        keep_to_ms=ENTRY_TS + 14 * HOUR_MS,
        http_workers=2,
    )
    ib.drop_cache_daily = False
    bars: list[list] = []
    for href in range(ENTRY_TS - 2 * HOUR_MS, ENTRY_TS + 12 * HOUR_MS, HOUR_MS):
        try:
            chunk = ib._hour_rows(INST, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        bars.extend(chunk)
    bars.sort(key=lambda r: int(float(r[0])))
    prior = {int(float(r[0])): r for r in bars if int(float(r[0])) < ENTRY_TS}

    def _open(ts: int) -> float | None:
        for d in range(0, 3):
            r = prior.get(ts - d * MIN_MS)
            if r and float(r[1]) > 0:
                return float(r[1])
        return None

    launch60 = _open(ENTRY_TS - 60 * MIN_MS)
    launch90 = _open(ENTRY_TS - 90 * MIN_MS)

    peak = 0.0
    peak_ts = ENTRY_TS
    bounce_hi = -9.0
    bounce_ts = 0
    # bounce window: hour 8 (08:00–08:59)
    b0 = ENTRY_TS + 8 * HOUR_MS
    b1 = ENTRY_TS + 9 * HOUR_MS
    decide = ENTRY_TS + 10 * HOUR_MS - MIN_MS  # 09:59
    decide_c = None
    decide_rc = None
    for r in bars:
        t = int(float(r[0]))
        if t < ENTRY_TS or t > decide:
            continue
        h, l, c = float(r[2]), float(r[3]), float(r[4])
        fav = (h - ENTRY_PX) / ENTRY_PX
        rc = (c - ENTRY_PX) / ENTRY_PX
        if fav > peak + 1e-15:
            peak = fav
            peak_ts = t
        if b0 <= t < b1 and fav > bounce_hi + 1e-15:
            bounce_hi = fav
            bounce_ts = t
        if t == decide:
            decide_c = c
            decide_rc = rc

    vs60 = None if launch60 is None or decide_c is None else (decide_c - launch60) / launch60
    peak_min = (peak_ts - ENTRY_TS) / MIN_MS
    bounce_bj = (
        datetime.fromtimestamp(bounce_ts / 1000, tz=ovn.BJ).strftime("%H:%M")
        if bounce_ts
        else None
    )

    # Proposed special-exit stack (park4 style, decide @ +10h last 1m)
    rule = {
        "name": "act10_exit / bounce_launch10",
        "decide": "entry_minute + 10h 最后一根 1m（00开 → 09:59）",
        "rules": [
            "多单",
            "开仓后首 2h 内峰值 ∈ [1%, 2%)（软峰、未武装）",
            "第 8 小时内最高影线回到开仓附近：high ret ∈ [-1%, +1%)",
            "判定收盘跌回起涨：close ≤ 开仓前 60m 的 1m open（允许 0.2% 误差）",
            "判定收盘相对开仓仍红：rc ≤ −2%",
            "峰后未收复峰（close 从未回到 peak）",
        ],
    }
    ok = (
        0.01 - 1e-15 <= peak < 0.02 - 1e-15
        and 0 <= peak_min <= 120
        and -0.01 - 1e-15 <= bounce_hi < 0.01 - 1e-15
        and launch60 is not None
        and decide_c is not None
        and decide_c <= launch60 * (1.0 + 0.002) + 1e-12
        and decide_rc is not None
        and decide_rc <= -0.02 + 1e-15
    )
    # reclaim check
    reclaim = False
    for r in bars:
        t = int(float(r[0]))
        if t <= peak_ts or t > decide:
            continue
        rc = (float(r[4]) - ENTRY_PX) / ENTRY_PX
        if rc >= peak - 1e-15:
            reclaim = True
            break
    ok = ok and not reclaim
    rule["ok_on_ACT"] = ok

    out = {
        "inst": INST,
        "entry_bj": "2025-01-13 00:00:00",
        "entry_px": ENTRY_PX,
        "launch60": launch60,
        "launch90": launch90,
        "peak": round(peak, 4),
        "peak_bj": datetime.fromtimestamp(peak_ts / 1000, tz=ovn.BJ).strftime("%H:%M"),
        "bounce8_hi": round(bounce_hi, 4),
        "bounce8_bj": bounce_bj,
        "decide_bj": "09:59",
        "decide_c": decide_c,
        "decide_rc": None if decide_rc is None else round(decide_rc, 4),
        "decide_vs_launch60": None if vs60 is None else round(vs60, 4),
        "reclaim_after_peak": reclaim,
        "user_path": (
            "阴跌 → ~8:45 反抽开仓附近 → 再阴跌 → ~9:45 跌回起涨 → ~10:00 可判平"
        ),
        "proposed": rule,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # ascii-safe print
    print(
        json.dumps(
            {k: out[k] for k in out if k != "user_path"},
            ensure_ascii=True,
            indent=2,
        ),
        flush=True,
    )
    print("OUT", OUT, "ok_on_ACT", ok, flush=True)


if __name__ == "__main__":
    main()
