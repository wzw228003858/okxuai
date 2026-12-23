# -*- coding: utf-8 -*-
"""Jan-Sep 2025 sleeve trades: hour-1 longs that ripped then dumped like AKE."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_y25e_ake_shape.json"


def bj_hour(t_ms: int) -> int:
    return ((t_ms // 1000) + 8 * 3600) // 3600 % 24


def px_open(bars, ts, t_ms: int):
    lo, hi = 0, len(ts)
    while lo < hi:
        mid = (lo + hi) // 2
        if ts[mid] + 60_000 <= t_ms:
            lo = mid + 1
        else:
            hi = mid
    if lo >= len(bars):
        return None
    bt, o, h, l, c = bars[lo]
    if bt <= t_ms < bt + 60_000:
        return o
    return None


def first15(bars, ts, t0: int, entry: float):
    lo, hi = 0, len(ts)
    while lo < hi:
        mid = (lo + hi) // 2
        if ts[mid] + 59_999 < t0:
            lo = mid + 1
        else:
            hi = mid
    mfe = mae = 0.0
    worst_c = 0.0
    c15 = None
    seen = False
    for i in range(lo, len(bars)):
        bt, o, h, l, c = bars[i]
        if bt + 59_999 < t0:
            continue
        hold = int((bt - t0) / 60_000)
        if hold > 15:
            break
        seen = True
        mfe = max(mfe, (h - entry) / entry)
        mae = max(mae, (entry - l) / entry)
        rc = (c - entry) / entry
        worst_c = min(worst_c, rc)
        if hold == 15:
            c15 = rc
    if not seen:
        return None
    return {"mfe15": mfe, "mae15": mae, "worst_c15": worst_c, "c15": c15}


def main() -> None:
    files = sorted(FLOW.glob("F_trades_A_bj01_sm_slv06_y25e_*.json"))
    trades = []
    for f in files:
        trades.extend(json.loads(f.read_text(encoding="utf-8")))
    longs = [t for t in trades if str(t.get("side") or "").lower() == "long"]
    h1 = [t for t in longs if bj_hour(int(t["entry_ts"])) == 1]
    by_inst: dict[str, list] = {}
    for t in h1:
        by_inst.setdefault(str(t["inst"]), []).append(t)

    rows = []
    missing = 0
    for inst, legs in by_inst.items():
        raw = load_stored_candles(inst, "1m") or []
        bars = []
        for r in raw:
            try:
                bars.append(
                    (int(float(r[0])), float(r[1]), float(r[2]), float(r[3]), float(r[4]))
                )
            except Exception:
                continue
        bars.sort()
        ts = [b[0] for b in bars]
        for t in legs:
            entry = float(t["entry_px"])
            t0 = int(t["entry_ts"])
            o30 = px_open(bars, ts, t0 - 30 * 60_000) if entry > 0 else None
            if o30 is None or o30 <= 0:
                missing += 1
                continue
            m30 = (entry - o30) / o30
            path = first15(bars, ts, t0, entry)
            rows.append(
                {
                    "inst": inst.split("-")[0],
                    "entry_bj": t.get("entry_bj"),
                    "reason": t.get("reason"),
                    "pnl": round(float(t.get("pnl") or 0), 1),
                    "m30": round(m30 * 100, 1),
                    "path": None
                    if path is None
                    else {k: (None if v is None else round(v * 100, 2)) for k, v in path.items()},
                }
            )

    def ake_like(r):
        p = r["path"] or {}
        c15 = p.get("c15")
        mae = p.get("mae15")
        return r["m30"] >= 12 and (
            (c15 is not None and c15 <= -5) or (mae is not None and mae >= 7 and (p.get("mfe15") or 99) < 2)
        )

    rip = [r for r in rows if r["m30"] >= 12]
    like = [r for r in rows if ake_like(r)]
    losers = [r for r in like if r["pnl"] <= 0]
    payload = {
        "n_trades": len(trades),
        "n_long": len(longs),
        "n_h1_long": len(h1),
        "missing_1m": missing,
        "h1_m30_ge12": {
            "n": len(rip),
            "net": round(sum(r["pnl"] for r in rip), 1),
            "lose_n": sum(1 for r in rip if r["pnl"] <= 0),
            "rows": sorted(rip, key=lambda r: r["pnl"]),
        },
        "ake_like": {
            "n": len(like),
            "lose_n": len(losers),
            "lose_pnl": round(sum(r["pnl"] for r in losers), 1),
            "rows": sorted(like, key=lambda r: r["pnl"]),
        },
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("trades", len(trades), "h1_long", len(h1), "missing", missing)
    print("m30>=12", payload["h1_m30_ge12"]["n"], "net", payload["h1_m30_ge12"]["net"], "lose", payload["h1_m30_ge12"]["lose_n"])
    print("ake_like", payload["ake_like"]["n"], "lose", payload["ake_like"]["lose_n"], "lose_pnl", payload["ake_like"]["lose_pnl"])
    for r in payload["ake_like"]["rows"]:
        print(" ", r)


if __name__ == "__main__":
    main()
