#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Random 12×1y samples for BJ05×hold6H (grid best) — NO look-ahead.

Also reports BJ06×hold6H as runner-up.
Compound + cool shadow; seed fixed for reproducibility.
"""
from __future__ import annotations

import json
import random
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_hold_hours as hold  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "random_12_bj05_hold6h.json"
TXT = ROOT / "runs" / "bt_flows" / "random_12_bj05_hold6h.txt"

N_SAMPLES = 12
SEED = 20260818
YEAR_MS = 365 * bt.DAY_MS
COMBOS = (
    (5, 6, "BJ05_hold6H"),
    (6, 6, "BJ06_hold6H"),
)


def build_sessions(
    maps, deny: set[str], *, bj_hour: int, hold_h: int
) -> list[bt.Sess]:
    stamps = sorted(
        {
            ts
            for m in maps.values()
            for ts in m
            if datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).hour == bj_hour
            and datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).minute == 0
        }
    )
    out: list[bt.Sess] = []
    for ts in stamps:
        exit_ts = ts + hold_h * bt.HOUR_MS
        dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
        board = bt.board_open24(maps, ts)
        picks = bt.pick_topn_then_gate(board, maps, ts, exit_ts, deny)
        out.append(
            bt.Sess(
                ts=ts,
                exit_ts=exit_ts,
                bj_hour=bj_hour,
                day=dt.strftime("%Y-%m-%d"),
                picks=picks,
            )
        )
    return out


def slice_sim(sessions: list[bt.Sess], t0: int, t1: int) -> dict:
    w = [s for s in sessions if t0 <= s.ts < t1]
    if len(w) < 20:
        return {"ok": False, "n_sessions": len(w)}
    r = hold.simulate_hold(w, cool=True)
    r["ok"] = True
    r["n_sessions"] = len(w)
    r["range"] = f"{w[0].day}->{w[-1].day}"
    return r


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    old = bt.N_WIN
    bt.N_WIN = 1

    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    maps = bt._maps(panel)
    print(
        f"Random {N_SAMPLES}×1y | NO look-ahead | seed={SEED} | "
        f"insts={len(panel)} deny={len(deny)}",
        flush=True,
    )

    report = {
        "lookahead": False,
        "seed": SEED,
        "n_samples": N_SAMPLES,
        "sizing": "COMPOUND eq*0.95 N_WIN=1",
        "cool_shadow": True,
        "combos": {},
    }
    lines = [
        f"随机{N_SAMPLES}段连续一年 · 无前视 · seed={SEED}",
        "open24跌幅Top3→gate deny cool+shadow 复利",
        "",
    ]

    try:
        for bj_h, hold_h, name in COMBOS:
            print(f"\nbuilding {name} full sessions…", flush=True)
            sess = build_sessions(maps, deny, bj_hour=bj_h, hold_h=hold_h)
            if len(sess) < 400:
                print(f"  too few sessions {len(sess)}", flush=True)
                continue
            t_min = sess[0].ts
            t_max = sess[-1].ts
            # starts must allow full year of sessions
            latest_start = t_max - YEAR_MS
            if latest_start <= t_min:
                print("  history too short", flush=True)
                continue
            # candidate starts: session timestamps in [t_min, latest_start]
            cand = [s.ts for s in sess if t_min <= s.ts <= latest_start]
            rng = random.Random(SEED + bj_h * 100 + hold_h)
            starts = sorted(rng.sample(cand, min(N_SAMPLES, len(cand))))
            # if sample < 12 unique enough, resample with more
            while len(starts) < N_SAMPLES and len(cand) >= N_SAMPLES:
                starts = sorted(rng.sample(cand, N_SAMPLES))
                break

            samples = []
            print(
                f"{'#':>2} {'start':12s} {'end':12s} {'pnl':>12} {'eq':>10} "
                f"{'ret%':>8} {'dd':>7} {'tr':>5} blew",
                flush=True,
            )
            lines.append(f"## {name}")
            lines.append(
                f"{'#':>2} {'start':12s} {'end':12s} {'pnl':>12} {'eq':>10} "
                f"{'ret%':>8} {'dd':>7} {'tr':>5} blew"
            )

            for i, t0 in enumerate(starts[:N_SAMPLES], 1):
                t1 = t0 + YEAR_MS
                r = slice_sim(sess, t0, t1)
                if not r.get("ok"):
                    print(f"{i:2d} skip thin window", flush=True)
                    continue
                samples.append(r)
                row = (
                    f"{i:2d} {r['range'].split('->')[0]:12s} "
                    f"{r['range'].split('->')[1]:12s} "
                    f"{r['pnl']:+12.1f} {r['equity_end']:10.1f} "
                    f"{r['ret_pct']:+8.1f} {r['dd']:7.1f} "
                    f"{r['n_trade_sessions']:5d} {r['blew']}"
                )
                print(row, flush=True)
                lines.append(row)

            pnls = [s["pnl"] for s in samples]
            pos = sum(1 for p in pnls if p > 0)
            summary = {
                "n": len(samples),
                "n_positive": pos,
                "n_blew": sum(1 for s in samples if s.get("blew")),
                "pnl_median": round(sorted(pnls)[len(pnls) // 2], 1) if pnls else 0,
                "pnl_mean": round(sum(pnls) / len(pnls), 1) if pnls else 0,
                "pnl_min": round(min(pnls), 1) if pnls else 0,
                "pnl_max": round(max(pnls), 1) if pnls else 0,
                "eq_median": round(
                    sorted(s["equity_end"] for s in samples)[len(samples) // 2], 1
                )
                if samples
                else 0,
            }
            report["combos"][name] = {"summary": summary, "samples": samples}
            summ = (
                f"  summary: pos={pos}/{len(samples)} blew={summary['n_blew']} "
                f"pnl med={summary['pnl_median']} mean={summary['pnl_mean']} "
                f"min={summary['pnl_min']} max={summary['pnl_max']}"
            )
            print(summ, flush=True)
            lines.append(summ)
            lines.append("")
    finally:
        bt.N_WIN = old

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    print(f"wrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
