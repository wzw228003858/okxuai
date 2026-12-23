#!/usr/bin/env python3
"""One-shot overnight health check for live structure trader."""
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


def main() -> int:
    out: dict = {"ts": time.time(), "ok": True, "alerts": []}
    latest_path = ROOT / "runs" / "live_structure_latest.json"
    state_path = ROOT / "runs" / "live_structure_state.json"
    log_path = ROOT / "runs" / "live_structure.log"

    latest = {}
    if latest_path.exists():
        try:
            latest = json.loads(latest_path.read_text(encoding="utf-8"))
        except Exception as e:
            out["alerts"].append(f"latest_json:{e}")
            out["ok"] = False
    st = latest.get("structure") or {}
    out["action"] = latest.get("action")
    out["kind"] = st.get("kind")
    out["last"] = latest.get("last")
    out["bounds"] = [st.get("pred_low"), st.get("pred_high")]
    out["soft"] = ("soft_" in str(st.get("note") or "")) or ("tip_lock" in str(st.get("note") or ""))
    out["note"] = (st.get("note") or "")[:160]
    out["latest_age_sec"] = round(time.time() - float(latest.get("updated_at") or 0), 1) if latest.get("updated_at") else None

    if out["latest_age_sec"] is not None and out["latest_age_sec"] > 90:
        out["alerts"].append(f"stale_tick:{out['latest_age_sec']}s")
        out["ok"] = False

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
    try:
        bal = client.get_balance()
        eq = 0.0
        for d in bal.get("data") or []:
            for det in d.get("details") or []:
                if det.get("ccy") == "USDT":
                    eq = float(det.get("eq") or det.get("availBal") or 0)
        out["equity_usdt"] = round(eq, 2)
    except Exception as e:
        out["alerts"].append(f"balance:{type(e).__name__}")
        out["ok"] = False

    try:
        ticker = client.get_ticker("XAU-USDT-SWAP")
        out["ticker"] = float((ticker.get("data") or [{}])[0].get("last") or 0)
    except Exception as e:
        out["alerts"].append(f"ticker:{type(e).__name__}")
        out["ok"] = False

    try:
        pos = client.get_positions()
        opens = []
        for p in pos.get("data") or []:
            if float(p.get("pos") or 0) == 0:
                continue
            if p.get("instId") != "XAU-USDT-SWAP":
                continue
            opens.append(
                {
                    "pos": p.get("pos"),
                    "posSide": p.get("posSide"),
                    "avgPx": p.get("avgPx"),
                    "upl": p.get("upl"),
                    "lever": p.get("lever"),
                }
            )
        out["positions"] = opens
    except Exception as e:
        out["alerts"].append(f"positions:{type(e).__name__}")
        out["ok"] = False

    # risk: soft + long idle with open pos is unexpected
    if out.get("positions") and out.get("soft"):
        out["alerts"].append("open_pos_on_soft_structure")

    if log_path.exists():
        lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-5:]
        out["log_tail"] = lines

    path = ROOT / "runs" / "overnight_status.json"
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
