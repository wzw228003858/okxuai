# -*- coding: utf-8 -*-
"""D reconcile stack, BJ 2026-09-01 → 2026-10-01, vs ledger sm08L September.

Uses ``_bt_book`` (same recommend stack as live reconcile). Does not touch the ledger CSV.
"""
from __future__ import annotations

import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_HOLD_GATE", "1m")
os.environ.setdefault("BT_TRACK", "1m")
os.environ["BT_KEEP_TRADES"] = "0"
os.environ["RECON_KEEP_TRADES"] = "0"
os.environ["RECON_EOD_FLAT"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

import _live_bt_reconcile_flip05 as recmod  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
LEDGER = FLOW / "F_overnight_A_bj01_sm_sm08L_sep26_daily.csv"
OUT_CSV = FLOW / "F_recon_D_sep26_daily.csv"
REC = ROOT / "runs" / "recommend_F_D_bj01_ps60_h1div.json"


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> None:
    t0 = datetime(2026, 9, 1, tzinfo=BJ)
    t1 = datetime(2026, 10, 1, tzinfo=BJ)
    now_ms = _ms(t1) - 1
    hour_ts = (now_ms // recmod.HOUR_MS) * recmod.HOUR_MS
    os.environ["RECON_SIM_T0_MS"] = str(_ms(t0))
    os.environ["RECON_DAILY_PATH"] = str(OUT_CSV)
    os.environ["RECON_DAILY_TAG"] = "recon_sep26"
    if OUT_CSV.exists():
        OUT_CSV.unlink()
    rec = json.loads(REC.read_text(encoding="utf-8"))
    print(
        f"sep window {t0.isoformat()} → {t1.isoformat()} "
        f"t0_ms={_ms(t0)} now_ms={now_ms} hour_ts={hour_ts}",
        flush=True,
    )
    maps = recmod._load_maps()
    seed = {
        "eq0": float(rec.get("seed_equity") or 500),
        "from_now": False,
        "recon_continue": False,
        "seed_source": "sep26_cold_500",
        "eq0_src": "seed_equity",
    }
    out = recmod._bt_book(
        maps,
        hour_ts=int(hour_ts),
        now_ms=int(now_ms),
        rec=rec,
        seed=seed,
        day_flow_sides=[],
        independent=True,
        live_day_start_eq=0.0,
    )
    print(
        "RECON sep "
        f"eq_end={out.get('equity_end')} "
        f"realized={out.get('equity_end_realized')} "
        f"mtm={out.get('equity_end_mtm')} "
        f"enter={out.get('n_enter')} sl={out.get('n_sl')} trail={out.get('n_trail')} "
        f"open={out.get('n_open')} sec={out.get('sec')}",
        flush=True,
    )
    base = {r["日期"]: r for r in _rows(LEDGER)}
    got = {r["日期"]: r for r in _rows(OUT_CSV)} if OUT_CSV.exists() else {}
    days = sorted(set(base) | set(got))
    n_bad = 0
    for d in days:
        b = base.get(d)
        g = got.get(d)
        be = float(b["已实现权益"]) if b else None
        ge = float(g["已实现权益"]) if g else None
        if be is None or ge is None or abs(be - ge) > 0.05:
            n_bad += 1
            print(f"DIFF {d} ledger={be} recon={ge}", flush=True)
    last_b = float(_rows(LEDGER)[-1]["已实现权益"])
    last_g = float(_rows(OUT_CSV)[-1]["已实现权益"]) if OUT_CSV.exists() else None
    print(
        f"END ledger={last_b:.2f} recon={last_g} days={len(days)} diff_days={n_bad}",
        flush=True,
    )


if __name__ == "__main__":
    main()
