#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补跑缺 Dec25 的明星变体；月末 eq<400 → OUT。

缺测：dx12/rcf/both/dxon × fc3/fc4（8 jobs）。
已有 Dec<400 的变体在 ledger 里直接踢，不重跑。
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
EQ0 = float(os.environ.get("BT_EQ0") or 500)
LEVER = float(bt.LEVER)
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 100)
CUT = float(os.environ.get("BT_DEC_CUT") or 400)
_cpu = os.cpu_count() or 8
WORKERS = int(os.environ.get("BT_WORKERS") or min(8, max(2, _cpu - 2)))
REC_PATH = ROOT / "runs" / "recommend_F_flip05_trail.json"
FLOW = ROOT / "runs" / "bt_flows"
DAILY_RESET_COOL = str(os.environ.get("BT_DAILY_RESET_COOL") or "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
TAG = f"F_flip05_sl10_stars_dec_miss_s8_eq{int(EQ0)}_min{int(MIN_EQ)}"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
LOG = FLOW / f"{TAG}.log"

WINDOWS = [("dec25", "2025-12-01", "2026-01-01")]

# only missing Dec cells
STAR_BASE: dict[str, dict] = {
    "rcfe_dx12": {"div_exit_thr": 0.012, "div_entry_thr": 0.012},
    "rcf": {"skip_major_mode": "btc"},
    "rcfe_both": {"skip_major_mode": "both"},
    "rcfe_dxon": {"div_keep_when_loose": True},
}
COOLS = {"fc3": 3.0, "fc4": 4.0}

VARIANTS_ALL: list[tuple[str, dict]] = []
for star, base in STAR_BASE.items():
    for cool, h in COOLS.items():
        ov = dict(base)
        ov["major_flat_short_cool_h"] = float(h)
        VARIANTS_ALL.append((f"{star}_{cool}", ov))

_ONLY_V = {
    x.strip() for x in str(os.environ.get("BT_VARIANTS") or "").split(",") if x.strip()
}
VARIANTS = [v for v in VARIANTS_ALL if (not _ONLY_V or v[0] in _ONLY_V)]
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
    vtag, overlay, label, start_day, end_day = item
    soft = 0.01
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
            "status": "OUT",
        }
    gc.collect()
    sl_v = 0.10
    daily_path = FLOW / f"{TAG}_{vtag}_{label}_daily.csv"
    print(f"\n===== START {key} =====", flush=True)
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
        major_reclaim_day_open=True,
        major_up_flip_long=True,
        board_rank_h=6,
        day_flow_mode="hedge_day_open",
        day_flow_btc_thr=float(soft),
        hedge_flip_free_slots=4,
        daily_reset_cool=bool(DAILY_RESET_COOL),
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
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=max(0.5 * soft, 0.002),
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
        status = "PASS" if eq >= CUT - 1e-9 else "OUT"
        out = {
            "key": key,
            "variant": vtag,
            "label": label,
            "equity_end": eq,
            "pnl": eq - EQ0,
            "status": status,
            "cut": CUT,
            "n_enter": int(r.get("n_enter") or 0),
            "n_enter_long": int(r.get("n_enter_long") or 0),
            "daily_path": str(daily_path),
            "overlay": dict(overlay or {}),
        }
        _log(f"{status} {key} eq={eq:.1f} pnl={eq - EQ0:+.1f} (cut={CUT:g})")
        print(f"===== END {key} eq={eq:.1f} {status} =====\n", flush=True)
        return out
    except Exception as e:
        _log(f"FAIL {key}: {e}\n{traceback.format_exc()}")
        return {
            "key": key,
            "variant": vtag,
            "label": label,
            "error": str(e),
            "equity_end": 0.0,
            "status": "OUT",
        }


def main() -> None:
    FLOW.mkdir(parents=True, exist_ok=True)
    if LOG.exists():
        LOG.write_text("", encoding="utf-8")
    stack = _load_stack()
    jobs = [
        (vtag, overlay, lab, s, e)
        for vtag, overlay in VARIANTS
        for lab, s, e in WINDOWS
    ]
    keep = _ms(WINDOWS[0][1])
    last = _ms(WINDOWS[0][2]) - bt.HOUR_MS
    _log(
        f"START {TAG} jobs={len(jobs)} workers={WORKERS} cut={CUT:g} "
        f"variants={[v[0] for v in VARIANTS]}"
    )
    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=WORKERS, initializer=_init, initargs=(keep, last, stack)
    ) as ex:
        futs = {ex.submit(_job, j): j for j in jobs}
        for fut in as_completed(futs):
            results.append(fut.result())
    results.sort(key=lambda r: -float(r.get("equity_end") or 0))
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    # merge known Dec kicks + new results → update KICKED_VARIANTS file
    known_out = {
        "rcfe": 354.0,
        "rcf": 349.1,
        "rcf_fc2": 384.7,
        "rcfe_both": 343.8,
        "rcfe_both_fc2": 370.1,
        "rcfe_dxon": 232.4,
        "rcfe_dxon_fc2": 244.5,
    }
    known_pass = {
        "rcfe_fc2": 403.9,
        "rcfe_fc3": 438.3,
        "rcfe_fc4": 504.9,
        "rcfe_dx12": 426.3,
        "rcfe_dx12_fc2": 500.3,
    }
    for r in results:
        v = str(r.get("variant"))
        eq = float(r.get("equity_end") or 0)
        if eq >= CUT - 1e-9:
            known_pass[v] = eq
            known_out.pop(v, None)
        else:
            known_out[v] = eq
            known_pass.pop(v, None)

    gate = {
        "cut": CUT,
        "pass": known_pass,
        "out": known_out,
        "new_results": results,
    }
    gate_path = FLOW / f"{TAG}_gate.json"
    gate_path.write_text(json.dumps(gate, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        TAG,
        f"Dec25 miss fill; cut eq<{CUT:g} → OUT",
        "",
        "NEW:",
    ]
    for r in results:
        lines.append(
            f"  {r.get('status'):4} {r.get('variant'):<20} "
            f"{float(r.get('equity_end') or 0):8.1f}"
        )
    lines.append("")
    lines.append(f"PASS ({len(known_pass)}): " + ", ".join(sorted(known_pass)))
    lines.append(f"OUT  ({len(known_out)}): " + ", ".join(sorted(known_out)))
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _log(f"DONE {OUT}")
    print("\n".join(lines), flush=True)

    # write kicked variants for ledger
    kick_path = FLOW / "F_STARS_KICKED_VARIANTS.json"
    kick_path.write_text(
        json.dumps(
            {
                "dec_cut": CUT,
                "kicked_variants": sorted(known_out.keys()),
                "kicked_eq": known_out,
                "pass_variants": sorted(known_pass.keys()),
                "pass_eq": known_pass,
                "source": _rel(gate_path) if False else str(gate_path.name),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    try:
        import _rebuild_stars_ledger as led  # noqa: E402

        led.main()
        _log("ledger rebuilt OK")
    except Exception as e:
        _log(f"ledger rebuild FAIL: {e}\n{traceback.format_exc()}")


def _rel(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(ROOT)).replace("\\", "/")
    except Exception:
        return str(p).replace("\\", "/")


if __name__ == "__main__":
    main()
