#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Short-window live-parity BT: F anytime 8slot, seed 3000U, BJ 2026-08-18→20."""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

_env = ROOT / ".env"
if _env.exists():
    for line in _env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v

from okxuai.history import ensure_candles  # noqa: E402
import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 3000.0
DAY0 = "2026-08-18"
DAY1 = "2026-08-20"  # inclusive through end of day
OUT = ROOT / "runs" / "bt_flows" / "live_8slot_eq3000_0818_0820.json"
TXT = ROOT / "runs" / "bt_flows" / "live_8slot_eq3000_0818_0820.txt"
DAILY = ROOT / "runs" / "bt_flows" / "live_8slot_eq3000_0818_0820_daily.csv"
TRADES = ROOT / "runs" / "bt_flows" / "live_8slot_eq3000_0818_0820_trades.json"


def _refresh_1h(workers: int = 24) -> None:
    cdir = ROOT / "data" / "candles"
    insts = []
    for p in sorted(cdir.glob("*_USDT_SWAP_1H.json")):
        stem = p.name[: -len("_1H.json")]
        parts = stem.split("_")
        if len(parts) >= 3:
            insts.append(f"{parts[0]}-USDT-SWAP")
    print(f"refresh 1H n={len(insts)} workers={workers}", flush=True)
    ok = fail = 0
    t0 = time.time()
    lasts: list[int] = []

    def one(inst: str):
        try:
            rows = ensure_candles(inst, "1H", limit=500, tip_limit=300, refresh_tip=True)
            ts = int(rows[-1][0]) if rows else 0
            return inst, True, ts, None
        except Exception as e:
            return inst, False, 0, str(e)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(one, i) for i in insts]
        done = 0
        for f in as_completed(futs):
            inst, good, ts, err = f.result()
            done += 1
            if good:
                ok += 1
                if ts:
                    lasts.append(ts)
            else:
                fail += 1
                print(f"FAIL {inst}: {err}", flush=True)
            if done % 50 == 0 or done == len(insts):
                print(
                    f"  {done}/{len(insts)} ok={ok} fail={fail} "
                    f"elapsed={time.time() - t0:.0f}s",
                    flush=True,
                )
    if lasts:
        print(
            "max_last",
            datetime.fromtimestamp(max(lasts) / 1000, BJ),
            "min_last",
            datetime.fromtimestamp(min(lasts) / 1000, BJ),
            flush=True,
        )
    print(f"refresh done ok={ok} fail={fail} elapsed={time.time() - t0:.0f}s", flush=True)


def main() -> int:
    skip_refresh = "--skip-refresh" in sys.argv
    if not skip_refresh:
        _refresh_1h()

    print("loading panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps)

    t0 = int(datetime(2026, 8, 18, 0, 0, tzinfo=BJ).timestamp() * 1000)
    # inclusive 8/20 → first stamp of 8/21 as exclusive end
    t1 = int(datetime(2026, 8, 21, 0, 0, tzinfo=BJ).timestamp() * 1000)
    # warm lookback for open24 / gates
    lo = t0 - 2 * bt.DAY_MS
    hi = t1 + bt.HOUR_MS
    maps = {
        inst: {t: r for t, r in m.items() if lo <= int(t) <= hi}
        for inst, m in maps.items()
    }
    maps = {k: v for k, v in maps.items() if v}
    stamps = [t for t in stamps_all if t0 <= t < t1]
    if not stamps:
        print("no stamps in window — candles still stale?", flush=True)
        return 2

    rng = (
        f"{datetime.fromtimestamp(stamps[0] / 1000, BJ):%Y-%m-%d %H:%M}"
        f"→{datetime.fromtimestamp(stamps[-1] / 1000, BJ):%Y-%m-%d %H:%M}"
    )
    print(
        f"window hours={len(stamps)} insts={len(maps)} range={rng} eq0={EQ0}",
        flush=True,
    )

    intrabar = IntraBarResolver(offline=False, keep_from_ms=int(t0), http_workers=4)
    r = a6.simulate_6slot(
        maps,
        stamps,
        set(),
        cool=False,
        t0=int(stamps[0]),
        t1=int(stamps[-1]) + bt.HOUR_MS,
        tp=0.03,
        sl=0.10,
        max_slots=8,
        max_hold_h=18,
        sl_cool_h=1.0,
        tp_reentry="immediate",
        entry_window_sec=0,
        daily_path=DAILY,
        intrabar=intrabar,
        topup_floor=0.0,
        keep_trades=True,
        eq0=EQ0,
    )

    slim = {
        "name": "live_F_anytime_8slot_tp3_sl10_hold18_no_window",
        "parity": {
            "aligned": [
                "universe=all local USDT-SWAP 1H",
                "rank=open24 Top250 + gate",
                "anytime 8slot / Top3→gate",
                "TP3% SL10% / max-hold 18h",
                "no entry window / deny OFF / past5 cool OFF",
                "SL inst cool 1h",
                "compound eq*0.95/8",
                "poll 30s refill after TP/SL +30s",
                "intrabar resolve when TP+SL same 1H",
            ],
            "approx": [
                "board≈open24 (no live ticker Top250 snapshot)",
                "funding hedge not simulated",
                "fee 5bp RT",
            ],
        },
        "equity0": EQ0,
        "day0": DAY0,
        "day1": DAY1,
        "range": r.get("range") or rng,
        "pnl": r.get("pnl"),
        "equity_end": r.get("equity_end"),
        "ret_pct": round(100.0 * float(r.get("pnl") or 0) / EQ0, 2),
        "dd": r.get("dd"),
        "min_eq": r.get("min_eq"),
        "n_enter": r.get("n_enter"),
        "n_tp": r.get("n_tp"),
        "n_sl": r.get("n_sl"),
        "n_maxhold": r.get("n_maxhold"),
        "win_exit_pct": r.get("win_exit_pct"),
        "n_skip_sl_cool": r.get("n_skip_sl_cool"),
        "n_poll_fill": r.get("n_poll_fill"),
        "n_intrabar": r.get("n_intrabar"),
        "n_intrabar_fallback": r.get("n_intrabar_fallback"),
        "blew": r.get("blew"),
        "daily": r.get("daily") or [],
    }
    trades = list(r.get("trades") or [])
    OUT.write_text(json.dumps(slim, ensure_ascii=False, indent=2), encoding="utf-8")
    TRADES.write_text(json.dumps(trades, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"=== live F 8slot COMPOUND eq0={EQ0:g}  {DAY0}→{DAY1} ===",
        f"range={slim['range']}",
        f"pnl={slim['pnl']}  eq_end={slim['equity_end']}  ret={slim['ret_pct']}%",
        f"dd={slim['dd']}  min_eq={slim['min_eq']}",
        f"enter={slim['n_enter']} tp={slim['n_tp']} sl={slim['n_sl']} "
        f"maxhold={slim['n_maxhold']} win_exit={slim['win_exit_pct']}%",
        f"skip_sl_cool={slim['n_skip_sl_cool']} poll_fill={slim['n_poll_fill']} "
        f"intrabar={slim['n_intrabar']} fallback={slim['n_intrabar_fallback']}",
        "",
        "daily:",
    ]
    for d in slim["daily"]:
        lines.append(
            f"  {d.get('day')} pnl={d.get('day_pnl')} ret={d.get('day_ret_pct')}% "
            f"mtm={d.get('mtm')} ent={d.get('n_enter')} tp={d.get('n_tp')} "
            f"sl={d.get('n_sl')} mh={d.get('n_maxhold')}"
        )
    lines += ["", f"wrote {OUT}", f"trades {TRADES} n={len(trades)}"]
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
