# -*- coding: utf-8 -*-
"""开火前可知特征：种子 vs 误杀（禁前视）。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
import _overnight_ac_opt_loop as ovn  # noqa: E402
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_aave"
HOUR, MIN = 3_600_000, 60_000


def load(ib, inst: str, t0: int, t1: int) -> dict[int, tuple]:
    by: dict[int, tuple] = {}
    href = (t0 // HOUR) * HOUR
    while href <= t1:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR
    return by


def feats(by, ep, em, fire_t):
    peak = mae = 0.0
    soft_m = mae3_m = mae5_m = None
    max_rc_after_mae3 = -9.0
    min_rc_after_mae3 = 9.0
    ease_after_mae3 = False  # close back to > -2% after mae3
    rebreak_mae5_after_ease = False
    eased = False
    tt = em
    while tt <= fire_t:
        got = by.get(tt)
        if not got:
            tt += MIN
            continue
        _o, hi, lo, c = got
        if hi <= 0 or lo <= 0 or c <= 0:
            tt += MIN
            continue
        fav = hi / ep - 1.0
        adv = (ep - lo) / ep
        rc = c / ep - 1.0
        hold = (tt - em) // MIN + 1
        peak = max(peak, fav)
        mae = max(mae, adv)
        if soft_m is None and peak >= 0.01 - 1e-15:
            soft_m = hold
        if mae3_m is None and mae >= 0.03 - 1e-15:
            mae3_m = hold
        if mae3_m is not None:
            max_rc_after_mae3 = max(max_rc_after_mae3, rc)
            min_rc_after_mae3 = min(min_rc_after_mae3, rc)
            if rc > -0.02 + 1e-15:
                ease_after_mae3 = True
                eased = True
        if mae5_m is None and mae >= 0.05 - 1e-15:
            mae5_m = hold
            if eased:
                rebreak_mae5_after_ease = True
        tt += MIN
    grind_mae3_to_5 = None
    if mae3_m is not None and mae5_m is not None:
        grind_mae3_to_5 = mae5_m - mae3_m
    return {
        "soft_m": soft_m,
        "mae3_m": mae3_m,
        "mae5_m": mae5_m,
        "grind_mae3_to_5": grind_mae3_to_5,
        "max_rc_after_mae3_prefire": round(max_rc_after_mae3, 4),
        "min_rc_after_mae3_prefire": round(min_rc_after_mae3, 4),
        "ease_gt_m2_after_mae3": ease_after_mae3,
        "rebreak_mae5_after_ease": rebreak_mae5_after_ease,
        "peak_prefire": round(peak, 4),
        "mae_prefire": round(mae, 4),
        "hold_fire": (fire_t - em) // MIN + 1,
    }


def main() -> None:
    d = json.loads((FLOW / "F_probe_bj01_pnut_exit_screen.json").read_text(encoding="utf-8"))
    hits = [h for h in d["hits"] if h["tag"] in ("miskill", "saved")]
    ib = IntraBarResolver(
        offline=False,
        keep_from_ms=ovn._ms(ovn._win("jan25")[1]),
        keep_to_ms=ovn._ms(ovn._win("sep26")[2]),
        http_workers=4,
    )
    ib.drop_cache_daily = False

    out_rows = []
    for h in hits:
        p = FLOW / f"F_trades_{TAG}_{h['lab']}.json"
        rows = json.loads(p.read_text(encoding="utf-8"))
        t = None
        for r in rows:
            if r.get("inst") == h["inst"] and str(r.get("entry_bj", "")).startswith(
                h["entry_bj"][:16]
            ):
                t = r
                break
        if not t:
            continue
        et = float(t["entry_ts"])
        xt = float(t["exit_ts"])
        if et < 1e12:
            et *= 1000.0
            xt *= 1000.0
        em = int(et) // MIN * MIN
        # fire minute from fire_bj
        from datetime import datetime, timedelta, timezone

        BJ = timezone(timedelta(hours=8))
        fire_dt = datetime.strptime(h["fire_bj"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
        fire_t = int(fire_dt.timestamp() * 1000) // MIN * MIN
        by = load(ib, h["inst"], em, int(xt))
        f = feats(by, float(t["entry_px"]), em, fire_t)
        f.update(
            {
                "tag": h["tag"],
                "lab": h["lab"],
                "inst": h["inst"],
                "base_reason": h["base_reason"],
                "delta": h["delta"],
            }
        )
        out_rows.append(f)

    mis = [r for r in out_rows if r["tag"] == "miskill"]
    sav = [r for r in out_rows if r["tag"] == "saved"]
    seed = [
        r
        for r in out_rows
        if "PNUT" in r["inst"] and r["lab"] == "jan25" and r.get("soft_m") == 6
    ]

    def bucket(xs, pred, name):
        n = sum(1 for x in xs if pred(x))
        print(f"  {name}: {n}/{len(xs)}", flush=True)

    print("=== seed prefire ===", flush=True)
    for s in seed:
        print(json.dumps(s, ensure_ascii=False), flush=True)

    print("=== filters on miskill / saved ===", flush=True)
    for name, pred in [
        ("grind_mae3_to_5>=120", lambda x: (x["grind_mae3_to_5"] or 0) >= 120),
        ("grind_mae3_to_5>=180", lambda x: (x["grind_mae3_to_5"] or 0) >= 180),
        ("grind_mae3_to_5>=240", lambda x: (x["grind_mae3_to_5"] or 0) >= 240),
        ("mae5_m>=480", lambda x: (x["mae5_m"] or 0) >= 480),
        ("mae5_m>=600", lambda x: (x["mae5_m"] or 0) >= 600),
        ("mae5_m>=700", lambda x: (x["mae5_m"] or 0) >= 700),
        ("ease_then_rebreak", lambda x: x["rebreak_mae5_after_ease"]),
        ("ease+grind180", lambda x: x["rebreak_mae5_after_ease"] and (x["grind_mae3_to_5"] or 0) >= 180),
        ("ease+mae5>=480", lambda x: x["rebreak_mae5_after_ease"] and (x["mae5_m"] or 0) >= 480),
        ("ease+mae5>=600", lambda x: x["rebreak_mae5_after_ease"] and (x["mae5_m"] or 0) >= 600),
        ("hold_fire>=480", lambda x: x["hold_fire"] >= 480),
        ("hold_fire>=600", lambda x: x["hold_fire"] >= 600),
        ("max_rc_a3_pre<=0", lambda x: x["max_rc_after_mae3_prefire"] <= 0),
        ("max_rc_a3_pre<=0.01", lambda x: x["max_rc_after_mae3_prefire"] <= 0.01),
    ]:
        print(name, flush=True)
        bucket(mis, pred, "mis keep")
        bucket(sav, pred, "sav keep")
        if seed:
            print(f"  seed ok={pred(seed[0])}", flush=True)

    out = FLOW / "F_diag_pnut_prefire_features.json"
    out.write_text(json.dumps(out_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", out, flush=True)


if __name__ == "__main__":
    main()
