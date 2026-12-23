# -*- coding: utf-8 -*-
"""bera_exit：对照种子路径 vs v1 救到/误杀，挖下一条形状条件（不网格 thr）。"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
SCREEN_V1 = FLOW / "F_probe_bj01_bera_exit_screen.json"
OUT = FLOW / "F_diag_bera_shape_vs_miskill.json"
BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
MIN_MS = 60_000
PEAK_CAP = 0.005


def _bj(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, BJ).strftime("%Y-%m-%d %H:%M:%S")


def _ts_ms(tr: dict, key: str) -> int:
    v = float(tr[key])
    return int(v * 1000) if v < 1e12 else int(v)


def _load_trade(lab: str, inst: str, entry_bj: str) -> dict | None:
    p = FLOW / f"F_trades_A_bj01_sm_slv06_fart_{lab}.json"
    if not p.is_file():
        return None
    want = entry_bj[:16]
    for tr in json.loads(p.read_text(encoding="utf-8")):
        if str(tr.get("inst")) == inst and str(tr.get("entry_bj", "")).startswith(want):
            return tr
    return None


def _path_feats(tr: dict, ib: IntraBarResolver, fire_ts: int | None) -> dict:
    """沿路径扫到 fire（或基线出场），记种子相关形状量。"""
    entry_px = float(tr["entry_px"])
    entry_ts = _ts_ms(tr, "entry_ts")
    exit_ts = _ts_ms(tr, "exit_ts")
    end = fire_ts if fire_ts else exit_ts

    peak = mae = h60 = 0.0
    t_mae3 = t_rc2 = t_ease_m05 = t_ease_m1 = t_green = None
    # 首次 mae≥3% 之后：最红 rc、最浅 rc、mae 是否再加深
    after_mae3_min_rc = None  # most adverse for short = most negative rc
    after_mae3_max_rc = None  # least adverse / ease
    mae_at_60 = mae_at_90 = mae_at_120 = None
    rc_at_60 = rc_at_90 = rc_at_120 = None
    peak_at_60 = peak_at_90 = peak_at_120 = None
    # 自 t_mae3 起连续「仍红 rc≤−1%」分钟数（到 fire）
    red_streak_from_mae3 = 0
    seen_mae3 = False
    bars = 0

    h0 = (entry_ts // HOUR_MS) * HOUR_MS
    h1 = (end // HOUR_MS) * HOUR_MS
    for href in range(h0, h1 + HOUR_MS, HOUR_MS):
        try:
            chunk = ib._hour_rows(str(tr["inst"]), "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in sorted(chunk, key=lambda x: int(float(x[0]))):
            t = int(float(r[0]))
            if t < entry_ts:
                continue
            if t > end:
                break
            _o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
            if h <= 0 or l <= 0 or c <= 0:
                continue
            fav = (entry_px - l) / entry_px
            adv = (h - entry_px) / entry_px
            rc = (entry_px - c) / entry_px
            hold_m = (t - entry_ts) // MIN_MS + 1
            peak = max(peak, fav)
            mae = max(mae, adv)
            bars += 1
            if hold_m <= 60:
                h60 = max(h60, adv)
            if hold_m == 60:
                mae_at_60, rc_at_60, peak_at_60 = mae, rc, peak
            if hold_m == 90:
                mae_at_90, rc_at_90, peak_at_90 = mae, rc, peak
            if hold_m == 120:
                mae_at_120, rc_at_120, peak_at_120 = mae, rc, peak

            if mae >= 0.03 - 1e-15 and t_mae3 is None:
                t_mae3 = t
                seen_mae3 = True
            if rc <= -0.02 + 1e-15 and t_rc2 is None:
                t_rc2 = t
            if seen_mae3:
                after_mae3_min_rc = rc if after_mae3_min_rc is None else min(after_mae3_min_rc, rc)
                after_mae3_max_rc = rc if after_mae3_max_rc is None else max(after_mae3_max_rc, rc)
                if rc > -0.005 + 1e-15 and t_ease_m05 is None:
                    t_ease_m05 = t
                if rc > -0.01 + 1e-15 and t_ease_m1 is None:
                    t_ease_m1 = t
                if rc > 0 + 1e-15 and t_green is None:
                    t_green = t
                if rc <= -0.01 + 1e-15:
                    red_streak_from_mae3 += 1

    def hold_of(ts):
        if ts is None:
            return None
        return int((ts - entry_ts) // MIN_MS + 1)

    fire_hold = hold_of(fire_ts) if fire_ts else None
    return {
        "h60_mae_pct": round(h60 * 100, 3),
        "peak_to_end_pct": round(peak * 100, 3),
        "mae_to_end_pct": round(mae * 100, 3),
        "hold_mae3": hold_of(t_mae3),
        "hold_rc2": hold_of(t_rc2),
        "hold_ease_m05_after_mae3": hold_of(t_ease_m05),
        "hold_ease_m1_after_mae3": hold_of(t_ease_m1),
        "hold_green_after_mae3": hold_of(t_green),
        "after_mae3_max_rc_pct": None
        if after_mae3_max_rc is None
        else round(after_mae3_max_rc * 100, 3),
        "after_mae3_min_rc_pct": None
        if after_mae3_min_rc is None
        else round(after_mae3_min_rc * 100, 3),
        "red_streak_m_mae3_to_end": red_streak_from_mae3,
        "mae_at_60_pct": None if mae_at_60 is None else round(mae_at_60 * 100, 3),
        "rc_at_60_pct": None if rc_at_60 is None else round(rc_at_60 * 100, 3),
        "peak_at_60_pct": None if peak_at_60 is None else round(peak_at_60 * 100, 3),
        "mae_at_90_pct": None if mae_at_90 is None else round(mae_at_90 * 100, 3),
        "rc_at_90_pct": None if rc_at_90 is None else round(rc_at_90 * 100, 3),
        "mae_at_120_pct": None if mae_at_120 is None else round(mae_at_120 * 100, 3),
        "rc_at_120_pct": None if rc_at_120 is None else round(rc_at_120 * 100, 3),
        "fire_hold_m": fire_hold,
        "bars": bars,
        "peak_ge_05_before_end": peak >= PEAK_CAP - 1e-15,
    }


def _p50(xs: list[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return s[len(s) // 2]


def main() -> None:
    v1 = json.loads(SCREEN_V1.read_text(encoding="utf-8"))
    hits = v1["hits"]
    # 全量太慢：种子 + 误杀按 |Δ| 前 12 + 救到前 8
    seed = [h for h in hits if "BERA" in h["inst"]]
    mis = sorted([h for h in hits if h["tag"] == "miskill"], key=lambda h: h["delta"])[:12]
    sav = sorted([h for h in hits if h["tag"] == "saved"], key=lambda h: -h["delta"])[:8]
    # 去重
    picked = []
    seen = set()
    for h in seed + mis + sav:
        k = (h["lab"], h["inst"], h["entry_bj"])
        if k in seen:
            continue
        seen.add(k)
        picked.append(h)

    print(f"jobs={len(picked)} workers=1 shape_vs_miskill", flush=True)
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    rows = []
    for h in picked:
        tr = _load_trade(h["lab"], h["inst"], str(h["entry_bj"]))
        if not tr:
            print(f"  miss trade {h['lab']} {h['inst']}", flush=True)
            continue
        # fire_ts from fire_bj
        fire_ts = int(
            datetime.strptime(h["fire_bj"], "%Y-%m-%d %H:%M:%S")
            .replace(tzinfo=BJ)
            .timestamp()
            * 1000
        )
        feats = _path_feats(tr, ib, fire_ts)
        row = {
            "lab": h["lab"],
            "inst": h["inst"],
            "tag": h["tag"],
            "delta": h["delta"],
            "base_reason": h["base_reason"],
            "base_pnl": h["base_pnl"],
            "v1_fire_bj": h["fire_bj"],
            "v1_hold": h["hold_m_fire"],
            "v1_peak_pct": h["peak_pct"],
            "v1_mae_pct": h["mae_pct"],
            "v1_rc_pct": h["rc_pct"],
            **feats,
        }
        rows.append(row)
        print(
            f"  {h['tag']:7} {h['lab']} {h['inst'].split('-')[0]:10} "
            f"Δ={h['delta']:+.0f} mae3@{feats['hold_mae3']} "
            f"ease_m1@{feats['hold_ease_m1_after_mae3']} "
            f"green@{feats['hold_green_after_mae3']} "
            f"maxRc={feats['after_mae3_max_rc_pct']} "
            f"mae60={feats['mae_at_60_pct']} mae120={feats['mae_at_120_pct']} "
            f"rc60={feats['rc_at_60_pct']} rc120={feats['rc_at_120_pct']}",
            flush=True,
        )

    def agg(tag: str) -> dict:
        xs = [r for r in rows if r["tag"] == tag or (tag == "seed" and "BERA" in r["inst"])]
        if tag == "seed":
            xs = [r for r in rows if "BERA" in r["inst"]]
        elif tag == "miskill":
            xs = [r for r in rows if r["tag"] == "miskill"]
        else:
            xs = [r for r in rows if r["tag"] == "saved"]

        def col(k):
            return [float(r[k]) for r in xs if r.get(k) is not None]

        return {
            "n": len(xs),
            "reasons": dict(Counter(r["base_reason"] for r in xs)),
            "hold_mae3_p50": _p50(col("hold_mae3")),
            "ease_m1_frac": round(
                sum(1 for r in xs if r.get("hold_ease_m1_after_mae3") is not None) / max(len(xs), 1),
                3,
            ),
            "ease_m05_frac": round(
                sum(1 for r in xs if r.get("hold_ease_m05_after_mae3") is not None)
                / max(len(xs), 1),
                3,
            ),
            "green_frac": round(
                sum(1 for r in xs if r.get("hold_green_after_mae3") is not None) / max(len(xs), 1),
                3,
            ),
            "after_mae3_max_rc_p50": _p50(col("after_mae3_max_rc_pct")),
            "mae_at_60_p50": _p50(col("mae_at_60_pct")),
            "mae_at_120_p50": _p50(col("mae_at_120_pct")),
            "rc_at_60_p50": _p50(col("rc_at_60_pct")),
            "rc_at_120_p50": _p50(col("rc_at_120_pct")),
            "v1_mae_p50": _p50(col("v1_mae_pct")),
            "v1_hold_p50": _p50(col("v1_hold")),
            "mae60_ge5_frac": round(
                sum(1 for r in xs if (r.get("mae_at_60_pct") or 0) >= 5) / max(len(xs), 1), 3
            ),
            "mae_fire_ge5_frac": round(
                sum(1 for r in xs if (r.get("v1_mae_pct") or 0) >= 5) / max(len(xs), 1), 3
            ),
        }

    # 假设形状条件纸面（在 v1 全 hits 上，用已有字段近似；精细条件用 rows）
    all_hits = hits

    def paper(name, pred) -> dict:
        keep = [h for h in all_hits if pred(h)]
        # 还要用 rows 精细？先只用 v1 字段 + 若在 rows 里有精细
        n = len(keep)
        n_mis = sum(1 for h in keep if h["tag"] == "miskill")
        seed_ok = any("BERA" in h["inst"] for h in keep)
        rate = n_mis / n if n else 1.0
        return {
            "n_fire": n,
            "n_miskill": n_mis,
            "miskill_rate": round(rate, 4),
            "seed_hit": seed_ok,
            "gate": n >= 5 and rate <= 0.2 and seed_ok,
            "sum_delta": round(sum(h["delta"] for h in keep), 2),
        }

    # 精细：用 rows 里算好的特征反推规则候选（仅样本）
    def paper_rows(name, pred) -> dict:
        keep = [r for r in rows if pred(r)]
        n = len(keep)
        n_mis = sum(1 for r in keep if r["tag"] == "miskill")
        seed_ok = any("BERA" in r["inst"] for r in keep)
        rate = n_mis / n if n else 1.0
        return {
            "n_fire": n,
            "n_miskill": n_mis,
            "n_saved": sum(1 for r in keep if r["tag"] == "saved"),
            "miskill_rate": round(rate, 4),
            "seed_hit": seed_ok,
            "sum_delta": round(sum(r["delta"] for r in keep), 2),
            "note": "sample only (seed+top mis+top sav), not full gate",
        }

    out = {
        "note": "对照 v1 开火腿路径特征；样本=种子+误杀|Δ|前12+救到前8",
        "agg": {
            "seed": agg("seed"),
            "miskill_sample": agg("miskill"),
            "saved_sample": agg("saved"),
        },
        "rows": rows,
        "v1_paper_filters": {
            "v1": paper("v1", lambda h: True),
            "hold_ge_120": paper("h120", lambda h: h["hold_m_fire"] >= 120),
            "mae_fire_lt_5": paper("mae<5", lambda h: h["mae_pct"] < 5),
            "mae_fire_lt_4": paper("mae<4", lambda h: h["mae_pct"] < 4),
            "hold120_mae_lt5": paper(
                "h120_m5", lambda h: h["hold_m_fire"] >= 120 and h["mae_pct"] < 5
            ),
            "rc_fire_gt_m4": paper("rc>-4", lambda h: h["rc_pct"] > -4),  # 不要太深
        },
        "sample_shape_filters": {
            "no_ease_m1": paper_rows(
                "no_e1", lambda r: r.get("hold_ease_m1_after_mae3") is None
            ),
            "no_ease_m05": paper_rows(
                "no_e05", lambda r: r.get("hold_ease_m05_after_mae3") is None
            ),
            "no_green": paper_rows(
                "no_g", lambda r: r.get("hold_green_after_mae3") is None
            ),
            "ease_m1_but_max_rc_lt_m05": paper_rows(
                "soft_ease",
                lambda r: (r.get("after_mae3_max_rc_pct") or -99) < -0.5,
            ),
            "mae60_lt_5": paper_rows(
                "m60", lambda r: (r.get("mae_at_60_pct") or 99) < 5
            ),
            "mae120_lt_5_and_hold_ge_120": paper_rows(
                "m120",
                lambda r: (r.get("mae_at_120_pct") or 99) < 5
                and (r.get("fire_hold_m") or 0) >= 120,
            ),
            "stuck_band": paper_rows(
                "stuck",
                # 磨：mae3 后最浅 rc 仍 ≤−0.5%（允许轻 bounce 但不翻到 −0.5 内），
                # 且 120m 时 mae 仍 <5%（未瀑布），v1 hold≥120
                lambda r: (r.get("after_mae3_max_rc_pct") or 99) <= -0.5
                and (r.get("mae_at_120_pct") or 99) < 5
                and (r.get("fire_hold_m") or 0) >= 120,
            ),
        },
        "shape_read": [
            "种子：mae3@42；57m 轻 bounce 到 rc≈−0.99%（不是翻绿）；"
            "60–180m 横在 −1.4~−1.9%；122m 才再 ≤−2% 开火；峰长期 <0.5%；"
            "开火时 mae 仍≈3.2%（浅卡死），其后才加深到 SL。",
            "v2 用 rc>−1% 作废 → 种子 −0.993% 误杀种子。",
            "误杀多数 60m 已深 mae≥5% 或随后 trail/major_flat；"
            "与种子「浅 mae 横磨两小时」不同。",
        ],
        "next_rule_draft_v3": [
            "short only",
            "first 60m mae ≥ 3%",
            "peak always < 0.5% (cancel if ≥0.5%)",
            "after mae≥3%: close rc > −0.5% → cancel（允许轻 bounce 到 −1%，禁止接近翻绿）",
            "hold ≥ 120m",
            "at fire: mae still < 5%（浅卡死，禁止已瀑布）AND rc ≤ −2%",
            "optional: 120m 时 mae 仍 < 5%",
        ],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)
    print("=== agg ===", flush=True)
    for k, v in out["agg"].items():
        print(k, json.dumps(v, ensure_ascii=False), flush=True)
    print("=== v1 paper ===", flush=True)
    for k, v in out["v1_paper_filters"].items():
        print(k, v, flush=True)
    print("=== sample shape ===", flush=True)
    for k, v in out["sample_shape_filters"].items():
        print(k, v, flush=True)


if __name__ == "__main__":
    main()
