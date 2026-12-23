# -*- coding: utf-8 -*-
"""D_dl 2026-10-24 H00/H01 live vs BT entry names (seed=live eq)."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ.pop("BT_INTRA_NO_PERSIST", None)
os.environ.pop("BT_INTRA_NO_SUBMIN", None)
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"
os.environ["BT_WORKERS"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

BJ = timezone(timedelta(hours=8))
DAY = datetime(2026, 10, 24, 0, 0, tzinfo=BJ)
EQ0 = 364.37  # D_dl size-plan eq at H00
LIVE = {
    "h00": [("LONG", "IRYS-USDT-SWAP", 129.0), ("LONG", "SOXL-USDT-SWAP", 9.48)],
    "h01": [("LONG", "AKE-USDT-SWAP", 226.0)],  # held SOXL from H00
}

REC = json.loads(
    (ROOT / "runs" / "recommend_F_D_bj01_ps60_h1div.json").read_text(encoding="utf-8")
)

# Prior day warmup + through H03 so H00/H01 boards+exits have path
t0 = DAY - timedelta(days=1)
t1 = DAY + timedelta(hours=4)
keep_ms = int(t0.timestamp() * 1000)
last_ms = int(t1.timestamp() * 1000)
print("load panel…", flush=True)
# allow universe tip sync if still short
os.environ.pop("BT_SKIP_UNIVERSE_SYNC", None)
ovn._init(keep_ms - ovn.bt.DAY_MS, last_ms)

ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
ov.update(CORE)
ov.update(FULL)
# recommend live stack extras
for k in (
    "vh_exit",
    "park4_exit",
    "fade3_exit",
    "act10_exit",
    "wif_exit",
    "aave_exit",
    "aixbt_exit",
    "ct_shape_min",
    "ct_shape_peak_cap",
    "ct_shape_stuck_rc",
    "ct_shape_close_rc",
    "ct_shape_min_mae",
    "ct_shape_win_down",
    "ct_shape_win_net",
    "ct_shape_long_only",
    "ct_shape_net_last",
    "ct_shape_no_touch",
    "ct_shape_max_hold_min",
    "ct_shape_min_hold_min",
    "ct_shape_min_peak",
    "ct_shape_max_bounce",
    "entry_btc_lag_skip",
    "entry_btc_lag_min",
    "risk_sleeve_frac",
    "risk_sleeve_seed",
    "bj01_wave_n",
    "bj01_dom_amp_ratio",
    "bj01_thin_mode",
    "bj01_thin_vol_pct",
    "bj01_mild_ar",
    "skip_dd_6h",
    "skip_dd_6h_long",
    "div_exit_min_hold_sec",
    "shallow_mae_thr",
    "shallow_mae_peak_cap",
    "shallow_mae_long_only",
):
    if k in REC:
        ov[k] = REC[k]
ov["bj01_entry_hours"] = (0, 1)
ov["bj01_rev_entry"] = True
ov["bj01_log_picks"] = True
ov["keep_trades"] = True
ov["eq0"] = EQ0
ov["max_slots"] = 6
ov["eod_flat"] = False
ov["stop_at_min_eq"] = False
ov["risk_sleeve_frac"] = float(REC.get("risk_sleeve_frac") or 0.6)
ov["risk_sleeve_seed"] = float(REC.get("risk_sleeve_seed") or 500)

end = (DAY + timedelta(days=1)).date().isoformat()
start = (DAY - timedelta(days=1)).date().isoformat()
ovn._win = lambda lab, s=start, e=end: ("dl", s, e)  # type: ignore
h03 = int((DAY + timedelta(hours=3)).timestamp() * 1000)
st_all = list(ovn._WORKER.get("stamps_all") or [])
ovn._WORKER["stamps_all"] = [t for t in st_all if keep_ms <= t <= h03]
print(
    "stamps",
    len(ovn._WORKER["stamps_all"]),
    "of",
    len(st_all),
    "first",
    datetime.fromtimestamp(ovn._WORKER["stamps_all"][0] / 1000, BJ)
    if ovn._WORKER["stamps_all"]
    else None,
    "last",
    datetime.fromtimestamp(ovn._WORKER["stamps_all"][-1] / 1000, BJ)
    if ovn._WORKER["stamps_all"]
    else None,
    flush=True,
)
print("=== engine ===", flush=True)
out = ovn._run_one(("dl_h00h01", "D", "oct26", ov, "1m"))

trades = out.get("trades") or []
# also try sidecar
tp = ROOT / "runs" / "bt_flows" / "F_trades_dl_h00h01_oct26.json"
# tag from _run_one uses probe name
for p in (ROOT / "runs" / "bt_flows").glob("F_trades_*oct26*.json"):
    if "dl" in p.name or "h00" in p.name:
        print("trades file", p.name, flush=True)

print(
    "eq_end",
    out.get("equity_end"),
    "n_enter",
    out.get("n_enter"),
    "n_trades",
    len(trades),
    flush=True,
)

# pick log
for row in out.get("bj01_pick_log") or []:
    bh = int(row.get("bj_h") if row.get("bj_h") is not None else -1)
    day = str(row.get("day") or row.get("bj_day") or "")
    hts = int(row.get("hour_ts") or row.get("ts") or 0)
    if hts:
        dt = datetime.fromtimestamp(hts / 1000, BJ)
        if dt.date() != DAY.date() or dt.hour not in (0, 1):
            continue
        label = f"H{dt.hour:02d}"
    else:
        if bh not in (0, 1):
            continue
        label = f"H{bh:02d}"
    print(f"\n=== BT picks {label} dominate={row.get('dominate')} n_cap={row.get('n_cap')} ===")
    print("POST:")
    for p in row.get("post") or []:
        print(" ", p)

# trades entered on those hours
print("\n=== BT trades enter H00/H01 ===")
for t in trades:
    et = t.get("entry_ts") or t.get("opened_ts") or t.get("t_entry") or 0
    try:
        et = float(et)
        if et > 1e12:
            et = et / 1000.0
        dt = datetime.fromtimestamp(et, BJ)
    except Exception:
        continue
    if dt.date() != DAY.date() or dt.hour not in (0, 1):
        continue
    print(
        f"  H{dt.hour:02d} {t.get('side')} {t.get('inst')} "
        f"entry={t.get('entry') or t.get('o')} "
        f"exit={t.get('reason')} pnl={t.get('pnl')}"
    )

print("\n=== LIVE D_dl ===")
for hk, legs in LIVE.items():
    print(hk, legs)

# name sets
live_h00 = {x[1] for x in LIVE["h00"]}
live_h01_new = {x[1] for x in LIVE["h01"]}


def _bt_insts(hour: int) -> set[str]:
    s: set[str] = set()
    for t in trades:
        et = t.get("entry_ts") or t.get("opened_ts") or t.get("t_entry") or 0
        try:
            et = float(et)
            if et > 1e12:
                et = et / 1000.0
            dt = datetime.fromtimestamp(et, BJ)
        except Exception:
            continue
        if dt.date() == DAY.date() and dt.hour == hour:
            s.add(str(t.get("inst") or ""))
    return s


bt_h00 = _bt_insts(0)
bt_h01 = _bt_insts(1)
print("\n=== name match ===")
print("H00 live", sorted(live_h00), "BT", sorted(bt_h00), "same", live_h00 == bt_h00)
print(
    "H01 new live",
    sorted(live_h01_new),
    "BT",
    sorted(bt_h01),
    "same",
    live_h01_new == bt_h01,
)

out_path = ROOT / "runs" / "bt_flows" / "F_diag_dl_h00_h01_live_bt.json"
out_path.write_text(
    json.dumps(
        {
            "eq0": EQ0,
            "live": LIVE,
            "bt_h00": sorted(bt_h00),
            "bt_h01": sorted(bt_h01),
            "match_h00": live_h00 == bt_h00,
            "match_h01": live_h01_new == bt_h01,
            "n_enter": out.get("n_enter"),
            "equity_end": out.get("equity_end"),
            "pick_log": out.get("bj01_pick_log"),
            "trades": trades,
        },
        ensure_ascii=False,
        indent=2,
        default=str,
    )
    + "\n",
    encoding="utf-8",
)
print("wrote", out_path, flush=True)
