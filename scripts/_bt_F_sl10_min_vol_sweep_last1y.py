#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Last-1y: sweep min_vol (USDT quote) under live F_sl10 rules.

Aligned: anytime 8slot TP3/SL10 hold18, melt17% 不跨日, consecSL 3→12h flat,
SL cool 1h, deny ON, min_list_age 30d, min_abs=5%, entry_block_last 480,
displace ON, compound eq*0.95/8. Window last1y only.
Board: full-universe 1H open24 + min_vol gate (BT approx vs live ticker).
"""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_INTRA_MAX_MEM", "1500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "32")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
MELT = 0.17
MIN_ABS = float(os.environ.get("BT_MIN_ABS") or 0.05)
COARSE = os.environ.get("BT_COARSE", "").strip().lower() in {"1", "true", "yes", "on"}
# Optional fixed window: BT_START / BT_END as YYYY-MM-DD (BJ). Default = last1y.
_BT_START = (os.environ.get("BT_START") or "").strip()
_BT_END = (os.environ.get("BT_END") or "").strip()
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
FLOW = ROOT / "runs" / "bt_flows"


def _window_tag() -> str:
    if _BT_START and _BT_END:
        a = _BT_START.replace("-", "")
        b = _BT_END.replace("-", "")
        return f"F_sl10_min_vol_sweep_{a}_{b}_" + ("coarse" if COARSE else "intrabar")
    return "F_sl10_min_vol_sweep_last1y_" + ("coarse" if COARSE else "intrabar")


TAG = _window_tag()
OUT = FLOW / f"{TAG}_eq{int(round(EQ0))}.json"
TXT = OUT.with_suffix(".txt")

# USDT quote vol thresholds (live recommend = 20e6)
_VOLS_RAW = (os.environ.get("BT_MIN_VOLS") or "2e6,5e6,10e6,20e6,50e6,100e6").strip()
VOLS = [float(x) for x in _VOLS_RAW.replace(" ", "").split(",") if x]
JOBS = [(v, f"min_vol={v/1e6:.0f}M") for v in VOLS]

_WORKER: dict = {}


def _load_deny() -> set[str]:
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    insts = list(raw.get("instruments") or [])
    if not insts:
        for b in raw.get("bases") or []:
            insts.append(f"{str(b).upper()}-USDT-SWAP")
    return set(str(x) for x in insts if x)


def _init(keep_ms: int, last_ms: int) -> None:
    # Workers skip re-sync; parent already aligned universe.
    os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    ib = None
    if not COARSE:
        from bt_intrabar import IntraBarResolver  # noqa: WPS433

        ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
        ib.drop_cache_daily = False
    _WORKER["maps"] = maps
    _WORKER["stamps"] = stamps
    _WORKER["intrabar"] = ib
    _WORKER["deny"] = _load_deny()


def _job(args: tuple) -> dict:
    min_vol, label = args
    maps = _WORKER["maps"]
    stamps = _WORKER["stamps"]
    ib = _WORKER["intrabar"]
    deny = _WORKER["deny"]
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()

    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = float(min_vol)
    bt.GATES["min_abs_ret"] = MIN_ABS
    bt.GATES["max_abs_ret"] = 0.30

    r = a6.simulate_6slot(
        maps,
        stamps,
        deny,
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=MAX_SLOTS,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        topup_floor=0.0,
        keep_trades=False,
        eq0=EQ0,
        consec_sl_cap=3,
        consec_sl_cool_h=12.0,
        consec_sl_flat=True,
        daily_loss_frac=MELT,
        daily_loss_cross_day=False,
        daily_loss_on_trigger="block",
        board_displace_filter=True,
        require_top_n_all_abs=False,
        min_list_age_days=30.0,
        board_rank_h=24,
        board_refresh="hour",
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(a6.SL_BOOK_MARGIN),
    )
    if ib is not None:
        try:
            ib.drop_cache()
        except Exception:
            pass
    gc.collect()

    eq_end = float(r.get("equity_end") or 0)
    ret_pct = (eq_end / EQ0 - 1.0) * 100.0 if EQ0 > 0 else 0.0
    return {
        "label": label,
        "min_vol": float(min_vol),
        "min_vol_m": round(float(min_vol) / 1e6, 2),
        "pnl": r.get("pnl"),
        "equity_end": eq_end,
        "ret_pct": round(ret_pct, 2),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_skip_displace": r.get("n_skip_displace"),
        "n_day_melt": r.get("n_day_melt"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "blew": r.get("blew"),
        "range": r.get("range"),
    }


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    deny = _load_deny()
    mode = "coarse 1H SL-before-TP" if COARSE else "intrabar dual-touch drill"
    print(
        f"parity: min_vol sweep last1y | {mode} | "
        f"aligned=[full universe, compound eq*0.95/{MAX_SLOTS}, "
        f"min_abs={MIN_ABS}, deny n={len(deny)}, melt{MELT:.0%}, "
        f"consecSL3→12h, entry_block_last=480, displace] "
        f"approx=[BT board=1H open24 not live ticker freeze; no hist Top250]",
        flush=True,
    )
    print("loading panel (universe sync unless BT_SKIP_UNIVERSE_SYNC=1)…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    if _BT_START and _BT_END:
        t0 = int(
            datetime.strptime(_BT_START, "%Y-%m-%d")
            .replace(tzinfo=BJ)
            .timestamp()
            * 1000
        )
        # Inclusive end day → last hour of that BJ calendar day
        last = int(
            (
                datetime.strptime(_BT_END, "%Y-%m-%d").replace(tzinfo=BJ)
                + timedelta(hours=23)
            ).timestamp()
            * 1000
        )
        win_name = f"{_BT_START}→{_BT_END}"
    else:
        last = int(stamps_all[-1])
        t0 = int(last - 365 * bt.DAY_MS)
        win_name = "last1y"
    rng = (
        f"{datetime.fromtimestamp(t0 / 1000, BJ):%Y-%m-%d}"
        f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    del maps, stamps_all
    gc.collect()

    # Leave headroom: intrabar is RAM-heavy (esp. if last1y already running)
    default_w = 2 if not COARSE else min(6, len(JOBS))
    workers = max(1, min(int(os.environ.get("BT_WORKERS") or default_w), len(JOBS)))
    print(
        f"jobs={len(JOBS)} workers={workers} window={win_name} range={rng} "
        f"eq0={EQ0} vols={[v/1e6 for v in VOLS]}M",
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, last)
    ) as ex:
        futs = {ex.submit(_job, j): j for j in JOBS}
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            print(
                f"DONE {row['label']}: eq_end={float(row['equity_end']):,.1f} "
                f"ret={row['ret_pct']:+.1f}% dd={row['dd']}% "
                f"ent={row['n_enter']} tp={row['n_tp']} sl={row['n_sl']}",
                flush=True,
            )

    rows.sort(key=lambda x: float(x.get("min_vol") or 0))
    base = next((r for r in rows if abs(float(r["min_vol"]) - 20e6) < 1), None)
    base_eq = float((base or rows[0]).get("equity_end") or EQ0)
    for r in rows:
        r["vs_20m_eq"] = round(float(r.get("equity_end") or 0) - base_eq, 2)
        r["vs_20m_ret_pp"] = round(
            float(r.get("ret_pct") or 0) - float((base or rows[0]).get("ret_pct") or 0),
            2,
        )

    payload = {
        "tag": TAG,
        "window": win_name,
        "range": rng,
        "eq0": EQ0,
        "sizing": f"COMPOUND eq*0.95/{MAX_SLOTS} seed{EQ0:g}",
        "coarse": COARSE,
        "min_abs_ret": MIN_ABS,
        "melt": MELT,
        "deny_n": len(deny),
        "parity_approx": [
            "BT board=1H open24 not live ticker freeze",
            "no hist Top250 snapshots",
        ],
        "rows": rows,
        "best_by_eq": max(rows, key=lambda x: float(x.get("equity_end") or 0))["label"],
        "best_by_dd": min(rows, key=lambda x: float(x.get("dd") or 99))["label"],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"{TAG} | {rng} | eq0={EQ0} | {mode}",
        f"{'min_vol':>10} {'eq_end':>12} {'ret%':>10} {'dd%':>8} "
        f"{'ent':>6} {'tp':>5} {'sl':>5} {'vs20M_eq':>10}",
        "-" * 72,
    ]
    for r in rows:
        lines.append(
            f"{r['min_vol_m']:>8.0f}M "
            f"{float(r['equity_end']):>12,.1f} "
            f"{float(r['ret_pct']):>+9.1f}% "
            f"{float(r['dd'] or 0):>7.1f}% "
            f"{int(r['n_enter'] or 0):>6} "
            f"{int(r['n_tp'] or 0):>5} "
            f"{int(r['n_sl'] or 0):>5} "
            f"{float(r['vs_20m_eq']):>+10,.1f}"
        )
    lines.append("")
    lines.append(f"best_eq={payload['best_by_eq']} best_dd={payload['best_by_dd']}")
    lines.append(f"wrote {OUT}")
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    print(text, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
