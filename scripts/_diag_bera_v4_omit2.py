# -*- coding: utf-8 -*-
"""bera_exit v4：JELLY/NEIRO 误杀 vs BERA/H/ETHFI 救到 — 分钟级路径深挖。"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
SCREEN = FLOW / "F_probe_bj01_bera_exit_screen_v4.json"
OUT = FLOW / "F_diag_bera_v4_omit2.json"
BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
MIN_MS = 60_000
ENTRY_PX_KEY = "entry_px"


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, BJ).strftime("%Y-%m-%d %H:%M:%S")


def _ts_ms(tr: dict, key: str) -> int:
    v = float(tr[key])
    return int(v * 1000) if v < 1e12 else int(v)


def _load_trade(lab: str, inst: str, entry_bj: str) -> dict | None:
    p = FLOW / f"F_trades_A_bj01_sm_slv06_fart_{lab}.json"
    if not p.is_file():
        return None
    want = str(entry_bj)[:16]
    for tr in json.loads(p.read_text(encoding="utf-8")):
        if str(tr.get("inst")) == inst and str(tr.get("entry_bj", "")).startswith(want):
            return tr
    return None


def _path(tr: dict, ib: IntraBarResolver, fire_ts: int) -> dict:
    entry_px = float(tr[ENTRY_PX_KEY])
    entry_ts = _ts_ms(tr, "entry_ts")
    exit_ts = _ts_ms(tr, "exit_ts")

    peak = mae = h60 = 0.0
    snaps = []  # sparse + event snaps
    events = []
    softs = []  # every soft moment (rc>-2 after mae3, hold>=30)
    t_mae3 = None
    # bands
    minutes_rc_gt_m1 = 0  # after mae3, rc > -1%
    minutes_rc_gt_m15 = 0
    minutes_rc_pos = 0  # rc > 0 (short green)
    minutes_in_band = 0  # after mae3: rc in (-2%, -0.5%] 横磨带
    minutes_deep = 0  # rc <= -3%
    # first time mae hits 3.5 / 4 / 4.5
    t_mae35 = t_mae4 = t_mae45 = None
    # soft 后：再回到 rc<=-2 的次数、最长 soft 段
    soft_segments = []
    in_soft_seg = False
    soft_seg_start = None
    # 120m 窗内是否曾 soft
    soft_in_90_120 = False
    soft_in_60_90 = False
    # fire 前 60m 内：mae 增量、rc 最浅/最深
    mae_at_fire_minus_60 = None
    rc_min_last60 = None
    rc_max_last60 = None
    # 首次 soft 后到 fire：有多少分钟 rc 曾 > -1%
    soft_then_ease_m1 = 0
    first_soft_ts = None

    rows = []
    h0 = (entry_ts // HOUR_MS) * HOUR_MS
    h1 = (max(fire_ts, exit_ts) // HOUR_MS) * HOUR_MS
    for href in range(h0, h1 + HOUR_MS, HOUR_MS):
        try:
            chunk = ib._hour_rows(str(tr["inst"]), "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in sorted(chunk, key=lambda x: int(float(x[0]))):
            t = int(float(r[0]))
            if t < entry_ts:
                continue
            if t > fire_ts and t > exit_ts:
                break
            _o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
            if h <= 0 or l <= 0 or c <= 0:
                continue
            fav = (entry_px - l) / entry_px
            adv = (h - entry_px) / entry_px
            rc = (entry_px - c) / entry_px
            hold_m = int((t - entry_ts) // MIN_MS + 1)
            peak = max(peak, fav)
            mae = max(mae, adv)
            if hold_m <= 60:
                h60 = max(h60, adv)
            if t <= fire_ts:
                rows.append(
                    {
                        "t": t,
                        "bj": _bj(t),
                        "hold_m": hold_m,
                        "rc_pct": round(rc * 100, 3),
                        "mae_pct": round(mae * 100, 3),
                        "peak_pct": round(peak * 100, 3),
                    }
                )

            if mae >= 0.03 - 1e-15 and t_mae3 is None:
                t_mae3 = t
                events.append({"ev": "mae3", "bj": _bj(t), "hold_m": hold_m, "rc_pct": round(rc * 100, 3)})
            if mae >= 0.035 - 1e-15 and t_mae35 is None:
                t_mae35 = t
                events.append({"ev": "mae35", "bj": _bj(t), "hold_m": hold_m})
            if mae >= 0.04 - 1e-15 and t_mae4 is None:
                t_mae4 = t
                events.append({"ev": "mae4", "bj": _bj(t), "hold_m": hold_m})
            if mae >= 0.045 - 1e-15 and t_mae45 is None:
                t_mae45 = t
                events.append({"ev": "mae45", "bj": _bj(t), "hold_m": hold_m})

            if t_mae3 is not None and t <= fire_ts:
                if rc > -0.01 + 1e-15:
                    minutes_rc_gt_m1 += 1
                if rc > -0.015 + 1e-15:
                    minutes_rc_gt_m15 += 1
                if rc > 1e-15:
                    minutes_rc_pos += 1
                if -0.02 + 1e-15 < rc <= -0.005 + 1e-15:
                    minutes_in_band += 1
                if rc <= -0.03 + 1e-15:
                    minutes_deep += 1

            # soft moments
            is_soft = (
                t_mae3 is not None
                and hold_m >= 30
                and rc > -0.02 + 1e-15
                and t <= fire_ts
            )
            if is_soft:
                softs.append(
                    {
                        "bj": _bj(t),
                        "hold_m": hold_m,
                        "rc_pct": round(rc * 100, 3),
                        "mae_pct": round(mae * 100, 3),
                        "peak_pct": round(peak * 100, 3),
                    }
                )
                if first_soft_ts is None:
                    first_soft_ts = t
                    events.append(
                        {
                            "ev": "first_soft",
                            "bj": _bj(t),
                            "hold_m": hold_m,
                            "rc_pct": round(rc * 100, 3),
                            "mae_pct": round(mae * 100, 3),
                        }
                    )
                if 90 <= hold_m <= 120:
                    soft_in_90_120 = True
                if 60 <= hold_m < 90:
                    soft_in_60_90 = True
                if not in_soft_seg:
                    in_soft_seg = True
                    soft_seg_start = t
            else:
                if in_soft_seg and soft_seg_start is not None and t <= fire_ts:
                    soft_segments.append(int((t - soft_seg_start) // MIN_MS))
                    in_soft_seg = False
                    soft_seg_start = None

            if first_soft_ts is not None and first_soft_ts < t <= fire_ts:
                if rc > -0.01 + 1e-15:
                    soft_then_ease_m1 += 1

    if in_soft_seg and soft_seg_start is not None:
        soft_segments.append(int((fire_ts - soft_seg_start) // MIN_MS) + 1)

    # last 60m before fire
    for r in rows:
        if fire_ts - 60 * MIN_MS <= r["t"] <= fire_ts:
            rc = r["rc_pct"] / 100.0
            if rc_min_last60 is None:
                rc_min_last60 = rc_max_last60 = rc
            else:
                rc_min_last60 = min(rc_min_last60, rc)
                rc_max_last60 = max(rc_max_last60, rc)
        if abs(r["t"] - (fire_ts - 60 * MIN_MS)) < MIN_MS:
            mae_at_fire_minus_60 = r["mae_pct"]

    # key snaps at 30/60/90/120/150/fire
    want_holds = {30, 45, 60, 90, 120, 150, 180}
    by_hold = {r["hold_m"]: r for r in rows}
    for hm in sorted(want_holds):
        if hm in by_hold:
            snaps.append(by_hold[hm])
    if rows:
        snaps.append({**rows[-1], "note": "at_fire"})

    # merge consecutive softs → n_soft_runs, longest, total soft minutes
    n_soft = len(softs)
    longest_soft = max(soft_segments) if soft_segments else 0
    # distinct soft runs: gap > 5m breaks
    soft_runs = 0
    if softs:
        soft_runs = 1
        for a, b in zip(softs, softs[1:]):
            if b["hold_m"] - a["hold_m"] > 5:
                soft_runs += 1

    # 首次 soft 时 mae；最后一次 soft 时 hold；soft 覆盖率 after mae3
    first_soft = softs[0] if softs else None
    last_soft = softs[-1] if softs else None
    hold_fire = rows[-1]["hold_m"] if rows else None
    mae3_hold = None
    if t_mae3 is not None:
        mae3_hold = int((t_mae3 - entry_ts) // MIN_MS + 1)
    bars_after_mae3 = max(1, (hold_fire or 1) - (mae3_hold or 1) + 1)

    return {
        "h60_mae_pct": round(h60 * 100, 3),
        "hold_mae3": mae3_hold,
        "hold_mae35": None if t_mae35 is None else int((t_mae35 - entry_ts) // MIN_MS + 1),
        "hold_mae4": None if t_mae4 is None else int((t_mae4 - entry_ts) // MIN_MS + 1),
        "hold_mae45": None if t_mae45 is None else int((t_mae45 - entry_ts) // MIN_MS + 1),
        "n_soft_minutes": n_soft,
        "n_soft_runs": soft_runs,
        "longest_soft_run_m": longest_soft,
        "soft_frac_after_mae3": round(n_soft / bars_after_mae3, 3),
        "minutes_rc_gt_m1": minutes_rc_gt_m1,
        "minutes_rc_gt_m15": minutes_rc_gt_m15,
        "minutes_rc_pos": minutes_rc_pos,
        "minutes_band_m2_m05": minutes_in_band,
        "minutes_deep_le_m3": minutes_deep,
        "soft_in_60_90": soft_in_60_90,
        "soft_in_90_120": soft_in_90_120,
        "first_soft": first_soft,
        "last_soft": last_soft,
        "soft_then_ease_m1_minutes": soft_then_ease_m1,
        "mae_at_fire_minus_60_pct": mae_at_fire_minus_60,
        "mae_rise_last60_pp": None
        if mae_at_fire_minus_60 is None or not rows
        else round(rows[-1]["mae_pct"] - mae_at_fire_minus_60, 3),
        "rc_min_last60_pct": None if rc_min_last60 is None else round(rc_min_last60 * 100, 3),
        "rc_max_last60_pct": None if rc_max_last60 is None else round(rc_max_last60 * 100, 3),
        "events": events,
        "snaps": snaps,
        "base_exit_after_fire_m": int((exit_ts - fire_ts) // MIN_MS),
        "peak_at_fire_pct": rows[-1]["peak_pct"] if rows else None,
        "mae_at_fire_pct": rows[-1]["mae_pct"] if rows else None,
        "rc_at_fire_pct": rows[-1]["rc_pct"] if rows else None,
    }


def main() -> None:
    d = json.loads(SCREEN.read_text(encoding="utf-8"))
    hits = d["hits"]
    print(f"jobs={len(hits)} workers=1 v4_omit2_deep", flush=True)
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    rows_out = []
    for h in hits:
        tr = _load_trade(h["lab"], h["inst"], str(h["entry_bj"]))
        if not tr:
            continue
        fire_ts = int(
            datetime.strptime(h["fire_bj"], "%Y-%m-%d %H:%M:%S")
            .replace(tzinfo=BJ)
            .timestamp()
            * 1000
        )
        feats = _path(tr, ib, fire_ts)
        row = {
            "lab": h["lab"],
            "inst": h["inst"].split("-")[0],
            "tag": h["tag"],
            "delta": h["delta"],
            "base_reason": h["base_reason"],
            "v4_hold": h["hold_m_fire"],
            "v4_grind": h.get("grind_m_fire"),
            "v4_mae": h["mae_pct"],
            "v4_rc": h["rc_pct"],
            "v4_peak": h["peak_pct"],
            **feats,
        }
        rows_out.append(row)
        fs = feats.get("first_soft") or {}
        print(
            f"\n=== {row['tag']} {row['inst']} Δ={row['delta']:+.1f} {row['base_reason']} ===",
            flush=True,
        )
        print(
            f"  fire hold={row['v4_hold']} mae={row['v4_mae']} rc={row['v4_rc']} peak={row['v4_peak']}",
            flush=True,
        )
        print(
            f"  mae3@{feats['hold_mae3']} mae35@{feats['hold_mae35']} mae4@{feats['hold_mae4']} "
            f"soft_min={feats['n_soft_minutes']} runs={feats['n_soft_runs']} "
            f"longest={feats['longest_soft_run_m']} soft_frac={feats['soft_frac_after_mae3']}",
            flush=True,
        )
        print(
            f"  band_m2_m05={feats['minutes_band_m2_m05']}m deep_le3={feats['minutes_deep_le_m3']}m "
            f"rc>-1%={feats['minutes_rc_gt_m1']}m rc>0={feats['minutes_rc_pos']}m "
            f"soft60-90={feats['soft_in_60_90']} soft90-120={feats['soft_in_90_120']}",
            flush=True,
        )
        print(
            f"  first_soft hold={fs.get('hold_m')} rc={fs.get('rc_pct')} mae={fs.get('mae_pct')} | "
            f"last60 mae_rise={feats['mae_rise_last60_pp']}pp "
            f"rc[{feats['rc_min_last60_pct']},{feats['rc_max_last60_pct']}] "
            f"exitAfter={feats['base_exit_after_fire_m']}m",
            flush=True,
        )
        print("  snaps:", flush=True)
        for s in feats["snaps"]:
            print(
                f"    h={s['hold_m']:3} rc={s['rc_pct']:+7.3f}% mae={s['mae_pct']:6.3f}% "
                f"peak={s['peak_pct']:6.3f}%",
                flush=True,
            )

    # paper filters on these 5
    def paper(name, pred):
        keep = [r for r in rows_out if pred(r)]
        n = len(keep)
        n_mis = sum(1 for r in keep if r["tag"] == "miskill")
        seed_ok = any(r["inst"] == "BERA" for r in keep)
        rate = n_mis / n if n else 1.0
        return {
            "n_fire": n,
            "n_mis": n_mis,
            "rate": round(rate, 4),
            "seed": seed_ok,
            "gate": n >= 5 and rate <= 0.2 and seed_ok,
            "sum_delta": round(sum(r["delta"] for r in keep), 2),
            "kept": [f"{r['inst']}/{r['tag']}/{r['delta']:+.0f}" for r in keep],
        }

    def P(pred):
        return paper("x", pred)

    cands = {
        "v4": P(lambda r: True),
        "soft_frac_ge_015": P(lambda r: (r.get("soft_frac_after_mae3") or 0) >= 0.15),
        "soft_frac_ge_020": P(lambda r: (r.get("soft_frac_after_mae3") or 0) >= 0.20),
        "soft_min_ge_20": P(lambda r: (r.get("n_soft_minutes") or 0) >= 20),
        "soft_min_ge_30": P(lambda r: (r.get("n_soft_minutes") or 0) >= 30),
        "band_ge_20": P(lambda r: (r.get("minutes_band_m2_m05") or 0) >= 20),
        "band_ge_30": P(lambda r: (r.get("minutes_band_m2_m05") or 0) >= 30),
        "deep_le_10": P(lambda r: (r.get("minutes_deep_le_m3") or 0) <= 10),
        "deep_le_20": P(lambda r: (r.get("minutes_deep_le_m3") or 0) <= 20),
        "no_mae4_before_fire": P(lambda r: r.get("hold_mae4") is None),
        "mae4_after_120_or_never": P(
            lambda r: r.get("hold_mae4") is None or (r.get("hold_mae4") or 0) > 120
        ),
        "soft_in_90_120": P(lambda r: bool(r.get("soft_in_90_120"))),
        "soft90_120_and_band20": P(
            lambda r: bool(r.get("soft_in_90_120"))
            and (r.get("minutes_band_m2_m05") or 0) >= 20
        ),
        "rc_max_last60_gt_m15": P(
            lambda r: (r.get("rc_max_last60_pct") or -99) > -1.5
        ),
        "rc_max_last60_gt_m2": P(
            lambda r: (r.get("rc_max_last60_pct") or -99) > -2.0
        ),
        "mae_rise_last60_lt_05": P(
            lambda r: (r.get("mae_rise_last60_pp") or 99) < 0.5
        ),
        "first_soft_mae_lt_35": P(
            lambda r: ((r.get("first_soft") or {}).get("mae_pct") or 99) < 3.5
        ),
        "combo_soft90_120_rise05": P(
            lambda r: bool(r.get("soft_in_90_120"))
            and (r.get("mae_rise_last60_pp") or 99) < 0.5
        ),
        "combo_band20_soft90": P(
            lambda r: (r.get("minutes_band_m2_m05") or 0) >= 20
            and bool(r.get("soft_in_90_120"))
        ),
        "combo_no_mae4_soft90": P(
            lambda r: r.get("hold_mae4") is None and bool(r.get("soft_in_90_120"))
        ),
    }

    out = {
        "note": "v4 五腿分钟路径深挖；纸面过滤仅这 5 笔",
        "rows": rows_out,
        "paper": cands,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n=== paper on 5 ===", flush=True)
    for k, v in cands.items():
        mark = " PASS" if v["gate"] else ""
        print(
            f"  {k:28} n={v['n_fire']} mis={v['n_mis']} rate={v['rate']:.0%} "
            f"seed={v['seed']} sumΔ={v['sum_delta']:+.1f}{mark}",
            flush=True,
        )
        print(f"    {v['kept']}", flush=True)
    print("wrote", OUT, flush=True)


if __name__ == "__main__":
    main()
