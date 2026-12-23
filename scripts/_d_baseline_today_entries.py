# -*- coding: utf-8 -*-
"""One-shot: D baseline independent day→asof entries for today BJ."""
from __future__ import annotations

import json
import os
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
print(
    "window",
    datetime.fromtimestamp(day_open / 1000, BJ).isoformat(),
    "->",
    now.strftime("%Y-%m-%d %H:%M:%S"),
    "hold",
    os.getenv("BT_HOLD_GATE"),
    flush=True,
)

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
# thin / 浅MAE / 多侧 dd 已在 _full_ac_stack_kwargs；这里再写一遍防旧调用方漏字段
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
    flush=True,
)
print(
    "n_enter",
    r.get("n_enter"),
    "n_exit",
    r.get("n_exit"),
    "n_sl",
    r.get("n_sl"),
    "n_trail",
    r.get("n_trail"),
    "n_div",
    r.get("n_div_exit"),
    "n_open_end",
    r.get("n_open_end"),
    flush=True,
)
print("--- entries today ---", flush=True)
if trades:
    print("trade_keys", sorted(trades[0].keys()), flush=True)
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
    regime = t.get("regime") or t.get("entry_reason") or t.get("why") or ""
    print(f"{bj} ENTER {side:5} {inst:8} px={px} regime={regime}", flush=True)
    xt = int(t.get("exit_ts") or t.get("closed_ts") or 0)
    if xt:
        xbj = datetime.fromtimestamp(xt / 1000, BJ).strftime("%H:%M:%S")
        print(
            f"       EXIT  {xbj} reason={t.get('reason') or t.get('exit_reason')} "
            f"pnl={t.get('pnl') if t.get('pnl') is not None else t.get('pnl_usdt')}",
            flush=True,
        )
opens = [
    (
        str(x.get("inst") or "").split("-")[0],
        x.get("side"),
        x.get("entry_px"),
    )
    for x in (r.get("open_legs_end") or [])
]
print("open_end", opens, flush=True)
out = ROOT / "runs" / "bt_flows" / "D_baseline_today_trades.json"
out.write_text(
    json.dumps(
        {
            "asof_bj": now.strftime("%Y-%m-%d %H:%M:%S"),
            "eq0": eq0,
            "equity_end_realized": r.get("equity_end_realized"),
            "n_enter": r.get("n_enter"),
            "n_exit": r.get("n_exit"),
            "trades": trades,
            "open_end": r.get("open_legs_end") or [],
        },
        ensure_ascii=False,
        indent=2,
        default=str,
    ),
    encoding="utf-8",
)
print("wrote", out, flush=True)
