#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""precise1m last1y: fix class = BTC日内已涨仍开空.

Baseline = recommend_F_sl10 + 持仓不过夜(BJ日切平仓).
Variants block/flat shorts when BTC (day_open→now) > thr.
Also short_if_down (prior day) as alternate solvable class.

Survivor: finish year & eq>=BT_MIN_EQ. Rank least-bad by stop→eq→dd.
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
TAG = f"F_sl10_fix_reclaim_flip_long_precise1m_eq{int(EQ0)}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

_BASE = {
    "day_flow_mode": "off",
    "allow_mid_refill": True,
    "require_top_n_all_abs": False,
    "short_still_worsening": False,
    "tp_pullback_ladder": None,
    "profit_lock_frac": 0.0,
    "max_slots": 8,
    "daily_loss_frac": 0.17,
    "min_vol": 20e6,
    "min_abs_ret": 0.05,
    "flat_all_bj_open": True,
    "skip_major_up": 0.0,
    "skip_major_mode": "btc",
    "major_up_ref": "day_open",
    "flat_short_on_major_up": False,
    "major_up_sticky_day": False,
    "major_reclaim_day_open": False,
    "major_up_flip_long": False,
    "long_from_losers": False,
}


def _c(**kw):
    d = dict(_BASE)
    d.update(kw)
    return d


VARIANTS: list[tuple[str, dict]] = [
    ("base_noot", _c()),
    # 收回日开 → 平空+停开+当日粘（空仓坐等）
    (
        "reclaim_flat_sticky",
        _c(
            major_reclaim_day_open=True,
            flat_short_on_major_up=True,
            major_up_sticky_day=True,
        ),
    ),
    # 收回日开 → 平空再开多 · 涨幅榜
    (
        "reclaim_flip_long_gainers",
        _c(
            major_reclaim_day_open=True,
            flat_short_on_major_up=True,
            major_up_sticky_day=True,
            major_up_flip_long=True,
            long_from_losers=False,
        ),
    ),
    # 收回日开 → 平空再开多 · 跌幅榜
    (
        "reclaim_flip_long_losers",
        _c(
            major_reclaim_day_open=True,
            flat_short_on_major_up=True,
            major_up_sticky_day=True,
            major_up_flip_long=True,
            long_from_losers=True,
        ),
    ),
]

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
        "skip_major_up": float(ov.get("skip_major_up", 0) or 0),
        "skip_major_mode": str(ov.get("skip_major_mode", "btc")),
        "major_up_ref": str(ov.get("major_up_ref", "day_open")),
        "flat_short_on_major_up": bool(ov.get("flat_short_on_major_up", False)),
        "major_up_sticky_day": bool(ov.get("major_up_sticky_day", False)),
        "major_reclaim_day_open": bool(ov.get("major_reclaim_day_open", False)),
        "major_up_flip_long": bool(ov.get("major_up_flip_long", False)),
        "long_from_losers": bool(ov.get("long_from_losers", False)),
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
        "n_skip_major": int(r.get("n_skip_major") or 0),
        "n_major_flat_legs": int(r.get("n_major_flat_legs") or 0),
        "n_enter_major_long": int(r.get("n_enter_major_long") or 0),
        "n_skip_day_flow": int(r.get("n_skip_day_flow") or 0),
        "n_bj_open_flat_legs": int(r.get("n_bj_open_flat_legs") or 0),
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
    workers = min(int(os.environ.get("BT_WORKERS") or 4), n)
    print(
        f"FIX reclaim-flip-long precise1m | jobs={n} workers={workers} eq0={EQ0}",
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
                f"ent={row.get('n_enter')} sl={row.get('n_sl')} "
                f"skip_maj={row.get('n_skip_major')} flat_maj={row.get('n_major_flat_legs')} "
                f"maj_long={row.get('n_enter_major_long')} "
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
        if (
            not r.get("stopped_min_eq")
            and not r.get("blew")
            and not r.get("error")
            and float(r.get("equity_end") or 0) > 0
        ):
            return "9999-12-31"
        return str(r.get("stopped_min_eq_day") or "0000-01-01")

    def _key(r: dict) -> tuple:
        return (
            _stop_rank(r),
            float(r.get("equity_end") or 0),
            -float(r.get("dd") or 99.0),
        )

    rows.sort(key=_key, reverse=True)
    surv = [r for r in rows if alive(r)]
    base = next((r for r in rows if r.get("label") == "base_noot"), {})
    best = rows[0] if rows else {}
    lines = [
        f"=== {TAG} ===",
        "class=BTC reclaim BJ day open → flat shorts; flip long gainers vs losers",
        f"survivors={len(surv)}",
        (
            f"BEST {best.get('label')}: eq={best.get('equity_end')} "
            f"ent={best.get('n_enter')} dd={best.get('dd')} stop={best.get('stopped_min_eq_day')}"
        ),
        (
            f"BASE {base.get('label')}: eq={base.get('equity_end')} "
            f"ent={base.get('n_enter')} dd={base.get('dd')} stop={base.get('stopped_min_eq_day')}"
        ),
    ]
    for r in rows:
        deq = float(r.get("equity_end") or 0) - float(base.get("equity_end") or 0)
        lines.append(
            f"{r.get('label')}: eq={r.get('equity_end')} d_eq={deq:+.1f} "
            f"ent={r.get('n_enter')} sl={r.get('n_sl')} dd={r.get('dd')} "
            f"skip_maj={r.get('n_skip_major')} flat_maj={r.get('n_major_flat_legs')} "
            f"maj_long={r.get('n_enter_major_long')} "
            f"skip_flow={r.get('n_skip_day_flow')} stop={r.get('stopped_min_eq_day')} "
            f"err={r.get('error')}"
        )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT.write_text(
        json.dumps({"tag": TAG, "rows": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
