#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""美盘重置跌幅榜：重置后 1 小时开仓。

口径（对标亚盘 BJ08:00 / UTC00:00）：
  - 美盘重置 = BJ 20:00（UTC 12:00，与亚盘差 12h）
  - 排名 = 上一完整美盘日 open→open（BJ20 → 次日 BJ20）
  - 开仓 = 重置后 1 小时 = BJ 21:00
  - 持有至次日同窗（~24h）
  - crush=空跌幅榜 | bounce=抄底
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
US_RESET_H = 20  # BJ 20:00 美盘重置
ENTRY_H = 21  # 重置后 1 小时
GATES = {
    "min_disp": 0.08,
    "min_vol": 20e6,
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
}
OUT = ROOT / "runs" / "bt_flows" / "loser_us_reset_h21.json"
TXT = ROOT / "runs" / "bt_flows" / "loser_us_reset_h21.txt"


def _maps(panel):
    return {inst: {int(r[0]): r for r in rows} for inst, rows in panel.items()}


def build_us_entry_snaps(panel, *, reset_h: int, entry_h: int, min_day_vol: float):
    """Rank by prior completed US-reset day; enter at entry_h each BJ day."""
    maps = _maps(panel)
    entry_ts = set()
    reset_ts = set()
    for m in maps.values():
        for ts in m:
            dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
            if dt.minute != 0:
                continue
            if dt.hour == entry_h:
                entry_ts.add(ts)
            if dt.hour == reset_h:
                reset_ts.add(ts)
    entries = sorted(entry_ts)
    resets = set(reset_ts)
    day_ms = 24 * 3600 * 1000
    out = []

    for i, ts in enumerate(entries):
        dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
        # At entry on calendar day T (e.g. 21:00):
        # last completed US day ended at most recent reset_h that is strictly before entry.
        # If entry is 21:00 and reset is 20:00 same day → completed day ends today 20:00,
        # start = yesterday 20:00.
        end_reset_dt = datetime(dt.year, dt.month, dt.day, reset_h, tzinfo=BJ)
        if end_reset_dt.timestamp() * 1000 >= ts:
            # entry before today's reset → use yesterday's reset as end
            end_reset_dt = end_reset_dt - timedelta(days=1)
        start_reset_dt = end_reset_dt - timedelta(days=1)
        end_a = int(end_reset_dt.timestamp() * 1000)
        start_a = int(start_reset_dt.timestamp() * 1000)
        if end_a not in resets or start_a not in resets:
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
            px[inst] = float(m[ts][1])
            vols[inst] = vol
        if len(rets) < 8:
            continue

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
                "us_start": start_reset_dt.strftime("%Y-%m-%d %H:%M"),
                "us_end": end_reset_dt.strftime("%Y-%m-%d %H:%M"),
            }
        )
    return out


def legs_losers(snaps, *, side: str, top_n: int = TOP_N) -> list[dict]:
    rows = []
    for s in snaps:
        items = sorted(s["rets"].items(), key=lambda x: x[1])  # worst first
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
                    "us_start": s["us_start"],
                    "us_end": s["us_end"],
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


def eval_legs(legs, *, lever: float, sl: float | None):
    days = {x["day"] for x in legs}
    if not days:
        return None
    wins = windows(days)
    block = {}
    for wname, keepd in wins.items():
        sim = simulate([x for x in legs if x["day"] in keepd], lever=lever, sl=sl)
        if wname != "12m":
            sim = {k: v for k, v in sim.items() if k != "daily"}
        block[wname] = sim
    green = sum(1 for w in ("1m", "3m", "6m", "12m") if block[w]["end"] > EQ0 and not block[w]["blew"])
    return {**block, "green": green}


def run_variant(panel, *, reset_h: int, entry_h: int, label: str) -> tuple[list[str], list[dict]]:
    lines = [
        f"### {label}: 重置 BJ{reset_h:02d}:00 → 开仓 BJ{entry_h:02d}:00",
        "",
    ]
    print(f"\nbuilding snaps reset={reset_h} entry={entry_h}…", flush=True)
    snaps = build_us_entry_snaps(panel, reset_h=reset_h, entry_h=entry_h, min_day_vol=d.MIN_DAY)
    print(f"  snaps={len(snaps)}", flush=True)
    if snaps:
        print(f"  range {snaps[0]['day']} → {snaps[-1]['day']}", flush=True)
        print(
            f"  example: rank {snaps[-1]['us_start']}→{snaps[-1]['us_end']} entry={snaps[-1]['day']} {entry_h:02d}:00",
            flush=True,
        )
        lines.append(f"样本: {snaps[0]['day']} → {snaps[-1]['day']}  snaps={len(snaps)}")
        lines.append(
            f"例: 排名窗 {snaps[-1]['us_start']} → {snaps[-1]['us_end']}，开仓 {snaps[-1]['day']} {entry_h:02d}:00"
        )
        lines.append("")

    configs = []
    header = (
        f"{'strategy':8s} {'Tn':>2} {'Lv':>3} {'SL':>4} "
        f"{'1m':>9} {'3m':>9} {'6m':>9} {'12m':>9} {'dd%':>6} {'win':>5} {'sl%':>5} g blew"
    )
    lines.append(header)
    print(header, flush=True)

    for sname, side in (("crush", "sell"), ("bounce", "buy")):
        for top_n in (1, 2, 3):
            legs0 = legs_losers(snaps, side=side, top_n=top_n)
            for lever in (1.0, 2.0, 5.0):
                for sl in (0.05, 0.10, None):
                    block = eval_legs(legs0, lever=lever, sl=sl)
                    if not block:
                        continue
                    cfg = {
                        "label": label,
                        "reset_h": reset_h,
                        "entry_h": entry_h,
                        "strategy": sname,
                        "top_n": top_n,
                        "lever": lever,
                        "sl": sl,
                        "green": block["green"],
                        "1m": block["1m"],
                        "3m": block["3m"],
                        "6m": block["6m"],
                        "12m": {k: v for k, v in block["12m"].items() if k != "daily"},
                        "daily_tail": (block["12m"].get("daily") or [])[-10:],
                    }
                    configs.append(cfg)
                    sl_s = "—" if sl is None else f"{sl*100:.0f}%"
                    b1, b3, b6, b12 = block["1m"], block["3m"], block["6m"], block["12m"]
                    row = (
                        f"{sname:8s} {top_n:2d} {lever:3.0f}x {sl_s:>4} "
                        f"{b1['end']:9.1f} {b3['end']:9.1f} {b6['end']:9.1f} {b12['end']:9.1f} "
                        f"{b12['dd']:6.1f} {b12['win']:5.1f} {b12['sl_rate']:5.1f} {block['green']} {b12['blew']}"
                    )
                    # only print live-ish + 1x highlights to keep console short; full in file
                    if (top_n == 3 and lever in (1.0, 5.0) and sl in (0.10, None)) or (
                        block["green"] >= 4 and sname == "crush"
                    ):
                        print(row, flush=True)
                    lines.append(row)

    def sk(c):
        b12 = c["12m"]
        alive = 1 if (b12["end"] >= EQ0 * 0.9 and not b12["blew"]) else 0
        profit = 1 if b12["end"] > EQ0 else 0
        return (c["green"], alive, profit, -b12["dd"], b12["end"], c["3m"]["end"])

    configs.sort(key=sk, reverse=True)

    lines.append("")
    lines.append("现网同参 crush Top3/5x/SL10%:")
    hit = next(
        (
            c
            for c in configs
            if c["strategy"] == "crush" and c["top_n"] == 3 and c["lever"] == 5.0 and c["sl"] == 0.10
        ),
        None,
    )
    if hit:
        lines.append(
            f"  1m={hit['1m']['end']:.1f} 3m={hit['3m']['end']:.1f} 6m={hit['6m']['end']:.1f} "
            f"12m={hit['12m']['end']:.1f} pnl={hit['12m']['pnl']:+.1f} dd={hit['12m']['dd']}% "
            f"win={hit['12m']['win']}% g={hit['green']}/4 blew={hit['12m']['blew']}"
        )
        print(
            f"LIVE-PARITY crush 5xSL10: 1m={hit['1m']['end']:.1f} 3m={hit['3m']['end']:.1f} "
            f"6m={hit['6m']['end']:.1f} 12m={hit['12m']['end']:.1f} g={hit['green']}/4",
            flush=True,
        )

    lines.append("")
    lines.append("crush Top3/1x/无SL:")
    hit1 = next(
        (
            c
            for c in configs
            if c["strategy"] == "crush" and c["top_n"] == 3 and c["lever"] == 1.0 and c["sl"] is None
        ),
        None,
    )
    if hit1:
        lines.append(
            f"  1m={hit1['1m']['end']:.1f} 3m={hit1['3m']['end']:.1f} 6m={hit1['6m']['end']:.1f} "
            f"12m={hit1['12m']['end']:.1f} pnl={hit1['12m']['pnl']:+.1f} dd={hit1['12m']['dd']}% "
            f"win={hit1['12m']['win']}% g={hit1['green']}/4"
        )
        print(
            f"crush 1x noSL: 1m={hit1['1m']['end']:.1f} 3m={hit1['3m']['end']:.1f} "
            f"6m={hit1['6m']['end']:.1f} 12m={hit1['12m']['end']:.1f} g={hit1['green']}/4 dd={hit1['12m']['dd']}%",
            flush=True,
        )

    stable = [c for c in configs if c["green"] >= 4 and c["12m"]["end"] > EQ0 and not c["12m"]["blew"]]
    lines.append("")
    lines.append(f"4/4 全绿: {len(stable)}")
    for c in stable[:12]:
        sl_s = "none" if c["sl"] is None else f"{c['sl']*100:.0f}%"
        lines.append(
            f"  {c['strategy']} Top{c['top_n']} {c['lever']:.0f}x SL{sl_s} "
            f"12m={c['12m']['end']:.1f} dd={c['12m']['dd']}% "
            f"1m={c['1m']['end']:.1f} 3m={c['3m']['end']:.1f}"
        )

    lines.append("")
    lines.append("相对最好 Top5:")
    for c in configs[:5]:
        sl_s = "none" if c["sl"] is None else f"{c['sl']*100:.0f}%"
        lines.append(
            f"  {c['strategy']} Top{c['top_n']} {c['lever']:.0f}x SL{sl_s} g={c['green']}/4 "
            f"12m={c['12m']['end']:.1f} dd={c['12m']['dd']}% "
            f"1m={c['1m']['end']:.1f} 3m={c['3m']['end']:.1f} 6m={c['6m']['end']:.1f}"
        )
    lines.append("")
    return lines, configs


def main() -> int:
    print("loading panel…", flush=True)
    panel = d.load_panel()
    print(f"  universe={len(panel)}", flush=True)

    header = [
        "美盘重置跌幅榜（非亚盘日切）",
        f"主口径: 重置 BJ{US_RESET_H:02d}:00（UTC12）→ 开仓 BJ{ENTRY_H:02d}:00（+1h）",
        "排名=上一完整美盘日 open→open；持有≈24h 至次日同开仓点",
        f"门控 TopN→disp≥8% vol≥20M abs 3%~30% | 本金 {EQ0}U | equity×0.95",
        "crush=空跌幅榜 | bounce=抄底",
        "",
    ]

    all_lines = list(header)
    all_cfgs = []

    # primary: BJ20 reset → BJ21 entry
    lines, cfgs = run_variant(panel, reset_h=20, entry_h=21, label="US20→H21")
    all_lines.extend(lines)
    all_cfgs.extend(cfgs)

    # alternate: BJ21 reset (偏美股开盘) → BJ22 entry
    lines2, cfgs2 = run_variant(panel, reset_h=21, entry_h=22, label="US21→H22")
    all_lines.extend(lines2)
    all_cfgs.extend(cfgs2)

    text = "\n".join(all_lines) + "\n"
    TXT.write_text(text, encoding="utf-8")
    # slim json
    slim = []
    for c in all_cfgs:
        slim.append({k: v for k, v in c.items() if k != "daily_tail"})
    OUT.write_text(
        json.dumps(
            {
                "method": {
                    "primary": {"reset_bj": US_RESET_H, "entry_bj": ENTRY_H},
                    "alt": {"reset_bj": 21, "entry_bj": 22},
                    "gates": GATES,
                    "equity0": EQ0,
                },
                "configs": slim,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
