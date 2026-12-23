#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Random 12×1y for live-parity holds — NO look-ahead.

Primary: hold_live_samehour_~24h (BJ00+BJ01, N_WIN=2)
Also: fixed hold_24H for contrast.
Compound + cool shadow; seed fixed.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_hold_hours as hold  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "random_12_live_hold24h.json"
TXT = ROOT / "runs" / "bt_flows" / "random_12_live_hold24h.txt"

N_SAMPLES = 12
SEED = 20260818
YEAR_MS = 365 * bt.DAY_MS
VARIANTS = (
    ("hold_live_samehour_~24h", None),
    ("hold_24H", 24),
)


def slice_sim(sessions: list[bt.Sess], t0: int, t1: int) -> dict:
    w = [s for s in sessions if t0 <= s.ts < t1]
    if len(w) < 40:
        return {"ok": False, "n_sessions": len(w)}
    r = hold.simulate_hold(w, cool=True)
    r["ok"] = True
    r["n_sessions"] = len(w)
    r["range"] = f"{w[0].day}->{w[-1].day}"
    return r


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    # live dual window
    bt.N_WIN = 2

    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    print(
        f"Random {N_SAMPLES}×1y LIVE holds | NO look-ahead | seed={SEED} | "
        f"N_WIN={bt.N_WIN} | insts={len(panel)} deny={len(deny)}",
        flush=True,
    )

    report = {
        "lookahead": False,
        "seed": SEED,
        "n_samples": N_SAMPLES,
        "sizing": "COMPOUND eq*0.95/N_WIN=2",
        "cool_shadow": True,
        "entry": "open24 Top3→gate deny BJ00/01",
        "variants": {},
    }
    lines = [
        f"随机{N_SAMPLES}段连续一年 · 现网进场无前视 · seed={SEED}",
        "open24跌幅Top3→gate deny cool+shadow 5x SL10% 复利 N_WIN=2",
        "",
    ]

    for name, hold_h in VARIANTS:
        print(f"\nbuilding {name}…", flush=True)
        sess = hold.build_sessions_hold(panel, deny, hold_h=hold_h)
        if len(sess) < 400:
            print(f"  too few sessions {len(sess)}", flush=True)
            continue
        t_min = sess[0].ts
        t_max = sess[-1].ts
        latest_start = t_max - YEAR_MS
        if latest_start <= t_min:
            print("  history too short", flush=True)
            continue
        cand = [s.ts for s in sess if t_min <= s.ts <= latest_start]
        rng = random.Random(SEED + (0 if hold_h is None else hold_h))
        starts = sorted(rng.sample(cand, min(N_SAMPLES, len(cand))))

        samples = []
        hdr = (
            f"{'#':>2} {'start':12s} {'end':12s} {'pnl':>12} {'eq':>10} "
            f"{'ret%':>8} {'dd':>7} {'tr':>5} blew"
        )
        print(hdr, flush=True)
        lines.append(f"## {name}")
        lines.append(hdr)

        for i, t0 in enumerate(starts[:N_SAMPLES], 1):
            t1 = t0 + YEAR_MS
            r = slice_sim(sess, t0, t1)
            if not r.get("ok"):
                print(f"{i:2d} skip thin window", flush=True)
                continue
            samples.append(r)
            a, b = r["range"].split("->")
            row = (
                f"{i:2d} {a:12s} {b:12s} "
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
            "dd_median": round(
                sorted(s["dd"] for s in samples)[len(samples) // 2], 1
            )
            if samples
            else 0,
        }
        report["variants"][name] = {"summary": summary, "samples": samples}
        summ = (
            f"  summary: pos={pos}/{len(samples)} blew={summary['n_blew']} "
            f"pnl med={summary['pnl_median']} mean={summary['pnl_mean']} "
            f"min={summary['pnl_min']} max={summary['pnl_max']} "
            f"dd_med={summary['dd_median']}"
        )
        print(summ, flush=True)
        lines.append(summ)
        lines.append("")

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    print(f"wrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
