# -*- coding: utf-8 -*-
"""hold15 基线：持仓≤6 分钟（开仓到平仓）盈亏笔数。1–9 月，keep_trades。"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_diag_hold15_le6m_trades_jan_sep26.json"
TAG = "A_bj01_h15_le6m"
MAX_WORKERS = 6
HOLD_MS = 6 * 60 * 1000
BJ = timezone(timedelta(hours=8))
MONTHS = [
    "jan26",
    "feb26",
    "mar26",
    "apr26",
    "may26",
    "jun26",
    "jul26",
    "aug26",
    "sep26",
]


def _ov() -> dict:
    ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
    ov.update(CORE)
    ov.update(
        {
            "skip_board_head": 0,
            "bj01_enter_head_skip": False,
            "peak_stall_min": 0.0,
            "peak_stall_cap": 0.0,
            "bj01_thin_mode": "skip_mild_thin",
            "bj01_thin_vol_pct": 0.5,
            "bj01_mild_ar": 0.10,
            "bj01_pad_other": True,
            "bj01_dom_amp_ratio": 2.0,
            "bj01_min_abs_ret": 0.02,
            "bj01_skip_h1_after_h0_long_div": True,
            "flat_bj_carry_1h": True,
            "flat_loss_bj_open": False,
            "entry_btc_lag_skip": 0.003,
            "entry_btc_lag_min": 4,
            "entry_btc_lag_long_only": False,
            "entry_skip_prior1h_ext": 0.0,
            "sl_sibling_flat": False,
            "skip_dd_6h": 0.10,
            "bj01_pool_skip_blocked": True,
            "div_exit_thr": 0.015,
            "div_entry_thr": 0.015,
            "div_exit_min_btc": 0.008,
            "div_exit_min_hold_sec": 900.0,
            "div_exit_keep_profit": True,
            "div_lookback_h": 2.0,
            "trail_arm": 0.03,
            "trail_gap": 0.005,
            "keep_trades": True,
            "stop_at_min_eq": False,
        }
    )
    return ov


def _load_trades(lab: str) -> list:
    p = FLOW / f"F_trades_{TAG}_{lab}.json"
    if not p.exists():
        return []
    raw = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        return list(raw.get("trades") or raw.get("rows") or [])
    return []


def _stat(trades: list) -> dict:
    n = win = loss = flat = 0
    pnl_win = pnl_loss = pnl_all = 0.0
    by_reason: dict[str, int] = {}
    first6_hour = 0  # entry+exit both in first 6m of BJ hour
    for t in trades:
        if not isinstance(t, dict):
            continue
        et = int(t.get("entry_ts") or 0)
        xt = int(t.get("exit_ts") or 0)
        if et <= 0 or xt <= 0:
            continue
        hold = xt - et
        if hold > HOLD_MS + 1:
            continue
        n += 1
        try:
            pnl = float(t.get("pnl") if t.get("pnl") is not None else t.get("pnl_usdt") or 0)
        except Exception:
            pnl = 0.0
        pnl_all += pnl
        if pnl > 1e-9:
            win += 1
            pnl_win += pnl
        elif pnl < -1e-9:
            loss += 1
            pnl_loss += pnl
        else:
            flat += 1
        reason = str(t.get("reason") or t.get("exit_reason") or "?")
        by_reason[reason] = by_reason.get(reason, 0) + 1
        # both legs inside first 6 minutes of the hour
        eb = datetime.fromtimestamp(et / 1000, BJ)
        xb = datetime.fromtimestamp(xt / 1000, BJ)
        if (
            eb.minute * 60 + eb.second < 360
            and xb.minute * 60 + xb.second < 360
            and eb.replace(minute=0, second=0, microsecond=0)
            == xb.replace(minute=0, second=0, microsecond=0)
        ):
            first6_hour += 1
    return {
        "n": n,
        "win": win,
        "loss": loss,
        "flat": flat,
        "pnl_win": round(pnl_win, 1),
        "pnl_loss": round(pnl_loss, 1),
        "pnl_net": round(pnl_all, 1),
        "by_reason": by_reason,
        "n_first6m_of_hour": first6_hour,
    }


def main() -> None:
    jobs = []
    for lab in MONTHS:
        jobs.append((TAG, "A", lab, _ov(), "1m"))
        for p in (
            FLOW / f"F_overnight_{TAG}_{lab}_daily.csv",
            FLOW / f"F_trades_{TAG}_{lab}.json",
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
    workers = max(1, min(MAX_WORKERS, len(jobs)))
    keep_ms = ovn._ms(ovn._win("jan26")[1])
    last_ms = ovn._ms(ovn._win("sep26")[2]) - ovn.bt.HOUR_MS
    print(f"jobs={len(jobs)} workers={workers} hold<=6m keep_trades", flush=True)
    done: dict[str, dict] = {}
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=ovn._init,
        initargs=(keep_ms, last_ms),
    ) as ex:
        futs = {ex.submit(ovn._run_one, j): j for j in jobs}
        for fut in as_completed(futs):
            tag, _b, lab, _ovk, _p = futs[fut]
            try:
                r = fut.result()
                trades = _load_trades(lab)
                if not trades and isinstance(r.get("trades"), list):
                    trades = r["trades"]
                    (FLOW / f"F_trades_{TAG}_{lab}.json").write_text(
                        json.dumps(trades, ensure_ascii=False, default=str),
                        encoding="utf-8",
                    )
                st = _stat(trades)
                done[lab] = {
                    **st,
                    "eq_end": r.get("equity_end_realized"),
                    "n_enter": r.get("n_enter"),
                    "n_trades_file": len(trades),
                }
                print(
                    f"  {lab} le6m n={st['n']} win={st['win']}({st['pnl_win']}) "
                    f"loss={st['loss']}({st['pnl_loss']}) net={st['pnl_net']} "
                    f"reasons={st['by_reason']}",
                    flush=True,
                )
            except Exception as e:
                done[lab] = {"error": str(e)}
                print(f"  FAIL {lab}: {e}", flush=True)

    tot = {
        "n": 0,
        "win": 0,
        "loss": 0,
        "flat": 0,
        "pnl_win": 0.0,
        "pnl_loss": 0.0,
        "pnl_net": 0.0,
        "n_first6m_of_hour": 0,
        "by_reason": {},
    }
    for lab in MONTHS:
        st = done.get(lab) or {}
        if st.get("error"):
            continue
        for k in ("n", "win", "loss", "flat", "n_first6m_of_hour"):
            tot[k] += int(st.get(k) or 0)
        for k in ("pnl_win", "pnl_loss", "pnl_net"):
            tot[k] += float(st.get(k) or 0)
        for rk, rv in (st.get("by_reason") or {}).items():
            tot["by_reason"][rk] = tot["by_reason"].get(rk, 0) + int(rv)
    for k in ("pnl_win", "pnl_loss", "pnl_net"):
        tot[k] = round(tot[k], 1)

    payload = {
        "note": "hold15 基线；持仓时长 entry→exit ≤6 分钟",
        "hold_ms": HOLD_MS,
        "months": MONTHS,
        "by_month": done,
        "total": tot,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"total": tot}, indent=2, ensure_ascii=False), flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
