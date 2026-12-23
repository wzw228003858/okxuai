#!/usr/bin/env python3
"""Top up tonight's h00 shorts to equity*0.95/2 session budget."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient
from okxuai.live_board_crush import LiveBoardCrushTrader, config_from_recommend
from okxuai.live_common import contracts_per_lot
from okxuai.paths import app_root

BJ = timezone(timedelta(hours=8))
log = logging.getLogger("topup_h00")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    load_dotenv(app_root() / ".env", override=True)
    if (os.getenv("CONFIRM_LIVE") or "").strip().lower() not in {"yes", "1", "true"}:
        raise SystemExit("CONFIRM_LIVE not yes")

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
    cfg = config_from_recommend(dry_run=False, lever=5.0, max_margin_usdt=0.0)
    if os.getenv("BOARD_LEVER"):
        cfg.lever = float(os.getenv("BOARD_LEVER"))
    trader = LiveBoardCrushTrader(client, cfg)
    trader._refresh_account_mode()

    eq = trader._equity()
    h00 = [x for x in trader.state.open_legs if str(x.get("session_key") or "").endswith("_h00")]
    other = [x for x in trader.state.open_legs if not str(x.get("session_key") or "").endswith("_h00")]
    log.info("equity=%.4f h00_legs=%s", eq, len(h00))
    if not h00:
        raise SystemExit("no h00 legs to top up")

    budget = trader._margin_budget(eq)
    margin = budget / len(h00)
    log.info("session_budget=%.4f margin_per_leg=%.4f", budget, margin)

    pos = client.request("GET", "/api/v5/account/positions", {"instType": "SWAP"})
    pmap: dict[str, dict] = {}
    for p in pos.get("data") or []:
        if trader._pos_mode == "long_short_mode" and str(p.get("posSide")) != "short":
            continue
        sz = abs(float(p.get("pos") or 0))
        if sz > 0:
            pmap[str(p.get("instId"))] = {
                "sz": sz,
                "avg": float(p.get("avgPx") or 0),
            }

    for leg in h00:
        inst = str(leg["inst_id"])
        cur = int(float(pmap.get(inst, {}).get("sz") or leg.get("sz") or 0))
        last = float(pmap.get(inst, {}).get("avg") or leg.get("entry") or 0)
        try:
            tk = client.get_ticker(inst)
            last = float((tk.get("data") or [{}])[0].get("last") or last)
        except Exception as e:
            log.warning("ticker %s: %s", inst, e)

        meta = trader._inst_meta(inst)
        ct = float(meta.get("ctVal") or 1)
        min_sz = float(meta.get("minSz") or 1)
        target = int(
            max(
                min_sz,
                contracts_per_lot(
                    last=last,
                    margin_usdt=margin,
                    lever=float(cfg.lever),
                    max_lots=1,
                    ct_val=ct,
                    min_sz=min_sz,
                ),
            )
        )
        need = target - cur
        log.info("%s cur=%s target=%s need=%s last=%s", inst, cur, target, need, last)

        if need <= 0:
            leg["sz"] = max(cur, int(leg.get("sz") or 0))
            continue

        trader._set_lever(inst)
        old_entry = float(leg.get("entry") or last)
        new_avg = (old_entry * cur + last * need) / float(target)
        sl_px = trader._round_px(inst, new_avg * (1.0 + float(cfg.sl_pct)))
        base = inst.split("-")[0][:6]
        cid = f"bcadd{base}{int(time.time()) % 100000}"[:32]
        body = {
            "instId": inst,
            "tdMode": cfg.td_mode,
            "side": "sell",
            "ordType": "market",
            "sz": str(need),
            "clOrdId": cid,
            "attachAlgoOrds": [
                {
                    "slTriggerPx": str(sl_px),
                    "slOrdPx": "-1",
                    "slTriggerPxType": "last",
                }
            ],
        }
        if trader._pos_mode == "long_short_mode":
            body["posSide"] = "short"
        log.info("ADD %s", body)
        client.place_order(body)
        leg["sz"] = target
        leg["entry"] = new_avg
        leg["sl"] = sl_px
        time.sleep(0.35)

    trader.state.open_legs = h00 + other
    trader.state.last_action = "topup_h00"
    trader.state.last_error = ""
    trader._save_state()

    latest = {
        "ts_bj": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "equity": round(eq, 4),
        "action": "topup_h00",
        "session_budget": round(budget, 4),
        "open_legs": trader.state.open_legs,
        "lever": cfg.lever,
        "sl_pct": cfg.sl_pct,
    }
    (app_root() / "runs" / "live_board_crush_latest.json").write_text(
        json.dumps(latest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(latest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
