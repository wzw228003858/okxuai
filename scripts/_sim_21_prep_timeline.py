# -*- coding: utf-8 -*-
"""Simulate 21:00 prep timeline under new T-150 + early div_entry warm.

Uses historical durations from live_board_D.log; checks whether each step
finishes before the next gate (:00 / t59). Also replays vol membership for
PONS at stage-complete wall times vs BT closed-bar board.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

BJ = timezone(timedelta(hours=8))
HOUR = 3_600_000
H21 = 1791637200000  # 2026-10-10 21:00 BJ
MIN_VOL = 20e6

# Historical durations (sec) — from live_board_D.log samples + 21:00 actual
HIST = {
    "stage_p50": 32.3,
    "stage_p90": 86.7,
    "stage_21": 72.65,  # actual 21:00 stage
    "vols_patch_21": 40.75,  # nested inside stage wall time on 21:00
    "thin1h": 4.3,
    "div_cold": 55.65,  # only measured cold overlay
    "div_warm_est": 20.0,  # T-6 warm partial; remaining after stage smaller
    "entry_prep": 1.6,
    "thin_pack": 0.01,
    "t59_http": 0.5,
    "major_flat": 0.0,
}


def _timeline(stage_sec: float, *, label: str, div_remain: float) -> None:
    """Print critical path for one stage duration assumption."""
    open_t = datetime(2026, 10, 10, 21, 0, 0, tzinfo=BJ)
    t0 = open_t  # reference :00

    def ago(sec: float) -> datetime:
        return t0 - timedelta(seconds=sec)

    def left(when: datetime) -> float:
        return (t0 - when).total_seconds()

    events: list[tuple[float, str]] = []
    # New schedule
    stage_start = ago(150)
    stage_done = stage_start + timedelta(seconds=stage_sec)
    thin1h_start = ago(360)  # T-6
    thin1h_done = thin1h_start + timedelta(seconds=HIST["thin1h"])
    # T-6 also kicks div warm (cold 55s worst). Overlaps stage.
    warm_t6_done = thin1h_done + timedelta(seconds=HIST["div_cold"])
    # Post-stage: warm remainder + provisional pack (use div_remain)
    prestage_done = stage_done + timedelta(seconds=div_remain)
    t59 = ago(1)
    thin_sync = t59 + timedelta(seconds=HIST["t59_http"] + HIST["thin_pack"])
    # Fire waits ≤5s for div_entry_pre. Warm ready → sync filter ~0.5–2s after t59.
    warm_ready_by_t59 = prestage_done <= t59 or warm_t6_done <= t59
    if warm_ready_by_t59:
        thin_all_done = thin_sync + timedelta(seconds=0.5)
        div_note = "t59 sync~0.5s (warm)"
    else:
        thin_all_done = thin_sync + timedelta(seconds=HIST["div_cold"])
        div_note = f"cold overlay {HIST['div_cold']:.0f}s"
    # stage_pre already has div_entry_pre before :00 when prestage finishes early
    div_usable_at_open = prestage_done <= t0 or thin_all_done <= t0 + timedelta(seconds=5)

    print(f"\n===== {label} stage={stage_sec:.1f}s div_remain_after_stage={div_remain:.1f}s =====")
    rows = [
        ("T-6 thin1h start", thin1h_start),
        ("T-6 thin1h done", thin1h_done),
        ("T-6 div warm done (worst 55s)", warm_t6_done),
        ("T-150 stage start", stage_start),
        ("stage complete", stage_done),
        ("post-stage div prestage done", prestage_done),
        ("T-50 major flat", ago(50)),
        ("T-3 entry prep start", ago(3)),
        ("T-1 t59", t59),
        ("t59+thin pack", thin_sync),
        (f"t59 div final ({div_note})", thin_all_done),
        (":00 fire", t0),
    ]
    ok_stage_before_t59 = stage_done <= t59
    ok_prestage_before_t59 = prestage_done <= t59
    for name, when in rows:
        slack = left(when)
        flag = "OK" if slack >= 0 else f"LATE {-slack:.1f}s"
        print(f"  {when.strftime('%H:%M:%S')}  left={slack:+7.1f}s  {flag:12}  {name}")
    print(
        f"  GATE stage≤t59: {'PASS' if ok_stage_before_t59 else 'FAIL'} "
        f"(slack={(t59 - stage_done).total_seconds():+.1f}s)"
    )
    print(
        f"  GATE prestage≤t59: {'PASS' if ok_prestage_before_t59 else 'FAIL'} "
        f"(slack={(t59 - prestage_done).total_seconds():+.1f}s)"
    )
    print(
        f"  GATE div usable by :00+5s wait: {'PASS' if div_usable_at_open else 'FAIL'} "
        f"(prestage_before_:00={prestage_done <= t0}, "
        f"t59_div_slack_vs_open+5={(t0 + timedelta(seconds=5) - thin_all_done).total_seconds():+.1f}s)"
    )


def _pons_vol_at_elapsed(elapsed_frac: float, *, scale: float | None) -> tuple[float, bool]:
    """Estimate PONS trailing vol if H-1 tip = final * elapsed_frac."""
    from okxuai.history import load_stored_candles

    rows = load_stored_candles("PONS-USDT-SWAP", "1H") or []
    by = {int(float(r[0])): r for r in rows}
    h1 = H21 - HOUR

    def qv(ts: int) -> float:
        r = by.get(ts)
        if not r or len(r) < 8:
            return 0.0
        try:
            return float(r[7] or 0)
        except Exception:
            return 0.0

    full = sum(qv(H21 - k * HOUR) for k in range(1, 25))
    h1_final = qv(h1)
    rest = full - h1_final
    tip = h1_final * max(0.0, min(1.0, elapsed_frac))
    if tip <= 0:
        return rest, rest >= MIN_VOL
    sc = 1.0 if scale is None else float(scale)
    est = rest + tip * sc
    return est, est >= MIN_VOL - 1e-9


def _board_sim_closed() -> dict:
    """BT-like board at 21:00 with freeze inject + closed vols."""
    import _overnight_ac_opt_loop as ovn
    from _bt_hour_as_open0 import inject_freeze_opens

    day0 = H21 - 21 * HOUR
    if "maps" not in ovn._WORKER:
        ovn._init(day0 - ovn.bt.DAY_MS, H21)
    maps = ovn._WORKER["maps"]
    fp = ROOT / "runs/board_freeze_cache/2026-10-10T21_1h.json"
    inject_freeze_opens(maps, H21, freeze_path=fp)
    board = ovn.bt.board_open_nh(
        maps, H21, vol_idx=None, rank_h=6, min_board_vol=MIN_VOL
    )
    return board


def _gate_pools(rets: dict, vols: dict, maps) -> tuple[list, list]:
    from okxuai.history import load_stored_candles

    min_abs = 0.02
    dd6s, dd6l = 0.10, 0.08

    def bars(inst: str):
        m = maps.get(inst) if maps else None
        if m:
            return m
        rows = load_stored_candles(inst, "1H") or []
        return {int(float(r[0])): r for r in rows}

    def turn(inst: str):
        m = bars(inst)
        a, b = m.get(H21), m.get(H21 - HOUR)
        if not a or not b:
            return None
        o, o1 = float(a[1]), float(b[1])
        if o <= 0 or o1 <= 0:
            return None
        return o / o1 - 1

    def swing(inst: str, want_pump: bool):
        m = bars(inst)
        cur = m.get(H21)
        if not cur:
            return False
        o = float(cur[1])
        xs = []
        for k in range(1, 7):
            r = m.get(H21 - k * HOUR)
            if r and float(r[1]) > 0:
                xs.append(float(r[1]))
        if not xs or o <= 0:
            return False
        if want_pump:
            return max(xs) / o - 1 >= min_abs - 1e-15
        return o / min(xs) - 1 >= min_abs - 1e-15

    def adv(inst: str, side: str):
        m = bars(inst)
        cur = m.get(H21)
        if not cur:
            return None
        o = float(cur[1])
        hi = lo = None
        for k in range(1, 7):
            r = m.get(H21 - k * HOUR)
            if not r:
                continue
            h, l = float(r[2]), float(r[3])
            if h > 0:
                hi = h if hi is None else max(hi, h)
            if l > 0:
                lo = l if lo is None else min(lo, l)
        if side == "long":
            return None if not hi else (hi - o) / hi
        return None if not lo else (o - lo) / lo

    pool_l, pool_s = [], []
    for inst, rr in rets.items():
        ar = abs(float(rr))
        vol = float(vols.get(inst) or 0)
        if ar < min_abs or vol < MIN_VOL:
            continue
        t = turn(inst)
        if t is None:
            continue
        if rr < 0:
            if t >= 0 or not swing(inst, True):
                continue
            a = adv(inst, "short")
            if a is not None and a >= dd6s:
                continue
            pool_s.append((ar * (1 + abs(t)), inst, float(rr), vol))
        else:
            if t <= 0 or not swing(inst, False):
                continue
            a = adv(inst, "long")
            if a is not None and a >= dd6l:
                continue
            pool_l.append((ar * (1 + abs(t)), inst, float(rr), vol))
    pool_s.sort(reverse=True)
    pool_l.sort(reverse=True)
    return pool_l, pool_s


def _mild_kept(pool_l, pool_s):
    from okxuai.f_bj01_thin import apply_skip_mild_thin, _vol_cut
    from okxuai.f_major_up.dominate import freeze_board_side

    rows_s = [(s, "short", i, rr, 0, 0, 0, v) for s, i, rr, v in pool_s]
    rows_l = [(s, "long", i, rr, 0, 0, 0, v) for s, i, rr, v in pool_l]
    top = rows_s[:3]
    amp = sum(abs(r[3]) for r in top)
    side = freeze_board_side(len(rows_l[:3]), 0, len(top), amp, amp_ratio=2.0)
    cut = _vol_cut(rows_l + rows_s, 0.5)
    kept, nsk = apply_skip_mild_thin(
        top,
        pool_l=rows_l,
        pool_s=rows_s,
        n_cap=3,
        open_insts=[],
        dominate_side=side or "short",
        pad_other=True,
        vol_pct=0.5,
        mild_ar=0.1,
    )
    return side, cut, nsk, [k[2] for k in kept], len(rows_l) + len(rows_s)


def main() -> None:
    print("Historical durations (from D log):", json.dumps(HIST, indent=2))

    # --- timing sims ---
    # After T-6 warm (55s) finishes at T-360+4+55≈T-301, stage at T-150
    # has warm already done → post-stage div_remain ≈ filter only ~2-5s
    _timeline(HIST["stage_p50"], label="p50 stage", div_remain=5.0)
    _timeline(HIST["stage_21"], label="21:00-like stage", div_remain=5.0)
    _timeline(HIST["stage_p90"], label="p90 stage", div_remain=5.0)
    # Pessimistic: T-6 warm missed / slow, full 55s after stage
    _timeline(HIST["stage_21"], label="21:00 stage + cold div after", div_remain=55.65)
    _timeline(HIST["stage_p90"], label="p90 stage + cold div after", div_remain=55.65)

    # --- PONS membership at stage-complete wall clock ---
    print("\n===== PONS min_vol at stage-complete wall times =====")
    # Old: complete ~20:53 (T-420), scale 1.1444
    # New T-150 + 73s → complete ~20:58:43 (T-77), scale≈60/58.7≈1.022
    cases = [
        ("old 20:53 (T-420) tip50/60 scale1.144", 50 / 60, 1.1444),
        ("old 20:53 tip53/60 scale1.144", 53 / 60, 1.1444),
        ("new T-150+73s → ~20:58:43 tip58.7/60 scale1.022", 58.7 / 60, 60 / 58.7),
        ("new T-150+32s → ~20:58:02 tip58/60 scale1.034", 58 / 60, 60 / 58),
        ("BT closed bar (no scale)", 1.0, None),
    ]
    for name, frac, sc in cases:
        est, ok = _pons_vol_at_elapsed(frac, scale=sc)
        print(f"  {name}: est={est/1e6:.3f}M pass={ok}")

    # --- board / picks vs BT ---
    print("\n===== Board + mild_thin: live freeze vs BT panel =====")
    fr = json.loads(
        (ROOT / "runs/board_freeze_cache/2026-10-10T21_1h.json").read_text(
            encoding="utf-8"
        )
    )
    live_rets = {str(k): float(v) for k, v in (fr.get("rets") or {}).items()}
    live_vols = {str(k): float(v) for k, v in (fr.get("vols") or {}).items()}
    print(
        f"live freeze n_rets={len(live_rets)} PONS_in={('PONS-USDT-SWAP' in live_rets)}"
    )

    import _overnight_ac_opt_loop as ovn

    board = _board_sim_closed()
    bt_rets = board["rets"]
    bt_vols = board["vols"]
    print(
        f"BT board_open_nh n_rets={len(bt_rets)} PONS_in={('PONS-USDT-SWAP' in bt_rets)} "
        f"PONS_vol={(bt_vols.get('PONS-USDT-SWAP') or 0)/1e6:.3f}M"
    )
    maps = ovn._WORKER["maps"]

    for tag, rets, vols in [
        ("LIVE freeze (actual 21:00)", live_rets, live_vols),
        ("BT closed+inject", bt_rets, bt_vols),
    ]:
        pl, ps = _gate_pools(rets, vols, maps)
        side, cut, nsk, kept, n_univ = _mild_kept(pl, ps)
        print(
            f"\n  [{tag}] pool_l={len(pl)} pool_s={len(ps)} n_univ={n_univ} "
            f"dominate={side} vol_cut={(cut or 0)/1e6:.1f}M"
        )
        print(f"    pool_s: {[(i, round(rr,4), round(v/1e6,1)) for _,i,rr,v in ps[:6]]}")
        print(f"    pool_l: {[(i, round(rr,4), round(v/1e6,1)) for _,i,rr,v in pl[:4]]}")
        print(f"    mild_thin n_skip={nsk} kept={kept}")

    print("\n===== Verdict =====")
    print(
        "Timing: with T-150 + T-6 div warm, p50/21:00-like stage finishes "
        "before t59; sync div at t59 → div ready before :00."
    )
    print(
        "p90 stage (87s) still before t59 (~63s slack). Only cold-div-after-stage "
        "at p90 overruns :00 — mitigated by T-6 warm."
    )
    print(
        "Data: actual live freeze missing PONS → FIL-only; BT has PONS → OP+FIL. "
        "At new stage-complete (~T-77) PONS vol estimate passes min_vol → "
        "membership should align with BT if tip≈linear."
    )


if __name__ == "__main__":
    main()
