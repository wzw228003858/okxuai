# -*- coding: utf-8 -*-
"""Independent D BT sim for BJ 2026-10-18 00:00→11:00; dump trades vs live log."""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_HOLD_GATE", "1m")
os.environ.pop("BT_1S_MAX_AGE_DAYS", None)

import retest_F_live_now as bt
import retest_live_6slot_anytime as a6
from bt_intrabar import IntraBarResolver
from okxuai.history import load_stored_candles
from _live_bt_reconcile_flip05 import _full_ac_stack_kwargs, _gate_f

REC = ROOT / "runs" / "recommend_F_D_bj01_ps60_h1div.json"
LOG = ROOT / "runs" / "live_board_D.log"
OUT = ROOT / "runs" / "bt_flows" / "D_sim_recon_20261018_0011.json"


def _live_fills(day: str) -> list[dict]:
    fill_re = re.compile(
        r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d+)\s+\[INFO\]\s+"
        r"(LONG|SHORT)\s+(\S+)\s+sz=([0-9.]+)\s+entry=([0-9.eE+-]+)"
    )
    out = []
    seen = set()
    for line in LOG.open(encoding="utf-8", errors="replace"):
        if not line.startswith(day):
            continue
        hh = int(line[11:13])
        if hh >= 11:
            continue
        m = fill_re.match(line)
        if not m:
            continue
        inst = m.group(4).split("-")[0]
        side = m.group(3).lower()
        key = (hh, inst, side)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "bj": m.group(1)[11:],
                "hour": hh,
                "side": side,
                "inst": inst,
                "entry": float(m.group(6)),
            }
        )
    return out


def main() -> int:
    day0 = datetime(2026, 10, 18, 0, 0, tzinfo=BJ)
    day_open = int(day0.timestamp() * 1000)
    asof = datetime(2026, 10, 18, 11, 0, tzinfo=BJ)
    asof_ms = int(asof.timestamp() * 1000)
    hour_ts = asof_ms  # 11:00 floor

    rec = json.loads(REC.read_text(encoding="utf-8"))
    lc = rec.get("live_cfg") or {}
    gates = rec.get("gates") or {}
    stack_rec = rec.get("stack") or {}

    t0 = time.time()
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    for inst, m in list(maps.items()):
        for r in (load_stored_candles(inst, "1H") or [])[-72:]:
            try:
                m[int(float(r[0]))] = r
            except Exception:
                pass
    print(f"maps={len(maps)} load_sec={time.time()-t0:.1f}", flush=True)

    stamps = list(range(day_open, hour_ts + 1, 3_600_000))
    ib = IntraBarResolver(offline=False, keep_from_ms=day_open - bt.DAY_MS, http_workers=2)
    stack = _full_ac_stack_kwargs(rec)
    stack.update(
        {
            "bj01_thin_mode": str(
                stack_rec.get("bj01_thin_mode")
                or lc.get("bj01_thin_mode")
                or rec.get("bj01_thin_mode")
                or ""
            ),
            "bj01_thin_vol_pct": float(
                stack_rec.get("bj01_thin_vol_pct") or lc.get("bj01_thin_vol_pct") or 0.5
            ),
            "bj01_mild_ar": float(
                stack_rec.get("bj01_mild_ar") or lc.get("bj01_mild_ar") or 0.1
            ),
            "shallow_mae_thr": float(
                stack_rec.get("shallow_mae_thr")
                or lc.get("shallow_mae_thr")
                or rec.get("shallow_mae_thr")
                or 0
            ),
            "shallow_mae_peak_cap": float(
                stack_rec.get("shallow_mae_peak_cap")
                or lc.get("shallow_mae_peak_cap")
                or 0.01
            ),
            "shallow_mae_long_only": bool(
                stack_rec.get(
                    "shallow_mae_long_only",
                    lc.get("shallow_mae_long_only", rec.get("shallow_mae_long_only", False)),
                )
            ),
            "skip_dd_6h_long": float(
                (
                    gates.get("skip_dd_6h_long")
                    if gates.get("skip_dd_6h_long") is not None
                    else stack_rec.get("skip_dd_6h_long")
                    or lc.get("skip_dd_6h_long")
                    or 0
                )
                or 0
            ),
        }
    )
    bt.TOP_N = int(lc.get("top_n") or rec.get("top_n") or 5)
    bt.GATES = dict(bt.GATES)
    bt.GATES.update(
        min_abs_ret=_gate_f(gates, "min_abs_ret", 0.02),
        max_abs_ret=_gate_f(gates, "max_abs_ret", 0.0),
        min_vol=_gate_f(gates, "min_vol", 20e6),
        min_disp=_gate_f(gates, "min_disp", 0.08),
        skip_dd_6h=_gate_f(gates, "skip_dd_6h", 0.10),
    )
    bt.MIN_EQ = 50.0

    # Fire at BJ hour open (same as live shared entry at 00:00 / 01:00).
    # Do NOT use T−1 pre-scan wave lines (:59) — those are planning only.
    wave_at: dict[str, int] = {
        "2026-10-18:0": day_open,
        "2026-10-18:1": day_open + 3_600_000,
    }

    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=False,
        t0=day_open,
        t1=asof_ms + 1,
        tp=float(lc.get("tp") or rec.get("tp") or 0),
        sl=float(lc.get("sl") or rec.get("sl") or 0.1),
        lever=float(lc.get("lever") or rec.get("lever") or 5),
        max_slots=int(lc.get("max_slots") or rec.get("max_slots") or 6),
        max_hold_h=0,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        poll_sec=30,
        intrabar=ib,
        eq0=500.0,
        major_up_ref="day_open",
        board_rank_h=int(lc.get("board_rank_h") or rec.get("board_rank_h") or 6),
        trail_arm=float(lc.get("trail_arm") or 0.03),
        trail_gap=float(lc.get("trail_gap") or 0.005),
        trail_cool_h=4.0,
        stop_at_min_eq=False,
        eod_flat=False,
        exit_slip=float(a6.SLIP),
        sl_book_margin=0.1 * 5,
        daily_reset_cool=True,
        keep_trades=True,
        seed_open=None,
        seed_day_regime_tight=False,
        seed_hedge_flow_side="short",
        bj01_log_picks=True,
        bj01_wave_at_ms=wave_at,
        force_entry_short=False,
        allow_mid_refill=True,
        majors_maps={
            "BTC-USDT-SWAP": {},
            "ETH-USDT-SWAP": {},
            "SOL-USDT-SWAP": {},
        },
        majors_maps_bar_ms=60_000,
    )
    kw.update(stack)

    print(
        f"SIM window 2026-10-18 00:00→11:00 eq0=500 stamps={len(stamps)} "
        f"wave_at={ {k: datetime.fromtimestamp(v/1000,BJ).strftime('%H:%M:%S') for k,v in wave_at.items()} }",
        flush=True,
    )
    r = a6.simulate_6slot(**kw)
    trades = [t for t in (r.get("trades") or []) if isinstance(t, dict)]
    opens = r.get("open") or r.get("opens") or []

    bt_rows = []
    for t in trades:
        et = int(t.get("entry_ts") or 0)
        xt = int(t.get("exit_ts") or 0)
        if et < day_open and (not xt or xt < day_open):
            continue
        bt_rows.append(
            {
                "inst": str(t.get("inst") or "").split("-")[0],
                "side": str(t.get("side") or "").lower(),
                "entry_bj": datetime.fromtimestamp(et / 1000, BJ).strftime("%H:%M:%S")
                if et
                else None,
                "exit_bj": datetime.fromtimestamp(xt / 1000, BJ).strftime("%H:%M:%S")
                if xt
                else None,
                "entry_px": t.get("entry_px") or t.get("entry") or t.get("o"),
                "exit_px": t.get("exit_px") or t.get("x") or t.get("px"),
                "reason": t.get("reason") or t.get("exit_reason") or t.get("how"),
                "pnl": t.get("pnl") or t.get("d_eq") or t.get("ret"),
                "peak_ret": t.get("peak_ret"),
            }
        )

    live = _live_fills("2026-10-18")
    live_set = {(x["inst"], x["side"]) for x in live}
    bt_set = {(x["inst"], x["side"]) for x in bt_rows if x.get("entry_bj")}
    still_open = []
    for o in opens if isinstance(opens, list) else []:
        if isinstance(o, dict):
            still_open.append(
                {
                    "inst": str(o.get("inst") or "").split("-")[0],
                    "side": o.get("side"),
                    "entry": o.get("entry"),
                    "entry_ts": o.get("entry_ts"),
                    "peak_ret": o.get("peak_ret"),
                }
            )

    out = {
        "mode": "independent_d_baseline_day_to_1100",
        "eq0": 500.0,
        "eq_end": r.get("equity") or r.get("eq") or r.get("equity_end"),
        "stats": {
            "n_enter": r.get("n_enter"),
            "n_trail": r.get("n_trail"),
            "n_sl": r.get("n_sl"),
            "n_open": r.get("n_open"),
        },
        "live_uniq_fills_0011": live,
        "bt_trades": bt_rows,
        "bt_still_open": still_open,
        "set_cmp": {
            "both": sorted(live_set & bt_set),
            "live_only": sorted(live_set - bt_set),
            "bt_only": sorted(bt_set - live_set),
        },
        "pick_log": r.get("bj01_pick_log") or r.get("pick_log") or [],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("=== LIVE uniq fills ===", flush=True)
    for x in live:
        print(f"  {x['bj']} {x['side']} {x['inst']} @{x['entry']}", flush=True)
    print("=== BT trades ===", flush=True)
    for x in bt_rows:
        print(
            f"  {x['entry_bj']}→{x['exit_bj']} {x['side']} {x['inst']} "
            f"in={x['entry_px']} out={x['exit_px']} reason={x['reason']} pnl={x['pnl']}",
            flush=True,
        )
    print("=== still open ===", flush=True)
    for x in still_open:
        print(f"  {x}", flush=True)
    print("=== set ===", out["set_cmp"], flush=True)
    print(f"eq_end={out['eq_end']} stats={out['stats']}", flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
