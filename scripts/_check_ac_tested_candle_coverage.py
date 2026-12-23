# -*- coding: utf-8 -*-
"""Check 1H coverage for A/C ledger-tested months (jan25–aug26, skip may26)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BJ = timezone(timedelta(hours=8))
CANDLE = ROOT / "data" / "candles"
HOUR = 3_600_000

WINS = [
    ("jan25", "2025-01-01", "2025-02-01"),
    ("feb25", "2025-02-01", "2025-03-01"),
    ("mar25", "2025-03-01", "2025-04-01"),
    ("apr25", "2025-04-01", "2025-05-01"),
    ("may25", "2025-05-01", "2025-06-01"),
    ("jun25", "2025-06-01", "2025-07-01"),
    ("jul25", "2025-07-01", "2025-08-01"),
    ("aug25", "2025-08-01", "2025-09-01"),
    ("sep25", "2025-09-01", "2025-10-01"),
    ("oct25", "2025-10-01", "2025-11-01"),
    ("nov25", "2025-11-01", "2025-12-01"),
    ("dec25", "2025-12-01", "2026-01-01"),
    ("jan26", "2026-01-01", "2026-02-01"),
    ("feb26", "2026-02-01", "2026-03-01"),
    ("mar26", "2026-03-01", "2026-04-01"),
    ("apr26", "2026-04-01", "2026-05-01"),
    ("jun26", "2026-06-01", "2026-07-01"),
    ("jul26", "2026-07-01", "2026-08-01"),
    ("aug26", "2026-08-01", "2026-09-01"),
]

MAJORS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP")


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _load_ts(fp: Path) -> list[int]:
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return []
    out: list[int] = []
    for r in data or []:
        try:
            out.append(int(r[0]))
        except Exception:
            continue
    out.sort()
    return out


def _stats(ts: list[int], lo: int, hi: int) -> tuple[int, int, int]:
    in_win = [t for t in ts if lo <= t < hi]
    exp = max(1, (hi - lo) // HOUR)
    if not in_win:
        return 0, int(exp), 0
    max_gap = 1
    for a, b in zip(in_win, in_win[1:]):
        max_gap = max(max_gap, (b - a) // HOUR)
    max_gap = max(
        max_gap,
        max(1, (in_win[0] - lo) // HOUR),
        max(1, (hi - 1 - in_win[-1]) // HOUR),
    )
    return len(in_win), int(exp), int(max_gap)


def main() -> int:
    files = sorted(CANDLE.glob("*_USDT_SWAP_1H.json"))
    win_bounds = [(n, _ms(a), _ms(b)) for n, a, b in WINS]
    print(f"local 1H files={len(files)}")
    print(f"A/C tested months n={len(WINS)}: {', '.join(w[0] for w in WINS)}")
    print()

    major_ts = {
        m: _load_ts(CANDLE / f"{m.replace('-', '_')}_1H.json") for m in MAJORS
    }
    print("=== majors BTC/ETH ===")
    print(
        f"{'win':<8} {'BTC_n':>6} {'exp':>5} {'gap':>4} "
        f"{'ETH_n':>6} {'exp':>5} {'gap':>4} note"
    )
    weak: list[str] = []
    for name, lo, hi in win_bounds:
        bn, be, bg = _stats(major_ts["BTC-USDT-SWAP"], lo, hi)
        en, ee, eg = _stats(major_ts["ETH-USDT-SWAP"], lo, hi)
        note = "OK"
        if bn < int(0.9 * be) or en < int(0.9 * ee) or bg > 6 or eg > 6:
            note = "WEAK"
            weak.append(name)
        print(f"{name:<8} {bn:6d} {be:5d} {bg:4d} {en:6d} {ee:5d} {eg:4d} {note}")

    # universe: one pass
    print()
    print("=== universe 1H ===")
    print(f"{'win':<8} {'with':>6} {'full80':>7} {'empty':>6} {'pct80':>7}")
    with_c = {n: 0 for n, _, _ in win_bounds}
    full_c = {n: 0 for n, _, _ in win_bounds}
    empty_c = {n: 0 for n, _, _ in win_bounds}
    exp_h = {n: max(1, (hi - lo) // HOUR) for n, lo, hi in win_bounds}

    for i, fp in enumerate(files, 1):
        ts = _load_ts(fp)
        for name, lo, hi in win_bounds:
            if not ts:
                empty_c[name] += 1
                continue
            n = sum(1 for t in ts if lo <= t < hi)
            if n <= 0:
                empty_c[name] += 1
            else:
                with_c[name] += 1
                if n >= int(0.8 * exp_h[name]):
                    full_c[name] += 1
        if i % 100 == 0:
            print(f"  … scanned {i}/{len(files)}", flush=True)

    thin: list[str] = []
    for name, _, _ in win_bounds:
        pct = 100.0 * full_c[name] / max(1, len(files))
        flag = ""
        if pct < 35:
            flag = " << thin"
            thin.append(name)
        print(
            f"{name:<8} {with_c[name]:6d} {full_c[name]:7d} {empty_c[name]:6d} "
            f"{pct:6.1f}%{flag}"
        )

    print()
    if weak:
        print(f"MAJORS WEAK: {', '.join(weak)}")
    else:
        print("MAJORS: all tested months OK (bars≥90% expected, internal gap≤6h).")
    if thin:
        print(f"UNIVERSE thin (<35% files ≥80% month bars): {', '.join(thin)}")
    else:
        print("UNIVERSE: no month below 35% fullish coverage among local 1H files.")
    print(
        "Note: empty includes coins listed after that month (expected); "
        "fullish% is vs current local file count, not live-at-the-time universe."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
