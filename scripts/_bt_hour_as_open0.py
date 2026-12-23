# -*- coding: utf-8 -*-
"""整点对账：用现网 D recommend 设置，在 BT 里模拟开一波（不动实盘进程）。

验收（用户 2026-10-10）：模拟开出的单 = 实盘**若该小时能开**时真实会开的单
（同 recommend、同冻榜 t59、空仓复利波）。实盘进程仍只 0/1 真下单。

- 栈 = 当前 ``recommend_F_D_*.json``（改完实盘设置后下次对账自动吃到）
- 冻榜 open 全量覆盖注入；不改台账 / 不重启 live / 不用 ``D_SIM_ORDER_HOUR``
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import _overnight_ac_opt_loop as ovn  # noqa: E402
from _live_bt_reconcile_flip05 import BOOK_REC, _full_ac_stack_kwargs  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

BJ = timezone(timedelta(hours=8))
FREEZE_DIR = ROOT / "runs" / "board_freeze_cache"
REC_D = ROOT / "runs" / BOOK_REC["D"]
LIVE_LOG = ROOT / "runs" / "live_board_D.log"
# Flush thread itself stops at 600s. Wait a little past that, then start anyway.
_FLUSH_WAIT_SEC = 720


def _hour_1h_flush_ts(hour_bj: datetime) -> datetime | None:
    """Log time of this hour's finished 1H tip flush, if the line is already there."""
    hour_bj = hour_bj.astimezone(BJ).replace(minute=0, second=0, microsecond=0)
    end = hour_bj + timedelta(hours=1)
    if not LIVE_LOG.is_file():
        return None
    try:
        size = LIVE_LOG.stat().st_size
        with LIVE_LOG.open("rb") as f:
            if size > 400_000:
                f.seek(size - 400_000)
            raw = f.read()
    except OSError:
        return None
    found: datetime | None = None
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if "1H tip flush after order" not in line:
            continue
        try:
            ts = datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S,%f").replace(tzinfo=BJ)
        except ValueError:
            continue
        if hour_bj <= ts < end:
            found = ts
    return found


def wait_1h_flush(hour_bj: datetime) -> None:
    """Do not read the 1H panel until this hour's post-order flush has finished.

    The :02 recon used to load disk while the flush was still walking files, so
    the backtest saw a partial book and disagreed with the live plan.
    """
    hour_bj = hour_bj.astimezone(BJ).replace(minute=0, second=0, microsecond=0)
    deadline = hour_bj.timestamp() + _FLUSH_WAIT_SEC
    seen = _hour_1h_flush_ts(hour_bj)
    if seen is not None:
        print(f"1H flush already done at {seen.strftime('%H:%M:%S')}", flush=True)
        return
    if time.time() >= deadline:
        print(
            f"WARN no 1H flush line for {hour_bj.strftime('%Y-%m-%d %H:%M')} "
            "— past wait window, loading disk as-is",
            flush=True,
        )
        return
    print(
        f"wait 1H flush for {hour_bj.strftime('%H:%M')} before panel load",
        flush=True,
    )
    while time.time() < deadline:
        seen = _hour_1h_flush_ts(hour_bj)
        if seen is not None:
            print(f"1H flush done at {seen.strftime('%H:%M:%S')}", flush=True)
            time.sleep(1.0)
            return
        time.sleep(5.0)
    print(
        f"WARN 1H flush not seen within {_FLUSH_WAIT_SEC}s of "
        f"{hour_bj.strftime('%H:%M')} — loading disk as-is",
        flush=True,
    )


def inject_freeze_opens(
    maps: dict,
    hour_ts: int,
    *,
    px: dict[str, float] | None = None,
    vols: dict[str, float] | None = None,
    freeze_path: Path | None = None,
) -> int:
    """Overwrite maps[inst][hour_ts] open with live freeze px (t59).

    Hard rule for live↔BT hour recon (2026-10-10): **never** skip when the bar
    already exists. Always set open for every freeze name.
    """
    if px is None:
        if freeze_path is None:
            raise ValueError("px or freeze_path required")
        fr = json.loads(Path(freeze_path).read_text(encoding="utf-8"))
        px = {
            str(k): float(v)
            for k, v in (fr.get("px") or fr.get("open_px") or {}).items()
            if float(v or 0) > 0
        }
        if vols is None:
            vols = {
                str(k): float(v)
                for k, v in (fr.get("vols") or {}).items()
                if float(v or 0) > 0
            }
    vols = vols or {}
    n = 0
    for inst, o in px.items():
        try:
            o_f = float(o)
        except Exception:
            continue
        if o_f <= 0:
            continue
        m = maps.setdefault(str(inst), {})
        prev = m.get(int(hour_ts))
        if isinstance(prev, (list, tuple)) and len(prev) >= 5:
            row = list(prev)
            row[0] = int(hour_ts) if not isinstance(row[0], str) else str(hour_ts)
            if isinstance(prev[1], str):
                row[1] = str(o_f)
            else:
                row[1] = o_f
            m[int(hour_ts)] = row
        else:
            vol = float(vols.get(str(inst)) or 0)
            m[int(hour_ts)] = [
                int(hour_ts),
                o_f,
                o_f,
                o_f,
                o_f,
                0,
                0,
                vol,
                1,
            ]
        n += 1
    return n


def freeze_path_for_hour(hour_bj: datetime) -> Path:
    hk = hour_bj.astimezone(BJ).strftime("%Y-%m-%dT%H").replace(":", "_")
    return FREEZE_DIR / f"{hk}_1h.json"


def _ov_from_live_recommend(hour: int, eq0: float) -> dict:
    """BT kwargs = live D recommend stack; only this hour is an entry hour."""
    rec = json.loads(REC_D.read_text(encoding="utf-8"))
    # major_up off (D bj01); then overlay full recommend stack
    ov = apply_spec_to_bt_kwargs({}, get_spec("off"))
    ov.update(_full_ac_stack_kwargs(rec))
    # Recon: treat the target clock hour as the only bj01 entry hour
    ov["bj01_entry_hours"] = (int(hour) % 24,)
    ov["bj01_rev_entry"] = True
    ov["eod_flat"] = False
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    ov["bj01_log_picks"] = True
    ov["eq0"] = float(eq0)
    return ov


def run_hour(hour_bj: datetime, eq0: float) -> dict:
    hour_bj = hour_bj.astimezone(BJ).replace(minute=0, second=0, microsecond=0)
    wait_1h_flush(hour_bj)
    day0 = hour_bj.replace(hour=0)
    keep_ms = int(day0.timestamp() * 1000)
    last_ms = int(hour_bj.timestamp() * 1000)
    if "maps" not in ovn._WORKER:
        print(f"load panel {day0} .. {hour_bj}", flush=True)
        ovn._init(keep_ms - ovn.bt.DAY_MS, last_ms)
    maps = ovn._WORKER["maps"]
    stamps = [t for t in ovn._WORKER["stamps_all"] if keep_ms <= t <= last_ms]
    if not stamps:
        return {"error": "no stamps", "hour": hour_bj.strftime("%Y-%m-%d %H:%M")}
    fp = freeze_path_for_hour(hour_bj)
    if fp.is_file():
        n_inj = inject_freeze_opens(maps, last_ms, freeze_path=fp)
        print(f"inject freeze opens {fp.name} n={n_inj} (overwrite all)", flush=True)
    else:
        print(f"WARN no freeze cache {fp.name} — tip opens may drift", flush=True)
    ov = _ov_from_live_recommend(hour_bj.hour, eq0)
    print(
        f"recon sim stack={REC_D.name} entry_hour={hour_bj.hour} "
        f"thin={ov.get('bj01_thin_mode')} blag={ov.get('entry_btc_lag_skip')}/"
        f"{ov.get('entry_btc_lag_min')} sm={ov.get('shallow_mae_thr')}",
        flush=True,
    )
    end = f"{hour_bj.date() + timedelta(days=1)}"
    ovn._win = lambda lab, s=day0.date().isoformat(), e=end: ("h", s, e)  # type: ignore
    job = ("hour_as_0", "A", "oct08", ov, "1m")
    out = ovn._run_one(job)
    picks = out.get("bj01_pick_log") or []
    for row in picks:
        if int(row.get("bj_h") or -1) != int(hour_bj.hour):
            continue
        print(
            f"PICK h={row.get('bj_h')} side={row.get('dominate')} n_cap={row.get('n_cap')}",
            flush=True,
        )
        for p in row.get("post") or []:
            print(
                f"  {p.get('side')} {p.get('inst')} rr={p.get('rr')}",
                flush=True,
            )
    print(
        f"n_enter={out.get('n_enter')} eq_end={out.get('equity_end')}",
        flush=True,
    )
    return out


def _eq0_from_live_leader() -> float:
    """Prefer D_czd latest equity; fallback 500."""
    for aid in ("D_czd", "D_dl", "D_wzwzh"):
        p = ROOT / "runs" / "accounts" / aid / "live_board_crush_latest.json"
        if not p.is_file():
            continue
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
            eq = float(j.get("equity") or j.get("eq") or 0)
            if eq > 0:
                return eq
        except Exception:
            continue
    return 500.0


if __name__ == "__main__":
    if len(sys.argv) >= 2:
        hour = datetime.strptime(sys.argv[1], "%Y-%m-%dT%H").replace(tzinfo=BJ)
    else:
        hour = datetime(2026, 10, 8, 10, 0, tzinfo=BJ)
    if len(sys.argv) >= 3:
        eq0 = float(sys.argv[2])
    else:
        eq0 = _eq0_from_live_leader()
    print(
        f"recon sim = live-if-could-open | {hour} eq0={eq0} rec={REC_D.name}",
        flush=True,
    )
    run_hour(hour, eq0)
