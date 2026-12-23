# -*- coding: utf-8 -*-
"""Today BJ DOOD exit on D act10 baseline (tip sync first)."""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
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

from okxuai.history import ensure_candles, ensure_missing_usdt_swap_1h  # noqa: E402

BJ = timezone(timedelta(hours=8))
DAY = "2026-10-21"
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_bt_dood_20261021.json"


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
    print(f"tip 1H n={len(insts)} workers=6", flush=True)
    t0 = time.time()
    ok = fail = 0

    def one(inst: str) -> None:
        ensure_candles(
            inst, "1H", limit=80, tip_limit=72, refresh_tip=True, min_bars=1, seed_months=0
        )

    with ThreadPoolExecutor(max_workers=6) as ex:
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
    # DOOD + majors 1m tip for trail/exit
    for inst in ("DOOD-USDT-SWAP", "BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"):
        ensure_candles(inst, "1m", limit=800, refresh_tip=True, min_bars=1, seed_months=0)
    print(f"tip done {time.time()-t0:.0f}s ok={ok} fail={fail}", flush=True)


def main() -> None:
    _tip()
    # overnight import may setdefault skip — force clear again
    os.environ.pop("BT_SKIP_UNIVERSE_SYNC", None)
    import _overnight_ac_opt_loop as ovn  # noqa: E402
    from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
    from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
    from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402
    import retest_live_6slot_anytime as a6  # noqa: E402

    t0 = ovn._ms(DAY)
    # through last completed hour + 1 (same as live so far)
    now = datetime.now(tz=BJ)
    end_h = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    t_end = int(end_h.timestamp() * 1000)
    t_end = min(t_end, t0 + 24 * ovn.bt.HOUR_MS)

    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(FULL)
    ov.update(
        {
            "keep_trades": True,
            "stop_at_min_eq": False,
            "eod_flat": False,
            "bj01_log_picks": True,
            "risk_sleeve_frac": 0.6,
            "risk_sleeve_seed": float(ovn.EQ0),
            "vh_exit": True,
            "park4_exit": True,
            "fade3_exit": True,
            "act10_exit": True,
            "bj01_entry_hours": (0, 1),
            "entry_refill_wait_sec": 0.0,
            "day_flow_mode": "off",
            "major_up_flip_long": False,
            "flat_loss_bj_open": False,
            "day_regime_tight_block_entry": False,
            "div_exit_min_hold_sec": 900.0,
            "day_green_trail_arm": 0.05,
            "day_green_trail_gap": 0.01,
            "max_slots": 6,
        }
    )

    trades_tag = "A_bj01_act10_dood_today"
    legs_path = FLOW / f"F_probe_{trades_tag}_legs.json"
    orig_sim = a6.simulate_6slot

    def _sim(**kw):
        # drop unknown kwargs that FULL may carry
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
                    "equity_end": out.get("equity_end"),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return out

    a6.simulate_6slot = _sim  # type: ignore

    print(
        f"act10 path {DAY} 00:00 .. {end_h.strftime('%H:%M')} BJ seed={ovn.EQ0}",
        flush=True,
    )
    ovn._init(t0 - ovn.bt.DAY_MS, t_end)
    ovn._WORKER["stamps_all"] = [t for t in ovn._WORKER["stamps_all"] if t0 <= t < t_end]
    print(f"stamps={len(ovn._WORKER['stamps_all'])}", flush=True)

    end_day = (datetime.fromtimestamp(t_end / 1000, BJ) + timedelta(days=0)).strftime(
        "%Y-%m-%d"
    )
    # _win needs end exclusive day label for overnight path; use next calendar day
    next_day = (datetime.strptime(DAY, "%Y-%m-%d") + timedelta(days=1)).strftime(
        "%Y-%m-%d"
    )

    def _win(lab: str):
        if lab == "today_dood":
            return lab, DAY, next_day
        return ovn_win(lab)

    ovn_win = ovn._win
    ovn._win = _win  # type: ignore
    r = ovn._run_one((trades_tag, "A", "today_dood", ov, "1m"))

    trades_path = FLOW / f"F_trades_{trades_tag}_today_dood.json"
    trades = json.loads(trades_path.read_text(encoding="utf-8")) if trades_path.exists() else []
    dood = [t for t in trades if "DOOD" in str(t.get("inst") or "")]
    payload = {
        "note": "D act10 baseline, flat-start seed 500, BJ today continuous",
        "window_end": end_h.strftime("%Y-%m-%d %H:%M"),
        "n_enter": r.get("n_enter"),
        "equity_end": r.get("equity_end"),
        "error": r.get("error"),
        "dood": dood,
        "picks": r.get("bj01_pick_log") or [],
        "all_trades": trades,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"n_enter={payload['n_enter']} dood={len(dood)} err={payload['error']}", flush=True)
    for t in dood:
        print(
            f"  {t.get('entry_bj')} -> {t.get('exit_bj')} {t.get('side')} "
            f"{t.get('reason')} pnl={t.get('pnl')} peak={t.get('peak_ret')}",
            flush=True,
        )
    if not dood:
        print("no DOOD; first trades:", flush=True)
        for t in trades[:12]:
            print(
                f"  {t.get('entry_bj')}->{t.get('exit_bj')} {t.get('inst')} "
                f"{t.get('reason')} pnl={t.get('pnl')}",
                flush=True,
            )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
