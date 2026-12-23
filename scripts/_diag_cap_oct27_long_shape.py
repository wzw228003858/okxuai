# -*- coding: utf-8 -*-
"""Shape dig: CAP long live SL 2026-10-27 H01 → 08:27 (overnight waterfall).

Distinct from Oct26 CAP seed (H0 49m soft-peak → cap_exit). This leg held ~7.5h.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from okxuai.history import ensure_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
INST = "CAP-USDT-SWAP"
# live fills ~0.09971–0.09979; use mid
ENTRY = 0.09976
ENTRY_TS = datetime(2026, 10, 27, 1, 0, 0, tzinfo=BJ)
SL_TS = datetime(2026, 10, 27, 8, 27, 6, tzinfo=BJ)
OUT = ROOT / "runs" / "bt_flows" / "F_diag_cap_oct27_long_shape.json"


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, BJ).strftime("%Y-%m-%d %H:%M:%S")


def main() -> int:
    t0 = _ms(ENTRY_TS - timedelta(hours=1))
    t1 = _ms(SL_TS + timedelta(minutes=5))
    rows = ensure_candles(
        INST, "1m", refresh_tip=True, limit=5000, min_bars=1, seed_months=0
    )
    bars = [r for r in rows if t0 <= int(r[0]) < t1]
    path = []
    peak = mae = 0.0
    peak_m = mae_m = None
    first: dict = {
        k: None
        for k in (
            "fav05",
            "fav1",
            "fav15",
            "fav2",
            "fav3",
            "fav5",
            "adv1",
            "adv2",
            "adv3",
            "adv5",
            "adv8",
            "adv10",
        )
    }
    milestones = []
    eased_after_peak = False  # close back >0 after peak≥2%
    max_rc_after_peak2 = None
    red_after_h1 = 0
    bars_after_h1 = 0
    peak_at_60 = peak_at_120 = peak_at_240 = 0.0
    mae_at_60 = mae_at_120 = mae_at_240 = 0.0
    entry_ms = _ms(ENTRY_TS)
    sl_ms = _ms(SL_TS)

    for r in bars:
        ts = int(r[0])
        o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
        if ts + 59_999 < entry_ms:
            continue
        if ts > sl_ms:
            break
        hold_m = (ts - entry_ms) // 60_000 + 1
        fav = (h - ENTRY) / ENTRY
        adv = (ENTRY - l) / ENTRY
        rc = (c - ENTRY) / ENTRY
        if fav > peak + 1e-15:
            peak = fav
            peak_m = hold_m
        if adv > mae + 1e-15:
            mae = adv
            mae_m = hold_m

        def mark(key: str, thr: float, use_adv: bool) -> None:
            if first[key] is not None:
                return
            v = adv if use_adv else fav
            if v >= thr - 1e-15:
                first[key] = {
                    "hold_m": int(hold_m),
                    "bj": _bj(ts)[11:16],
                    "rc": round(rc, 4),
                    "peak": round(peak, 4),
                    "mae": round(mae, 4),
                }

        mark("fav05", 0.005, False)
        mark("fav1", 0.01, False)
        mark("fav15", 0.015, False)
        mark("fav2", 0.02, False)
        mark("fav3", 0.03, False)
        mark("fav5", 0.05, False)
        mark("adv1", 0.01, True)
        mark("adv2", 0.02, True)
        mark("adv3", 0.03, True)
        mark("adv5", 0.05, True)
        mark("adv8", 0.08, True)
        mark("adv10", 0.10, True)

        if peak >= 0.02 - 1e-15:
            if max_rc_after_peak2 is None or rc > max_rc_after_peak2:
                max_rc_after_peak2 = rc
            if rc > 0:
                eased_after_peak = True

        if hold_m == 60:
            peak_at_60, mae_at_60 = peak, mae
        if hold_m == 120:
            peak_at_120, mae_at_120 = peak, mae
        if hold_m == 240:
            peak_at_240, mae_at_240 = peak, mae
        if hold_m > 60:
            bars_after_h1 += 1
            if rc < 0:
                red_after_h1 += 1

        if hold_m in (1, 5, 10, 15, 30, 45, 60, 90, 120, 180, 240, 300, 360, 420, 447) or (
            first["adv5"] and hold_m == first["adv5"]["hold_m"]
        ):
            milestones.append(
                {
                    "hold_m": int(hold_m),
                    "bj": _bj(ts)[11:16],
                    "peak_pct": round(peak * 100, 3),
                    "mae_pct": round(mae * 100, 3),
                    "rc_pct": round(rc * 100, 3),
                    "o": o,
                    "h": h,
                    "l": l,
                    "c": c,
                }
            )
        path.append(
            {
                "t": ts,
                "hold_m": int(hold_m),
                "peak": round(peak, 5),
                "mae": round(mae, 5),
                "rc": round(rc, 5),
            }
        )

    hold_total_m = (sl_ms - entry_ms) // 60_000
    # Would existing knives fire before SL?
    knives = {
        "cap_exit": {
            "need": "long peak[2%,3) + after-peak close≥+1% + hold[35,65) + mae≥5% rc≤−5%",
            "peak_pct": round(peak * 100, 3),
            "peak_m": peak_m,
            "max_rc_after_peak2": (
                None
                if max_rc_after_peak2 is None
                else round(max_rc_after_peak2, 4)
            ),
            "note": "本单峰若≥3%或 hold 窗在 35–65 已过仍未 mae5→盖不住跨小时",
        },
        "sm08L": {"need": "peak<1% + mae≥8%", "hit": peak < 0.01 and mae >= 0.08},
        "fart": {"need": "peak[0.5%,1) + hold≥60", "hit": False},
        "h60": {"need": "peak[0.2%,1) + hold[40,60)", "hit": False},
        "aave": {"need": "hold≥4h soft8", "hit": "check path"},
        "wif": {"need": "peak<0.5% + mae3 then ≥600m", "hit": False},
        "pnut": {"need": "early soft + mae5@≥600", "hit": False},
        "vh/park4/fade3/act10": {"need": "multi-hour process", "hit": "see shape"},
        "bera/aixbt/dood": {"need": "short only", "hit": False},
    }

    # cap_exit would need peak in [2%,3) during hold 35-65 with mae5
    cap_would = False
    if peak_m is not None and 0.02 <= peak < 0.03:
        # scan path for fire window
        for p in path:
            hm = int(p["hold_m"])
            if (
                35 <= hm < 65
                and float(p["mae"]) >= 0.05
                and float(p["rc"]) <= -0.05
                and max_rc_after_peak2 is not None
                and max_rc_after_peak2 >= 0.01
            ):
                cap_would = True
                break
    knives["cap_exit"]["would_fire_before_sl"] = cap_would

    out = {
        "seed": {
            "inst": INST,
            "side": "long",
            "entry": ENTRY,
            "entry_bj": ENTRY_TS.strftime("%Y-%m-%d %H:%M:%S"),
            "sl_bj": SL_TS.strftime("%Y-%m-%d %H:%M:%S"),
            "hold_m": int(hold_total_m),
            "note": "live D multi-acct LONG CAP 01:00 → SL 08:27 (~10% px)",
        },
        "shape": {
            "peak_pct": round(peak * 100, 3),
            "peak_m": peak_m,
            "mae_pct": round(mae * 100, 3),
            "mae_m": mae_m,
            "peak_at_60_pct": round(peak_at_60 * 100, 3),
            "mae_at_60_pct": round(mae_at_60 * 100, 3),
            "peak_at_120_pct": round(peak_at_120 * 100, 3),
            "mae_at_120_pct": round(mae_at_120 * 100, 3),
            "peak_at_240_pct": round(peak_at_240 * 100, 3),
            "mae_at_240_pct": round(mae_at_240 * 100, 3),
            "eased_after_peak2": eased_after_peak,
            "max_rc_after_peak2": (
                None
                if max_rc_after_peak2 is None
                else round(max_rc_after_peak2, 4)
            ),
            "red_frac_after_h1": (
                round(red_after_h1 / bars_after_h1, 3) if bars_after_h1 else None
            ),
            "narrative": (
                "01点开多 → 若早段有软峰再跨多小时磨到SL；"
                "与10/26 CAP（49m内峰2.5%瀑布）不同：本单持仓~7.5h。"
            ),
        },
        "first_touch": first,
        "milestones": milestones,
        "knives": knives,
        "gap": (
            "若峰早段已≥3%或未在[35,65)窗内摸到 mae5+rc−5，则现网 cap_exit 打不中；"
            "浅峰刀/长磨刀也可能对不上。需要新过程刀才盖「跨小时软峰→慢磨SL」。"
        ),
        "n_1m": len(path),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out["seed"], ensure_ascii=False))
    print(json.dumps(out["shape"], ensure_ascii=False, indent=2))
    print("first", json.dumps(first, ensure_ascii=False))
    print("cap_would", cap_would)
    print("milestones n", len(milestones))
    for m in milestones:
        print(
            f"  {m['bj']} +{m['hold_m']}m peak={m['peak_pct']:.2f}% "
            f"mae={m['mae_pct']:.2f}% rc={m['rc_pct']:.2f}%"
        )
    print("OUT", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
