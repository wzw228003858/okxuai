#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Analyze DD causes from trend_side coarse daily CSVs."""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
OUT = FLOW / "trend_side_dd_diagnosis.json"


def load(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    keys = list(rows[0].keys()) if rows else []

    def g(row: dict, *cands: str) -> str | None:
        for k in keys:
            for c in cands:
                if c in k:
                    return row[k]
        return None

    out = []
    for row in rows:
        out.append(
            {
                "day": g(row, "日期", "day"),
                "mtm": float(g(row, "市值权益", "mtm") or 0),
                "eq": float(g(row, "已实现权益", "eq") or 0),
                "pnl": float(g(row, "当日盈亏", "day_pnl") or 0),
                "ret": float(g(row, "当日收益率", "day_ret") or 0),
                "dd": float(g(row, "累计最大回撤", "dd") or 0),
                "ent": int(float(g(row, "当日开仓", "n_enter") or 0)),
                "tp": int(float(g(row, "当日止盈", "n_tp") or 0)),
                "sl": int(float(g(row, "当日止损", "n_sl") or 0)),
                "mh": int(float(g(row, "当日超时", "n_maxhold") or 0)),
            }
        )
    return out


def analyze(series: list[dict], label: str) -> dict:
    peak = 0.0
    max_dd = 0.0
    worst = None
    cur_peak_day = None
    cur_peak_eq = 0.0
    for x in series:
        if x["mtm"] > peak:
            peak = x["mtm"]
            cur_peak_day = x["day"]
            cur_peak_eq = x["mtm"]
        if peak > 0:
            dnow = (peak - x["mtm"]) / peak * 100
            if dnow > max_dd:
                max_dd = dnow
                worst = {
                    "dd": round(max_dd, 2),
                    "peak_day": cur_peak_day,
                    "trough_day": x["day"],
                    "peak_eq": round(cur_peak_eq, 2),
                    "trough_eq": round(x["mtm"], 2),
                }

    worst_days = sorted(series, key=lambda x: x["pnl"])[:12]
    # longest loss streak
    best_streak = 0
    best_i = 0
    best_loss = 0.0
    i = 0
    while i < len(series):
        if series[i]["pnl"] >= 0:
            i += 1
            continue
        j = i
        loss = 0.0
        while j < len(series) and series[j]["pnl"] < 0:
            loss += series[j]["pnl"]
            j += 1
        if j - i > best_streak or (j - i == best_streak and loss < best_loss):
            best_streak = j - i
            best_i = i
            best_loss = loss
        i = j

    by_year = {}
    yagg: dict = defaultdict(
        lambda: {
            "pnl": 0.0,
            "sl": 0,
            "tp": 0,
            "ent": 0,
            "min_mtm": 1e99,
            "max_mtm": 0.0,
            "days": 0,
            "loss_days": 0,
        }
    )
    for x in series:
        yy = x["day"][:4]
        d = yagg[yy]
        d["pnl"] += x["pnl"]
        d["sl"] += x["sl"]
        d["tp"] += x["tp"]
        d["ent"] += x["ent"]
        d["min_mtm"] = min(d["min_mtm"], x["mtm"])
        d["max_mtm"] = max(d["max_mtm"], x["mtm"])
        d["days"] += 1
        if x["pnl"] < 0:
            d["loss_days"] += 1
    for yy, d in yagg.items():
        by_year[yy] = {
            "pnl": round(d["pnl"], 1),
            "ent": d["ent"],
            "sl": d["sl"],
            "tp": d["tp"],
            "loss_days": d["loss_days"],
            "days": d["days"],
            "mtm_min": round(d["min_mtm"], 1),
            "mtm_max": round(d["max_mtm"], 1),
        }

    episodes = []
    i = 0
    running_ath = -1e99
    while i < len(series) - 1:
        if series[i]["mtm"] >= running_ath - 1e-9:
            running_ath = series[i]["mtm"]
            peak_eq = series[i]["mtm"]
            peak_day = series[i]["day"]
            trough = peak_eq
            trough_day = peak_day
            j = i + 1
            while j < len(series) and series[j]["mtm"] < peak_eq:
                if series[j]["mtm"] < trough:
                    trough = series[j]["mtm"]
                    trough_day = series[j]["day"]
                j += 1
            dd = (peak_eq - trough) / peak_eq * 100 if peak_eq > 0 else 0
            if dd >= 25:
                t_idx = next(k for k, s in enumerate(series) if s["day"] == trough_day)
                chunk = series[i : t_idx + 1]
                sl = sum(x["sl"] for x in chunk)
                tp = sum(x["tp"] for x in chunk)
                ent = sum(x["ent"] for x in chunk)
                loss_d = sum(1 for x in chunk if x["pnl"] < 0)
                # big loss days in episode
                big = sorted(chunk, key=lambda x: x["pnl"])[:5]
                episodes.append(
                    {
                        "peak": peak_day,
                        "trough": trough_day,
                        "dd": round(dd, 2),
                        "peak_eq": round(peak_eq, 1),
                        "trough_eq": round(trough, 1),
                        "days": len(chunk),
                        "sl": sl,
                        "tp": tp,
                        "ent": ent,
                        "loss_days": loss_d,
                        "pnl": round(sum(x["pnl"] for x in chunk), 1),
                        "sl_per_day": round(sl / max(1, len(chunk)), 2),
                        "worst_days": [
                            {
                                "day": b["day"],
                                "pnl": round(b["pnl"], 1),
                                "sl": b["sl"],
                                "tp": b["tp"],
                                "ret": round(b["ret"], 2),
                            }
                            for b in big
                        ],
                    }
                )
            i = j if j > i else i + 1
        else:
            i += 1
    episodes = sorted(episodes, key=lambda e: e["dd"], reverse=True)[:10]

    neg = [x for x in series if x["pnl"] < 0]
    neg_sum = sum(x["pnl"] for x in neg) or -1e-9
    sl_share = {}
    for thr in (2, 3, 4, 5):
        bad = [x for x in series if x["sl"] >= thr]
        sl_share[f"sl>={thr}"] = {
            "n_days": len(bad),
            "pnl_sum": round(sum(x["pnl"] for x in bad), 1),
            "share_of_neg_pnl_pct": round(
                sum(x["pnl"] for x in bad if x["pnl"] < 0) / neg_sum * 100, 1
            ),
        }

    # day ret buckets during path to worst trough
    path = []
    if worst:
        collecting = False
        for x in series:
            if x["day"] == worst["peak_day"]:
                collecting = True
            if collecting:
                path.append(x)
            if x["day"] == worst["trough_day"]:
                break
    path_sl = sum(x["sl"] for x in path)
    path_tp = sum(x["tp"] for x in path)

    # melt-like: days with ret <= -17%
    meltish = [x for x in series if x["ret"] <= -17]
    # compound cliff: from high equity, single day -20%+
    cliffs = [x for x in series if x["ret"] <= -20]

    return {
        "label": label,
        "n_days": len(series),
        "end_mtm": round(series[-1]["mtm"], 2) if series else 0,
        "final_dd": series[-1]["dd"] if series else 0,
        "worst_drawdown": worst,
        "longest_loss_streak": {
            "days": best_streak,
            "from": series[best_i]["day"] if series else None,
            "to": series[best_i + best_streak - 1]["day"] if best_streak else None,
            "pnl": round(best_loss, 1),
        },
        "by_year": by_year,
        "top_dd_episodes": episodes,
        "worst_single_days": [
            {
                "day": x["day"],
                "pnl": round(x["pnl"], 1),
                "ret": round(x["ret"], 2),
                "mtm": round(x["mtm"], 1),
                "sl": x["sl"],
                "tp": x["tp"],
                "ent": x["ent"],
                "dd": x["dd"],
            }
            for x in worst_days
        ],
        "sl_day_share": sl_share,
        "path_to_worst": {
            "sl": path_sl,
            "tp": path_tp,
            "days": len(path),
            "sl_per_day": round(path_sl / max(1, len(path)), 2),
        },
        "days_ret_le_neg17": len(meltish),
        "days_ret_le_neg20": len(cliffs),
        "cliff_examples": [
            {"day": x["day"], "ret": round(x["ret"], 2), "pnl": round(x["pnl"], 1), "sl": x["sl"]}
            for x in sorted(cliffs, key=lambda z: z["ret"])[:8]
        ],
    }


def main() -> int:
    files = {
        "trend_side": FLOW / "live_melt17_trend_side_2021now_coarse_eq500_daily.csv",
        "trend_side+f": FLOW / "live_melt17_trend_side_f_2021now_coarse_eq500_daily.csv",
    }
    report = {}
    for lab, path in files.items():
        print(f"=== {lab} ===", flush=True)
        s = load(path)
        d = analyze(s, lab)
        report[lab] = d
        w = d["worst_drawdown"]
        print(
            f"DD={w['dd']}% peak {w['peak_day']}@{w['peak_eq']} -> "
            f"trough {w['trough_day']}@{w['trough_eq']}",
            flush=True,
        )
        print("top episodes:", flush=True)
        for e in d["top_dd_episodes"][:5]:
            print(
                f"  {e['peak']}->{e['trough']} dd={e['dd']}% "
                f"sl/d={e['sl_per_day']} lossD={e['loss_days']}/{e['days']}",
                flush=True,
            )
        print("sl share:", d["sl_day_share"], flush=True)
        print("years:", {k: v["pnl"] for k, v in d["by_year"].items()}, flush=True)
        print(flush=True)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
