# -*- coding: utf-8 -*-
"""Screen aixbt_exit on bj01_aave keep_trades (jan25–sep26). No full ledger.

Rule (short only):
  1. peak fav (price down) still < 0.5%
  2. within first 15m, some close adverse >= 1% (price up)
  3. after first adv>=1%, never reclaim entry
  4. current close adverse >= 5%, still red for short
  Cancel if peak fav ever >= 0.5%.
MISKILL = base pnl > 0 (would have cut a winner).
"""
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
OUT = FLOW / "F_probe_bj01_aixbt_exit_aaveseed_screen.json"
TAG = "A_bj01_sm_slv06_aave"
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
PEAK_FAV_CAP = 0.005
ADV_EARLY_WIN_M = 15
ADV_EARLY = 0.01
FIRE_ADV = 0.05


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
) -> tuple[int | None, dict]:
    """Short path. Return (fire_end_ms, meta) or (None, meta)."""
    t0m = (int(em) // MIN) * MIN
    early_end = t0m + ADV_EARLY_WIN_M * MIN
    peak_fav = 0.0
    dump_ts: int | None = None
    reclaim = False
    dead = False
    meta: dict = {}
    tt = t0m
    end = int(exit_ms)
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59_999 < int(em):
            tt += MIN
            continue
        h, l, c = got[1], got[2], got[3]
        fav = (entry - l) / entry
        # adverse for short = price up
        px_rc = c / entry - 1.0
        hold_m = (tt - t0m) // MIN + 1
        if fav > peak_fav:
            peak_fav = fav
        if peak_fav >= PEAK_FAV_CAP - 1e-15:
            dead = True
            meta = {"cancel": "peak_fav>=0.5%", "peak_fav": peak_fav, "hold_m": hold_m}
            return None, meta
        if dump_ts is None and px_rc >= ADV_EARLY - 1e-15 and tt <= early_end:
            dump_ts = int(tt)
            meta["dump_hold_m"] = hold_m
        if dump_ts is not None and c <= entry + 1e-15:
            reclaim = True
        if (
            not dead
            and dump_ts is not None
            and not reclaim
            and peak_fav < PEAK_FAV_CAP - 1e-15
            and px_rc >= FIRE_ADV - 1e-15
        ):
            meta.update(
                {
                    "fire_hold_m": hold_m,
                    "peak_fav": peak_fav,
                    "px_rc": px_rc,
                    "dump_hold_m": meta.get("dump_hold_m"),
                    "reclaim": reclaim,
                }
            )
            return tt + 59_999, meta
        tt += MIN
    meta.update(
        {
            "peak_fav": peak_fav,
            "dump": dump_ts is not None,
            "reclaim": reclaim,
            "dead": dead,
        }
    )
    return None, meta


def main() -> None:
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    fires: list[dict] = []
    miskills: list[dict] = []
    saves: list[dict] = []
    n_short = 0
    by_lab: dict[str, dict] = {}

    for lab in MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if not p.exists():
            print(f"MISS {lab}", flush=True)
            continue
        trades = json.loads(p.read_text(encoding="utf-8"))
        lab_fire = lab_mis = lab_save = 0
        lab_short = 0
        for t in trades:
            if str(t.get("side")) != "short":
                continue
            lab_short += 1
            n_short += 1
            inst = str(t["inst"])
            entry = float(t["entry_px"])
            em = int(t["entry_ts"]) if t.get("entry_ts") else bj_ms(str(t["entry_bj"]))
            exit_ms = (
                int(t["exit_ts"]) if t.get("exit_ts") else bj_ms(str(t["exit_bj"]))
            )
            by = bars(ib, inst, em, exit_ms)
            fire, meta = first_fire(by, entry, em, exit_ms)
            if fire is None:
                continue
            pnl = float(t.get("pnl") or 0)
            reason = str(t.get("reason") or "")
            tag = "miskill" if pnl > 0 else "saved_base_loss"
            row = {
                "lab": lab,
                "inst": inst,
                "sym": inst.split("-")[0],
                "entry_bj": t.get("entry_bj"),
                "exit_bj": t.get("exit_bj"),
                "aixbt_fire_bj": bj(fire),
                "base_reason": reason,
                "base_pnl": round(pnl, 2),
                "tag": tag,
                "peak_fav_pct": round(float(meta.get("peak_fav") or 0) * 100, 3),
                "dump_hold_m": meta.get("dump_hold_m"),
                "fire_hold_m": meta.get("fire_hold_m"),
                "px_rc_pct": round(float(meta.get("px_rc") or 0) * 100, 3),
            }
            fires.append(row)
            lab_fire += 1
            if tag == "miskill":
                miskills.append(row)
                lab_mis += 1
            else:
                saves.append(row)
                lab_save += 1
            print(
                f"{lab} {row['sym']:8} dump@{row['dump_hold_m']}m "
                f"fire={row['aixbt_fire_bj'][11:]} base={reason:16} "
                f"pnl={pnl:+.1f} {tag}",
                flush=True,
            )
        by_lab[lab] = {
            "n_short": lab_short,
            "n_aixbt": lab_fire,
            "n_miskill": lab_mis,
            "n_saved_base_loss": lab_save,
        }

    out = {
        "note": (
            "2026-10-22 aixbt_exit screen on aave keep_trades jan25–sep26. "
            "short: peak_fav<0.5% + adv>=1%@15m + no reclaim + close adv>=5%."
        ),
        "rule": [
            "short only",
            "peak fav (price down) < 0.5% (else cancel)",
            "within first 15m, close adverse >= 1%",
            "after first adv>=1%, never reclaim entry",
            "close adverse >= 5%, still losing",
        ],
        "n_short": n_short,
        "n_aixbt_fire": len(fires),
        "n_miskill": len(miskills),
        "n_saved_base_loss": len(saves),
        "by_lab": by_lab,
        "miskills": miskills,
        "all_hits": fires,
        "seed_kept": any(
            h["sym"] == "AIXBT" and str(h["entry_bj"]).startswith("2025-01-11")
            for h in fires
        ),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("---", flush=True)
    print(
        f"short={n_short} fire={len(fires)} miskill={len(miskills)} "
        f"saved={len(saves)} seed_AIXBT={out['seed_kept']} -> {OUT.name}",
        flush=True,
    )
    for m in miskills:
        print(
            f"  MISKILL {m['lab']} {m['sym']} pnl={m['base_pnl']} "
            f"base={m['base_reason']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
