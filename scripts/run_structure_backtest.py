#!/usr/bin/env python3
"""Structure per-kind backtest + focused param sweep → recommend_structure.json."""
from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import load_or_fetch  # noqa: E402
from okxuai.structure_backtest import (  # noqa: E402
    baseline_overrides,
    default_diff_overrides,
    run_structure_backtest,
)

RUNS = ROOT / "runs"
MAX_DD = 25.0
MARGIN = 300.0
LEVER = 20.0


def brief(r) -> dict:
    return {
        "ret_pct": round(r.ret_pct, 2),
        "max_dd_pct": round(r.max_dd_pct, 2),
        "score": round(r.score(), 3),
        "trades": r.trades,
        "win_rate": round((r.wins / r.trades) if r.trades else 0.0, 3),
        "by_kind": {
            k: {
                "pnl": round(v.get("pnl", 0), 2),
                "trades": v.get("trades", 0),
                "bars_active": v.get("bars_active", 0),
                "orders_posted": v.get("orders_posted", 0),
            }
            for k, v in (r.by_kind or {}).items()
        },
    }


def grid_candidates() -> list[dict[str, dict]]:
    """Focused grid: emphasize channel_up / tight; keep wide/mid small."""
    base = default_diff_overrides()
    out = [base]

    # channel_up variants
    for lots, tp_frac, tp in [(2, 0.65, 12.0), (2, 0.70, 14.0), (1, 0.60, 10.0)]:
        ov = {k: dict(v) for k, v in base.items()}
        ov["channel_up"] = {
            **ov["channel_up"],
            "max_lots": lots,
            "tp_frac": tp_frac,
            "take_profit": tp,
        }
        out.append(ov)

    # tight variants
    for tp, lots in [(4.0, 2), (5.0, 2), (6.0, 1)]:
        ov = {k: dict(v) for k, v in base.items()}
        ov["dense_tight"] = {**ov["dense_tight"], "take_profit": tp, "max_lots": lots}
        out.append(ov)

    # lean: only channel_up + dense_tight
    lean = {k: dict(v) for k, v in base.items()}
    lean["dense_wide"]["max_lots"] = 0
    lean["dense_mid"]["max_lots"] = 0
    lean["channel_down"]["max_lots"] = 0
    out.append(lean)

    lean2 = {k: dict(v) for k, v in lean.items()}
    lean2["channel_up"] = {
        **lean2["channel_up"],
        "max_lots": 2,
        "tp_frac": 0.70,
        "take_profit": 14.0,
    }
    out.append(lean2)

    # channel_up only
    cu_only = {k: dict(v) for k, v in lean2.items()}
    cu_only["dense_tight"]["max_lots"] = 0
    out.append(cu_only)

    # unique by json
    seen = set()
    uniq = []
    for ov in out:
        key = json.dumps(ov, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(ov)
    return uniq


def main() -> int:
    RUNS.mkdir(parents=True, exist_ok=True)
    rows = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    candles = rows[-900:] if len(rows) > 900 else rows
    print(f"bars={len(candles)}")

    base = run_structure_backtest(
        candles, risk_overrides=baseline_overrides(), margin=MARGIN, lever=LEVER
    )
    diff0 = run_structure_backtest(
        candles, risk_overrides=default_diff_overrides(), margin=MARGIN, lever=LEVER
    )
    print("baseline", brief(base))
    print("diff_default", brief(diff0))

    best = default_diff_overrides()
    best_r = diff0
    tested = 0
    for ov in grid_candidates():
        tested += 1
        r = run_structure_backtest(candles, risk_overrides=ov, margin=MARGIN, lever=LEVER)
        # prefer under dd gate; else keep best score among all
        under = r.max_dd_pct <= MAX_DD
        best_under = best_r.max_dd_pct <= MAX_DD
        if under and not best_under:
            best, best_r = ov, r
        elif under and best_under and r.ret_pct > best_r.ret_pct:
            best, best_r = ov, r
        elif not under and not best_under and r.score() > best_r.score():
            best, best_r = ov, r

    print("selected", brief(best_r), "dd_ok", best_r.max_dd_pct <= MAX_DD)

    report = {
        "bars": len(candles),
        "margin": MARGIN,
        "lever": LEVER,
        "max_dd_gate": MAX_DD,
        "tested": tested,
        "baseline": brief(base),
        "diff_default": brief(diff0),
        "best": brief(best_r),
        "best_overrides": best,
        "improved_vs_baseline": best_r.ret_pct > base.ret_pct,
        "dd_gate_ok": best_r.max_dd_pct <= MAX_DD,
    }
    (RUNS / "structure_backtest_latest.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    rec = {
        "params": {
            "strategy": "structure_per_kind",
            "overlay_enabled": False,
            "use_15m_assist": True,
            "break_confirm_bars": 1,
            "poll_sec": 20.0,
            "lever": LEVER,
            "max_margin_usdt": MARGIN,
            "attach_sl": True,
            "tight_max": 22.0,
            "mid_max": 35.0,
            **best,
        },
        "note": "分型差异化；软定界默认可分类不交易；分账优胜写入；通道↑回踩+加仓",
        "backtest": brief(best_r),
        "baseline_backtest": brief(base),
    }
    (RUNS / "recommend_structure.json").write_text(
        json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"wrote {RUNS / 'recommend_structure.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
