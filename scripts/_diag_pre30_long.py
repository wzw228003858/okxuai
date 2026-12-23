# -*- coding: utf-8 -*-
"""Long entries: how far price already ran in the minutes before fill.

Local 1m only. AKE live 2026-10-17 01:00 was +13.2% from the 00:30 open.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "F_diag_pre30_long.json"


def px_at(bars, ts_list, t_ms: int):
    """Open of the 1m bar that contains t_ms, else None."""
    lo, hi = 0, len(ts_list)
    while lo < hi:
        mid = (lo + hi) // 2
        if ts_list[mid] + 60_000 <= t_ms:
            lo = mid + 1
        else:
            hi = mid
    if lo >= len(bars):
        return None
    bt, o, h, l, c = bars[lo]
    if bt <= t_ms < bt + 60_000:
        return o, h, l, c, bt
    return None


def main() -> None:
    files = sorted((ROOT / "runs" / "bt_flows").glob("F_trades_A_bj01_sm_h60_*.json"))
    trades = []
    for f in files:
        trades.extend(json.loads(f.read_text(encoding="utf-8")))
    longs = [t for t in trades if str(t.get("side") or "").lower() == "long"]
    by_inst: dict[str, list] = {}
    for t in longs:
        by_inst.setdefault(str(t["inst"]), []).append(t)

    rows = []
    missing = 0
    for inst, legs in by_inst.items():
        raw = load_stored_candles(inst, "1m") or []
        bars = []
        for r in raw:
            try:
                bars.append(
                    (
                        int(float(r[0])),
                        float(r[1]),
                        float(r[2]),
                        float(r[3]),
                        float(r[4]),
                    )
                )
            except Exception:
                continue
        bars.sort()
        ts = [b[0] for b in bars]
        for t in legs:
            entry = float(t["entry_px"])
            t0 = int(t["entry_ts"])
            if entry <= 0:
                continue
            w = {}
            ok = True
            for name, mins in (("m30", 30), ("m20", 20), ("m15", 15), ("m10", 10)):
                hit = px_at(bars, ts, t0 - mins * 60_000)
                if hit is None:
                    ok = False
                    break
                w[name] = (entry - hit[0]) / hit[0]
            if not ok:
                missing += 1
                continue
            # path inside the 30m: open at -30, close at -15, and max 1m up-bar
            o30 = px_at(bars, ts, t0 - 30 * 60_000)
            o15 = px_at(bars, ts, t0 - 15 * 60_000)
            # max single-minute (close-open)/open in [t0-30m, t0)
            mx = 0.0
            lo_i, hi_i = 0, len(ts)
            start = t0 - 30 * 60_000
            while lo_i < hi_i:
                mid = (lo_i + hi_i) // 2
                if ts[mid] < start:
                    lo_i = mid + 1
                else:
                    hi_i = mid
            for i in range(lo_i, len(bars)):
                bt, o, h, l, c = bars[i]
                if bt >= t0:
                    break
                if o > 0:
                    mx = max(mx, (c - o) / o, (h - o) / o)
            rows.append(
                {
                    "inst": inst,
                    "entry_ts": t0,
                    "reason": t.get("reason"),
                    "pnl": float(t.get("pnl") or 0),
                    "m30": w["m30"],
                    "m20": w["m20"],
                    "m15": w["m15"],
                    "m10": w["m10"],
                    "late15": (entry - o15[0]) / o15[0],
                    "early15": (o15[0] - o30[0]) / o30[0],
                    "max1m": mx,
                }
            )

    def cut(pred):
        hit = [r for r in rows if pred(r)]
        win = [r for r in hit if r["pnl"] > 0]
        lose = [r for r in hit if r["pnl"] <= 0]
        sl = [r for r in hit if r["reason"] == "sl"]
        trail = [r for r in hit if r["reason"] == "trail"]
        return {
            "n": len(hit),
            "win_n": len(win),
            "win_pnl": round(sum(r["pnl"] for r in win), 1),
            "lose_n": len(lose),
            "lose_pnl": round(sum(r["pnl"] for r in lose), 1),
            "net": round(sum(r["pnl"] for r in hit), 1),
            "sl_n": len(sl),
            "sl_pnl": round(sum(r["pnl"] for r in sl), 1),
            "trail_n": len(trail),
            "trail_pnl": round(sum(r["pnl"] for r in trail), 1),
        }

    rules = {
        "m30_ge_8": cut(lambda r: r["m30"] >= 0.08),
        "m30_ge_10": cut(lambda r: r["m30"] >= 0.10),
        "m30_ge_12": cut(lambda r: r["m30"] >= 0.12),
        "m30_ge_13": cut(lambda r: r["m30"] >= 0.13),
        "m20_ge_10": cut(lambda r: r["m20"] >= 0.10),
        "m20_ge_12": cut(lambda r: r["m20"] >= 0.12),
        "m15_ge_8": cut(lambda r: r["m15"] >= 0.08),
        "m15_ge_10": cut(lambda r: r["m15"] >= 0.10),
        "m10_ge_8": cut(lambda r: r["m10"] >= 0.08),
        "back_m30_10_late15_6": cut(lambda r: r["m30"] >= 0.10 and r["late15"] >= 0.06 and r["early15"] < 0.03),
        "back_m30_12_late15_8": cut(lambda r: r["m30"] >= 0.12 and r["late15"] >= 0.08 and r["early15"] < 0.04),
        "m20_12_and_max1m_3": cut(lambda r: r["m20"] >= 0.12 and r["max1m"] >= 0.03),
    }
    # examples for the AKE-like bar: m30>=12%
    ex = sorted([r for r in rows if r["m30"] >= 0.12], key=lambda r: r["pnl"])
    payload = {
        "n_long": len(longs),
        "n_with_1m": len(rows),
        "missing_1m": missing,
        "rules": rules,
        "m30_ge_12_worst": [
            {k: (round(r[k], 4) if isinstance(r[k], float) else r[k]) for k in r}
            for r in ex[:12]
        ],
        "m30_ge_12_best": [
            {k: (round(r[k], 4) if isinstance(r[k], float) else r[k]) for k in r}
            for r in ex[-8:]
        ],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("longs", len(longs), "with_1m", len(rows), "missing", missing)
    for k, v in rules.items():
        print(k, v)


if __name__ == "__main__":
    main()
