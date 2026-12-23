#!/usr/bin/env python3
"""Compare structure backtest with gates on vs off (no recommend overwrite)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import load_or_fetch  # noqa: E402
from okxuai.structure_backtest import default_diff_overrides, run_structure_backtest  # noqa: E402
from okxuai.structure_gates import load_or_build_eur_proxy  # noqa: E402

RUNS = ROOT / "runs"
MARGIN = 300.0
LEVER = 20.0


def brief(r) -> dict:
    p = r.params or {}
    return {
        "ret_pct": round(r.ret_pct, 2),
        "max_dd_pct": round(r.max_dd_pct, 2),
        "score": round(r.score(), 3),
        "trades": r.trades,
        "gate_halts": p.get("gate_halts"),
        "dxy_blocks": p.get("dxy_blocks"),
        "eur_bars": p.get("eur_bars"),
        "by_kind": {
            k: {"pnl": round(v.get("pnl", 0), 2), "trades": v.get("trades", 0)}
            for k, v in (r.by_kind or {}).items()
        },
    }


def main() -> int:
    rows = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    candles = rows[-900:] if len(rows) > 900 else rows
    eur: list = []
    try:
        eur = load_or_build_eur_proxy(months=14, force=False)
        print(f"eur_proxy_1d_bars={len(eur)}")
    except Exception as e:
        print(f"eur proxy failed (DXY will be neutral): {e}")

    # channel_up only (current recommend lean)
    ov = default_diff_overrides()
    for k in ("dense_wide", "dense_mid", "dense_tight", "channel_down"):
        ov[k] = {**ov[k], "max_lots": 0}
    ov["channel_up"] = {**ov["channel_up"], "max_lots": 2, "tp_frac": 0.70, "take_profit": 14.0}

    print(f"xau_bars={len(candles)}")
    off = run_structure_backtest(
        candles,
        risk_overrides=ov,
        margin=MARGIN,
        lever=LEVER,
        use_dxy_bias=False,
        use_news_halt=False,
        eur_candles=None,
        break_confirm_bars=1,
    )
    on = run_structure_backtest(
        candles,
        risk_overrides=ov,
        margin=MARGIN,
        lever=LEVER,
        use_dxy_bias=True,
        use_news_halt=True,
        eur_candles=eur,
        break_confirm_bars=1,
    )
    report = {
        "bars": len(candles),
        "gates_off": brief(off),
        "gates_on": brief(on),
        "delta_ret_pp": round(on.ret_pct - off.ret_pct, 2),
        "delta_dd_pp": round(on.max_dd_pct - off.max_dd_pct, 2),
    }
    RUNS.mkdir(parents=True, exist_ok=True)
    path = RUNS / "structure_gates_compare.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
