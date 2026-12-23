# -*- coding: utf-8 -*-
"""Check two-phase shape: early dump → ease (not reclaim) → rebreak >=5%."""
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
TAG = "A_bj01_sm_slv06_aave"
HOUR, MIN = 3_600_000, 60_000
BLOCK = json.loads(
    (FLOW / "F_probe_bj01_aixbt_block_vs_base_11.json").read_text(encoding="utf-8")
)
SCREEN = json.loads(
    (FLOW / "F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(encoding="utf-8")
)


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp() * 1000
    )


def analyze(ib, inst, entry, em, exit_ms):
    by = {}
    href = (em // HOUR) * HOUR
    while href <= (exit_ms // HOUR) * HOUR:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR
    t0 = (em // MIN) * MIN
    peak_fav = 0.0
    dump = None
    # phase A: first time close adv >= 4% (soft cliff)
    first4 = None
    # after first4: best (min) px_rc while still not reclaim
    ease_px = None
    ease_hold = None
    # rebreak: after ease improved by >=2pp from local peak adverse after first4
    local_peak_adv = None
    rebreak = None
    tt = t0
    end = (exit_ms // MIN) * MIN
    rows = []
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59999 < em:
            tt += MIN
            continue
        h, l, c = got[1], got[2], got[3]
        fav = (entry - l) / entry
        px = c / entry - 1.0
        hold = (tt - t0) // MIN + 1
        peak_fav = max(peak_fav, fav)
        if dump is None and px >= 0.01 and hold <= 15:
            dump = hold
        if first4 is None and px >= 0.04 - 1e-15:
            first4 = hold
            local_peak_adv = px
        if first4 is not None and rebreak is None:
            if c <= entry + 1e-15:
                return {
                    "cancel": "reclaim",
                    "dump": dump,
                    "first4": first4,
                    "peak_fav": peak_fav,
                }
            if px > local_peak_adv:
                local_peak_adv = px
            # ease: improved >= 2pp from local_peak_adv
            if local_peak_adv is not None and (local_peak_adv - px) >= 0.02 - 1e-15:
                if ease_px is None or px < ease_px:
                    ease_px = px
                    ease_hold = hold
            # rebreak after we have eased at least once
            if (
                ease_hold is not None
                and hold > ease_hold
                and px >= 0.05 - 1e-15
            ):
                rebreak = hold
        rows.append((hold, px))
        tt += MIN
    return {
        "dump": dump,
        "first4": first4,
        "ease_hold": ease_hold,
        "ease_px_pct": round(ease_px * 100, 3) if ease_px is not None else None,
        "rebreak": rebreak,
        "peak_fav_pct": round(peak_fav * 100, 3),
        "twophase": rebreak is not None and dump is not None and dump >= 5,
    }


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    print(
        f"{'lab':6} {'sym':10} {'Δ':>7} {'dump':>4} {'1st4':>4} "
        f"{'ease':>4} {'ease%':>7} {'rebr':>4} twophase tag base"
    )
    for r in BLOCK["rows"]:
        hit = next(
            h
            for h in SCREEN["all_hits"]
            if h["lab"] == r["lab"]
            and h["sym"] == r["sym"]
            and int(h.get("fire_hold_m") or 0) == r["fire_hold_m"]
        )
        trades = json.loads(
            (FLOW / f"F_trades_{TAG}_{r['lab']}.json").read_text(encoding="utf-8")
        )
        t = next(
            x
            for x in trades
            if x.get("inst") == hit["inst"]
            and x.get("entry_bj") == hit["entry_bj"]
            and str(x.get("side")) == "short"
        )
        em = int(t["entry_ts"]) if t.get("entry_ts") else bj_ms(str(t["entry_bj"]))
        exit_ms = int(t["exit_ts"]) if t.get("exit_ts") else bj_ms(str(t["exit_bj"]))
        a = analyze(ib, hit["inst"], float(t["entry_px"]), em, exit_ms)
        mark = " **" if a.get("twophase") else ""
        print(
            f"{r['lab']:6} {r['sym']:10} {r['delta']:+7.1f} "
            f"{str(a.get('dump')):>4} {str(a.get('first4')):>4} "
            f"{str(a.get('ease_hold')):>4} {str(a.get('ease_px_pct')):>7} "
            f"{str(a.get('rebreak')):>4} {str(a.get('twophase')):5} "
            f"{r['tag'][:4]:4} {r['base_reason']}{mark}"
        )


if __name__ == "__main__":
    main()
