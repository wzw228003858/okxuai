#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trim + pack last-~1y candles needed for portable F_sl10 BT (1H + drill).

Bars: 1H (universe) + 30m/15m/5m/1m (IntraBarResolver cascade).
Window: now-370d .. now (buffer for open24 / edges).

Output:
  runs/bt_flows/okxuai_bt_fsl10_candles_last1y/
  runs/bt_flows/okxuai_bt_fsl10_candles_last1y.zip

Usage:
  python scripts/_pack_portable_fsl10_candles_last1y.py
  python scripts/_pack_portable_fsl10_candles_last1y.py --bars 1H,30m,15m,5m   # skip heavy 1m
  python scripts/_pack_portable_fsl10_candles_last1y.py --no-zip
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_CANDLES = ROOT / "data" / "candles"
SRC_FUNDING = ROOT / "data" / "funding"
OUT_NAME = "okxuai_bt_fsl10_candles_last1y"
STAGING = ROOT / "runs" / "bt_flows" / OUT_NAME
ZIP_PATH = ROOT / "runs" / "bt_flows" / f"{OUT_NAME}.zip"

BJ = timezone(timedelta(hours=8))
DEFAULT_BARS = ("1H", "30m", "15m", "5m", "1m")
DAYS = 370  # 365 + buffer


def _trim_one(args: tuple[str, str, int, int]) -> tuple[str, int, int, int]:
    """Return (relname, rows_in, rows_out, bytes_out)."""
    src_s, dst_s, t0, t1 = args
    src = Path(src_s)
    dst = Path(dst_s)
    try:
        rows = json.loads(src.read_text(encoding="utf-8"))
    except Exception:
        return (src.name, 0, 0, 0)
    if not isinstance(rows, list) or not rows:
        return (src.name, 0, 0, 0)
    keep: list = []
    for r in rows:
        try:
            ts = int(float(r[0]))
        except Exception:
            continue
        if t0 <= ts <= t1:
            keep.append(r)
    dst.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(keep, separators=(",", ":"), ensure_ascii=False)
    dst.write_text(raw, encoding="utf-8")
    return (src.name, len(rows), len(keep), len(raw.encode("utf-8")))


def _workers() -> int:
    n = os.cpu_count() or 8
    env = os.environ.get("BT_WORKERS")
    if env:
        try:
            return max(1, int(env))
        except Exception:
            pass
    return max(1, min(16, n - 2))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--bars",
        default=",".join(DEFAULT_BARS),
        help="comma bars, default 1H,30m,15m,5m,1m",
    )
    ap.add_argument("--days", type=int, default=DAYS)
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--skip-funding", action="store_true")
    ap.add_argument("--into-portable", action="store_true", help="also copy into portable pack data/")
    args = ap.parse_args()

    bars = tuple(b.strip() for b in str(args.bars).split(",") if b.strip())
    now = datetime.now(BJ)
    t1 = int(now.timestamp() * 1000)
    t0 = t1 - int(args.days) * 24 * 3600 * 1000
    print(
        f"window={datetime.fromtimestamp(t0/1000,BJ):%Y-%m-%d}.."
        f"{datetime.fromtimestamp(t1/1000,BJ):%Y-%m-%d} bars={bars}",
        flush=True,
    )

    if STAGING.exists():
        shutil.rmtree(STAGING)
    dst_c = STAGING / "data" / "candles"
    dst_c.mkdir(parents=True)

    jobs: list[tuple[str, str, int, int]] = []
    for bar in bars:
        for src in sorted(SRC_CANDLES.glob(f"*_USDT_SWAP_{bar}.json")):
            jobs.append((str(src), str(dst_c / src.name), t0, t1))

    w = _workers()
    print(f"jobs={len(jobs)} workers={w}", flush=True)

    done = 0
    rows_in = rows_out = bytes_out = 0
    empty = 0
    with ProcessPoolExecutor(max_workers=w) as ex:
        futs = [ex.submit(_trim_one, j) for j in jobs]
        for fut in as_completed(futs):
            name, rin, rout, bout = fut.result()
            done += 1
            rows_in += rin
            rows_out += rout
            bytes_out += bout
            if rout == 0:
                empty += 1
                # drop empty files to save space
                p = dst_c / name
                if p.exists():
                    p.unlink()
            if done % 200 == 0 or done == len(jobs):
                print(
                    f"  trim {done}/{len(jobs)} kept_rows={rows_out} "
                    f"GB={bytes_out/1e9:.2f} empty={empty}",
                    flush=True,
                )

    # funding (full files; usually small)
    n_fund = 0
    if not args.skip_funding and SRC_FUNDING.exists():
        dst_f = STAGING / "data" / "funding"
        dst_f.mkdir(parents=True)
        for src in SRC_FUNDING.glob("*_funding.json"):
            shutil.copy2(src, dst_f / src.name)
            n_fund += 1

    meta = {
        "built_bj": now.strftime("%Y-%m-%d %H:%M"),
        "t0_ms": t0,
        "t1_ms": t1,
        "days": args.days,
        "bars": list(bars),
        "files_kept": len(list(dst_c.glob("*.json"))),
        "rows_in": rows_in,
        "rows_out": rows_out,
        "bytes_out": bytes_out,
        "funding_files": n_fund,
        "note": "F_sl10 portable BT: 1H universe + 30m→15m→5m→1m drill cascade",
    }
    (STAGING / "MANIFEST.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (STAGING / "README.md").write_text(
        f"""# F_sl10 最近一年 K 线包

- 窗口: {datetime.fromtimestamp(t0/1000,BJ):%Y-%m-%d} ~ {datetime.fromtimestamp(t1/1000,BJ):%Y-%m-%d}（{args.days} 天）
- 周期: {", ".join(bars)}
- 用法: 解压后把 `data/candles`（和可选 `data/funding`）拷进便携回测包根目录，或：

```bat
xcopy /E /I /Y data\\candles D:\\path\\okxuai_bt_fsl10_portable\\data\\candles
```

便携脚本包见同目录 `okxuai_bt_fsl10_portable.zip`。
""",
        encoding="utf-8",
    )

    print(json.dumps(meta, ensure_ascii=False), flush=True)

    if args.into_portable:
        port = ROOT / "runs" / "bt_flows" / "okxuai_bt_fsl10_portable"
        if port.exists():
            for sub in ("candles", "funding"):
                s = STAGING / "data" / sub
                if not s.exists():
                    continue
                d = port / "data" / sub
                if d.exists():
                    shutil.rmtree(d)
                shutil.copytree(s, d)
            print(f"copied into {port / 'data'}", flush=True)

    if not args.no_zip:
        if ZIP_PATH.exists():
            ZIP_PATH.unlink()
        print(f"zipping -> {ZIP_PATH}", flush=True)
        n = 0
        with zipfile.ZipFile(
            ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as zf:
            for p in STAGING.rglob("*"):
                if p.is_file():
                    zf.write(p, arcname=str(Path(OUT_NAME) / p.relative_to(STAGING)))
                    n += 1
                    if n % 500 == 0:
                        print(f"  zip files={n}", flush=True)
        print(f"zip_done size_GB={ZIP_PATH.stat().st_size/1e9:.2f} files={n}", flush=True)

    return 0


if __name__ == "__main__":
    # Windows spawn needs guard
    raise SystemExit(main())
