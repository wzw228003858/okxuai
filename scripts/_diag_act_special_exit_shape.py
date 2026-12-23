# -*- coding: utf-8 -*-
"""ACT 1/13：按特殊出场模式抠形状（固定判定时刻 + 多条件 AND）。

对照 vh/fade3/park4 写法：在候选 decide 分钟上列出特征，找 ACT 成立、
且尽量不像 soft_peak 那种任意分钟 MAE 连砍的规则。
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
OUT = FLOW / "F_diag_act_special_exit_shape.json"
INST = "ACT-USDT-SWAP"
ENTRY_TS = 1736697600000  # 2025-01-13 00:00 BJ
ENTRY_PX = 0.27715155
EXIT_TS = 1736747399999
HOUR_MS = 3_600_000
MIN_MS = 60_000


def _bars_1m(ib: IntraBarResolver, inst: str, t0: int, t1: int) -> list[list]:
    out: list[list] = []
    h0 = (t0 // HOUR_MS) * HOUR_MS
    h1 = (t1 // HOUR_MS) * HOUR_MS
    for href in range(h0, h1 + HOUR_MS, HOUR_MS):
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in chunk:
            try:
                t = int(float(r[0]))
            except Exception:
                continue
            if t0 <= t <= t1:
                out.append(r)
    out.sort(key=lambda r: int(float(r[0])))
    return out


def _feat(bars: list[list], decide_h: int) -> dict:
    decide = ENTRY_TS + decide_h * HOUR_MS - MIN_MS
    peak = 0.0
    peak_ts = ENTRY_TS
    mae = 0.0
    c15 = None
    best_after_peak = -9.0
    closes: list[float] = []
    h0o = h0c = None
    decide_c = decide_rc = None
    armed = False
    reclaim_after_peak = False
    for r in bars:
        t = int(float(r[0]))
        if t > decide:
            break
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        fav = (h - ENTRY_PX) / ENTRY_PX
        adv = (ENTRY_PX - l) / ENTRY_PX
        rc = (c - ENTRY_PX) / ENTRY_PX
        if t == ENTRY_TS:
            h0o = o
        if t == ENTRY_TS + HOUR_MS - MIN_MS:
            h0c = c
        if t == ENTRY_TS + 15 * MIN_MS:
            c15 = rc
        if fav > peak + 1e-15:
            peak = fav
            peak_ts = t
            best_after_peak = -9.0
            reclaim_after_peak = False
        elif peak_ts > ENTRY_TS and t > peak_ts:
            best_after_peak = max(best_after_peak, fav)
            if rc >= peak - 1e-15:
                reclaim_after_peak = True
        if adv > mae:
            mae = adv
        if peak >= 0.03 - 1e-15:
            armed = True
        closes.append(c)
        if t == decide:
            decide_c = c
            decide_rc = rc
    last60 = closes[-60:] if len(closes) >= 60 else closes
    red60 = sum(1 for i in range(1, len(last60)) if last60[i] < last60[i - 1])
    peak_min = (peak_ts - ENTRY_TS) / MIN_MS
    # proposed ACT-style candidates at this decide
    cand_a = {
        "name": "softpeak_noarm_deep_red",
        "rules": [
            "peak ∈ [1%,2%)",
            "peak 在开仓后 30–120m",
            "未武装(峰<3%)",
            "判定收盘 ≤ −5%",
            "MAE ≥ 5%",
            "峰后最高影线未回到峰(仍 < peak)",
            "最后1小时下跌步 ≥ 25",
        ],
        "ok": (
            0.01 - 1e-15 <= peak < 0.02 - 1e-15
            and 30 <= peak_min <= 120
            and not armed
            and decide_rc is not None
            and decide_rc <= -0.05 + 1e-15
            and mae >= 0.05 - 1e-15
            and (best_after_peak < 0 or best_after_peak < peak - 1e-15)
            and red60 >= 25
        ),
    }
    cand_b = {
        "name": "softpeak_12h_grind",
        "rules": [
            "peak ∈ [1%,2%)",
            "peak 在开仓后首 2h",
            "未武装",
            "判定收盘 ≤ −6%",
            "MAE ≥ 6%",
            "峰后未收复峰",
            "最后1小时下跌步 ≥ 30",
        ],
        "ok": (
            0.01 - 1e-15 <= peak < 0.02 - 1e-15
            and 0 <= peak_min <= 120
            and not armed
            and decide_rc is not None
            and decide_rc <= -0.06 + 1e-15
            and mae >= 0.06 - 1e-15
            and not reclaim_after_peak
            and red60 >= 30
        ),
    }
    cand_c = {
        "name": "softpeak_8h_fade",
        "rules": [
            "peak ∈ [1%,3%)",
            "peak 在开仓后 45–90m（ACT=61）",
            "第15m 收盘可绿（不要求红）",
            "未武装",
            "判定收盘 ≤ −4%",
            "MAE ≥ 4%",
            "峰后最高影线 ≤ peak（无新高）",
            "最后1小时下跌步 ≥ 28",
        ],
        "ok": (
            0.01 - 1e-15 <= peak < 0.03 - 1e-15
            and 45 <= peak_min <= 90
            and not armed
            and decide_rc is not None
            and decide_rc <= -0.04 + 1e-15
            and mae >= 0.04 - 1e-15
            and best_after_peak <= peak + 1e-15
            and red60 >= 28
        ),
    }
    return {
        "decide_h": decide_h,
        "decide_bj": datetime.fromtimestamp(decide / 1000, tz=ovn.BJ).strftime(
            "%Y-%m-%d %H:%M"
        ),
        "peak": round(peak, 4),
        "peak_min": round(peak_min, 1),
        "mae": round(mae, 4),
        "c15": None if c15 is None else round(c15, 4),
        "h0_red": bool(h0o and h0c and h0c < h0o),
        "decide_rc": None if decide_rc is None else round(decide_rc, 4),
        "armed": armed,
        "best_after_peak": round(best_after_peak, 4),
        "reclaim_after_peak": reclaim_after_peak,
        "red60": red60,
        "candidates": {
            cand_a["name"]: {"rules": cand_a["rules"], "ok": cand_a["ok"]},
            cand_b["name"]: {"rules": cand_b["rules"], "ok": cand_b["ok"]},
            cand_c["name"]: {"rules": cand_c["rules"], "ok": cand_c["ok"]},
        },
    }


def main() -> None:
    keep = ENTRY_TS - 3 * HOUR_MS
    last = EXIT_TS + HOUR_MS
    ib = IntraBarResolver(offline=False, keep_from_ms=keep, keep_to_ms=last, http_workers=2)
    ib.drop_cache_daily = False
    bars = _bars_1m(ib, INST, ENTRY_TS, EXIT_TS)
    feats = [_feat(bars, h) for h in (2, 4, 6, 8, 10, 12)]
    # pick earliest decide where any cand ok
    pick = None
    for f in feats:
        for name, c in f["candidates"].items():
            if c["ok"]:
                pick = {
                    "decide_h": f["decide_h"],
                    "cand": name,
                    "rules": c["rules"],
                    "feat": {k: f[k] for k in f if k != "candidates"},
                }
                break
        if pick:
            break
    out = {
        "inst": INST,
        "entry_bj": "2025-01-13 00:00:00",
        "note": (
            "特殊出场模式：固定 decide 分钟一次判定 + 多条件 AND；"
            "不要求 h0 收阴/c15 收红（ACT 这两条都不成立）。"
            "soft_peak_mae 已证 jan25 净负，本刀走形状时刻。"
        ),
        "milestones": feats,
        "proposed": pick,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
    print(f"OUT {OUT}", flush=True)


if __name__ == "__main__":
    main()
