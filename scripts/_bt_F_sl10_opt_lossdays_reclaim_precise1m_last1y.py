#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Iterative loss-day opt: reclaim thr sweep (no flip-long).

Champion path: base_noot = F_sl10 + 持仓不过夜.
Fix class: BTC vs BJ day open > thr → flat shorts + sticky block (no long flip).

BT_UNTIL_DAY=YYYY-MM-DD  → 只跑到该 BJ 日结束（研究某天时用，不必跑满年）
未设则跑 last1y 全窗。

Watch / skip lists used for day-matrix when those days are inside the window.
"""
from __future__ import annotations

import gc
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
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
UNTIL_DAY = str(os.environ.get("BT_UNTIL_DAY") or "").strip()  # YYYY-MM-DD or empty
FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
_TAG_BASE = f"F_sl10_opt_reclaim_thr_precise1m_eq{int(EQ0)}"
TAG = f"{_TAG_BASE}_until{UNTIL_DAY.replace('-', '')}" if UNTIL_DAY else f"{_TAG_BASE}_last1y"
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"
STATE = FLOW / "_opt_loss_days_state.json"

WATCH_LOSS = [
    "2025-09-18",
    "2025-09-24",
    "2025-09-28",
    "2025-10-01",
    "2025-10-03",
]
WATCH_GREEN = [
    "2025-09-14",
    "2025-09-15",
    "2025-09-19",
    "2025-09-22",
]
SKIP_FOR_NOW = {
    "2025-09-16": "sl=0 dense reopen / not BTC-up class",
    "2025-09-20": "alt path; BTC flat-ish",
    "2025-09-23": "alt path",
    "2025-09-26": "whipsaw multi-SL",
    "2025-09-27": "overnight-ish alt; need other fix",
}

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
}


def _c(**kw):
    d = dict(_BASE)
    d.update(kw)
    return d


def _reclaim(thr: float) -> dict:
    return _c(
        major_reclaim_day_open=True,
        flat_short_on_major_up=True,
        major_up_sticky_day=True,
        skip_major_up=float(thr),
    )


VARIANTS: list[tuple[str, dict]] = [
    ("base_noot", _c()),
    ("reclaim_gt0", _reclaim(0.0)),
    ("reclaim_0p5pct", _reclaim(0.005)),
    ("reclaim_1p0pct", _reclaim(0.01)),
    ("reclaim_1p5pct", _reclaim(0.015)),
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
    daily_path = FLOW / f"{TAG}_{label}_daily.csv"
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
        "daily_path": daily_path,
    }
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    day_pnl: dict[str, float] = {}
    if daily_path.exists():
        import csv

        for row in csv.DictReader(daily_path.open(encoding="utf-8-sig")):
            day_pnl[str(row.get("日期") or "")] = float(row.get("当日盈亏") or 0)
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
        "stopped_min_eq": bool(r.get("stopped_min_eq")),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "blew": bool(r.get("blew")),
        "day_pnl": day_pnl,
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
            "day_pnl": {},
        }


def _day_matrix(rows: list[dict], base: dict) -> list[str]:
    # only days that appear in any variant (window-aware)
    have: set[str] = set()
    for r in rows:
        have.update((r.get("day_pnl") or {}).keys())
    gre = [d for d in WATCH_GREEN if d in have]
    los = [d for d in WATCH_LOSS if d in have]
    lines = ["", "=== day matrix (pnl) vs base ==="]
    labs = [r.get("label") for r in rows]
    hdr = f"{'day':12}" + "".join(f"{str(l)[:14]:>15}" for l in labs)
    lines.append(hdr)
    seq = gre + (["---"] if gre and los else []) + los
    if not seq:
        seq = sorted(have)
    for d in seq:
        if d == "---":
            lines.append("-" * len(hdr))
            continue
        line = f"{d:12}"
        for r in rows:
            dp = (r.get("day_pnl") or {}).get(d)
            line += f"{('—' if dp is None else f'{dp:+.0f}'):>15}"
        lines.append(line)
    lines.append("")
    lines.append("=== regress check (green day Δ vs base < -15 → FAIL) ===")
    bp = base.get("day_pnl") or {}
    for r in rows:
        if r.get("label") == "base_noot":
            continue
        fails = []
        for d in gre:
            a = (r.get("day_pnl") or {}).get(d)
            b = bp.get(d)
            if a is None or b is None:
                continue
            if a - b < -15:
                fails.append(f"{d}:{a - b:+.0f}")
        ok_loss = []
        for d in los:
            a = (r.get("day_pnl") or {}).get(d)
            b = bp.get(d)
            if a is None or b is None:
                continue
            if a - b > 15:
                ok_loss.append(f"{d}:{a - b:+.0f}")
        lines.append(
            f"{r.get('label')}: regress_fail={fails or 'none'} "
            f"loss_helped={ok_loss or 'none'}"
        )
    return lines


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    deny = _load_deny()
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps0)
    last = int(stamps_all[-1])
    t0 = int(last - 365 * bt.DAY_MS)
    if UNTIL_DAY:
        dt_u = datetime.strptime(UNTIL_DAY, "%Y-%m-%d").replace(tzinfo=bt.BJ)
        # inclusive: last hour stamp of that BJ day
        t_end = int(dt_u.timestamp() * 1000) + bt.DAY_MS - bt.HOUR_MS
        last = min(last, t_end)
        if last < t0:
            raise SystemExit(f"BT_UNTIL_DAY={UNTIL_DAY} before window start")
    del maps0, stamps_all
    gc.collect()

    n = len(VARIANTS)
    workers = min(int(os.environ.get("BT_WORKERS") or 4), n)
    until_s = UNTIL_DAY or "last1y"
    print(
        f"OPT reclaim-thr precise1m | until={until_s} jobs={n} workers={workers} eq0={EQ0}",
        flush=True,
    )
    print(f"skip_for_now={list(SKIP_FOR_NOW)}", flush=True)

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
                f"flat_maj={row.get('n_major_flat_legs')} "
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

    # pick champion among non-regressors if any
    champion = None
    for r in rows:
        if r.get("label") == "base_noot":
            continue
        bp = base.get("day_pnl") or {}
        bad = False
        for d in WATCH_GREEN:
            a = (r.get("day_pnl") or {}).get(d)
            b = bp.get(d)
            if a is not None and b is not None and a - b < -15:
                bad = True
                break
        if bad:
            continue
        helped = False
        for d in WATCH_LOSS:
            a = (r.get("day_pnl") or {}).get(d)
            b = bp.get(d)
            if a is not None and b is not None and a - b > 15:
                helped = True
                break
        if helped and (champion is None or _key(r) > _key(champion)):
            champion = r

    lines = [
        f"=== {TAG} ===",
        "class=reclaim BJ day open thr sweep; flat shorts; NO flip long",
        f"survivors={len(surv)}",
        (
            f"BEST {best.get('label')}: eq={best.get('equity_end')} "
            f"ent={best.get('n_enter')} dd={best.get('dd')} stop={best.get('stopped_min_eq_day')}"
        ),
        (
            f"BASE {base.get('label')}: eq={base.get('equity_end')} "
            f"ent={base.get('n_enter')} dd={base.get('dd')} stop={base.get('stopped_min_eq_day')}"
        ),
        (
            f"CHAMPION_no_regress {champion.get('label') if champion else 'none'}: "
            f"eq={champion.get('equity_end') if champion else None} "
            f"stop={champion.get('stopped_min_eq_day') if champion else None}"
        ),
        f"skipped_days={SKIP_FOR_NOW}",
    ]
    for r in rows:
        deq = float(r.get("equity_end") or 0) - float(base.get("equity_end") or 0)
        lines.append(
            f"{r.get('label')}: eq={r.get('equity_end')} d_eq={deq:+.1f} "
            f"ent={r.get('n_enter')} sl={r.get('n_sl')} dd={r.get('dd')} "
            f"flat_maj={r.get('n_major_flat_legs')} stop={r.get('stopped_min_eq_day')} "
            f"err={r.get('error')}"
        )
    lines.extend(_day_matrix(rows, base))
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT.write_text(
        json.dumps({"tag": TAG, "rows": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    state = {
        "tag": TAG,
        "champion": (champion or {}).get("label"),
        "watch_loss": WATCH_LOSS,
        "watch_green": WATCH_GREEN,
        "skip_for_now": SKIP_FOR_NOW,
        "note": (
            "flip_long abandoned (hurts 9/14). "
            "reclaim_gt0 helps 9/18 but regresses 9/14. "
            "Prefer reclaim_0p5pct if no green regress."
        ),
    }
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"wrote {OUT}", flush=True)
    print(f"wrote {STATE}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
