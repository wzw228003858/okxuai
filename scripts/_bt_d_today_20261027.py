# -*- coding: utf-8 -*-
"""D 打板基线 bj01_cap：BJ 今天 00:00 → 当前整点+1h，看开仓与收益。不改 recommend/台账。"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

os.environ.pop("BT_SKIP_UNIVERSE_SYNC", None)
os.environ.pop("OKXUAI_BT_SKIP_UNIVERSE_SYNC", None)
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"
os.environ.setdefault("BT_WORKERS", "4")

from okxuai.history import ensure_candles, ensure_missing_usdt_swap_1h  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_cap_today"
LAB = "today_d"


def _insts() -> list[str]:
    cdir = ROOT / "data" / "candles"
    out: list[str] = []
    for p in cdir.glob("*_USDT_SWAP_1H.json"):
        stem = p.name[: -len("_1H.json")]
        parts = stem.split("_")
        if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
            continue
        base = "_".join(parts[:-2]).replace("_", "-")
        out.append(f"{base}-USDT-SWAP")
    return out


def _tip() -> None:
    print("universe sync...", flush=True)
    sync = ensure_missing_usdt_swap_1h(min_bars=1, once_per_process=False)
    print(
        f"sync exchange={sync.get('exchange_n')} new={sync.get('new_n')} "
        f"fail={sync.get('fail_n')} skipped={sync.get('skipped')}",
        flush=True,
    )
    insts = _insts()
    print(f"tip 1H n={len(insts)} workers=4", flush=True)
    t0 = time.time()
    ok = fail = 0

    def one(inst: str) -> None:
        ensure_candles(
            inst, "1H", limit=80, tip_limit=72, refresh_tip=True, min_bars=1, seed_months=0
        )

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(one, i) for i in insts]
        done = 0
        for f in as_completed(futs):
            done += 1
            try:
                f.result()
                ok += 1
            except Exception as e:
                fail += 1
                if fail <= 6:
                    print(f"tip fail {e}", flush=True)
            if done % 80 == 0 or done == len(insts):
                print(
                    f"  tip {done}/{len(insts)} ok={ok} fail={fail} {time.time()-t0:.0f}s",
                    flush=True,
                )
    for inst in ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"):
        ensure_candles(inst, "1m", limit=800, refresh_tip=True, min_bars=1, seed_months=0)
    print(f"tip done {time.time()-t0:.0f}s ok={ok} fail={fail}", flush=True)


def main() -> None:
    _tip()
    os.environ.pop("BT_SKIP_UNIVERSE_SYNC", None)
    import _overnight_ac_opt_loop as ovn  # noqa: E402
    from _bt_probe_bj01_cap_exit_jan25_sep26 import _ov  # noqa: E402
    import retest_live_6slot_anytime as a6  # noqa: E402

    now = datetime.now(tz=BJ)
    day = now.strftime("%Y-%m-%d")
    next_day = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    t0 = ovn._ms(day)
    end_h = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    t_end = int(end_h.timestamp() * 1000)
    t_end = min(t_end, t0 + 24 * ovn.bt.HOUR_MS)

    ov = _ov()
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    ov["eod_flat"] = False
    ov["bj01_log_picks"] = True
    ov["day_flow_mode"] = "off"
    ov["major_up_flip_long"] = False
    ov["flat_loss_bj_open"] = False
    ov["day_regime_tight_block_entry"] = False
    ov["max_slots"] = 6
    ov["bj01_wave_n"] = 3

    legs_path = FLOW / f"F_probe_{TAG}_legs.json"
    orig_sim = a6.simulate_6slot

    def _sim(**kw):
        import inspect

        sig = inspect.signature(orig_sim)
        allowed = set(sig.parameters)
        clean = {k: v for k, v in kw.items() if k in allowed}
        out = orig_sim(**clean)
        legs_path.write_text(
            json.dumps(
                {
                    "open_legs_end": out.get("open_legs_end") or [],
                    "n_enter": out.get("n_enter"),
                    "n_trail": out.get("n_trail"),
                    "n_sl": out.get("n_sl"),
                    "equity_end": out.get("equity_end"),
                    "equity_trade_end": out.get("equity_trade_end"),
                    "vault_end": out.get("vault_end"),
                },
                ensure_ascii=False,
                default=str,
            ),
            encoding="utf-8",
        )
        return out

    a6.simulate_6slot = _sim  # type: ignore

    print(
        f"bj01_cap {day} 00:00 .. {end_h.strftime('%H:%M')} BJ seed={ovn.EQ0} sleeve=0.6",
        flush=True,
    )
    ovn._init(t0 - ovn.bt.DAY_MS, t_end)
    ovn._WORKER["stamps_all"] = [t for t in ovn._WORKER["stamps_all"] if t0 <= t < t_end]
    print(f"stamps={len(ovn._WORKER['stamps_all'])}", flush=True)

    ovn_win = ovn._win

    def _win(lab: str):
        if lab == LAB:
            return lab, day, next_day
        return ovn_win(lab)

    ovn._win = _win  # type: ignore
    r = ovn._run_one((TAG, "A", LAB, ov, "1m"))

    trades_path = FLOW / f"F_trades_{TAG}_{LAB}.json"
    trades = json.loads(trades_path.read_text(encoding="utf-8")) if trades_path.exists() else []
    legs = {}
    if legs_path.exists():
        legs = json.loads(legs_path.read_text(encoding="utf-8"))

    closed_pnl = sum(float(t.get("pnl") or 0) for t in trades)
    by_reason: dict[str, list] = {}
    for t in trades:
        by_reason.setdefault(str(t.get("reason") or "?"), []).append(t)

    payload = {
        "note": "D bj01_cap baseline, flat-start seed 500 + sleeve 0.6, BJ today continuous",
        "day": day,
        "window_end": end_h.strftime("%Y-%m-%d %H:%M"),
        "n_enter": r.get("n_enter"),
        "equity_end": r.get("equity_end"),
        "error": r.get("error"),
        "closed_pnl": round(closed_pnl, 2),
        "n_closed": len(trades),
        "by_reason": {k: len(v) for k, v in sorted(by_reason.items())},
        "picks": r.get("bj01_pick_log") or [],
        "trades": trades,
        "open_legs_end": legs.get("open_legs_end") or [],
        "legs_meta": {k: v for k, v in legs.items() if k != "open_legs_end"},
    }
    out = FLOW / f"F_today_d_{day.replace('-', '')}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")

    print(
        f"n_enter={payload['n_enter']} closed={len(trades)} "
        f"closed_pnl={closed_pnl:.1f} eq_end={payload['equity_end']} err={payload['error']}",
        flush=True,
    )
    print("--- entries / closed ---", flush=True)
    for t in trades:
        print(
            f"  {t.get('entry_bj')}->{t.get('exit_bj')} {t.get('side')} "
            f"{str(t.get('inst') or '').replace('-USDT-SWAP', '')} "
            f"{t.get('reason')} pnl={t.get('pnl')} peak={t.get('peak_ret')}",
            flush=True,
        )
    opens = legs.get("open_legs_end") or []
    if opens:
        print("--- still open ---", flush=True)
        for leg in opens:
            print(
                f"  {leg.get('entry_bj') or leg.get('opened_bj')} {leg.get('side')} "
                f"{str(leg.get('inst') or '').replace('-USDT-SWAP', '')} "
                f"entry_px={leg.get('entry_px')} peak={leg.get('peak_ret')}",
                flush=True,
            )
    picks = payload["picks"]
    if picks:
        print(f"--- bj01 picks n={len(picks)} (first 20) ---", flush=True)
        for p in picks[:20]:
            print(f"  {p}", flush=True)
    print(f"wrote {out}", flush=True)


if __name__ == "__main__":
    main()
