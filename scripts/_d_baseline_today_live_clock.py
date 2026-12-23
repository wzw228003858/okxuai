# -*- coding: utf-8 -*-
"""Replay D baseline today with live 0/1 fill clocks (board still hour-freeze)."""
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

import retest_F_live_now as bt
import retest_live_6slot_anytime as a6
from bt_intrabar import IntraBarResolver
from okxuai.history import load_stored_candles
from _live_bt_reconcile_flip05 import (
    _bj_day_open_ms,
    _full_ac_stack_kwargs,
    _gate_f,
)

rec = json.loads(
    (ROOT / "runs" / "recommend_F_D_bj01_ps60_h1div.json").read_text(encoding="utf-8")
)
lc = rec.get("live_cfg") or {}
gates = rec.get("gates") or {}
now = datetime.now(tz=BJ) - timedelta(seconds=300)
now_ms = int(now.timestamp() * 1000)
day_open = _bj_day_open_ms(now_ms)
hour_ts = int(now.replace(minute=0, second=0, microsecond=0).timestamp() * 1000)
day_key = datetime.fromtimestamp(day_open / 1000, BJ).strftime("%Y-%m-%d")

_fill_re = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d+)\s+\[INFO\]\s+"
    r"(LONG|SHORT)\s+(\S+)"
)
wave_at: dict[str, int] = {}
live_fills: list[dict] = []
log_path = ROOT / "runs" / "live_board_D.log"
if log_path.is_file():
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _fill_re.match(line)
        if not m:
            continue
        dt = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
        if dt.strftime("%Y-%m-%d") != day_key:
            continue
        ms = int(dt.timestamp() * 1000) + int(m.group(2))
        h = dt.hour
        if h not in (0, 1):
            continue
        key = f"{day_key}:{h}"
        live_fills.append(
            {
                "bj": dt.strftime("%H:%M:%S"),
                "side": m.group(3).lower(),
                "inst": m.group(4).split("-")[0],
                "ts": ms,
            }
        )
        if key not in wave_at:
            wave_at[key] = ms

print("window", datetime.fromtimestamp(day_open / 1000, BJ).isoformat(), "->", now.strftime("%Y-%m-%d %H:%M:%S"), flush=True)
print("live_wave_at", {k: datetime.fromtimestamp(v / 1000, BJ).strftime("%H:%M:%S.%f")[:-3] for k, v in wave_at.items()}, flush=True)
print("live_fills", live_fills, flush=True)
if not wave_at:
    raise SystemExit("no live 0/1 fills in live_board_D.log for today")

t0 = time.time()
panel = bt.load_panel_wide()
maps = bt._maps(panel)
print("maps", len(maps), "load_sec", round(time.time() - t0, 1), flush=True)
for inst, m in list(maps.items()):
    rows = load_stored_candles(inst, "1H") or []
    for r in rows[-48:]:
        try:
            m[int(float(r[0]))] = r
        except Exception:
            pass

stamps = list(range(day_open, hour_ts + 1, 3_600_000))
ib = IntraBarResolver(offline=False, keep_from_ms=day_open - bt.DAY_MS, http_workers=2)
stack = _full_ac_stack_kwargs(rec)
bt.TOP_N = int(lc.get("top_n") or rec.get("top_n") or 5)
bt.GATES = dict(bt.GATES)
bt.GATES.update(
    min_abs_ret=_gate_f(gates, "min_abs_ret", 0.05),
    max_abs_ret=_gate_f(gates, "max_abs_ret", 0.0),
    min_vol=_gate_f(gates, "min_vol", 20e6),
    min_disp=_gate_f(gates, "min_disp", 0.08),
)
eq0 = float(rec.get("seed_equity") or 500)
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
    eod_flat=False,
    exit_slip=float(a6.SLIP),
    sl_book_margin=0.1 * 5,
    daily_reset_cool=True,
    keep_trades=True,
)
kw.update(stack)
kw["force_entry_short"] = False
kw["allow_mid_refill"] = True
kw["bj01_log_picks"] = True
kw["bj01_wave_at_ms"] = wave_at
kw["bj01_thin_mode"] = str(rec.get("bj01_thin_mode") or (lc.get("bj01_thin_mode") or "") or "")
kw["bj01_thin_vol_pct"] = float(rec.get("bj01_thin_vol_pct") or lc.get("bj01_thin_vol_pct") or 0.5)
kw["bj01_mild_ar"] = float(rec.get("bj01_mild_ar") or lc.get("bj01_mild_ar") or 0.1)
r = a6.simulate_6slot(**kw)
trades = r.get("trades") or []
print(
    "eq0",
    eq0,
    "eq_end",
    r.get("equity_end_realized"),
    "mtm",
    r.get("equity_end_mtm"),
    "n_skip_btc_lag",
    r.get("n_skip_btc_lag"),
    "n_skip_bj01_thin",
    r.get("n_skip_bj01_thin"),
    flush=True,
)
print("--- picks ---", flush=True)
for snap in r.get("bj01_pick_log") or []:
    print(snap, flush=True)
print("--- BT entries ---", flush=True)
rows_out = []
for t in trades:
    if not isinstance(t, dict):
        continue
    et = int(t.get("entry_ts") or t.get("opened_ts") or 0)
    if et < day_open:
        continue
    bj = datetime.fromtimestamp(et / 1000, BJ).strftime("%H:%M:%S")
    inst = str(t.get("inst") or "").split("-")[0]
    side = str(t.get("side") or "")
    px = t.get("entry_px") or t.get("entry") or t.get("o")
    xt = int(t.get("exit_ts") or t.get("closed_ts") or 0)
    xbj = datetime.fromtimestamp(xt / 1000, BJ).strftime("%H:%M:%S") if xt else ""
    rec_row = {
        "bj": bj,
        "side": side,
        "inst": inst,
        "px": px,
        "exit_bj": xbj,
        "reason": t.get("reason") or t.get("exit_reason"),
        "pnl": t.get("pnl") if t.get("pnl") is not None else t.get("pnl_usdt"),
    }
    rows_out.append(rec_row)
    print(
        f"{bj} ENTER {side:5} {inst:8} px={px}"
        + (f" EXIT {xbj} {rec_row['reason']} pnl={rec_row['pnl']}" if xt else " OPEN"),
        flush=True,
    )
print("open_end", [(str(x.get("inst") or "").split("-")[0], x.get("side")) for x in (r.get("open_legs_end") or [])], flush=True)
out = ROOT / "runs" / "bt_flows" / "D_baseline_today_live_clock.json"
out.write_text(
    json.dumps(
        {
            "asof_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
            "wave_at": wave_at,
            "live_fills": live_fills,
            "eq0": eq0,
            "equity_end_realized": r.get("equity_end_realized"),
            "n_skip_btc_lag": r.get("n_skip_btc_lag"),
            "n_skip_bj01_thin": r.get("n_skip_bj01_thin"),
            "bj01_pick_log": r.get("bj01_pick_log") or [],
            "trades": rows_out,
            "open_end": r.get("open_legs_end") or [],
        },
        ensure_ascii=False,
        indent=2,
        default=str,
    ),
    encoding="utf-8",
)
print("wrote", out, flush=True)
