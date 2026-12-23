#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Record live equity+positions as live↔BT hourly compare session start.

Does NOT flatten. Writes runs/live_session_eq500.json (historical name) +
runs/live_bt_session_latest.json snapshot.
"""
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
SESSION = ROOT / "runs" / "live_session_eq500.json"
LATEST = ROOT / "runs" / "live_bt_session_latest.json"
ACCOUNT = "wzwzh"


def _client(env_path: Path) -> OkxClient:
    raw = dotenv_values(env_path)
    env = {str(k): str(v) for k, v in raw.items() if k and v is not None}
    return OkxClient(
        api_key=(env.get("OKX_LIVE_API_KEY") or env.get("OKX_API_KEY") or "").strip(),
        api_secret=(
            env.get("OKX_LIVE_API_SECRET") or env.get("OKX_API_SECRET") or ""
        ).strip(),
        passphrase=(
            env.get("OKX_LIVE_API_PASSPHRASE") or env.get("OKX_API_PASSPHRASE") or ""
        ).strip(),
        base_url=(env.get("OKX_BASE_URL") or "https://www.okx.com").strip(),
        demo=False,
    )


def main() -> int:
    now = datetime.now(BJ).replace(microsecond=0)
    hour_open = now.replace(minute=0, second=0)
    env_path = ROOT / "accounts" / f"{ACCOUNT}.env"
    client = _client(env_path)
    bal = client.get_balance("USDT")
    pos = client.get_positions(inst_type="SWAP")
    bal_row = (bal.get("data") or [{}])[0]
    details = bal_row.get("details") or [{}]
    usdt = next((d for d in details if d.get("ccy") == "USDT"), details[0] if details else {})
    total_eq = float(bal_row.get("totalEq") or usdt.get("eq") or 0)
    upl = float(usdt.get("upl") or 0)
    # BT eq0 = equity excluding unrealized (avoid double-count when seeding legs)
    eq0_bt = float(usdt.get("eq") or total_eq) - upl
    if eq0_bt <= 0:
        eq0_bt = total_eq

    latest_path = ROOT / "runs" / "accounts" / ACCOUNT / "live_board_crush_latest.json"
    latest = {}
    if latest_path.exists():
        try:
            latest = json.loads(latest_path.read_text(encoding="utf-8"))
        except Exception:
            latest = {}

    positions: list[dict] = []
    seed_open: list[dict] = []
    for p in pos.get("data") or []:
        try:
            sz = abs(float(p.get("pos") or 0))
        except Exception:
            continue
        if sz <= 0:
            continue
        inst = str(p.get("instId") or "")
        side = str(p.get("posSide") or "short").strip().lower()
        if side not in {"long", "short"}:
            side = "short"
        entry = float(p.get("avgPx") or 0)
        if not inst or entry <= 0:
            continue
        c_ms = int(float(p.get("cTime") or 0) or 0)
        opened_ts = (c_ms / 1000.0) if c_ms > 0 else time.time()
        entry_ts_ms = int(opened_ts * 1000)
        imr = float(p.get("imr") or 0)
        if imr <= 0:
            # rough: notional/lever
            notional = abs(float(p.get("notionalUsd") or 0))
            lever = float(p.get("lever") or 5) or 5.0
            imr = notional / lever if notional > 0 else 0.0
        if imr <= 0:
            continue
        leg_upl = float(p.get("upl") or 0)
        mark = float(p.get("markPx") or 0)
        last = float(p.get("last") or 0)
        px_ret = 0.0
        if entry > 0 and mark > 0:
            px_ret = (entry - mark) / entry if side == "short" else (mark - entry) / entry
        row = {
            "inst": inst,
            "side": side,
            "sz": int(sz) if sz >= 1 else sz,
            "entry": entry,
            "mark": mark,
            "last": last,
            "upl": round(leg_upl, 4),
            "px_ret": round(px_ret, 6),
            "imr": round(imr, 4),
            "lever": float(p.get("lever") or 5),
            "opened_ts": opened_ts,
            "entry_ts": entry_ts_ms,
            "opened_bj": datetime.fromtimestamp(opened_ts, BJ).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
            "posId": str(p.get("posId") or ""),
        }
        positions.append(row)
        seed_open.append(
            {
                "inst": inst,
                "side": side,
                "entry": entry,
                "entry_ts": entry_ts_ms,
                "margin": round(imr, 4),
                "sz": row["sz"],
                "rank_ret": 0.0,
            }
        )
    positions.sort(key=lambda x: float(x["opened_ts"]))

    # Session start = current BJ hour open (carry legs; first full hour compare after next close)
    live_start_ms = int(hour_open.timestamp() * 1000)
    stamp = now.strftime("%Y%m%d_%H%M%S")
    if SESSION.exists():
        bak = ROOT / "runs" / f"live_session_eq500_bak_{stamp}.json"
        bak.write_text(SESSION.read_text(encoding="utf-8"), encoding="utf-8")
        print(f"backed prior session -> {bak.name}", flush=True)

    sess = {
        "account": ACCOUNT,
        "eq0": round(eq0_bt, 6),
        "totalEq_at_record": round(total_eq, 6),
        "upl_at_record": round(upl, 6),
        "usdt_eq_at_record": round(float(usdt.get("eq") or 0), 6),
        "recorded_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
        "recorded_iso": now.isoformat(),
        "recorded_ms": int(now.timestamp() * 1000),
        "live_start_bj": hour_open.strftime("%Y-%m-%d %H:%M:%S"),
        "live_start_iso": hour_open.isoformat(),
        "live_start_ms": live_start_ms,
        "pack": "recommend_F_sl10.json",
        "compare": "prev_closed_hour_only",
        "flatten_before_start": False,
        "seed_open": True,
        "positions_at_start": positions,
        "seed_legs": seed_open,
        "live_latest_at_record": {
            "ts_bj": latest.get("ts_bj"),
            "equity": latest.get("equity"),
            "open_legs": latest.get("open_legs"),
            "action": latest.get("action"),
            "reason": latest.get("reason"),
            "session": latest.get("session"),
        },
        "note": (
            "Recorded live book as BT seed (no flatten). "
            "eq0 = USDT eq − upl (realized book); seed_legs carry margin=imr. "
            "Hourly monitor compares each closed BJ hour vs BT from live_start."
        ),
    }
    SESSION.parent.mkdir(parents=True, exist_ok=True)
    SESSION.write_text(json.dumps(sess, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    LATEST.write_text(json.dumps(sess, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Also dump a dated snapshot
    snap_dir = ROOT / "runs" / "pos_snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_path = snap_dir / f"bt_session_{ACCOUNT}_{stamp}.json"
    snap_path.write_text(json.dumps(sess, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"account={ACCOUNT}", flush=True)
    print(
        f"totalEq={total_eq:.2f} upl={upl:+.2f} eq0_bt={eq0_bt:.2f} n_pos={len(positions)}",
        flush=True,
    )
    print(f"live_start={sess['live_start_bj']} (hour floor)", flush=True)
    print(f"session={SESSION}", flush=True)
    print(f"snap={snap_path}", flush=True)
    for p in positions:
        print(
            f"  {p['side']:5} {p['inst']:<22} sz={p['sz']:<6} "
            f"entry={p['entry']:.6g} mark={p['mark']:.6g} "
            f"upl={p['upl']:+.2f} ({p['px_ret']*100:+.2f}%) "
            f"imr={p['imr']:.1f} opened={p['opened_bj'][5:]}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
