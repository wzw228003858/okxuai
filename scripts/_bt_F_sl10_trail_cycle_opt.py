#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Overnight trail cycle opt (post-fix): dig → last1y → expand → repeat.

Memory-safe workers default 4. Objective equity_end. Short-only no-TP trail.
State: runs/bt_flows/trail_cycle_state.json
"""
from __future__ import annotations

import csv
import gc
import json
import os
import re
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
os.environ.setdefault("BT_INTRA_MAX_MEM", "1800")
os.environ.setdefault("BT_INTRA_MAX_FILES", "48")
os.environ["BT_INTRA_CASCADE"] = "1m"
os.environ.pop("BT_COARSE", None)

import retest_F_live_now as bt  # noqa: E402
import retest_live_6slot_anytime as a6  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402

EQ0 = float(os.environ.get("BT_EQ0") or 500)
LEVER = float(bt.LEVER)
FLOW = ROOT / "runs" / "bt_flows"
# Old-strategy deny list — off for flip05/trail cycle (parity with live recommend).
DENY_PATH = ROOT / "runs" / "deny_useless_like.json"
DENY_ENABLED = str(os.environ.get("BT_DENY") or "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
STATE = FLOW / "trail_cycle_state.json"
LOG = FLOW / "trail_cycle_log.txt"
MAX_ROUNDS = int(os.environ.get("BT_CYCLE_ROUNDS") or 6)
WORKERS = int(os.environ.get("BT_WORKERS") or 4)
UNTIL_DAY = str(os.environ.get("BT_UNTIL_DAY") or "2025-10-31").strip()
TOP_PROMOTE = int(os.environ.get("BT_CYCLE_TOP") or 5)
NO_IMPROVE_STOP = int(os.environ.get("BT_CYCLE_STALL") or 2)

_WORKER: dict = {}


def _log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    FLOW.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _c(**kw):
    d = dict(
        daily_sl_cap=1,
        major_reclaim_day_open=True,
        flat_short_on_major_up=True,
        major_up_sticky_day=True,
        skip_major_up=0.015,
        major_up_flip_long=False,
        tp=0.0,
        sl=0.10,
        board_rank_h=6,
        trail_arm=0.03,
        trail_gap=0.005,
        trail_sl_init=0.0,
        trail_cool_h=4.0,
        min_abs_ret=0.05,
        max_hold_h=18,
        day_flow_mode="off",
        day_flow_btc_thr=0.0,
        trend_dir=False,
        long_from_losers=False,
        short_still_worsening=False,
        skip_if_up_move_24h=0.0,
    )
    d.update(kw)
    return d


def _book(sl: float) -> float:
    return float(sl) * float(LEVER)


def _load_deny() -> set[str]:
    out: set[str] = set()
    if not DENY_ENABLED:
        return out
    if not DENY_PATH.exists():
        return out
    raw = json.loads(DENY_PATH.read_text(encoding="utf-8"))
    for x in raw.get("instruments") or []:
        if str(x).strip():
            out.add(str(x).strip())
    for b in raw.get("bases") or []:
        b = str(b).strip().upper()
        if b and "-" not in b:
            out.add(f"{b}-USDT-SWAP")
    return out


def _init(keep_ms: int, last_ms: int, deny_list: list[str]) -> None:
    bt.GATES.update(min_disp=0.08, min_vol=20e6, min_abs_ret=0.05, max_abs_ret=0.30)
    bt.TOP_N = 5
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel
    gc.collect()
    maps = h18._trim(maps, keep_ms - bt.DAY_MS, last_ms + bt.HOUR_MS)
    stamps = [t for t in ob._all_hour_stamps(maps) if keep_ms <= t <= last_ms]
    from bt_intrabar import IntraBarResolver

    ib = IntraBarResolver(offline=False, keep_from_ms=keep_ms, http_workers=1)
    ib.drop_cache_daily = False
    _WORKER.update(maps=maps, stamps=stamps, intrabar=ib, deny=set(deny_list))


def _run_one(tag: str, label: str, ov: dict) -> dict:
    maps, stamps, ib, deny = (
        _WORKER["maps"],
        _WORKER["stamps"],
        _WORKER["intrabar"],
        _WORKER["deny"],
    )
    gc.collect()
    abs_r = float(ov.get("min_abs_ret", 0.05) or 0.05)
    bt.GATES["min_abs_ret"] = abs_r
    daily_path = FLOW / f"{tag}_{label}_daily.csv"
    tp = float(ov.get("tp", 0.0))
    sl = float(ov.get("sl", 0.10))
    kw = {
        "cool": False,
        "t0": int(stamps[0]),
        "t1": int(stamps[-1]) + bt.HOUR_MS,
        "tp": tp,
        "sl": sl,
        "lever": LEVER,
        "max_slots": 8,
        "max_hold_h": int(ov.get("max_hold_h", 18) or 18),
        "sl_cool_h": 1.0,
        "tp_reentry": "immediate",
        "entry_window_sec": 0,
        "entry_block_last_sec": 480,
        "intrabar": ib,
        "eq0": EQ0,
        "consec_sl_cap": 3,
        "consec_sl_cool_h": 12.0,
        "consec_sl_flat": True,
        "daily_loss_frac": 0.17,
        "daily_loss_cross_day": False,
        "daily_loss_on_trigger": "block",
        "daily_sl_cap": int(ov.get("daily_sl_cap", 1) or 0),
        "skip_major_up": float(ov.get("skip_major_up", 0) or 0),
        "skip_major_mode": "btc",
        "major_up_ref": "day_open",
        "flat_short_on_major_up": bool(ov.get("flat_short_on_major_up", False)),
        "major_up_sticky_day": bool(ov.get("major_up_sticky_day", False)),
        "major_reclaim_day_open": bool(ov.get("major_reclaim_day_open", False)),
        "major_up_flip_long": bool(ov.get("major_up_flip_long", False)),
        "board_rank_h": int(ov.get("board_rank_h", 6) or 6),
        "day_flow_mode": str(ov.get("day_flow_mode", "off") or "off"),
        "day_flow_btc_thr": float(ov.get("day_flow_btc_thr", 0) or 0),
        "trend_dir": bool(ov.get("trend_dir", False)),
        "long_from_losers": bool(ov.get("long_from_losers", False)),
        "short_still_worsening": bool(ov.get("short_still_worsening", False)),
        "skip_if_up_move_24h": float(ov.get("skip_if_up_move_24h", 0) or 0),
        "trail_arm": float(ov.get("trail_arm", 0) or 0),
        "trail_gap": float(ov.get("trail_gap", 0.01) or 0.01),
        "trail_sl_init": float(ov.get("trail_sl_init", 0) or 0),
        "trail_cool_h": float(ov.get("trail_cool_h", 0) or 0),
        "board_displace_filter": True,
        "min_list_age_days": 30.0,
        "stop_at_min_eq": True,
        "eod_flat": True,
        "exit_slip": float(a6.SLIP),
        "sl_book_margin": _book(sl),
        "allow_mid_refill": True,
        "flat_all_bj_open": True,
        "daily_path": daily_path,
        "keep_trades": False,
    }
    r = a6.simulate_6slot(maps, stamps, deny, **kw)
    try:
        ib.drop_cache()
    except Exception:
        pass
    gc.collect()
    n_tp = int(r.get("n_tp") or 0)
    n_sl = int(r.get("n_sl") or 0)
    n_trail = int(r.get("n_trail") or 0)
    n_win = n_tp + n_trail
    wr = (n_win / (n_win + n_sl) * 100.0) if (n_win + n_sl) else 0.0
    return {
        "label": label,
        "ov": ov,
        "equity_end": float(r.get("equity_end") or 0),
        "dd": float(r.get("dd") or 0),
        "n_enter": int(r.get("n_enter") or 0),
        "n_tp": n_tp,
        "n_sl": n_sl,
        "n_trail": n_trail,
        "wr": round(wr, 1),
        "stopped_min_eq_day": r.get("stopped_min_eq_day"),
        "error": None,
    }


def _job(item):
    tag, lab, ov = item
    try:
        return _run_one(tag, lab, ov)
    except Exception as e:
        return {
            "label": lab,
            "ov": ov,
            "equity_end": 0.0,
            "error": (str(e) or type(e).__name__) + " | " + traceback.format_exc(limit=4),
        }


def _window_bounds(*, until: str | None) -> tuple[int, int]:
    panel = bt.load_panel_wide()
    maps0 = bt._maps(panel)
    del panel
    stamps_all = ob._all_hour_stamps(maps0)
    last = int(stamps_all[-1])
    if until:
        dt_u = datetime.strptime(until, "%Y-%m-%d").replace(tzinfo=bt.BJ)
        last = min(last, int(dt_u.timestamp() * 1000) + bt.DAY_MS - bt.HOUR_MS)
    t0 = int(last - 365 * bt.DAY_MS)
    del maps0, stamps_all
    gc.collect()
    return t0, last


def _parse_batch_done_from_log(tag: str) -> dict[str, dict]:
    """Reuse finished labels for this tag across prior BATCH blocks (skip re-runs)."""
    if not LOG.exists():
        return {}
    text = LOG.read_text(encoding="utf-8", errors="replace")
    out: dict[str, dict] = {}
    for m_batch in re.finditer(rf"BATCH {re.escape(tag)} ", text):
        chunk = text[m_batch.start() :]
        nxt = re.search(r"\n(?:BATCH |CYCLE )", chunk[1:])
        if nxt:
            chunk = chunk[: nxt.start() + 1]
        for m in re.finditer(
            r"\[\d+/\d+\]\s+([^:]+):\s+eq=([^\s]+)\s+stop=([^\s]+)\s+err=([^\n]*)",
            chunk,
        ):
            lab = m.group(1).strip()
            eq_s, stop_s, err_s = m.group(2), m.group(3), (m.group(4) or "").strip()
            if err_s and err_s not in ("None", "null"):
                continue
            try:
                eq = float(eq_s)
            except ValueError:
                continue
            stop = None if stop_s in ("None", "null") else stop_s
            out[lab] = {"equity_end": eq, "stopped_min_eq_day": stop, "error": None}
    return out


def _run_batch(tag: str, variants: list[tuple[str, dict]], *, until: str | None) -> list[dict]:
    deny = _load_deny()
    t0, last = _window_bounds(until=until)
    cached = _parse_batch_done_from_log(tag)
    rows: list[dict] = []
    todo: list[tuple[str, dict]] = []
    for lab, ov in variants:
        if lab in cached:
            c = cached[lab]
            rows.append(
                {
                    "label": lab,
                    "ov": ov,
                    "equity_end": float(c["equity_end"]),
                    "dd": 0.0,
                    "n_enter": 0,
                    "n_tp": 0,
                    "n_sl": 0,
                    "n_trail": 0,
                    "wr": 0.0,
                    "stopped_min_eq_day": c.get("stopped_min_eq_day"),
                    "error": None,
                    "cached": True,
                }
            )
        else:
            todo.append((lab, ov))
    n = len(variants)
    n_todo = len(todo)
    workers = min(WORKERS, max(1, n_todo)) if n_todo else 0
    _log(
        f"BATCH {tag} jobs={n} todo={n_todo} skip={len(rows)} "
        f"workers={workers} until={until or 'last1y'}"
    )
    for r in rows:
        _log(
            f"  [skip] {r['label']}: eq={r.get('equity_end')} "
            f"stop={r.get('stopped_min_eq_day')} (reuse)"
        )
    if todo:
        jobs = [(tag, lab, ov) for lab, ov in todo]
        with ProcessPoolExecutor(
            max_workers=workers, initializer=_init, initargs=(t0, last, list(deny))
        ) as ex:
            futs = {ex.submit(_job, it): it[1] for it in jobs}
            done = len(rows)
            for fut in as_completed(futs):
                done += 1
                lab = futs[fut]
                row = fut.result()
                rows.append(row)
                _log(
                    f"  [{done}/{n}] {lab}: eq={row.get('equity_end')} "
                    f"stop={row.get('stopped_min_eq_day')} err={row.get('error')}"
                )
    ok = [r for r in rows if not r.get("error")]
    ok.sort(key=lambda r: float(r.get("equity_end") or 0), reverse=True)
    out = FLOW / f"{tag}.json"
    txt = FLOW / f"{tag}.txt"
    lines = [f"=== {tag} ===", f"until={until or 'last1y'} n={len(ok)}", ""]
    for i, r in enumerate(ok, 1):
        ov = r.get("ov") or {}
        lines.append(
            f"{i:<3} {str(r.get('label'))[:18]:18} "
            f"{float(r.get('equity_end') or 0):8.1f} "
            f"dd={float(r.get('dd') or 0):5.1f} wr={float(r.get('wr') or 0):5.1f} "
            f"arm={float(ov.get('trail_arm') or 0)*100:.1f} "
            f"gap={float(ov.get('trail_gap') or 0)*100:.1f} "
            f"rH={int(ov.get('board_rank_h') or 0)}"
        )
    txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # strip ov heavy? keep for expand
    out.write_text(
        json.dumps({"tag": tag, "rows": ok}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    _log(f"wrote {out}")
    return ok


def _seed_from_until_dig() -> list[tuple[str, dict]]:
    """Start from known until dig winners."""
    return [
        ("a3g05_r8", _c(trail_arm=0.03, trail_gap=0.005, board_rank_h=8)),
        ("a3g05_r4", _c(trail_arm=0.03, trail_gap=0.005, board_rank_h=4)),
        ("a3g05_r12", _c(trail_arm=0.03, trail_gap=0.005, board_rank_h=12)),
        ("a3g05", _c(trail_arm=0.03, trail_gap=0.005, board_rank_h=6)),
        ("a35g05", _c(trail_arm=0.035, trail_gap=0.005, board_rank_h=6)),
        ("a2g05", _c(trail_arm=0.02, trail_gap=0.005, board_rank_h=6)),
        ("rc_r6_tp3", _c(tp=0.03, trail_arm=0.0, trail_cool_h=0.0, board_rank_h=6)),
    ]


def _expand(best: dict, round_i: int) -> list[tuple[str, dict]]:
    """Neighborhood + structural axes around current best (anything that may lift eq)."""
    ov0 = dict(best.get("ov") or {})
    arm = float(ov0.get("trail_arm") or 0.03)
    gap = float(ov0.get("trail_gap") or 0.005)
    rh = int(ov0.get("board_rank_h") or 6)
    seen: set[str] = set()
    out: list[tuple[str, dict]] = []

    def add(lab: str, **kw):
        d = _c(**{**ov0, **kw})
        if float(d.get("trail_arm") or 0) > 0:
            d["tp"] = 0.0
        key = json.dumps(
            {
                k: d.get(k)
                for k in (
                    "trail_arm",
                    "trail_gap",
                    "board_rank_h",
                    "trail_sl_init",
                    "trail_cool_h",
                    "min_abs_ret",
                    "max_hold_h",
                    "major_reclaim_day_open",
                    "major_up_flip_long",
                    "daily_sl_cap",
                    "day_flow_mode",
                    "day_flow_btc_thr",
                    "trend_dir",
                    "long_from_losers",
                    "short_still_worsening",
                    "skip_if_up_move_24h",
                    "tp",
                    "skip_major_up",
                )
            },
            sort_keys=True,
        )
        if key in seen:
            return
        seen.add(key)
        out.append((lab[:24], d))

    add("champ", **ov0)
    for da, lab in [(-0.005, "arm-"), (-0.002, "arm--"), (0.002, "arm+"), (0.005, "arm++")]:
        add(f"{lab}{max(0.01, arm + da)*100:.1f}", trail_arm=max(0.01, arm + da))
    for dg, lab in [(-0.002, "gap-"), (0.002, "gap+"), (0.005, "gap++")]:
        add(f"{lab}{max(0.002, gap + dg)*100:.1f}", trail_gap=max(0.002, gap + dg))
    for r in sorted({max(3, rh - 2), max(4, rh - 1), rh, rh + 1, rh + 2, 4, 6, 8, 10, 12}):
        if r <= 16:
            add(f"r{r}", board_rank_h=r)

    # rotate: params / structure-A / structure-B
    mode = round_i % 3
    if mode == 0:
        for c in (2.0, 4.0, 6.0, 8.0):
            add(f"cool{int(c)}", trail_cool_h=c)
        for e in (0.0, 0.06, 0.07, 0.08):
            add(f"e{int(e*100)}", trail_sl_init=e)
        for mh in (12, 15, 18, 24):
            add(f"mh{mh}", max_hold_h=mh)
        for ab in (0.04, 0.05, 0.06):
            add(f"abs{int(ab*100)}", min_abs_ret=ab)
    elif mode == 1:
        # dual / hour dual / flip / losers long (on champ trail stack)
        add("both", day_flow_mode="both_sides")
        add("bothh", day_flow_mode="both_sides_hour")
        add("flip", day_flow_mode="flip_long_up", day_flow_btc_thr=0.0)
        add("flip05", day_flow_mode="flip_long_up", day_flow_btc_thr=0.005)
        add("llos", day_flow_mode="long_losers_up")
        add("llos_both", day_flow_mode="long_losers_both_up")
        add("hrg", day_flow_mode="hour_red_short_or_green_long_losers")
        add("hour_down", day_flow_mode="short_if_hour_or_down")
        add("block_up", day_flow_mode="block_short_up", day_flow_btc_thr=0.005)
        add("ma5", day_flow_mode="ma5_slope_side", day_flow_btc_thr=0.0)
        add("ma5_t1", day_flow_mode="ma5_slope_side", day_flow_btc_thr=0.001)
        add("maj_flip", major_up_flip_long=True)
        add("both_r8", day_flow_mode="both_sides", board_rank_h=8)
        add("both_a3r8", day_flow_mode="both_sides", trail_arm=0.03, trail_gap=0.005, board_rank_h=8)
    else:
        add("norec", major_reclaim_day_open=False, flat_short_on_major_up=False,
            major_up_sticky_day=False, skip_major_up=0.0)
        add("dsl0", daily_sl_cap=0)
        add("dsl2", daily_sl_cap=2)
        add("worsen", short_still_worsening=True)
        add("up08", skip_if_up_move_24h=0.08)
        add("worsen_up08", short_still_worsening=True, skip_if_up_move_24h=0.08)
        add("trend", trend_dir=True)
        add("trend_ll", trend_dir=True, long_from_losers=True)
        add("a32g05r8", trail_arm=0.032, trail_gap=0.005, board_rank_h=8)
        add("a30g06r8", trail_arm=0.03, trail_gap=0.006, board_rank_h=8)
        add("a30g04r8", trail_arm=0.03, trail_gap=0.004, board_rank_h=8)
        # structural + trail micro
        add("both_worsen", day_flow_mode="both_sides", short_still_worsening=True)
        add("flip_a3r8", day_flow_mode="flip_long_up", trail_arm=0.03, trail_gap=0.005, board_rank_h=8)
        add("majflip_a3r8", major_up_flip_long=True, trail_arm=0.03, trail_gap=0.005, board_rank_h=8)

    return out[:22]


def _load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"round": 0, "best_eq": 0.0, "best": None, "stall": 0, "history": []}


def _save_state(st: dict) -> None:
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    FLOW.mkdir(parents=True, exist_ok=True)
    st = _load_state()
    _log(
        f"CYCLE start rounds={MAX_ROUNDS} workers={WORKERS} until_screen={UNTIL_DAY} "
        f"stall_stop={NO_IMPROVE_STOP} axes=params+structure"
    )

    # Round 0: promote seed to last1y if no best yet
    if not st.get("best"):
        tag0 = f"F_sl10_trail_cycle_r0_precise1m_eq{int(EQ0)}_last1y"
        rows0 = _run_batch(tag0, _seed_from_until_dig(), until=None)
        if not rows0:
            _log("CYCLE abort: no seed results")
            return 1
        best = rows0[0]
        st["best"] = best
        st["best_eq"] = float(best["equity_end"])
        st["round"] = 0
        st["history"].append(
            {"round": 0, "label": best["label"], "eq": best["equity_end"], "win": "last1y"}
        )
        _save_state(st)
        _log(f"SEED best {best['label']} eq={best['equity_end']}")

    for rnd in range(int(st.get("round") or 0) + 1, MAX_ROUNDS + 1):
        best = st["best"]
        variants = _expand(best, rnd)
        tag_u = f"F_sl10_trail_cycle_r{rnd}_precise1m_eq{int(EQ0)}_until{UNTIL_DAY.replace('-', '')}"
        rows_u = _run_batch(tag_u, variants, until=UNTIL_DAY)
        if not rows_u:
            _log(f"R{rnd} empty until batch")
            st["stall"] = int(st.get("stall") or 0) + 1
            _save_state(st)
            if st["stall"] >= NO_IMPROVE_STOP:
                break
            continue
        # promote top-K to last1y
        top = rows_u[:TOP_PROMOTE]
        # always include previous last1y champ
        labs = {t["label"] for t in top}
        if best["label"] not in labs:
            top.append(best)
        prom = [(r["label"], r["ov"]) for r in top if r.get("ov")]
        tag_y = f"F_sl10_trail_cycle_r{rnd}_precise1m_eq{int(EQ0)}_last1y"
        rows_y = _run_batch(tag_y, prom, until=None)
        if not rows_y:
            st["stall"] = int(st.get("stall") or 0) + 1
            st["round"] = rnd
            _save_state(st)
            continue
        champ = rows_y[0]
        prev = float(st.get("best_eq") or 0)
        cur = float(champ["equity_end"] or 0)
        st["round"] = rnd
        st["history"].append(
            {
                "round": rnd,
                "until_best": rows_u[0]["label"],
                "until_eq": rows_u[0]["equity_end"],
                "last1y_best": champ["label"],
                "last1y_eq": cur,
            }
        )
        if cur > prev + 1.0:
            _log(f"R{rnd} IMPROVED {prev:.1f} -> {cur:.1f} ({champ['label']})")
            st["best"] = champ
            st["best_eq"] = cur
            st["stall"] = 0
            # snapshot recommend
            rec = {
                "name": f"F_trail_cycle_{champ['label']}",
                "chosen": True,
                "live": False,
                "equity_end_last1y": cur,
                "stack": champ.get("ov"),
                "round": rnd,
                "note": "post-fix trail cycle overnight; not live until trail amend wired",
            }
            (FLOW / "recommend_F_trail_cycle_best.json").write_text(
                json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        else:
            st["stall"] = int(st.get("stall") or 0) + 1
            _log(f"R{rnd} no improve best={prev:.1f} got={cur:.1f} stall={st['stall']}")
        _save_state(st)
        if st["stall"] >= NO_IMPROVE_STOP:
            _log("CYCLE stop: stall")
            break

    _log(
        f"CYCLE done best_eq={st.get('best_eq')} label={((st.get('best') or {}).get('label'))}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
