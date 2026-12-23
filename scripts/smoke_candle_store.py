"""Smoke: candles persist locally; second ensure only tips/gaps."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import (
    candle_store_path,
    ensure_candles,
    load_stored_candles,
    save_stored_candles,
)


def main() -> None:
    inst = "XAU-USDT-SWAP"
    bar = "1H"
    t0 = time.time()
    rows1 = ensure_candles(inst, bar, limit=200, tip_limit=50, seed_months=3.0)
    dt1 = time.time() - t0
    assert len(rows1) >= 40, len(rows1)
    path = candle_store_path(inst, bar)
    assert path.exists(), path
    n_disk = len(load_stored_candles(inst, bar))
    assert n_disk >= len(rows1) - 5, (n_disk, len(rows1))

    t1 = time.time()
    rows2 = ensure_candles(inst, bar, limit=200, tip_limit=50)
    dt2 = time.time() - t1
    assert abs(len(rows2) - len(rows1)) <= 5 or len(rows2) >= len(rows1) - 2
    # second call should be much faster (disk + small tip), not full history crawl
    print(
        f"candle_store smoke ok n1={len(rows1)} n2={len(rows2)} "
        f"disk={n_disk} dt1={dt1:.2f}s dt2={dt2:.2f}s path={path}"
    )
    assert dt2 < max(8.0, dt1 * 0.9 + 2.0), (dt1, dt2)


if __name__ == "__main__":
    main()
