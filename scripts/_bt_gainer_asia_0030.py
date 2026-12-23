#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""涨幅榜：亚盘日切（BJ 08:00=UTC 00:00）排名，每日 BJ 00:30 开仓。

口径:
  - 排名窗口 = 上一完整亚盘日：BJ 08:00 → 次日 BJ 08:00（open→open）
  - 开仓 ≈ BJ 00:00 开盘（1H 无法精确 00:30，用 H00 open 代理）
  - 持有至次日同窗（~24h），路径用 1H hi/lo
  - fade_short_gain / mom_long_gain，门控对齐现网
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
ASIA_H = 8  # BJ 08:00 = UTC day cut / 亚盘重置
ENTRY_H = 0  # proxy for 00:30
GATES = {
    "min_disp": 0.08,
    "min_vol": 20e6,
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
}
OUT = ROOT / "runs" / "bt_flows" / "gainer_asia_0030.json"
TXT = ROOT / "runs" / "bt_flows" / "gainer_asia_0030.txt"


def _maps(panel):
    out = {}
    for inst, rows in panel.items():
        m = {int(r[0]): r for r in rows}
        out[inst] = m
    return out


def _ts_bj(y, mo, d, h) -> int:
    return int(datetime(y, mo, d, h, 0, tzinfo=BJ).timestamp() * 1000)


def build_asia_entry_snaps(panel, *, min_day_vol: float):
    """One snap per BJ calendar day at ENTRY_H, ranked by prior completed Asia day."""
    maps = _maps(panel)
    # candidate entry stamps: BJ hour==ENTRY_H
    entry_ts = set()
    asia_ts = set()
    for m in maps.values():
        for ts in m:
            dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
            if dt.minute != 0:
                continue
            if dt.hour == ENTRY_H:
                entry_ts.add(ts)
            if dt.hour == ASIA_H:
                asia_ts.add(ts)
    entries = sorted(entry_ts)
    asias = sorted(asia_ts)
    asia_set = set(asias)

    snaps = []
    day_ms = 24 * 3600 * 1000
    for i, ts in enumerate(entries):
        dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
        # last completed Asia day ends at previous calendar day's ASIA_H
        # e.g. entry Aug10 00:00 → Asia day ended Aug9 08:00; start Aug8 08:00
        end_asia_dt = datetime(dt.year, dt.month, dt.day, ASIA_H, tzinfo=BJ) - timedelta(days=1)
        start_asia_dt = end_asia_dt - timedelta(days=1)
        end_a = int(end_asia_dt.timestamp() * 1000)
        start_a = int(start_asia_dt.timestamp() * 1000)
        if end_a not in asia_set or start_a not in asia_set:
            continue

        rets: dict[str, float] = {}
        px: dict[str, float] = {}
        vols: dict[str, float] = {}
        for inst, m in maps.items():
            if end_a not in m or start_a not in m or ts not in m:
                continue
            o_start = float(m[start_a][1])
            o_end = float(m[end_a][1])
            if o_start <= 0 or o_end <= 0:
                continue
            # Asia-day quote vol
            vol = 0.0
            t = start_a
            while t < end_a:
                row = m.get(t)
                if row:
                    vol += quote_vol(row)
                t += 3600_000
            if vol < min_day_vol:
                continue
            rets[inst] = o_end / o_start - 1.0
            px[inst] = float(m[ts][1])  # entry open (~00:30 proxy)
            vols[inst] = vol
        if len(rets) < 8:
            continue

        # path to next entry
        nxt = entries[i + 1] if i + 1 < len(entries) else None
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

        snaps.append(
            {
                "ts": ts,
                "day": dt.strftime("%Y-%m-%d"),
                "rets": rets,
                "px": px,
                "hi": hi,
                "lo": lo,
                "exit_px": exit_px,
                "vols": vols,
                "asia_start": start_asia_dt.strftime("%Y-%m-%d %H:%M"),
                "asia_end": end_asia_dt.strftime("%Y-%m-%d %H:%M"),
            }
        )
    return snaps


def legs_gainers(snaps, *, side: str, top_n: int) -> list[dict]:
    rows = []
    for s in snaps:
        items = sorted(s["rets"].items(), key=lambda x: x[1], reverse=True)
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
                    "asia_start": s["asia_start"],
                    "asia_end": s["asia_end"],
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
    daily = []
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
        daily.append({"day": grp[0]["day"], "pnl": round(pnl, 2), "eq": round(eq, 2), "n": len(grp)})
        if eq <= 0:
            blew = True
            eq = 0.0
            break
    n_legs = len(legs)
    return {
        "end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "ret": round((eq - EQ0) / EQ0 * 100, 1),
        "dd": round(max_dd, 1),
        "min": round(min_eq, 2),
        "trade": n_trade,
        "sl": n_sl,
        "sl_rate": round(100 * n_sl / n_legs, 1) if n_legs else 0,
        "win": round(100 * wins / n_trade, 1) if n_trade else 0,
        "blew": blew,
        "n_legs": n_legs,
        "daily": daily,
    }


def main() -> int:
    print("loading panel…", flush=True)
    panel = d.load_panel()
    print(f"  universe={len(panel)}", flush=True)
    snaps = build_asia_entry_snaps(panel, min_day_vol=d.MIN_DAY)
    print(f"  asia-ranked entry snaps={len(snaps)}", flush=True)
    if snaps:
        print(f"  range {snaps[0]['day']} → {snaps[-1]['day']}", flush=True)
        print(
            f"  example rank window: {snaps[-1]['asia_start']} → {snaps[-1]['asia_end']} "
            f"entry={snaps[-1]['day']} 00:00(~00:30)",
            flush=True,
        )

    configs = []
    for sname, side in (("fade_short_gain", "sell"), ("mom_long_gain", "buy")):
        for top_n in (1, 2, 3):
            legs0 = legs_gainers(snaps, side=side, top_n=top_n)
            print(f"  {sname} Top{top_n}: legs={len(legs0)} days={len({x['day'] for x in legs0})}", flush=True)
            for lever in (1.0, 2.0, 5.0):
                for sl in (0.05, 0.10, None):
                    days = {x["day"] for x in legs0}
                    if not days:
                        continue
                    wins = windows(days)
                    block = {}
                    for wname, keepd in wins.items():
                        wlegs = [x for x in legs0 if x["day"] in keepd]
                        sim = simulate(wlegs, lever=lever, sl=sl)
                        if wname != "12m":
                            sim = {k: v for k, v in sim.items() if k != "daily"}
                        block[wname] = sim
                    green = sum(
                        1
                        for w in ("1m", "3m", "6m", "12m")
                        if block[w]["end"] > EQ0 and not block[w]["blew"]
                    )
                    configs.append(
                        {
                            "strategy": sname,
                            "top_n": top_n,
                            "lever": lever,
                            "sl": sl,
                            "green": green,
                            **block,
                        }
                    )

    def sort_key(c):
        b12 = c["12m"]
        alive = 1 if (b12["end"] >= EQ0 * 0.9 and not b12["blew"]) else 0
        profit = 1 if b12["end"] > EQ0 else 0
        return (c["green"], alive, profit, -b12["dd"], b12["end"], c["3m"]["end"])

    configs.sort(key=sort_key, reverse=True)

    lines = [
        "涨幅榜 · 亚盘日切重置（BJ 08:00 / UTC 00:00）· 开仓 BJ 00:30（1H 用 00:00 open 代理）",
        "排名 = 上一完整亚盘日 open→open；持有≈24h 至次日同窗",
        f"门控: TopN→disp≥8% vol≥20M abs 3%~30% | 本金 {EQ0}U | 仓位 equity×0.95",
        "fade_short_gain=空涨幅榜 | mom_long_gain=多涨幅榜",
        "",
        f"{'strategy':18s} {'Tn':>2} {'Lv':>3} {'SL':>4} "
        f"{'1m':>9} {'3m':>9} {'6m':>9} {'12m':>9} {'dd%':>6} {'sl%':>5} {'win':>5} g blew",
    ]
    print("\n" + lines[0], flush=True)
    print(lines[-1], flush=True)
    for c in configs:
        sl_s = "—" if c["sl"] is None else f"{c['sl']*100:.0f}%"
        b1, b3, b6, b12 = c["1m"], c["3m"], c["6m"], c["12m"]
        row = (
            f"{c['strategy']:18s} {c['top_n']:2d} {c['lever']:3.0f}x {sl_s:>4} "
            f"{b1['end']:9.1f} {b3['end']:9.1f} {b6['end']:9.1f} {b12['end']:9.1f} "
            f"{b12['dd']:6.1f} {b12['sl_rate']:5.1f} {b12['win']:5.1f} {c['green']} {b12['blew']}"
        )
        lines.append(row)
        print(row, flush=True)

    lines.append("")
    lines.append("=== 现网同参（Top3 / 5x / SL10%）===")
    for sname in ("fade_short_gain", "mom_long_gain"):
        hit = next(
            (
                c
                for c in configs
                if c["strategy"] == sname and c["top_n"] == 3 and c["lever"] == 5.0 and c["sl"] == 0.10
            ),
            None,
        )
        if not hit:
            lines.append(f"  {sname}: no data")
            continue
        b = hit["12m"]
        lines.append(
            f"  {sname}: 1m={hit['1m']['end']:.1f} 3m={hit['3m']['end']:.1f} "
            f"6m={hit['6m']['end']:.1f} 12m={b['end']:.1f} (pnl={b['pnl']:+.1f}) "
            f"dd={b['dd']}% win={b['win']}% sl={b['sl_rate']}% trades={b['trade']} blew={b['blew']}"
        )

    lines.append("")
    lines.append("=== 相对最好 Top8 ===")
    for c in configs[:8]:
        sl_s = "none" if c["sl"] is None else f"{c['sl']*100:.0f}%"
        b = c["12m"]
        lines.append(
            f"  {c['strategy']} Top{c['top_n']} {c['lever']:.0f}x SL{sl_s} | "
            f"g={c['green']}/4 12m={b['end']:.1f} pnl={b['pnl']:+.1f} dd={b['dd']}% "
            f"1m={c['1m']['end']:.1f} 3m={c['3m']['end']:.1f} 6m={c['6m']['end']:.1f}"
        )

    stable = [c for c in configs if c["green"] >= 4 and c["12m"]["end"] > EQ0 and not c["12m"]["blew"]]
    lines.append("")
    lines.append(f"=== 4/4 全绿: {len(stable)} ===")
    if not stable:
        lines.append("  （无）")
    else:
        for c in stable[:12]:
            sl_s = "none" if c["sl"] is None else f"{c['sl']*100:.0f}%"
            lines.append(
                f"  {c['strategy']} Top{c['top_n']} {c['lever']:.0f}x SL{sl_s} "
                f"12m={c['12m']['end']:.1f} dd={c['12m']['dd']}%"
            )

    # recent path for live-parity both
    lines.append("")
    lines.append("=== 近交易日路径（Top3/5x/SL10%，从 12m 复利路径尾部）===")
    for sname in ("fade_short_gain", "mom_long_gain"):
        hit = next(
            (
                c
                for c in configs
                if c["strategy"] == sname and c["top_n"] == 3 and c["lever"] == 5.0 and c["sl"] == 0.10
            ),
            None,
        )
        if not hit:
            continue
        daily = hit["12m"].get("daily") or []
        tail = daily[-15:]
        lines.append(f"-- {sname} last {len(tail)} sessions (of {len(daily)}) --")
        for r in tail:
            lines.append(f"  {r['day']} n={r['n']} pnl={r['pnl']:+7.2f} eq={r['eq']:.1f}")

    text = "\n".join(lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    slim = []
    for c in configs:
        cc = {k: v for k, v in c.items() if k != "12m"}
        cc["12m"] = {k: v for k, v in c["12m"].items() if k != "daily"}
        slim.append(cc)
    OUT.write_text(
        json.dumps(
            {
                "method": {
                    "rank_reset": "Asia/UTC day @ BJ 08:00",
                    "rank_window": "prior completed Asia day open→open",
                    "entry": "BJ 00:30 proxied by H00 open",
                    "hold": "~24h to next entry",
                    "gates": GATES,
                    "equity0": EQ0,
                },
                "snaps": len(snaps),
                "range": [snaps[0]["day"], snaps[-1]["day"]] if snaps else [],
                "stable_count": len(stable),
                "live_parity": [
                    next(
                        x
                        for x in slim
                        if x["strategy"] == s and x["top_n"] == 3 and x["lever"] == 5 and x["sl"] == 0.1
                    )
                    for s in ("fade_short_gain", "mom_long_gain")
                ],
                "top8": slim[:8],
                "all": slim,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("\n" + "\n".join(lines[-(12 + len(stable)) :]), flush=True)
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
