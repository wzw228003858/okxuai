# -*- coding: utf-8 -*-
"""对照 pnut 误杀 vs 种子：mae3/5 时刻、触后最高收复、是否回本。"""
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


def main() -> None:
    d = json.loads((FLOW / "F_probe_bj01_pnut_exit_screen.json").read_text(encoding="utf-8"))
    hits = d["hits"]
    need = [h for h in hits if h["tag"] == "miskill"]
    need += [h for h in hits if "PNUT" in h["inst"] and h["lab"] == "jan25"]
    need += sorted(
        [h for h in hits if h["tag"] == "saved"], key=lambda x: x["hold_m_fire"]
    )[:5]

    ib = IntraBarResolver(
        offline=False,
        keep_from_ms=ovn._ms(ovn._win("jan25")[1]),
        keep_to_ms=ovn._ms(ovn._win("sep26")[2]),
        http_workers=2,
    )
    ib.drop_cache_daily = False

    print(
        "tag lab coin soft mae3 mae5 maxrc@mae3 maxrc@mae5 reclaim peak fire_m base",
        flush=True,
    )
    rows_out = []
    for h in need:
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
            print("MISS", h["lab"], h["inst"], flush=True)
            continue
        et = float(t["entry_ts"])
        xt = float(t["exit_ts"])
        if et < 1e12:
            et *= 1000.0
            xt *= 1000.0
        em = int(et) // MIN * MIN
        ep = float(t["entry_px"])
        by = load(ib, h["inst"], em, int(xt))
        peak = mae = 0.0
        soft_m = mae3_m = mae5_m = None
        max_rc_a3 = max_rc_a5 = -9.0
        reclaim = False
        soft_done = False
        tt = em
        while tt <= int(xt):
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
                soft_done = True
            if soft_done and rc >= -1e-15:
                reclaim = True
            if mae3_m is None and mae >= 0.03 - 1e-15:
                mae3_m = hold
            if mae5_m is None and mae >= 0.05 - 1e-15:
                mae5_m = hold
            if mae3_m is not None:
                max_rc_a3 = max(max_rc_a3, rc)
            if mae5_m is not None:
                max_rc_a5 = max(max_rc_a5, rc)
            tt += MIN
        coin = h["inst"].split("-")[0]
        line = (
            f"{h['tag'][:3]} {h['lab']} {coin:8} soft={soft_m} mae3={mae3_m} "
            f"mae5={mae5_m} maxrc@mae3={max_rc_a3*100:.2f}% "
            f"maxrc@mae5={max_rc_a5*100:.2f}% reclaim={reclaim} "
            f"peak={peak*100:.2f}% fire_m={h['hold_m_fire']} base={h['base_reason']}"
        )
        print(line, flush=True)
        rows_out.append(
            {
                **{k: h[k] for k in ("tag", "lab", "inst", "hold_m_fire", "base_reason")},
                "soft_m": soft_m,
                "mae3_m": mae3_m,
                "mae5_m": mae5_m,
                "max_rc_after_mae3": round(max_rc_a3, 4),
                "max_rc_after_mae5": round(max_rc_a5, 4),
                "reclaim_entry_after_soft": reclaim,
                "peak": round(peak, 4),
            }
        )
    out = FLOW / "F_diag_pnut_miskill_paths.json"
    out.write_text(json.dumps(rows_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", out, flush=True)


if __name__ == "__main__":
    main()
