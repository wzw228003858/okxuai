#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""D baseline live↔BT reconcile (seeded): day-open equity + overnight opens/cool/side.

Compare only BJ 0/1 wave hours: coins, side, exit reason/trigger. Report slip tiers.
Does not change recommend / live.
"""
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
from _live_bt_reconcile_flip05 import (
    _bj_day_open_ms,
    _full_ac_stack_kwargs,
    _gate_f,
)

REC = ROOT / "runs" / "recommend_F_D_bj01_ps60_h1div.json"
STATE = ROOT / "runs" / "accounts" / "D_wzwzh" / "live_board_crush_state.json"
LOG = ROOT / "runs" / "live_board_D.log"
OUT = ROOT / "runs" / "bt_flows" / "D_recon_seeded_today.json"


def _parse_live(day_key: str) -> dict:
    fills: list[dict] = []
    exits: list[dict] = []
    waves: list[dict] = []
    wave_at: dict[str, int] = {}
    fill_re = re.compile(
        r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d+)\s+\[INFO\]\s+"
        r"(LONG|SHORT)\s+(\S+)\s+sz=([0-9.]+)\s+entry=([0-9.eE+-]+)"
    )
    reduce_re = re.compile(
        r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d+)\s+\[INFO\]\s+"
        r"reduce\s+(LONG|SHORT)\s+(\S+)"
    )
    flat_re = re.compile(
        r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d+)\s+\[INFO\]\s+"
        r"flatten reason=(\S+)\s+target=(\[[^\]]*\])"
    )
    wave_re = re.compile(
        r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d+)\s+\[INFO\]\s+"
        r"bj01 wave side=(\S+)\s+n_cap=(\d+).*picks=(\d+)"
    )
    slip_re = re.compile(
        r"fill slip\s+(\S+)\s+last=([0-9.]+)\s+fill=([0-9.]+)\s+\(([0-9.]+)%\)"
    )
    slips: list[dict] = []
    if not LOG.is_file():
        return {
            "fills": fills,
            "exits": exits,
            "waves": waves,
            "wave_at": wave_at,
            "slips": slips,
        }
    for line in LOG.read_text(encoding="utf-8", errors="replace").splitlines():
        if day_key not in line:
            continue
        m = fill_re.match(line)
        if m:
            dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
            ms = int(dt.timestamp() * 1000) + int(m.group(2))
            h = dt.hour
            if h in (0, 1):
                key = f"{day_key}:{h}"
                wave_at.setdefault(key, ms)
            fills.append(
                {
                    "bj": dt.strftime("%H:%M:%S"),
                    "ts": ms,
                    "side": m.group(3).lower(),
                    "inst": m.group(4).split("-")[0],
                    "inst_id": m.group(4),
                    "sz": float(m.group(5)),
                    "entry": float(m.group(6)),
                    "hour": h,
                }
            )
            continue
        m = reduce_re.match(line)
        if m:
            dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
            ms = int(dt.timestamp() * 1000) + int(m.group(2))
            exits.append(
                {
                    "bj": dt.strftime("%H:%M:%S"),
                    "ts": ms,
                    "side": m.group(3).lower(),
                    "inst": m.group(4).split("-")[0],
                    "kind": "reduce",
                }
            )
            continue
        m = flat_re.match(line)
        if m:
            dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
            ms = int(dt.timestamp() * 1000) + int(m.group(2))
            exits.append(
                {
                    "bj": dt.strftime("%H:%M:%S"),
                    "ts": ms,
                    "reason": m.group(3),
                    "target": m.group(4),
                    "kind": "flatten",
                }
            )
            continue
        m = wave_re.match(line)
        if m:
            dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
            ms = int(dt.timestamp() * 1000) + int(m.group(2))
            waves.append(
                {
                    "bj": dt.strftime("%H:%M:%S"),
                    "ts": ms,
                    "side": m.group(3),
                    "n_cap": int(m.group(4)),
                    "picks": int(m.group(5)),
                    "hour": dt.hour,
                    "line": line.strip()[:220],
                }
            )
            continue
        m = slip_re.search(line)
        if m:
            slips.append(
                {
                    "inst": m.group(1).split("-")[0],
                    "last": float(m.group(2)),
                    "fill": float(m.group(3)),
                    "slip_pct": float(m.group(4)),
                }
            )
    return {
        "fills": fills,
        "exits": exits,
        "waves": waves,
        "wave_at": wave_at,
        "slips": slips,
    }


def _seed_overnight_pump(
    state: dict, day_open_ms: int, eq0: float, *, day_key: str
) -> list[dict]:
    """PUMP long held into BJ day (live 2026-10-06 00:00 held=PUMP)."""
    for leg in list(state.get("open_legs") or []):
        if not isinstance(leg, dict):
            continue
        inst = str(leg.get("inst_id") or leg.get("inst") or "")
        if "PUMP" in inst:
            return [
                {
                    "inst": inst,
                    "side": str(leg.get("side") or "long").lower(),
                    "entry": float(leg.get("entry") or 0),
                    "entry_ts": int(leg.get("opened_ts") or day_open_ms - 3600_000),
                    "margin": float(leg.get("margin") or eq0 * 0.95 / 6),
                    "peak_ret": float(leg.get("peak_ret") or 0),
                    "rank_ret": float(leg.get("rank_ret") or 0),
                }
            ]
    # Historical day: reconstruct from carry flat log if that day had overnight PUMP.
    if day_key == "2026-10-06":
        return [
            {
                "inst": "PUMP-USDT-SWAP",
                "side": "long",
                "entry": 0.006333,
                "entry_ts": day_open_ms - 3_600_000,
                "margin": max(1.0, float(eq0) * 0.95 / 6.0),
                "peak_ret": 0.0,
                "rank_ret": 0.0,
            }
        ]
    return []


def main() -> int:
    rec = json.loads(REC.read_text(encoding="utf-8"))
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    lc = rec.get("live_cfg") or {}
    gates = rec.get("gates") or {}
    stack_rec = rec.get("stack") or {}

    # Default: last completed BJ day with live waves in log (or RECON_DAY=YYYY-MM-DD).
    day_env = str(os.environ.get("RECON_DAY") or "").strip()
    if day_env:
        day0 = datetime.strptime(day_env[:10], "%Y-%m-%d").replace(tzinfo=BJ)
    else:
        # Prefer state day_key if log has waves that day; else yesterday when past 0/1.
        sk = str(state.get("day_key") or "").strip()
        if sk:
            day0 = datetime.strptime(sk[:10], "%Y-%m-%d").replace(tzinfo=BJ)
        else:
            day0 = (datetime.now(tz=BJ) - timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
    day_open = int(day0.timestamp() * 1000)
    day_key = day0.strftime("%Y-%m-%d")
    # asof = end of day (or now if same calendar day)
    now_wall = datetime.now(tz=BJ)
    if now_wall.strftime("%Y-%m-%d") == day_key:
        now = now_wall - timedelta(seconds=60)
    else:
        now = day0 + timedelta(days=1) - timedelta(seconds=1)
    now_ms = int(now.timestamp() * 1000)
    hour_ts = int(now.replace(minute=0, second=0, microsecond=0).timestamp() * 1000)

    live = _parse_live(day_key)
    eq0 = float(state.get("day_start_eq") or rec.get("seed_equity") or 500)
    seed_open = _seed_overnight_pump(state, day_open, eq0, day_key=day_key)
    # Day-open side: H0 wave side=short|long only (ignore mix). State may be
    # end-of-day after major_up_flat → long.
    hedge = None
    for w in live.get("waves") or []:
        h_raw = w.get("hour")
        if h_raw is None:
            continue
        try:
            if int(h_raw) != 0:
                continue
        except Exception:
            continue
        s = str(w.get("side") or "").strip().lower()
        if s in {"long", "short"}:
            hedge = s
            break
    if not hedge:
        hs = str(state.get("hedge_flow_side") or "").strip().lower()
        hedge = hs if hs in {"long", "short"} else None
    # Explicit override for recon (day-open causal side).
    env_h = str(os.environ.get("RECON_HEDGE") or "").strip().lower()
    if env_h in {"long", "short"}:
        hedge = env_h
    print(
        f"seed hedge resolve: wave0="
        f"{[w.get('side') for w in (live.get('waves') or []) if int(w.get('hour') or -1)==0]} "
        f"→ {hedge}",
        flush=True,
    )
    # Only seed cools still active at day open (state may hold expired clocks).
    trail_cool = {}
    for inst, until in dict(state.get("trail_cool_until") or {}).items():
        try:
            u = float(until)
        except Exception:
            continue
        ms = int(u * 1000) if u < 1e12 else int(u)
        if ms > day_open:
            trail_cool[str(inst)] = ms
    sl_cool = {}
    for inst, until in dict(state.get("sl_inst_cool_until") or {}).items():
        try:
            u = float(until)
        except Exception:
            continue
        ms = int(u * 1000) if u < 1e12 else int(u)
        if ms > day_open:
            sl_cool[str(inst)] = ms

    print(
        f"window {day_key} 00:00 → {now.strftime('%H:%M:%S')} "
        f"eq0={eq0:.4f} seed_open={[x['inst'].split('-')[0] for x in seed_open]} "
        f"hedge={hedge} tight={bool(state.get('day_regime_tight'))}",
        flush=True,
    )
    print("slip tiers (BT engine):", flush=True)
    print(
        f"  ENTRY_SLIP={a6.ENTRY_SLIP} (8bp base; ×thin≤4 on low 24h vol)",
        flush=True,
    )
    print(
        f"  EXIT_SLIP / SLIP={a6.SLIP} (15bp on SL/trail wick trigger; open-through=open)",
        flush=True,
    )
    print(
        "  live: market fill vs board last (log fill slip %); OCO SL limit at trigger",
        flush=True,
    )

    # Live day-open eq often < default BT_MIN_EQ=200; try_enter hard-gates on that.
    # Recon must still open at live size — lower floor for this process only.
    if float(os.environ.get("BT_MIN_EQ") or 0) > 0:
        bt.MIN_EQ = float(os.environ["BT_MIN_EQ"])
    elif eq0 < 200:
        bt.MIN_EQ = 1.0
        print(f"BT_MIN_EQ lowered → {bt.MIN_EQ} (live eq0={eq0:.2f} < 200)", flush=True)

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
    # sm08L 字段已进 _full_ac_stack_kwargs；再写一遍与 recommend 对齐
    stack.update(
        {
            "bj01_thin_mode": str(
                stack_rec.get("bj01_thin_mode")
                or lc.get("bj01_thin_mode")
                or rec.get("bj01_thin_mode")
                or ""
            ),
            "bj01_thin_vol_pct": float(
                stack_rec.get("bj01_thin_vol_pct")
                or lc.get("bj01_thin_vol_pct")
                or 0.5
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
                (gates.get("skip_dd_6h_long")
                 if gates.get("skip_dd_6h_long") is not None
                 else stack_rec.get("skip_dd_6h_long")
                 or lc.get("skip_dd_6h_long")
                 or 0)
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

    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=False,
        t0=day_open,
        t1=now_ms + 1,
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
        eq0=eq0,
        major_up_ref="day_open",
        board_rank_h=int(lc.get("board_rank_h") or rec.get("board_rank_h") or 6),
        trail_arm=float(lc.get("trail_arm") or 0.03),
        trail_gap=float(lc.get("trail_gap") or 0.005),
        trail_cool_h=4.0,
        stop_at_min_eq=False,
        eod_flat=True,  # force-close so day entries appear in trades
        exit_slip=float(a6.SLIP),
        sl_book_margin=0.1 * 5,
        daily_reset_cool=True,
        keep_trades=True,
        seed_open=seed_open,
        seed_trail_cool_until=trail_cool,
        seed_sl_cool_until=sl_cool,
        seed_day_regime_tight=bool(state.get("day_regime_tight")),
        seed_hedge_flow_side=hedge,
        bj01_log_picks=True,
        bj01_wave_at_ms=live.get("wave_at") or {},
        force_entry_short=False,
        allow_mid_refill=True,
    )
    kw.update(stack)
    kw["force_entry_short"] = False
    kw["allow_mid_refill"] = True

    r = a6.simulate_6slot(**kw)
    trades = [t for t in (r.get("trades") or []) if isinstance(t, dict)]
    bt_entries = []
    bt_exits = []
    seen_ent: set[tuple] = set()
    for t in trades:
        et = int(t.get("entry_ts") or 0)
        inst = str(t.get("inst") or "").split("-")[0]
        side = str(t.get("side") or "").lower()
        if et >= day_open:
            key = (inst, side, et)
            if key not in seen_ent:
                seen_ent.add(key)
                bt_entries.append(
                    {
                        "bj": datetime.fromtimestamp(et / 1000, BJ).strftime("%H:%M:%S"),
                        "side": t.get("side"),
                        "inst": inst,
                        "px": t.get("entry_px") or t.get("entry") or t.get("o"),
                        "regime": t.get("regime"),
                    }
                )
        xt = int(t.get("exit_ts") or 0)
        if xt >= day_open:
            bt_exits.append(
                {
                    "bj": datetime.fromtimestamp(xt / 1000, BJ).strftime("%H:%M:%S"),
                    "side": t.get("side"),
                    "inst": inst,
                    "reason": t.get("reason") or t.get("exit_reason"),
                    "px": t.get("exit_px") or t.get("px"),
                    "pnl": t.get("pnl"),
                }
            )
    # Also surface any still-open (should be empty with eod_flat)
    for leg in r.get("open_legs_end") or []:
        if isinstance(leg, dict):
            print(f"  STILL_OPEN {leg}", flush=True)

    live_ent = {(x["inst"], x["side"]) for x in live["fills"]}
    bt_ent = {(x["inst"], str(x["side"] or "").lower()) for x in bt_entries}
    print("\n=== LIVE entries (0/1) ===", flush=True)
    for x in live["fills"]:
        print(
            f"  {x['bj']} {x['side']:5} {x['inst']:8} entry={x['entry']}",
            flush=True,
        )
    print("=== BT entries (seeded) ===", flush=True)
    for x in bt_entries:
        print(
            f"  {x['bj']} {str(x['side']):5} {x['inst']:8} px={x['px']} regime={x['regime']}",
            flush=True,
        )
    print(
        f"entry set live={sorted(live_ent)} bt={sorted(bt_ent)} "
        f"both={sorted(live_ent & bt_ent)} live_only={sorted(live_ent - bt_ent)} "
        f"bt_only={sorted(bt_ent - live_ent)}",
        flush=True,
    )

    print("\n=== LIVE waves ===", flush=True)
    for w in live["waves"]:
        print(f"  {w['bj']} h={w['hour']} side={w['side']} n_cap={w['n_cap']} picks={w['picks']}", flush=True)
    print("=== BT pick log ===", flush=True)
    for snap in r.get("bj01_pick_log") or []:
        print(f"  {snap}", flush=True)

    print("\n=== LIVE exits ===", flush=True)
    for x in live["exits"]:
        print(f"  {x}", flush=True)
    print("=== BT exits ===", flush=True)
    for x in bt_exits:
        print(
            f"  {x['bj']} {x['side']} {x['inst']} reason={x['reason']} px={x['px']} pnl={x['pnl']}",
            flush=True,
        )

    print("\n=== live fill slips (vs board last) ===", flush=True)
    for s in live["slips"]:
        print(f"  {s['inst']} last={s['last']} fill={s['fill']} slip={s['slip_pct']}%", flush=True)

    out = {
        "asof_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
        "day_key": day_key,
        "eq0": eq0,
        "seed_open": seed_open,
        "seed_hedge_flow_side": hedge,
        "seed_day_regime_tight": bool(state.get("day_regime_tight")),
        "slip_tiers": {
            "bt_entry_slip": a6.ENTRY_SLIP,
            "bt_exit_slip": a6.SLIP,
            "note": "entry 8bp×thin; exit 15bp on wick trigger; open-through=open",
        },
        "live": live,
        "bt_entries": bt_entries,
        "bt_exits": bt_exits,
        "bj01_pick_log": r.get("bj01_pick_log") or [],
        "equity_end_realized": r.get("equity_end_realized"),
        "n_skip_btc_lag": r.get("n_skip_btc_lag"),
        "n_skip_bj01_thin": r.get("n_skip_bj01_thin"),
        "cmp_entry": {
            "both": sorted(live_ent & bt_ent),
            "live_only": sorted(live_ent - bt_ent),
            "bt_only": sorted(bt_ent - live_ent),
        },
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
