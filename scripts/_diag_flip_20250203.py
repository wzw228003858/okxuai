#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnose flip trail day 2025-02-03 (+542% / 76 entries)."""
from __future__ import annotations

import gc
import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

DAY = "2025-02-03"
EQ0 = 1185.57  # Feb2 EOD flat from flip_daily.csv
LEVER = float(bt.LEVER)


def _ms(ymd: str, hh: int = 0) -> int:
    dt = datetime.strptime(ymd, "%Y-%m-%d").replace(
        hour=hh, tzinfo=bt.BJ
    )
    return int(dt.timestamp() * 1000)


def main() -> None:
    deny = set()
    p = ROOT / "runs" / "deny_useless_like.json"
    if p.exists():
        raw = json.loads(p.read_text(encoding="utf-8"))
        for b in raw.get("bases") or []:
            b = str(b).strip().upper()
            if b and "-" not in b:
                deny.add(f"{b}-USDT-SWAP")

    t0 = _ms("2025-02-03", 0)
    t1 = _ms("2025-02-04", 0) - bt.HOUR_MS
    keep0 = t0 - 2 * bt.DAY_MS
    keep1 = t1 + bt.DAY_MS

    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.30)
    bt.TOP_N = 5
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep0 - bt.DAY_MS, keep1 + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if t0 <= t <= t1]
    print(f"stamps={len(stamps)} first={stamps[0]} last={stamps[-1]}", flush=True)

    ib = IntraBarResolver(offline=False, keep_from_ms=t0 - bt.DAY_MS, http_workers=1)
    ib.drop_cache_daily = False

    # BTC prior day for flip (BJ day-open / prior day-open)
    btc = "BTC-USDT-SWAP"
    bm = maps.get(btc) or {}
    d_prior0 = _ms("2025-02-02", 0)
    d_prior1 = _ms("2025-02-01", 0)

    def _open_at(ts: int) -> float:
        row = bm.get(int(ts))
        if not row:
            return 0.0
        try:
            return float(row[1])
        except Exception:
            return 0.0

    o2 = _open_at(d_prior0)
    o1 = _open_at(d_prior1)
    prior_ret = (o2 / o1 - 1.0) if o1 > 0 and o2 > 0 else None
    print(f"BTC prior-day open ret o2={o2} o1={o1} ret={prior_ret}", flush=True)

    kw = dict(
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.0,
        sl=0.10,
        lever=LEVER,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=0.17,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        daily_sl_cap=1,
        skip_major_up=0.015,
        skip_major_mode="btc",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_up_sticky_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=False,
        board_rank_h=6,
        day_flow_mode="flip_long_up",
        day_flow_btc_thr=0.0,
        trend_dir=False,
        long_from_losers=False,
        short_still_worsening=False,
        skip_if_up_move_24h=0.0,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_sl_init=0.0,
        trail_cool_h=4.0,
        board_displace_filter=True,
        min_list_age_days=30.0,
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(0.10) * LEVER,
        allow_mid_refill=True,
        flat_all_bj_open=True,
        keep_trades=True,
    )
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
    trades = list(r.get("trades") or [])
    day_tr = [t for t in trades if str(t.get("day")) == DAY]
    print(
        f"eq_end={r.get('equity_end')} n_enter={r.get('n_enter')} "
        f"n_tp={r.get('n_tp')} n_sl={r.get('n_sl')} n_trail={r.get('n_trail')} "
        f"day_trades={len(day_tr)}",
        flush=True,
    )

    sides = Counter(str(t.get("side")) for t in day_tr)
    reasons = Counter(str(t.get("reason")) for t in day_tr)
    pnls = [float(t.get("pnl") or 0) for t in day_tr]
    rets = [float(t.get("px_ret") or 0) for t in day_tr]
    margins = [float(t.get("margin") or 0) for t in day_tr]
    holds = [float(t.get("hold_h") or 0) for t in day_tr]
    win = [p for p in pnls if p > 0]
    lose = [p for p in pnls if p <= 0]

    def _pct(xs: list[float], q: float) -> float:
        if not xs:
            return 0.0
        ys = sorted(xs)
        i = min(len(ys) - 1, max(0, int(round(q * (len(ys) - 1)))))
        return ys[i]

    out = {
        "day": DAY,
        "eq0": EQ0,
        "eq_end": r.get("equity_end"),
        "btc_prior_day_ret": prior_ret,
        "n_day_trades": len(day_tr),
        "sides": dict(sides),
        "reasons": dict(reasons),
        "pnl_sum": round(sum(pnls), 2),
        "pnl_win_sum": round(sum(win), 2),
        "pnl_lose_sum": round(sum(lose), 2),
        "n_win": len(win),
        "n_lose": len(lose),
        "pnl_max": max(pnls) if pnls else 0,
        "pnl_min": min(pnls) if pnls else 0,
        "px_ret_max": max(rets) if rets else 0,
        "px_ret_min": min(rets) if rets else 0,
        "px_ret_p50": _pct(rets, 0.5),
        "px_ret_p90": _pct(rets, 0.9),
        "margin_min": min(margins) if margins else 0,
        "margin_max": max(margins) if margins else 0,
        "margin_p50": _pct(margins, 0.5),
        "hold_h_p50": _pct(holds, 0.5),
        "hold_h_max": max(holds) if holds else 0,
        "eq_after_max": max(float(t.get("eq_after") or 0) for t in day_tr) if day_tr else 0,
        "top10_pnl": sorted(day_tr, key=lambda t: -float(t.get("pnl") or 0))[:10],
        "worst5_pnl": sorted(day_tr, key=lambda t: float(t.get("pnl") or 0))[:5],
        "suspicious": [],
    }

    # Bug heuristics
    for t in day_tr:
        pr = float(t.get("px_ret") or 0)
        side = str(t.get("side") or "")
        # long with huge positive px_ret while trail arm is 3% — possible but check
        if abs(pr) > 0.5:
            out["suspicious"].append(
                {"kind": "px_ret_gt_50pct", **{k: t[k] for k in t}}
            )
        # margin > eq_after (impossible compound unless bug)
        m = float(t.get("margin") or 0)
        ea = float(t.get("eq_after") or 0)
        if m > ea * 1.05 and ea > 0:
            out["suspicious"].append({"kind": "margin_gt_eq", **{k: t[k] for k in t}})
        # pnl vs margin*lever*ret mismatch
        exp = m * LEVER * pr
        # exit slip etc — allow 20% slack
        pnl = float(t.get("pnl") or 0)
        if abs(exp) > 1 and abs(pnl - exp) / max(abs(exp), 1e-9) > 0.35:
            # SL book may differ
            if str(t.get("reason")) != "sl":
                out["suspicious"].append(
                    {
                        "kind": "pnl_vs_ret_mismatch",
                        "exp": round(exp, 2),
                        "pnl": pnl,
                        "inst": t.get("inst"),
                        "side": side,
                        "px_ret": pr,
                        "margin": m,
                        "reason": t.get("reason"),
                    }
                )

    # Same inst overlapping same second entries?
    by_inst = Counter((t.get("inst"), t.get("entry_ts")) for t in day_tr)
    dups = [k for k, v in by_inst.items() if v > 1]
    if dups:
        out["suspicious"].append({"kind": "dup_entry_key", "n": len(dups), "sample": dups[:5]})

    path = ROOT / "runs" / "bt_flows" / "_diag_flip_20250203.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    trades_path = ROOT / "runs" / "bt_flows" / "_diag_flip_20250203_trades.json"
    trades_path.write_text(json.dumps(day_tr, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in out if k not in ("top10_pnl", "worst5_pnl")}, indent=2))
    print("wrote", path)
    print("TOP10:")
    for t in out["top10_pnl"]:
        print(
            f"  {t['inst']} {t['side']} ret={t['px_ret']:+.3%} pnl={t['pnl']:+.1f} "
            f"m={t['margin']:.0f} hold={t['hold_h']}h reason={t['reason']} eq={t['eq_after']:.0f}"
        )


if __name__ == "__main__":
    main()
