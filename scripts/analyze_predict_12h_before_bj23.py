#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Can we predict next-12h move *before* BJ23 close? (no look-ahead)

Causal cutoff: use only bars fully closed at/before BJ22 close
  (i.e. known strictly before BJ23 bar finishes).

Features at BJ22 close:
  ret_1h, ret_2h, ret_6h, ret_12h, ret_24h (close-to-close)
  abs_ret_1h, vol proxy

Target from BJ23 open → +12h open (≈ next 12 hours path start at 23:00):
  Or from BJ00 open → +12h (after 23 closes) — also report.

Primary: signal at 22 close → fwd return BJ23 open to BJ11 open next day (12h).
"""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
OUT = ROOT / "runs" / "bt_flows" / "predict_12h_before_bj23.json"
TXT = ROOT / "runs" / "bt_flows" / "predict_12h_before_bj23.txt"


def corr(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 10:
        return float("nan")
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx < 1e-12 or dy < 1e-12:
        return float("nan")
    return num / (dx * dy)


def hit_rate(sig: list[float], fwd: list[float]) -> float:
    ok = tot = 0
    for s, f in zip(sig, fwd):
        if s == 0 or f == 0:
            continue
        tot += 1
        if (s > 0 and f > 0) or (s < 0 and f < 0):
            ok += 1
    return ok / tot if tot else float("nan")


def analyze_inst(inst: str) -> dict | None:
    rows = load_stored_candles(inst, "1H")
    if len(rows) < 500:
        return None
    by_ts = {int(r[0]): r for r in rows}

    # index BJ22 closes
    samples = []
    for ts, row in by_ts.items():
        dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
        if dt.hour != 22 or dt.minute != 0:
            continue
        # need closes at ts-24h .. and forward to ts+1h (23 open≈22 close continuous)
        # entry forecast time = close of 22 = known before 23 closes
        c22 = float(row[4])
        if c22 <= 0:
            continue

        def c_at(t: int) -> float | None:
            r = by_ts.get(t)
            if not r:
                return None
            v = float(r[4])
            return v if v > 0 else None

        def o_at(t: int) -> float | None:
            r = by_ts.get(t)
            if not r:
                return None
            v = float(r[1])
            return v if v > 0 else None

        # features from closed bars ending at 22
        c21 = c_at(ts - HOUR_MS)
        c20 = c_at(ts - 2 * HOUR_MS)
        c16 = c_at(ts - 6 * HOUR_MS)
        c10 = c_at(ts - 12 * HOUR_MS)
        c_m1d = c_at(ts - 24 * HOUR_MS)
        if not all(x is not None for x in (c21, c20, c16, c10, c_m1d)):
            continue

        feat = {
            "ret_1h": c22 / c21 - 1.0,
            "ret_2h": c22 / c20 - 1.0,
            "ret_6h": c22 / c16 - 1.0,
            "ret_12h": c22 / c10 - 1.0,
            "ret_24h": c22 / c_m1d - 1.0,
        }

        # target A: from BJ23 open → +12h (BJ11 next day open)
        t23 = ts + HOUR_MS
        t23_12 = t23 + 12 * HOUR_MS
        o23 = o_at(t23)
        o_fwd = o_at(t23_12)
        if o23 is None or o_fwd is None:
            continue
        fwd_12 = o_fwd / o23 - 1.0

        # target B: from BJ00 open → +12h (after 23 fully closed — stricter "next day")
        t00 = ts + 2 * HOUR_MS
        t00_12 = t00 + 12 * HOUR_MS
        o00 = o_at(t00)
        o00f = o_at(t00_12)
        fwd_00_12 = (o00f / o00 - 1.0) if o00 and o00f else None

        samples.append({**feat, "fwd_23_12h": fwd_12, "fwd_00_12h": fwd_00_12, "day": dt.strftime("%Y-%m-%d")})

    if len(samples) < 100:
        return None

    # last 365 days only + full
    last_day = samples[-1]["day"]
    cut = (
        datetime.strptime(last_day, "%Y-%m-%d").replace(tzinfo=BJ) - timedelta(days=365)
    ).strftime("%Y-%m-%d")
    s1y = [x for x in samples if x["day"] >= cut] or samples

    def pack(arr: list[dict], label: str) -> dict:
        out = {"n": len(arr), "label": label}
        for fname in ("ret_1h", "ret_2h", "ret_6h", "ret_12h", "ret_24h"):
            xs = [x[fname] for x in arr]
            y1 = [x["fwd_23_12h"] for x in arr]
            y2 = [x["fwd_00_12h"] for x in arr if x["fwd_00_12h"] is not None]
            xs2 = [x[fname] for x in arr if x["fwd_00_12h"] is not None]
            out[fname] = {
                "ic_fwd_from_BJ23": round(corr(xs, y1), 4),
                "hit_fwd_from_BJ23": round(hit_rate(xs, y1), 4),
                "ic_fwd_from_BJ00": round(corr(xs2, y2), 4) if y2 else None,
                "hit_fwd_from_BJ00": round(hit_rate(xs2, y2), 4) if y2 else None,
            }
        # naive: sign of ret_1h predicts fwd
        out["baseline_up_freq_fwd23"] = round(
            sum(1 for x in arr if x["fwd_23_12h"] > 0) / len(arr), 4
        )
        return out

    return {
        "inst": inst,
        "n_all": len(samples),
        "full": pack(samples, "full"),
        "last_1y": pack(s1y, "last_1y"),
    }


def main() -> int:
    insts = [
        "BTC-USDT-SWAP",
        "ETH-USDT-SWAP",
        "SOL-USDT-SWAP",
        "DOGE-USDT-SWAP",
    ]
    report = {
        "question": "Before BJ23 close, can we predict next 12h?",
        "causal_cutoff": "features use closes through BJ22 only (known before BJ23 finishes)",
        "target_A": "BJ23 open → +12h open",
        "target_B": "BJ00 open → +12h open",
        "no_lookahead": True,
        "results": {},
    }
    lines = [
        "23点收线前预测之后12小时？无前视实证",
        "特征：仅用 BJ22 及更早已收线（23点收完前已知）",
        "目标A：BJ23开 → +12h；目标B：BJ00开 → +12h",
        "IC≈0 且命中率≈50% → 基本不可预测",
        "",
    ]

    for inst in insts:
        print(f"analyze {inst}…", flush=True)
        r = analyze_inst(inst)
        if not r:
            print(f"  skip {inst}", flush=True)
            continue
        report["results"][inst] = r
        lines.append(f"## {inst}  n_1y={r['last_1y']['n']}")
        print(f"  n_1y={r['last_1y']['n']}", flush=True)
        for fname, st in r["last_1y"].items():
            if fname in ("n", "label", "baseline_up_freq_fwd23"):
                continue
            s = (
                f"  {fname}: IC(23→12h)={st['ic_fwd_from_BJ23']} "
                f"hit={st['hit_fwd_from_BJ23']} | "
                f"IC(00→12h)={st['ic_fwd_from_BJ00']} hit={st['hit_fwd_from_BJ00']}"
            )
            print(s, flush=True)
            lines.append(s)
        lines.append(
            f"  base_up_freq_fwd23={r['last_1y']['baseline_up_freq_fwd23']}"
        )
        lines.append("")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
