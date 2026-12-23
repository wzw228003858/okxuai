# -*- coding: utf-8 -*-
"""Pick grind gap after first mae3 — seed-aligned; score on act10path hits."""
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

FLOW = ROOT / "runs" / "bt_flows"
HOUR = 3_600_000
MIN = 60_000
BJ = timezone(timedelta(hours=8))
HITS = json.loads(
    (FLOW / "F_probe_bj01_wif_exit_act10path_screen.json").read_text(encoding="utf-8")
)["all_hits"]


def load_trade(lab, inst, entry_bj):
    rows = json.loads(
        (FLOW / f"F_trades_A_bj01_sm_slv06_act10p70_{lab}.json").read_text(
            encoding="utf-8"
        )
    )
    return next(
        x for x in rows if x.get("inst") == inst and x.get("entry_bj") == entry_bj
    )


def path_feat(ib, t):
    et = float(t["entry_ts"])
    xt = float(t["exit_ts"])
    if et < 1e12:
        et *= 1000
        xt *= 1000
    em = int(et) // MIN * MIN
    entry = float(t["entry_px"])
    by = {}
    href = (em // HOUR) * HOUR
    end_h = (int(xt) // HOUR) * HOUR
    while href <= end_h:
        for r in ib._hour_rows(str(t["inst"]), "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                pass
        href += HOUR
    peak = mae = mae60 = 0.0
    reclaim = False
    first_m3 = None
    end60 = em + 60 * MIN
    fire = None
    tt = em
    while tt <= int(xt):
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        h, l, c = got[1], got[2], got[3]
        fav = h / entry - 1.0
        adv = (entry - l) / entry
        rc = c / entry - 1.0
        peak = max(peak, fav)
        mae = max(mae, adv)
        if tt < end60:
            mae60 = max(mae60, adv)
        if c >= entry - 1e-15:
            reclaim = True
        if first_m3 is None and mae >= 0.03 - 1e-15:
            first_m3 = tt
        if peak >= 0.005 - 1e-15 or reclaim:
            break
        tt += MIN
        # don't fire in this pass — just collect first_m3 / path until exit
    # simulate fire under various grind gaps
    return {
        "em": em,
        "xt": int(xt),
        "entry": entry,
        "by": by,
        "tag": None,
        "mae60": mae60,
        "first_m3": first_m3,
        "peak_cap_ok": True,
    }


def would_fire(by, em, entry, xt, *, mae60_thr, grind_m, mae_thr=0.06):
    peak = mae = mae60 = 0.0
    reclaim = False
    first_m3 = None
    end60 = em + 60 * MIN
    tt = em
    while tt <= xt:
        got = by.get(tt)
        if got and got[0] > 0 and got[3] > 0:
            h, l, c = got[1], got[2], got[3]
            fav = h / entry - 1.0
            adv = (entry - l) / entry
            rc = c / entry - 1.0
            peak = max(peak, fav)
            mae = max(mae, adv)
            if tt < end60:
                mae60 = max(mae60, adv)
            if c >= entry - 1e-15:
                reclaim = True
            if first_m3 is None and mae >= 0.03 - 1e-15:
                first_m3 = tt
            if peak >= 0.005 - 1e-15 or reclaim:
                return None
            grind_ok = (
                first_m3 is not None
                and (tt - first_m3) // MIN + 1 >= grind_m
            )
            if (
                tt >= em + 59 * MIN
                and peak < 0.005 - 1e-15
                and mae >= mae_thr - 1e-15
                and mae60 >= mae60_thr - 1e-15
                and rc < 0
                and not reclaim
                and grind_ok
            ):
                return tt
        tt += MIN
    return None


def main():
    keep_ms = ovn._ms(ovn._win("jan25")[1])
    last_ms = ovn._ms(ovn._win("sep26")[2]) - HOUR
    ib = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, keep_to_ms=last_ms + HOUR, http_workers=4
    )
    ib.drop_cache_daily = False

    cache = []
    for h in HITS:
        t = load_trade(h["lab"], h["inst"], h["entry_bj"])
        et = float(t["entry_ts"])
        xt = float(t["exit_ts"])
        if et < 1e12:
            et *= 1000
            xt *= 1000
        em = int(et) // MIN * MIN
        entry = float(t["entry_px"])
        by = {}
        href = (em // HOUR) * HOUR
        end_h = (int(xt) // HOUR) * HOUR
        while href <= end_h:
            for r in ib._hour_rows(str(t["inst"]), "1m", int(href), fetch=True) or []:
                try:
                    ts = int(float(r[0]))
                    by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
                except Exception:
                    pass
            href += HOUR
        cache.append((h, em, entry, int(xt), by))
        print(f"loaded {h['tag']:16} {h['lab']} {h['inst']}", flush=True)

    for mae60_thr, grind_m in [
        (0.03, 120),
        (0.03, 180),
        (0.03, 240),
        (0.03, 360),
        (0.03, 480),
        (0.034, 240),
        (0.03, 600),
    ]:
        n_fire = n_mis = n_saved = 0
        mis_keep = []
        saved_drop = []
        for h, em, entry, xt, by in cache:
            ft = would_fire(
                by, em, entry, xt, mae60_thr=mae60_thr, grind_m=grind_m
            )
            if ft is None or ft + 59_999 >= xt:
                if h["tag"] == "saved_base_loss":
                    saved_drop.append(h["inst"])
                continue
            n_fire += 1
            if h["tag"] == "MISKILL":
                n_mis += 1
                mis_keep.append(h["inst"])
            else:
                n_saved += 1
        print(
            f"mae60>={mae60_thr*100:.1f}% grind>={grind_m}m: "
            f"fire={n_fire} miskill_left={n_mis} saved_kept={n_saved} "
            f"saved_drop={saved_drop} mis_left={mis_keep}",
            flush=True,
        )


if __name__ == "__main__":
    main()
