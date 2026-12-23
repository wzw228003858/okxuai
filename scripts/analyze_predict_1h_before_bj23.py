#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Predict next 1H before BJ23 close? Same causal cutoff as 12h study."""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
OUT = ROOT / "runs" / "bt_flows" / "predict_1h_before_bj23.json"
TXT = ROOT / "runs" / "bt_flows" / "predict_1h_before_bj23.txt"
FEATS = ("ret_1h", "ret_2h", "ret_6h", "ret_12h", "ret_24h")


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


def analyze(inst: str) -> dict | None:
    rows = load_stored_candles(inst, "1H")
    by_ts = {int(r[0]): r for r in rows}
    samples: list[dict] = []
    for ts, row in by_ts.items():
        dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
        if dt.hour != 22 or dt.minute != 0:
            continue
        c22 = float(row[4])
        if c22 <= 0:
            continue

        def c_at(t: int) -> float | None:
            r = by_ts.get(t)
            if not r:
                return None
            v = float(r[4])
            return v if v > 0 else None

        def bar(t: int) -> tuple[float, float] | None:
            r = by_ts.get(t)
            if not r:
                return None
            o, c = float(r[1]), float(r[4])
            if o <= 0 or c <= 0:
                return None
            return o, c

        c21 = c_at(ts - HOUR_MS)
        c20 = c_at(ts - 2 * HOUR_MS)
        c16 = c_at(ts - 6 * HOUR_MS)
        c10 = c_at(ts - 12 * HOUR_MS)
        cm = c_at(ts - 24 * HOUR_MS)
        if None in (c21, c20, c16, c10, cm):
            continue
        b23 = bar(ts + HOUR_MS)
        b00 = bar(ts + 2 * HOUR_MS)
        if not b23:
            continue
        samples.append(
            {
                "ret_1h": c22 / c21 - 1.0,
                "ret_2h": c22 / c20 - 1.0,
                "ret_6h": c22 / c16 - 1.0,
                "ret_12h": c22 / c10 - 1.0,
                "ret_24h": c22 / cm - 1.0,
                "fwd_bj23_1h": b23[1] / b23[0] - 1.0,
                "fwd_bj00_1h": (b00[1] / b00[0] - 1.0) if b00 else None,
                "day": dt.strftime("%Y-%m-%d"),
            }
        )
    if len(samples) < 100:
        return None
    last = samples[-1]["day"]
    cut = (
        datetime.strptime(last, "%Y-%m-%d").replace(tzinfo=BJ) - timedelta(days=365)
    ).strftime("%Y-%m-%d")
    s1y = [x for x in samples if x["day"] >= cut] or samples
    block: dict = {"n": len(s1y)}
    for f in FEATS:
        xs = [x[f] for x in s1y]
        y1 = [x["fwd_bj23_1h"] for x in s1y]
        y2 = [x["fwd_bj00_1h"] for x in s1y if x["fwd_bj00_1h"] is not None]
        xs2 = [x[f] for x in s1y if x["fwd_bj00_1h"] is not None]
        block[f] = {
            "ic_bj23_1h": round(corr(xs, y1), 4),
            "hit_bj23_1h": round(hit_rate(xs, y1), 4),
            "ic_bj00_1h": round(corr(xs2, y2), 4),
            "hit_bj00_1h": round(hit_rate(xs2, y2), 4),
        }
    block["base_up_bj23"] = round(
        sum(1 for x in s1y if x["fwd_bj23_1h"] > 0) / len(s1y), 4
    )
    return block


def main() -> int:
    insts = [
        "BTC-USDT-SWAP",
        "ETH-USDT-SWAP",
        "SOL-USDT-SWAP",
        "DOGE-USDT-SWAP",
    ]
    report: dict = {}
    lines = [
        "23点收线前预测接下来1小时？无前视",
        "特征=BJ22及更早收线",
        "目标A: BJ23 open->close (同根1H)",
        "目标B: BJ00 open->close (23收完后下一根)",
        "",
    ]
    for inst in insts:
        print(f"analyze {inst}…", flush=True)
        r = analyze(inst)
        if not r:
            print(f"  skip {inst}", flush=True)
            continue
        report[inst] = r
        print(f"  n_1y={r['n']}", flush=True)
        lines.append(f"## {inst} n_1y={r['n']}")
        for f in FEATS:
            st = r[f]
            s = (
                f"  {f}: IC(BJ23 bar)={st['ic_bj23_1h']} hit={st['hit_bj23_1h']} | "
                f"IC(BJ00 bar)={st['ic_bj00_1h']} hit={st['hit_bj00_1h']}"
            )
            print(s, flush=True)
            lines.append(s)
        lines.append(f"  base_up_bj23={r['base_up_bj23']}")
        lines.append("")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps(
            {
                "causal": "BJ22 closes only",
                "targets": ["BJ23 o->c", "BJ00 o->c"],
                "last_1y": report,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
