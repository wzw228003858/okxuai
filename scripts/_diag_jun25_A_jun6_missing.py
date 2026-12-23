#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jun25 A: name the missing Jun6 entry (stars 21 vs now 20).

Runs current engine keep_trades + entry_trace, and Sep20 S9Re keep_trades.
"""
from __future__ import annotations

import gc
import json
import os
import shutil
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ["BT_MIN_EQ"] = "100"
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.pop("BT_COARSE", None)
os.environ["BT_ENTRY_TRACE_DAY"] = "2025-06-06"

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
FLOW = ROOT / "runs" / "bt_flows"
REC = ROOT / "runs" / "recommend_F_flip05_trail.json"
HIST = Path(
    r"C:\Users\Administrator\AppData\Roaming\Cursor\User\History\f1e3651\S9Re.py"
)
S9RE_MOD = ROOT / "scripts" / "_retest_6slot_S9Re_sep20.py"
OUT = FLOW / "F_diag_jun25_A_jun6_missing.json"
TXT = FLOW / "F_diag_jun25_A_jun6_missing.txt"

OVERLAY = {
    "short_sl_board_cool_bj_day": True,
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
    "major_flat_min_btc": 0.01,
    "trail_arm": 0.05,
    "trail_gap": 0.005,
}


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _bj(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000.0, BJ).strftime("%Y-%m-%d %H:%M")


def _kw(maps, stamps, ib, stack: dict) -> dict:
    soft = 0.01
    sl_v = 0.10
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.0,
        sl=sl_v,
        lever=float(bt.LEVER),
        max_slots=8,
        max_hold_h=0,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=EQ0,
        consec_sl_cap=0,
        daily_loss_frac=0.0,
        daily_sl_cap=0,
        skip_major_up=0.0,
        skip_major_mode="either",
        major_up_ref="day_open",
        flat_short_on_major_up=True,
        major_flat_short_cool_h=2.0,
        short_sl_board_cool_bj_day=True,
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=soft,
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=float(stack.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(bt.LEVER),
        allow_mid_refill=True,
        flat_all_bj_open=False,
        flat_loss_bj_open=True,
        div_exit_thr=0.02,
        div_entry_thr=0.02,
        div_entry_max_lead=0.05,
        div_exit_min_btc=0.008,
        div_exit_min_hold_sec=1800.0,
        div_cool_h=1.0,
        div_exit_keep_profit=True,
        div_lookback_h=2.0,
        div_keep_when_loose=False,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=soft,
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
        keep_trades=True,
    )
    kw.update(OVERLAY)
    return kw


def _norm_trades(trades: list) -> list[dict]:
    out = []
    for tr in trades:
        ets = int(tr.get("entry_ts") or 0)
        xts = int(tr.get("exit_ts") or 0)
        out.append(
            {
                "inst": str(tr.get("inst") or ""),
                "side": str(tr.get("side") or ""),
                "entry_ts": ets,
                "exit_ts": xts,
                "entry_bj": _bj(ets) if ets else "",
                "exit_bj": _bj(xts) if xts else "",
                "reason": str(tr.get("reason") or ""),
                "pnl": tr.get("pnl"),
                "entry_px": tr.get("entry_px"),
            }
        )
    return out


def _jun6(trades: list[dict]) -> list[dict]:
    return [t for t in trades if t["entry_bj"].startswith("2025-06-06")]


def main() -> int:
    rec = json.loads(REC.read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    t0 = _ms("2025-06-01")
    last = _ms("2025-07-01") - bt.HOUR_MS
    keep_ms = t0

    bt.GATES.update(
        min_disp=0.08,
        min_vol=float(stack.get("min_vol") or 20e6),
        min_abs_ret=0.05,
        max_abs_ret=float(stack.get("max_abs_ret") or 0.0),
    )
    bt.TOP_N = 5
    bt.MIN_EQ = 100.0
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last]

    lines: list[str] = []
    payload: dict = {}

    # ---- current engine ----
    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
    ib.drop_cache_daily = False
    print("START current keep_trades+trace", flush=True)
    r_cur = a6.simulate_6slot(**_kw(maps, stamps, ib, stack))
    tr_cur = _norm_trades(list(r_cur.get("trades") or []))
    j6_cur = _jun6(tr_cur)
    trace = list(r_cur.get("entry_trace") or [])
    print(
        f"DONE current eq={float(r_cur.get('equity_end') or 0):.2f} "
        f"jun6_ent={len(j6_cur)} trace={len(trace)}",
        flush=True,
    )

    # ---- Sep20 engine ----
    r_s9 = None
    j6_s9: list[dict] = []
    if HIST.is_file():
        shutil.copy2(HIST, S9RE_MOD)
        # strip entry_trace refs if any — S9Re has none; import fresh
        import importlib

        # ensure no stale
        sys.modules.pop("_retest_6slot_S9Re_sep20", None)
        s9 = importlib.import_module("_retest_6slot_S9Re_sep20")
        ib2 = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
        ib2.drop_cache_daily = False
        print("START Sep20 S9Re keep_trades", flush=True)
        kw2 = _kw(maps, stamps, ib2, stack)
        # S9Re may not accept newer kwargs — drop unknowns
        import inspect

        sig = inspect.signature(s9.simulate_6slot)
        kw2 = {k: v for k, v in kw2.items() if k in sig.parameters}
        r_s9 = s9.simulate_6slot(**kw2)
        tr_s9 = _norm_trades(list(r_s9.get("trades") or []))
        j6_s9 = _jun6(tr_s9)
        print(
            f"DONE Sep20 eq={float(r_s9.get('equity_end') or 0):.2f} "
            f"jun6_ent={len(j6_s9)}",
            flush=True,
        )
    else:
        lines.append("S9Re history missing — skip Sep20")

    # compare trade keys
    def key(t: dict) -> tuple:
        return (t["entry_bj"], t["inst"].split("-")[0], t["side"], t["reason"])

    set_cur = {key(t) for t in j6_cur}
    set_s9 = {key(t) for t in j6_s9} if j6_s9 else set()

    lines.append(
        f"current eq={float(r_cur.get('equity_end') or 0):.4f} jun6_ent={len(j6_cur)} "
        f"trails={sum(1 for t in j6_cur if t['reason']=='trail')}"
    )
    if r_s9 is not None:
        lines.append(
            f"Sep20   eq={float(r_s9.get('equity_end') or 0):.4f} jun6_ent={len(j6_s9)} "
            f"trails={sum(1 for t in j6_s9 if t['reason']=='trail')} "
            f"same_as_cur={set_cur==set_s9}"
        )
        if set_cur != set_s9:
            lines.append(f"  only_cur={sorted(set_cur-set_s9)}")
            lines.append(f"  only_s9={sorted(set_s9-set_cur)}")

    lines.append("\n## current Jun6 entries")
    for i, t in enumerate(j6_cur, 1):
        lines.append(
            f"  {i:02d} {t['entry_bj']} {t['side']:5} {t['inst'].split('-')[0]:8} "
            f"-> {t['exit_bj']} {t['reason']} pnl={t['pnl']}"
        )

    # next_board analysis: after polls that filled, who was next?
    polls = [e for e in trace if e.get("kind") == "poll"]
    enters = [e for e in trace if e.get("kind") == "enter"]
    lines.append(f"\n## entry_trace polls={len(polls)} enters={len(enters)}")

    next_ctr: Counter[str] = Counter()
    blocked_ctr: Counter[str] = Counter()
    suspect_rows: list[str] = []
    for p in polls:
        nxt = p.get("next_board") or []
        cands = p.get("candidates") or []
        if not nxt:
            continue
        top = nxt[0]
        inst = str(top.get("inst") or "")
        blk = top.get("blocked")
        base = inst.split("-")[0]
        next_ctr[base] += 1
        if blk:
            blocked_ctr[f"{base}:{blk}"] += 1
        # interesting: free slot but next is clean (would take if +1 slot)
        if int(p.get("free_slots") or 0) <= len(cands) and not blk:
            suspect_rows.append(
                f"  {p['bj']} free={p['free_slots']} took={len(cands)} "
                f"next={base} (clean) open={p['open_n']} mid={p['mid']}"
            )

    lines.append("\n## next_board top (marginal after fill)")
    for name, n in next_ctr.most_common(15):
        lines.append(f"  {name:10} x{n}")
    lines.append("\n## next_board blocked reasons")
    for name, n in blocked_ctr.most_common(15):
        lines.append(f"  {name:20} x{n}")
    lines.append("\n## polls where next was clean (slot-starved candidate)")
    if suspect_rows:
        lines.extend(suspect_rows[:40])
    else:
        lines.append("  (none)")

    # focus busy window 02:00-08:00
    lines.append("\n## poll detail 02:00-08:00 (cand + next3)")
    for p in polls:
        bj = str(p.get("bj") or "")
        if not ("2025-06-06 0" in bj and bj[11:13] in {"02", "03", "04", "05", "06", "07", "08"}):
            # also include 02-09
            hh = bj[11:13] if len(bj) >= 13 else ""
            if hh not in {"02", "03", "04", "05", "06", "07", "08", "09"}:
                continue
        cands = [x.split("-")[0] for x in (p.get("candidates") or [])]
        nxt = p.get("next_board") or []
        nxt_s = ",".join(
            f"{x['inst'].split('-')[0]}:{x.get('blocked') or 'ok'}" for x in nxt[:3]
        )
        lines.append(
            f"  {bj} mid={int(bool(p.get('mid')))} free={p.get('free_slots')} "
            f"open={p.get('open_n')} took={cands} next=[{nxt_s}]"
        )

    payload = {
        "current_eq": r_cur.get("equity_end"),
        "sep20_eq": (r_s9 or {}).get("equity_end") if r_s9 else None,
        "jun6_current": j6_cur,
        "jun6_sep20": j6_s9,
        "same_cur_sep20": set_cur == set_s9,
        "next_board_counts": dict(next_ctr.most_common()),
        "next_blocked_counts": dict(blocked_ctr.most_common()),
        "trace": trace,
        "stars_jun6": {"ent": 21, "trail": 13, "sl": 1, "open_eod": 7},
        "verify_jun6": {"ent": 20, "trail": 12, "sl": 1, "open_eod": 7},
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(TXT.read_text(encoding="utf-8"))
    print(f"wrote {OUT}", flush=True)
    try:
        S9RE_MOD.unlink(missing_ok=True)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
