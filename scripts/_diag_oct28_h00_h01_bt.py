# -*- coding: utf-8 -*-
"""2026-10-28 BJ H00/H01 BT opens vs live (current D stack)."""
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
DAY = datetime(2026, 10, 28, 0, 0, tzinfo=BJ)
EQ0 = 500.0
LIVE = {
    "h00": [("LONG", "SOXL-USDT-SWAP"), ("SHORT", "AKE-USDT-SWAP")],
    "h01": [("LONG", "SOXL-USDT-SWAP"), ("LONG", "PEPE-USDT-SWAP"), ("LONG", "ZEC-USDT-SWAP")],
    "h01_wzwzh": "skip (h0 long SL → bj01_skip_h1)",
}

REC = json.loads(
    (ROOT / "runs" / "recommend_F_D_bj01_ps60_h1div.json").read_text(encoding="utf-8")
)

t0 = DAY - timedelta(days=1)
t1 = DAY + timedelta(hours=4)
keep_ms = int(t0.timestamp() * 1000)
last_ms = int(t1.timestamp() * 1000)
print("load panel…", flush=True)
os.environ.pop("BT_SKIP_UNIVERSE_SYNC", None)
ovn._init(keep_ms - ovn.bt.DAY_MS, last_ms)

ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
ov.update(CORE)
ov.update(FULL)
for k in (
    "vh_exit",
    "park4_exit",
    "fade3_exit",
    "act10_exit",
    "wif_exit",
    "aave_exit",
    "aixbt_exit",
    "pnut_exit",
    "fart_exit",
    "bera_exit",
    "cap_exit",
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
    "bj01_skip_h1_after_h0_long_div",
    "skip_dd_6h",
    "skip_dd_6h_long",
    "div_exit_min_hold_sec",
    "shallow_mae_thr",
    "shallow_mae_peak_cap",
    "shallow_mae_long_only",
):
    if k in REC:
        ov[k] = REC[k]
# also live_cfg / top-level
for src in (REC, REC.get("live_cfg") or {}, REC.get("bt_cfg") or {}):
    for k, v in src.items():
        if k.endswith("_exit") or k.startswith("ct_shape_") or k.startswith("bj01_"):
            if k not in ov or ov.get(k) is None:
                ov[k] = v
        if k in (
            "bj01_skip_h1_after_h0_long_div",
            "pnut_exit",
            "fart_exit",
            "bera_exit",
            "cap_exit",
        ):
            ov[k] = v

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
ov["bj01_skip_h1_after_h0_long_div"] = True
ov["pnut_exit"] = True
ov["fart_exit"] = True
ov["bera_exit"] = True
ov["cap_exit"] = True

end = (DAY + timedelta(days=1)).date().isoformat()
start = (DAY - timedelta(days=1)).date().isoformat()
ovn._win = lambda lab, s=start, e=end: ("oct28", s, e)  # type: ignore
h03 = int((DAY + timedelta(hours=3)).timestamp() * 1000)
st_all = list(ovn._WORKER.get("stamps_all") or [])
ovn._WORKER["stamps_all"] = [t for t in st_all if keep_ms <= t <= h03]
print(
    "stamps",
    len(ovn._WORKER["stamps_all"]),
    "first",
    datetime.fromtimestamp(ovn._WORKER["stamps_all"][0] / 1000, BJ)
    if ovn._WORKER["stamps_all"]
    else None,
    "last",
    datetime.fromtimestamp(ovn._WORKER["stamps_all"][-1] / 1000, BJ)
    if ovn._WORKER["stamps_all"]
    else None,
    "skip_h1=",
    ov.get("bj01_skip_h1_after_h0_long_div"),
    flush=True,
)
print("=== engine ===", flush=True)
out = ovn._run_one(("oct28_h00h01", "D", "oct26", ov, "1m"))

tp = ROOT / "runs" / "bt_flows" / "F_trades_oct28_h00h01_oct26.json"
trades = []
if tp.exists():
    trades = json.loads(tp.read_text(encoding="utf-8"))
elif out.get("trades"):
    trades = list(out.get("trades") or [])
else:
    for p in (ROOT / "runs" / "bt_flows").glob("F_trades_oct28*.json"):
        trades = json.loads(p.read_text(encoding="utf-8"))
        print("trades file", p.name, flush=True)
        break

print(
    "eq_end",
    out.get("equity_end"),
    "n_enter",
    out.get("n_enter"),
    "n_sl",
    out.get("n_sl"),
    "n_trail",
    out.get("n_trail"),
    "n_trades",
    len(trades),
    "n_h1div_skip",
    out.get("n_bj01_skip_h1") or out.get("n_skip_h1"),
    flush=True,
)

# pick log
for row in out.get("bj01_pick_log") or []:
    hts = int(row.get("hour_ts") or row.get("ts") or 0)
    if not hts:
        continue
    dt = datetime.fromtimestamp(hts / 1000, BJ)
    if dt.date() != DAY.date() or dt.hour not in (0, 1):
        continue
    print(
        f"\n=== BT picks H{dt.hour:02d} dominate={row.get('dominate')} "
        f"n_cap={row.get('n_cap')} skip={row.get('skip') or row.get('reason')} ==="
    )
    for p in row.get("post") or row.get("picks") or []:
        print(" ", p)

print("\n=== BT trades enter H00/H01 (all day path) ===")
day_trades = []
for t in trades:
    et = t.get("entry_ts") or t.get("opened_ts") or t.get("t_entry") or 0
    try:
        et = float(et)
        if et > 1e12:
            et = et / 1000.0
        dt = datetime.fromtimestamp(et, BJ)
    except Exception:
        continue
    if dt.date() != DAY.date():
        continue
    day_trades.append((dt, t))
    if dt.hour not in (0, 1):
        continue
    print(
        f"  H{dt.hour:02d} {t.get('side')} {t.get('inst')} "
        f"entry={t.get('entry') or t.get('o')} "
        f"exit={t.get('reason')} pnl={t.get('pnl')} "
        f"exit_ts={t.get('exit_ts') or t.get('closed_ts')}"
    )

print("\n=== all Oct28 trades (exit timing for skip-h1) ===")
for dt, t in sorted(day_trades, key=lambda x: x[0]):
    xt = t.get("exit_ts") or t.get("closed_ts") or 0
    try:
        xt = float(xt)
        if xt > 1e12:
            xt = xt / 1000.0
        xdt = datetime.fromtimestamp(xt, BJ) if xt else None
    except Exception:
        xdt = None
    print(
        f"  in={dt.strftime('%H:%M')} out={xdt.strftime('%H:%M') if xdt else '?'} "
        f"{t.get('side')} {t.get('inst')} reason={t.get('reason')} pnl={t.get('pnl')}"
    )


def _bt_insts(hour: int) -> list[tuple[str, str]]:
    out_l: list[tuple[str, str]] = []
    for dt, t in day_trades:
        if dt.hour == hour:
            out_l.append((str(t.get("side") or ""), str(t.get("inst") or "")))
    return out_l


bt_h00 = _bt_insts(0)
bt_h01 = _bt_insts(1)
print("\n=== LIVE vs BT names ===")
print("H00 live", LIVE["h00"])
print("H00 BT  ", bt_h00)
print("H01 live (4 acct, not wzw)", LIVE["h01"])
print("H01 BT  ", bt_h01)
print("wzw H01", LIVE["h01_wzwzh"])

out_path = ROOT / "runs" / "bt_flows" / "F_diag_oct28_h00_h01_bt.json"
out_path.write_text(
    json.dumps(
        {
            "eq0": EQ0,
            "live": LIVE,
            "bt_h00": bt_h00,
            "bt_h01": bt_h01,
            "n_enter": out.get("n_enter"),
            "equity_end": out.get("equity_end"),
            "n_sl": out.get("n_sl"),
            "n_trail": out.get("n_trail"),
            "trades": trades,
            "engine": {k: out.get(k) for k in ("equity_end", "n_enter", "n_sl", "n_trail", "error")},
        },
        ensure_ascii=False,
        indent=2,
        default=str,
    )
    + "\n",
    encoding="utf-8",
)
print("wrote", out_path, flush=True)
