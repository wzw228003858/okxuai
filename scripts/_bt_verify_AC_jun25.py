#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Verify A/C BT engines still match ledger Jun25 equity_end.

A ledger: a5g05_cs2_mfb10 = 650.4
C ledger: t03_a7g15       = 951.2
"""
from __future__ import annotations

import gc
import json
import os
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ["BT_MIN_EQ"] = os.environ.get("BT_MIN_EQ") or "100"
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
LEVER = float(bt.LEVER)
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 100)
WORKERS = int(os.environ.get("BT_WORKERS") or 2)
REC_PATH = ROOT / "runs" / "recommend_F_flip05_trail.json"
FLOW = ROOT / "runs" / "bt_flows"
TAG = str(os.environ.get("BT_VERIFY_TAG") or "F_verify_AC_jun25")
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
LOG = FLOW / f"{TAG}.log"

LEDGER = {
    "a5g05_cs2_mfb10": float(os.environ.get("BT_VERIFY_LEDGER_A") or 650.4),
    "t03_a7g15": float(os.environ.get("BT_VERIFY_LEDGER_C") or 951.2),
}

# BT_VERIFY_WIN=label,YYYY-MM-DD,YYYY-MM-DD
_win = str(os.environ.get("BT_VERIFY_WIN") or "jun25,2025-06-01,2025-07-01").split(",")
if len(_win) != 3:
    raise SystemExit("BT_VERIFY_WIN must be label,start,end")
WINDOWS = [(_win[0].strip(), _win[1].strip(), _win[2].strip())]

BASE_A = {
    "short_sl_board_cool_bj_day": True,
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
    "major_flat_min_btc": 0.01,
    "trail_arm": 0.05,
    "trail_gap": 0.005,
}
# C paper star (b0 / a7fill) overlay — jun25 ledger freeze was pre-mff (Sep22).
# Default mff off to match ledger; set BT_C_MFF=1 for live-recommend stack.
BASE_C = {
    "day_flow_mode": "hedge_day_open",
    "day_flow_btc_thr": 0.003,
    "day_regime_red_thr": 0.003,
    "day_regime_recover_thr": 0.0015,
    "major_flat_only_if_flow_long": os.environ.get("BT_C_MFF", "0").strip()
    not in {"0", "false", "False", ""},
    "majors_ref": "both",
    "day_regime_tight_block_entry": True,
    "trail_arm": 0.07,
    "trail_gap": 0.015,
    "short_sl_board_cool_bj_day": True,
    "flat_loss_bj_open": True,
    "major_flat_short_cool_h": 2.0,
    "day_green_trail_arm": 0.05,
    "day_green_trail_gap": 0.015,
    # C: no cs2, no mfb10 gate
    "consec_sl_cap": 0,
    "major_flat_min_btc": 0.0,
}

VARIANTS = [
    ("a5g05_cs2_mfb10", BASE_A, 0.01),  # soft thr for day_flow / regime
    ("t03_a7g15", BASE_C, 0.003),
]

_WORKER: dict = {}


def _log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    FLOW.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _load_stack() -> dict:
    rec = json.loads(REC_PATH.read_text(encoding="utf-8"))
    stack = dict(rec.get("stack") or {})
    gates = dict(rec.get("gates") or {})
    stack.setdefault("skip_dd_6h", float(gates.get("skip_dd_6h") or 0.10))
    stack.setdefault("min_vol", 20_000_000.0)
    stack.setdefault("max_abs_ret", float(gates.get("max_abs_ret") or 0.0))
    return stack


def _init(keep_ms: int, last_ms: int, stack: dict) -> None:
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except Exception:
        pass
    bt.GATES.update(
        min_disp=0.08,
        min_vol=float(stack.get("min_vol") if stack.get("min_vol") is not None else 20e6),
        min_abs_ret=0.05,
        max_abs_ret=float(
            stack.get("max_abs_ret") if stack.get("max_abs_ret") is not None else 0.0
        ),
    )
    bt.TOP_N = 5
    bt.MIN_EQ = float(MIN_EQ)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps_all = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
    ib.drop_cache_daily = False
    _WORKER.update(maps=maps, stamps_all=stamps_all, intrabar=ib, stack=stack)


def _job(item: tuple) -> dict:
    vtag, overlay, soft, label, start_day, end_day = item
    maps = _WORKER["maps"]
    ib = _WORKER["intrabar"]
    base = _WORKER["stack"]
    t0 = _ms(start_day)
    last = _ms(end_day) - bt.HOUR_MS
    stamps = [t for t in _WORKER["stamps_all"] if t0 <= t <= last]
    key = f"{vtag}/{label}"
    if len(stamps) < 24:
        return {"key": key, "variant": vtag, "label": label, "error": "too_few", "equity_end": 0.0}
    gc.collect()
    sl_v = 0.10
    daily_path = FLOW / f"{TAG}_{vtag}_{label}_daily.csv"
    print(f"\n===== START {key} =====", flush=True)
    soft_f = float(soft)
    kw = dict(
        maps=maps,
        stamps=stamps,
        deny=set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.0,
        sl=sl_v,
        lever=float(LEVER),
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
        day_flow_btc_thr=soft_f,
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=float(base.get("skip_dd_6h") or 0.10),
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(LEVER),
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
        day_regime_red_thr=soft_f,
        day_regime_recover_thr=max(0.5 * soft_f, 0.002),
        majors_ref="both",
        daily_path=daily_path,
        daily_print_tag=f"{vtag}/{label}",
        keep_trades=False,
    )
    kw.update(overlay or {})
    try:
        r = a6.simulate_6slot(**kw)
        try:
            ib.drop_cache()
        except Exception:
            pass
        gc.collect()
        eq = float(r.get("equity_end") or 0.0)
        led = float(LEDGER.get(vtag) or 0)
        delta = eq - led
        ok = abs(delta) < 0.15  # allow 0.1 rounding
        out = {
            "key": key,
            "variant": vtag,
            "label": label,
            "equity_end": round(eq, 4),
            "ledger_eq": led,
            "delta": round(delta, 4),
            "match": ok,
            "n_enter": int(r.get("n_enter") or 0),
            "n_enter_long": int(r.get("n_enter_long") or 0),
            "n_sl_short": int(r.get("n_sl_short") or 0),
            "n_trail": int(r.get("n_trail") or 0),
            "daily_path": str(daily_path),
        }
        _log(
            f"{'MATCH' if ok else 'DRIFT'} {key} eq={eq:.1f} ledger={led:.1f} "
            f"delta={delta:+.2f} trail={out['n_trail']} long={out['n_enter_long']}"
        )
        print(f"===== END {key} eq={eq:.1f} =====\n", flush=True)
        return out
    except Exception as e:
        _log(f"FAIL {key}: {e}\n{traceback.format_exc()}")
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "error": str(e),
            "equity_end": 0.0,
            "ledger_eq": float(LEDGER.get(vtag) or 0),
            "match": False,
        }


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    LOG.write_text("", encoding="utf-8")
    stack = _load_stack()
    jobs = [
        (vtag, overlay, soft, lab, s, e)
        for vtag, overlay, soft in VARIANTS
        for lab, s, e in WINDOWS
    ]
    keep = min(_ms(w[1]) for w in WINDOWS)
    last = max(_ms(w[2]) for w in WINDOWS) - bt.HOUR_MS
    _log(
        f"START {TAG} jobs={len(jobs)} workers={WORKERS} "
        f"variants={[v[0] for v in VARIANTS]} wins={[w[0] for w in WINDOWS]}"
    )
    _log(
        f"parity: compound eq*0.95/8 seed500; full USDT-SWAP 1H; "
        f"IntraBarResolver(offline=False); ledger {WINDOWS[0][0]} "
        f"A={LEDGER['a5g05_cs2_mfb10']} C={LEDGER['t03_a7g15']}"
    )
    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=min(WORKERS, len(jobs)),
        initializer=_init,
        initargs=(keep, last, stack),
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            results.append(fut.result())
    results.sort(key=lambda r: str(r.get("variant") or ""))
    payload = {
        "tag": TAG,
        "ledger": LEDGER,
        "window": WINDOWS[0],
        "results": results,
        "all_match": all(bool(r.get("match")) for r in results),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        TAG,
        "parity: A=a5g05_cs2_mfb10 thr1% cs2+mfb10 | C=t03_a7g15 thr0.3% a7g15 | Jun25",
        "",
        f"{'variant':<22}{'eq':>9}{'ledger':>9}{'delta':>9}  verdict",
    ]
    for r in results:
        v = str(r.get("variant"))
        eq = float(r.get("equity_end") or 0)
        led = float(r.get("ledger_eq") or 0)
        dlt = float(r.get("delta") or (eq - led))
        ver = "MATCH" if r.get("match") else ("ERR" if r.get("error") else "DRIFT")
        lines.append(f"{v:<22}{eq:9.1f}{led:9.1f}{dlt:+9.2f}  {ver}")
    lines.append("")
    lines.append(f"all_match={payload['all_match']}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    _log(f"DONE all_match={payload['all_match']} -> {OUT.name}")
    return 0 if payload["all_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
