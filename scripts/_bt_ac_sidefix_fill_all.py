#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A/C baseline retest + livebug_short fill (post hedge-side sync fix).

All ledger MONTHS × 4 variants. Resume partial OUT.

  BT_WORKERS=4 python scripts/_bt_ac_sidefix_fill_all.py

Parity: compound eq*0.95/8 seed500; full USDT-SWAP; IntraBarResolver(offline=False).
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
from _rebuild_stars_ledger import MONTHS  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = float(os.environ.get("BT_EQ0") or 500)
LEVER = float(bt.LEVER)
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 100)
_cpu = os.cpu_count() or 8
WORKERS = int(os.environ.get("BT_WORKERS") or min(4, max(2, _cpu - 2)))
REC_PATH = ROOT / "runs" / "recommend_F_flip05_trail.json"
FLOW = ROOT / "runs" / "bt_flows"
ROUND = str(os.environ.get("BT_SIDEFIX_ROUND") or "sidefix_fill_all")
TAG = f"F_flip05_sl10_{ROUND}_s8_eq{int(EQ0)}_min{int(MIN_EQ)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
LOG = FLOW / f"{TAG}.log"
REFILL = os.environ.get("BT_REFILL", "").strip().lower() in {"1", "true", "yes"}

_MONTH_NUM = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _label_to_window(lab: str) -> tuple[str, str, str]:
    mon = lab[:3].lower()
    yy = int(lab[3:])
    year = 2000 + yy
    m = _MONTH_NUM[mon]
    start = f"{year:04d}-{m:02d}-01"
    if m == 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{m + 1:02d}-01"
    return lab, start, end


WINDOWS = [_label_to_window(m) for m in MONTHS]

BASE_A = {
    "short_sl_board_cool_bj_day": True,
    "consec_sl_cap": 2,
    "consec_sl_cool_h": 1.0,
    "consec_sl_flat": True,
    "major_flat_min_btc": 0.01,
    "trail_arm": 0.05,
    "trail_gap": 0.005,
    "day_flow_btc_thr": 0.01,
    "day_regime_red_thr": 0.01,
    "day_regime_recover_thr": 0.005,
    "day_regime_tight_block_entry": True,
    "flat_loss_bj_open": True,
    "majors_ref": "both",
    "day_green_trail_arm": 0.03,
    "day_green_trail_gap": 0.01,
}
BASE_C = {
    "day_flow_mode": "hedge_day_open",
    "day_flow_btc_thr": 0.003,
    "day_regime_red_thr": 0.003,
    "day_regime_recover_thr": 0.0015,
    "major_flat_only_if_flow_long": True,
    "majors_ref": "both",
    "day_regime_tight_block_entry": True,
    "trail_arm": 0.07,
    "trail_gap": 0.015,
    "short_sl_board_cool_bj_day": True,
    "flat_loss_bj_open": True,
    "major_flat_short_cool_h": 2.0,
    "day_green_trail_arm": 0.05,
    "day_green_trail_gap": 0.015,
}

BOOKS = [
    x.strip().upper()
    for x in str(os.environ.get("BT_BOOKS") or "A,C").split(",")
    if x.strip()
]
KINDS = [
    x.strip().lower()
    for x in str(os.environ.get("BT_KINDS") or "base,backup").split(",")
    if x.strip()
]

VARIANTS: list[tuple[str, dict, float]] = []
if "A" in BOOKS:
    if "base" in KINDS:
        VARIANTS.append(("a5g05_cs2_mfb10", dict(BASE_A), 0.01))
    if "backup" in KINDS:
        VARIANTS.append(
            ("a5g05_cs2_mfb10_livebug_short", {**BASE_A, "force_entry_short": True}, 0.01)
        )
if "C" in BOOKS:
    if "base" in KINDS:
        VARIANTS.append(("t03_a7g15", dict(BASE_C), 0.003))
    if "backup" in KINDS:
        VARIANTS.append(
            ("t03_a7g15_livebug_short", {**BASE_C, "force_entry_short": True}, 0.003)
        )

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


def _load_done() -> dict[str, dict]:
    """Merge prior sidefix results; OUT wins. Skip re-run of those keys."""
    done: dict[str, dict] = {}
    for path in (
        FLOW / "F_flip05_sl10_jan24_base_backup_sidefix_s8_eq500_min100.json",
        OUT,
    ):
        if not path.exists():
            continue
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(rows, list):
            continue
        for r in rows:
            if not isinstance(r, dict) or r.get("error"):
                continue
            if r.get("equity_end") is None:
                continue
            k = str(r.get("key") or "")
            if k:
                done[k] = r
    return done


def _backup_known_months() -> dict[str, set[str]]:
    """Months already on ledger for livebug backup — fill only missing unless REFILL."""
    known: dict[str, set[str]] = {
        "a5g05_cs2_mfb10_livebug_short": set(),
        "t03_a7g15_livebug_short": set(),
    }
    # Prior one-offs
    known["a5g05_cs2_mfb10_livebug_short"].update({"may24", "jan25"})
    known["t03_a7g15_livebug_short"].update({"jan25"})
    for path, star, nest in (
        (FLOW / "F_BACKUP_LIVEBUG_A_SEED.json", "a5g05_cs2_mfb10_livebug_short", True),
        (FLOW / "F_BACKUP_LIVEBUG_C_SEED.json", "t03_a7g15_livebug_short", False),
        (FLOW / "F_STARS_LEDGER.json", "a5g05_cs2_mfb10_livebug_short", "backup"),
        (FLOW / "F_C_STARS_LEDGER.json", "t03_a7g15_livebug_short", "backup"),
    ):
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        months: dict = {}
        if nest is True:
            months = ((raw.get(star) or {}).get("") or {})
        elif nest is False:
            months = raw.get(star) or {}
        elif nest == "backup":
            months = ((raw.get("backup_data") or {}).get(star) or {})
            if isinstance(months, dict) and "" in months and isinstance(months.get(""), dict):
                months = months[""]
        for m, cell in (months or {}).items():
            if isinstance(cell, dict) and cell.get("eq") is not None:
                known.setdefault(star, set()).add(str(m))
    return known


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
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "error": "too_few",
            "equity_end": 0.0,
        }
    gc.collect()
    sl_v = 0.10
    daily_path = FLOW / f"{TAG}_{vtag}_{label}_daily.csv"
    print(f"\n===== START {key} =====", flush=True)
    soft_f = float(soft)
    force_short = bool(overlay.get("force_entry_short"))
    ov = {k: v for k, v in (overlay or {}).items() if k != "force_entry_short"}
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
        force_entry_short=force_short,
        daily_path=daily_path,
        daily_print_tag=f"{vtag}/{label}",
        keep_trades=False,
    )
    kw.update(ov or {})
    try:
        r = a6.simulate_6slot(**kw)
        try:
            ib.drop_cache()
        except Exception:
            pass
        gc.collect()
        eq = float(r.get("equity_end") or 0.0)
        out = {
            "key": key,
            "variant": vtag,
            "label": label,
            "force_entry_short": force_short,
            "equity_end": round(eq, 4),
            "pnl": round(eq - EQ0, 4),
            "n_enter": int(r.get("n_enter") or 0),
            "n_enter_long": int(r.get("n_enter_long") or 0),
            "n_sl": int(r.get("n_sl") or 0),
            "n_trail": int(r.get("n_trail") or 0),
            "n_skip_regime_tight": int(r.get("n_skip_regime_tight") or 0),
            "max_dd": float(r.get("max_dd") or r.get("dd") or 0.0) or None,
            "daily_path": str(daily_path),
            "engine_note": "post_hedge_side_sync_fix",
        }
        _log(
            f"OK {key} eq={eq:.1f} pnl={eq - EQ0:+.1f} "
            f"enter={out['n_enter']} long={out['n_enter_long']} "
            f"skip_tight={out['n_skip_regime_tight']}"
        )
        print(f"===== END {key} eq={eq:.1f} =====\n", flush=True)
        return out
    except Exception as e:
        _log(f"FAIL {key}: {e}\n{traceback.format_exc()}")
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "force_entry_short": force_short,
            "error": str(e),
            "equity_end": 0.0,
        }


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    if not LOG.exists():
        LOG.write_text("", encoding="utf-8")
    # Freeze pre-sidefix baseline eqs once (for ledger old/new slash)
    try:
        from _ingest_sidefix_fill import write_legacy_snapshot

        write_legacy_snapshot()
    except Exception as e:
        _log(f"WARN legacy snapshot: {e}")
    stack = _load_stack()
    done = _load_done()
    backup_known = {} if REFILL else _backup_known_months()
    jobs = []
    for vtag, overlay, soft in VARIANTS:
        for lab, s, e in WINDOWS:
            key = f"{vtag}/{lab}"
            if key in done and not REFILL:
                continue
            if (
                not REFILL
                and vtag.endswith("_livebug_short")
                and lab in backup_known.get(vtag, set())
                and key not in done
            ):
                # already on ledger; fill skips unless REFILL (jan24 sidefix still in done)
                continue
            jobs.append((vtag, overlay, soft, lab, s, e))
    keep = min(_ms(w[1]) for w in WINDOWS)
    last = max(_ms(w[2]) for w in WINDOWS) - bt.HOUR_MS
    _log(
        f"START {TAG} jobs={len(jobs)} done={len(done)} workers={WORKERS} "
        f"variants={[v[0] for v in VARIANTS]} months={len(WINDOWS)}"
    )
    _log(
        "parity: compound eq*0.95/8 seed500; full USDT-SWAP 1H; "
        "IntraBarResolver(offline=False); post hedge-side sync fix; "
        "baseline ledger will show old/new"
    )
    results: list[dict] = list(done.values())
    if not jobs:
        _log("nothing to run")
    else:
        with ProcessPoolExecutor(
            max_workers=WORKERS,
            initializer=_init,
            initargs=(keep, last, stack),
        ) as ex:
            futs = {ex.submit(_job, j): j[0] for j in jobs}
            for fut in as_completed(futs):
                try:
                    results.append(fut.result())
                except Exception as e:
                    v = futs[fut]
                    _log(f"WORKER FAIL {v}: {e}")
                    results.append(
                        {"key": f"{v}/?", "variant": v, "error": str(e), "equity_end": 0.0}
                    )
                # dedupe by key keep last
                by: dict[str, dict] = {}
                for r in results:
                    k = str(r.get("key") or "")
                    if k:
                        by[k] = r
                results = list(by.values())
                OUT.write_text(
                    json.dumps(
                        sorted(results, key=lambda x: str(x.get("key") or "")),
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )

    results = sorted(results, key=lambda x: str(x.get("key") or ""))
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    ok_n = sum(1 for r in results if r.get("equity_end") is not None and not r.get("error"))
    lines = [
        f"# {TAG}",
        f"# ok={ok_n}/{len(results)} workers={WORKERS} post_hedge_side_sync_fix",
        "",
    ]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _log(f"DONE out={OUT} ok={ok_n}/{len(results)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
