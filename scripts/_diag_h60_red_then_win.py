"""h60 monthly trades: winners that went red first, then exited green.

Uses local 1m only (no HTTP). MAE is the adverse wick vs entry, same sign
convention as the engine (long: (entry-low)/entry, short: (high-entry)/entry).
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from okxuai.history import load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "F_diag_h60_red_then_win.json"
EPS = 1e-4  # 1 bp; ignore dust


def _pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    ys = sorted(xs)
    i = min(len(ys) - 1, max(0, int(round((len(ys) - 1) * p))))
    return ys[i]


def _summ(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "p50": round(_pct(xs, 0.50) * 100, 2),
        "p75": round(_pct(xs, 0.75) * 100, 2),
        "p90": round(_pct(xs, 0.90) * 100, 2),
        "p95": round(_pct(xs, 0.95) * 100, 2),
        "max": round(max(xs) * 100, 2),
        "mean": round(sum(xs) / len(xs) * 100, 2),
    }


def main() -> None:
    files = sorted((ROOT / "runs" / "bt_flows").glob("F_trades_A_bj01_sm_h60_*.json"))
    trades: list[dict] = []
    for f in files:
        trades.extend(json.loads(f.read_text(encoding="utf-8")))
    wins = [t for t in trades if float(t.get("pnl") or 0) > 0]
    by_inst: dict[str, list[dict]] = {}
    for t in wins:
        by_inst.setdefault(str(t["inst"]), []).append(t)

    rows = []
    missing = 0
    for inst, legs in by_inst.items():
        try:
            raw = load_stored_candles(inst, "1m")
        except Exception:
            raw = []
        if not raw:
            missing += len(legs)
            continue
        bars = []
        for r in raw:
            try:
                bars.append((int(float(r[0])), float(r[2]), float(r[3]), float(r[4])))
            except Exception:
                continue
        bars.sort()
        ts = [b[0] for b in bars]
        for t in legs:
            entry = float(t["entry_px"])
            if entry <= 0:
                continue
            side = str(t.get("side") or "short").lower()
            is_long = side == "long"
            t0 = int(t["entry_ts"])
            t1 = int(t["exit_ts"])
            i0 = 0
            # first bar whose minute still open at/after entry
            lo, hi = 0, len(ts)
            while lo < hi:
                mid = (lo + hi) // 2
                if ts[mid] + 59_999 < t0:
                    lo = mid + 1
                else:
                    hi = mid
            mae = 0.0
            mfe = 0.0
            mae_close = 0.0
            first_red = None
            first_green = None
            mae_at = None
            n_bars = 0
            for i in range(lo, len(bars)):
                bt, h, l, c = bars[i]
                if bt >= t1 and bt >= t0:
                    break
                if bt + 59_999 < t0:
                    continue
                n_bars += 1
                if is_long:
                    fav = (h - entry) / entry
                    adv = (entry - l) / entry
                    rc = (c - entry) / entry
                else:
                    fav = (entry - l) / entry
                    adv = (h - entry) / entry
                    rc = (entry - c) / entry
                if adv > mae:
                    mae = adv
                    mae_at = bt
                if fav > mfe:
                    mfe = fav
                if -rc > mae_close:
                    mae_close = -rc
                if first_red is None and rc < -EPS:
                    first_red = bt
                if first_green is None and rc > EPS:
                    first_green = bt
            red_then = (
                first_red is not None
                and (first_green is None or first_red < first_green)
            )
            rows.append(
                {
                    "inst": inst,
                    "side": side,
                    "entry_bj": t.get("entry_bj"),
                    "exit_bj": t.get("exit_bj"),
                    "reason": t.get("reason"),
                    "pnl": round(float(t["pnl"]), 2),
                    "px_ret": round(float(t.get("px_ret") or 0) * 100, 2),
                    "mae": round(mae * 100, 3),
                    "mae_close": round(max(0.0, mae_close) * 100, 3),
                    "mfe": round(mfe * 100, 3),
                    "red_then": red_then,
                    "ever_red_close": first_red is not None,
                    "n_bars": n_bars,
                    "hold_h": t.get("hold_h"),
                }
            )

    red = [r for r in rows if r["red_then"] and r["mae"] > 0]
    ever = [r for r in rows if r["ever_red_close"]]
    never = [r for r in rows if not r["ever_red_close"]]

    def bucket(xs: list[dict]) -> dict:
        edges = [0, 0.5, 1, 2, 3, 5, 8, 10, 100]
        labels = ["0-0.5", "0.5-1", "1-2", "2-3", "3-5", "5-8", "8-10", ">=10"]
        c = Counter()
        pnl = Counter()
        for r in xs:
            m = r["mae"]
            for a, b, lab in zip(edges, edges[1:], labels):
                if a <= m < b or (b == 100 and m >= a):
                    c[lab] += 1
                    pnl[lab] += r["pnl"]
                    break
        return {lab: {"n": c[lab], "pnl": round(pnl[lab], 1)} for lab in labels}

    deepest = sorted(rows, key=lambda r: -r["mae"])[:15]
    out = {
        "book": "F_trades_A_bj01_sm_h60 monthly reseed oct25-sep26",
        "wins": len(rows),
        "missing_1m": missing,
        "mae_eq_0": sum(1 for r in rows if r["mae"] <= 0),
        "mae_wick_all_wins_pct": _summ([r["mae"] / 100 for r in rows]),
        "mae_close_all_wins_pct": _summ([r["mae_close"] / 100 for r in rows]),
        "buckets_mae_wick_all_wins": bucket(rows),
        "by_reason_all_wins": dict(Counter(r["reason"] for r in rows)),
        "by_side_all_wins": dict(Counter(r["side"] for r in rows)),
        "red_then_win": len(red),
        "ever_red_close_then_win": len(ever),
        "never_red_close": len(never),
        "deepest": deepest,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in out if k != "deepest"}, ensure_ascii=False, indent=2))
    print("deepest", json.dumps(deepest[:8], ensure_ascii=False))


if __name__ == "__main__":
    main()
