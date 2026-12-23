#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""12小时涨跌幅榜：排名=过去12h收益，扫 BJ H00–H23 开仓对比。

持有至 +12h（与榜窗口对齐），非亚盘日切、非24h同整点榜。
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import diagnose_blow_sl as d  # noqa: E402
from backtest_board_bj_hour import quote_vol  # noqa: E402

BJ = timezone(timedelta(hours=8))
EQ0 = 500.0
FRAC = 0.95
FEE = 0.0005
TOP_N = 3
LOOKBACK_H = 12
HOLD_H = 12
GATES = {
    "min_disp": 0.08,
    "min_vol": 10e6,  # 12h 窗口，成交额门槛按半日下调
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
}
OUT = ROOT / "runs" / "bt_flows" / "board_12h_hour_compare.json"
TXT = ROOT / "runs" / "bt_flows" / "board_12h_hour_compare.txt"


def _maps(panel):
    return {inst: {int(r[0]): r for r in rows} for inst, rows in panel.items()}


def build_snaps_12h(panel, *, bj_hour: int, min_day_vol: float):
    """One snap per day at bj_hour: rank by trailing 12h return, path to +12h."""
    maps = _maps(panel)
    lb = LOOKBACK_H * 3600_000
    hold = HOLD_H * 3600_000
    entry_ts = set()
    for m in maps.values():
        for ts in m:
            dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
            if dt.hour == bj_hour and dt.minute == 0:
                entry_ts.add(ts)
    stamps = sorted(entry_ts)
    out = []
    for ts in stamps:
        prev = ts - lb
        end = ts + hold
        rets: dict[str, float] = {}
        px: dict[str, float] = {}
        vols: dict[str, float] = {}
        hi: dict[str, float] = {}
        lo: dict[str, float] = {}
        exit_px: dict[str, float] = {}
        for inst, m in maps.items():
            if ts not in m or prev not in m:
                continue
            o_now = float(m[ts][1])
            o_prev = float(m[prev][1])
            if o_now <= 0 or o_prev <= 0:
                continue
            vol = 0.0
            t = prev
            while t < ts:
                row = m.get(t)
                if row:
                    vol += quote_vol(row)
                t += 3600_000
            if vol < min_day_vol:
                continue
            rets[inst] = o_now / o_prev - 1.0
            px[inst] = o_now
            vols[inst] = vol
            # path over hold window
            h = float(m[ts][2])
            l = float(m[ts][3])
            t = ts + 3600_000
            while t < end:
                row = m.get(t)
                if row:
                    h = max(h, float(row[2]))
                    l = min(l, float(row[3]))
                t += 3600_000
            hi[inst] = h
            lo[inst] = l
            if end in m:
                exit_px[inst] = float(m[end][1])
            else:
                last_c = float(m[ts][4])
                t = ts
                while t < end:
                    if t in m:
                        last_c = float(m[t][4])
                    t += 3600_000
                exit_px[inst] = last_c
        if len(rets) < 8:
            continue
        dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
        out.append(
            {
                "ts": ts,
                "day": dt.strftime("%Y-%m-%d"),
                "rets": rets,
                "px": px,
                "hi": hi,
                "lo": lo,
                "exit_px": exit_px,
                "vols": vols,
            }
        )
    return out


def pass_leg(rr: float, vol: float, disp: float) -> bool:
    if disp < GATES["min_disp"]:
        return False
    ar = abs(rr)
    if ar < GATES["min_abs_ret"] or ar >= GATES["max_abs_ret"]:
        return False
    if vol < GATES["min_vol"]:
        return False
    return True


def legs_board(snaps, *, kind: str, side: str) -> list[dict]:
    """kind=lose → worst TopN; kind=gain → best TopN."""
    rows = []
    reverse = kind == "gain"
    for s in snaps:
        items = sorted(s["rets"].items(), key=lambda x: x[1], reverse=reverse)
        if len(items) < 8:
            continue
        vals = list(s["rets"].values())
        disp = max(vals) - min(vals)
        for inst, rr in items[:TOP_N]:
            if inst not in s["px"] or inst not in s["exit_px"]:
                continue
            vol = s["vols"].get(inst, 0.0)
            if not pass_leg(rr, vol, disp):
                continue
            rows.append(
                {
                    "ts": s["ts"],
                    "day": s["day"],
                    "inst": inst,
                    "side": side,
                    "o": s["px"][inst],
                    "h": s["hi"][inst],
                    "l": s["lo"][inst],
                    "c": s["exit_px"][inst],
                    "rank_ret": rr,
                    "vol": vol,
                    "dispersion": disp,
                }
            )
    return rows


def windows(days):
    days = sorted(days)
    return {
        "1m": set(days[-30:] if len(days) > 30 else days),
        "3m": set(days[-90:] if len(days) > 90 else days),
        "6m": set(days[-180:] if len(days) > 180 else days),
        "12m": set(days[-365:] if len(days) > 365 else days),
    }


def simulate(legs, *, lever: float, sl: float | None) -> dict:
    by_ts = defaultdict(list)
    for x in legs:
        by_ts[x["ts"]].append(x)
    eq = float(EQ0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    n_trade = n_sl = wins_n = 0
    blew = False
    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if eq < 50 or not grp:
            continue
        budget = eq * FRAC
        margin = budget / len(grp)
        pnl = 0.0
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], x["side"], sl)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * lever
            pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        dd = (peak - eq) / peak * 100 if peak else 0
        max_dd = max(max_dd, dd)
        wins_n += int(pnl > 0)
        n_trade += 1
        if eq <= 0:
            blew = True
            eq = 0.0
            break
    n_legs = len(legs)
    return {
        "end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "dd": round(max_dd, 1),
        "min": round(min_eq, 2),
        "trade": n_trade,
        "sl_rate": round(100 * n_sl / n_legs, 1) if n_legs else 0,
        "win": round(100 * wins_n / n_trade, 1) if n_trade else 0,
        "blew": blew,
        "n_legs": n_legs,
    }


def sim_block(legs, *, lever: float, sl: float | None):
    days = {x["day"] for x in legs}
    if not days:
        return None
    wins = windows(days)
    block = {w: simulate([x for x in legs if x["day"] in kd], lever=lever, sl=sl) for w, kd in wins.items()}
    green = sum(1 for w in ("1m", "3m", "6m", "12m") if block[w]["end"] > EQ0 and not block[w]["blew"])
    return {**block, "green": green}


def main() -> int:
    print("loading panel…", flush=True)
    panel = d.load_panel()
    print(f"  universe={len(panel)}", flush=True)

    snap_cache = {}
    for h in range(24):
        snap_cache[h] = build_snaps_12h(panel, bj_hour=h, min_day_vol=d.MIN_DAY)
        print(f"  H{h:02d} 12h-snaps={len(snap_cache[h])}", flush=True)

    setups = [
        ("1x_noSL", 1.0, None),
        ("5x_SL10", 5.0, 0.10),
    ]
    strategies = [
        ("crush", "lose", "sell"),  # 空12h跌幅榜
        ("fade", "gain", "sell"),  # 空12h涨幅榜
        ("bounce", "lose", "buy"),  # 抄底12h跌幅
        ("mom", "gain", "buy"),  # 追涨12h涨幅
    ]

    results = {}
    lines = [
        f"12小时涨跌幅榜：排名=过去{LOOKBACK_H}h open→open，开仓=整点 open，持有+{HOLD_H}h",
        "非亚盘日切、非24h同整点榜",
        f"门控 Top{TOP_N}→disp≥8% vol≥{GATES['min_vol']/1e6:.0f}M abs 3%~30% | 本金 {EQ0}U | equity×0.95",
        "crush=空跌幅 | fade=空涨幅 | bounce=抄底 | mom=追涨",
        "",
    ]

    for setup_name, lever, sl in setups:
        for sname, kind, side in strategies:
            key = f"{sname}|{setup_name}"
            print(f"\n=== {key} ===", flush=True)
            header = (
                f"{'H':>4} {'1m':>8} {'3m':>8} {'6m':>8} {'12m':>8} "
                f"{'dd%':>6} {'win':>5} {'sl%':>5} g blew"
            )
            print(header, flush=True)
            lines.append(f"=== {sname} @ {setup_name} (lever={lever}, sl={sl}) ===")
            lines.append(header)
            rows = []
            for h in range(24):
                legs = legs_board(snap_cache[h], kind=kind, side=side)
                block = sim_block(legs, lever=lever, sl=sl)
                if not block:
                    continue
                b1, b3, b6, b12 = block["1m"], block["3m"], block["6m"], block["12m"]
                row = {"hour": h, "1m": b1, "3m": b3, "6m": b6, "12m": b12, "green": block["green"]}
                rows.append(row)
                line = (
                    f"H{h:02d} {b1['end']:8.1f} {b3['end']:8.1f} {b6['end']:8.1f} {b12['end']:8.1f} "
                    f"{b12['dd']:6.1f} {b12['win']:5.1f} {b12['sl_rate']:5.1f} {block['green']} {b12['blew']}"
                )
                print(line, flush=True)
                lines.append(line)
            results[key] = rows

            ranked = sorted(
                rows,
                key=lambda r: (r["green"], r["12m"]["end"] > EQ0, -r["12m"]["dd"], r["12m"]["end"]),
                reverse=True,
            )
            lines.append("Top5:")
            for r in ranked[:5]:
                lines.append(
                    f"  H{r['hour']:02d} g={r['green']}/4 12m={r['12m']['end']:.1f} "
                    f"pnl={r['12m']['pnl']:+.1f} dd={r['12m']['dd']}% "
                    f"1m={r['1m']['end']:.1f} 3m={r['3m']['end']:.1f} 6m={r['6m']['end']:.1f}"
                )
            stable = [r for r in rows if r["green"] >= 4 and r["12m"]["end"] > EQ0 and not r["12m"]["blew"]]
            lines.append(
                "4/4 全绿小时: "
                + (", ".join(f"H{r['hour']:02d}" for r in stable) if stable else "无")
            )
            lines.append("")

    lines.append("=== 总览：各组合最佳整点 ===")
    for key, rows in results.items():
        if not rows:
            continue
        best = max(
            rows,
            key=lambda r: (r["green"], r["12m"]["end"] > EQ0, -r["12m"]["dd"], r["12m"]["end"]),
        )
        lines.append(
            f"{key:22s} best=H{best['hour']:02d} g={best['green']}/4 "
            f"12m={best['12m']['end']:.1f} dd={best['12m']['dd']}% "
            f"1m={best['1m']['end']:.1f} 3m={best['3m']['end']:.1f}"
        )

    # compact 12m tables for crush & fade (main)
    for sname, title in (("crush", "空12h跌幅榜"), ("fade", "空12h涨幅榜")):
        lines.append("")
        lines.append(f"=== {title} 12m 期末对照 ===")
        lines.append(f"{'H':>4} {'1x_noSL':>10} {'5x_SL10':>10} {'1x_g':>4} {'5x_g':>4}")
        m1 = {r["hour"]: r for r in results.get(f"{sname}|1x_noSL", [])}
        m5 = {r["hour"]: r for r in results.get(f"{sname}|5x_SL10", [])}
        for h in range(24):
            a, b = m1.get(h), m5.get(h)
            if not a and not b:
                continue
            lines.append(
                f"H{h:02d} "
                f"{(a['12m']['end'] if a else float('nan')):10.1f} "
                f"{(b['12m']['end'] if b else float('nan')):10.1f} "
                f"{(a['green'] if a else 0):4d} {(b['green'] if b else 0):4d}"
            )

    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    OUT.write_text(
        json.dumps(
            {
                "method": {
                    "rank": f"trailing {LOOKBACK_H}h open→open",
                    "hold_h": HOLD_H,
                    "asia_reset": False,
                    "gates": GATES,
                    "equity0": EQ0,
                },
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n" + "\n".join(lines[-55:]), flush=True)
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
