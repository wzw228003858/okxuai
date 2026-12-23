#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""COMPOUND-ONLY master retest — replaces any fixed-500 narratives.

All sizing: current_eq * 0.95 / 2, max_margin=0, stop if eq<=0.
Seed eq0=500 is starting capital only (not a fixed book).

Variants:
  A  open24 @ open fill + deny + cool          (live-like)
  D  prevH close rank @ open + deny + cool
  1  late :55 close rank+fill + deny + cool
  3  twophase open24→close confirm + deny + cool
  C  look-ahead close@open + deny + cool       (NOT liveable)
  C0 look-ahead close@open no deny no cool     (old fantasy path)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_approx123 as approx  # noqa: E402
import retest_F_live_now as bt  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "COMPOUND_ONLY_master.json"
TXT = ROOT / "runs" / "bt_flows" / "COMPOUND_ONLY_master.txt"


def dump_block(sessions, *, cool: bool) -> dict:
    block = {}
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
        block[lab] = bt.windowize(sessions, n, cool=cool)
    full = bt.simulate_live(sessions, cool=cool)
    if sessions:
        full["range"] = f"{sessions[0].day}->{sessions[-1].day}"
        full["n_sessions"] = len(sessions)
    block["full"] = full
    return block


def fmt_row(lab: str, r: dict) -> str:
    return (
        f"{lab:>4}  eq={r.get('equity_end', 0):10.1f}  pnl={r.get('pnl', 0):+10.1f}  "
        f"ret={r.get('ret_pct', 0):+8.1f}%  dd={r.get('dd', 0):6.2f}%  "
        f"min={r.get('min_eq', 0):8.1f}  blew={str(r.get('blew')):5s}  "
        f"tr={r.get('n_trade_sessions', 0):4d}  cool={r.get('n_skip_cool', 0):4d}  "
        f"{r.get('range', '')}"
    )


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []

    def log(s: str = "") -> None:
        print(s, flush=True)
        lines.append(s)

    log("=" * 72)
    log("COMPOUND ONLY — no fixed-500 book. Seed=500, size=eq*0.95/2, stop eq<=0")
    log("IGNORE any prior fixed-500 / 固定本金 tables.")
    log("=" * 72)

    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    log(f"universe={len(panel)} deny={len(deny)}")

    specs = [
        ("A_open24_live-like", "A_open24", True, deny),
        ("D_prevH_close", "2_prevH", True, deny),
        ("1_late55_close_fill", "1_late55", True, deny),
        ("3_twophase", "3_twophase", True, deny),
        ("C_lookahead@open+deny+cool_NOT_LIVE", "C_lookahead_open", True, deny),
        ("C0_lookahead@open_no_deny_no_cool_NOT_LIVE", "C_lookahead_open", False, set()),
    ]

    report = {
        "live": False,
        "sizing": "COMPOUND_ONLY",
        "fixed_500": False,
        "note": "Seed equity 500 only; every fill scales with current equity. Do not compare to old fixed-500 tables.",
        "variants": {},
    }

    for name, mode, cool, den in specs:
        log(f"\n### {name}  cool={cool} deny={len(den)} ###")
        sessions = approx.build_mode(panel, mode=mode, deny=den)
        block = dump_block(sessions, cool=cool)
        report["variants"][name] = block
        for lab in ("1m", "3m", "6m", "1y", "full"):
            log(fmt_row(lab, block[lab]))

    # short invalidation note for old fixed-500 claim
    a1y = report["variants"]["A_open24_live-like"]["1y"]
    log("\n" + "=" * 72)
    log("REPLACES old '固定500+cool ≈ +9k/年' narrative:")
    log(
        f"  live-like COMPOUND 1y → eq_end={a1y.get('equity_end')} pnl={a1y.get('pnl')} "
        f"ret={a1y.get('ret_pct')}% dd={a1y.get('dd')}% (NOT fixed book)"
    )
    log("=" * 72)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"\nwrote {OUT}")
    log(f"wrote {TXT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
