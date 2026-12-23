# -*- coding: utf-8 -*-
"""Rescreen aave_exit on wifseed keep_trades with soft8 tighten.

Ablation winner vs prior fire=26/miskill=3: only soft_peak_hold≥8m
→ fire=12 miskill=0 saved=12. dump180/mae12/triple over-cut saves.
Rest unchanged: softpeak≥1%@2h, hold≥4h, peak<3%, rc≤−5%, red,
after first rc≤−1% no reclaim, peak≥3% cancels.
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
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "F_probe_bj01_aave_exit_wifseed_screen_tight.json"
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

# tighten knobs (ablation: soft8 only)
SOFT_PEAK_MIN_HOLD_M = 8
DUMP_MIN_HOLD_M = 0  # off
MAE_BEFORE_DUMP_MAX = 9.0  # off
HOLD_MIN_M = 240
SOFT_WIN_M = 120
SOFT_PEAK_MIN = 0.01
PEAK_CAP = 0.03
DUMP_RC = -0.01
FIRE_RC = -0.05


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


def _bars_until(ib: IntraBarResolver, inst: str, em: int, exit_ms: int) -> dict[int, tuple]:
    t0 = (em // HOUR) * HOUR
    t1 = (int(exit_ms) // HOUR) * HOUR
    by: dict[int, tuple] = {}
    href = t0
    while href <= t1:
        try:
            chunk = ib._hour_rows(inst, "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in chunk:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR
    return by


def first_aave_fire(
    by: dict[int, tuple], entry_px: float, em: int, exit_ms: int
) -> tuple[int | None, float, float, float, dict]:
    peak = mae = 0.0
    soft_ok = False
    soft_peak_hold_m: int | None = None
    dump_ts: int | None = None
    mae_before_dump = 0.0
    reclaim_after_dump = False
    peak_ts: int | None = None
    last_rc = 0.0
    tt = em
    end = int(exit_ms)
    soft_end = em + SOFT_WIN_M * MIN
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0 or got[3] <= 0:
            tt += MIN
            continue
        h, l, c = got[1], got[2], got[3]
        fav = h / entry_px - 1.0
        adv = (entry_px - l) / entry_px
        rc = c / entry_px - 1.0
        last_rc = rc
        if fav > peak:
            peak = fav
            peak_ts = tt
        mae = max(mae, adv)
        hold_m = (tt - em) // MIN + 1

        if peak >= PEAK_CAP - 1e-15:
            return None, peak, mae, last_rc, {"cancel": "peak>=3%"}

        if (
            soft_peak_hold_m is None
            and peak >= SOFT_PEAK_MIN - 1e-15
            and tt <= soft_end
        ):
            soft_peak_hold_m = hold_m
            if soft_peak_hold_m >= SOFT_PEAK_MIN_HOLD_M:
                soft_ok = True

        if dump_ts is None:
            mae_before_dump = mae
            if rc <= DUMP_RC + 1e-15:
                if DUMP_MIN_HOLD_M > 0 and hold_m < DUMP_MIN_HOLD_M:
                    return None, peak, mae, last_rc, {
                        "cancel": "dump_too_early",
                        "dump_hold_m": hold_m,
                    }
                if (
                    MAE_BEFORE_DUMP_MAX < 1.0
                    and mae_before_dump > MAE_BEFORE_DUMP_MAX + 1e-15
                ):
                    return None, peak, mae, last_rc, {
                        "cancel": "mae_before_dump",
                        "mae_before_dump": round(mae_before_dump * 100, 3),
                    }
                dump_ts = tt

        if dump_ts is not None:
            if c >= entry_px - 1e-15:
                reclaim_after_dump = True
            if (
                soft_ok
                and not reclaim_after_dump
                and hold_m >= HOLD_MIN_M
                and peak < PEAK_CAP - 1e-15
                and rc <= FIRE_RC + 1e-15
                and rc < 0
            ):
                return tt, peak, mae, rc, {
                    "soft_ok": soft_ok,
                    "soft_peak_hold_m": soft_peak_hold_m,
                    "dump_started": True,
                    "dump_hold_m": (dump_ts - em) // MIN + 1,
                    "mae_before_dump_pct": round(mae_before_dump * 100, 3),
                    "reclaim_after_dump": False,
                    "peak_bj": bj(peak_ts) if peak_ts else None,
                }
        tt += MIN
    return None, peak, mae, last_rc, {
        "soft_ok": soft_ok,
        "soft_peak_hold_m": soft_peak_hold_m,
        "dump_started": dump_ts is not None,
        "reclaim_after_dump": reclaim_after_dump,
    }


def main() -> None:
    keep_ms = ovn._ms(ovn._win(MONTHS[0])[1])
    last_ms = ovn._ms(ovn._win(MONTHS[-1])[2]) - ovn.bt.HOUR_MS
    ib = IntraBarResolver(
        offline=False,
        keep_from_ms=keep_ms,
        keep_to_ms=last_ms + HOUR,
        http_workers=4,
    )
    ib.drop_cache_daily = False
    by_lab: dict[str, dict] = {}
    hits: list[dict] = []
    n_long = n_hit = n_miskill = n_saved = n_similar = 0

    for lab in MONTHS:
        p = FLOW / f"F_trades_A_bj01_sm_slv06_wifseed_{lab}.json"
        if not p.exists():
            by_lab[lab] = {"error": "missing trades"}
            print(f"{lab}: MISSING", flush=True)
            continue
        rows = json.loads(p.read_text(encoding="utf-8"))
        lab_hit = lab_mis = lab_saved = 0
        for t in rows:
            if str(t.get("side") or "") != "long":
                continue
            n_long += 1
            et = float(t["entry_ts"])
            xt = float(t["exit_ts"])
            if et < 1e12:
                et *= 1000.0
                xt *= 1000.0
            em = int(et) // MIN * MIN
            by = _bars_until(ib, str(t["inst"]), em, int(xt))
            fire_t, peak, mae, rc, meta = first_aave_fire(
                by, float(t["entry_px"]), em, int(xt)
            )
            if fire_t is None:
                continue
            if fire_t + 59_999 >= int(xt):
                continue
            n_hit += 1
            lab_hit += 1
            base_pnl = float(t.get("pnl") or 0)
            base_r = str(t.get("reason") or "")
            if base_pnl > 1e-9:
                tag = "MISKILL"
                n_miskill += 1
                lab_mis += 1
            elif base_pnl < -1e-9:
                tag = "saved_base_loss"
                n_saved += 1
                lab_saved += 1
            else:
                tag = "similar"
                n_similar += 1
            hits.append(
                {
                    "lab": lab,
                    "inst": t.get("inst"),
                    "tag": tag,
                    "entry_bj": t.get("entry_bj"),
                    "base_exit_bj": t.get("exit_bj"),
                    "aave_fire_bj": bj(fire_t + 59_999),
                    "hold_m_at_fire": (fire_t - em) // MIN + 1,
                    "peak_pct": round(peak * 100, 3),
                    "mae_pct": round(mae * 100, 3),
                    "rc_pct": round(rc * 100, 3),
                    "base_reason": base_r,
                    "base_pnl": round(base_pnl, 2),
                    "meta": meta,
                }
            )

        by_lab[lab] = {
            "n_long": sum(1 for t in rows if str(t.get("side") or "") == "long"),
            "n_aave": lab_hit,
            "n_miskill": lab_mis,
            "n_saved_base_loss": lab_saved,
        }
        print(
            f"{lab}: long={by_lab[lab]['n_long']} aave={lab_hit} "
            f"miskill={lab_mis} saved_loss={lab_saved}",
            flush=True,
        )

    miskills = [h for h in hits if h["tag"] == "MISKILL"]
    saved = [h for h in hits if h["tag"] == "saved_base_loss"]
    payload = {
        "note": (
            "2026-10-21 aave_exit TIGHTEN soft8 on wifseed F_trades jan25–sep26. "
            "prior fire=26 miskill=3; add soft_peak_hold≥8m only. "
            "MISKILL=fire before baseline exit and base pnl>0."
        ),
        "rule": [
            "soft peak ≥1% in first 2h",
            f"first reach 1% hold ≥ {SOFT_PEAK_MIN_HOLD_M}m (not early spike)",
            "hold ≥ 4h",
            "peak still < 3%",
            "close rc ≤ −5%",
            "still red",
            "after first rc≤−1%, never reclaim entry",
            "peak ≥3% cancels",
        ],
        "tighten": {
            "soft_peak_min_hold_m": SOFT_PEAK_MIN_HOLD_M,
        },
        "prior_loose": {"n_aave_fire": 26, "n_miskill": 3, "n_saved_base_loss": 23},
        "n_long": n_long,
        "n_aave_fire": n_hit,
        "n_miskill": n_miskill,
        "n_saved_base_loss": n_saved,
        "n_similar": n_similar,
        "by_lab": by_lab,
        "miskills": miskills,
        "saved_base_loss": saved,
        "all_hits": hits,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"TOTAL long={n_long} aave_fire={n_hit} miskill={n_miskill} "
        f"saved_base_loss={n_saved} (prior 26/3/23)",
        flush=True,
    )
    for h in miskills:
        print(
            f"  MISKILL {h['lab']} {h['inst']} "
            f"{h['entry_bj']}->{h['aave_fire_bj']} "
            f"base={h['base_reason']} {h['base_pnl']:+.1f}",
            flush=True,
        )
    keep_seed = [h for h in saved if h["inst"] in ("AAVE-USDT-SWAP", "LINK-USDT-SWAP")]
    for h in keep_seed:
        print(
            f"  KEEP {h['lab']} {h['inst']} fire@{h['aave_fire_bj']} "
            f"base={h['base_reason']} {h['base_pnl']:+.1f}",
            flush=True,
        )
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
