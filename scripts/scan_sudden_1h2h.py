#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Scan liquid USDT-SWAP for sudden large 1H / 2H moves (live OKX)."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
load_dotenv(ROOT / ".env", override=True)

from okxuai.client import OkxClient  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "sudden_1h2h_now.json"
MIN_VOL = 5e6
TOP_N_UNI = 150
THR = 0.05  # 5%


def main() -> int:
    c = OkxClient(
        os.getenv("OKX_LIVE_API_KEY") or os.getenv("OKX_API_KEY") or "x",
        os.getenv("OKX_LIVE_API_SECRET") or os.getenv("OKX_API_SECRET") or "y",
        os.getenv("OKX_LIVE_API_PASSPHRASE") or os.getenv("OKX_API_PASSPHRASE") or "z",
        demo=False,
    )
    raw = (
        c.request("GET", "/api/v5/market/tickers", params={"instType": "SWAP"}).get(
            "data"
        )
        or []
    )
    rows = []
    for t in raw:
        inst = t.get("instId") or ""
        if not inst.endswith("-USDT-SWAP"):
            continue
        try:
            last = float(t.get("last") or 0)
            open24 = float(t.get("open24h") or 0)
            vol = float(t.get("volCcy24h") or 0)
        except Exception:
            continue
        if last <= 0 or open24 <= 0 or vol < MIN_VOL:
            continue
        rows.append((inst, last, open24, vol, last / open24 - 1.0))
    rows.sort(key=lambda x: -x[3])
    uni = rows[:TOP_N_UNI]
    print(f"liquid={len(uni)} thr=±{THR*100:.0f}% scanning 1H…", flush=True)

    hits = []
    for i, (inst, last, open24, vol, r24) in enumerate(uni, 1):
        try:
            data = (
                c.request(
                    "GET",
                    "/api/v5/market/candles",
                    params={"instId": inst, "bar": "1H", "limit": "6"},
                ).get("data")
                or []
            )
        except Exception:
            continue
        if len(data) < 3:
            continue
        try:
            c1 = float(data[1][4])
            o1 = float(data[1][1])
            c2 = float(data[2][4])
            c3 = float(data[3][4]) if len(data) > 3 else c2
        except Exception:
            continue
        if min(c1, c2, c3, o1) <= 0:
            continue
        r1_close = c1 / c2 - 1.0
        r1_body = c1 / o1 - 1.0
        r2_close = c1 / c3 - 1.0
        r_now = last / c1 - 1.0
        score = max(abs(r1_close), abs(r2_close), abs(r_now), abs(r1_body))
        if score >= THR:
            signed = [
                ("1H", r1_close),
                ("1Hb", r1_body),
                ("2H", r2_close),
                ("now", r_now),
            ]
            best = max(signed, key=lambda x: abs(x[1]))
            hits.append(
                {
                    "inst": inst,
                    "vol24_m": round(vol / 1e6, 1),
                    "r24_pct": round(r24 * 100, 2),
                    "r1_close_pct": round(r1_close * 100, 2),
                    "r1_body_pct": round(r1_body * 100, 2),
                    "r2_close_pct": round(r2_close * 100, 2),
                    "r_now_pct": round(r_now * 100, 2),
                    "score_pct": round(score * 100, 2),
                    "side": "up" if best[1] > 0 else "down",
                    "driver": best[0],
                }
            )
        if i % 40 == 0:
            print(f"  {i}/{len(uni)} hits={len(hits)}", flush=True)
        time.sleep(0.04)

    hits.sort(key=lambda x: -x["score_pct"])
    downs = [h for h in hits if h["side"] == "down"]
    ups = [h for h in hits if h["side"] == "up"]

    print(
        f"\n=== sudden |1H/2H/now| >= {THR*100:.0f}%  (top{TOP_N_UNI} liquid) ===",
        flush=True,
    )
    hdr = (
        f"{'inst':<22} {'side':>4} {'drv':>4} {'score':>7} "
        f"{'1H':>7} {'1Hb':>7} {'2H':>7} {'now':>7} {'24h':>7} {'volM':>7}"
    )
    print(hdr, flush=True)
    for h in hits[:35]:
        print(
            f"{h['inst']:<22} {h['side']:>4} {h['driver']:>4} {h['score_pct']:7.2f} "
            f"{h['r1_close_pct']:7.2f} {h['r1_body_pct']:7.2f} {h['r2_close_pct']:7.2f} "
            f"{h['r_now_pct']:7.2f} {h['r24_pct']:7.2f} {h['vol24_m']:7.1f}",
            flush=True,
        )
    print(f"\ndown={len(downs)} up={len(ups)} total={len(hits)}", flush=True)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "thr_pct": THR * 100,
                "universe_n": len(uni),
                "min_volCcy24h": MIN_VOL,
                "hits": hits,
                "top_down": downs[:15],
                "top_up": ups[:15],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
