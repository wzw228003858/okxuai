#!/usr/bin/env python3
"""Dry-run XAU directional scalp: signal, fee floor, day-pace estimate."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient  # noqa: E402
from okxuai.history import ensure_candles  # noqa: E402
from okxuai.live_common import closed_candles_only  # noqa: E402
from okxuai.live_xau_scalp import LiveXauScalpTrader, config_from_recommend  # noqa: E402
from okxuai.paths import app_root  # noqa: E402
from okxuai.xau_scalp import detect_scalp, fee_floor_tp  # noqa: E402


def main() -> int:
    load_dotenv(app_root() / ".env", override=True)
    key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY") or "x"
    secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET") or "y"
    phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE") or "z"
    client = OkxClient(key, secret, phrase, demo=False)
    cfg = config_from_recommend(dry_run=True)
    trader = LiveXauScalpTrader(client, cfg)
    out = trader.tick()

    # replay closed 1m bars for rough daily signal count
    rows = ensure_candles(cfg.inst_id, cfg.bar, limit=800)
    rows = closed_candles_only(rows, cfg.bar)
    signals = 0
    last_i = -10_000
    cool_bars = max(1, int(cfg.cooldown_sec / 60))
    for i in range(max(cfg.ema_slow + 5, 40), len(rows)):
        if i - last_i < cool_bars:
            continue
        win = rows[: i + 1]
        sig = detect_scalp(
            win,
            ema_fast_n=cfg.ema_fast,
            ema_slow_n=cfg.ema_slow,
            pullback_atr_frac=cfg.pullback_atr_frac,
            take_profit=cfg.take_profit,
            sl_atr_mult=cfg.sl_atr_mult,
            maker_fee=cfg.maker_fee,
            pullback_only=cfg.pullback_only,
        )
        if sig.side != "flat":
            signals += 1
            last_i = i

    hours = max((len(rows) - 40) / 60.0, 1.0)
    per_day = signals / hours * 16.0  # ~16 active hours

    last = float(out.get("last") or 4300)
    report = {
        "tick": out,
        "fee_floor_tp": fee_floor_tp(last, maker_fee=cfg.maker_fee),
        "tp_ok": float((out.get("signal") or {}).get("tp") or 0) != float(last)
        or (out.get("signal") or {}).get("side") == "flat",
        "replay": {
            "bars": len(rows),
            "signals_with_cooldown": signals,
            "est_per_16h": round(per_day, 1),
            "target_day": [10, 20],
            "max_trades_day": cfg.max_trades_day,
            "cooldown_sec": cfg.cooldown_sec,
        },
        "safety": {
            "daily_loss_frac": cfg.daily_loss_frac,
            "margin_cap_frac": cfg.margin_cap_frac,
            "risk_frac": cfg.risk_frac,
            "martingale": False,
        },
    }
    path = app_root() / "runs" / "dry_run_xau_scalp.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\nwrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
