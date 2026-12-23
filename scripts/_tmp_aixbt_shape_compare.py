# -*- coding: utf-8 -*-
"""Compare path features: AIXBT/PUMP (拦更好) vs RVN/MRVL (拦更惨) vs PENGU miskill."""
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
HOUR = 3_600_000
MIN = 60_000
BLOCK = json.loads(
    (FLOW / "F_probe_bj01_aixbt_block_vs_base_11.json").read_text(encoding="utf-8")
)


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp() * 1000
    )


def feat(ib, inst: str, entry: float, em: int, fire_ms: int, exit_ms: int) -> dict:
    by: dict[int, tuple] = {}
    href = (em // HOUR) * HOUR
    while href <= (int(exit_ms) // HOUR) * HOUR:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            except Exception:
                continue
        href += HOUR
    t0 = (em // MIN) * MIN
    peak_fav = 0.0
    mae = 0.0
    dump_ts = None
    reclaim = False
    # after dump: minutes spent with close still adv>=1%, >=3%
    below1 = below3 = below5 = 0
    bounce_best = 9.0  # best (least adverse) close after dump, as px_rc
    first_adv5 = None
    fire_bar = (int(fire_ms) - 59_999) // MIN * MIN
    tt = t0
    end = (int(exit_ms) // MIN) * MIN
    path_to_fire = []
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59_999 < em:
            tt += MIN
            continue
        h, l, c = got[1], got[2], got[3]
        fav = (entry - l) / entry
        adv = (h - entry) / entry
        px = c / entry - 1.0
        hold = (tt - t0) // MIN + 1
        peak_fav = max(peak_fav, fav)
        mae = max(mae, adv)
        if dump_ts is None and px >= 0.01 - 1e-15 and hold <= 15:
            dump_ts = tt
        if dump_ts is not None:
            if c <= entry + 1e-15:
                reclaim = True
            bounce_best = min(bounce_best, px)
            if px >= 0.01 - 1e-15:
                below1 += 1
            if px >= 0.03 - 1e-15:
                below3 += 1
            if px >= 0.05 - 1e-15:
                below5 += 1
            if first_adv5 is None and px >= 0.05 - 1e-15:
                first_adv5 = hold
        if tt <= fire_bar:
            path_to_fire.append((hold, px, mae, peak_fav))
        tt += MIN

    # at fire
    fire_px = None
    got = by.get(fire_bar)
    if got:
        fire_px = got[3] / entry - 1.0
    # mae at first touch 5% close
    mae_at_5 = None
    if first_adv5:
        for hold, px, m, pf in path_to_fire:
            if hold == first_adv5:
                mae_at_5 = m
                break
    # grind: from dump to fire, fraction of bars still adv>=3%
    n_after = max(1, sum(1 for hold, *_ in path_to_fire if dump_ts and hold >= (dump_ts - t0) // MIN + 1))
    # max relief after dump before fire (how much bounced toward entry)
    relief = None
    if dump_ts is not None and bounce_best < 9:
        relief = bounce_best  # closest to 0 or negative

    # consecutive adv>=3% streak ending at/near fire
    streak3 = 0
    for hold, px, m, pf in reversed(path_to_fire):
        if px >= 0.03 - 1e-15:
            streak3 += 1
        else:
            break

    return {
        "peak_fav_pct": round(peak_fav * 100, 3),
        "mae_to_fire_pct": round(max((p[2] for p in path_to_fire), default=0) * 100, 3),
        "dump_hold": (dump_ts - t0) // MIN + 1 if dump_ts else None,
        "first_adv5_hold": first_adv5,
        "fire_px_pct": round(fire_px * 100, 3) if fire_px is not None else None,
        "bars_adv1_to_fire": below1,
        "bars_adv3_to_fire": below3,
        "bars_adv5_to_fire": below5,
        "bounce_best_px_pct": round(bounce_best * 100, 3) if bounce_best < 9 else None,
        "streak3_at_fire": streak3,
        "reclaim": reclaim,
        "mae_at_first5_pct": round(mae_at_5 * 100, 3) if mae_at_5 is not None else None,
        # never got back under +2% after first hitting +3%?
        "never_ease_under2_after3": _never_ease(path_to_fire, 0.03, 0.02),
        "never_ease_under3_after5": _never_ease(path_to_fire, 0.05, 0.03),
    }


def _never_ease(path, hit_thr, ease_thr) -> bool | None:
    hit = False
    for hold, px, m, pf in path:
        if not hit and px >= hit_thr - 1e-15:
            hit = True
            continue
        if hit and px < ease_thr - 1e-15:
            return False
    return True if hit else None


def main() -> None:
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    # focus on <=120 five + PENGU
    want = {(r["lab"], r["sym"]) for r in BLOCK["rows"] if not r["after_120"]}
    want.add(("may25", "PENGU"))
    out = []
    for r in BLOCK["rows"]:
        key = (r["lab"], r["sym"])
        if key not in want and r["after_120"]:
            # still do late for completeness of pattern? only in120 + pengu
            continue
        if key not in want:
            continue
        lab, sym = r["lab"], r["sym"]
        trades = json.loads(
            (FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8")
        )
        # find inst
        screen = json.loads(
            (FLOW / "F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(
                encoding="utf-8"
            )
        )
        hit = next(
            h
            for h in screen["all_hits"]
            if h["lab"] == lab and h["sym"] == sym and int(h.get("fire_hold_m") or 0) == r["fire_hold_m"]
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
        fire_ms = bj_ms(hit["aixbt_fire_bj"])
        f = feat(ib, hit["inst"], float(t["entry_px"]), em, fire_ms, exit_ms)
        row = {
            **{k: r[k] for k in ("lab", "sym", "fire_hold_m", "base_pnl", "block_pnl", "delta", "tag", "base_reason")},
            **f,
            "group": "good_block" if r["delta"] > 10 else ("bad_block" if r["delta"] < -20 else "mid"),
        }
        out.append(row)
        print(
            f"{lab} {sym:10} Δ={r['delta']:+6.1f} base={r['base_reason']:12} "
            f"dump={f['dump_hold']} first5={f['first_adv5_hold']} fire={r['fire_hold_m']} "
            f"maeF={f['mae_to_fire_pct']} bounce={f['bounce_best_px_pct']} "
            f"streak3={f['streak3_at_fire']} adv3bars={f['bars_adv3_to_fire']} "
            f"ease2={f['never_ease_under2_after3']} ease3={f['never_ease_under3_after5']}",
            flush=True,
        )

    (FLOW / "F_diag_aixbt_shape_compare.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("-> F_diag_aixbt_shape_compare.json")


if __name__ == "__main__":
    main()
