#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""COMPOUND ONLY: look-ahead vs no look-ahead return comparison."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_approx123 as approx  # noqa: E402
import retest_F_close_confirm as cc  # noqa: E402
import retest_F_live_now as bt  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "retest_F_lookahead_vs_causal.json"
TXT = ROOT / "runs" / "bt_flows" / "retest_F_lookahead_vs_causal.txt"


def block_approx(mode: str, deny: set[str], cool: bool) -> dict:
    sess = approx.build_mode(panel, mode=mode, deny=deny)
    out = {}
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
        out[lab] = bt.windowize(sess, n, cool=cool)
    full = bt.simulate_live(sess, cool=cool)
    if sess:
        full["range"] = f"{sess[0].day}->{sess[-1].day}"
    out["full"] = full
    return out


def block_confirm(deny: set[str], cool: bool) -> dict:
    sess = cc.build_sessions_confirm(panel, deny)
    out = {}
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
        out[lab] = cc.windowize_confirm(sess, n, cool=cool)
    full = cc.simulate_confirm(sess, cool=cool)
    if sess:
        full["range"] = f"{sess[0].day}->{sess[-1].day}"
    out["full"] = full
    return out


def show(name: str, block: dict) -> None:
    print(f"\n=== {name} ===", flush=True)
    print(
        f"{'win':>4} {'eq':>10} {'pnl':>10} {'ret%':>8} {'dd':>6} {'min':>8} blew",
        flush=True,
    )
    lines.append(f"\n## {name}")
    for lab in ("1m", "3m", "6m", "1y", "full"):
        r = block[lab]
        print(
            f"{lab:>4} {r.get('equity_end', 0):10.1f} {r.get('pnl', 0):10.1f} "
            f"{r.get('ret_pct', 0):8.1f} {r.get('dd', 0):6.2f} {r.get('min_eq', 0):8.1f} "
            f"{str(r.get('blew')):5s}",
            flush=True,
        )
        lines.append(
            f"{lab} eq={r.get('equity_end')} pnl={r.get('pnl')} "
            f"ret={r.get('ret_pct')}% dd={r.get('dd')} blew={r.get('blew')}"
        )


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    print(
        f"COMPOUND ONLY seed=500  insts={len(panel)} deny={len(deny)}",
        flush=True,
    )
    lines = [
        "COMPOUND ONLY — look-ahead vs no look-ahead",
        "WITH: rank=close(H)/close(H-24h) fill=open(H)",
        "NO:   rank=open(H)/open(H-24h) fill=open(H)",
        "CONFIRM: open24 entry + drop if not close-Top3 at H close",
    ]
    report = {
        "sizing": "COMPOUND_ONLY",
        "fixed_500": False,
        "variants": {},
    }

    specs = [
        ("WITH_lookahead +deny+cool", "C_lookahead_open", True, deny, "approx"),
        ("WITH_lookahead no_deny no_cool", "C_lookahead_open", False, set(), "approx"),
        ("NO_lookahead open24 +deny+cool", "A_open24", True, deny, "approx"),
        ("NO_lookahead open24 no_deny no_cool", "A_open24", False, set(), "approx"),
        ("NO_lookahead prevH +deny+cool", "2_prevH", True, deny, "approx"),
        ("CAUSAL_confirm open24+closeTop3 +deny+cool", None, True, deny, "confirm"),
    ]

    for name, mode, cool, den, kind in specs:
        print(f"building {name}…", flush=True)
        if kind == "confirm":
            block = block_confirm(den, cool)
        else:
            block = block_approx(mode, den, cool)
        report["variants"][name] = block
        show(name, block)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    print(f"wrote {TXT}", flush=True)
