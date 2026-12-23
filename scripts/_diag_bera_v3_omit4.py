# -*- coding: utf-8 -*-
"""bera_exit v3 剩 4 误杀 vs 种子/救到：挖下一条形状条件。"""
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
SCREEN = FLOW / "F_probe_bj01_bera_exit_screen_v3.json"
OUT = FLOW / "F_diag_bera_v3_omit4.json"
BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
MIN_MS = 60_000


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


def _feats(tr: dict, ib: IntraBarResolver, fire_ts: int) -> dict:
    entry_px = float(tr["entry_px"])
    entry_ts = _ts_ms(tr, "entry_ts")
    exit_ts = _ts_ms(tr, "exit_ts")

    peak = mae = h60 = 0.0
    t_mae3 = t_soft = t_soft05 = None
    # soft 后到 fire：最深 mae、最红 rc、是否再 soft、soft→再红间隔
    soft_seen = False
    after_soft_max_mae = 0.0
    after_soft_min_rc = 0.0
    re_soft_after_deep = False  # soft 后曾 mae≥4% 又 bounce 到 rc>-2%
    # 60–120 窗
    mae_at = {}
    rc_at = {}
    peak_at = {}
    # fire 前 N 分钟内 mae 是否仍在爬
    mae_30m_before_fire = None
    peak_30m_before_fire = None
    # 首次 soft 时 hold / 首次 soft 时 mae
    soft_hold = soft_mae = None
    # 连续 rc≤−2% 在 fire 前多久
    deep_streak = 0
    # soft 时刻到 fire 的分钟
    # 开火前是否曾 mae≥4.5%
    ever_mae45_before_fire = False
    ever_mae4_before_fire = False

    rows_1m = []
    h0 = (entry_ts // HOUR_MS) * HOUR_MS
    h1 = (fire_ts // HOUR_MS) * HOUR_MS
    for href in range(h0, h1 + HOUR_MS, HOUR_MS):
        try:
            chunk = ib._hour_rows(str(tr["inst"]), "1m", int(href), fetch=True) or []
        except Exception:
            chunk = []
        for r in sorted(chunk, key=lambda x: int(float(x[0]))):
            t = int(float(r[0]))
            if t < entry_ts or t > fire_ts:
                continue
            _o, h, l, c = map(float, (r[1], r[2], r[3], r[4]))
            if h <= 0 or l <= 0 or c <= 0:
                continue
            fav = (entry_px - l) / entry_px
            adv = (h - entry_px) / entry_px
            rc = (entry_px - c) / entry_px
            hold_m = (t - entry_ts) // MIN_MS + 1
            peak = max(peak, fav)
            mae = max(mae, adv)
            if hold_m <= 60:
                h60 = max(h60, adv)
            for mark in (60, 90, 120, 150, 180):
                if hold_m == mark:
                    mae_at[mark] = mae
                    rc_at[mark] = rc
                    peak_at[mark] = peak
            if mae >= 0.03 - 1e-15 and t_mae3 is None:
                t_mae3 = t
            if mae >= 0.03 - 1e-15 and rc > -0.02 + 1e-15 and t_soft is None:
                t_soft = t
                soft_hold = hold_m
                soft_mae = mae
                soft_seen = True
            if soft_seen:
                after_soft_max_mae = max(after_soft_max_mae, mae)
                after_soft_min_rc = min(after_soft_min_rc, rc) if after_soft_min_rc else rc
                after_soft_min_rc = min(after_soft_min_rc, rc)
                if after_soft_max_mae >= 0.04 - 1e-15 and rc > -0.02 + 1e-15:
                    re_soft_after_deep = True
            if mae >= 0.03 - 1e-15 and rc > -0.005 + 1e-15 and t_soft05 is None:
                t_soft05 = t
            if mae >= 0.045 - 1e-15:
                ever_mae45_before_fire = True
            if mae >= 0.04 - 1e-15:
                ever_mae4_before_fire = True
            if rc <= -0.02 + 1e-15:
                deep_streak += 1
            else:
                deep_streak = 0
            rows_1m.append((t, hold_m, peak, mae, rc))

    # 30m before fire
    for t, hold_m, pk, m, rc in rows_1m:
        if fire_ts - t >= 30 * MIN_MS and fire_ts - t < 31 * MIN_MS:
            mae_30m_before_fire = m
            peak_30m_before_fire = pk

    def hold_of(ts):
        if ts is None:
            return None
        return int((ts - entry_ts) // MIN_MS + 1)

    soft_to_fire = None
    if t_soft is not None:
        soft_to_fire = int((fire_ts - t_soft) // MIN_MS)

    # fire 当分钟
    fire_mae = fire_rc = fire_peak = None
    if rows_1m:
        fire_peak, fire_mae, fire_rc = rows_1m[-1][2], rows_1m[-1][3], rows_1m[-1][4]

    # soft 是否发生在「很早」且之后长时间深套（soft@前30m vs soft 接近 fire）
    return {
        "h60_mae_pct": round(h60 * 100, 3),
        "hold_mae3": hold_of(t_mae3),
        "hold_soft": soft_hold,
        "soft_mae_pct": None if soft_mae is None else round(soft_mae * 100, 3),
        "hold_soft05": hold_of(t_soft05),
        "soft_to_fire_m": soft_to_fire,
        "after_soft_max_mae_pct": round(after_soft_max_mae * 100, 3),
        "after_soft_min_rc_pct": round(after_soft_min_rc * 100, 3),
        "re_soft_after_mae4": re_soft_after_deep,
        "ever_mae4_before_fire": ever_mae4_before_fire,
        "ever_mae45_before_fire": ever_mae45_before_fire,
        "deep_streak_at_fire": deep_streak,
        "mae_at_60_pct": None if 60 not in mae_at else round(mae_at[60] * 100, 3),
        "rc_at_60_pct": None if 60 not in rc_at else round(rc_at[60] * 100, 3),
        "mae_at_90_pct": None if 90 not in mae_at else round(mae_at[90] * 100, 3),
        "rc_at_90_pct": None if 90 not in rc_at else round(rc_at[90] * 100, 3),
        "mae_at_120_pct": None if 120 not in mae_at else round(mae_at[120] * 100, 3),
        "rc_at_120_pct": None if 120 not in rc_at else round(rc_at[120] * 100, 3),
        "peak_at_120_pct": None if 120 not in peak_at else round(peak_at[120] * 100, 3),
        "mae_30m_before_fire_pct": None
        if mae_30m_before_fire is None
        else round(mae_30m_before_fire * 100, 3),
        "fire_mae_pct": None if fire_mae is None else round(fire_mae * 100, 3),
        "fire_rc_pct": None if fire_rc is None else round(fire_rc * 100, 3),
        "fire_peak_pct": None if fire_peak is None else round(fire_peak * 100, 3),
        "base_exit_after_fire_m": int((exit_ts - fire_ts) // MIN_MS),
    }


def main() -> None:
    d = json.loads(SCREEN.read_text(encoding="utf-8"))
    hits = d["hits"]
    print(f"jobs={len(hits)} workers=1 v3_omit4", flush=True)
    ib = IntraBarResolver(offline=False, http_workers=4)
    ib.drop_cache_daily = False
    rows = []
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
        feats = _feats(tr, ib, fire_ts)
        row = {
            "lab": h["lab"],
            "inst": h["inst"].split("-")[0],
            "tag": h["tag"],
            "delta": h["delta"],
            "base_reason": h["base_reason"],
            "v3_hold": h["hold_m_fire"],
            "v3_mae": h["mae_pct"],
            "v3_rc": h["rc_pct"],
            "v3_peak": h["peak_pct"],
            **feats,
        }
        rows.append(row)
        print(
            f"  {h['tag']:7} {row['inst']:10} Δ={h['delta']:+6.1f} "
            f"{h['base_reason']:16} soft@{feats['hold_soft']} "
            f"soft→fire={feats['soft_to_fire_m']}m "
            f"softMae={feats['soft_mae_pct']} "
            f"afterMaxMae={feats['after_soft_max_mae_pct']} "
            f"mae120={feats['mae_at_120_pct']} rc120={feats['rc_at_120_pct']} "
            f"mae4={feats['ever_mae4_before_fire']} "
            f"exitAfter={feats['base_exit_after_fire_m']}m "
            f"deepStreak={feats['deep_streak_at_fire']}",
            flush=True,
        )

    mis = [r for r in rows if r["tag"] == "miskill"]
    sav = [r for r in rows if r["tag"] == "saved"]
    seed = [r for r in rows if r["inst"] == "BERA"]

    def paper(pred):
        keep = [r for r in rows if pred(r)]
        n = len(keep)
        n_mis = sum(1 for r in keep if r["tag"] == "miskill")
        seed_ok = any(r["inst"] == "BERA" for r in keep)
        rate = n_mis / n if n else 1.0
        return {
            "n_fire": n,
            "n_saved": sum(1 for r in keep if r["tag"] == "saved"),
            "n_miskill": n_mis,
            "miskill_rate": round(rate, 4),
            "seed_hit": seed_ok,
            "gate": n >= 5 and rate <= 0.2 and seed_ok,
            "sum_delta": round(sum(r["delta"] for r in keep), 2),
            "kept": [f"{r['inst']}/{r['tag']}" for r in keep],
        }

    # 候选：相对 v3 全 hits 纸面收紧（同火点过滤；真延迟条件需重筛）
    cands = {
        "v3": paper(lambda r: True),
        # soft 不能太早：种子 soft@~45（01:45 entry 01:00 → hold≈45）
        "soft_hold_ge_30": paper(lambda r: (r.get("hold_soft") or 0) >= 30),
        "soft_hold_ge_40": paper(lambda r: (r.get("hold_soft") or 0) >= 40),
        # soft→fire 不能太短（假 soft 贴开火）
        "soft_to_fire_ge_30": paper(lambda r: (r.get("soft_to_fire_m") or 0) >= 30),
        "soft_to_fire_ge_45": paper(lambda r: (r.get("soft_to_fire_m") or 0) >= 45),
        "soft_to_fire_ge_60": paper(lambda r: (r.get("soft_to_fire_m") or 0) >= 60),
        # soft 时 mae 仍浅
        "soft_mae_lt_4": paper(lambda r: (r.get("soft_mae_pct") or 99) < 4),
        "soft_mae_lt_35": paper(lambda r: (r.get("soft_mae_pct") or 99) < 3.5),
        # 开火前从未 mae≥4.5%（种子全程到 fire mae=3.18）
        "never_mae45": paper(lambda r: not r.get("ever_mae45_before_fire")),
        "never_mae4": paper(lambda r: not r.get("ever_mae4_before_fire")),
        # 120m 时仍浅
        "mae120_lt_4": paper(lambda r: (r.get("mae_at_120_pct") or 99) < 4),
        "mae120_lt_35": paper(lambda r: (r.get("mae_at_120_pct") or 99) < 3.5),
        # soft@≥40 + never mae4.5 + soft→fire≥45
        "combo_soft40_nomae45_gap45": paper(
            lambda r: (r.get("hold_soft") or 0) >= 40
            and not r.get("ever_mae45_before_fire")
            and (r.get("soft_to_fire_m") or 0) >= 45
        ),
        "combo_soft30_nomae4_gap45": paper(
            lambda r: (r.get("hold_soft") or 0) >= 30
            and not r.get("ever_mae4_before_fire")
            and (r.get("soft_to_fire_m") or 0) >= 45
        ),
        "combo_mae120_lt4_gap45": paper(
            lambda r: (r.get("mae_at_120_pct") or 99) < 4
            and (r.get("soft_to_fire_m") or 0) >= 45
        ),
        # 峰更紧：误杀 H peak0.493 贴边
        "peak_lt_03": paper(lambda r: (r.get("v3_peak") or 0) < 0.3),
        "peak_lt_04": paper(lambda r: (r.get("v3_peak") or 0) < 0.4),
        # fire mae 更浅
        "fire_mae_lt_4": paper(lambda r: (r.get("v3_mae") or 99) < 4),
        "fire_mae_lt_35": paper(lambda r: (r.get("v3_mae") or 99) < 3.5),
        "combo_peak03_mae4_gap45": paper(
            lambda r: (r.get("v3_peak") or 0) < 0.3
            and (r.get("v3_mae") or 99) < 4
            and (r.get("soft_to_fire_m") or 0) >= 45
        ),
    }

    out = {
        "note": "v3 全 10 火路径细拆；纸面收紧同火点过滤，过门候选仍须 v4 重扫确认",
        "seed": seed,
        "miskills": mis,
        "saves": sav,
        "rows": rows,
        "paper_tighten": cands,
        "omit_read": [],
    }
    # 自动写 omit_read
    for m in mis:
        out["omit_read"].append(
            {
                "inst": m["inst"],
                "delta": m["delta"],
                "reason": m["base_reason"],
                "soft_hold": m["hold_soft"],
                "soft_to_fire_m": m["soft_to_fire_m"],
                "soft_mae_pct": m["soft_mae_pct"],
                "mae120": m["mae_at_120_pct"],
                "ever_mae4": m["ever_mae4_before_fire"],
                "ever_mae45": m["ever_mae45_before_fire"],
                "peak": m["v3_peak"],
                "exit_after_m": m["base_exit_after_fire_m"],
            }
        )
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote", OUT, flush=True)
    print("=== paper ===", flush=True)
    for k, v in cands.items():
        mark = " PASS" if v["gate"] else ""
        print(
            f"  {k:32} n={v['n_fire']} mis={v['n_miskill']} "
            f"rate={v['miskill_rate']:.0%} seed={v['seed_hit']} "
            f"sumΔ={v['sum_delta']:+.1f}{mark} {v['kept']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
