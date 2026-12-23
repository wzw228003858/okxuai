# -*- coding: utf-8 -*-
"""One-shot: disk trailing 24h quote-vol vs freeze for 2026-10-10 H0."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from okxuai.live_board_crush import _trailing_quote_vol_24h_disk

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    h = datetime(2026, 10, 10, 0, 0, tzinfo=BJ)
    hour_ts = int(h.timestamp() * 1000)
    freeze_p = ROOT / "runs" / "board_freeze_cache" / "2026-10-10T00_1h.json"
    fr = json.loads(freeze_p.read_text(encoding="utf-8"))
    vols_fr = {str(k): float(v) for k, v in dict(fr.get("vols") or {}).items()}
    keys = [
        "CRCL-USDT-SWAP",
        "MAGIC-USDT-SWAP",
        "STRK-USDT-SWAP",
        "SOXL-USDT-SWAP",
        "SOXS-USDT-SWAP",
    ]
    for k in list(vols_fr):
        if k not in keys and (
            "CRCL" in k or "MAGIC" in k or "STRK" in k or "SOX" in k
        ):
            keys.append(k)
    disk = _trailing_quote_vol_24h_disk(hour_ts, keys, fill_gaps=False)
    print(f"hour_ts={hour_ts} freeze={freeze_p.name}")
    print(f"{'inst':16s} {'freeze_M':>10s} {'disk_M':>10s} {'delta_M':>10s}")
    for inst in keys:
        a = float(vols_fr.get(inst) or 0) / 1e6
        b = float(disk.get(inst) or 0) / 1e6
        print(f"{inst.split('-')[0]:16s} {a:10.2f} {b:10.2f} {b-a:10.2f}")


if __name__ == "__main__":
    main()
