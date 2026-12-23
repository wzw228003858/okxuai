#!/usr/bin/env python3
"""Tune structure params by amplitude (dense tiers) and curvature (channel mild/steep).

Default backtest margin=268 (live seed equity), lever=20, max_dd<=25%.
Writes runs/structure_amp_curve_tune.json and updates recommend_structure.json.
"""
from __future__ import annotations

import copy
import itertools
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import load_or_fetch  # noqa: E402
from okxuai.structure import set_dense_thresholds  # noqa: E402
from okxuai.structure_backtest import (  # noqa: E402
    default_diff_overrides,
    run_structure_backtest,
)
from okxuai.structure_gates import load_or_build_eur_proxy  # noqa: E402

RUNS = ROOT / "runs"
MARGIN = 268.0  # live starting equity
LEVER = 20.0
MAX_DD = 25.0
MIN_TRADES = 3


def brief(r) -> dict[str, Any]:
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


def _blank_ov() -> dict[str, dict[str, Any]]:
    base = default_diff_overrides()
    for k in base:
        base[k] = {**base[k], "max_lots": 0}
    return base


def _run(candles, ov, eur) -> Any:
    return run_structure_backtest(
        candles,
        risk_overrides=ov,
        margin=MARGIN,
        lever=LEVER,
        use_dxy_bias=True,
        use_news_halt=True,
        eur_candles=eur,
        break_confirm_bars=1,
    )


def _better(cand, best_r, *, prefer_pnl_key: str | None = None) -> bool:
    """Prefer under DD gate; then higher ret (or higher ledger pnl for isolated kind)."""
    under = cand.max_dd_pct <= MAX_DD
    best_under = best_r.max_dd_pct <= MAX_DD
    if under and not best_under:
        return True
    if not under and best_under:
        return False
    if prefer_pnl_key:
        cp = float((cand.by_kind.get(prefer_pnl_key) or {}).get("pnl") or 0)
        bp = float((best_r.by_kind.get(prefer_pnl_key) or {}).get("pnl") or 0)
        # also accept curve subkeys
        if prefer_pnl_key.startswith("channel_"):
            for k, v in (cand.by_kind or {}).items():
                if k.startswith(prefer_pnl_key):
                    cp += float(v.get("pnl") or 0)
            for k, v in (best_r.by_kind or {}).items():
                if k.startswith(prefer_pnl_key):
                    bp += float(v.get("pnl") or 0)
        if cp != bp:
            return cp > bp
    return cand.ret_pct > best_r.ret_pct


def tune_dense(candles, eur, kind: str, steps: dict) -> tuple[dict, Any]:
    """Isolate one dense kind; sweep params."""
    tps = steps["tps"]
    edges = steps["edges"]
    step = steps["step"]
    best_ov = None
    best_r = None
    tested = 0
    for lots, tp, edge in itertools.product([0, 1, 2], tps, edges):
        ov = _blank_ov()
        ov[kind] = {
            "max_lots": lots,
            "step": step,
            "take_profit": tp,
            "edge_frac": edge,
            "trade_soft_dense": False,
        }
        r = _run(candles, ov, eur)
        tested += 1
        if tested % 10 == 0:
            print(f"  [{kind}] …{tested}", flush=True)
        if lots > 0 and r.trades < MIN_TRADES and (r.by_kind.get(kind) or {}).get("trades", 0) < MIN_TRADES:
            if best_r is None:
                best_ov, best_r = ov, r
            continue
        if best_r is None or _better(r, best_r, prefer_pnl_key=kind):
            best_ov, best_r = ov, r
    assert best_ov is not None and best_r is not None
    print(f"  [{kind}] tested={tested} best={brief(best_r)}", flush=True)
    return best_ov[kind], best_r


def tune_channel(candles, eur, kind: str) -> tuple[dict, Any]:
    """
    Optimize mild and steep independently (force all bars into one band via split),
    then merge with best curve_split.
    """
    mild_grid = list(
        itertools.product(
            [0, 1, 2],
            [0.55, 0.70],
            [0.20, 0.28],
            [10.0, 14.0],
        )
    )
    best_mild = {"max_lots": 0, "edge_frac": 0.25, "tp_frac": 0.65, "take_profit": 12.0}
    best_mild_r = None
    tested = 0
    for lots, tp_frac, edge, tp in mild_grid:
        ov = _blank_ov()
        ov[kind] = {
            "max_lots": lots,
            "edge_frac": edge,
            "tp_frac": tp_frac,
            "take_profit": tp,
            "trade_soft_dense": False,
            "curve_split": 99.0,
            "mild": {
                "max_lots": lots,
                "edge_frac": edge,
                "tp_frac": tp_frac,
                "take_profit": tp,
            },
            "steep": {"max_lots": 0},
        }
        r = _run(candles, ov, eur)
        tested += 1
        if tested % 8 == 0:
            print(f"  [{kind}/mild] …{tested}", flush=True)
        if lots > 0 and r.trades < MIN_TRADES:
            if best_mild_r is None:
                best_mild, best_mild_r = ov[kind]["mild"], r
            continue
        if best_mild_r is None or _better(r, best_mild_r, prefer_pnl_key=kind):
            best_mild, best_mild_r = ov[kind]["mild"], r

    best_steep = {"max_lots": 0, "edge_frac": 0.20, "tp_frac": 0.75, "take_profit": 16.0}
    best_steep_r = None
    for lots, tp_frac, edge, tp in mild_grid:
        ov = _blank_ov()
        ov[kind] = {
            "max_lots": lots,
            "edge_frac": edge,
            "tp_frac": tp_frac,
            "take_profit": tp,
            "trade_soft_dense": False,
            "curve_split": 0.0,
            "mild": {"max_lots": 0},
            "steep": {
                "max_lots": lots,
                "edge_frac": edge,
                "tp_frac": tp_frac,
                "take_profit": tp,
            },
        }
        r = _run(candles, ov, eur)
        tested += 1
        if tested % 8 == 0:
            print(f"  [{kind}/steep] …{tested}", flush=True)
        if lots > 0 and r.trades < MIN_TRADES:
            if best_steep_r is None:
                best_steep, best_steep_r = ov[kind]["steep"], r
            continue
        if best_steep_r is None or _better(r, best_steep_r, prefer_pnl_key=kind):
            best_steep, best_steep_r = ov[kind]["steep"], r

    best_cfg = None
    best_r = None
    for split in (0.25, 0.35, 0.50):
        ov = _blank_ov()
        outer_lots = max(int(best_mild.get("max_lots") or 0), int(best_steep.get("max_lots") or 0))
        ov[kind] = {
            "max_lots": outer_lots,
            "edge_frac": best_mild.get("edge_frac", 0.25),
            "tp_frac": best_mild.get("tp_frac", 0.65),
            "take_profit": best_mild.get("take_profit", 12.0),
            "trade_soft_dense": False,
            "curve_split": split,
            "mild": dict(best_mild),
            "steep": dict(best_steep),
        }
        r = _run(candles, ov, eur)
        tested += 1
        if best_r is None or _better(r, best_r, prefer_pnl_key=kind):
            best_cfg, best_r = ov[kind], r

    assert best_cfg is not None and best_r is not None
    print(
        f"  [{kind}] tested={tested} mild={best_mild} steep={best_steep} "
        f"split={best_cfg.get('curve_split')} best={brief(best_r)}",
        flush=True,
    )
    return best_cfg, best_r


def compose_and_prune(candles, eur, parts: dict[str, dict]) -> tuple[dict, Any]:
    """Merge winners; zero out losing legs if combined DD blows."""
    ov = _blank_ov()
    for k, conf in parts.items():
        ov[k] = copy.deepcopy(conf)
    r = _run(candles, ov, eur)
    print("  compose", brief(r))

    if r.max_dd_pct <= MAX_DD:
        return ov, r

    # prune negative pnl keys (kind or kind_curve)
    pnl_by_root: dict[str, float] = {}
    for k, v in (r.by_kind or {}).items():
        root = k
        for prefix in ("channel_up", "channel_down", "dense_wide", "dense_mid", "dense_tight"):
            if k.startswith(prefix):
                root = prefix
                break
        pnl_by_root[root] = pnl_by_root.get(root, 0.0) + float(v.get("pnl") or 0)

    # turn off worst until under DD or only one left
    order = sorted(pnl_by_root.items(), key=lambda x: x[1])
    for root, pnl in order:
        if r.max_dd_pct <= MAX_DD:
            break
        if pnl >= 0 and len([x for x in order if ov.get(x[0], {}).get("max_lots", 0)]) <= 1:
            continue
        if root in ov:
            ov[root] = {**ov[root], "max_lots": 0}
            if "mild" in ov[root]:
                ov[root]["mild"] = {**ov[root]["mild"], "max_lots": 0}
            if "steep" in ov[root]:
                ov[root]["steep"] = {**ov[root]["steep"], "max_lots": 0}
            r = _run(candles, ov, eur)
            print(f"  pruned {root} pnl={pnl:.1f} ->", brief(r))
    return ov, r


def main() -> int:
    # unbuffered progress on Windows
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except Exception:
        pass
    RUNS.mkdir(parents=True, exist_ok=True)
    set_dense_thresholds(tight_max=22.0, mid_max=35.0)
    print("loading candles…", flush=True)
    rows = load_or_fetch("XAU-USDT-SWAP", "1H", months=14, force=False)
    candles = rows[-900:] if len(rows) > 900 else rows
    try:
        eur = load_or_build_eur_proxy(months=14, force=False)
    except Exception as e:
        print("eur proxy:", e, flush=True)
        eur = []
    print(f"bars={len(candles)} eur={len(eur)} margin={MARGIN}", flush=True)

    # baseline: current-style channel_up only (flat params)
    base_ov = _blank_ov()
    base_ov["channel_up"] = {
        "max_lots": 2,
        "edge_frac": 0.25,
        "tp_frac": 0.70,
        "take_profit": 14.0,
        "trade_soft_dense": False,
    }
    baseline = _run(candles, base_ov, eur)
    print("baseline", brief(baseline))

    print("=== Phase A amplitude ===")
    dense_cfgs: dict[str, dict] = {}
    dense_results: dict[str, Any] = {}
    for kind, steps in (
        ("dense_tight", {"tps": [4.0, 6.0], "edges": [0.2, 0.28], "step": 1.0}),
        ("dense_mid", {"tps": [8.0, 12.0], "edges": [0.2, 0.28], "step": 1.0}),
        ("dense_wide", {"tps": [12.0, 20.0], "edges": [0.2, 0.28], "step": 3.0}),
    ):
        cfg, rr = tune_dense(candles, eur, kind, steps)
        # if isolated pnl <= 0 keep lots=0
        pnl = float((rr.by_kind.get(kind) or {}).get("pnl") or 0)
        if pnl <= 0:
            cfg = {**cfg, "max_lots": 0}
            print(f"  [{kind}] pnl<=0 → max_lots=0")
        dense_cfgs[kind] = cfg
        dense_results[kind] = brief(rr)

    print("=== Phase B curvature ===")
    ch_cfgs: dict[str, dict] = {}
    ch_results: dict[str, Any] = {}
    for kind in ("channel_up", "channel_down"):
        cfg, rr = tune_channel(candles, eur, kind)
        pnl = sum(
            float(v.get("pnl") or 0)
            for k, v in (rr.by_kind or {}).items()
            if k.startswith(kind)
        )
        if pnl <= 0:
            cfg = {
                **cfg,
                "max_lots": 0,
                "mild": {**(cfg.get("mild") or {}), "max_lots": 0},
                "steep": {**(cfg.get("steep") or {}), "max_lots": 0},
            }
            print(f"  [{kind}] pnl<=0 → max_lots=0")
        ch_cfgs[kind] = cfg
        ch_results[kind] = brief(rr)

    print("=== Phase C compose ===")
    parts = {**dense_cfgs, **ch_cfgs}
    final_ov, final_r = compose_and_prune(candles, eur, parts)

    report = {
        "bars": len(candles),
        "margin": MARGIN,
        "lever": LEVER,
        "max_dd_gate": MAX_DD,
        "baseline": brief(baseline),
        "dense": dense_results,
        "channel": ch_results,
        "best_overrides": final_ov,
        "best": brief(final_r),
        "improved_vs_baseline": final_r.ret_pct >= baseline.ret_pct,
        "dd_gate_ok": final_r.max_dd_pct <= MAX_DD,
    }
    (RUNS / "structure_amp_curve_tune.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    prev = {}
    rec_path = RUNS / "recommend_structure.json"
    if rec_path.exists():
        try:
            prev = json.loads(rec_path.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
    prev_params = dict(prev.get("params") or {})
    params = {
        **prev_params,
        "strategy": "structure_per_kind",
        "overlay_enabled": False,
        "use_15m_assist": True,
        "break_confirm_bars": 1,
        "poll_sec": float(prev_params.get("poll_sec") or 20),
        "lever": LEVER,
        "max_margin_usdt": 0,
        "seed_equity_usdt": MARGIN,
        "margin_usage": float(prev_params.get("margin_usage") or 0.92),
        "max_equity_loss_at_sl": float(prev_params.get("max_equity_loss_at_sl") or 0.85),
        "attach_sl": True,
        "use_dxy_bias": True,
        "use_news_halt": True,
        "tight_max": 22.0,
        "mid_max": 35.0,
        **final_ov,
    }
    rec = {
        "params": params,
        "note": f"起始权益按实盘≈{MARGIN:.0f}U 定参；max_margin_usdt=0 表示用可用余额全仓×0.92×20x，结构SL约束防爆仓。振幅+曲率分档；门控保留。",
        "backtest": brief(final_r),
        "baseline_backtest": brief(baseline),
        "tune": {
            "margin": MARGIN,
            "improved_vs_baseline": final_r.ret_pct >= baseline.ret_pct,
            "dd_gate_ok": final_r.max_dd_pct <= MAX_DD,
        },
    }
    rec_path.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {RUNS / 'structure_amp_curve_tune.json'}")
    print(f"wrote {rec_path}")
    print("FINAL", brief(final_r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
