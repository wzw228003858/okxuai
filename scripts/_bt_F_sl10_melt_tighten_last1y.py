#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 last1y: tighten daily melt (+ optional fullbook loss) vs live melt17.

Parity: recommend_F_sl10 (8slot TP3/SL10 hold18 deny min_age30 displace last8m).
Default window: last1y only (no random12).

Speed knobs (research screens; full parity = unset these):
  BT_COARSE=1              skip IntraBar (1H SL-before-TP)
  BT_SKIP_UNIVERSE_SYNC=1  skip instruments refresh (default here)
  BT_INTRA_CASCADE=5m      stop drill at 5m (skip most 1m I/O)
  BT_INTRA_NO_SUBMIN=1     skip 30s/1s after 1m dual-touch
  BT_INTRA_MAX_FILES / BT_INTRA_MAX_MEM  raise cache (defaults bumped below)
  BT_WORKERS=N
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

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
MAX_SLOTS = 8
COARSE = os.environ.get("BT_COARSE", "").strip().lower() in {"1", "true", "yes", "on"}

FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
_FROM = str(os.environ.get("BT_FROM") or "").strip()
_TO = str(os.environ.get("BT_TO") or "").strip()
_WIN_SUFFIX = (
    f"_{_FROM.replace('-', '')}_{_TO.replace('-', '')}" if (_FROM and _TO) else ""
)
TAG = (
    "F_sl10_melt_tighten_"
    + ("coarse" if COARSE else "intrabar")
    + f"_eq{int(EQ0)}"
    + (_WIN_SUFFIX if _WIN_SUFFIX else "_last1y")
)
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"


def _parse_bj_day(s: str) -> int:
    """BJ calendar YYYY-MM-DD → ms at 00:00."""
    dt = datetime.strptime(str(s).strip()[:10], "%Y-%m-%d").replace(tzinfo=BJ)
    return int(dt.timestamp() * 1000)

# Overrides only change melt / fullbook; rest matches live pack.
# Default run: live melt17 only (set BT_MELT_SWEEP=1 for full grid).
_SWEEP = os.environ.get("BT_MELT_SWEEP", "").strip().lower() in {"1", "true", "yes", "on"}
_ALL_VARIANTS: list[tuple[str, dict]] = [
    ("melt17", {"daily_loss_frac": 0.17, "fullbook_loss_frac": 0.0}),
    ("melt14", {"daily_loss_frac": 0.14, "fullbook_loss_frac": 0.0}),
    ("melt12", {"daily_loss_frac": 0.12, "fullbook_loss_frac": 0.0}),
    ("melt10", {"daily_loss_frac": 0.10, "fullbook_loss_frac": 0.0}),
    (
        "melt17_fullbook75",
        {
            "daily_loss_frac": 0.17,
            "fullbook_loss_frac": 0.75,
            "fullbook_loss_flat": True,
            "fullbook_loss_hold_h": 1.0,
        },
    ),
    (
        "melt12_fullbook75",
        {
            "daily_loss_frac": 0.12,
            "fullbook_loss_frac": 0.75,
            "fullbook_loss_flat": True,
            "fullbook_loss_hold_h": 1.0,
        },
    ),
]
VARIANTS: list[tuple[str, dict]] = (
    _ALL_VARIANTS if _SWEEP else [_ALL_VARIANTS[0]]
)
_only = str(os.environ.get("BT_MELT_ONLY") or "").strip()
if _only:
    want = {x.strip() for x in _only.split(",") if x.strip()}
    VARIANTS = [(lab, ov) for lab, ov in _ALL_VARIANTS if lab in want]
    if not VARIANTS:
        raise SystemExit(f"BT_MELT_ONLY={_only!r} matched no variants")

_WORKER: dict = {}


def _load_deny() -> set[str]:
    out: set[str] = set()
    if not DENY_PATH.exists():
        return out
    try:
        raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
        for x in raw.get("instruments") or []:
            s = str(x).strip()
            if s:
                out.add(s)
        for b in raw.get("bases") or []:
            b = str(b).strip().upper()
            if b and "-" not in b:
                out.add(f"{b}-USDT-SWAP")
    except Exception as e:
        print(f"deny load fail: {e}", flush=True)
    return out


def _init(keep_ms: int, last_ms: int, deny_list: list[str]) -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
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
    _WORKER["deny"] = set(deny_list)


def _run(ov: dict, t0: int, t1: int, *, label: str = "run") -> dict:
    maps = _WORKER["maps"]
    stamps = [t for t in _WORKER["stamps"] if t0 <= t < t1]
    ib = _WORKER["intrabar"]
    deny = _WORKER["deny"]
    gc.collect()
    if len(stamps) < 48:
        return {"pnl": 0.0, "dd": 0.0, "blew": True, "n_enter": 0, "error": "short"}
    # Keep IntraBar file LRU across variants in the same worker (same last1y window).
    daily = FLOW / f"{TAG}_{label}_daily.csv"
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": 0.03,
        "sl": 0.10,
        "max_slots": MAX_SLOTS,
        "max_hold_h": 18,
        "sl_cool_h": 1.0,
        "tp_reentry": "immediate",
        "tp_cool_h": 0.0,
        "tp_pullback_pct": 0.0,
        "entry_window_sec": 0,
        "entry_block_first_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": ib,
        "topup_floor": 0.0,
        "keep_trades": False,
        "eq0": EQ0,
        "consec_sl_cap": 3,
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": 0.17,
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "board_displace_filter": True,
        "require_top_n_all_abs": False,
        "min_list_age_days": 30.0,
        "board_rank_h": 24,
        "board_refresh": "hour",
        "fullbook_loss_frac": 0.0,
        "fullbook_loss_flat": True,
        "fullbook_loss_hold_h": 1.0,
        "stop_at_min_eq": True,
        "eod_flat": True,
        "daily_path": daily,
        "sl_book_margin": float(os.environ.get("BT_SL_BOOK_MARGIN", "0.50") or 0.50),
        "exit_slip": float(os.environ.get("BT_EXIT_SLIP") or a6.SLIP),
    }
    kw.update(ov)
    r = a6.simulate_6slot(maps, stamps, set(deny), **kw)
    return {
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": r.get("ret_pct"),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "n_refill_mid": r.get("n_refill_mid"),
        "n_day_melt": r.get("n_day_melt"),
        "n_skip_day_melt": r.get("n_skip_day_melt"),
        "n_day_melt_unfreeze": r.get("n_day_melt_unfreeze"),
        "n_fullbook_trip": r.get("n_fullbook_trip"),
        "n_skip_fullbook": r.get("n_skip_fullbook"),
        "n_fullbook_flat_legs": r.get("n_fullbook_flat_legs"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "daily_loss_frac": r.get("daily_loss_frac"),
        "fullbook_loss_frac": r.get("fullbook_loss_frac"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "daily_csv": str(daily),
    }


def _job(args: tuple) -> dict:
    label, ov, t0, t1 = args
    row = _run(ov, t0, t1, label=str(label))
    row.update({"kind": "last1y", "label": label, "overrides": ov})
    return row


def _workers(n_jobs: int) -> int:
    cpu = int(os.cpu_count() or 4)
    env = os.getenv("BT_WORKERS")
    if env:
        try:
            return max(1, min(int(env), n_jobs))
        except ValueError:
            pass
    return max(1, min(6, cpu - 2, n_jobs))


def main() -> int:
    deny = sorted(_load_deny())
    FLOW.mkdir(parents=True, exist_ok=True)

    # Parent only needs end stamp for job window labels — avoid a second full-panel parse.
    # Workers still load_panel_wide once each in _init.
    btc = ROOT / "data" / "candles" / "BTC_USDT_SWAP_1H.json"
    if btc.exists():
        rows = json.loads(btc.read_text(encoding="utf-8"))
        last = int(float(rows[-1][0]))
    else:
        panel = bt.load_panel_wide()
        maps = bt._maps(panel)
        del panel
        stamps_all = ob._all_hour_stamps(maps)
        last = int(stamps_all[-1])
        del maps, stamps_all
        gc.collect()

    from_s = str(os.environ.get("BT_FROM") or "").strip()
    to_s = str(os.environ.get("BT_TO") or "").strip()
    if from_s and to_s:
        t0 = _parse_bj_day(from_s)
        t1 = _parse_bj_day(to_s)
        if t1 <= t0:
            raise SystemExit(f"BT_TO must be after BT_FROM: {from_s} → {to_s}")
        keep = t0 - bt.DAY_MS
        last_for_init = t1
        jobs = [(label, ov, t0, t1) for label, ov in VARIANTS]
        rng1 = f"{from_s}→{to_s}"
        win_name = "custom"
    else:
        t_last1y = int(last - 365 * bt.DAY_MS)
        keep = t_last1y - bt.DAY_MS
        last_for_init = last
        jobs = [
            (label, ov, t_last1y, last + bt.HOUR_MS) for label, ov in VARIANTS
        ]
        rng1 = (
            f"{datetime.fromtimestamp(t_last1y / 1000, BJ):%Y-%m-%d}"
            f"→{datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
        )
        win_name = "last1y"

    workers = _workers(len(jobs))
    note = "coarse 1H SL-before-TP" if COARSE else "intrabar drill-down"
    casc = str(os.environ.get("BT_INTRA_CASCADE") or "").strip() or "full"
    print(
        f"jobs={len(jobs)} workers={workers} windows={win_name} range={rng1} "
        f"deny={len(deny)} {note} cascade={casc} "
        f"skip_univ={os.environ.get('BT_SKIP_UNIVERSE_SYNC','')} "
        f"sl_book_m={os.environ.get('BT_SL_BOOK_MARGIN','0.50')}+exit_slip",
        flush=True,
    )
    print(
        "parity: F_sl10 compound eq*0.95/8; deny ON; min_age30; displace; "
        "last8m; hold18; SL cool1h; consecSL3→12h flat; melt from intraday peak no_cross block",
        flush=True,
    )
    for label, ov in VARIANTS:
        print(f"  {label}: {ov}", flush=True)

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(int(keep), int(last_for_init), deny),
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        done = 0
        for fut in as_completed(futs):
            row = fut.result()
            rows.append(row)
            done += 1
            print(
                f"[{done}/{len(jobs)}] {row['label']}: "
                f"eq={float(row.get('equity_end') or 0):.1f} "
                f"pnl={float(row.get('pnl') or 0):+.1f} dd={row.get('dd')}% "
                f"ent={row.get('n_enter')} melt={row.get('n_day_melt')} "
                f"fb={row.get('n_fullbook_trip')} "
                f"daily={row.get('daily_csv') or '-'}",
                flush=True,
            )

    by_label: dict[str, dict] = {}
    for label, ov in VARIANTS:
        last1y = next((r for r in rows if r["label"] == label), None)
        block: dict = {"overrides": ov}
        if last1y is not None:
            block["last1y"] = {
                k: last1y.get(k)
                for k in (
                    "pnl",
                    "equity_end",
                    "ret_pct",
                    "dd",
                    "min_eq",
                    "n_enter",
                    "n_tp",
                    "n_sl",
                    "n_maxhold",
                    "n_day_melt",
                    "n_skip_day_melt",
                    "n_fullbook_trip",
                    "n_skip_fullbook",
                    "n_fullbook_flat_legs",
                    "win_exit_pct",
                    "blew",
                    "range",
                    "daily_loss_frac",
                    "fullbook_loss_frac",
                )
            }
        by_label[label] = block

    base = (by_label.get("melt17") or {}).get("last1y") or {}
    vs: dict[str, dict] = {}
    for label, block in by_label.items():
        if label == "melt17":
            continue
        L = block.get("last1y") or {}
        vs[label] = {
            "last1y_pnl_delta": round(
                float(L.get("pnl") or 0) - float(base.get("pnl") or 0), 2
            )
            if L and base
            else None,
            "last1y_dd_delta": round(
                float(L.get("dd") or 0) - float(base.get("dd") or 0), 2
            )
            if L and base
            else None,
            "last1y_eq_delta": round(
                float(L.get("equity_end") or 0) - float(base.get("equity_end") or 0),
                2,
            )
            if L and base
            else None,
        }

    report = {
        "tag": TAG,
        "parity": (
            "F_sl10 live pack; compound; deny; min_age30; displace; last8m; "
            "hold18; SL cool1h; consecSL; melt peak no_cross; sl_book=50%+exit_slip"
        ),
        "note": "tighten daily_loss_frac (+ optional fullbook 0.75) vs melt17",
        "eq0": EQ0,
        "coarse": COARSE,
        "window": win_name,
        "last1y_range": rng1,
        "deny_n": len(deny),
        "by_label": by_label,
        "vs_melt17": vs,
        "jobs": rows,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== {TAG} ===",
        f"{win_name}: {rng1}",
        f"deny={len(deny)} eq0={EQ0} {note}",
        "",
        f"{'label':20} {'pnl':>12} {'eq':>12} {'dd%':>7} {'ent':>6} "
        f"{'melt':>5} {'fb':>4} {'dPnL':>12} {'dDD':>7}",
    ]
    for label, _ov in VARIANTS:
        L = (by_label[label].get("last1y") or {})
        d = vs.get(label) or {}
        d_pnl = d.get("last1y_pnl_delta")
        d_dd = d.get("last1y_dd_delta")
        lines.append(
            f"{label:20} {float(L.get('pnl') or 0):+12.1f} "
            f"{float(L.get('equity_end') or 0):12.1f} "
            f"{float(L.get('dd') or 0):7.2f} "
            f"{int(L.get('n_enter') or 0):6d} "
            f"{int(L.get('n_day_melt') or 0):5d} "
            f"{int(L.get('n_fullbook_trip') or 0):4d} "
            f"{(f'{float(d_pnl):+.1f}' if d_pnl is not None else '-'):>12} "
            f"{(f'{float(d_dd):+.2f}' if d_dd is not None else '-'):>7}"
        )
    lines.append("")
    lines.append("vs melt17:")
    for lab, d in vs.items():
        lines.append(
            f"  {lab}: pnl {d.get('last1y_pnl_delta')}  "
            f"dd {d.get('last1y_dd_delta')}  eq {d.get('last1y_eq_delta')}"
        )
    lines.append("")
    lines.append(f"json: {OUT}")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
