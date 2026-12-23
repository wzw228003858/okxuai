#!/usr/bin/env python3
"""R1 soft05kp vs 基线1m — A/C independent KEEP/KICK.

soft05 all-flat: A jun+61 / C jun−305 → never dual-book.
Hypothesis: soft thr + keep_profit (only flat underwater shorts).

Env:
  BT_BOOKS=A,C          (default both; independent verdict)
  BT_WINDOWS=jan24,feb24  (default = months with 1m baseline refs)
  BT_WORKERS=4
"""
from __future__ import annotations

import gc
import json
import os
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
EQ0 = 500.0
LEVER = 5.0
WORKERS = max(1, int(os.environ.get("BT_WORKERS") or 4))
BOOKS = [
    x.strip().upper()
    for x in str(os.environ.get("BT_BOOKS") or "A,C").split(",")
    if x.strip()
]
TAG = "F_probe_soft05kp_1m"
OUT = FLOW / f"{TAG}.json"
VERDICT = FLOW / f"{TAG}_verdict.json"
LOG = FLOW / f"{TAG}.log"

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
    "major_up_thr_no_entry": True,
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
    "major_up_thr_no_entry": True,
}

_MONTH = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def _log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    FLOW.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ).timestamp() * 1000)


def _win(lab: str) -> tuple[str, str, str]:
    mon, yy = lab[:3].lower(), int(lab[3:])
    y, m = 2000 + yy, _MONTH[mon]
    start = f"{y:04d}-{m:02d}-01"
    if m == 12:
        end = f"{y + 1:04d}-01-01"
    else:
        end = f"{y:04d}-{m + 1:02d}-01"
    return lab, start, end


def _load_1m_refs() -> dict[tuple[str, str], float]:
    """Load baseline 1m refs from sidecars. Key=(book, month)."""
    out: dict[tuple[str, str], float] = {}
    a = FLOW / "F_OLDPATH_1M_A_SEED.json"
    if a.exists():
        raw = json.loads(a.read_text(encoding="utf-8"))
        months = ((raw.get("a5g05_cs2_mfb10") or {}).get("1m") or {})
        for m, cell in months.items():
            if isinstance(cell, dict) and cell.get("eq") is not None:
                out[("A", m)] = float(cell["eq"])
    c = FLOW / "F_OLDPATH_1M_C_SEED.json"
    if c.exists():
        raw = json.loads(c.read_text(encoding="utf-8"))
        months = raw.get("t03_a7g15_1m") or {}
        for m, cell in months.items():
            if isinstance(cell, dict) and cell.get("eq") is not None:
                out[("C", m)] = float(cell["eq"])
    return out


def _default_windows(refs: dict[tuple[str, str], float]) -> list[str]:
    env = str(os.environ.get("BT_WINDOWS") or "").strip()
    if env:
        return [x.strip() for x in env.split(",") if x.strip()]
    # months where at least one requested book has 1m baseline
    labs = sorted({m for (b, m) in refs if b in BOOKS})
    return labs


def _jobs(refs: dict[tuple[str, str], float], labs: list[str]) -> list[tuple]:
    out: list[tuple] = []
    for lab in labs:
        for book, base in (("A", BASE_A), ("C", BASE_C)):
            if book not in BOOKS:
                continue
            if (book, lab) not in refs:
                _log(f"skip {book}/{lab}: no 1m baseline ref")
                continue
            ov = apply_spec_to_bt_kwargs(dict(base), get_spec("1m"))
            ov["major_flat_soft_thr_frac"] = 0.5
            ov["major_flat_soft_keep_profit"] = True
            out.append((f"{book}_1m_soft05kp", book, "1m", lab, ov, "soft05kp"))
    return out


_WORKER: dict = {}
_REFS: dict[tuple[str, str], float] = {}


def _init(keep_ms: int, last_ms: int) -> None:
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except Exception:
        pass
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.0)
    bt.TOP_N = 5
    bt.MIN_EQ = 100.0
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps_all = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=2)
    ib.drop_cache_daily = False
    _span_h = max(0, (int(last_ms) - int(keep_ms)) // max(1, int(bt.HOUR_MS)))
    if _span_h > 40 * 24:
        print(f"  [init] majors 1m warm skip span_h={_span_h}", flush=True)
    else:
        try:
            ib.warm_1m_range(
                ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"],
                int(keep_ms) - bt.DAY_MS,
                int(last_ms) + bt.HOUR_MS,
            )
        except Exception as e:
            print(f"  [init] warm warn: {e}", flush=True)
    # reload refs in worker (module-level may be empty after spawn)
    refs = _load_1m_refs()
    _WORKER.update(maps=maps, stamps_all=stamps_all, intrabar=ib, refs=refs)


def _run_one(job: tuple) -> dict:
    tag, book, kind, lab, ov, probe = job
    key = f"{tag}/{lab}"
    print(f"\n===== START {key} =====", flush=True)
    _lab, start, end = _win(lab)
    t0, t1 = _ms(start), _ms(end)
    maps = _WORKER["maps"]
    stamps_all = [t for t in _WORKER["stamps_all"] if t0 <= t < t1]
    if not stamps_all:
        return {"key": key, "error": "no stamps", "equity_end": 0.0}
    ib = _WORKER["intrabar"]
    soft = float(ov.get("day_flow_btc_thr") or 0.01)
    sl_v = 0.10
    daily = FLOW / f"{TAG}_{tag}_{lab}_daily.csv"
    use_majors_fine = bool(ov.get("_majors_fine") or ov.get("_majors_1m"))
    ov_clean = {
        k: v
        for k, v in (ov or {}).items()
        if k not in {"force_entry_short", "_majors_1m", "_majors_fine"}
    }
    majors_maps = (
        {"BTC-USDT-SWAP": {}, "ETH-USDT-SWAP": {}, "SOL-USDT-SWAP": {}}
        if use_majors_fine
        else None
    )
    bar_ms = int(ov_clean.get("majors_maps_bar_ms") or 60_000)
    kw = dict(
        maps=maps,
        stamps=stamps_all,
        deny=set(),
        cool=a6.PAST5_COOL_OFF,
        t0=int(stamps_all[0]),
        t1=int(stamps_all[-1]) + bt.HOUR_MS,
        tp=a6.NO_FIXED_TP_PCT,
        sl=sl_v,
        lever=float(LEVER),
        max_slots=8,
        max_hold_h=a6.MAX_HOLD_DISABLED_H,
        sl_cool_h=1.0,
        sl_cool_bj_day=True,
        entry_window_sec=0,
        entry_block_last_sec=480,
        intrabar=ib,
        eq0=EQ0,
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
        day_flow_btc_thr=float(soft),
        hedge_flip_free_slots=4,
        daily_reset_cool=True,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_cool_h=4.0,
        board_displace_filter=True,
        skip_dd_6h=0.10,
        stop_at_min_eq=True,
        eod_flat=True,
        exit_slip=float(a6.SLIP),
        sl_book_margin=float(sl_v) * float(LEVER),
        allow_mid_refill=True,
        flat_loss_bj_open=True,
        div_exit_thr=0.02,
        div_entry_thr=0.02,
        div_entry_max_lead=0.05,
        div_exit_min_btc=0.008,
        div_exit_min_hold_sec=1800.0,
        div_cool_h=1.0,
        div_exit_keep_profit=True,
        div_lookback_h=2.0,
        day_pnl_regime=True,
        day_regime_anchor="majors_align",
        day_regime_tight_block_entry=True,
        day_green_trail_arm=0.03,
        day_green_trail_gap=0.01,
        day_regime_red_thr=float(soft),
        day_regime_recover_thr=max(0.5 * soft, 0.002),
        majors_ref="both",
        majors_maps=majors_maps,
        majors_maps_bar_ms=bar_ms,
        daily_path=str(daily),
        daily_print_tag=key,
        keep_trades=False,
    )
    kw.update(ov_clean)
    try:
        r = a6.simulate_6slot(**kw)
        eq = float(r.get("equity_end") or 0.0)
        refs = _WORKER.get("refs") or {}
        ref = refs.get((book, lab))
        out = {
            "key": key,
            "book": book,
            "kind": kind,
            "label": lab,
            "probe": probe,
            "equity_end": round(eq, 1),
            "pnl": round(eq - EQ0, 1),
            "ref_eq": ref,
            "delta_vs_ref": round(eq - float(ref), 1) if ref is not None else None,
            "n_enter": int(r.get("n_enter") or 0),
            "n_enter_long": int(r.get("n_enter_long") or 0),
            "n_sl_short": int(r.get("n_sl_short") or 0),
            "n_sl_long": int(r.get("n_sl_long") or 0),
            "n_major_flat": int(r.get("n_major_flat") or 0),
            "n_major_flat_soft": int(r.get("n_major_flat_soft") or 0),
            "n_major_flat_soft_legs": int(r.get("n_major_flat_soft_legs") or 0),
        }
        print(
            f"OK {key} eq={eq:.1f} Δ={out['delta_vs_ref']} "
            f"soft={out['n_major_flat_soft']}/{out['n_major_flat_soft_legs']}",
            flush=True,
        )
        return out
    except Exception as e:
        traceback.print_exc()
        return {"key": key, "book": book, "label": lab, "error": str(e), "equity_end": 0.0, "probe": probe}


def _verdict(results: list[dict]) -> dict:
    """Per-book KEEP if sum(Δ)>0 and no hard destroy (any month Δ<-100)."""
    by_book: dict[str, list[dict]] = {"A": [], "C": []}
    for r in results:
        if r.get("error") or r.get("delta_vs_ref") is None:
            continue
        by_book.setdefault(str(r.get("book")), []).append(r)
    out: dict = {"probe": "soft05kp", "kind": "1m", "books": {}}
    for book, rows in by_book.items():
        if not rows:
            out["books"][book] = {"action": "SKIP", "reason": "no rows"}
            continue
        deltas = [float(r["delta_vs_ref"]) for r in rows]
        s = sum(deltas)
        worst = min(deltas)
        months = {r["label"]: r["delta_vs_ref"] for r in rows}
        if worst < -100:
            action = "KICK"
            reason = f"sumΔ={s:+.1f} worst={worst:+.1f} (hard hurt)"
        elif s > 5:
            action = "KEEP"
            reason = f"sumΔ={s:+.1f} worst={worst:+.1f}"
        elif s > -5:
            action = "NOISE"
            reason = f"sumΔ={s:+.1f} worst={worst:+.1f}"
        else:
            action = "KICK"
            reason = f"sumΔ={s:+.1f} worst={worst:+.1f}"
        out["books"][book] = {
            "action": action,
            "reason": reason,
            "sum_delta": round(s, 1),
            "worst_delta": round(worst, 1),
            "months": months,
            "n": len(rows),
        }
    return out


def main() -> int:
    os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
    os.environ.setdefault("BT_INTRA_NO_PERSIST", "1")
    refs = _load_1m_refs()
    labs = _default_windows(refs)
    jobs = _jobs(refs, labs)
    if not jobs:
        _log("no jobs (need 1m baseline refs for requested books/windows)")
        return 1
    wins = [_win(j[3]) for j in jobs]
    keep_ms = min(_ms(w[1]) for w in wins)
    last_ms = max(_ms(w[2]) for w in wins) - bt.HOUR_MS
    _log(
        f"START {TAG} jobs={len(jobs)} workers={WORKERS} books={BOOKS} "
        f"months={labs} refs={len(refs)}"
    )

    results: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=min(WORKERS, len(jobs)),
        initializer=_init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(_run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            r = fut.result()
            results.append(r)
            if r.get("error"):
                _log(f"ERR {r.get('key')} {r.get('error')}")
            else:
                _log(
                    f"OK {r.get('key')} eq={r.get('equity_end')} "
                    f"Δ={r.get('delta_vs_ref')} soft={r.get('n_major_flat_soft')}"
                )
            OUT.write_text(
                json.dumps(results, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    results.sort(key=lambda x: str(x.get("key") or ""))
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    vd = _verdict(results)
    VERDICT.write_text(json.dumps(vd, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _log(f"DONE wrote {OUT}")
    print("\n# soft05kp 1m per-book verdict", flush=True)
    for book, info in (vd.get("books") or {}).items():
        print(
            f"  {book}: {info.get('action')} — {info.get('reason')} months={info.get('months')}",
            flush=True,
        )
    print("\n# rows", flush=True)
    for r in results:
        if r.get("error"):
            print(f"  {r.get('key')} ERR {r.get('error')}", flush=True)
        else:
            print(
                f"  {r.get('key')} eq={r.get('equity_end')} ref={r.get('ref_eq')} "
                f"Δ={r.get('delta_vs_ref'):+}",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
