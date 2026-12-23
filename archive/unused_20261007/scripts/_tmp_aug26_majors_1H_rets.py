#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Aug26 BTC/ETH day returns from **1H** (contrast vs 1m table).

Not authoritative — user asked for 1H cobble side data.
"""
from __future__ import annotations

import csv
import os
import sys
from calendar import monthrange
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
os.chdir(ROOT)

from okxuai.history import (  # noqa: E402
    fetch_history_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

BJ = timezone(timedelta(hours=8))
BAR = "1H"
BAR_MS = 3_600_000
YEAR, MONTH = 2026, 8
INSTS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP")
MIN_BARS = 20
FLOW = ROOT / "runs" / "bt_flows"
OUT_CSV = FLOW / "F_aug26_btc_eth_1H_day_rets.csv"
OUT_TXT = FLOW / "F_aug26_btc_eth_1H_day_rets.txt"
M1_CSV = FLOW / "F_aug26_btc_eth_1m_day_rets.csv"
THR_A, THR_C = 0.01, 0.003


def _ms(day: str, hm: str = "00:00") -> int:
    return int(
        datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H:%M")
        .replace(tzinfo=BJ)
        .timestamp()
        * 1000
    )


def _ts(r) -> int:
    return int(float(r[0]))


def _o(r) -> float:
    return float(r[1])


def _c(r) -> float:
    return float(r[4])


def _ensure(inst: str, start: int, end: int) -> list:
    rows = load_stored_candles(inst, BAR) or []
    win = [r for r in rows if start <= _ts(r) < end]
    expect = (end - start) // BAR_MS
    print(f"{inst} 1H win={len(win)}/{expect}", flush=True)
    if len(win) < expect * 0.9:
        print(f"  HTTP fill {inst} 1H...", flush=True)
        fetched = fetch_history_candles(
            inst, BAR, after_ms=start - BAR_MS, before_ms=end, pause=0.08
        )
        merged = merge_by_ts(rows, fetched)
        if len(merged) != len(rows):
            save_stored_candles(inst, BAR, merged)
        win = [r for r in merged if start <= _ts(r) < end]
        print(f"  after={len(win)}", flush=True)
    return sorted(win, key=_ts)


def _by_day(rows: list) -> dict[str, list]:
    out: dict[str, list] = {}
    for r in rows:
        d = datetime.fromtimestamp(_ts(r) / 1000, BJ).strftime("%Y-%m-%d")
        out.setdefault(d, []).append(r)
    for d in out:
        out[d].sort(key=_ts)
    return out


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    last_d = monthrange(YEAR, MONTH)[1]
    start = _ms(f"{YEAR}-{MONTH:02d}-01")
    end = _ms(f"{YEAR}-{MONTH + 1:02d}-01")
    maps = {inst: _by_day(_ensure(inst, start, end)) for inst in INSTS}
    days = [f"{YEAR}-{MONTH:02d}-{d:02d}" for d in range(1, last_d + 1)]

    m1: dict[str, dict] = {}
    if M1_CSV.exists():
        with M1_CSV.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                m1[row["day"]] = row

    lines = [
        "# Aug26 BTC/ETH day returns (1H cobble — contrast vs 1m)",
        f"window={YEAR}-{MONTH:02d}-01→{YEAR}-{MONTH:02d}-{last_d} BJ",
        "ret = last_1H_close / first_1H_open - 1",
        f"thr A both={THR_A:.1%}  C both={THR_C:.1%}",
        "dB/dE = (1H - 1m) in percentage points",
        "",
        f"{'day':<12} {'btc%':>8} {'eth%':>8} {'avg%':>8} {'dB':>7} {'dE':>7} "
        f"{'nh':>3} {'AL':>3} {'AS':>3} {'CL':>3} {'CS':>3}",
    ]
    rows_out: list[dict] = []
    n_a_l = n_a_s = n_c_l = n_c_s = 0
    for day in days:
        bb = maps["BTC-USDT-SWAP"].get(day) or []
        eb = maps["ETH-USDT-SWAP"].get(day) or []
        br = er = None
        if len(bb) >= MIN_BARS:
            o0, c1 = _o(bb[0]), _c(bb[-1])
            if o0 > 0 and c1 > 0:
                br = c1 / o0 - 1.0
        if len(eb) >= MIN_BARS:
            o0, c1 = _o(eb[0]), _c(eb[-1])
            if o0 > 0 and c1 > 0:
                er = c1 / o0 - 1.0
        avg = None
        if br is not None and er is not None:
            avg = 0.5 * (br + er)
        elif br is not None:
            avg = br
        elif er is not None:
            avg = er
        a_l = (
            br is not None
            and er is not None
            and br >= THR_A - 1e-15
            and er >= THR_A - 1e-15
        )
        a_s = (
            br is not None
            and er is not None
            and br <= -THR_A + 1e-15
            and er <= -THR_A + 1e-15
        )
        c_l = (
            br is not None
            and er is not None
            and br >= THR_C - 1e-15
            and er >= THR_C - 1e-15
        )
        c_s = (
            br is not None
            and er is not None
            and br <= -THR_C + 1e-15
            and er <= -THR_C + 1e-15
        )
        n_a_l += int(a_l)
        n_a_s += int(a_s)
        n_c_l += int(c_l)
        n_c_s += int(c_s)
        m = m1.get(day) or {}
        mb = float(m["btc_ret"]) if m.get("btc_ret") not in (None, "") else None
        me = float(m["eth_ret"]) if m.get("eth_ret") not in (None, "") else None
        db = (br - mb) * 100 if br is not None and mb is not None else float("nan")
        de = (er - me) * 100 if er is not None and me is not None else float("nan")
        rows_out.append(
            {
                "day": day,
                "src_bar": "1H",
                "btc_ret": None if br is None else round(br, 6),
                "eth_ret": None if er is None else round(er, 6),
                "avg_ret": None if avg is None else round(avg, 6),
                "btc_bars": len(bb),
                "eth_bars": len(eb),
                "d_btc_vs_1m_pp": None if db != db else round(db, 4),
                "d_eth_vs_1m_pp": None if de != de else round(de, 4),
                "A_both_long": int(a_l),
                "A_both_short": int(a_s),
                "C_both_long": int(c_l),
                "C_both_short": int(c_s),
            }
        )
        lines.append(
            f"{day:<12} "
            f"{(br * 100 if br is not None else float('nan')):>8.2f} "
            f"{(er * 100 if er is not None else float('nan')):>8.2f} "
            f"{(avg * 100 if avg is not None else float('nan')):>8.2f} "
            f"{db:>+7.2f} {de:>+7.2f} {len(bb):>3} "
            f"{'Y' if a_l else '.':>3} {'Y' if a_s else '.':>3} "
            f"{'Y' if c_l else '.':>3} {'Y' if c_s else '.':>3}"
        )

    lines += [
        "",
        f"bar=1H days={len(days)}",
        f"A both@1%: long={n_a_l} short={n_a_s}",
        f"C both@0.3%: long={n_c_l} short={n_c_s}",
    ]
    text = "\n".join(lines) + "\n"
    OUT_TXT.write_text(text, encoding="utf-8")
    with OUT_CSV.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
        w.writeheader()
        w.writerows(rows_out)
    print(text, flush=True)
    print(f"wrote {OUT_CSV.name} + {OUT_TXT.name}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
