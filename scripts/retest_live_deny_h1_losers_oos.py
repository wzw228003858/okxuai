#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OOS deny test: pick losing coins on first half of last 1y, test second half.

Train (H1): empty deny, dump trades, coins with pnl<0 and n>=MIN_N.
Test (H2): empty vs old universe_wf_deny vs new H1-loser deny.
Day-end topup 500, 6-slot, TP3/SL10, SL-cool 1h, TP immediate, no window.
"""
from __future__ import annotations

import json
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_deny_h1_losers_oos_last1y.json"
TXT = ROOT / "runs" / "bt_flows" / "live_deny_h1_losers_oos_last1y.txt"
NEW_DENY = ROOT / "runs" / "bt_flows" / "deny_h1_losers.json"
MIN_N = 5
TOPUP = 500.0


def _trim(maps: dict, lo: int, hi: int) -> dict:
    out = {}
    for inst, m in maps.items():
        nm = {t: r for t, r in m.items() if lo <= int(t) <= hi}
        if nm:
            out[inst] = nm
    return out


def _slim(r: dict) -> dict:
    return {
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_topup": r.get("n_topup"),
        "topup_sum": r.get("topup_sum"),
        "win_exit_pct": r.get("win_exit_pct"),
        "range": r.get("range"),
        "blew": r.get("blew"),
    }


def _run(maps, stamps, deny, t0, t1, ib, *, keep_trades: bool = False) -> dict:
    return a6.simulate_6slot(
        maps,
        stamps,
        set(deny),
        cool=False,
        t0=t0,
        t1=t1,
        tp=0.03,
        sl=0.10,
        max_slots=6,
        max_hold_h=24,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        intrabar=ib,
        topup_floor=TOPUP,
        keep_trades=keep_trades,
    )


def _losers(trades: list[dict], min_n: int = MIN_N) -> tuple[list[str], list[dict]]:
    st: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0, "sl": 0, "tp": 0})
    for x in trades:
        inst = str(x.get("inst") or "")
        if not inst:
            continue
        s = st[inst]
        s["n"] += 1
        s["pnl"] += float(x.get("pnl") or 0)
        if x.get("reason") == "sl":
            s["sl"] += 1
        elif x.get("reason") == "tp":
            s["tp"] += 1
    rows = []
    deny = []
    for inst, s in st.items():
        if s["n"] < min_n:
            continue
        rec = {
            "inst": inst,
            "n": s["n"],
            "pnl": round(s["pnl"], 2),
            "sl": s["sl"],
            "tp": s["tp"],
            "sl_rate": round(s["sl"] / s["n"], 3),
        }
        rows.append(rec)
        if s["pnl"] < 0:
            deny.append(inst)
    rows.sort(key=lambda r: r["pnl"])
    deny.sort()
    return deny, rows


def main() -> int:
    t_load = time.time()
    old = bt.load_deny()
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    keep = last - 370 * bt.DAY_MS
    cut = last - 365 * bt.DAY_MS
    year = [t for t in stamps if cut <= t <= last]
    mid = year[len(year) // 2]
    h1_1 = mid
    h2_0 = mid
    h2_1 = last + 1
    maps = _trim(maps, keep - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in stamps if keep <= t <= last]
    print(
        f"deny OOS last1y | old_deny={len(old)} | "
        f"H1={datetime.fromtimestamp(cut/1000, tz=bt.BJ).date()}->"
        f"{datetime.fromtimestamp((h1_1-1)/1000, tz=bt.BJ).date()} | "
        f"H2={datetime.fromtimestamp(h2_0/1000, tz=bt.BJ).date()}->"
        f"{datetime.fromtimestamp(last/1000, tz=bt.BJ).date()} | "
        f"load_s={time.time()-t_load:.1f}",
        flush=True,
    )
    ib = IntraBarResolver(offline=False, keep_from_ms=keep, http_workers=1)

    print("run H1 empty deny + trades", flush=True)
    r1 = _run(maps, stamps, set(), cut, h1_1, ib, keep_trades=True)
    new_deny, stats = _losers(r1.get("trades") or [])
    NEW_DENY.write_text(
        json.dumps(
            {
                "generated": datetime.now(tz=bt.BJ).strftime("%Y-%m-%d %H:%M:%S%z"),
                "method": "H1 last1y losers pnl<0 n>=5 empty-deny train",
                "train_range": r1.get("range"),
                "min_n": MIN_N,
                "n": len(new_deny),
                "instruments": new_deny,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        f"H1 empty pnl={r1.get('pnl'):+.1f} end={r1.get('equity_end'):.1f} "
        f"ent={r1.get('n_enter')} new_deny={len(new_deny)} wrote {NEW_DENY}",
        flush=True,
    )
    overlap = sorted(set(new_deny) & set(old))
    print(f"overlap with old deny {len(overlap)}/{len(new_deny)}", flush=True)

    tests = {
        "h2_empty": set(),
        "h2_old_deny": set(old),
        "h2_new_losers": set(new_deny),
    }
    h2 = {}
    for name, deny in tests.items():
        print(f"run {name} n_deny={len(deny)}", flush=True)
        rr = _run(maps, stamps, deny, h2_0, h2_1, ib, keep_trades=False)
        h2[name] = _slim(rr)
        print(
            f"  {name} pnl={rr.get('pnl'):+.1f} end={rr.get('equity_end'):.1f} "
            f"ent={rr.get('n_enter')} topup={rr.get('topup_sum'):.1f}",
            flush=True,
        )

    empty = h2["h2_empty"]
    neu = h2["h2_new_losers"]
    oldr = h2["h2_old_deny"]
    lines = [
        "后半年样本外：空名单 vs 旧黑名单 vs 前半年亏损币新黑名单",
        f"H1 empty pnl={r1.get('pnl'):+.1f} new_deny={len(new_deny)} min_n={MIN_N}",
        f"old_deny={len(old)} overlap={len(overlap)}",
        "",
        f"H2 empty      pnl={empty['pnl']:+.1f} end={empty['equity_end']:.1f} ent={empty['n_enter']} topup={empty['topup_sum']:.1f}",
        f"H2 old_deny   pnl={oldr['pnl']:+.1f} end={oldr['equity_end']:.1f} ent={oldr['n_enter']} topup={oldr['topup_sum']:.1f}",
        f"H2 new_losers pnl={neu['pnl']:+.1f} end={neu['equity_end']:.1f} ent={neu['n_enter']} topup={neu['topup_sum']:.1f}",
        "",
        f"new vs empty: {float(neu['pnl'])-float(empty['pnl']):+.1f}",
        f"old vs empty: {float(oldr['pnl'])-float(empty['pnl']):+.1f}",
        "worst H1 losers:",
    ]
    for rec in stats[:15]:
        if rec["pnl"] >= 0:
            break
        lines.append(
            f"  {rec['inst']:22s} n={rec['n']:3d} pnl={rec['pnl']:+8.1f} sl_rate={rec['sl_rate']:.1%}"
        )
    text = "\n".join(lines)
    print(text, flush=True)
    OUT.write_text(
        json.dumps(
            {
                "parity": "last1y split H1-train/H2-test 6slot topup500 no lookahead on H2",
                "min_n": MIN_N,
                "old_deny_n": len(old),
                "new_deny_n": len(new_deny),
                "overlap_n": len(overlap),
                "h1_empty": _slim(r1),
                "h2": h2,
                "new_deny": new_deny,
                "overlap": overlap,
                "h1_loser_stats": [x for x in stats if x["pnl"] < 0][:40],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    TXT.write_text(text + "\n", encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
