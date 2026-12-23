# -*- coding: utf-8 -*-
"""AIXBT rule from shape audit omission: max close-adv in first 60m.

Gate: n_fire>=5, miskill_rate<=0.20, seed kept.
Missed feature: good_block max_adv_h60 in [3.7%,5.0%]; bad <=3.3%.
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
HOUR, MIN = 3_600_000, 60_000
SCREEN = json.loads(
    (FLOW / "F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(encoding="utf-8")
)
BLOCK11 = json.loads(
    (FLOW / "F_probe_bj01_aixbt_block_vs_base_11.json").read_text(encoding="utf-8")
)
OUT = FLOW / "F_probe_bj01_aixbt_h60deep_screen.json"
# v2: first adv>=1% must land in [5,15] (not earlier) — omission vs RSR/POPCAT/COAI

SL, TRAIL_ARM, TRAIL_GAP = 0.10, 0.03, 0.005
MAX_AHEAD_H = 72
PEAK_CAP = 0.006
FIRE_ADV = 0.049
H60_MIN = 0.035  # omission separator
DUMP1_LO, DUMP1_HI = 5, 15
FIRE_LO, FIRE_HI = 80, 150


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp() * 1000
    )


def load_bars(ib, inst, t0, t1):
    by = {}
    href = (t0 // HOUR) * HOUR
    while href <= t1:
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                ts = int(float(r[0]))
                by[ts] = tuple(float(x) for x in r[1:5])
            except Exception:
                pass
        href += HOUR
    return by


def cf_continue(by, entry, from_ts, peak0):
    peak = float(peak0)
    t0 = (int(from_ts) // MIN) * MIN + MIN
    end = t0 + MAX_AHEAD_H * HOUR
    tt, last_c, last_ts = t0, entry, int(from_ts)
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        o, h, l, c = got
        last_c, last_ts = c, tt
        fav = (entry - l) / entry
        adv = (h - entry) / entry
        rc = (entry - c) / entry
        peak = max(peak, fav)
        if adv >= SL - 1e-15:
            if (o - entry) / entry >= SL - 1e-15:
                ret = (entry - o) / entry
            else:
                ret = -SL
            return ret, "sl", tt + 59_999
        if peak >= TRAIL_ARM - 1e-15 and rc <= peak - TRAIL_GAP + 1e-15:
            return rc, "trail", tt + 59_999
        tt += MIN
    return (entry - last_c) / entry, "timeout", last_ts + 59_999


def peak_before(by, entry, em, fire_bar):
    peak, tt = 0.0, (em // MIN) * MIN
    while tt <= fire_bar:
        got = by.get(tt)
        if got and got[0] > 0 and tt + 59_999 >= em:
            peak = max(peak, (entry - got[2]) / entry)
        tt += MIN
    return peak


def try_fire(by, entry, em, exit_ms, require_ease2: bool):
    """Return fire_bar or None. Short-only path."""
    t0 = (em // MIN) * MIN
    end = (exit_ms // MIN) * MIN
    peak_fav = 0.0
    dump1 = None
    max_adv_h60 = 0.0
    first3 = None
    local3 = None
    ease_hold = None
    tt = t0
    while tt <= end:
        got = by.get(tt)
        if not got or got[0] <= 0:
            tt += MIN
            continue
        if tt + 59_999 < em:
            tt += MIN
            continue
        o, h, l, c = got
        hold = (tt - t0) // MIN + 1
        fav = (entry - l) / entry
        adv_c = (c - entry) / entry
        peak_fav = max(peak_fav, fav)
        if peak_fav >= PEAK_CAP - 1e-15:
            return None
        if dump1 is not None and c <= entry + 1e-15:
            return None  # reclaim
        # first touch adv>=1%: must be inside [5,15]; earlier = wrong shape
        if dump1 is None and adv_c >= 0.01 - 1e-15:
            if hold < DUMP1_LO:
                return None
            if hold <= DUMP1_HI:
                dump1 = hold
            else:
                return None  # first dump too late
        if hold <= 60:
            max_adv_h60 = max(max_adv_h60, adv_c)
        if dump1 is None:
            tt += MIN
            continue
        if first3 is None and adv_c >= 0.03 - 1e-15:
            first3 = hold
            local3 = adv_c
        if first3 is not None:
            if adv_c > local3:
                local3 = adv_c
            if (local3 - adv_c) >= 0.02 - 1e-15 and ease_hold is None:
                ease_hold = hold
        if hold < FIRE_LO:
            tt += MIN
            continue
        if hold > FIRE_HI:
            break
        # h60 depth must already be known (hold>=60)
        if max_adv_h60 < H60_MIN - 1e-15:
            tt += MIN
            continue
        if require_ease2 and ease_hold is None:
            tt += MIN
            continue
        if require_ease2 and hold <= ease_hold:
            tt += MIN
            continue
        if adv_c >= FIRE_ADV - 1e-15:
            return tt, hold, max_adv_h60, peak_fav, dump1, ease_hold
        tt += MIN
    return None


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False
    bmap = {
        (r["lab"], r["sym"], int(r["fire_hold_m"])): r for r in BLOCK11["rows"]
    }
    # all loose hits + also rescreen every short would need trades; use all_hits as universe proxy
    # Better: all shorts from screen file n_short paths — only have hits. Expand to all_hits
    # and also try every hit regardless dump (rule re-evaluates dump).
    universe = SCREEN["all_hits"]
    variants = [
        ("h60deep_v2", False),
        ("h60deep_v2_ease2", True),
    ]
    summary = {
        "note": (
            "2026-10-23 AIXBT v2: first adv>=1% must land in [5,15] (not earlier); "
            f"h60>={H60_MIN}; peak<{PEAK_CAP}; fire[{FIRE_LO},{FIRE_HI}] adv>={FIRE_ADV}. "
            "Gate n>=5 miskill_rate<=20% seed kept."
        ),
        "rule_base": [
            "short",
            f"peak_fav < {PEAK_CAP}",
            f"FIRST close adv>=1% hold in [{DUMP1_LO},{DUMP1_HI}] (earlier cancel)",
            "no reclaim after dump1",
            f"max close adv in first 60m >= {H60_MIN}",
            f"fire: hold in [{FIRE_LO},{FIRE_HI}] close adv>={FIRE_ADV} still red",
        ],
        "by_variant": {},
    }

    for vname, need_ease in variants:
        rows = []
        seed_kept = False
        for h in universe:
            if str(h.get("side") or "short") not in ("short",):
                # screen hits are shorts from aixbt screen
                pass
            em = bj_ms(h["entry_bj"])
            exit_ms = bj_ms(h["exit_bj"])
            by = load_bars(ib, h["inst"], em, em + (MAX_AHEAD_H + 8) * HOUR)
            tt = (em // MIN) * MIN
            entry = by.get(tt, (None,))[0] if by.get(tt) else None
            if not entry:
                # try next minute
                for k in range(1, 5):
                    g = by.get(tt + k * MIN)
                    if g and g[0] > 0:
                        entry = g[0]
                        break
            if not entry:
                continue
            fired = try_fire(by, entry, em, exit_ms, need_ease)
            if not fired:
                continue
            fire_bar, hold, h60, peak, dump1, ease_hold = fired
            got = by[fire_bar]
            block_px = (entry - got[3]) / entry
            peak0 = peak_before(by, entry, em, fire_bar)
            noblock_px, noblock_reason, _ = cf_continue(by, entry, fire_bar, peak0)
            # scale via block11 if same sym/lab else % points * |base|/5%
            key = (h["lab"], h["sym"], int(h.get("fire_hold_m") or hold))
            b11 = bmap.get(key) or bmap.get((h["lab"], h["sym"], int(h["fire_hold_m"])))
            # try any block11 same lab+sym
            if not b11:
                b11 = next(
                    (
                        r
                        for r in BLOCK11["rows"]
                        if r["lab"] == h["lab"] and r["sym"] == h["sym"]
                    ),
                    None,
                )
            if b11 and abs(float(b11.get("fire_ret_pct") or 0)) > 1e-9:
                fr = float(b11["fire_ret_pct"]) / 100.0
                scale = float(b11["block_pnl"]) / fr
            else:
                scale = abs(float(h["base_pnl"])) / 0.05
            block_pnl = scale * block_px
            noblock_pnl = scale * noblock_px
            delta = block_pnl - noblock_pnl
            if delta > 1e-9:
                tag = "saved"
            elif delta < -1e-9:
                tag = "miskill"
            else:
                tag = "tie"
            if h["sym"] == "AIXBT" and h["lab"] == "jan25":
                seed_kept = True
            row = {
                "lab": h["lab"],
                "sym": h["sym"],
                "fire_hold_m": hold,
                "h60_adv_pct": round(h60 * 100, 3),
                "dump1": dump1,
                "ease_hold": ease_hold,
                "block_pnl": round(block_pnl, 2),
                "noblock_pnl": round(noblock_pnl, 2),
                "noblock_reason": noblock_reason,
                "delta": round(delta, 2),
                "tag": tag,
                "base_reason": h.get("base_reason"),
                "base_pnl": h.get("base_pnl"),
            }
            rows.append(row)
            print(
                f"{vname:14} {h['lab']} {h['sym']:10} h={hold:3} h60={h60*100:.1f}% "
                f"拦={block_pnl:+7.1f} 不拦={noblock_pnl:+7.1f}({noblock_reason}) "
                f"Δ={delta:+7.1f} {tag}",
                flush=True,
            )

        n = len(rows)
        n_mis = sum(1 for r in rows if r["tag"] == "miskill")
        n_sav = sum(1 for r in rows if r["tag"] == "saved")
        rate = (n_mis / n) if n else 0.0
        sb = sum(r["block_pnl"] for r in rows)
        sn = sum(r["noblock_pnl"] for r in rows)
        passed = bool(seed_kept and n >= 5 and rate <= 0.20 + 1e-12)
        summary["by_variant"][vname] = {
            "n": n,
            "n_miskill": n_mis,
            "n_saved": n_sav,
            "miskill_rate": round(rate, 4),
            "sum_delta": round(sb - sn, 2),
            "seed_kept": seed_kept,
            "pass": passed,
            "rows": rows,
        }
        print(
            f"--- {vname} n={n} mis={n_mis} rate={rate:.0%} "
            f"Δ={sb-sn:+.1f} seed={seed_kept} PASS={passed}",
            flush=True,
        )

    OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("->", OUT, flush=True)


if __name__ == "__main__":
    main()
