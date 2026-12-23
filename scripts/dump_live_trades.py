#!/usr/bin/env python3
"""Dump live board-crush opens, fills, and PnL snapshot."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient
from okxuai.paths import app_root

BJ = timezone(timedelta(hours=8))


def main() -> int:
    load_dotenv(app_root() / ".env", override=True)
    key = os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY")
    secret = os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET")
    phrase = os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE")
    client = OkxClient(
        key,
        secret,
        phrase,
        base_url=os.getenv("OKX_BASE_URL") or "https://www.okx.com",
        demo=False,
    )

    state_p = app_root() / "runs" / "live_board_crush_state.json"
    state = json.loads(state_p.read_text(encoding="utf-8-sig")) if state_p.exists() else {}

    bal = client.get_balance("USDT")
    eq = float((bal.get("data") or [{}])[0].get("totalEq") or 0)

    pos = client.request("GET", "/api/v5/account/positions", {"instType": "SWAP"})
    rows = []
    upl_sum = 0.0
    for p in pos.get("data") or []:
        sz = abs(float(p.get("pos") or 0))
        if sz <= 0:
            continue
        upl = float(p.get("upl") or 0)
        upl_sum += upl
        rows.append(
            {
                "inst": p.get("instId"),
                "side": p.get("posSide"),
                "sz": sz,
                "avg": float(p.get("avgPx") or 0),
                "mark": float(p.get("markPx") or 0),
                "upl": round(upl, 4),
                "lever": p.get("lever"),
                "margin": p.get("margin"),
                "liqPx": p.get("liqPx"),
            }
        )

    fills = []
    try:
        f = client.request(
            "GET", "/api/v5/trade/fills-history", {"instType": "SWAP", "limit": "50"}
        )
        for x in f.get("data") or []:
            fills.append(
                {
                    "ts": datetime.fromtimestamp(int(x.get("ts") or 0) / 1000, tz=BJ).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                    "inst": x.get("instId"),
                    "side": x.get("side"),
                    "posSide": x.get("posSide"),
                    "sz": x.get("fillSz"),
                    "px": x.get("fillPx"),
                    "fee": x.get("fee"),
                    "pnl": x.get("fillPnl"),
                }
            )
    except Exception as e:
        # fallback recent fills
        try:
            f = client.request("GET", "/api/v5/trade/fills", {"instType": "SWAP", "limit": "50"})
            for x in f.get("data") or []:
                fills.append(
                    {
                        "ts": datetime.fromtimestamp(
                            int(x.get("ts") or 0) / 1000, tz=BJ
                        ).strftime("%Y-%m-%d %H:%M:%S"),
                        "inst": x.get("instId"),
                        "side": x.get("side"),
                        "posSide": x.get("posSide"),
                        "sz": x.get("fillSz"),
                        "px": x.get("fillPx"),
                        "fee": x.get("fee"),
                        "pnl": x.get("fillPnl"),
                    }
                )
        except Exception as e2:
            fills = [{"error": f"{e} | {e2}"[:240]}]

    bills = []
    try:
        b = client.request("GET", "/api/v5/account/bills", {"instType": "SWAP", "limit": "40"})
        for x in b.get("data") or []:
            bills.append(
                {
                    "ts": datetime.fromtimestamp(int(x.get("ts") or 0) / 1000, tz=BJ).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                    "type": x.get("type"),
                    "subType": x.get("subType"),
                    "inst": x.get("instId"),
                    "balChg": x.get("balChg"),
                    "pnl": x.get("pnl"),
                    "fee": x.get("fee"),
                }
            )
    except Exception as e:
        bills = [{"error": str(e)[:200]}]

    # map strategy legs
    strat = []
    for leg in state.get("open_legs") or []:
        strat.append(
            {
                "session": leg.get("session_key"),
                "inst": leg.get("inst_id"),
                "entry": leg.get("entry"),
                "sl": leg.get("sl"),
                "sz": leg.get("sz"),
                "opened_ts_bj": datetime.fromtimestamp(
                    float(leg.get("opened_ts") or 0), tz=BJ
                ).strftime("%Y-%m-%d %H:%M:%S")
                if leg.get("opened_ts")
                else None,
            }
        )

    out = {
        "ts_bj": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "equity": round(eq, 4),
        "unrealized_upl": round(upl_sum, 4),
        "sessions_done": state.get("sessions_done") or [],
        "strategy_legs": strat,
        "exchange_positions": rows,
        "recent_fills": fills[:40],
        "recent_bills": bills[:30],
    }
    path = app_root() / "runs" / "live_trades_snapshot.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"\nwrote {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
