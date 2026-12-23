#!/usr/bin/env python3
"""Overnight profit iterator: watch box-dense live book (structure abandoned)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT / "src"))
load_dotenv(ROOT / ".env", override=True)

from okxuai.client import OkxClient  # noqa: E402

BASELINE_EQ = 268.0


def _client() -> OkxClient:
    return OkxClient(
        os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY") or "",
        os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET") or "",
        os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE") or "",
        base_url=os.getenv("OKX_BASE_URL") or "https://www.okx.com",
        demo=False,
    )


def main() -> int:
    out: dict = {
        "ts": time.time(),
        "ok": True,
        "alerts": [],
        "actions": [],
        "mandate": "profit_first_box_dense",
    }
    latest_path = ROOT / "runs" / "live_box_dense_latest.json"
    latest: dict = {}
    if latest_path.exists():
        try:
            latest = json.loads(latest_path.read_text(encoding="utf-8"))
        except Exception as e:
            out["alerts"].append(f"latest:{e}")
            out["ok"] = False
    else:
        out["alerts"].append("missing_live_box_dense_latest")
        out["ok"] = False

    out["action"] = latest.get("action")
    out["status"] = latest.get("status") or latest.get("signal")
    out["last"] = latest.get("last")
    box = latest.get("box") or latest.get("active") or {}
    out["bounds"] = [box.get("low"), box.get("high")]
    out["plan_summary"] = latest.get("summary") or (latest.get("plan") or {}).get("summary")
    age = None
    if latest.get("updated_at"):
        age = round(time.time() - float(latest["updated_at"]), 1)
    out["latest_age_sec"] = age
    if age is not None and age > 120:
        out["alerts"].append(f"stale_trader:{age}s")
        out["ok"] = False

    c = _client()
    eq = None
    try:
        bal = c.get_balance()
        for d in bal.get("data") or []:
            for det in d.get("details") or []:
                if det.get("ccy") == "USDT":
                    eq = float(det.get("eq") or det.get("availBal") or 0)
        out["equity_usdt"] = round(eq or 0, 2)
        out["pnl_vs_seed"] = round((eq or 0) - BASELINE_EQ, 2)
    except Exception as e:
        out["alerts"].append(f"balance:{type(e).__name__}:{e}")
        out["ok"] = False

    opens = []
    try:
        pos = c.get_positions()
        for p in pos.get("data") or []:
            if float(p.get("pos") or 0) == 0:
                continue
            if p.get("instId") and p.get("instId") != "XAU-USDT-SWAP":
                continue
            opens.append(
                {
                    "instId": p.get("instId"),
                    "pos": p.get("pos"),
                    "posSide": p.get("posSide"),
                    "avgPx": p.get("avgPx"),
                    "upl": p.get("upl"),
                }
            )
        out["positions"] = opens
    except Exception as e:
        out["alerts"].append(f"positions:{type(e).__name__}")
        out["ok"] = False

    try:
        od = c.get_orders_pending()
        out["pending_n"] = len(od.get("data") or [])
    except Exception as e:
        out["alerts"].append(f"pending:{type(e).__name__}")

    if eq is not None and eq < BASELINE_EQ * 0.7:
        out["alerts"].append(f"equity_soft_warn eq={eq} seed={BASELINE_EQ}")

    path = ROOT / "runs" / "overnight_status.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("ok", "action", "equity_usdt", "pnl_vs_seed", "alerts", "pending_n") if k in out}, ensure_ascii=False))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
