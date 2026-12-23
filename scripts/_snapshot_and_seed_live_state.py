#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Snapshot live SWAP positions and seed board-crush state (no flatten)."""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.client import OkxClient  # noqa: E402

BJ = timezone(timedelta(hours=8))
TP = 0.03
SL = 0.10


def _client(env_path: Path) -> OkxClient:
    raw = dotenv_values(env_path)
    env = {str(k): str(v) for k, v in raw.items() if k and v is not None}
    key = (env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or "").strip()
    secret = (env.get("OKX_LIVE_API_SECRET") or env.get("OKX_API_SECRET") or "").strip()
    phrase = (
        env.get("OKX_LIVE_API_PASSPHRASE") or env.get("OKX_API_PASSPHRASE") or ""
    ).strip()
    base = (env.get("OKX_BASE_URL") or "https://www.okx.com").strip()
    return OkxClient(
        api_key=key,
        api_secret=secret,
        passphrase=phrase,
        base_url=base,
        demo=False,
    )


def _legs_from_positions(rows: list[dict]) -> list[dict]:
    legs: list[dict] = []
    for p in rows:
        try:
            sz = abs(float(p.get("pos") or 0))
        except Exception:
            continue
        if sz <= 0:
            continue
        inst = str(p.get("instId") or "")
        side = str(p.get("posSide") or "short").strip().lower()
        if side not in {"long", "short"}:
            # net mode: pos sign
            side = "short" if float(p.get("pos") or 0) < 0 else "long"
        entry = float(p.get("avgPx") or 0)
        if entry <= 0 or not inst:
            continue
        c_ms = int(float(p.get("cTime") or 0) or 0)
        opened_ts = (c_ms / 1000.0) if c_ms > 0 else time.time()
        dt = datetime.fromtimestamp(opened_ts, BJ)
        session_key = f"{dt:%Y-%m-%d}_h{dt.hour:02d}"
        base = inst.split("-")[0].replace("_", "")[:8]
        if side == "short":
            sl = entry * (1.0 + SL)
            tp = entry * (1.0 - TP)
        else:
            sl = entry * (1.0 - SL)
            tp = entry * (1.0 + TP)
        cid = f"bcadopt{dt:%Y%m%d}h{dt.hour:02d}{'S' if side=='short' else 'L'}{base}{int(opened_ts)%100000:05d}"
        legs.append(
            {
                "inst_id": inst,
                "cl_ord_id": cid[:32],
                "entry": entry,
                "sl": round(sl, 10),
                "tp": round(tp, 10),
                "sz": int(sz) if sz >= 1 else sz,
                "opened_ts": opened_ts,
                "session_key": session_key,
                "side": side,
                "upl": float(p.get("upl") or 0),
                "markPx": float(p.get("markPx") or 0),
                "imr": float(p.get("imr") or 0),
            }
        )
    legs.sort(key=lambda x: float(x["opened_ts"]))
    return legs


def main() -> int:
    account_id = "wzwzh"
    env_path = ROOT / "accounts" / f"{account_id}.env"
    state_path = ROOT / "runs" / "accounts" / account_id / "live_board_crush_state.json"
    snap_dir = ROOT / "runs" / "pos_snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(BJ).strftime("%Y%m%d_%H%M%S")

    client = _client(env_path)
    bal = client.get_balance("USDT")
    pos = client.get_positions(inst_type="SWAP")
    bal_row = (bal.get("data") or [{}])[0]
    details = (bal_row.get("details") or [{}])
    usdt = next((d for d in details if d.get("ccy") == "USDT"), details[0] if details else {})
    rows = [r for r in (pos.get("data") or []) if abs(float(r.get("pos") or 0)) > 0]

    legs = _legs_from_positions(rows)
    snap = {
        "ts_bj": datetime.now(BJ).isoformat(),
        "account_id": account_id,
        "totalEq": float(bal_row.get("totalEq") or 0),
        "usdt_eq": float(usdt.get("eq") or 0),
        "usdt_upl": float(usdt.get("upl") or 0),
        "n_pos": len(legs),
        "positions": rows,
        "seed_legs": [{k: v for k, v in L.items() if k not in {"upl", "markPx", "imr"}} for L in legs],
    }
    snap_path = snap_dir / f"{account_id}_{ts}.json"
    snap_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")

    # Backup + seed state so foreign-flatten will NOT wipe these
    if state_path.exists():
        bak = state_path.with_name(f"live_board_crush_state.bak_pre_adopt_{ts}.json")
        bak.write_text(state_path.read_text(encoding="utf-8"), encoding="utf-8")
        state = json.loads(state_path.read_text(encoding="utf-8"))
    else:
        state = {}
    state_path.parent.mkdir(parents=True, exist_ok=True)
    open_legs = [
        {
            "inst_id": L["inst_id"],
            "cl_ord_id": L["cl_ord_id"],
            "entry": L["entry"],
            "sl": L["sl"],
            "tp": L["tp"],
            "sz": L["sz"],
            "opened_ts": L["opened_ts"],
            "session_key": L["session_key"],
            "side": L["side"],
        }
        for L in legs
    ]
    state["last_action"] = "adopt_exchange_positions"
    state["last_error"] = ""
    state["open_legs"] = open_legs
    if open_legs:
        state["last_session_key"] = str(open_legs[-1].get("session_key") or "")
    # Keep melt/cool history; refresh day mark to current equity
    day = datetime.now(BJ).strftime("%Y-%m-%d")
    eq = float(bal_row.get("totalEq") or usdt.get("eq") or 0)
    if str(state.get("day_key") or "") != day:
        state["day_key"] = day
        state["day_start_eq"] = eq
        state["day_peak_eq"] = eq
        state["day_melted"] = False
        state["day_sl_count"] = 0
    else:
        state["day_mark_eq"] = eq
        peak = float(state.get("day_peak_eq") or 0)
        if eq > peak:
            state["day_peak_eq"] = eq
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"account={account_id}")
    print(f"totalEq={snap['totalEq']:.2f} usdt_eq={snap['usdt_eq']:.2f} upl={snap['usdt_upl']:.2f}")
    print(f"n_pos={len(legs)} snap={snap_path}")
    print(f"state_seeded={state_path}")
    for L in legs:
        dt = datetime.fromtimestamp(L["opened_ts"], BJ).strftime("%m-%d %H:%M")
        print(
            f"  {L['side']:5} {L['inst_id']:<22} sz={L['sz']:<6} "
            f"entry={L['entry']:.6g} upl={L.get('upl', 0):+.2f} opened={dt}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
