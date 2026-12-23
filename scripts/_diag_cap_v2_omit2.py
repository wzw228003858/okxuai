# -*- coding: utf-8 -*-
"""cap_exit v2 两误杀 vs 种子/救到：开火前分钟级形状对照（禁止 thr 网格）。"""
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
from okxuai.history import (  # noqa: E402
    fetch_history_candles,
    load_stored_candles,
    merge_by_ts,
    save_stored_candles,
)

BJ = timezone(timedelta(hours=8))
FLOW = ROOT / "runs" / "bt_flows"
SCREEN = FLOW / "F_probe_bj01_cap_exit_screen_v2.json"
OUT = FLOW / "F_diag_cap_v2_omit2.json"
MIN, HOUR = 60_000, 3_600_000

SEED = {
    "label": "seed",
    "lab": "live",
    "inst": "CAP-USDT-SWAP",
    "entry_bj": "2026-10-26 00:00:00",
    "entry_px": 0.1077053684210531,
    "entry_ts": 1792944000214,
    "fire_bj": "2026-10-26 00:47:00",
    "fire_ts": 1792946820000,
    "exit_ts": 1792946884027,
    "tag": "seed",
    "base_reason": "sl",
}


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, BJ).strftime("%Y-%m-%d %H:%M:%S")


def _bars_to(inst: str, entry_ts: int, end_ts: int, ib: IntraBarResolver | None) -> list:
    out = []
    if inst.startswith("CAP-USDT") and entry_ts > 1_790_000_000_000:
        start = entry_ts - 5 * MIN
        end = end_ts + 5 * MIN
        hist = fetch_history_candles(inst, "1m", after_ms=start, before_ms=end, max_pages=3)
        merged = merge_by_ts(load_stored_candles(inst, "1m") or [], hist)
        save_stored_candles(inst, "1m", merged)
        src = merged
    else:
        assert ib is not None
        src = []
        for href in range(
            (entry_ts // HOUR) * HOUR, (end_ts // HOUR) * HOUR + HOUR, HOUR
        ):
            src.extend(ib._hour_rows(inst, "1m", int(href), fetch=True) or [])
    for r in src:
        t = int(float(r[0]))
        if t + 59_999 < entry_ts or t > end_ts:
            continue
        o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
        if min(o, h, l, c) <= 0:
            continue
        out.append((t, o, h, l, c))
    out.sort()
    return out


def _feat(bars, entry: float, entry_ts: int, fire_ts: int, exit_ts: int) -> dict:
    t0m = (entry_ts // MIN) * MIN
    peak = mae = 0.0
    peak_m = peak_ts = None
    peak_close_rc = None  # rc on peak minute
    # before fire
    red_streak = 0
    max_red_streak = 0
    down_from_peak = 0  # consecutive closes lower than prior after peak
    closes_after_peak = []
    first_mae3 = first_mae4 = first_mae5 = None
    times_green = 0
    times_rc_pos_after_peak = 0
    max_rc_after_peak = None
    min_rc_after_peak = None
    # cliff: mae jump in one minute
    prev_mae = 0.0
    max_mae_jump = 0.0
    mae_at_peak = 0.0
    rc_at_fire = peak_at_fire = mae_at_fire = None
    hold_fire = None
    # post-fire (doc only)
    post_peak = post_max_rc = None
    post_reclaim = False

    for t, o, h, l, c in bars:
        if t > exit_ts:
            break
        fav = (h - entry) / entry
        adv = (entry - l) / entry
        rc = (c - entry) / entry
        hold = (t - t0m) // MIN + 1
        if t <= fire_ts:
            if fav > peak + 1e-15:
                peak = fav
                peak_m = hold
                peak_ts = t
                peak_close_rc = rc
                mae_at_peak = mae
                down_from_peak = 0
                closes_after_peak = []
            mae = max(mae, adv)
            jump = mae - prev_mae
            max_mae_jump = max(max_mae_jump, jump)
            prev_mae = mae
            if mae >= 0.03 - 1e-15 and first_mae3 is None:
                first_mae3 = hold
            if mae >= 0.04 - 1e-15 and first_mae4 is None:
                first_mae4 = hold
            if mae >= 0.05 - 1e-15 and first_mae5 is None:
                first_mae5 = hold
            if rc < 0:
                red_streak += 1
                max_red_streak = max(max_red_streak, red_streak)
            else:
                red_streak = 0
                times_green += 1
            if peak_m is not None and hold > peak_m:
                closes_after_peak.append(rc)
                if max_rc_after_peak is None or rc > max_rc_after_peak:
                    max_rc_after_peak = rc
                if min_rc_after_peak is None or rc < min_rc_after_peak:
                    min_rc_after_peak = rc
                if rc > 0:
                    times_rc_pos_after_peak += 1
                if len(closes_after_peak) >= 2 and rc < closes_after_peak[-2] - 1e-15:
                    down_from_peak += 1
                else:
                    down_from_peak = 0 if len(closes_after_peak) >= 2 else 0
            if t == fire_ts or (hold_fire is None and t + MIN > fire_ts):
                rc_at_fire = rc
                peak_at_fire = peak
                mae_at_fire = mae
                hold_fire = hold
        else:
            # after fire
            pf = (h - entry) / entry
            post_peak = pf if post_peak is None else max(post_peak, pf)
            if post_max_rc is None or rc > post_max_rc:
                post_max_rc = rc
            if rc > 0:
                post_reclaim = True

    stall = None if peak_m is None or first_mae5 is None else int(first_mae5 - peak_m)
    # drawdown from peak close to fire close
    dd_peak_to_fire = None
    if peak_close_rc is not None and rc_at_fire is not None:
        dd_peak_to_fire = round((peak_close_rc - rc_at_fire) * 100, 3)
    # fraction of minutes after peak that are red
    n_ap = len(closes_after_peak)
    red_frac_after_peak = (
        sum(1 for x in closes_after_peak if x < 0) / n_ap if n_ap else None
    )
    # monotonic: last 10m before fire all lower highs on close?
    last10 = closes_after_peak[-10:] if len(closes_after_peak) >= 10 else closes_after_peak[:]
    mono_down = (
        all(last10[i] <= last10[i - 1] + 1e-12 for i in range(1, len(last10)))
        if len(last10) >= 5
        else None
    )
    # entry hour BJ
    entry_bj = _bj(entry_ts)
    entry_hour = int(entry_bj[11:13])

    return {
        "entry_hour": entry_hour,
        "peak_pct": round(peak_at_fire * 100, 3) if peak_at_fire is not None else None,
        "peak_m": peak_m,
        "peak_close_rc_pct": None if peak_close_rc is None else round(peak_close_rc * 100, 3),
        "mae_at_peak_pct": round(mae_at_peak * 100, 3),
        "mae_fire_pct": round(mae_at_fire * 100, 3) if mae_at_fire is not None else None,
        "rc_fire_pct": round(rc_at_fire * 100, 3) if rc_at_fire is not None else None,
        "hold_fire": hold_fire,
        "first_mae3_m": first_mae3,
        "first_mae4_m": first_mae4,
        "first_mae5_m": first_mae5,
        "stall_peak_to_mae5": stall,
        "max_red_streak_before_fire": max_red_streak,
        "red_frac_after_peak": None
        if red_frac_after_peak is None
        else round(red_frac_after_peak, 3),
        "times_green_before_fire": times_green,
        "times_green_after_peak": times_rc_pos_after_peak,
        "max_rc_after_peak_pct": None
        if max_rc_after_peak is None
        else round(max_rc_after_peak * 100, 3),
        "min_rc_after_peak_pct": None
        if min_rc_after_peak is None
        else round(min_rc_after_peak * 100, 3),
        "dd_peak_close_to_fire_pp": dd_peak_to_fire,
        "max_mae_jump_pp": round(max_mae_jump * 100, 3),
        "last10_mono_down": mono_down,
        "n_min_after_peak": n_ap,
        "post_fire_peak_pct": None if post_peak is None else round(post_peak * 100, 3),
        "post_fire_max_rc_pct": None if post_max_rc is None else round(post_max_rc * 100, 3),
        "post_fire_reclaim": post_reclaim,
    }


def _load_hit(h: dict) -> dict:
    lab = h["lab"]
    trades = json.loads(
        (FLOW / f"F_trades_A_bj01_sm_slv06_fart_{lab}.json").read_text(encoding="utf-8")
    )
    tr = next(
        t
        for t in trades
        if t.get("inst") == h["inst"] and str(t.get("entry_bj")) == str(h.get("entry_bj"))
    )
    ets = float(tr["entry_ts"])
    xts = float(tr["exit_ts"])
    entry_ts = int(ets * 1000) if ets < 1e12 else int(ets)
    exit_ts = int(xts * 1000) if xts < 1e12 else int(xts)
    fire_dt = datetime.strptime(h["fire_bj"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
    fire_ts = int(fire_dt.timestamp() * 1000)
    return {
        "label": h["tag"],
        "lab": lab,
        "inst": h["inst"],
        "entry_bj": h["entry_bj"],
        "entry_px": float(tr["entry_px"]),
        "entry_ts": entry_ts,
        "fire_bj": h["fire_bj"],
        "fire_ts": fire_ts,
        "exit_ts": exit_ts,
        "tag": h["tag"],
        "base_reason": h["base_reason"],
        "delta": h["delta"],
    }


def main() -> None:
    scr = json.loads(SCREEN.read_text(encoding="utf-8"))
    ib = IntraBarResolver(offline=False, http_workers=2)
    ib.drop_cache_daily = False
    cases = [SEED] + [_load_hit(h) for h in scr["hits"]]
    rows = []
    for c in cases:
        bars = _bars_to(c["inst"], c["entry_ts"], c["exit_ts"], ib)
        f = _feat(bars, c["entry_px"], c["entry_ts"], c["fire_ts"], c["exit_ts"])
        row = {
            "sym": c["inst"].split("-")[0],
            "lab": c.get("lab"),
            "tag": c["tag"],
            "base_reason": c.get("base_reason"),
            "delta": c.get("delta"),
            "entry_bj": c.get("entry_bj"),
            "fire_bj": c.get("fire_bj"),
            **f,
        }
        rows.append(row)
        print(
            f"{row['tag']:7} {row['lab']} {row['sym']:6} "
            f"peak@{row['peak_m']}m={row['peak_pct']}% "
            f"mae5@{row['first_mae5_m']} stall={row['stall_peak_to_mae5']} "
            f"red_frac_ap={row['red_frac_after_peak']} "
            f"max_rc_ap={row['max_rc_after_peak_pct']} "
            f"green_ap={row['times_green_after_peak']} "
            f"mono10={row['last10_mono_down']} "
            f"dd_peak→fire={row['dd_peak_close_to_fire_pp']}pp "
            f"post_reclaim={row['post_fire_reclaim']} post_max_rc={row['post_fire_max_rc_pct']}",
            flush=True,
        )

    mis = [r for r in rows if r["tag"] == "miskill"]
    sav = [r for r in rows if r["tag"] == "saved"]
    seed = [r for r in rows if r["tag"] == "seed"]

    def pick(xs, key):
        vs = [r[key] for r in xs if r.get(key) is not None]
        return {
            "vals": vs,
            "min": min(vs) if vs else None,
            "max": max(vs) if vs else None,
        }

    contrast = {
        "peak_m": {"seed": pick(seed, "peak_m"), "saved": pick(sav, "peak_m"), "mis": pick(mis, "peak_m")},
        "stall_peak_to_mae5": {
            "seed": pick(seed, "stall_peak_to_mae5"),
            "saved": pick(sav, "stall_peak_to_mae5"),
            "mis": pick(mis, "stall_peak_to_mae5"),
        },
        "red_frac_after_peak": {
            "seed": pick(seed, "red_frac_after_peak"),
            "saved": pick(sav, "red_frac_after_peak"),
            "mis": pick(mis, "red_frac_after_peak"),
        },
        "times_green_after_peak": {
            "seed": pick(seed, "times_green_after_peak"),
            "saved": pick(sav, "times_green_after_peak"),
            "mis": pick(mis, "times_green_after_peak"),
        },
        "max_rc_after_peak_pct": {
            "seed": pick(seed, "max_rc_after_peak_pct"),
            "saved": pick(sav, "max_rc_after_peak_pct"),
            "mis": pick(mis, "max_rc_after_peak_pct"),
        },
        "dd_peak_close_to_fire_pp": {
            "seed": pick(seed, "dd_peak_close_to_fire_pp"),
            "saved": pick(sav, "dd_peak_close_to_fire_pp"),
            "mis": pick(mis, "dd_peak_close_to_fire_pp"),
        },
        "last10_mono_down": {
            "seed": [r["last10_mono_down"] for r in seed],
            "saved": [r["last10_mono_down"] for r in sav],
            "mis": [r["last10_mono_down"] for r in mis],
        },
        "post_fire_reclaim": {
            "seed": [r["post_fire_reclaim"] for r in seed],
            "saved": [r["post_fire_reclaim"] for r in sav],
            "mis": [r["post_fire_reclaim"] for r in mis],
        },
    }

    # candidate filters that keep seed+most saves, drop both mis
    drafts = []
    # A: peak_m >= 20 (late peak) — seed 27; check saves
    drafts.append(
        {
            "name": "late_peak_m>=20",
            "keep_seed": all((r["peak_m"] or 0) >= 20 for r in seed),
            "keep_saved": [(r["sym"], r["peak_m"]) for r in sav],
            "drop_mis": [(r["sym"], r["peak_m"]) for r in mis],
            "n_saved_kept": sum(1 for r in sav if (r["peak_m"] or 0) >= 20),
            "n_mis_kept": sum(1 for r in mis if (r["peak_m"] or 0) >= 20),
        }
    )
    # B: red_frac_after_peak >= 0.85
    drafts.append(
        {
            "name": "red_frac_after_peak>=0.85",
            "keep_seed": all((r["red_frac_after_peak"] or 0) >= 0.85 for r in seed),
            "n_saved_kept": sum(1 for r in sav if (r["red_frac_after_peak"] or 0) >= 0.85),
            "n_mis_kept": sum(1 for r in mis if (r["red_frac_after_peak"] or 0) >= 0.85),
            "detail_saved": [(r["sym"], r["red_frac_after_peak"]) for r in sav],
            "detail_mis": [(r["sym"], r["red_frac_after_peak"]) for r in mis],
        }
    )
    # C: times_green_after_peak == 0
    drafts.append(
        {
            "name": "no_green_after_peak",
            "keep_seed": all((r["times_green_after_peak"] or 0) == 0 for r in seed),
            "n_saved_kept": sum(1 for r in sav if (r["times_green_after_peak"] or 0) == 0),
            "n_mis_kept": sum(1 for r in mis if (r["times_green_after_peak"] or 0) == 0),
            "detail_saved": [(r["sym"], r["times_green_after_peak"]) for r in sav],
            "detail_mis": [(r["sym"], r["times_green_after_peak"]) for r in mis],
        }
    )
    # D: last10_mono_down
    drafts.append(
        {
            "name": "last10_mono_down",
            "keep_seed": all(r["last10_mono_down"] is True for r in seed),
            "n_saved_kept": sum(1 for r in sav if r["last10_mono_down"] is True),
            "n_mis_kept": sum(1 for r in mis if r["last10_mono_down"] is True),
            "detail_saved": [(r["sym"], r["last10_mono_down"]) for r in sav],
            "detail_mis": [(r["sym"], r["last10_mono_down"]) for r in mis],
        }
    )
    # E: dd_peak_to_fire >= 6pp
    drafts.append(
        {
            "name": "dd_peak_close_to_fire>=6pp",
            "keep_seed": all((r["dd_peak_close_to_fire_pp"] or 0) >= 6 for r in seed),
            "n_saved_kept": sum(1 for r in sav if (r["dd_peak_close_to_fire_pp"] or 0) >= 6),
            "n_mis_kept": sum(1 for r in mis if (r["dd_peak_close_to_fire_pp"] or 0) >= 6),
            "detail_saved": [(r["sym"], r["dd_peak_close_to_fire_pp"]) for r in sav],
            "detail_mis": [(r["sym"], r["dd_peak_close_to_fire_pp"]) for r in mis],
        }
    )
    # F: stall in [10, 25]
    drafts.append(
        {
            "name": "stall_peak_to_mae5_in_10_25",
            "keep_seed": all(
                r["stall_peak_to_mae5"] is not None and 10 <= r["stall_peak_to_mae5"] <= 25
                for r in seed
            ),
            "n_saved_kept": sum(
                1
                for r in sav
                if r["stall_peak_to_mae5"] is not None and 10 <= r["stall_peak_to_mae5"] <= 25
            ),
            "n_mis_kept": sum(
                1
                for r in mis
                if r["stall_peak_to_mae5"] is not None and 10 <= r["stall_peak_to_mae5"] <= 25
            ),
            "detail_saved": [(r["sym"], r["stall_peak_to_mae5"]) for r in sav],
            "detail_mis": [(r["sym"], r["stall_peak_to_mae5"]) for r in mis],
        }
    )

    out = {
        "note": "cap v2 omit2: fire-time features seed/saved vs ENSO·LIGHT; post_fire only for doc",
        "v2": {"n_fire": 6, "n_mis": 2, "rate": 0.333},
        "rows": rows,
        "contrast": contrast,
        "filter_drafts_on_v2_sample": drafts,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n--- filter drafts on v2 sample ---", flush=True)
    for d in drafts:
        print(json.dumps(d, ensure_ascii=False), flush=True)
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
