#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美区(America/New_York) 00:00 跌幅榜重置 → +1h(01:00) 开仓。

自动处理夏令时：
  - EST: 美东0点 = BJ 13:00 → 开仓 BJ 14:00
  - EDT: 美东0点 = BJ 12:00 → 开仓 BJ 13:00
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import diagnose_blow_sl as d  # noqa: E402
from backtest_board_bj_hour import quote_vol  # noqa: E402

BJ = timezone(timedelta(hours=8))
US = ZoneInfo("America/New_York")
EQ0 = 500.0
FRAC = 0.95
FEE = 0.0005
TOP_N = 3
GATES = {
    "min_disp": 0.08,
    "min_vol": 20e6,
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
}
OUT = ROOT / "runs" / "bt_flows" / "loser_us_ny_midnight_plus1h.json"
TXT = ROOT / "runs" / "bt_flows" / "loser_us_ny_midnight_plus1h.txt"


def _maps(panel):
    return {inst: {int(r[0]): r for r in rows} for inst, rows in panel.items()}


def _us_hour_ts(y: int, mo: int, day: int, hour: int) -> int:
    dt = datetime(y, mo, day, hour, 0, tzinfo=US)
    return int(dt.timestamp() * 1000)


def build_snaps(panel, *, min_day_vol: float):
    """US midnight→midnight rank; enter US 01:00; hold to next US 01:00."""
    maps = _maps(panel)
    # collect all US midnights that exist in data
    midnights = set()
    entries = set()
    for m in maps.values():
        for ts in m:
            dt = datetime.fromtimestamp(ts / 1000.0, tz=US)
            if dt.minute != 0 or dt.second != 0:
                continue
            # align to exact hour open
            if dt.hour == 0:
                midnights.add(ts)
            if dt.hour == 1:
                entries.add(ts)

    mid_list = sorted(midnights)
    mid_set = set(mid_list)
    entry_list = sorted(entries)
    day_ms = 24 * 3600 * 1000
    out = []

    for i, ts in enumerate(entry_list):
        # ranking window: previous US midnight → today's US midnight
        # entry is US 01:00 on day D → end_reset = day D 00:00, start = day D-1 00:00
        dt_us = datetime.fromtimestamp(ts / 1000.0, tz=US)
        end_reset = _us_hour_ts(dt_us.year, dt_us.month, dt_us.day, 0)
        # if somehow entry before midnight same calendar (shouldn't), skip
        if end_reset >= ts:
            continue
        prev_day = datetime.fromtimestamp(end_reset / 1000.0, tz=US) - timedelta(days=1)
        start_reset = _us_hour_ts(prev_day.year, prev_day.month, prev_day.day, 0)
        if end_reset not in mid_set or start_reset not in mid_set:
            continue

        rets: dict[str, float] = {}
        px: dict[str, float] = {}
        vols: dict[str, float] = {}
        for inst, m in maps.items():
            if end_reset not in m or start_reset not in m or ts not in m:
                continue
            o_start = float(m[start_reset][1])
            o_end = float(m[end_reset][1])
            if o_start <= 0 or o_end <= 0:
                continue
            vol = 0.0
            t = start_reset
            while t < end_reset:
                row = m.get(t)
                if row:
                    vol += quote_vol(row)
                t += 3600_000
            if vol < min_day_vol:
                continue
            rets[inst] = o_end / o_start - 1.0
            px[inst] = float(m[ts][1])
            vols[inst] = vol
        if len(rets) < 8:
            continue

        nxt = entry_list[i + 1] if i + 1 < len(entry_list) else None
        # prefer exact +24h if present
        if nxt is None or abs((nxt - ts) - day_ms) > 3600_000:
            # DST spring/fall: next entry may be 23h or 25h away — still OK
            pass

        hi: dict[str, float] = {}
        lo: dict[str, float] = {}
        exit_px: dict[str, float] = {}
        for inst in rets:
            m = maps[inst]
            h = float(m[ts][2])
            l = float(m[ts][3])
            end = nxt if nxt is not None else ts + day_ms
            t = ts + 3600_000
            while t < end:
                row = m.get(t)
                if row:
                    h = max(h, float(row[2]))
                    l = min(l, float(row[3]))
                t += 3600_000
            hi[inst] = h
            lo[inst] = l
            if nxt is not None and nxt in m:
                exit_px[inst] = float(m[nxt][1])
            else:
                last_c = float(m[ts][4])
                t = ts
                while t < end:
                    if t in m:
                        last_c = float(m[t][4])
                    t += 3600_000
                exit_px[inst] = last_c

        dt_bj = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
        start_dt = datetime.fromtimestamp(start_reset / 1000.0, tz=US)
        end_dt = datetime.fromtimestamp(end_reset / 1000.0, tz=US)
        out.append(
            {
                "ts": ts,
                "day": dt_us.strftime("%Y-%m-%d"),  # US calendar day of entry
                "day_bj": dt_bj.strftime("%Y-%m-%d"),
                "entry_bj": dt_bj.strftime("%H:%M"),
                "rets": rets,
                "px": px,
                "hi": hi,
                "lo": lo,
                "exit_px": exit_px,
                "vols": vols,
                "us_start": start_dt.strftime("%Y-%m-%d %H:%M %Z"),
                "us_end": end_dt.strftime("%Y-%m-%d %H:%M %Z"),
            }
        )
    return out


def legs_losers(snaps, *, side: str, top_n: int) -> list[dict]:
    rows = []
    for s in snaps:
        items = sorted(s["rets"].items(), key=lambda x: x[1])
        if len(items) < 8:
            continue
        vals = list(s["rets"].values())
        disp = max(vals) - min(vals)
        if disp < GATES["min_disp"]:
            continue
        kept = 0
        for inst, rr in items:
            if kept >= top_n:
                break
            ar = abs(rr)
            vol = s["vols"].get(inst, 0.0)
            if ar < GATES["min_abs_ret"] or ar >= GATES["max_abs_ret"]:
                continue
            if vol < GATES["min_vol"]:
                continue
            if inst not in s["px"] or inst not in s["exit_px"]:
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
            kept += 1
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
    n_trade = n_sl = wins = 0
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
        wins += int(pnl > 0)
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
        "win": round(100 * wins / n_trade, 1) if n_trade else 0,
        "blew": blew,
        "n_legs": n_legs,
    }


def eval_legs(legs, *, lever: float, sl: float | None):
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
    snaps = build_snaps(panel, min_day_vol=d.MIN_DAY)
    print(f"snaps={len(snaps)}", flush=True)
    if not snaps:
        print("no snaps", flush=True)
        return 1
    print(f"range US {snaps[0]['day']} → {snaps[-1]['day']}", flush=True)
    print(
        f"example rank {snaps[-1]['us_start']} → {snaps[-1]['us_end']} "
        f"entry US01:00 / BJ {snaps[-1]['entry_bj']}",
        flush=True,
    )
    # show DST mix of entry BJ hours
    bj_hours = defaultdict(int)
    for s in snaps:
        bj_hours[s["entry_bj"]] += 1
    print(f"entry BJ hour mix: {dict(sorted(bj_hours.items()))}", flush=True)

    lines = [
        "美区(America/New_York) 00:00 跌幅榜重置 → +1小时(美东01:00) 开仓",
        "排名=上一完整美区日 open→open；持有≈24h 至次日美东01:00",
        "夏令时自动换算：EDT 开仓≈BJ13:00 / EST 开仓≈BJ14:00",
        f"门控 TopN→disp≥8% vol≥20M abs 3%~30% | 本金 {EQ0}U | equity×0.95",
        f"样本: {snaps[0]['day']} → {snaps[-1]['day']}  n={len(snaps)}",
        f"开仓 BJ 时刻分布: {dict(sorted(bj_hours.items()))}",
        f"例: {snaps[-1]['us_start']} → {snaps[-1]['us_end']}，开仓 BJ {snaps[-1]['entry_bj']}",
        "",
        f"{'strategy':8s} {'Tn':>2} {'Lv':>3} {'SL':>4} "
        f"{'1m':>9} {'3m':>9} {'6m':>9} {'12m':>9} {'dd%':>6} {'win':>5} {'sl%':>5} g blew",
    ]

    configs = []
    print(lines[-1], flush=True)
    for sname, side in (("crush", "sell"), ("bounce", "buy")):
        for top_n in (1, 2, 3):
            legs0 = legs_losers(snaps, side=side, top_n=top_n)
            print(f"  {sname} Top{top_n}: legs={len(legs0)} days={len({x['day'] for x in legs0})}", flush=True)
            for lever in (1.0, 2.0, 5.0):
                for sl in (0.05, 0.10, None):
                    block = eval_legs(legs0, lever=lever, sl=sl)
                    if not block:
                        continue
                    cfg = {
                        "strategy": sname,
                        "top_n": top_n,
                        "lever": lever,
                        "sl": sl,
                        "green": block["green"],
                        **{w: block[w] for w in ("1m", "3m", "6m", "12m")},
                    }
                    configs.append(cfg)
                    sl_s = "—" if sl is None else f"{sl*100:.0f}%"
                    b1, b3, b6, b12 = block["1m"], block["3m"], block["6m"], block["12m"]
                    row = (
                        f"{sname:8s} {top_n:2d} {lever:3.0f}x {sl_s:>4} "
                        f"{b1['end']:9.1f} {b3['end']:9.1f} {b6['end']:9.1f} {b12['end']:9.1f} "
                        f"{b12['dd']:6.1f} {b12['win']:5.1f} {b12['sl_rate']:5.1f} "
                        f"{block['green']} {b12['blew']}"
                    )
                    lines.append(row)
                    if top_n == 3 and lever in (1.0, 5.0) and sl in (None, 0.10):
                        print(row, flush=True)

    def sk(c):
        b12 = c["12m"]
        alive = 1 if (b12["end"] >= EQ0 * 0.9 and not b12["blew"]) else 0
        profit = 1 if b12["end"] > EQ0 else 0
        return (c["green"], alive, profit, -b12["dd"], b12["end"], c["3m"]["end"])

    configs.sort(key=sk, reverse=True)

    lines.append("")
    lines.append("=== 现网同参 crush Top3 / 5x / SL10% ===")
    hit = next(
        (c for c in configs if c["strategy"] == "crush" and c["top_n"] == 3 and c["lever"] == 5 and c["sl"] == 0.1),
        None,
    )
    if hit:
        lines.append(
            f"  1m={hit['1m']['end']:.1f} 3m={hit['3m']['end']:.1f} 6m={hit['6m']['end']:.1f} "
            f"12m={hit['12m']['end']:.1f} pnl={hit['12m']['pnl']:+.1f} dd={hit['12m']['dd']}% "
            f"win={hit['12m']['win']}% g={hit['green']}/4 blew={hit['12m']['blew']}"
        )
        print(
            f"LIVE-PARITY: 1m={hit['1m']['end']:.1f} 3m={hit['3m']['end']:.1f} "
            f"6m={hit['6m']['end']:.1f} 12m={hit['12m']['end']:.1f} g={hit['green']}/4",
            flush=True,
        )

    lines.append("")
    lines.append("=== crush Top3 / 1x / 无SL ===")
    hit1 = next(
        (c for c in configs if c["strategy"] == "crush" and c["top_n"] == 3 and c["lever"] == 1 and c["sl"] is None),
        None,
    )
    if hit1:
        lines.append(
            f"  1m={hit1['1m']['end']:.1f} 3m={hit1['3m']['end']:.1f} 6m={hit1['6m']['end']:.1f} "
            f"12m={hit1['12m']['end']:.1f} pnl={hit1['12m']['pnl']:+.1f} dd={hit1['12m']['dd']}% "
            f"win={hit1['12m']['win']}% g={hit1['green']}/4"
        )
        print(
            f"1x noSL: 1m={hit1['1m']['end']:.1f} 3m={hit1['3m']['end']:.1f} "
            f"6m={hit1['6m']['end']:.1f} 12m={hit1['12m']['end']:.1f} "
            f"g={hit1['green']}/4 dd={hit1['12m']['dd']}%",
            flush=True,
        )

    stable = [c for c in configs if c["green"] >= 4 and c["12m"]["end"] > EQ0 and not c["12m"]["blew"]]
    lines.append("")
    lines.append(f"=== 4/4 全绿: {len(stable)} ===")
    for c in stable[:15]:
        sl_s = "none" if c["sl"] is None else f"{c['sl']*100:.0f}%"
        lines.append(
            f"  {c['strategy']} Top{c['top_n']} {c['lever']:.0f}x SL{sl_s} "
            f"12m={c['12m']['end']:.1f} dd={c['12m']['dd']}% "
            f"1m={c['1m']['end']:.1f} 3m={c['3m']['end']:.1f} 6m={c['6m']['end']:.1f}"
        )

    lines.append("")
    lines.append("=== 相对最好 Top8 ===")
    for c in configs[:8]:
        sl_s = "none" if c["sl"] is None else f"{c['sl']*100:.0f}%"
        lines.append(
            f"  {c['strategy']} Top{c['top_n']} {c['lever']:.0f}x SL{sl_s} g={c['green']}/4 "
            f"12m={c['12m']['end']:.1f} dd={c['12m']['dd']}% "
            f"1m={c['1m']['end']:.1f} 3m={c['3m']['end']:.1f} 6m={c['6m']['end']:.1f}"
        )

    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    OUT.write_text(
        json.dumps(
            {
                "method": {
                    "reset": "America/New_York 00:00",
                    "entry": "America/New_York 01:00 (+1h)",
                    "rank": "prior US day open→open",
                    "hold": "~24h to next US 01:00",
                    "gates": GATES,
                    "equity0": EQ0,
                    "entry_bj_mix": dict(sorted(bj_hours.items())),
                },
                "stable_count": len(stable),
                "live_parity": hit,
                "crush_1x_nosl": hit1,
                "top8": configs[:8],
                "all": configs,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n" + "\n".join(lines[-25:]), flush=True)
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
