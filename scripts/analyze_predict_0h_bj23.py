#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""0H = forming BJ23 bar: does so-far move predict the *remainder*?

Uses 15m bars. At +15/+30/+45 into BJ23:
  so_far  = last/open - 1
  remain  = hour_close/last - 1   <-- honest target
  full    = hour_close/open - 1   <-- illusory (so_far already inside it)

Also prior closed momentum (through BJ22) vs remain.
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from okxuai.history import (  # noqa: E402
    ensure_candles,
    load_stored_candles,
)

BJ = timezone(timedelta(hours=8))
MS_15 = 900_000
MS_1H = 3_600_000
OUT = ROOT / "runs" / "bt_flows" / "predict_0h_bj23.json"
TXT = ROOT / "runs" / "bt_flows" / "predict_0h_bj23.txt"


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


def pack(sig: list[float], tgt: list[float]) -> dict:
    return {
        "n": len(sig),
        "ic": round(corr(sig, tgt), 4),
        "hit": round(hit_rate(sig, tgt), 4),
    }


def ensure_15m(inst: str) -> list:
    rows = load_stored_candles(inst, "15m")
    need = 365 * 24 * 4 + 200  # ~1y
    if len(rows) >= need * 0.9:
        print(f"  local 15m ok n={len(rows)}", flush=True)
        return rows
    print(f"  fetching 15m (~14m) n_local={len(rows)}…", flush=True)
    rows = ensure_candles(
        inst, "15m", limit=need, min_bars=need, seed_months=14.0, refresh_tip=True
    )
    print(f"  got n={len(rows)}", flush=True)
    return rows


def analyze(inst: str) -> dict | None:
    rows = ensure_15m(inst)
    by_ts = {int(r[0]): r for r in rows}
    # hour open timestamps that are BJ23
    hour_opens = sorted(
        {
            t
            for t in by_ts
            if datetime.fromtimestamp(t / 1000.0, tz=BJ).hour == 23
            and datetime.fromtimestamp(t / 1000.0, tz=BJ).minute == 0
        }
    )
    if len(hour_opens) < 80:
        return None

    last_day = datetime.fromtimestamp(hour_opens[-1] / 1000.0, tz=BJ).strftime("%Y-%m-%d")
    cut = (
        datetime.strptime(last_day, "%Y-%m-%d").replace(tzinfo=BJ) - timedelta(days=365)
    ).strftime("%Y-%m-%d")

    by_off: dict[int, list[dict]] = {15: [], 30: [], 45: []}
    for t0 in hour_opens:
        day = datetime.fromtimestamp(t0 / 1000.0, tz=BJ).strftime("%Y-%m-%d")
        if day < cut:
            continue
        r0 = by_ts.get(t0)
        if not r0:
            continue
        o = float(r0[1])
        # hour close = close of last 15m in hour = t0+45m close
        r_end = by_ts.get(t0 + 3 * MS_15)
        if not r_end:
            continue
        c_end = float(r_end[4])
        if o <= 0 or c_end <= 0:
            continue
        # prior 1H momentum: close of BJ22 (t0-1H) / close BJ21
        r22 = by_ts.get(t0 - MS_1H + 3 * MS_15)  # BJ22 :45 close ≈ hour close
        r21 = by_ts.get(t0 - 2 * MS_1H + 3 * MS_15)
        prior_1h = None
        if r22 and r21:
            c22, c21 = float(r22[4]), float(r21[4])
            if c22 > 0 and c21 > 0:
                prior_1h = c22 / c21 - 1.0

        full = c_end / o - 1.0
        for mins in (15, 30, 45):
            idx = mins // 15 - 1  # 0,1,2
            rt = by_ts.get(t0 + idx * MS_15)
            if not rt:
                continue
            last = float(rt[4])
            if last <= 0:
                continue
            so_far = last / o - 1.0
            remain = c_end / last - 1.0
            by_off[mins].append(
                {
                    "so_far": so_far,
                    "remain": remain,
                    "full": full,
                    "prior_1h": prior_1h,
                }
            )

    out: dict = {"inst": inst, "offsets_min": {}}
    for mins, arr in by_off.items():
        if len(arr) < 50:
            continue
        so = [x["so_far"] for x in arr]
        rem = [x["remain"] for x in arr]
        ful = [x["full"] for x in arr]
        block = {
            "n": len(arr),
            "so_far_vs_remain": pack(so, rem),
            "so_far_vs_full": pack(so, ful),  # mechanical / illusory
            "mean_abs_so_far": round(sum(abs(x) for x in so) / len(so), 6),
            "mean_abs_remain": round(sum(abs(x) for x in rem) / len(rem), 6),
        }
        pri = [x["prior_1h"] for x in arr if x["prior_1h"] is not None]
        rem_p = [x["remain"] for x in arr if x["prior_1h"] is not None]
        if len(pri) >= 50:
            block["prior1h_vs_remain"] = pack(pri, rem_p)
        out["offsets_min"][str(mins)] = block
    return out


def main() -> int:
    insts = [
        "BTC-USDT-SWAP",
        "ETH-USDT-SWAP",
        "SOL-USDT-SWAP",
        "DOGE-USDT-SWAP",
    ]
    report = {
        "question": "Can we predict 0H (forming BJ23 bar) before close?",
        "honest_target": "remain = hour_close/mid_price - 1",
        "illusory_target": "full = hour_close/open - 1 (so_far already inside)",
        "results": {},
    }
    lines = [
        "0H=当前未收线(BJ23)：盘中已走完能否预测剩余？",
        "诚实目标 remain；full 会虚高（so_far已含在内）",
        "",
    ]
    for inst in insts:
        print(f"analyze {inst}…", flush=True)
        try:
            r = analyze(inst)
        except Exception as e:
            print(f"  FAIL {e}", flush=True)
            continue
        if not r:
            print("  skip", flush=True)
            continue
        report["results"][inst] = r
        lines.append(f"## {inst}")
        for mins, st in r["offsets_min"].items():
            a = st["so_far_vs_remain"]
            b = st["so_far_vs_full"]
            s = (
                f"  +{mins}m n={st['n']}: "
                f"so_far→remain IC={a['ic']} hit={a['hit']} | "
                f"so_far→full IC={b['ic']} hit={b['hit']} "
                f"(abs so_far={st['mean_abs_so_far']} remain={st['mean_abs_remain']})"
            )
            print(s, flush=True)
            lines.append(s)
            if "prior1h_vs_remain" in st:
                p = st["prior1h_vs_remain"]
                s2 = f"         prior1h→remain IC={p['ic']} hit={p['hit']}"
                print(s2, flush=True)
                lines.append(s2)
        lines.append("")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
