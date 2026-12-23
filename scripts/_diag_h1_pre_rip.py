# -*- coding: utf-8 -*-
"""Hour-1 longs only: prior 30m / prior 60m rip vs outcome.

AKE was a 01:00 long after +13% in the preceding 30m and +12.6% from 00:00.
Local 1m, h60 monthly tapes. No HTTP.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "F_diag_h1_pre_rip.json"


def px_at(bars, ts_list, t_ms: int):
    lo, hi = 0, len(ts_list)
    while lo < hi:
        mid = (lo + hi) // 2
        if ts_list[mid] + 60_000 <= t_ms:
            lo = mid + 1
        else:
            hi = mid
    if lo >= len(bars):
        return None
    bt, o = bars[lo]
    if bt <= t_ms < bt + 60_000:
        return o
    return None


def bj_hour(t_ms: int) -> int:
    return ((t_ms // 1000) + 8 * 3600) // 3600 % 24


def pack(rows):
    win = [r for r in rows if r["pnl"] > 0]
    lose = [r for r in rows if r["pnl"] <= 0]
    sl = [r for r in rows if r["reason"] == "sl"]
    trail = [r for r in rows if r["reason"] == "trail"]
    return {
        "n": len(rows),
        "win_n": len(win),
        "win_pnl": round(sum(r["pnl"] for r in win), 1),
        "lose_n": len(lose),
        "lose_pnl": round(sum(r["pnl"] for r in lose), 1),
        "net": round(sum(r["pnl"] for r in rows), 1),
        "sl_n": len(sl),
        "sl_pnl": round(sum(r["pnl"] for r in sl), 1),
        "trail_n": len(trail),
        "trail_pnl": round(sum(r["pnl"] for r in trail), 1),
    }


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
                bars.append((int(float(r[0])), float(r[1])))
            except Exception:
                continue
        bars.sort()
        ts = [b[0] for b in bars]
        for t in legs:
            entry = float(t["entry_px"])
            t0 = int(t["entry_ts"])
            if entry <= 0:
                continue
            o30 = px_at(bars, ts, t0 - 30 * 60_000)
            o60 = px_at(bars, ts, t0 - 60 * 60_000)
            if o30 is None or o60 is None or o30 <= 0 or o60 <= 0:
                missing += 1
                continue
            rows.append(
                {
                    "inst": inst.split("-")[0],
                    "hour": bj_hour(t0),
                    "entry_bj": t.get("entry_bj"),
                    "reason": t.get("reason"),
                    "pnl": float(t.get("pnl") or 0),
                    "m30": (entry - o30) / o30,
                    "m60": (entry - o60) / o60,
                }
            )

    def rules_for(hour: int):
        sub = [r for r in rows if r["hour"] == hour]
        out = {"all": pack(sub)}
        for name, pred in (
            ("m30_ge_8", lambda r: r["m30"] >= 0.08),
            ("m30_ge_10", lambda r: r["m30"] >= 0.10),
            ("m30_ge_12", lambda r: r["m30"] >= 0.12),
            ("m30_ge_13", lambda r: r["m30"] >= 0.13),
            ("m60_ge_8", lambda r: r["m60"] >= 0.08),
            ("m60_ge_10", lambda r: r["m60"] >= 0.10),
            ("m60_ge_12", lambda r: r["m60"] >= 0.12),
            ("m60_ge_15", lambda r: r["m60"] >= 0.15),
        ):
            hit = [r for r in sub if pred(r)]
            out[name] = pack(hit)
            out[name]["names"] = [
                {
                    "inst": r["inst"],
                    "entry_bj": r["entry_bj"],
                    "reason": r["reason"],
                    "pnl": round(r["pnl"], 1),
                    "m30": round(r["m30"] * 100, 1),
                    "m60": round(r["m60"] * 100, 1),
                }
                for r in sorted(hit, key=lambda z: z["pnl"])[:8]
            ]
        return out

    payload = {
        "n_long": len(longs),
        "n_with_1m": len(rows),
        "missing": missing,
        "by_hour_n": {
            str(h): sum(1 for r in rows if r["hour"] == h) for h in sorted({r["hour"] for r in rows})
        },
        "h1": rules_for(1),
        "h0": rules_for(0),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("rows", len(rows), "missing", missing, "hours", payload["by_hour_n"])
    for label in ("h1", "h0"):
        print("==", label, "all", payload[label]["all"])
        for k, v in payload[label].items():
            if k == "all":
                continue
            print(label, k, {x: v[x] for x in v if x != "names"})


if __name__ == "__main__":
    main()
