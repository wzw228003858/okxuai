#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reset live↔BT compare start after a rule/parity fix."""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BJ = timezone(timedelta(hours=8))


def main() -> None:
    now = datetime.now(BJ).replace(microsecond=0)
    ms = int(now.timestamp() * 1000)
    stamp = now.strftime("%Y%m%d_%H%M%S")

    sess = ROOT / "runs" / "live_session_eq500.json"
    if sess.exists():
        bak = ROOT / "runs" / f"live_session_eq500_bak_{stamp}.json"
        bak.write_text(sess.read_text(encoding="utf-8"), encoding="utf-8")
        print(f"backed session -> {bak.name}")

    prior = {}
    if sess.exists():
        try:
            prior = json.loads(sess.read_text(encoding="utf-8"))
        except Exception:
            prior = {}

    new = {
        "account": "wzwzh",
        "eq0": 500.0,
        "live_start_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
        "live_start_iso": now.isoformat(),
        "live_start_ms": ms,
        "pack": "recommend_F_sl10.json",
        "compare": "prev_closed_hour_only",
        "restart_reason": (
            "min_vol gate fixed to USDT quote "
            "(volCcy24h*last / candle volCcyQuote); prior live/BT hours invalid"
        ),
        "prior_start_bj": prior.get("live_start_bj") or "2026-09-12 21:27:02",
        "note": (
            "Parity restart after quote-vol fix. Seed 500U compound; "
            "BT from live_start; hourly compare prev BJ hour only. "
            "First full clean hour after next hour open."
        ),
    }
    sess.write_text(json.dumps(new, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {sess}")

    hs = ROOT / "runs" / "accounts" / "wzwzh" / "hour_snaps"
    arch = hs / "_pre_quotevol_fix"
    arch.mkdir(parents=True, exist_ok=True)
    for f in list(hs.glob("*.json")):
        dest = arch / f.name
        if dest.exists():
            dest = arch / f"{f.stem}_{stamp}.json"
        shutil.move(str(f), str(dest))
        print(f"moved snap {f.name} -> {arch.name}/")

    od = ROOT / "runs" / "bt_flows" / "live_eq500_hourly"
    if od.is_dir():
        arch2 = od / "_pre_quotevol_fix"
        arch2.mkdir(exist_ok=True)
        n = 0
        for f in list(od.iterdir()):
            if f.name.startswith("_") or f == arch2:
                continue
            if f.is_file():
                shutil.move(str(f), str(arch2 / f.name))
                n += 1
        print(f"archived hourly reports: {n}")

    print(json.dumps(new, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
