# -*- coding: utf-8 -*-
"""1–9 bare+c1h1: long-hold loser vs trail-winner 1m path diagnosis.

Rebuild MFE/MAE/time-to-peak from local 1m (ensure+persist if gap).
Propose exit knives as counterfactual screens — do NOT change recommend.
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

from okxuai.history import ensure_candles, load_stored_candles  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_c1h1_bare"
MONTHS = [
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
OUT = FLOW / "F_diag_bj01_bare_exit_path_jan_sep26.json"
TRAIL_ARM = 0.03  # D recommend trail_arm ≈ 3%
MIN_MS = 60_000


def _pct(xs: list[float], q: float) -> float:
    ys = sorted(xs)
    if not ys:
        return float("nan")
    if len(ys) == 1:
        return ys[0]
    i = (len(ys) - 1) * q
    lo, hi = int(math.floor(i)), int(math.ceil(i))
    if lo == hi:
        return ys[lo]
    t = i - lo
    return ys[lo] * (1 - t) + ys[hi] * t


def _summ(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "mean": round(sum(xs) / len(xs), 4),
        "p25": round(_pct(xs, 0.25), 4),
        "p50": round(_pct(xs, 0.5), 4),
        "p75": round(_pct(xs, 0.75), 4),
    }


def _load_trades() -> list[dict]:
    out: list[dict] = []
    for lab in MONTHS:
        p = FLOW / f"F_trades_{TAG}_{lab}.json"
        if p.exists():
            out.extend(json.loads(p.read_text(encoding="utf-8")))
    return out


_cache: dict[str, list[list]] = {}


def _bars_1m(inst: str, t0: int, t1: int) -> list[list]:
    """Closed 1m in [t0, t1). Persist gaps via ensure_candles."""
    rows = _cache.get(inst)
    if rows is None:
        rows = load_stored_candles(inst, "1m") or []
        _cache[inst] = rows
    need_lo = int(t0) - MIN_MS
    need_hi = int(t1) + MIN_MS
    have = False
    if rows:
        lo = int(float(rows[0][0]))
        hi = int(float(rows[-1][0]))
        # rough coverage; if tip/gap, still try ensure
        have = lo <= need_lo + 5 * MIN_MS and hi + MIN_MS >= need_hi - 5 * MIN_MS
    if not have:
        # seed/gap-fill + tip; merge to disk
        span_h = max(8, int((need_hi - need_lo) / 3_600_000) + 4)
        ensure_candles(
            inst,
            "1m",
            limit=max(300, span_h * 60 + 60),
            min_bars=span_h * 60,
            refresh_tip=True,
        )
        rows = load_stored_candles(inst, "1m") or []
        _cache[inst] = rows
    out = []
    for r in rows:
        try:
            t = int(float(r[0]))
        except Exception:
            continue
        if t + 59_999 < int(t0):
            continue
        if t >= int(t1):
            break
        out.append(r)
    return out


def _walk(tr: dict) -> dict | None:
    inst = str(tr["inst"])
    side = str(tr.get("side") or "short").lower()
    entry = float(tr.get("entry_px") or 0)
    et = int(tr["entry_ts"])
    xt = int(tr["exit_ts"])
    if entry <= 0 or xt <= et:
        return None
    rows = _bars_1m(inst, et, xt)
    if not rows:
        return {**tr, "path_ok": False, "n_1m": 0}

    peak = 0.0
    mae = 0.0
    peak_ts = et
    t_first_red = None
    t_first_mae1 = None
    t_first_mae2 = None
    t_arm = None  # first time mfe >= trail_arm
    # checkpoints at +30/60/120m: (peak_so_far, rc, mae)
    cps = {30: None, 60: None, 120: None, 180: None}
    # stall: while red, how long since last peak update
    max_stall_red_min = 0.0
    # first time peak_stall(60,1%) would fire
    t_ps60 = None
    t_ps90 = None
    t_mae_dom03 = None  # peak/mae < 0.3, hold>=30m, red
    t_dead60_c1 = None  # hold>=60m, peak<1%, red (dead_leg style)
    t_noarm90 = None  # hold>=90m never armed, red
    t_shallow_sl = None  # peak<1% and mae>=5% (approaching SL zone)

    for r in rows:
        try:
            t = int(float(r[0]))
            h = float(r[2])
            l = float(r[3])
            c = float(r[4])
        except Exception:
            continue
        t_bar = min(t + 59_999, xt - 1)
        if t_bar < et:
            continue
        hold_min = (t_bar - et) / 60_000.0
        if side == "long":
            fav = (h - entry) / entry
            adv = (entry - l) / entry
            rc = (c - entry) / entry
        else:
            fav = (entry - l) / entry
            adv = (h - entry) / entry
            rc = (entry - c) / entry
        if fav > peak + 1e-15:
            peak = float(fav)
            peak_ts = int(t)
        if adv > mae:
            mae = float(adv)
        if t_first_red is None and rc < -1e-8:
            t_first_red = hold_min
        if t_first_mae1 is None and mae >= 0.01 - 1e-15:
            t_first_mae1 = hold_min
        if t_first_mae2 is None and mae >= 0.02 - 1e-15:
            t_first_mae2 = hold_min
        if t_arm is None and peak >= TRAIL_ARM - 1e-15:
            t_arm = hold_min

        stall_min = (t_bar - peak_ts) / 60_000.0
        if rc < -1e-8:
            if stall_min > max_stall_red_min:
                max_stall_red_min = stall_min
            if (
                t_ps60 is None
                and peak < 0.01 - 1e-15
                and stall_min >= 60 - 1e-9
            ):
                t_ps60 = hold_min
            if (
                t_ps90 is None
                and peak < 0.015 - 1e-15
                and stall_min >= 90 - 1e-9
            ):
                t_ps90 = hold_min
            if (
                t_mae_dom03 is None
                and mae > 1e-8
                and hold_min >= 30 - 1e-9
                and (peak / mae) < 0.3 - 1e-15
            ):
                t_mae_dom03 = hold_min
            if (
                t_dead60_c1 is None
                and hold_min >= 60 - 1e-9
                and peak < 0.01 - 1e-15
            ):
                t_dead60_c1 = hold_min
            if (
                t_noarm90 is None
                and hold_min >= 90 - 1e-9
                and peak < TRAIL_ARM - 1e-15
            ):
                t_noarm90 = hold_min
        if (
            t_shallow_sl is None
            and peak < 0.01 - 1e-15
            and mae >= 0.05 - 1e-15
        ):
            t_shallow_sl = hold_min

        for k in cps:
            if cps[k] is None and hold_min + 1e-9 >= k:
                cps[k] = {
                    "peak": round(peak, 6),
                    "mae": round(mae, 6),
                    "rc": round(rc, 6),
                    "armed": peak >= TRAIL_ARM - 1e-15,
                }

    hold_h = float(tr.get("hold_h") or (xt - et) / 3_600_000.0)
    final_rc = float(tr.get("px_ret") or 0.0)
    return {
        **tr,
        "path_ok": True,
        "n_1m": len(rows),
        "mfe": round(peak, 6),
        "mae": round(mae, 6),
        "t_peak_min": round((peak_ts - et) / 60_000.0, 2),
        "t_first_red_min": None if t_first_red is None else round(t_first_red, 2),
        "t_mae1_min": None if t_first_mae1 is None else round(t_first_mae1, 2),
        "t_mae2_min": None if t_first_mae2 is None else round(t_first_mae2, 2),
        "t_arm_min": None if t_arm is None else round(t_arm, 2),
        "armed": peak >= TRAIL_ARM - 1e-15,
        "max_stall_red_min": round(max_stall_red_min, 2),
        "cp30": cps[30],
        "cp60": cps[60],
        "cp120": cps[120],
        "cp180": cps[180],
        "t_ps60": None if t_ps60 is None else round(t_ps60, 2),
        "t_ps90": None if t_ps90 is None else round(t_ps90, 2),
        "t_mae_dom03": None if t_mae_dom03 is None else round(t_mae_dom03, 2),
        "t_dead60_c1": None if t_dead60_c1 is None else round(t_dead60_c1, 2),
        "t_noarm90": None if t_noarm90 is None else round(t_noarm90, 2),
        "t_shallow_sl": None if t_shallow_sl is None else round(t_shallow_sl, 2),
        "hold_h": hold_h,
        "final_rc": final_rc,
        # approx early exit pnl if knife fires: scale by final px_ret vs path rc at fire
        # use margin * rc_at_fire as proxy (fee ignored for ranking knives)
    }


def _knife_screen(rows: list[dict], name: str, key: str) -> dict:
    """If path hit `key` timestamp before actual exit, pretend we flat at that
    bar's mark ≈ 0 (conservative: cut at 0 for red knives) — better: estimate
    recovered = -actual_pnl for losers that would have been cut while still
    losing less… Use simple: catch when key fired AND final pnl < 0;
    false when key fired AND final pnl >= 0.
    Net proxy: -catch_pnl - false_pnl (same as skip screens).
    """
    caught_l = [r for r in rows if float(r.get("pnl") or 0) < 0 and r.get(key) is not None]
    false_w = [r for r in rows if float(r.get("pnl") or 0) >= 0 and r.get(key) is not None]
    catch_pnl = sum(float(r["pnl"]) for r in caught_l)
    false_pnl = sum(float(r["pnl"]) for r in false_w)
    return {
        "rule": name,
        "catch_losers_n": len(caught_l),
        "catch_losers_pnl": round(catch_pnl, 1),
        "false_cut_n": len(false_w),
        "false_cut_pnl": round(false_pnl, 1),
        "net_if_cut": round(-catch_pnl - false_pnl, 1),
        "precision_n": round(len(caught_l) / max(1, len(caught_l) + len(false_w)), 3),
        "recall_losers": round(
            len(caught_l) / max(1, sum(1 for r in rows if float(r.get("pnl") or 0) < 0)),
            3,
        ),
    }


def _contrast(a: list[dict], b: list[dict], fields: list[str]) -> dict:
    out = {}
    for f in fields:
        xa = [float(r[f]) for r in a if r.get(f) is not None]
        xb = [float(r[f]) for r in b if r.get(f) is not None]
        out[f] = {"loser_or_A": _summ(xa), "winner_or_B": _summ(xb)}
    return out


def _cp_field(rows: list[dict], cp: str, field: str) -> list[float]:
    out = []
    for r in rows:
        d = r.get(cp)
        if isinstance(d, dict) and d.get(field) is not None:
            out.append(float(d[field]))
    return out


def main() -> None:
    raw = _load_trades()
    print(f"trades={len(raw)} walking 1m…", flush=True)
    walked: list[dict] = []
    miss = 0
    for i, tr in enumerate(raw):
        w = _walk(tr)
        if w is None or not w.get("path_ok"):
            miss += 1
            continue
        walked.append(w)
        if (i + 1) % 50 == 0:
            print(f"  {i+1}/{len(raw)} ok={len(walked)} miss={miss}", flush=True)
    print(f"done ok={len(walked)} miss={miss}", flush=True)

    losers = [r for r in walked if float(r["pnl"]) < 0]
    winners = [r for r in walked if float(r["pnl"]) >= 0]
    trail_w = [r for r in winners if str(r.get("reason")) == "trail"]
    hold2_l = [r for r in losers if float(r.get("hold_h") or 0) >= 2.0]
    sl_l = [r for r in losers if str(r.get("reason")) == "sl"]
    div_l = [r for r in losers if str(r.get("reason")) == "div_exit"]
    hold2_sl = [r for r in hold2_l if str(r.get("reason")) == "sl"]
    hold2_div = [r for r in hold2_l if str(r.get("reason")) == "div_exit"]

    fields = [
        "mfe",
        "mae",
        "t_peak_min",
        "hold_h",
        "max_stall_red_min",
        "final_rc",
    ]
    contrast = {
        "hold2_loser_vs_trail_win": _contrast(hold2_l, trail_w, fields),
        "sl_vs_trail_win": _contrast(sl_l, trail_w, fields),
        "div_vs_trail_win": _contrast(div_l, trail_w, fields),
        "all_loser_vs_trail_win": _contrast(losers, trail_w, fields),
    }
    # checkpoint peaks
    cp_contrast = {}
    for lab, A, B in [
        ("hold2_vs_trail", hold2_l, trail_w),
        ("sl_vs_trail", sl_l, trail_w),
    ]:
        cp_contrast[lab] = {}
        for cp in ("cp30", "cp60", "cp120"):
            cp_contrast[lab][cp] = {
                "peak_A": _summ(_cp_field(A, cp, "peak")),
                "peak_B": _summ(_cp_field(B, cp, "peak")),
                "mae_A": _summ(_cp_field(A, cp, "mae")),
                "mae_B": _summ(_cp_field(B, cp, "mae")),
                "rc_A": _summ(_cp_field(A, cp, "rc")),
                "rc_B": _summ(_cp_field(B, cp, "rc")),
                "armed_frac_A": round(
                    sum(
                        1
                        for r in A
                        if isinstance(r.get(cp), dict) and r[cp].get("armed")
                    )
                    / max(1, sum(1 for r in A if r.get(cp) is not None)),
                    3,
                ),
                "armed_frac_B": round(
                    sum(
                        1
                        for r in B
                        if isinstance(r.get(cp), dict) and r[cp].get("armed")
                    )
                    / max(1, sum(1 for r in B if r.get(cp) is not None)),
                    3,
                ),
            }

    # fraction facts
    def _frac(xs, pred):
        return round(sum(1 for r in xs if pred(r)) / max(1, len(xs)), 3)

    facts = {
        "n_walked": len(walked),
        "n_miss": miss,
        "n_losers": len(losers),
        "n_trail_w": len(trail_w),
        "n_hold2_losers": len(hold2_l),
        "n_hold2_sl": len(hold2_sl),
        "n_hold2_div": len(hold2_div),
        "hold2_armed_frac": _frac(hold2_l, lambda r: r.get("armed")),
        "trail_armed_frac": _frac(trail_w, lambda r: r.get("armed")),
        "sl_armed_frac": _frac(sl_l, lambda r: r.get("armed")),
        "hold2_mfe_lt_1pct": _frac(hold2_l, lambda r: float(r.get("mfe") or 0) < 0.01),
        "trail_mfe_lt_1pct": _frac(trail_w, lambda r: float(r.get("mfe") or 0) < 0.01),
        "hold2_ps60_would": _frac(hold2_l, lambda r: r.get("t_ps60") is not None),
        "trail_ps60_would": _frac(trail_w, lambda r: r.get("t_ps60") is not None),
        "sl_shallow_then_die": _frac(
            sl_l, lambda r: float(r.get("mfe") or 0) < 0.01
        ),
    }

    knives = [
        _knife_screen(walked, "ps60_cap1pct", "t_ps60"),
        _knife_screen(walked, "ps90_cap1.5pct", "t_ps90"),
        _knife_screen(walked, "mae_dom03_hold30", "t_mae_dom03"),
        _knife_screen(walked, "dead60_peak<1pct_red", "t_dead60_c1"),
        _knife_screen(walked, "noarm90_red", "t_noarm90"),
        _knife_screen(walked, "shallow_peak<1_mae>=5", "t_shallow_sl"),
    ]
    # also restrict knives to hold>=2h losers universe contrast
    knives_hold2 = [
        _knife_screen(hold2_l + trail_w, "ps60@hold2+trail", "t_ps60"),
        _knife_screen(hold2_l + trail_w, "noarm90@hold2+trail", "t_noarm90"),
        _knife_screen(hold2_l + trail_w, "dead60@hold2+trail", "t_dead60_c1"),
        _knife_screen(hold2_l + trail_w, "mae_dom03@hold2+trail", "t_mae_dom03"),
    ]
    knives.sort(key=lambda x: -float(x["net_if_cut"]))
    knives_hold2.sort(key=lambda x: -float(x["net_if_cut"]))

    # early separation: at 30/60m can we tell hold2 losers from trail winners?
    sep = {}
    for cp, thr_peak, thr_rc in [
        ("cp30", 0.01, 0.0),
        ("cp60", 0.01, 0.0),
        ("cp60", 0.015, -0.005),
        ("cp120", 0.02, 0.0),
    ]:
        name = f"{cp}_peak<{thr_peak}_rc<{thr_rc}"

        def pred(r, cp=cp, thr_peak=thr_peak, thr_rc=thr_rc):
            d = r.get(cp)
            if not isinstance(d, dict):
                return False
            return float(d["peak"]) < thr_peak and float(d["rc"]) < thr_rc

        tb = [r for r in hold2_l if pred(r)]
        fs = [r for r in trail_w if pred(r)]
        sep[name] = {
            "catch_hold2_n": len(tb),
            "catch_hold2_pnl": round(sum(float(r["pnl"]) for r in tb), 1),
            "false_trail_n": len(fs),
            "false_trail_pnl": round(sum(float(r["pnl"]) for r in fs), 1),
            "net": round(
                -sum(float(r["pnl"]) for r in tb) - sum(float(r["pnl"]) for r in fs),
                1,
            ),
            "precision": round(len(tb) / max(1, len(tb) + len(fs)), 3),
        }

    takeaway = (
        "If early checkpoints (30–60m) already separate hold2 losers from trail "
        "winners with high precision, propose that exit knife for Sep probe. "
        "If only late hold/ps60 separates, expect false cuts of slow trail — "
        "known weak on clean engine; prefer path-state (peak stall + never arm) "
        "over fixed countdown. Do not change recommend until probe passes."
    )

    payload = {
        "tag": TAG,
        "months": MONTHS,
        "trail_arm": TRAIL_ARM,
        "facts": facts,
        "contrast": contrast,
        "cp_contrast": cp_contrast,
        "knife_screens_all": knives,
        "knife_screens_hold2_vs_trail": knives_hold2,
        "early_sep_hold2_vs_trail": sep,
        "takeaway": takeaway,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"facts": facts, "top_knives": knives[:4], "sep": sep}, indent=2))
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
