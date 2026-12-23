#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pack BTC/ETH/SOL USDT-SWAP 1m into a zip (default last-1y; BT_PACK_FULL=1 for full store)."""
from __future__ import annotations

import json
import os
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import load_stored_candles  # noqa: E402
from okxuai.mopi_v33.candles_util import slice_candles_window  # noqa: E402

BJ = timezone(timedelta(hours=8))
DAY = 86_400_000
INSTS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")
PACK_FULL = os.environ.get("BT_PACK_FULL", "").strip().lower() in {"1", "true", "yes", "on"}


def main() -> int:
    raw: dict[str, list] = {}
    tips: list[int] = []
    starts: list[int] = []
    for inst in INSTS:
        rows = load_stored_candles(inst, "1m") or []
        if not rows:
            print(f"EMPTY {inst}", flush=True)
            return 2
        raw[inst] = rows
        tips.append(int(rows[-1][0]))
        starts.append(int(rows[0][0]))
        print(f"loaded {inst} n={len(rows)}", flush=True)

    end_ms = max(tips)
    start_ms = min(starts) if PACK_FULL else end_ms - 365 * DAY
    tag = "full" if PACK_FULL else "last1y"
    out_dir = ROOT / "runs" / f"pack_1m_{tag}"
    out_dir.mkdir(parents=True, exist_ok=True)

    meta: dict = {
        "bar": "1m",
        "start_ms": start_ms,
        "end_ms": end_ms,
        "start_bj": datetime.fromtimestamp(start_ms / 1000, BJ).isoformat(),
        "end_bj": datetime.fromtimestamp(end_ms / 1000, BJ).isoformat(),
        "universe": list(INSTS),
        "format": "OKX candle rows: [ts,o,h,l,c,vol,volCcy,...]",
        "pack": tag,
        "files": {},
    }
    files: list[Path] = []
    for inst in INSTS:
        if PACK_FULL:
            sliced = raw[inst]
        else:
            sliced = slice_candles_window(
                raw[inst], start_ms, end_ms, pad_before_ms=0, pad_after_ms=60_000
            )
        fp = out_dir / f"{inst.replace('-', '_')}_1m_{tag}.json"
        fp.write_text(
            json.dumps(sliced, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        meta["files"][inst] = {
            "n": len(sliced),
            "path": fp.name,
            "first_ms": int(sliced[0][0]) if sliced else None,
            "last_ms": int(sliced[-1][0]) if sliced else None,
        }
        files.append(fp)
        print(f"wrote {fp.name} n={len(sliced)}", flush=True)

    (out_dir / "README.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    zip_path = ROOT / "runs" / f"BTC_ETH_SOL_1m_{tag}.zip"
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as z:
        z.write(out_dir / "README.json", arcname="README.json")
        for fp in files:
            print(f"zip {fp.name} ...", flush=True)
            z.write(fp, arcname=fp.name)
    mb = zip_path.stat().st_size / 1e6
    print(f"ZIP {zip_path} ({mb:.1f} MB)", flush=True)
    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
