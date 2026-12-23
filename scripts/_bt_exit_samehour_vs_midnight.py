#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare exit styles: same-hour 24h vs flatten-all at next BJ00 (bug-like).

Live-aligned: deny_skip, NO walk-fill, cool≥40%, 5x SL10%, eq*0.95/2/n.
Same random 12×1y seed as prior deny_skip runs.
"""
from __future__ import annotations

import json
import random
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_aligned as la  # noqa: E402
from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))
OUT_TXT = ROOT / "runs" / "bt_flows" / "exit_samehour_vs_midnight_flat.txt"
OUT_JSON = ROOT / "runs" / "bt_flows" / "exit_samehour_vs_midnight_flat.json"

EQ0 = 500.0
LEVER = 5.0
SL = 0.10
FRAC = 0.95
N_WIN = 2
FEE = 0.0005
COOL = 0.40
N_SAMPLES = 12
SEED = 20260811
YEAR_MS = 365 * 24 * 3600 * 1000
MIN_BARS = 200
MIN_LEGS_YEAR = 80
TOP_N = 3


@dataclass
class SnapX:
    ts: int
    rets: dict[str, float]
    px: dict[str, float]
    hi: dict[str, float]
    lo: dict[str, float]
    exit_px: dict[str, float]
    vols: dict[str, float]


def load_deny() -> set[str]:
    raw = json.loads((ROOT / "runs" / "universe_wf_deny.json").read_text(encoding="utf-8"))
    return set(raw.get("instruments") or [])


def all_universe() -> list[str]:
    items = json.loads((ROOT / "runs" / "universe_all_usdt_swap.json").read_text(encoding="utf-8")).get(
        "instruments"
    ) or []
    return [x["instId"] for x in items]


def load_panel(uni: list[str]) -> dict:
    panel = {}
    for i, inst in enumerate(uni, 1):
        rows = load_stored_candles(inst, "1H")
        if len(rows) >= MIN_BARS:
            panel[inst] = rows
        if i % 100 == 0:
            print(f"  load {i}/{len(uni)} panel={len(panel)}", flush=True)
    return panel


def build_snaps_exit_at(
    panel_1h: dict,
    *,
    entry_hour: int,
    exit_hour: int,
    min_day_vol: float,
) -> list[SnapX]:
    """Board at entry_hour; hold path / exit open at next exit_hour stamp."""
    maps: dict[str, dict[int, list[str]]] = {}
    for inst, rows in panel_1h.items():
        maps[inst] = {int(r[0]): r for r in rows}

    entry_ts: set[int] = set()
    exit_ts: set[int] = set()
    for m in maps.values():
        for ts in m:
            dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
            if dt.minute != 0:
                continue
            if dt.hour == entry_hour:
                entry_ts.add(ts)
            if dt.hour == exit_hour:
                exit_ts.add(ts)
    entries = sorted(entry_ts)
    exits = sorted(exit_ts)
    out: list[SnapX] = []
    hour_ms = 3600_000

    for i in range(1, len(entries)):
        ts = entries[i]
        prev = entries[i - 1]
        # next exit_hour strictly after entry
        nxt = None
        for e in exits:
            if e > ts:
                nxt = e
                break
        if nxt is None:
            continue

        rets: dict[str, float] = {}
        px: dict[str, float] = {}
        vols: dict[str, float] = {}
        for inst, m in maps.items():
            if ts not in m or prev not in m:
                continue
            c_now = float(m[ts][4])
            c_prev = float(m[prev][4])
            o_now = float(m[ts][1])
            if c_prev <= 0 or o_now <= 0:
                continue
            vol = 0.0
            t = prev
            while t < ts:
                row = m.get(t)
                if row:
                    vol += bj.quote_vol(row)
                t += hour_ms
            if vol < min_day_vol:
                continue
            rets[inst] = c_now / c_prev - 1.0
            px[inst] = o_now
            vols[inst] = vol
        if len(rets) < 8:
            continue

        hi: dict[str, float] = {}
        lo: dict[str, float] = {}
        exit_px: dict[str, float] = {}
        for inst in rets:
            m = maps[inst]
            h = float(m[ts][2])
            l = float(m[ts][3])
            t = ts + hour_ms
            while t < nxt:
                row = m.get(t)
                if row:
                    h = max(h, float(row[2]))
                    l = min(l, float(row[3]))
                t += hour_ms
            hi[inst] = h
            lo[inst] = l
            if nxt in m:
                exit_px[inst] = float(m[nxt][1])
            else:
                last_c = float(m[ts][4])
                t = ts
                while t < nxt:
                    if t in m:
                        last_c = float(m[t][4])
                    t += hour_ms
                exit_px[inst] = last_c
        out.append(SnapX(ts=ts, rets=rets, px=px, hi=hi, lo=lo, exit_px=exit_px, vols=vols))
    return out


def legs_from_snaps(snaps, bj_hour: int, deny: set[str]) -> list[dict]:
    # adapt SnapX / bj.Snap to la.legs_topn_then_filter interface
    class _S:
        pass

    adapted = []
    for s in snaps:
        a = _S()
        a.ts, a.rets, a.px, a.hi, a.lo, a.exit_px, a.vols = (
            s.ts,
            s.rets,
            s.px,
            s.hi,
            s.lo,
            s.exit_px,
            s.vols,
        )
        adapted.append(a)
    raw = la.legs_topn_then_filter(adapted, bj_hour, TOP_N, la.GATES)
    return [x for x in raw if x["inst"] not in deny]


def simulate(legs: list[dict], *, t0: int, t1: int, compound: bool) -> dict:
    wlegs = [x for x in legs if t0 <= x["ts"] < t1]
    by_ts: dict[int, list] = defaultdict(list)
    for x in wlegs:
        by_ts[x["ts"]].append(x)
    if not by_ts:
        return {
            "equity_end": EQ0,
            "pnl": 0.0,
            "ret_pct": 0.0,
            "dd": 0.0,
            "min_eq": EQ0,
            "n_tr": 0,
            "n_sk": 0,
            "n_legs": 0,
            "blew": False,
        }

    eq = float(EQ0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    recent: list[float] = []
    n_tr = n_sk = 0
    blew = False

    for ts in sorted(by_ts):
        grp = by_ts[ts]
        if compound and eq < 50:
            blew = True
            break
        n_sl = 0
        rets = []
        for x in grp:
            ret, reason = d.apply_sl_ret(x["o"], x["h"], x["l"], x["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            rets.append(ret)
            n_sl += int(reason == "sl")
        sl_frac = n_sl / len(grp)
        past5 = (sum(recent[-5:]) / 5) if len(recent) >= 5 else None
        recent.append(sl_frac)
        if past5 is not None and past5 >= COOL:
            n_sk += 1
            continue
        n_tr += 1
        base_eq = eq if compound else EQ0
        margin = base_eq * FRAC / N_WIN / len(grp)
        notional = margin * LEVER
        pnl = sum(notional * ret - notional * FEE * 2 for ret in rets)
        eq += pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        max_dd = max(max_dd, (peak - eq) / peak * 100 if peak else 0)
        if eq <= 0:
            blew = True
            eq = 0.0
            break

    return {
        "equity_end": round(eq, 2),
        "pnl": round(eq - EQ0, 2),
        "ret_pct": round((eq / EQ0 - 1) * 100, 2) if EQ0 else 0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "n_tr": n_tr,
        "n_sk": n_sk,
        "n_legs": len(wlegs),
        "blew": blew,
    }


def med(xs: list[float]) -> float:
    ys = sorted(xs)
    n = len(ys)
    if not n:
        return 0.0
    if n % 2:
        return ys[n // 2]
    return (ys[n // 2 - 1] + ys[n // 2]) / 2


def sample_starts(legs: list[dict], t_end: int) -> list[int]:
    ts_list = sorted({x["ts"] for x in legs})
    data_lo, data_hi = ts_list[0], ts_list[-1]
    hi_cap = min(t_end, data_hi + 24 * 3600 * 1000)
    latest_start = hi_cap - YEAR_MS
    rng = random.Random(SEED)
    candidates: list[int] = []
    tries = 0
    while len(candidates) < N_SAMPLES * 8 and tries < 5000:
        tries += 1
        t0 = rng.randint(data_lo, latest_start)
        n = sum(1 for x in legs if t0 <= x["ts"] < t0 + YEAR_MS)
        if n < MIN_LEGS_YEAR:
            continue
        if any(abs(t0 - c) < 30 * 24 * 3600 * 1000 for c in candidates):
            continue
        candidates.append(t0)
    rng.shuffle(candidates)
    starts = sorted(candidates[:N_SAMPLES])
    if len(starts) < N_SAMPLES:
        starts = []
        while len(starts) < N_SAMPLES and tries < 8000:
            tries += 1
            t0 = rng.randint(data_lo, latest_start)
            n = sum(1 for x in legs if t0 <= x["ts"] < t0 + YEAR_MS)
            if n < MIN_LEGS_YEAR:
                continue
            starts.append(t0)
        starts = sorted(starts[:N_SAMPLES])
    return starts


def summarize(samples: list[dict], key: str) -> dict:
    rows = [s[key] for s in samples]
    cp = [r["pnl"] for r in rows]
    cr = [r["ret_pct"] for r in rows]
    cd = [r["dd"] for r in rows]
    return {
        "win_years": sum(1 for x in cp if x > 0),
        "blew": sum(1 for r in rows if r["blew"]),
        "pnl_min": min(cp),
        "pnl_med": med(cp),
        "pnl_max": max(cp),
        "pnl_avg": sum(cp) / len(cp),
        "ret_med": med(cr),
        "dd_med": med(cd),
    }


def main() -> int:
    deny = load_deny()
    print(f"deny={len(deny)} seed={SEED} no-walk-fill", flush=True)
    panel = load_panel(all_universe())
    print(f"panel={len(panel)}", flush=True)

    print("snaps H00→H00 (same-hour)…", flush=True)
    s00 = bj.build_snaps(panel, bj_hour=0, min_day_vol=d.MIN_DAY)
    print("snaps H01→H01 (same-hour)…", flush=True)
    s01 = bj.build_snaps(panel, bj_hour=1, min_day_vol=d.MIN_DAY)
    print("snaps H01→next H00 (midnight flatten path)…", flush=True)
    s01_to_00 = build_snaps_exit_at(panel, entry_hour=1, exit_hour=0, min_day_vol=d.MIN_DAY)

    legs_sep = legs_from_snaps(s00, 0, deny) + legs_from_snaps(s01, 1, deny)
    legs_mid = legs_from_snaps(s00, 0, deny) + legs_from_snaps(s01_to_00, 1, deny)
    print(f"legs separate={len(legs_sep)} midnight_flat={len(legs_mid)}", flush=True)

    t_end = int(datetime.now(BJ).timestamp() * 1000)
    starts = sample_starts(legs_sep, t_end)
    samples = []
    lines = [
        "平仓对比：按小时分开(~24h) vs 次日0点一起平(H01只拿到次日00)",
        f"eq0={EQ0} 5x SL10% cool≥40% deny={len(deny)} Top3→gate 无walk-fill seed={SEED}",
        "sizing=eq*0.95/2/n_legs；BT未建模并发保证金占用差异",
        "",
    ]

    for i, t0 in enumerate(starts, 1):
        t1 = t0 + YEAR_MS
        d0 = datetime.fromtimestamp(t0 / 1000, tz=BJ).strftime("%Y-%m-%d")
        d1 = datetime.fromtimestamp(t1 / 1000, tz=BJ).strftime("%Y-%m-%d")
        sep_f = simulate(legs_sep, t0=t0, t1=t1, compound=False)
        sep_c = simulate(legs_sep, t0=t0, t1=t1, compound=True)
        mid_f = simulate(legs_mid, t0=t0, t1=t1, compound=False)
        mid_c = simulate(legs_mid, t0=t0, t1=t1, compound=True)
        samples.append(
            {
                "i": i,
                "start": d0,
                "end": d1,
                "separate_fixed": sep_f,
                "separate_compound": sep_c,
                "midnight_fixed": mid_f,
                "midnight_compound": mid_c,
            }
        )
        lines.append(f"=== [{i:02d}] {d0} → {d1} ===")
        lines.append(
            f"  分开平  fixed pnl={sep_f['pnl']:+.2f} DD={sep_f['dd']:.1f}% | "
            f"compound pnl={sep_c['pnl']:+.2f} DD={sep_c['dd']:.1f}% blew={sep_c['blew']}"
        )
        lines.append(
            f"  0点平  fixed pnl={mid_f['pnl']:+.2f} DD={mid_f['dd']:.1f}% | "
            f"compound pnl={mid_c['pnl']:+.2f} DD={mid_c['dd']:.1f}% blew={mid_c['blew']}"
        )
        lines.append("")
        print(f"[{i:02d}] sepC={sep_c['pnl']:+.0f} midC={mid_c['pnl']:+.0f}", flush=True)

    ss = {
        "separate_fixed": summarize(samples, "separate_fixed"),
        "separate_compound": summarize(samples, "separate_compound"),
        "midnight_fixed": summarize(samples, "midnight_fixed"),
        "midnight_compound": summarize(samples, "midnight_compound"),
    }
    lines += [
        "=== 汇总（12段）===",
        f"分开平 固定: win={ss['separate_fixed']['win_years']}/12 blew={ss['separate_fixed']['blew']} "
        f"med_pnl={ss['separate_fixed']['pnl_med']:+.2f} med_DD={ss['separate_fixed']['dd_med']:.1f}%",
        f"分开平 复利: win={ss['separate_compound']['win_years']}/12 blew={ss['separate_compound']['blew']} "
        f"med_pnl={ss['separate_compound']['pnl_med']:+.2f} med_DD={ss['separate_compound']['dd_med']:.1f}%",
        f"0点平 固定: win={ss['midnight_fixed']['win_years']}/12 blew={ss['midnight_fixed']['blew']} "
        f"med_pnl={ss['midnight_fixed']['pnl_med']:+.2f} med_DD={ss['midnight_fixed']['dd_med']:.1f}%",
        f"0点平 复利: win={ss['midnight_compound']['win_years']}/12 blew={ss['midnight_compound']['blew']} "
        f"med_pnl={ss['midnight_compound']['pnl_med']:+.2f} med_DD={ss['midnight_compound']['dd_med']:.1f}%",
        "",
        "结论看固定本金中位 pnl + 复利爆仓次数；路径收益差主要来自 H01 少持约1小时 + 路径高低点不同。",
    ]

    OUT_TXT.parent.mkdir(parents=True, exist_ok=True)
    OUT_TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    OUT_JSON.write_text(
        json.dumps({"seed": SEED, "summary": ss, "samples": samples}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("\n".join(lines[-12:]), flush=True)
    print(f"wrote {OUT_TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
