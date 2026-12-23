# -*- coding: utf-8 -*-
"""Offline simulate tighter wif_exit gates on the 8 jan25 legs (+ baseline outcome)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]
from okxuai.history import load_stored_candles  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
_CACHE: dict[str, dict[int, tuple]] = {}


def entry_ms(t) -> int:
    et = float(t.get("entry_ts") or 0)
    if et < 1e12:
        et *= 1000
    return int(et) // 60_000 * 60_000


def load_map(inst: str):
    if inst not in _CACHE:
        by = {}
        for r in load_stored_candles(inst, "1m") or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        _CACHE[inst] = by
    return _CACHE[inst]


def first_fire(
    inst: str,
    entry_px: float,
    em: int,
    *,
    min_hold_m: int,
    mae_thr: float,
    mae60_thr: float,
    peak_cap: float,
    rc_thr: float,
    max_bounce: float | None = None,
    horizon_h: int = 24,
):
    by = load_map(inst)
    peak = mae = mae60 = 0.0
    reclaim = False
    trough = entry_px
    end60 = em + 60 * 60_000
    end = em + horizon_h * 3600_000
    tt = em
    while tt <= end:
        got = by.get(tt)
        if got and got[0] > 0 and got[3] > 0:
            h, l, c = got[1], got[2], got[3]
            fav = h / entry_px - 1.0
            adv = (entry_px - l) / entry_px
            rc = c / entry_px - 1.0
            peak = max(peak, fav)
            mae = max(mae, adv)
            if l < trough:
                trough = l
            bounce = (c - trough) / entry_px
            if tt < end60:
                mae60 = max(mae60, adv)
            if c >= entry_px - 1e-15:
                reclaim = True
            if peak >= peak_cap - 1e-15 or reclaim:
                return None, "dead", peak, mae, mae60, rc
            hold_m = (tt - em) // 60_000 + 1
            bounce_ok = True if max_bounce is None else bounce <= max_bounce + 1e-15
            if (
                hold_m >= min_hold_m
                and peak < peak_cap - 1e-15
                and mae >= mae_thr - 1e-15
                and mae60 >= mae60_thr - 1e-15
                and rc <= rc_thr + 1e-15
                and not reclaim
                and bounce_ok
            ):
                return tt, "fire", peak, mae, mae60, rc
        tt += 60_000
    return None, "nofire", peak, mae, mae60, 0.0


def main() -> None:
    wif = json.loads(
        (FLOW / "F_trades_A_bj01_sm_slv06_wif_jan25.json").read_text(encoding="utf-8")
    )
    base = json.loads(
        (FLOW / "F_trades_A_bj01_sm_slv06_act10p70_jan25.json").read_text(
            encoding="utf-8"
        )
    )
    bix = {(str(t["inst"]), entry_ms(t)): t for t in base}
    legs = [t for t in wif if str(t.get("reason") or "") == "wif_exit"]

    variants = [
        ("cur mae3 hold0", dict(min_hold_m=1, mae_thr=0.03, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.0)),
        ("hold60 mae3", dict(min_hold_m=60, mae_thr=0.03, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.0)),
        ("hold90 mae3", dict(min_hold_m=90, mae_thr=0.03, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.0)),
        ("hold60 mae4", dict(min_hold_m=60, mae_thr=0.04, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.0)),
        ("hold60 mae5", dict(min_hold_m=60, mae_thr=0.05, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.0)),
        ("hold60 mae3 rc-3", dict(min_hold_m=60, mae_thr=0.03, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.03)),
        ("hold120 mae4", dict(min_hold_m=120, mae_thr=0.04, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.0)),
        ("hold60 mae3 m60=3", dict(min_hold_m=60, mae_thr=0.03, mae60_thr=0.03, peak_cap=0.005, rc_thr=-0.0)),
        ("hold60 mae6", dict(min_hold_m=60, mae_thr=0.06, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.0)),
        ("hold60 mae55", dict(min_hold_m=60, mae_thr=0.055, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.0)),
        ("hold60 mae5 bounce1", dict(min_hold_m=60, mae_thr=0.05, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.0, max_bounce=0.01)),
        ("hold60 mae5 bounce05", dict(min_hold_m=60, mae_thr=0.05, mae60_thr=0.02, peak_cap=0.005, rc_thr=-0.0, max_bounce=0.005)),
    ]

    for name, kw in variants:
        print(f"\n=== {name} ===")
        n_fire = n_miskill = n_saved = n_dead = 0
        for t in sorted(legs, key=entry_ms):
            inst = str(t["inst"])
            em = entry_ms(t)
            px = float(t["entry_px"])
            b = bix.get((inst, em))
            tag = (
                "MISKILL"
                if b and float(b.get("pnl") or 0) > 0
                else (
                    "worse"
                    if b and float(t.get("pnl") or 0) + 1 < float(b.get("pnl") or 0)
                    else ("saved" if b else "nomatch")
                )
            )
            ts, st, peak, mae, mae60, rc = first_fire(inst, px, em, **kw)
            bp = f"{b.get('reason')} {float(b.get('pnl') or 0):+.1f}" if b else "-"
            if st == "fire":
                n_fire += 1
                if tag == "MISKILL":
                    n_miskill += 1
                elif tag == "saved":
                    n_saved += 1
                hm = (ts - em) // 60_000 + 1
                print(
                    f"  FIRE {tag:8} {inst:18} @{hm}m peak={peak*100:.2f} "
                    f"mae={mae*100:.2f} rc={rc*100:.2f} | {bp}"
                )
            else:
                if st == "dead":
                    n_dead += 1
                print(
                    f"  {st:4} {tag:8} {inst:18} peak={peak*100:.2f} "
                    f"mae={mae*100:.2f} | {bp}"
                )
        print(
            f"  summary fire={n_fire} miskill_still={n_miskill} "
            f"saved_still={n_saved} dead/nofire_other={8-n_fire}"
        )


if __name__ == "__main__":
    main()
