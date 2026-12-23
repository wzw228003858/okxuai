# -*- coding: utf-8 -*-
"""Post soft8-BT-fix: miskill rescreen on wifseed keep_trades (BT-parity clock)."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_aave_miskill_postfix.json"
MONTHS = [
    "jan25",
    "feb25",
    "mar25",
    "apr25",
    "may25",
    "jun25",
    "jul25",
    "aug25",
    "sep25",
    "oct25",
    "nov25",
    "dec25",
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
HOUR = 3_600_000
MIN = 60_000


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp() * 1000
    )


def bars(ib: IntraBarResolver, inst: str, em: int, exit_ms: int) -> dict[int, tuple]:
    by: dict[int, tuple] = {}
    href = (em // HOUR) * HOUR
    t1 = (int(exit_ms) // HOUR) * HOUR
    while href <= t1:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR
    return by


def first_fire(
    by: dict[int, tuple], entry: float, em: int, exit_ms: int
) -> tuple[int | None, int | None, float, float | None]:
    """BT-parity: aave_t0m minute floor; aave_path_peak from 0 (not leg.peak_ret)."""
    aave_t0m = (int(em) // MIN) * MIN
    soft_end = aave_t0m + 120 * MIN
    path_peak = 0.0
    soft_hold: int | None = None
    soft_ok = False
    dump_ts: int | None = None
    reclaim = False
    dead = False
    tt = aave_t0m
    end = int(exit_ms)
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59_999 < int(em):
            tt += MIN
            continue
        h, _l, c = got[1], got[2], got[3]
        fav = h / entry - 1.0
        rc = c / entry - 1.0
        hold_m = (tt - aave_t0m) // MIN + 1
        if fav > path_peak:
            path_peak = fav
        if path_peak >= 0.03 - 1e-15:
            dead = True
        if soft_hold is None and path_peak >= 0.01 - 1e-15 and tt <= soft_end:
            soft_hold = hold_m
            soft_ok = soft_hold >= 8
        if dump_ts is None and rc <= -0.01 + 1e-15:
            dump_ts = tt
        if dump_ts is not None and c >= entry - 1e-15:
            reclaim = True
        if (
            not dead
            and soft_ok
            and dump_ts is not None
            and not reclaim
            and hold_m >= 240
            and path_peak < 0.03 - 1e-15
            and rc <= -0.05 + 1e-15
            and rc < 0
        ):
            return tt + 59_999, soft_hold, path_peak, rc
        tt += MIN
    return None, soft_hold, path_peak, None


def main() -> None:
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    fires: list[dict] = []
    miskills: list[dict] = []
    saves: list[dict] = []
    for lab in MONTHS:
        p = FLOW / f"F_trades_A_bj01_sm_slv06_wifseed_{lab}.json"
        if not p.exists():
            print(f"MISS {lab}", flush=True)
            continue
        trades = json.loads(p.read_text(encoding="utf-8"))
        for t in trades:
            if str(t.get("side")) != "long":
                continue
            inst = str(t["inst"])
            entry = float(t["entry_px"])
            em = int(t["entry_ts"]) if t.get("entry_ts") else bj_ms(str(t["entry_bj"]))
            exit_ms = (
                int(t["exit_ts"]) if t.get("exit_ts") else bj_ms(str(t["exit_bj"]))
            )
            by = bars(ib, inst, em, exit_ms)
            fire, soft_h, peak, rc = first_fire(by, entry, em, exit_ms)
            if fire is None or rc is None:
                continue
            pnl = float(t.get("pnl") or 0)
            reason = str(t.get("reason") or "")
            tag = "miskill" if pnl > 0 else "saved_base_loss"
            row = {
                "lab": lab,
                "inst": inst.split("-")[0],
                "entry_bj": t.get("entry_bj"),
                "aave_fire_bj": bj(fire),
                "base_exit_bj": t.get("exit_bj"),
                "base_reason": reason,
                "base_pnl": round(pnl, 2),
                "soft_hold_m": soft_h,
                "peak_pct": round(peak * 100, 2),
                "rc_pct": round(rc * 100, 3),
                "tag": tag,
            }
            fires.append(row)
            (miskills if tag == "miskill" else saves).append(row)
            print(
                f"{lab} {row['inst']:6} soft={soft_h} "
                f"fire={row['aave_fire_bj'][11:]} "
                f"base={reason:16} pnl={pnl:+.1f} {tag}",
                flush=True,
            )

    out = {
        "note": (
            "2026-10-22 post soft8 BT-parity rescreen on wifseed keep_trades "
            "(aave_path_peak from 0, t0m minute floor). MISKILL=base pnl>0."
        ),
        "n_fire": len(fires),
        "n_miskill": len(miskills),
        "n_saved": len(saves),
        "miskills": miskills,
        "saves": saves,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("---", flush=True)
    print(
        f"fire={len(fires)} miskill={len(miskills)} saved={len(saves)} -> {OUT.name}",
        flush=True,
    )
    for m in miskills:
        print("MISKILL", m, flush=True)


if __name__ == "__main__":
    main()
