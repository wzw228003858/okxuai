# -*- coding: utf-8 -*-
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
hits = []
for path in FLOW.rglob("*.json"):
    name = path.name.lower()
    if not any(x in name for x in ("trade", "keep", "diag", "probe")):
        continue
    try:
        if path.stat().st_size > 80_000_000:
            continue
        txt = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        continue
    if "CT-USDT-SWAP" not in txt:
        continue
    hits.append(path)

print(f"files_with_CT={len(hits)}")
for path in sorted(hits, key=lambda p: -p.stat().st_size)[:20]:
    print(path.name, path.stat().st_size)

# dig CT trades from largest promising files
for path in hits:
    if "trades" not in path.name.lower() and "diag" not in path.name.lower():
        continue
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        continue
    trades = d if isinstance(d, list) else None
    if trades is None and isinstance(d, dict):
        for k, v in d.items():
            if isinstance(v, list) and v and isinstance(v[0], dict) and (
                "inst" in v[0] or "symbol" in v[0]
            ):
                trades = v
                break
    if not trades:
        continue
    ct = [
        t
        for t in trades
        if isinstance(t, dict)
        and "CT-USDT" in str(t.get("inst") or t.get("symbol") or "")
    ]
    if not ct:
        continue
    print("---", path.name, "n_ct", len(ct))
    for t in ct[:8]:
        keys = [
            "inst",
            "side",
            "reason",
            "exit_reason",
            "pnl",
            "ret",
            "entry_ts",
            "exit_ts",
            "t_enter",
            "t_exit",
            "hour",
            "bj_hour",
            "hold_h",
            "mfe",
            "mae",
            "abs_ret",
            "rr",
            "entry_px",
            "exit_px",
        ]
        print({k: t.get(k) for k in keys if k in t})
