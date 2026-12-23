# -*- coding: utf-8 -*-
"""Check which live USDT-SWAP names need 2025 candles for D BT, then optionally fill.

Universe = exchange live USDT-SWAP (refresh). Keep names listed before 2026-01-01.
Need 1H (board) + 1m (BT_HOLD_GATE). No bulk 30s/1s.

  python scripts/_check_y25_d_candles.py
  python scripts/_check_y25_d_candles.py --fill
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.chdir(ROOT)

_env = ROOT / ".env"
if _env.exists():
    for line in _env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v

from fill_candles_2021_now import fetch_universe  # noqa: E402
from okxuai.history import bar_ms, candle_store_path  # noqa: E402

BJ = timezone(timedelta(hours=8))
T0 = int(datetime(2025, 1, 1, tzinfo=BJ).timestamp() * 1000)
T1 = int(datetime(2026, 1, 1, tzinfo=BJ).timestamp() * 1000)
COVER = float(os.environ.get("FILL_COVER") or 0.98)
BARS = ("1H", "1m")
OUT = ROOT / "runs" / "bt_flows" / "F_check_y25_d_candles.json"


def _list_ms(item: dict) -> int:
    for k in ("listTime", "list_time", "listTs"):
        try:
            v = int(float(item.get(k) or 0))
            if v > 0:
                return v
        except Exception:
            pass
    return 0


def _peek_span(path: Path) -> tuple[int | None, int | None, int]:
    """First/last ts + file size. Avoid loading whole 1m JSON."""
    if not path.exists():
        return None, None, 0
    size = int(path.stat().st_size)
    if size < 8:
        return None, None, size
    head = path.open("rb").read(65536).decode("utf-8", "ignore")
    tail_n = min(65536, size)
    with path.open("rb") as f:
        f.seek(max(0, size - tail_n))
        tail = f.read().decode("utf-8", "ignore")
    import re

    ts_re = re.compile(r"\[(?:\"?)(\d{12,14})")
    hs = ts_re.search(head)
    ts_all = ts_re.findall(tail)
    lo = int(hs.group(1)) if hs else None
    hi = int(ts_all[-1]) if ts_all else lo
    return lo, hi, size


def _win(inst: str, bar: str, start: int, end: int) -> dict:
    ms = bar_ms(bar)
    expect = max(1, (end - start) // ms)
    path = candle_store_path(inst, bar)
    lo, hi, size = _peek_span(path)
    if lo is None:
        return {
            "n": 0,
            "expect": expect,
            "ratio": 0.0,
            "ok": False,
            "empty": True,
            "size": size,
        }
    span_ok = lo <= start + ms * 3 and hi >= end - ms * 12
    est_n = max(0, (hi - lo) // ms + 1)
    in_win = max(0, (min(hi, end - ms) - max(lo, start)) // ms + 1)
    return {
        "n": in_win,
        "expect": expect,
        "ratio": round(min(1.0, in_win / expect), 4) if expect else 0.0,
        "ok": bool(span_ok and in_win >= expect * COVER),
        "empty": False,
        "span_lo": lo,
        "span_hi": hi,
        "size": size,
        "span_check": True,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-refresh-universe", action="store_true")
    ap.add_argument("--fill", action="store_true")
    args = ap.parse_args()

    items = fetch_universe(refresh=not args.no_refresh_universe)
    skip_new = []
    need: list[dict] = []
    for it in items:
        inst = str(it.get("instId") or "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        lm = _list_ms(it)
        if lm >= T1:
            skip_new.append(inst)
            continue
        start = max(T0, lm) if lm > 0 else T0
        if start >= T1:
            skip_new.append(inst)
            continue
        need.append({"inst": inst, "listTime": lm, "start": start})

    print(
        f"universe={len(items)} listed_in_or_before_2025={len(need)} "
        f"skip_listed_2026plus={len(skip_new)}",
        flush=True,
    )

    by_bar: dict[str, dict] = {}
    missing: dict[str, list[str]] = {b: [] for b in BARS}
    thin: dict[str, list[dict]] = {b: [] for b in BARS}
    rows_out = []
    for i, rec in enumerate(need, 1):
        inst = rec["inst"]
        start = rec["start"]
        cell = dict(rec)
        cell["bars"] = {}
        for bar in BARS:
            st = _win(inst, bar, start, T1)
            cell["bars"][bar] = st
            if st["empty"]:
                missing[bar].append(inst)
            elif not st["ok"]:
                thin[bar].append(
                    {"inst": inst, "n": st["n"], "expect": st["expect"], "ratio": st["ratio"]}
                )
        rows_out.append(cell)
        if i <= 3 or i % 40 == 0 or i == len(need):
            print(f"  scanned {i}/{len(need)} {inst}", flush=True)

    for bar in BARS:
        ok_n = sum(1 for r in rows_out if r["bars"][bar]["ok"])
        by_bar[bar] = {
            "ok": ok_n,
            "thin": len(thin[bar]),
            "empty": len(missing[bar]),
            "need_fill": len(thin[bar]) + len(missing[bar]),
        }
        print(
            f"  {bar}: ok={ok_n} thin={len(thin[bar])} empty={len(missing[bar])} "
            f"need_fill={by_bar[bar]['need_fill']}",
            flush=True,
        )
        if missing[bar][:12]:
            print(f"    empty sample: {missing[bar][:12]}", flush=True)

    payload = {
        "window": ["2025-01-01", "2026-01-01"],
        "cover": COVER,
        "universe": len(items),
        "need_n": len(need),
        "skip_listed_2026plus_n": len(skip_new),
        "by_bar": by_bar,
        "empty": missing,
        "thin": {b: thin[b][:80] for b in BARS},
        "need_insts": [r["inst"] for r in rows_out],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)

    if not args.fill:
        print("check only — pass --fill to pull missing/thin 1H then 1m", flush=True)
        return 0

    import subprocess

    bars = "1H,1m"
    cmd = [
        sys.executable,
        "-u",
        str(ROOT / "scripts" / "_fill_jan24_candles.py"),
        "--start",
        "2025-01-01",
        "--end",
        "2026-01-01",
        "--bars",
        bars,
        "--workers",
        str(os.environ.get("FILL_WORKERS") or 8),
    ]
    print("FILL", " ".join(cmd), flush=True)
    return int(subprocess.call(cmd, cwd=str(ROOT)))


if __name__ == "__main__":
    raise SystemExit(main())
