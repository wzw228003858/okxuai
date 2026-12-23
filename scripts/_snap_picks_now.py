#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env", override=True)

from okxuai.client import OkxClient
from okxuai.live_board_crush import LiveBoardCrushTrader, config_from_recommend


def main() -> None:
    c = OkxClient(
        os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY") or "",
        os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET") or "",
        os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE") or "",
        base_url=os.getenv("OKX_BASE_URL") or "https://www.okx.com",
        demo=(os.getenv("OKX_MODE") or "live").strip().lower() == "demo",
    )
    cfg = config_from_recommend(dry_run=True)
    t = LiveBoardCrushTrader(c, cfg)
    board = t._snap_board(fast=True)
    picks = t._pick_shorts(board)
    rets = board.get("rets") or {}
    vals = list(rets.values())
    disp = (max(vals) - min(vals)) if vals else 0.0
    losers = sorted(rets.items(), key=lambda x: x[1])[:8]
    print("source", board.get("source"), "n_elig", len(rets))
    print(f"disp={disp*100:.2f}%  min_disp={cfg.min_disp*100:.0f}%")
    print("top losers:")
    for inst, rr in losers:
        print(f"  {inst} {rr*100:.2f}% vol={board['vols'].get(inst)}")
    if picks:
        print("picks (空):")
        for inst, px, rr in picks:
            print(f"  {inst} {rr*100:.2f}% px={px}")
    else:
        print("picks: NONE")
        reasons = []
        if len(rets) < 8:
            reasons.append("elig<8")
        if disp < cfg.min_disp:
            reasons.append(f"disp<{cfg.min_disp}")
        btc = rets.get("BTC-USDT-SWAP")
        if cfg.skip_btc_up and btc is not None and btc > 0.01:
            reasons.append("btc_up")
        print("global blockers:", reasons or "none (pool filtered)")
        pool = sorted(rets.items(), key=lambda x: x[1])[: int(cfg.top_n)]
        deny = t._deny_set()
        for inst, rr in pool:
            why = []
            if inst in deny:
                why.append("deny")
            ar = abs(rr)
            if ar < cfg.min_abs_ret:
                why.append(f"|r|<{cfg.min_abs_ret}")
            if ar >= cfg.max_abs_ret:
                why.append(f"|r|>={cfg.max_abs_ret}")
            if board["vols"].get(inst, 0) < cfg.min_vol:
                why.append("vol")
            if inst not in board["px"]:
                why.append("nopx")
            fr = None
            if cfg.funding_filter_enabled:
                fr = t._funding_rate(inst)
                if fr is not None and fr < float(cfg.funding_min_rate):
                    why.append(f"funding={fr}")
            print(f"  pool {inst} r={rr*100:.2f}% -> {why or 'ok'}")


if __name__ == "__main__":
    main()
