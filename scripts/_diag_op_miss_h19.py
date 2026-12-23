"""Why BT skipped OP at 2026-10-10 19:00 while live opened it."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import _overnight_ac_opt_loop as ovn  # noqa: E402
import retest_F_live_now as bt  # noqa: E402
from _bt_probe_bj01_sm08L_ablation_oct25_sep26 import FULL  # noqa: E402
from _bt_probe_bj01_strip_ablation import CORE  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
hour = datetime(2026, 10, 10, 19, 0, tzinfo=BJ)
hour_ts = int(hour.timestamp() * 1000)
hour_key = hour.strftime("%Y-%m-%dT%H")
fz_path = ROOT / "runs" / "board_freeze_cache" / f"{hour_key.replace(':', '_')}_1h.json"
live = json.loads(fz_path.read_text(encoding="utf-8"))
rets_live = {str(k): float(v) for k, v in (live.get("rets") or {}).items()}
vols_live = {str(k): float(v) for k, v in (live.get("vols") or {}).items()}
px_live = {
    str(k): float(v)
    for k, v in (live.get("px") or live.get("open_px") or {}).items()
    if float(v or 0) > 0
}
print("=== live freeze shorts ===")
for rr, inst in sorted([(rets_live[i], i) for i in rets_live], key=lambda x: x[0])[:8]:
    print(f"  {inst} rr={rr:.4f} vol={vols_live.get(inst)}")

day0 = hour.replace(hour=0)
keep_ms = int(day0.timestamp() * 1000)
last_ms = hour_ts
print("load panel…", flush=True)
ovn._init(keep_ms - ovn.bt.DAY_MS, last_ms)
maps = ovn._WORKER["maps"]

from _bt_hour_as_open0 import inject_freeze_opens

n_inj = inject_freeze_opens(
    maps, hour_ts, px=px_live, vols=vols_live, freeze_path=None
)
print("injected", n_inj, "(overwrite all)")

board = bt.board_open_nh(
    maps, hour_ts, min_board_vol=2e6, liquid_n=250, rank_h=6
)
rets = dict(board.get("rets") or {})
vols = dict(board.get("vols") or {})
print("BT board n", len(rets), "OP", rets.get("OP-USDT-SWAP"), vols.get("OP-USDT-SWAP"))
print("BT short top:")
for rr, inst in sorted([(float(rets[i]), i) for i in rets], key=lambda x: x[0])[:10]:
    print(f"  {inst} rr={rr:.4f} vol={vols.get(inst)}")

HOUR_MS = 3600_000
max_abs = bt.eff_max_abs_ret(bt.GATES.get("max_abs_ret"))
min_vol = float(bt.GATES.get("min_vol") or 2e6)
print("gates max_abs", max_abs, "min_vol", min_vol)


def hour_open_ret(inst: str, hts: int, nh: int) -> float | None:
    m = maps.get(inst) or {}
    row = m.get(int(hts))
    rowp = m.get(int(hts) - nh * HOUR_MS)
    if not row or not rowp:
        return None
    try:
        o, op = float(row[1]), float(rowp[1])
    except Exception:
        return None
    if o <= 0 or op <= 0:
        return None
    return o / op - 1.0


def nm_ret(inst: str, mins: int = 4) -> float | None:
    rows = load_stored_candles(inst, "1m") or []
    closed = [r for r in rows if int(r[0]) + 60_000 <= hour_ts]
    if len(closed) < mins + 1:
        return None
    a, b = closed[-(mins + 1)], closed[-1]
    oa, cb = float(a[1]), float(b[4])
    if oa <= 0:
        return None
    return cb / oa - 1.0


def adverse_6h_short(inst: str, hts: int) -> float | None:
    m = maps.get(inst) or {}
    row0 = m.get(int(hts))
    if not row0:
        return None
    try:
        o0 = float(row0[1])
    except Exception:
        return None
    if o0 <= 0:
        return None
    # BT adverse_move_6h: look at path before hour — use prior bars hi vs open at hour
    # Match engine: from hour-6h to hour, adverse for short = max high / entry_ref
    worst = 0.0
    for k in range(0, 6):
        row = m.get(int(hts) - k * HOUR_MS)
        if not row:
            continue
        try:
            hi = float(row[2])
        except Exception:
            continue
        if hi > 0:
            worst = max(worst, hi / o0 - 1.0)
    return worst


print("=== short gate walk ===")
for inst in (
    "MAGIC-USDT-SWAP",
    "CAP-USDT-SWAP",
    "OP-USDT-SWAP",
    "FIL-USDT-SWAP",
    "ATOM-USDT-SWAP",
    "MINA-USDT-SWAP",
    "XDP-USDT-SWAP",
):
    rr = rets.get(inst)
    vol = vols.get(inst)
    rs: list[str] = []
    if rr is None:
        print(f"{inst}: not_on_board")
        continue
    ar = abs(float(rr))
    if ar >= max_abs - 1e-15:
        rs.append(f"MAX_ABS {ar:.4f}")
    if float(vol or 0) < min_vol:
        rs.append("MIN_VOL")
    if float(rr) >= 0:
        rs.append("rr>=0")
    if ar < 0.02:
        rs.append("min_abs")
    turn = hour_open_ret(inst, hour_ts, 1)
    rs.append(f"turn1h={turn}")
    if turn is None:
        rs.append("TURN_NONE")
    elif turn >= -1e-15:
        rs.append("TURN_NOT_DOWN")
    m = maps.get(inst) or {}
    rs.append(f"bars={sum(1 for k in range(8) if m.get(hour_ts - k * HOUR_MS))}")
    dd = adverse_6h_short(inst, hour_ts)
    rs.append(f"dd6~{dd}")
    if dd is not None and dd >= 0.10 - 1e-15:
        rs.append("DD6_SKIP")
    ir, br = nm_ret(inst, 4), nm_ret("BTC-USDT-SWAP", 4)
    if ir is not None and br is not None:
        lead = br - ir
        rs.append(f"blag_lead={lead:.4f} skip={lead < -0.003}")
    else:
        rs.append(f"blag_miss ir={ir}")
    print(f"{inst} rr={float(rr):.4f} :: {'; '.join(rs)}")

ov = apply_spec_to_bt_kwargs(dict(ovn.BASE_A), get_spec("off"))
ov.update(CORE)
ov.update(FULL)
ov["bj01_entry_hours"] = (19,)
ov["bj01_rev_entry"] = True
ov["bj01_log_picks"] = True
ov["keep_trades"] = True
ov["eq0"] = 226.8398
ov["eod_flat"] = False
ov["stop_at_min_eq"] = False
end = f"{hour.date() + timedelta(days=1)}"
ovn._win = lambda lab, s=day0.date().isoformat(), e=end: ("h", s, e)  # type: ignore
ovn._WORKER["stamps_all"] = [
    t for t in ovn._WORKER["stamps_all"] if keep_ms <= t <= hour_ts
]
print("=== engine ===", flush=True)
out = ovn._run_one(("hour_as_0", "A", "oct26", ov, "1m"))
print(
    "n_enter",
    out.get("n_enter"),
    "thin_skips",
    out.get("n_skip_bj01_thin"),
    "dd6",
    out.get("n_skip_dd6"),
)
for row in out.get("bj01_pick_log") or []:
    if int(row.get("bj_h") or -1) != 19:
        continue
    print("dominate", row.get("dominate"), "n_cap", row.get("n_cap"), "bugs", row.get("bugs"))
    print("PRE:")
    for p in row.get("pre") or []:
        mark = " <<<" if "OP" in p["inst"] else ""
        print(f"  {p}{mark}")
    print("POST:")
    for p in row.get("post") or []:
        mark = " <<<" if "OP" in p["inst"] else ""
        print(f"  {p}{mark}")
    pre_i = {p["inst"] for p in (row.get("pre") or [])}
    post_i = {p["inst"] for p in (row.get("post") or [])}
    print("thin_dropped", sorted(pre_i - post_i))
    print("OP pre/post", "OP-USDT-SWAP" in pre_i, "OP-USDT-SWAP" in post_i)
