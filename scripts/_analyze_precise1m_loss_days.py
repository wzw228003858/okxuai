#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Analyze precise-1m loss-day commonality from existing daily CSVs + BTC/ETH.

Outputs runs/bt_flows/_precise1m_loss_day_commonality.json/.txt
"""
from __future__ import annotations

import csv
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")

import retest_F_live_now as bt  # noqa: E402
import retest_live_8slot_hold18_last1y as h18  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
OUT_J = FLOW / "_precise1m_loss_day_commonality.json"
OUT_T = FLOW / "_precise1m_loss_day_commonality.txt"

ZH2EN = {
    "日期": "day",
    "已实现权益": "eq",
    "市值权益": "mtm",
    "当日盈亏": "day_pnl",
    "当日收益率%": "day_ret_pct",
    "累计最大回撤%": "dd",
    "权益峰值": "peak",
    "当日最低市值": "min_mtm",
    "当日开仓": "n_enter",
    "当日止盈": "n_tp",
    "当日止损": "n_sl",
    "当日超时平": "n_maxhold",
    "日终持仓": "n_open",
    "当日平仓": "n_exit",
    "当日补金": "topup",
    "累计补金": "topup_cum",
}

# Precise-1m related dailies worth comparing
SERIES = [
    ("base_opt_precise1m", FLOW / "F_sl10_opt_precise1m_eq500_last1y_base_melt17_v20_daily.csv"),
    ("s0_base_struct", FLOW / "F_sl10_struct_precise1m_eq500_last1y_s0_base_short_daily.csv"),
    ("r3_base", FLOW / "F_sl10_r3_dayflow_precise1m_eq500_last1y_r3_base_daily.csv"),
    ("r5_abs8_precise", FLOW / "F_sl10_r5_smoke_precise_follow_r5_abs8_daily.csv"),
    ("d0_base_dense", FLOW / "F_sl10_dense_antisL_precise1m_eq500_last1y_d0_base_dense_daily.csv"),
    ("d1_sid0", FLOW / "F_sl10_dense_antisL_precise1m_eq500_last1y_d1_sid0_daily.csv"),
]


def load_daily(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig") as f:
        raw = list(csv.DictReader(f))
    out = []
    for r in raw:
        d = {}
        for k, v in r.items():
            kk = ZH2EN.get((k or "").strip().lstrip("\ufeff"), (k or "").strip())
            d[kk] = v
        if not d.get("day"):
            continue
        for k in ("day_pnl", "day_ret_pct", "mtm", "eq", "dd"):
            try:
                d[k] = float(d.get(k) or 0)
            except Exception:
                d[k] = 0.0
        for k in ("n_enter", "n_tp", "n_sl", "n_maxhold", "n_exit", "n_open"):
            try:
                d[k] = int(float(d.get(k) or 0))
            except Exception:
                d[k] = 0
        out.append(d)
    return out


def active_until_ruin(daily: list[dict]) -> list[dict]:
    """Drop post-ruin flat tail (mtm<100 and no trades)."""
    out = []
    for d in daily:
        traded = int(d.get("n_enter") or 0) + int(d.get("n_exit") or 0)
        if out and float(d.get("mtm") or 0) < 100 and traded == 0:
            break
        out.append(d)
    return out


def summarize(name: str, daily: list[dict], maps: dict) -> dict:
    daily = active_until_ruin(daily)
    if not daily:
        return {"name": name, "error": "empty"}

    def tag(day: str) -> dict:
        rets = {k.split("-")[0]: h18._day_ret(maps, k, day) for k in h18.MAJORS}
        btc, eth, sol = rets.get("BTC"), rets.get("ETH"), rets.get("SOL")
        return {
            "btc": btc,
            "eth": eth,
            "sol": sol,
            "btc_up": btc is not None and btc > 0,
            "eth_up": eth is not None and eth > 0,
            "both_up": btc is not None and eth is not None and btc > 0 and eth > 0,
            "both_dn": btc is not None and eth is not None and btc < 0 and eth < 0,
            "btc_ge_1pct": btc is not None and btc >= 0.01,
            "btc_ge_2pct": btc is not None and btc >= 0.02,
        }

    loss, win, flat = [], [], []
    for d in daily:
        pnl = float(d["day_pnl"])
        t = tag(str(d["day"]))
        row = {**d, **t}
        if pnl < -1e-9:
            loss.append(row)
        elif pnl > 1e-9:
            win.append(row)
        else:
            flat.append(row)

    def avg(rows, key):
        if not rows:
            return 0.0
        return sum(float(r.get(key) or 0) for r in rows) / len(rows)

    def pct(rows, pred):
        if not rows:
            return 0.0
        return 100.0 * sum(1 for r in rows if pred(r)) / len(rows)

    # loss mass by regime
    pnl_both_up = sum(r["day_pnl"] for r in loss if r["both_up"])
    pnl_not = sum(r["day_pnl"] for r in loss if not r["both_up"])
    pnl_btc_up = sum(r["day_pnl"] for r in loss if r["btc_up"])

    # structure of loss days
    high_sl = [r for r in loss if r["n_sl"] >= 2]
    whip = [r for r in loss if r["n_tp"] >= 2 and r["n_sl"] >= 2]  # TP then still lose
    bleed_no_sl = [r for r in loss if r["n_sl"] == 0 and r["n_tp"] + r["n_maxhold"] > 0]
    reopen_heavy = [r for r in loss if r["n_enter"] >= 10]

    # consecutive loss streaks
    streak = 0
    max_streak = 0
    streaks = []
    for d in daily:
        if d["day_pnl"] < 0:
            streak += 1
            max_streak = max(max_streak, streak)
        else:
            if streak:
                streaks.append(streak)
            streak = 0
    if streak:
        streaks.append(streak)

    worst = sorted(loss, key=lambda x: x["day_pnl"])[:10]
    worst_out = []
    for r in worst:
        worst_out.append(
            {
                "day": r["day"],
                "day_pnl": round(r["day_pnl"], 2),
                "day_ret_pct": round(r["day_ret_pct"], 2),
                "btc": None if r["btc"] is None else round(r["btc"] * 100, 2),
                "eth": None if r["eth"] is None else round(r["eth"] * 100, 2),
                "both_up": r["both_up"],
                "n_enter": r["n_enter"],
                "n_tp": r["n_tp"],
                "n_sl": r["n_sl"],
                "n_maxhold": r["n_maxhold"],
                "pattern": (
                    "majors_up+SL"
                    if r["both_up"] and r["n_sl"] >= 1
                    else "majors_up_noSL"
                    if r["both_up"]
                    else "whipsaw_TP+SL"
                    if r["n_tp"] >= 2 and r["n_sl"] >= 2
                    else "multi_SL"
                    if r["n_sl"] >= 2
                    else "bleed_hold"
                    if r["n_sl"] == 0
                    else "other"
                ),
            }
        )

    # all both_up days outcome
    both_up_days = [d for d in daily if tag(str(d["day"]))["both_up"]]
    both_up_loss_n = sum(1 for d in both_up_days if d["day_pnl"] < 0)

    return {
        "name": name,
        "n_days": len(daily),
        "n_loss": len(loss),
        "n_win": len(win),
        "end_mtm": daily[-1]["mtm"],
        "sum_loss": round(sum(r["day_pnl"] for r in loss), 2),
        "sum_win": round(sum(r["day_pnl"] for r in win), 2),
        "loss_pct_days": round(100.0 * len(loss) / max(1, len(daily)), 1),
        # majors
        "loss_both_up_pct": round(pct(loss, lambda r: r["both_up"]), 1),
        "loss_btc_up_pct": round(pct(loss, lambda r: r["btc_up"]), 1),
        "loss_btc_ge1pct_pct": round(pct(loss, lambda r: r["btc_ge_1pct"]), 1),
        "loss_pnl_both_up": round(pnl_both_up, 2),
        "loss_pnl_not_both_up": round(pnl_not, 2),
        "loss_pnl_btc_up": round(pnl_btc_up, 2),
        "both_up_days": len(both_up_days),
        "both_up_days_loss_pct": round(100.0 * both_up_loss_n / max(1, len(both_up_days)), 1),
        # structure
        "avg_loss_day": {
            "pnl": round(avg(loss, "day_pnl"), 2),
            "enter": round(avg(loss, "n_enter"), 2),
            "tp": round(avg(loss, "n_tp"), 2),
            "sl": round(avg(loss, "n_sl"), 2),
            "maxhold": round(avg(loss, "n_maxhold"), 2),
        },
        "avg_win_day": {
            "pnl": round(avg(win, "day_pnl"), 2),
            "enter": round(avg(win, "n_enter"), 2),
            "tp": round(avg(win, "n_tp"), 2),
            "sl": round(avg(win, "n_sl"), 2),
        },
        "loss_with_sl_ge2_pct": round(pct(loss, lambda r: r["n_sl"] >= 2), 1),
        "loss_whipsaw_tp_sl_pct": round(pct(loss, lambda r: r["n_tp"] >= 2 and r["n_sl"] >= 2), 1),
        "loss_bleed_no_sl_pct": round(pct(loss, lambda r: r["n_sl"] == 0), 1),
        "loss_heavy_reopen_ge10_pct": round(pct(loss, lambda r: r["n_enter"] >= 10), 1),
        "max_loss_streak": max_streak,
        "n_high_sl_loss_days": len(high_sl),
        "n_whipsaw_loss_days": len(whip),
        "n_bleed_no_sl": len(bleed_no_sl),
        "n_reopen_heavy": len(reopen_heavy),
        "worst10": worst_out,
    }


def main() -> int:
    print("loading panel for BTC/ETH day rets...", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    del panel

    reports = []
    for name, path in SERIES:
        daily = load_daily(path)
        if not daily:
            print(f"skip missing {name}", flush=True)
            continue
        rep = summarize(name, daily, maps)
        reports.append(rep)
        print(
            f"{name}: days={rep['n_days']} loss={rep['n_loss']} "
            f"both_up_loss%={rep['loss_both_up_pct']} "
            f"both_up_day_loss%={rep['both_up_days_loss_pct']} "
            f"sl>=2%={rep['loss_with_sl_ge2_pct']} whip%={rep['loss_whipsaw_tp_sl_pct']}",
            flush=True,
        )

    # cross-series common worst days (among short-book series)
    day_hits = Counter()
    day_pnl = defaultdict(list)
    for rep in reports:
        if rep.get("name") == "r5_abs8_precise":
            continue  # selective pack, different universe of days
        for w in rep.get("worst10") or []:
            day_hits[w["day"]] += 1
            day_pnl[w["day"]].append(w["day_pnl"])

    common_worst = [
        {
            "day": d,
            "appear_in_series": n,
            "avg_pnl": round(sum(day_pnl[d]) / len(day_pnl[d]), 2),
        }
        for d, n in day_hits.most_common(15)
        if n >= 2
    ]

    # synthesize commonality thesis
    bases = [r for r in reports if r["name"] in {"base_opt_precise1m", "s0_base_struct", "r3_base", "d0_base_dense"}]
    thesis = []
    if bases:
        bu = sum(r["loss_both_up_pct"] for r in bases) / len(bases)
        bul = sum(r["both_up_days_loss_pct"] for r in bases) / len(bases)
        whip = sum(r["loss_whipsaw_tp_sl_pct"] for r in bases) / len(bases)
        hsl = sum(r["loss_with_sl_ge2_pct"] for r in bases) / len(bases)
        thesis = [
            f"Across dense short packs, ~{bu:.0f}% of LOSS days are BTC+ETH both-up.",
            f"When BTC+ETH both-up, strategy loses that day ~{bul:.0f}% of the time.",
            f"~{hsl:.0f}% of loss days have ≥2 SLs (direction wrong / squeeze).",
            f"~{whip:.0f}% of loss days are whipsaw (≥2 TP and ≥2 SL same day) — short bounce then squeeze.",
            "Win days: fewer SLs, more TPs; loss days: reopen heavy after SL (density without direction filter).",
            "Implication: keep density but block shorts on up/majors-up / not-worsening bounce — SL=wrong dir.",
        ]

    payload = {
        "timing": "precise cascade→1m related dailies",
        "thesis": thesis,
        "common_worst_days": common_worst,
        "series": reports,
    }
    OUT_J.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["=== precise1m loss-day commonality ===", ""]
    for t in thesis:
        lines.append(f"- {t}")
    lines += ["", "common worst days (appear in ≥2 dense series):"]
    for c in common_worst[:10]:
        lines.append(f"  {c['day']}  hits={c['appear_in_series']}  avg_pnl={c['avg_pnl']}")
    lines.append("")
    for rep in reports:
        lines += [
            f"## {rep['name']}",
            f"  days={rep['n_days']} loss={rep['n_loss']} win={rep['n_win']} end_mtm={rep['end_mtm']}",
            f"  loss_both_up%={rep['loss_both_up_pct']}  both_up_day→loss%={rep['both_up_days_loss_pct']}",
            f"  loss_pnl both_up={rep['loss_pnl_both_up']}  other={rep['loss_pnl_not_both_up']}",
            f"  loss struct: sl≥2={rep['loss_with_sl_ge2_pct']}% whip={rep['loss_whipsaw_tp_sl_pct']}% "
            f"noSL={rep['loss_bleed_no_sl_pct']}% enter≥10={rep['loss_heavy_reopen_ge10_pct']}%",
            f"  avg loss day enter/tp/sl={rep['avg_loss_day']['enter']}/{rep['avg_loss_day']['tp']}/{rep['avg_loss_day']['sl']}",
            f"  avg win  day enter/tp/sl={rep['avg_win_day']['enter']}/{rep['avg_win_day']['tp']}/{rep['avg_win_day']['sl']}",
            f"  max_loss_streak={rep['max_loss_streak']}",
            "  worst5:",
        ]
        for w in (rep.get("worst10") or [])[:5]:
            lines.append(
                f"    {w['day']} pnl={w['day_pnl']} btc={w['btc']}% eth={w['eth']}% "
                f"ent={w['n_enter']} tp={w['n_tp']} sl={w['n_sl']} [{w['pattern']}]"
            )
        lines.append("")
    lines.append(f"wrote {OUT_J}")
    OUT_T.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
