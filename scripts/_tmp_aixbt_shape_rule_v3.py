# -*- coding: utf-8 -*-
"""Deeper aixbt shape vs rule on full aave keep_trades shorts.

Focus: first-touch 5% vs retest; LAYER vs SNDK; rule variants vs gate.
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
TAG = "A_bj01_sm_slv06_aave"
HOUR, MIN = 3_600_000, 60_000
MONTHS = [
    "jan25", "feb25", "mar25", "apr25", "may25", "jun25", "jul25", "aug25", "sep25",
    "oct25", "nov25", "dec25", "jan26", "feb26", "mar26", "apr26", "may26", "jun26",
    "jul26", "aug26", "sep26",
]
OUT = FLOW / "F_diag_aixbt_shape_rule_v3.json"
FULL = json.loads(
    (FLOW / "F_probe_bj01_aixbt_h60deep_v2_fullbook.json").read_text(encoding="utf-8")
)

PEAK_CAP, H60_MIN = 0.006, 0.035
DUMP1_LO, DUMP1_HI = 5, 15
FIRE_ADV = 0.049
FIRE_LO, FIRE_HI = 80, 150
SL, TRAIL_ARM, TRAIL_GAP = 0.10, 0.03, 0.005
MAX_AHEAD_H = 72


def bj_ms(s: str) -> int:
    return int(
        datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ).timestamp()
        * 1000
    )


def bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=BJ).strftime("%Y-%m-%d %H:%M:%S")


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
            ret = (entry - o) / entry if (o - entry) / entry >= SL - 1e-15 else -SL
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


def walk_path(by, entry, em, exit_ms):
    """Return milestone dict for short path."""
    t0 = (em // MIN) * MIN
    end = (exit_ms // MIN) * MIN
    peak_fav = 0.0
    dump1 = dump3 = dump5 = None
    max60 = 0.0
    reclaim = False
    # after first dump5: min close adv before next time >= FIRE_ADV in [FIRE_LO,FIRE_HI]
    after5_min = None
    bars = []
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
        if dump1 is not None and c <= entry + 1e-15:
            reclaim = True
        if dump1 is None and adv_c >= 0.01 - 1e-15:
            dump1 = hold
        if dump3 is None and adv_c >= 0.03 - 1e-15:
            dump3 = hold
        if dump5 is None and adv_c >= 0.05 - 1e-15:
            dump5 = hold
        if hold <= 60:
            max60 = max(max60, adv_c)
        if dump5 is not None and hold > dump5:
            after5_min = adv_c if after5_min is None else min(after5_min, adv_c)
        bars.append((hold, tt, adv_c, peak_fav))
        tt += MIN
    return {
        "peak_fav": peak_fav,
        "dump1": dump1,
        "dump3": dump3,
        "dump5": dump5,
        "max60": max60,
        "reclaim": reclaim,
        "after5_min": after5_min,
        "bars": bars,
    }


def first_dump1_ok(dump1):
    return dump1 is not None and DUMP1_LO <= dump1 <= DUMP1_HI


def try_fire(path, mode: str):
    """Return (hold, bar_ts, adv) or None.
    modes:
      v2: any fire in [80,150] with adv>=4.9 if gates
      first5: first time adv>=4.9 only if that hold in [80,150] (no earlier dump5)
      first5_or_rebreak: first5 in window OR (dump5<80 and after5_min<=X and rebreak)
    """
    if path["peak_fav"] >= PEAK_CAP - 1e-15:
        return None
    if path["reclaim"]:
        return None
    if not first_dump1_ok(path["dump1"]):
        # also reject if first 1% was before 5
        if path["dump1"] is not None and path["dump1"] < DUMP1_LO:
            return None
        if path["dump1"] is None or path["dump1"] > DUMP1_HI:
            return None
    if path["max60"] < H60_MIN - 1e-15:
        return None

    bars = path["bars"]
    dump5 = path["dump5"]

    if mode == "v2":
        for hold, ts, adv, _pk in bars:
            if hold < FIRE_LO:
                continue
            if hold > FIRE_HI:
                break
            if adv >= FIRE_ADV - 1e-15:
                return hold, ts, adv
        return None

    if mode == "first5_in_window":
        # cancel if already hit 5% before FIRE_LO
        if dump5 is not None and dump5 < FIRE_LO:
            return None
        for hold, ts, adv, _pk in bars:
            if hold < FIRE_LO:
                continue
            if hold > FIRE_HI:
                break
            if adv >= FIRE_ADV - 1e-15:
                return hold, ts, adv
        return None

    if mode == "first5_or_deep_rebreak":
        # first5 in window OK; if early dump5, only rebreak after ease>=2pp from post-5 peak
        if dump5 is None or dump5 >= FIRE_LO:
            for hold, ts, adv, _pk in bars:
                if hold < FIRE_LO:
                    continue
                if hold > FIRE_HI:
                    break
                if adv >= FIRE_ADV - 1e-15:
                    return hold, ts, adv
            return None
        # early dump5: need ease then rebreak
        local = None
        eased = False
        for hold, ts, adv, _pk in bars:
            if hold < dump5:
                continue
            if local is None:
                local = adv
            if adv > local:
                local = adv
            if local - adv >= 0.02 - 1e-15:
                eased = True
            if hold < FIRE_LO:
                continue
            if hold > FIRE_HI:
                break
            if eased and adv >= FIRE_ADV - 1e-15:
                return hold, ts, adv
        return None

    if mode == "dump5_eq_fire":
        # fire only when dump5 itself lands in [80,150] (strict first 5% = fire)
        if dump5 is None or dump5 < FIRE_LO or dump5 > FIRE_HI:
            return None
        for hold, ts, adv, _pk in bars:
            if hold == dump5 and adv >= 0.05 - 1e-15:
                return hold, ts, adv
            # allow fire_adv 4.9 at dump5 bar
            if hold == dump5 and adv >= FIRE_ADV - 1e-15:
                return hold, ts, adv
        return None

    if mode == "h60_ge_45":
        if path["max60"] < 0.045 - 1e-15:
            return None
        for hold, ts, adv, _pk in bars:
            if hold < FIRE_LO:
                continue
            if hold > FIRE_HI:
                break
            if adv >= FIRE_ADV - 1e-15:
                # require first5 not before 80
                if dump5 is not None and dump5 < FIRE_LO:
                    return None
                return hold, ts, adv
        return None

    raise ValueError(mode)


def scale(t, block_px, noblock_px):
    px = float(t.get("px_ret") or 0)
    pnl = float(t.get("pnl") or 0)
    sc = pnl / px if abs(px) > 1e-12 else float(t.get("margin") or 1)
    return sc * block_px, sc * noblock_px


def main():
    ib = IntraBarResolver(offline=False)
    ib.drop_cache_daily = False

    # --- detail on the known 6 ---
    known = []
    for r in FULL["rows"]:
        lab, sym = r["lab"], r["sym"]
        trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
        t = next(
            x
            for x in trades
            if x.get("inst", "").startswith(sym + "-")
            and str(x.get("entry_bj")) == r["entry_bj"]
            and x.get("side") == "short"
        )
        em = int(t["entry_ts"])
        exit_ms = int(t["exit_ts"])
        by = load_bars(ib, t["inst"], em, em + 8 * HOUR)
        path = walk_path(by, float(t["entry_px"]), em, exit_ms)
        # classify
        first5_in_win = path["dump5"] is not None and FIRE_LO <= path["dump5"] <= FIRE_HI
        retest = path["dump5"] is not None and path["dump5"] < FIRE_LO
        ease_after5 = None
        if path["dump5"] and path["after5_min"] is not None:
            # max adv at dump5 bar approx 5%+; ease depth
            ease_after5 = round((0.05 - path["after5_min"]) * 100, 2)
            if path["after5_min"] is not None:
                # better: from peak after dump5
                peak_after = 0.05
                for hold, _ts, adv, _ in path["bars"]:
                    if hold >= path["dump5"]:
                        peak_after = max(peak_after, adv)
                ease_after5 = round((peak_after - path["after5_min"]) * 100, 2)
        row = {
            **{k: r[k] for k in ("lab", "sym", "tag", "delta", "noblock_reason", "fire_hold_m")},
            "dump1": path["dump1"],
            "dump3": path["dump3"],
            "dump5": path["dump5"],
            "max60_pct": round(path["max60"] * 100, 2),
            "first5_in_fire_window": first5_in_win,
            "is_retest_fire": retest,
            "after5_min_adv_pct": None
            if path["after5_min"] is None
            else round(path["after5_min"] * 100, 2),
            "ease_after5_pp": ease_after5,
        }
        known.append(row)
        print(
            f"{r['tag']:7} {lab} {sym:8} d5={path['dump5']} "
            f"first5_in_win={first5_in_win} retest={retest} "
            f"after5_min={row['after5_min_adv_pct']}% ease5={ease_after5} "
            f"nb={r['noblock_reason']} Δ={r['delta']:+.1f}",
            flush=True,
        )

    # LAYER vs SNDK zoom
    layer = next(x for x in known if x["sym"] == "LAYER")
    sndk = next(x for x in known if x["sym"] == "SNDK")
    zoom = {
        "note": "Both dump5@58 then fire@80; LAYER→SL saved, SNDK→trail miskill",
        "LAYER": layer,
        "SNDK": sndk,
        "diff_hint": (
            "Same retest structure — cannot separate by dump5 alone. "
            "Need post-dump5 path (ease depth / time below 3% / slope) or accept LAYER as collateral."
        ),
    }

    # --- full short-book rule variants ---
    modes = [
        "v2",
        "first5_in_window",
        "dump5_eq_fire",
        "h60_ge_45",
        "first5_or_deep_rebreak",
    ]
    by_mode = {m: [] for m in modes}
    n_short = 0
    cache = {}  # (lab,inst,entry_ts) -> path,by,t

    for lab in MONTHS:
        trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
        for t in trades:
            if str(t.get("side")) != "short":
                continue
            n_short += 1
            inst = t["inst"]
            entry = float(t["entry_px"])
            em = int(t["entry_ts"])
            exit_ms = int(t["exit_ts"])
            key = (lab, inst, em)
            if key not in cache:
                by = load_bars(ib, inst, em, em + (MAX_AHEAD_H + 8) * HOUR)
                path = walk_path(by, entry, em, exit_ms)
                cache[key] = (path, by, t)
            path, by, t = cache[key]
            for mode in modes:
                fired = try_fire(path, mode)
                if not fired:
                    continue
                hold, ts, adv = fired
                if ts + 59_999 >= exit_ms:
                    continue
                c = by[ts][3]
                block_px = (entry - c) / entry
                peak0 = peak_before(by, entry, em, ts)
                noblock_px, noblock_reason, _ = cf_continue(by, entry, ts, peak0)
                bp, np_ = scale(t, block_px, noblock_px)
                delta = bp - np_
                tag = "saved" if delta > 1e-9 else ("miskill" if delta < -1e-9 else "tie")
                sym = inst.split("-")[0]
                seed = sym == "AIXBT" and str(t.get("entry_bj", "")).startswith("2025-01-11")
                by_mode[mode].append(
                    {
                        "lab": lab,
                        "sym": sym,
                        "hold": hold,
                        "dump5": path["dump5"],
                        "tag": tag,
                        "delta": round(delta, 2),
                        "noblock_reason": noblock_reason,
                        "seed": seed,
                        "block_pnl": round(bp, 2),
                        "noblock_pnl": round(np_, 2),
                    }
                )

    summary_modes = {}
    for mode, rows in by_mode.items():
        n = len(rows)
        n_mis = sum(1 for r in rows if r["tag"] == "miskill")
        rate = (n_mis / n) if n else 0.0
        seed = any(r["seed"] for r in rows)
        sb = sum(r["block_pnl"] for r in rows)
        sn = sum(r["noblock_pnl"] for r in rows)
        summary_modes[mode] = {
            "n": n,
            "n_miskill": n_mis,
            "n_saved": sum(1 for r in rows if r["tag"] == "saved"),
            "miskill_rate": round(rate, 4),
            "sum_delta": round(sb - sn, 2),
            "seed_kept": seed,
            "pass": bool(seed and n >= 5 and rate <= 0.20 + 1e-12),
            "rows": rows,
        }
        print(
            f"MODE {mode:28} n={n:2} mis={n_mis} rate={rate:.0%} "
            f"Δ={sb-sn:+.1f} seed={seed} PASS={summary_modes[mode]['pass']}",
            flush=True,
        )
        for r in rows:
            print(
                f"  {r['tag']:7} {r['lab']} {r['sym']:8} h={r['hold']} d5={r['dump5']} "
                f"nb={r['noblock_reason']} Δ={r['delta']:+.1f}",
                flush=True,
            )

    shape_rules = {
        "seed_story": (
            "短：几乎无顺(峰<0.6%) → 5–15m 首次逆1% → 前60m 已逆≥3.5% → "
            "约80–130m 首次收盘逆≈5% 仍亏 → 若不拦则继续走到 SL≈10%"
        ),
        "current_v2_bug": (
            "v2 在[80,150]内任意时刻见≥4.9%就开火，允许 dump5 早于80后的回抽再破 → "
            "吃进 CRCL/SNDK（及同构 LAYER）"
        ),
        "layer_vs_sndk": zoom["diff_hint"],
        "rule_candidates": [
            "first5_in_window: 禁止 dump5<80，只打「窗内第一次破5%」",
            "dump5_eq_fire: 更严，dump5 必须落在[80,150]",
            "h60_ge_45: 抬高60m深度 + 禁早 dump5",
        ],
    }

    out = {
        "note": "2026-10-23 aixbt shape↔rule v3 on full aave shorts",
        "n_short": n_short,
        "known6": known,
        "layer_vs_sndk": zoom,
        "shape_rules": shape_rules,
        "modes": summary_modes,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("->", OUT, flush=True)


if __name__ == "__main__":
    main()
