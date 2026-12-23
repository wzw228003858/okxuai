#!/usr/bin/env python3
"""Dry-run XAU dense grid: density, fee-aware TP, worst-layer drawdown path."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient  # noqa: E402
from okxuai.live_xau_grid import LiveXauGridTrader, config_from_recommend  # noqa: E402
from okxuai.paths import app_root  # noqa: E402
from okxuai.xau_grid import (  # noqa: E402
    base_contracts,
    effective_tp,
    fee_floor_tp,
    martingale_sz,
)


def main() -> int:
    from dotenv import load_dotenv
    import os

    load_dotenv(app_root() / ".env", override=True)
    key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY") or "x"
    secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET") or "y"
    phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE") or "z"
    client = OkxClient(key, secret, phrase, demo=False)
    cfg = config_from_recommend(dry_run=True)
    trader = LiveXauGridTrader(client, cfg)
    out = trader.tick()

    last = float(out.get("last") or 4300)
    tp = float(out.get("tp") or effective_tp(last, cfg.take_profit, maker_fee=cfg.maker_fee))
    floor = fee_floor_tp(last, maker_fee=cfg.maker_fee)
    base = int(out.get("base_sz") or 1)
    eq = float(out.get("equity") or cfg.seed_equity)
    band = out.get("band") or {}
    intents = out.get("intents") or out.get("intents_sample") or []

    # worst-case same-direction martingale notional / margin path
    layers = []
    cum_sz = 0
    cum_margin = 0.0
    for layer in range(cfg.max_layers):
        sz = martingale_sz(base, layer, cfg.martingale_mult, cfg.max_layers)
        cum_sz += sz
        mgn = (last * 0.001 * sz) / max(cfg.lever, 1)
        cum_margin += mgn
        # adverse move ~ step * (layer+1)
        step = float(band.get("step") or tp)
        adverse = step * (layer + 1)
        upl = -adverse * 0.001 * cum_sz
        layers.append(
            {
                "layer": layer,
                "sz": sz,
                "cum_sz": cum_sz,
                "cum_margin": round(cum_margin, 2),
                "adverse_pts": round(adverse, 2),
                "approx_upl": round(upl, 2),
                "margin_frac": round(cum_margin / max(eq, 1), 4),
            }
        )

    report = {
        "action": out.get("action"),
        "last": last,
        "equity": eq,
        "band": band,
        "wanted": out.get("wanted"),
        "placed_now": len(out.get("placed_now") or []),
        "pending_est": out.get("pending"),
        "n_buy": sum(1 for i in intents if i.get("side") == "buy"),
        "n_sell": sum(1 for i in intents if i.get("side") == "sell"),
        "tp": tp,
        "fee_floor_tp": floor,
        "tp_covers_fees": tp >= floor,
        "base_sz": base,
        "martingale_mult": cfg.martingale_mult,
        "max_layers": cfg.max_layers,
        "margin_cap_frac": cfg.margin_cap_frac,
        "daily_loss_frac": cfg.daily_loss_frac,
        "cooldown_sec": cfg.cooldown_sec,
        "worst_layer_path": layers,
        "margin_cap_ok": layers[-1]["margin_frac"] <= cfg.margin_cap_frac + 0.05
        if layers
        else True,
        "dry_run": True,
    }
    path = app_root() / "runs" / "dry_run_xau_grid.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\nwrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
