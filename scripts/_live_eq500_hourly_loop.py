#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Wait until :05 each BJ hour, then compare previous closed hour (accuracy first).

Candle tip + BT can take as long as needed — never blocks live.
"""
from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BJ = timezone(timedelta(hours=8))
MONITOR = ROOT / "scripts" / "_live_eq500_hourly_monitor.py"
LOG = ROOT / "runs" / "bt_flows" / "live_eq500_hourly" / "loop.log"


def _next_run(now: datetime) -> datetime:
    """Next BJ :05 (if already past :05 this hour, next hour :05)."""
    base = now.replace(minute=5, second=0, microsecond=0)
    if now >= base:
        base = base + timedelta(hours=1)
    return base


def main() -> int:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    while True:
        now = datetime.now(BJ)
        nxt = _next_run(now)
        wait = max(1.0, (nxt - now).total_seconds())
        msg = (
            f"{now:%Y-%m-%d %H:%M:%S} sleep {wait:.0f}s until {nxt:%H:%M} "
            f"then accuracy-compare prev hour (slow tip+intrabar OK)\n"
        )
        print(msg, end="", flush=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(msg)
        time.sleep(wait)
        hour = (datetime.now(BJ) - timedelta(hours=1)).strftime("%Y-%m-%dT%H")
        cmd = [py, "-u", str(MONITOR)]
        env = dict(**{k: v for k, v in __import__("os").environ.items()})
        env["BT_HOUR"] = hour
        env["PYTHONUNBUFFERED"] = "1"
        env.setdefault("BT_INTRA", "1")
        env.pop("BT_SKIP_UNIVERSE_SYNC", None)
        line = f"{datetime.now(BJ):%Y-%m-%d %H:%M:%S} RUN hour={hour} (accuracy)\n"
        print(line, end="", flush=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line)
        try:
            p = subprocess.run(
                cmd,
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            out = (p.stdout or "") + (p.stderr or "")
            with LOG.open("a", encoding="utf-8") as f:
                f.write(out)
                f.write(f"exit={p.returncode}\n\n")
            # Windows console may be GBK — never crash the loop on print encoding.
            try:
                chunk = out[-6000:] if len(out) > 6000 else out
                print(chunk, flush=True)
                print(f"exit={p.returncode}", flush=True)
            except UnicodeEncodeError:
                safe = (out[-6000:] if len(out) > 6000 else out).encode(
                    "utf-8", errors="replace"
                ).decode("utf-8", errors="replace")
                sys.stdout.buffer.write(safe.encode("utf-8", errors="replace"))
                sys.stdout.buffer.write(f"\nexit={p.returncode}\n".encode("utf-8"))
                sys.stdout.buffer.flush()
        except Exception as e:
            err = f"loop error: {e}\n"
            try:
                print(err, flush=True)
            except Exception:
                sys.stdout.buffer.write(err.encode("utf-8", errors="replace"))
                sys.stdout.buffer.flush()
            with LOG.open("a", encoding="utf-8") as f:
                f.write(err)


if __name__ == "__main__":
    raise SystemExit(main())
