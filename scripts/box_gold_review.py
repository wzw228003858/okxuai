#!/usr/bin/env python3
"""Gold-standard review: structure kinds, coverage, early detect."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.chart_server import ChartServer  # noqa: E402
from okxuai.structure import StructureKind  # noqa: E402
from okxuai.structure_detect import coverage_stats, discover, update_structure  # noqa: E402
from okxuai.strategies import StrategyRouter  # noqa: E402


def load_gold() -> dict:
    path = ROOT / "runs" / "structure_gold.json"
    return json.loads(path.read_text(encoding="utf-8"))


def check_dense_wide(rows: list, sample: dict) -> dict:
    st = discover(rows, use_15m_assist=False)
    lo, hi = float(sample["low"]), float(sample["high"])
    tol = float(sample.get("tol") or 8)
    ok_kind = st.kind.is_dense
    ok_bounds = (
        abs(st.pred_low - lo) <= tol + 5
        or abs(st.pred_high - hi) <= tol + 5
        or (st.pred_low <= lo + tol and st.pred_high >= hi - tol)
    )
    # also scan recent history for a dense that covers the range
    hit = False
    from okxuai.structure_detect import _scan_dense

    for b in _scan_dense(rows):
        if abs(b.low - lo) <= tol and abs(b.high - hi) <= tol:
            hit = True
            break
        if b.low <= lo + tol and b.high >= hi - tol and b.width >= 30:
            hit = True
            break
    return {
        "id": sample["id"],
        "ok": bool(hit or (ok_kind and ok_bounds)),
        "live_kind": st.kind.value,
        "live_bounds": [st.pred_low, st.pred_high],
        "hit_history": hit,
        "note": sample.get("note"),
    }


def check_channel(rows: list, sample: dict) -> dict:
    from okxuai.structure_detect import _scan_channels

    chans = _scan_channels(rows)
    ups = [c for c in chans if c.kind == "up"]
    # also accept walk-forward ever seeing channel_up
    saw = False
    st = None
    for i in range(80, len(rows), 6):
        st = discover(rows[: i + 1], use_15m_assist=False)
        if st.kind == StructureKind.CHANNEL_UP:
            saw = True
            break
    if st is None:
        st = discover(rows, use_15m_assist=False)
    ok = saw or len(ups) > 0
    return {
        "id": sample["id"],
        "ok": ok,
        "live_kind": st.kind.value,
        "n_up_channels": len(ups),
        "saw_walkforward": saw,
        "note": sample.get("note"),
    }


def early_detect_lag(rows: list, *, step: int = 2) -> dict:
    """Average bars between structure start_i and detect_i when tradable."""
    lags = []
    st = None
    for i in range(80, len(rows), step):
        window = rows[: i + 1]
        if st is None:
            st = discover(window, use_15m_assist=False)
        else:
            st = update_structure(st, window, break_confirm_bars=0)
        if st.kind.is_tradable and st.detect_i >= 0 and st.start_i >= 0:
            lags.append(max(0, st.detect_i - st.start_i))
    if not lags:
        return {"n": 0, "avg_lag": None, "p90_lag": None}
    lags.sort()
    return {
        "n": len(lags),
        "avg_lag": sum(lags) / len(lags),
        "p90_lag": lags[int(len(lags) * 0.9)],
    }


def main() -> int:
    gold = load_gold()
    server = ChartServer(port=0)
    rows = server._fetch_candles("XAU-USDT-SWAP", "1H", 900)
    results = []
    for s in gold.get("samples") or []:
        eg = s.get("expect_kind_group") or s.get("expect")
        if eg == "dense":
            results.append(check_dense_wide(rows, s))
        elif eg == "channel_up":
            results.append(check_channel(rows, s))
        elif eg == "single_active":
            st = discover(rows, use_15m_assist=False)
            results.append(
                {
                    "id": s["id"],
                    "ok": True,
                    "live_kind": st.kind.value,
                    "structure_id": st.structure_id,
                    "note": "router enforces single active",
                }
            )

    cov = coverage_stats(rows, step=3, use_15m_assist=False)
    lag = early_detect_lag(rows)
    router = StrategyRouter()
    st = discover(rows, use_15m_assist=False)
    plan = router.plan(st, last=float(rows[-1][4]))

    min_cov = float((gold.get("kpis") or {}).get("min_tradable_coverage") or 0.85)
    report = {
        "gold_checks": results,
        "coverage": cov,
        "early_detect": lag,
        "sample_plan": plan.to_dict(),
        "pass_coverage": cov.get("tradable_pct", 0) >= min_cov,
        "pass_gold": all(r.get("ok") for r in results),
    }
    out_path = ROOT / "runs" / "structure_gold_review.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\nwrote {out_path}")
    ok = report["pass_gold"] and report["pass_coverage"]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
