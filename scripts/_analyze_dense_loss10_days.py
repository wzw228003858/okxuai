#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Scan dense precise1m daily CSVs for days with ret <= -10%."""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

FLOW = ROOT / "runs" / "bt_flows"
OUT_TXT = FLOW / "_dense_loss10_day_analysis.txt"
OUT_JSON = FLOW / "_dense_loss10_day_analysis.json"


def _f(r: dict, *names: str, idx: int | None = None, default=0.0):
    for n in names:
        if n in r and r[n] not in (None, ""):
            try:
                return float(r[n])
            except Exception:
                pass
    if idx is not None:
        keys = list(r.keys())
        if 0 <= idx < len(keys):
            try:
                return float(r[keys[idx]])
            except Exception:
                pass
    return float(default)


def _s(r: dict, *names: str, idx: int = 0) -> str:
    for n in names:
        if n in r and r[n]:
            return str(r[n])
    keys = list(r.keys())
    return str(r.get(keys[idx], "")) if keys else ""


def main() -> int:
    files = sorted(FLOW.glob("F_sl10_dense_antisL_precise1m_eq500_last1y_*_daily.csv"))
    by_day: dict[str, list[dict]] = defaultdict(list)
    per_label: dict[str, list[dict]] = {}

    for fp in files:
        lab = fp.name.replace("F_sl10_dense_antisL_precise1m_eq500_last1y_", "").replace(
            "_daily.csv", ""
        )
        rows = list(csv.DictReader(fp.open(encoding="utf-8-sig")))
        bads = []
        for r in rows:
            day = _s(r, "日期", idx=0)
            pct = _f(r, "当日收益率%", idx=4)
            if pct > -10.0:
                continue
            rec = {
                "label": lab,
                "day": day,
                "pct": round(pct, 3),
                "pnl": round(_f(r, "当日盈亏", idx=3), 2),
                "mtm": round(_f(r, "市值权益", idx=2), 2),
                "ent": int(_f(r, "当日开仓", idx=8)),
                "tp": int(_f(r, "当日止盈", idx=9)),
                "sl": int(_f(r, "当日止损", idx=10)),
                "mh": int(_f(r, "当日超时平", idx=11)),
                "open_end": int(_f(r, "日终持仓", idx=12)),
                "closed": int(_f(r, "当日平仓", idx=13)),
            }
            by_day[day].append(rec)
            bads.append(rec)
        per_label[lab] = bads

    # attach prior-day open_end from same file when possible
    prior_open: dict[tuple[str, str], int] = {}
    for fp in files:
        lab = fp.name.replace("F_sl10_dense_antisL_precise1m_eq500_last1y_", "").replace(
            "_daily.csv", ""
        )
        rows = list(csv.DictReader(fp.open(encoding="utf-8-sig")))
        prev_open = 0
        for r in rows:
            day = _s(r, "日期", idx=0)
            prior_open[(lab, day)] = prev_open
            prev_open = int(_f(r, "日终持仓", idx=12))

    for day, xs in by_day.items():
        for x in xs:
            x["prior_open"] = prior_open.get((x["label"], day), None)

    # BTC/ETH day rets for context
    btc_eth: dict[str, dict] = {}
    try:
        import os

        os.environ.setdefault("BT_SKIP_UNIVERSE_SYNC", "1")
        import retest_F_live_now as bt
        import retest_live_6slot_anytime as a6

        panel = bt.load_panel_wide()
        maps = bt._maps(panel)
        btc_c = a6.build_bj_daily_closes(maps.get("BTC-USDT-SWAP") or {})
        eth_c = a6.build_bj_daily_closes(maps.get("ETH-USDT-SWAP") or {})
        btc_m = {d: c for d, c in btc_c}
        eth_m = {d: c for d, c in eth_c}
        days_sorted = sorted(set(btc_m) | set(eth_m))
        for i, d in enumerate(days_sorted):
            if i == 0:
                continue
            pd = days_sorted[i - 1]
            br = (btc_m[d] / btc_m[pd] - 1.0) if pd in btc_m and d in btc_m and btc_m[pd] > 0 else None
            er = (eth_m[d] / eth_m[pd] - 1.0) if pd in eth_m and d in eth_m and eth_m[pd] > 0 else None
            btc_eth[d] = {
                "btc_day_ret": None if br is None else round(100.0 * br, 3),
                "eth_day_ret": None if er is None else round(100.0 * er, 3),
                "both_up": bool(br is not None and er is not None and br > 0 and er > 0),
            }
    except Exception as e:
        btc_eth = {"_error": str(e)}

    day_stats = []
    for day, xs in by_day.items():
        avg = sum(x["pct"] for x in xs) / len(xs)
        me = btc_eth.get(day, {}) if isinstance(btc_eth, dict) else {}
        # classify
        tags = []
        avg_sl = sum(x["sl"] for x in xs) / len(xs)
        avg_mh = sum(x["mh"] for x in xs) / len(xs)
        avg_prior = sum((x.get("prior_open") or 0) for x in xs) / len(xs)
        avg_ent = sum(x["ent"] for x in xs) / len(xs)
        if me.get("both_up"):
            tags.append("majors_up")
        if avg_prior >= 2:
            tags.append("overnight_carry")
        if avg_sl >= 2:
            tags.append("multi_SL")
        if avg_mh >= 2:
            tags.append("multi_maxhold")
        if avg_ent >= 8 and avg_sl >= 1:
            tags.append("dense_reopen_into_pain")
        if sum(1 for x in xs if x["tp"] >= 2 and x["sl"] >= 2) >= max(1, len(xs) // 2):
            tags.append("whipsaw")
        day_stats.append(
            {
                "day": day,
                "hits": len(xs),
                "n_files": len(files),
                "avg_pct": round(avg, 3),
                "avg_sl": round(avg_sl, 2),
                "avg_mh": round(avg_mh, 2),
                "avg_prior_open": round(avg_prior, 2),
                "avg_ent": round(avg_ent, 2),
                "btc_eth": me,
                "tags": tags,
                "rows": xs,
            }
        )
    day_stats.sort(key=lambda t: (t["hits"], -t["avg_pct"]), reverse=True)

    # generality buckets
    tag_count = defaultdict(int)
    for d in day_stats:
        for t in d["tags"]:
            tag_count[t] += 1

    lines = [
        "=== dense precise1m days with ret<=-10% ===",
        f"daily_files={len(files)}  bad_day_keys={len(day_stats)}",
        "",
        "tag frequency (among bad days):",
    ]
    for t, c in sorted(tag_count.items(), key=lambda kv: -kv[1]):
        lines.append(f"  {t}: {c}/{len(day_stats)}")
    lines.append("")
    lines.append("## worst shared days")
    for d in day_stats[:20]:
        me = d.get("btc_eth") or {}
        lines.append(
            f"{d['day']} hits={d['hits']}/{d['n_files']} avg={d['avg_pct']:.2f}% "
            f"prior_open={d['avg_prior_open']} sl={d['avg_sl']} mh={d['avg_mh']} ent={d['avg_ent']} "
            f"btc={me.get('btc_day_ret')}% eth={me.get('eth_day_ret')}% tags={d['tags']}"
        )
        for x in sorted(d["rows"], key=lambda z: z["pct"])[:4]:
            lines.append(
                f"    {x['label']}: {x['pct']}% ent={x['ent']} tp={x['tp']} sl={x['sl']} "
                f"mh={x['mh']} prior_open={x.get('prior_open')} open_end={x['open_end']}"
            )

    lines.append("")
    lines.append("## optimization hints")
    lines.append(
        "- overnight_carry + majors_up: day_open majflat should cut; if still bad, thr too high or flat after damage"
    )
    lines.append(
        "- multi_SL + dense_reopen: after N SL same BJ day, pause refill (anti-reopen)"
    )
    lines.append("- multi_maxhold: shorten hold or eod/overnight flat shorts")
    lines.append("- whipsaw: worsen/bounce filters; don't reopen same name after TP same day")

    # day_open progress check on 9/18 if present
    d918 = by_day.get("2025-09-18") or []
    if d918:
        lines.append("")
        lines.append("## 2025-09-18 check (day_open vs others)")
        for x in sorted(d918, key=lambda z: z["pct"]):
            lines.append(
                f"  {x['label']}: {x['pct']}% sl={x['sl']} mh={x['mh']} prior_open={x.get('prior_open')} ent={x['ent']}"
            )

    text = "\n".join(lines) + "\n"
    OUT_TXT.write_text(text, encoding="utf-8")
    OUT_JSON.write_text(
        json.dumps(
            {"day_stats": day_stats, "tag_count": dict(tag_count), "n_files": len(files)},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(text)
    print(f"wrote {OUT_TXT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
