# -*- coding: utf-8 -*-
"""Pre-pull 2025 fine candles, then fill A/C ledger months.

Order: 30m → 15m → 5m → 1m (1H already filled). No bulk 30s/1s.
When candle fill exits 0, run scripts/_fill_ac_y25_ledger.py.

  python scripts/_prefill_y25_then_bt.py
  FILL_WORKERS=12 BT_WORKERS=4 python scripts/_prefill_y25_then_bt.py
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
FLOW.mkdir(parents=True, exist_ok=True)

FILL_LOG = FLOW / "_prefill_y25_candles.out.log"
BT_LOG = FLOW / "_fill_ac_y25.out.log"


def _run(cmd: list[str], log_path: Path) -> int:
    print("CMD", " ".join(cmd), "→", log_path, flush=True)
    with log_path.open("w", encoding="utf-8") as fp:
        p = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert p.stdout is not None
        for line in p.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            fp.write(line)
            fp.flush()
        return int(p.wait())


def main() -> int:
    py = sys.executable
    fill_workers = str(os.environ.get("FILL_WORKERS") or 12)
    # 1H already done for 2025; pull drill-down that BT IntraBar hits hardest.
    bars = os.environ.get("FILL_Y25_BARS") or "30m,15m,5m,1m"
    rc = _run(
        [
            py,
            "-u",
            str(ROOT / "scripts" / "fill_candles_2021_now.py"),
            "--bars",
            bars,
            "--floor",
            "2025-01-01",
            "--workers",
            fill_workers,
        ],
        FILL_LOG,
    )
    if rc != 0:
        print("PREFILL FAIL rc=", rc, flush=True)
        return rc
    print("PREFILL OK → start A/C y25 BT", flush=True)
    env = os.environ.copy()
    env.setdefault("BT_WORKERS", "4")
    # Month batch fill (majors warm per month; disk hits now)
    p = subprocess.Popen(
        [py, "-u", str(ROOT / "scripts" / "_fill_ac_y25_ledger.py")],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert p.stdout is not None
    with BT_LOG.open("w", encoding="utf-8") as fp:
        for line in p.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            fp.write(line)
            fp.flush()
    rc2 = int(p.wait())
    print("BT FILL rc=", rc2, flush=True)
    return rc2


if __name__ == "__main__":
    raise SystemExit(main())
