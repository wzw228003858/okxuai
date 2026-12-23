#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F_sl10 last-1y only: deny ON (deny_useless_like) vs deny OFF. No random12.

Parity: anytime 8slot TP3/SL10 hold18 melt17% displace ON consecSL 3→12h flat
SL cool 1h entry_block_last 480 compound eq*0.95/8. Intrabar offline drill-down.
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
MELT = 0.17
COARSE = os.environ.get("BT_COARSE", "").strip().lower() in {"1", "true", "yes", "on"}

FLOW = ROOT / "runs" / "bt_flows"
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
TAG = "F_sl10_deny_on_off_last1y_" + ("coarse" if COARSE else "intrabar")
OUT = FLOW / f"{TAG}.json"
TXT = FLOW / f"{TAG}.txt"

_WORKER: dict = {}


def _load_deny_insts() -> list[str]:
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    insts = list(raw.get("instruments") or [])
    if not insts:
        for b in raw.get("bases") or []:
            insts.append(f"{b}-USDT-SWAP")
    return sorted(set(str(x) for x in insts if x))


def _init(keep_ms: int, last_ms: int) -> None:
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


def _run(deny: set[str], t0: int, t1: int) -> dict:
    maps = _WORKER["maps"]
    stamps = [t for t in _WORKER["stamps"] if t0 <= t < t1]
    ib = _WORKER["intrabar"]
    gc.collect()
    if len(stamps) < 48:
        return {"pnl": 0.0, "dd": 0.0, "blew": True, "n_enter": 0, "error": "short"}
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(deny),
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
    )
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
        "n_skip_displace": r.get("n_skip_displace"),
        "n_day_melt": r.get("n_day_melt"),
        "win_exit_pct": r.get("win_exit_pct"),
        "blew": r.get("blew"),
        "range": r.get("range"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
    }


def _job(args: tuple) -> dict:
    label, deny_list, t0, t1 = args
    row = _run(set(deny_list), t0, t1)
    row.update(
        {
            "label": label,
            "deny_on": bool(deny_list),
            "n_deny": len(deny_list),
        }
    )
    return row


def _workers(n_jobs: int) -> int:
    cpu = int(os.cpu_count() or 4)
    env = os.getenv("BT_WORKERS")
    if env:
        try:
            return max(1, min(int(env), n_jobs))
        except ValueError:
            pass
    return max(1, min(16, cpu - 2, n_jobs))


def main() -> int:
    deny = _load_deny_insts()
    FLOW.mkdir(parents=True, exist_ok=True)

    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)
    last = int(stamps_all[-1])
    t_last1y = int(last - 365 * bt.DAY_MS)
    keep = t_last1y - bt.DAY_MS
    del maps, stamps_all
    gc.collect()

    rng = (
        f"{datetime.fromtimestamp(t_last1y / 1000, BJ):%Y-%m-%d}"
        f" → {datetime.fromtimestamp(last / 1000, BJ):%Y-%m-%d}"
    )
    jobs = [
        ("deny_OFF", [], t_last1y, last + bt.HOUR_MS),
        ("deny_ON", deny, t_last1y, last + bt.HOUR_MS),
    ]
    workers = _workers(len(jobs))
    print(
        f"jobs={len(jobs)} workers={workers} window=last1y {rng} "
        f"deny_file={DENY_PATH.name} n_deny={len(deny)} "
        f"coarse={COARSE} eq0={EQ0} slots={MAX_SLOTS}",
        flush=True,
    )
    print(
        "parity: full USDT-SWAP 1H panel; TopN deny/|r|≥30%顺延; "
        "8slot TP3/SL10 hold18 melt17 displace ON; compound eq*0.95/8; "
        "no r12; "
        + ("intrabar drill" if not COARSE else "coarse 1H SL-before-TP"),
        flush=True,
    )

    rows: list[dict] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init,
        initargs=(keep, last),
    ) as ex:
        futs = {ex.submit(_job, j): j[0] for j in jobs}
        for fut in as_completed(futs):
            lab = futs[fut]
            try:
                row = fut.result()
            except Exception as e:
                row = {"label": lab, "error": str(e), "blew": True, "pnl": 0.0}
            rows.append(row)
            print(
                f"  done {row.get('label')} pnl={row.get('pnl')} "
                f"eq={row.get('equity_end')} dd={row.get('dd')} "
                f"enter={row.get('n_enter')} blew={row.get('blew')}",
                flush=True,
            )

    by = {str(r.get("label")): r for r in rows}
    off = by.get("deny_OFF") or {}
    on = by.get("deny_ON") or {}

    def _f(x, k, default=0.0):
        try:
            return float(x.get(k) if x.get(k) is not None else default)
        except Exception:
            return float(default)

    delta_pnl = _f(on, "pnl") - _f(off, "pnl")
    delta_eq = _f(on, "equity_end") - _f(off, "equity_end")
    report = {
        "parity": {
            "aligned": [
                "universe=load_panel_wide (live USDT-SWAP∩1H cache)",
                "window=last1y only (no random12; user)",
                "sizing=compound eq*0.95/max_slots",
                "8slot TP3/SL10 hold18 melt17% displace ON",
                "deny/|r|≥30% 顺延不占TopN",
                "consec SL 3→12h flat; SL cool 1h; entry_block_last=480",
            ],
            "approx": [
                "BT board=1H open24 (live=ticker freeze); no historical ticker Top250 snap",
                ("coarse 1H SL-before-TP" if COARSE else "intrabar offline drill-down"),
            ],
        },
        "window": rng,
        "t0": t_last1y,
        "t1": last,
        "eq0": EQ0,
        "deny_file": str(DENY_PATH.relative_to(ROOT)).replace("\\", "/"),
        "deny_n": len(deny),
        "deny_bases": [x.split("-")[0] for x in deny],
        "coarse": COARSE,
        "rows": rows,
        "vs": {
            "pnl_on_minus_off": round(delta_pnl, 2),
            "eq_on_minus_off": round(delta_eq, 2),
            "enter_on_minus_off": int(_f(on, "n_enter") - _f(off, "n_enter")),
            "dd_on_minus_off": round(_f(on, "dd") - _f(off, "dd"), 2),
        },
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"F_sl10 deny ON vs OFF · last1y only · {rng}",
        f"eq0={EQ0} slots={MAX_SLOTS} deny_n={len(deny)} coarse={COARSE}",
        f"deny: {', '.join(report['deny_bases'])}",
        "",
        f"{'label':<12} {'pnl':>10} {'eq_end':>10} {'ret%':>8} {'dd%':>7} "
        f"{'enter':>6} {'tp':>5} {'sl':>5} {'blew':>5}",
        "-" * 72,
    ]
    for lab in ("deny_OFF", "deny_ON"):
        r = by.get(lab) or {}
        lines.append(
            f"{lab:<12} {_f(r,'pnl'):+10.2f} {_f(r,'equity_end'):10.2f} "
            f"{_f(r,'ret_pct'):+7.1f}% {_f(r,'dd'):6.1f}% "
            f"{int(_f(r,'n_enter')):6d} {int(_f(r,'n_tp')):5d} "
            f"{int(_f(r,'n_sl')):5d} {str(bool(r.get('blew'))):>5}"
        )
    lines += [
        "",
        f"ON - OFF: pnl={delta_pnl:+.2f}  eq={delta_eq:+.2f}  "
        f"enter={report['vs']['enter_on_minus_off']:+d}  "
        f"dd={report['vs']['dd_on_minus_off']:+.2f}%",
        f"wrote {OUT}",
    ]
    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        print(text.encode("utf-8", errors="replace").decode("ascii", errors="replace"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
