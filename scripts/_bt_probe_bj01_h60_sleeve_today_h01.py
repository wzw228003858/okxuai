# -*- coding: utf-8 -*-
"""Today BJ 00:00→02:00, h60 + sleeve 0.6, one continuous path. Flat at 00:00."""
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
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

from okxuai.history import ensure_candles, ensure_missing_usdt_swap_1h  # noqa: E402

BJ = timezone(timedelta(hours=8))
DAY = "2026-10-17"
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_h60_sleeve_today_h01.json"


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
    print(f"sync exchange={sync.get('exchange_n')} new={sync.get('new_n')} fail={sync.get('fail_n')}", flush=True)
    insts = _insts()
    print(f"tip 1H n={len(insts)} workers=4", flush=True)
    t0 = time.time()
    ok = fail = 0

    def one(inst: str) -> None:
        ensure_candles(inst, "1H", limit=80, tip_limit=72, refresh_tip=True, min_bars=1, seed_months=0)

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
                print(f"  tip {done}/{len(insts)} ok={ok} fail={fail} {time.time()-t0:.0f}s", flush=True)
    print(f"tip done {time.time()-t0:.0f}s ok={ok} fail={fail}", flush=True)


def main() -> None:
    _tip()
    import _overnight_ac_opt_loop as ovn  # noqa: E402
    from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
    from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
    from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

    t0 = ovn._ms(DAY)
    t_end = t0 + 2 * ovn.bt.HOUR_MS
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    ov["eod_flat"] = False
    ov["bj01_log_picks"] = True
    ov["risk_sleeve_frac"] = 0.6
    ov["risk_sleeve_seed"] = float(ovn.EQ0)
    assert int(ov.get("ct_shape_max_hold_min") or 0) == 60
    assert float(ov.get("risk_sleeve_frac") or 0) == 0.6

    import retest_live_6slot_anytime as a6  # noqa: E402

    legs_path = FLOW / "F_probe_bj01_h60_sleeve_today_h01_legs.json"
    orig_sim = a6.simulate_6slot

    def _sim(**kw):
        out = orig_sim(**kw)
        legs_path.write_text(
            json.dumps(
                {
                    "open_legs_end": out.get("open_legs_end") or [],
                    "n_enter": out.get("n_enter"),
                    "vault_end": out.get("vault_end"),
                    "equity_end_trade": out.get("equity_end_trade"),
                    "equity_end": out.get("equity_end"),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return out

    a6.simulate_6slot = _sim  # type: ignore

    print(f"sleeve path {DAY} 00:00 .. 02:00 BJ flat-start seed={ovn.EQ0}", flush=True)
    ovn._init(t0 - ovn.bt.DAY_MS, t_end)
    ovn._WORKER["stamps_all"] = [
        t for t in ovn._WORKER["stamps_all"] if t0 <= t < t_end
    ]
    print(f"stamps={len(ovn._WORKER['stamps_all'])}", flush=True)

    def _win(lab: str):
        if lab == "todayh01":
            return lab, DAY, "2026-10-18"
        return ovn_win(lab)

    ovn_win = ovn._win
    ovn._win = _win  # type: ignore
    r = ovn._run_one(("A_bj01_h60_slv_today", "A", "todayh01", ov, "1m"))
    legs = {}
    if legs_path.exists():
        legs = json.loads(legs_path.read_text(encoding="utf-8"))
    trades_path = FLOW / "F_trades_A_bj01_h60_slv_today_todayh01.json"
    trades = []
    if trades_path.exists():
        trades = json.loads(trades_path.read_text(encoding="utf-8"))

    def _bj(ts: int) -> str:
        return datetime.fromtimestamp(int(ts) / 1000.0, BJ).strftime("%Y-%m-%d %H:%M:%S")

    entries = []
    for t in trades:
        entries.append(
            {
                "inst": t.get("inst"),
                "side": t.get("side"),
                "entry_bj": t.get("entry_bj"),
                "exit_bj": t.get("exit_bj"),
                "reason": t.get("reason"),
                "entry_px": t.get("entry_px"),
                "pnl": t.get("pnl"),
                "still_open": False,
            }
        )
    for leg in legs.get("open_legs_end") or []:
        entries.append(
            {
                "inst": leg.get("inst"),
                "side": leg.get("side"),
                "entry_bj": _bj(int(leg.get("entry_ts") or 0)),
                "exit_bj": None,
                "reason": "open",
                "entry_px": leg.get("entry_px"),
                "pnl": leg.get("u_pnl"),
                "still_open": True,
            }
        )
    entries.sort(key=lambda x: str(x.get("entry_bj") or ""))
    payload = {
        "note": "h60 + sleeve 0.6, flat at BJ 2026-10-17 00:00, continuous through 02:00. Not the year book.",
        "eq_end": legs.get("equity_end", r.get("equity_end")),
        "vault_end": legs.get("vault_end"),
        "equity_end_trade": legs.get("equity_end_trade"),
        "n_enter": legs.get("n_enter", r.get("n_enter")),
        "picks": r.get("bj01_pick_log") or [],
        "entries": entries,
        "error": r.get("error"),
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"n_enter={payload['n_enter']} entries={len(entries)}", flush=True)
    for e in entries:
        flag = "持仓" if e["still_open"] else e.get("reason")
        print(
            f"  {e['entry_bj']} {e['side']} {e['inst']} px={e['entry_px']} {flag}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
