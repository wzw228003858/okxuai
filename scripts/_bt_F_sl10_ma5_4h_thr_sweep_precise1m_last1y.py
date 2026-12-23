#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""precise1m last1y: live baseline + 4H MA5 slope thr sweep (sticky side).

day_flow=ma5_slope_side on recommend_F_sl10 pack; thr = day_flow_btc_thr
  slope > +thr → long (then flat keeps long)
  slope < -thr → short / 平多转空 (then flat keeps short)
  |slope|≤thr → hold last side (default short)

Rank = 劣币选良币（停日→eq→dd）；survivor = finish year & eq>=BT_MIN_EQ.
"""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_MIN_EQ", "200")
os.environ.setdefault("BT_INTRA_MAX_MEM", "2500")
os.environ.setdefault("BT_INTRA_MAX_FILES", "64")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

EQ0 = float(os.environ.get("BT_EQ0") or 500)
MIN_EQ_SURV = float(os.environ.get("BT_MIN_EQ") or 200)
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = f"F_sl10_ma5_4h_thr_sticky_noot_precise1m_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

_LIVE = {
    "day_flow_mode": "off",
    "day_flow_btc_thr": 0.0,
    "allow_mid_refill": True,
    "require_top_n_all_abs": False,
    "short_still_worsening": False,
    "tp_pullback_ladder": None,
    "profit_lock_frac": 0.0,
    "max_slots": 8,
    "daily_loss_frac": 0.17,
    "min_vol": 20e6,
    "min_abs_ret": 0.05,
    # 持仓不过夜：BJ 日切开盘平全部
    "flat_all_bj_open": True,
}

# Relative 4H MA5 slope deadband (ma_now/ma_prev - 1)
_THRS = [0.0, 0.0005, 0.001, 0.002, 0.005, 0.01, 0.015, 0.02]


def _c(**kw):
    d = dict(_LIVE)
    d.update(kw)
    return d


def _thr_lab(thr: float) -> str:
    if thr <= 0:
        return "ma5_thr0"
    pct = thr * 100.0
    if abs(pct - round(pct)) < 1e-12:
        return f"ma5_thr{int(round(pct))}pct"
    s = f"{pct:.4f}".rstrip("0").rstrip(".")
    return f"ma5_thr{s}pct".replace(".", "p")


VARIANTS: list[tuple[str, dict]] = [("base_live", _c())]
for thr in _THRS:
    VARIANTS.append(
        (
            _thr_lab(thr),
            _c(day_flow_mode="ma5_slope_side", day_flow_btc_thr=float(thr)),
        )
    )

_WORKER: dict = {}


def _load_deny() -> set[str]:
    out: set[str] = set()
    if not DENY_PATH.exists():
        return out
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    for x in raw.get("instruments") or []:
        s = str(x).strip()
        if s:
            out.add(s)
    for b in raw.get("bases") or []:
        b = str(b).strip().upper()
        if b and "-" not in b:
            out.add(f"{b}-USDT-SWAP")
    return out


def _init(keep_ms: int, last_ms: int, deny_list: list[str]) -> None:
    bt.GATES["min_disp"] = 0.08
    bt.GATES["min_vol"] = 20e6
    bt.GATES["min_abs_ret"] = 0.05
    bt.GATES["max_abs_ret"] = 0.30
    bt.TOP_N = 5
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER.update(maps=maps, stamps=stamps, intrabar=ib, deny=set(deny_list))


def _run_one(label: str, ov: dict) -> dict:
    maps, stamps, ib, deny = (
        _WORKER["maps"],
        _WORKER["stamps"],
        _WORKER["intrabar"],
        _WORKER["deny"],
    )
    gc.collect()
    bt.GATES["min_vol"] = float(ov.get("min_vol", 20e6))
    bt.GATES["min_abs_ret"] = float(ov.get("min_abs_ret", 0.05))
    bt.TOP_N = 5
    ladder = ov.get("tp_pullback_ladder")
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": float(ov.get("tp", 0.03)),
        "sl": float(ov.get("sl", 0.10)),
        "lever": float(ov.get("lever", bt.LEVER)),
        "max_slots": int(ov.get("max_slots", 8)),
        "max_hold_h": int(ov.get("max_hold_h", 18)),
        "sl_cool_h": 1.0,
        "tp_reentry": "immediate",
        "tp_pullback_ladder": list(ladder) if ladder else None,
        "entry_window_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": ib,
        "eq0": EQ0,
        "consec_sl_cap": 3,
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": float(ov.get("daily_loss_frac", 0.17)),
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "board_displace_filter": True,
        "require_top_n_all_abs": bool(ov.get("require_top_n_all_abs", False)),
        "min_list_age_days": 30.0,
        "stop_at_min_eq": True,
        "stop_at_max_dd": 0.0,
        "eod_flat": True,
        "exit_slip": float(a6.SLIP),
        "sl_book_margin": float(a6.SL_BOOK_MARGIN),
        "day_flow_mode": str(ov.get("day_flow_mode", "off")),
        "day_flow_btc_thr": float(ov.get("day_flow_btc_thr", 0) or 0),
        "allow_mid_refill": bool(ov.get("allow_mid_refill", True)),
        "short_still_worsening": bool(ov.get("short_still_worsening", False)),
        "profit_lock_frac": float(ov.get("profit_lock_frac", 0) or 0),
        "flat_all_bj_open": bool(ov.get("flat_all_bj_open", False)),
        "daily_path": FLOW / f"{TAG}_{label}_daily.csv",
    }
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    return {
        "label": label,
        "ov": ov,
        "equity_end": float(r.get("equity_end") or 0),
        "ret_pct": float(r.get("ret_pct") or 0),
        "dd": float(r.get("dd") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "n_tp": int(r.get("n_tp") or 0),
        "n_sl": int(r.get("n_sl") or 0),
        "n_skip_day_flow": int(r.get("n_skip_day_flow") or 0),
        "n_enter_day_flow_long": int(r.get("n_enter_day_flow_long") or 0),
        "n_ma5_flip_flat_legs": int(r.get("n_ma5_flip_flat_legs") or 0),
        "day_flow_mode": str(r.get("day_flow_mode") or ov.get("day_flow_mode")),
        "day_flow_btc_thr": float(r.get("day_flow_btc_thr") or ov.get("day_flow_btc_thr") or 0),
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "blew": bool(r.get("blew")),
    }


def _job(item):
    lab, ov = item
    try:
        return _run_one(lab, ov)
    except Exception as e:
        return {
            "label": lab,
            "ov": ov,
            "error": str(e),
            "equity_end": 0.0,
            "dd": 99.0,
            "blew": True,
            "stopped_min_eq": True,
        }


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    deny = _load_deny()
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps0)
    last = int(stamps_all[-1])
    t0 = int(last - 365 * bt.DAY_MS)
    del maps0, stamps_all
    gc.collect()

    n = len(VARIANTS)
    workers = min(int(os.environ.get("BT_WORKERS") or 2), n)
    print(
        f"MA5-4H thr sweep precise1m | jobs={n} workers={workers} eq0={EQ0} "
        f"thrs={_THRS}",
        flush=True,
    )
    print(
        "parity: live F_sl10 base ± ma5_slope_side thr | compound | cascade=1m | "
        "approx=[1H open24 ≠ live ticker Top250]",
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers, initializer=_init, initargs=(t0, last, list(deny))
    ) as ex:
        futs = {ex.submit(_job, it): it[0] for it in VARIANTS}
        done = 0
        for fut in as_completed(futs):
            done += 1
            lab = futs[fut]
            row = fut.result()
            rows.append(row)
            print(
                f"[{done}/{n}] {lab}: eq={row.get('equity_end')} dd={row.get('dd')} "
                f"ent={row.get('n_enter')} long={row.get('n_enter_day_flow_long')} "
                f"flip={row.get('n_ma5_flip_flat_legs')} skip_flow={row.get('n_skip_day_flow')} "
                f"stop={row.get('stopped_min_eq_day')} err={row.get('error')}",
                flush=True,
            )

    def alive(r: dict) -> bool:
        return (
            not r.get("stopped_min_eq")
            and not r.get("blew")
            and float(r.get("equity_end") or 0) >= MIN_EQ_SURV
        )

    def _stop_rank(r: dict) -> str:
        """Later stop / finished year sorts higher when reverse=True."""
        if (
            not r.get("stopped_min_eq")
            and not r.get("blew")
            and not r.get("error")
            and float(r.get("equity_end") or 0) > 0
        ):
            return "9999-12-31"
        return str(r.get("stopped_min_eq_day") or "0000-01-01")

    def _least_bad_key(r: dict) -> tuple:
        # 劣币选良币：先比撑得更久，再比终值更高，再比回撤更低
        return (
            _stop_rank(r),
            float(r.get("equity_end") or 0),
            -float(r.get("dd") or 99.0),
            int(r.get("n_enter") or 0),
        )

    rows.sort(key=_least_bad_key, reverse=True)
    surv = [r for r in rows if alive(r)]
    ma5_rows = [r for r in rows if str(r.get("label") or "").startswith("ma5_")]
    least_bad = ma5_rows[0] if ma5_rows else (rows[0] if rows else {})
    best_surv = surv[0] if surv else None
    lines = [
        f"=== {TAG} ===",
        "thr = sticky 4H MA5 + 持仓不过夜(BJ日切平仓); base_live = off+noot",
        "rank = 劣币选良币（不要求年终存活）：停日更晚 → eq更高 → dd更低",
        f"survivors={len(surv)}",
        (
            f"LEAST_BAD_among_ma5 {least_bad.get('label')}: "
            f"thr={least_bad.get('day_flow_btc_thr')} eq={least_bad.get('equity_end')} "
            f"ent={least_bad.get('n_enter')} dd={least_bad.get('dd')} "
            f"stop={least_bad.get('stopped_min_eq_day')} "
            f"long={least_bad.get('n_enter_day_flow_long')} flip={least_bad.get('n_ma5_flip_flat_legs')}"
        ),
    ]
    if best_surv:
        lines.append(
            f"YEAR_SURVIVOR {best_surv.get('label')}: eq={best_surv.get('equity_end')} "
            f"thr={best_surv.get('day_flow_btc_thr')} ent={best_surv.get('n_enter')} "
            f"dd={best_surv.get('dd')}"
        )
    else:
        lines.append("YEAR_SURVIVOR none — 只报 LEAST_BAD")
    for r in rows:
        lines.append(
            f"{r.get('label')}: thr={r.get('day_flow_btc_thr')} eq={r.get('equity_end')} "
            f"ent={r.get('n_enter')} long={r.get('n_enter_day_flow_long')} "
            f"flip={r.get('n_ma5_flip_flat_legs')} dd={r.get('dd')} sl={r.get('n_sl')} "
            f"skip_flow={r.get('n_skip_day_flow')} stop={r.get('stopped_min_eq_day')} "
            f"err={r.get('error')}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT.write_text(
        json.dumps(
            {
                "tag": TAG,
                "thrs": _THRS,
                "rank": "least_bad_stop_then_eq_then_dd",
                "least_bad": least_bad,
                "year_survivor": best_surv,
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
