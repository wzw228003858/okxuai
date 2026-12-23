#!/usr/bin/env python3
"""Diagnose 2021-01-11 exaggerated day: keep_trades, print cycle stats."""
from __future__ import annotations

import gc
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "diag_20210111_trades.json"


def main() -> int:
    t0 = int(datetime(2021, 1, 8, tzinfo=BJ).timestamp() * 1000)
    t1 = int(datetime(2021, 1, 13, tzinfo=BJ).timestamp() * 1000)
    print("loading…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, t0 - 250 * bt.DAY_MS, t1 + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t < t1]
    bt.GATES["min_abs_ret"] = 0.10
    ib = IntraBarResolver(offline=False, keep_from_ms=t0, http_workers=1)
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=t0,
        t1=t1,
        tp=0.03,
        sl=0.10,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=True,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=True,
        fullbook_loss_frac=0.75,
        fullbook_loss_flat=True,
        fullbook_loss_hold_h=1.0,
        stop_at_min_eq=True,
    )
    trades = list(r.get("trades") or [])
    day = "2021-01-11"
    day_tr = [t for t in trades if str(t.get("day") or t.get("exit_day") or "")[:10] == day
              or (t.get("entry_ts") and datetime.fromtimestamp(int(t["entry_ts"])/1000, BJ).strftime("%Y-%m-%d") == day)]
    # also by exit day
    by_exit: list[dict] = []
    for t in trades:
        ets = int(t.get("exit_ts") or t.get("hit_ts") or 0)
        if not ets:
            continue
        if datetime.fromtimestamp(ets / 1000, BJ).strftime("%Y-%m-%d") == day:
            by_exit.append(t)

    print(f"total trades kept={len(trades)} exit_on_{day}={len(by_exit)}", flush=True)
    reasons = Counter(str(t.get("reason")) for t in by_exit)
    bars = Counter(str(t.get("bar") or t.get("path") or "?") for t in by_exit)
    insts = Counter(str(t.get("inst")) for t in by_exit)
    holds = []
    pnls = []
    margins = []
    for t in by_exit:
        e0 = int(t.get("entry_ts") or 0)
        e1 = int(t.get("exit_ts") or t.get("hit_ts") or 0)
        if e0 and e1:
            holds.append((e1 - e0) / 60_000)
        pnls.append(float(t.get("pnl") or 0))
        margins.append(float(t.get("margin") or 0))

    holds_s = sorted(holds)
    print(f"reasons={dict(reasons)}", flush=True)
    print(f"exit_bar/path sample={bars.most_common(8)}", flush=True)
    print(f"unique_inst={len(insts)} top={insts.most_common(8)}", flush=True)
    if holds_s:
        print(
            f"hold_min median={holds_s[len(holds_s)//2]:.1f} "
            f"p10={holds_s[max(0,len(holds_s)//10)]:.1f} "
            f"p90={holds_s[min(len(holds_s)-1,9*len(holds_s)//10)]:.1f} "
            f"min={holds_s[0]:.1f} max={holds_s[-1]:.1f}",
            flush=True,
        )
    if pnls:
        print(
            f"pnl_sum={sum(pnls):+.1f} mean={sum(pnls)/len(pnls):+.2f} "
            f"margin_mean={sum(margins)/max(len(margins),1):.1f} "
            f"margin_max={max(margins) if margins else 0:.1f}",
            flush=True,
        )
    # same-inst re-entries same day
    ent_by_inst = defaultdict(list)
    for t in by_exit:
        ent_by_inst[str(t.get("inst"))].append(t)
    multi = {k: len(v) for k, v in ent_by_inst.items() if len(v) >= 3}
    print(f"insts_with_≥3_exits_same_day={len(multi)} max_cycles={max(multi.values()) if multi else 0}", flush=True)
    # theoretical: each TP ≈ margin*lever*0.03 - fees
    lever = 5.0
    if margins and pnls:
        exp = [m * lever * 0.03 for m in margins]
        print(
            f"naive_tp_pnl_if_all_tp={sum(exp):+.1f} actual_pnl_sum={sum(pnls):+.1f}",
            flush=True,
        )

    sample = sorted(by_exit, key=lambda x: int(x.get("exit_ts") or 0))[:5] + sorted(
        by_exit, key=lambda x: int(x.get("exit_ts") or 0)
    )[-5:]
    OUT.write_text(
        json.dumps(
            {
                "day": day,
                "n_exit": len(by_exit),
                "reasons": dict(reasons),
                "bars": dict(bars),
                "top_inst": insts.most_common(15),
                "hold_min_stats": {
                    "median": holds_s[len(holds_s) // 2] if holds_s else None,
                    "min": holds_s[0] if holds_s else None,
                    "max": holds_s[-1] if holds_s else None,
                },
                "pnl_sum": round(sum(pnls), 2),
                "margin_max": max(margins) if margins else None,
                "multi_cycle_insts": len(multi),
                "max_cycles_one_inst": max(multi.values()) if multi else 0,
                "sample_trades": sample,
                "sim": {
                    "pnl": r.get("pnl"),
                    "equity_end": r.get("equity_end"),
                    "n_enter": r.get("n_enter"),
                    "n_tp": r.get("n_tp"),
                    "n_sl": r.get("n_sl"),
                    "n_intrabar": r.get("n_intrabar"),
                    "n_intrabar_fallback": r.get("n_intrabar_fallback"),
                    "n_by_bar": dict(getattr(ib, "n_by_bar", {}) or {}),
                },
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
