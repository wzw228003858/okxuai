# -*- coding: utf-8 -*-
"""Compare seed-like features at wif fire: miskill vs saved. Find missing gates."""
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
HOUR = 3_600_000
MIN = 60_000
HITS = json.loads(
    (FLOW / "F_probe_bj01_wif_exit_act10path_screen.json").read_text(encoding="utf-8")
)["all_hits"]


def bars(ib, inst, em, fire_ms):
    by = {}
    t0 = (em // HOUR) * HOUR
    t1 = (int(fire_ms) // HOUR) * HOUR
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


def feat(ib, h):
    # need entry_px from trades
    lab = h["lab"]
    inst = h["inst"]
    tp = FLOW / f"F_trades_A_bj01_sm_slv06_act10p70_{lab}.json"
    rows = json.loads(tp.read_text(encoding="utf-8"))
    t = next(
        x
        for x in rows
        if x.get("inst") == inst and x.get("entry_bj") == h["entry_bj"]
    )
    et = float(t["entry_ts"])
    if et < 1e12:
        et *= 1000
    em = int(et) // MIN * MIN
    entry = float(t["entry_px"])
    # fire minute open ts
    from datetime import datetime, timedelta, timezone

    BJ = timezone(timedelta(hours=8))
    fire_end = datetime.strptime(h["wif_fire_bj"], "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=BJ
    )
    fire_ms = int(fire_end.timestamp() * 1000) - 59_999
    by = bars(ib, inst, em, fire_ms)
    peak = mae = mae60 = 0.0
    trough = entry
    n_red = n = 0
    end60 = em + 60 * MIN
    first_mae3 = first_mae6 = None
    tt = em
    while tt <= fire_ms:
        got = by.get(tt)
        if got and got[0] > 0 and got[3] > 0:
            h_, l, c = got[1], got[2], got[3]
            fav = h_ / entry - 1.0
            adv = (entry - l) / entry
            rc = c / entry - 1.0
            peak = max(peak, fav)
            mae = max(mae, adv)
            if l < trough:
                trough = l
            if tt < end60:
                mae60 = max(mae60, adv)
            if first_mae3 is None and mae >= 0.03 - 1e-15:
                first_mae3 = (tt - em) // MIN + 1
            if first_mae6 is None and mae >= 0.06 - 1e-15:
                first_mae6 = (tt - em) // MIN + 1
            n += 1
            if rc < 0:
                n_red += 1
            last_rc = rc
        tt += MIN
    bounce = (by[fire_ms][3] - trough) / entry if fire_ms in by else 0.0
    hold = (fire_ms - em) // MIN + 1
    return {
        "tag": h["tag"],
        "inst": inst,
        "lab": lab,
        "hold_m": hold,
        "peak": round(peak * 100, 2),
        "mae": round(mae * 100, 2),
        "mae60": round(mae60 * 100, 2),
        "rc": round(last_rc * 100, 2),
        "bounce": round(bounce * 100, 2),
        "red_frac": round(n_red / max(1, n), 2),
        "first_mae3_m": first_mae3,
        "first_mae6_m": first_mae6,
        "base": h["base_reason"],
        "bpnl": h["base_pnl"],
    }


def main():
    keep_ms = ovn._ms(ovn._win("jan25")[1])
    last_ms = ovn._ms(ovn._win("sep26")[2]) - HOUR
    ib = IntraBarResolver(
        offline=False, keep_from_ms=keep_ms, keep_to_ms=last_ms + HOUR, http_workers=4
    )
    ib.drop_cache_daily = False
    rows = []
    for h in HITS:
        f = feat(ib, h)
        rows.append(f)
        print(
            f"{f['tag']:16} {f['lab']:6} {f['inst']:18} hold={f['hold_m']:4d} "
            f"mae60={f['mae60']:5.2f} mae={f['mae']:5.2f} rc={f['rc']:6.2f} "
            f"bounce={f['bounce']:5.2f} redF={f['red_frac']:.2f} "
            f"m3@{f['first_mae3_m']} m6@{f['first_mae6_m']} "
            f"{f['base']} {f['bpnl']:+.1f}",
            flush=True,
        )

    def show(name, pred):
        xs = [r for r in rows if pred(r)]
        print(f"\n=== gate {name}: keep_saved / kill_miskill ===")
        saved = [r for r in rows if r["tag"] != "MISKILL"]
        mis = [r for r in rows if r["tag"] == "MISKILL"]
        keep_s = sum(1 for r in saved if pred(r))
        kill_m = sum(1 for r in mis if not pred(r))
        print(
            f"  saved kept {keep_s}/{len(saved)} | miskill blocked {kill_m}/{len(mis)}"
        )
        for r in mis:
            ok = pred(r)
            print(f"  {'KEEP' if ok else 'BLOCK'} mis {r['inst']} {r['lab']}")

    # candidate missing rules from seed (slow grind, pinned lows, early deep)
    show("bounce<=1%", lambda r: r["bounce"] <= 1.0 + 1e-9)
    show("bounce<=0.5%", lambda r: r["bounce"] <= 0.5 + 1e-9)
    show("hold>=120", lambda r: r["hold_m"] >= 120)
    show("hold>=180", lambda r: r["hold_m"] >= 180)
    show("hold>=240", lambda r: r["hold_m"] >= 240)
    show("mae60>=3", lambda r: r["mae60"] >= 3.0 - 1e-9)
    show("mae60>=4", lambda r: r["mae60"] >= 4.0 - 1e-9)
    show("rc<=-5", lambda r: r["rc"] <= -5.0 + 1e-9)
    show("bounce<=1 & hold>=120", lambda r: r["bounce"] <= 1.0 and r["hold_m"] >= 120)
    show(
        "bounce<=1 & mae60>=3",
        lambda r: r["bounce"] <= 1.0 and r["mae60"] >= 3.0 - 1e-9,
    )
    show(
        "hold>=180 & bounce<=1",
        lambda r: r["hold_m"] >= 180 and r["bounce"] <= 1.0,
    )
    show(
        "first_mae6>=120",
        lambda r: (r["first_mae6_m"] or 0) >= 120,
    )


if __name__ == "__main__":
    main()
