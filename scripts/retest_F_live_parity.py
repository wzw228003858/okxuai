#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live-parity backtest for board crush F+SL10%.

Matches current live more closely than retest_F_sl10.py:
  - BJ 00 then 01: flatten/reopen (H00≈1h, H01≈23h) — not 24h×2
  - 5x leverage
  - compound margin = equity * 0.95 / n_legs (no fixed 100/500 cap)
  - pick: walk losers until TopN pass gates (live-style)
  - rank on prior closed 1H (avoid entry-bar close look-ahead)
  - fee 5bp RT; no funding
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

quote_vol = bj.quote_vol

OUT = ROOT / "runs" / "retest_F_live_parity.json"
BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
GATES = {
    "min_disp": 0.08,
    "min_vol": 20e6,
    "min_abs_ret": 0.03,
    "max_abs_ret": 0.30,
    "skip_btc_up": False,
}
SL = 0.10
LEVER = 5.0
EQ0 = 500.0
EQUITY_FRAC = 0.95
FEE = 0.0005
TOP_N = 3
HOURS = (0, 1)


@dataclass
class Sess:
    ts: int
    bj_hour: int
    day: str
    picks: list[dict]  # inst, o, h, l, c, ret


def _maps(panel: dict[str, list[list[str]]]) -> dict[str, dict[int, list[str]]]:
    out: dict[str, dict[int, list[str]]] = {}
    for inst, rows in panel.items():
        out[inst] = {int(r[0]): r for r in rows}
    return out


def _session_stamps(maps: dict[str, dict[int, list[str]]]) -> list[int]:
    stamps: set[int] = set()
    for m in maps.values():
        for ts in m:
            dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
            if dt.hour in HOURS and dt.minute == 0:
                stamps.add(ts)
    return sorted(stamps)


def _exit_ts(ts: int, stamps: list[int], idx: int) -> int | None:
    """Live: next board among {00,01}."""
    dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
    if dt.hour == 0:
        # prefer same-day 01:00
        want = int((dt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)).timestamp() * 1000)
        if want in set(stamps):
            return want
    # else next stamp after this
    if idx + 1 < len(stamps):
        return stamps[idx + 1]
    return None


def _board_at(
    maps: dict[str, dict[int, list[str]]],
    ts: int,
    *,
    min_board_vol: float = 5e6,
) -> dict[str, dict[str, float]]:
    """Rank with prior closed 1H vs ~24h earlier; entry later at this bar open."""
    tip = ts - HOUR_MS  # last closed bar before entry
    prev = tip - 24 * HOUR_MS
    rets: dict[str, float] = {}
    vols: dict[str, float] = {}
    for inst, m in maps.items():
        if tip not in m or prev not in m or ts not in m:
            continue
        c_tip = float(m[tip][4])
        c_prev = float(m[prev][4])
        if c_tip <= 0 or c_prev <= 0:
            continue
        vol = 0.0
        t = prev
        while t < tip:
            row = m.get(t)
            if row:
                try:
                    vol += quote_vol(row)
                except Exception:
                    vol += float(row[5]) * float(row[4]) if len(row) > 5 else 0.0
            t += HOUR_MS
        if vol < min_board_vol:
            continue
        rets[inst] = c_tip / c_prev - 1.0
        vols[inst] = vol
    return {"rets": rets, "vols": vols}


def _path(
    maps: dict[str, dict[int, list[str]]],
    inst: str,
    ts: int,
    exit_ts: int,
) -> tuple[float, float, float, float] | None:
    m = maps.get(inst) or {}
    if ts not in m:
        return None
    o = float(m[ts][1])
    if o <= 0:
        return None
    h = float(m[ts][2])
    l = float(m[ts][3])
    t = ts + HOUR_MS
    while t < exit_ts:
        row = m.get(t)
        if row:
            h = max(h, float(row[2]))
            l = min(l, float(row[3]))
        t += HOUR_MS
    if exit_ts in m:
        c = float(m[exit_ts][1])  # flatten at next board open
    else:
        c = float(m[ts][4])
    if c <= 0:
        return None
    return o, h, l, c


def _pick(board: dict[str, dict[str, float]], maps, ts, exit_ts) -> list[dict]:
    rets = board["rets"]
    vols = board["vols"]
    if len(rets) < 8:
        return []
    vals = list(rets.values())
    disp = max(vals) - min(vals)
    if disp < GATES["min_disp"]:
        return []
    btc = rets.get("BTC-USDT-SWAP")
    if GATES["skip_btc_up"] and btc is not None and btc > 0.01:
        return []
    losers = sorted(rets.items(), key=lambda x: x[1])
    picks: list[dict] = []
    for inst, rr in losers:
        ar = abs(rr)
        if ar < GATES["min_abs_ret"] or ar >= GATES["max_abs_ret"]:
            continue
        if vols.get(inst, 0) < GATES["min_vol"]:
            continue
        path = _path(maps, inst, ts, exit_ts)
        if not path:
            continue
        o, h, l, c = path
        picks.append({"inst": inst, "o": o, "h": h, "l": l, "c": c, "ret": rr})
        if len(picks) >= TOP_N:
            break
    return picks


def build_sessions(panel) -> list[Sess]:
    maps = _maps(panel)
    stamps = _session_stamps(maps)
    stamp_set = set(stamps)
    out: list[Sess] = []
    for i, ts in enumerate(stamps):
        dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
        exit_ts = _exit_ts(ts, stamps, i)
        if exit_ts is None:
            continue
        # require exit stamp known in union
        if exit_ts not in stamp_set and dt.hour == 0:
            # still allow path to 01:00 even if few alts missing that stamp
            pass
        board = _board_at(maps, ts)
        picks = _pick(board, maps, ts, exit_ts)
        out.append(
            Sess(
                ts=ts,
                bj_hour=dt.hour,
                day=dt.strftime("%Y-%m-%d"),
                picks=picks,
            )
        )
    return out


def simulate(sessions: list[Sess], *, eq0: float, lever: float) -> dict:
    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    blew = False
    blew_day = None
    wins = 0
    n_trade_sess = 0
    n_sl = 0
    curve = []
    by_day_pnl: dict[str, float] = {}

    for s in sessions:
        if eq <= 0:
            blew = True
            blew_day = blew_day or s.day
            break
        if eq < 50:  # live wait_funds
            curve.append({"ts": s.ts, "day": s.day, "hour": s.bj_hour, "eq": round(eq, 4), "pnl": 0.0, "skip": "low_eq"})
            continue
        if not s.picks:
            curve.append({"ts": s.ts, "day": s.day, "hour": s.bj_hour, "eq": round(eq, 4), "pnl": 0.0, "n": 0})
            continue

        budget = eq * EQUITY_FRAC
        margin = budget / len(s.picks)
        sess_pnl = 0.0
        for p in s.picks:
            ret, reason = d.apply_sl_ret(p["o"], p["h"], p["l"], p["c"], "sell", SL)
            ret = max(-0.25, min(0.25, ret))
            notional = margin * lever
            sess_pnl += notional * ret - notional * FEE * 2
            n_sl += int(reason == "sl")
        eq += sess_pnl
        n_trade_sess += 1
        if sess_pnl > 0:
            wins += 1
        by_day_pnl[s.day] = by_day_pnl.get(s.day, 0.0) + sess_pnl
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)
        if eq <= 0:
            blew = True
            blew_day = s.day
            eq = 0.0
        curve.append(
            {
                "ts": s.ts,
                "day": s.day,
                "hour": s.bj_hour,
                "eq": round(eq, 4),
                "pnl": round(sess_pnl, 4),
                "n": len(s.picks),
            }
        )

    return {
        "equity0": eq0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "ret_pct": round((eq - eq0) / eq0 * 100.0, 2) if eq0 else 0.0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "win_sess_pct": round(wins / n_trade_sess * 100.0, 1) if n_trade_sess else 0.0,
        "n_trade_sessions": n_trade_sess,
        "n_sl_hits": n_sl,
        "n_days_traded": len(by_day_pnl),
        "curve_tail": curve[-8:],
    }


def window_stats(sessions: list[Sess], days: int, **kw) -> dict:
    if not sessions:
        return {}
    last_ts = sessions[-1].ts
    cut = last_ts - days * 24 * HOUR_MS
    w = [s for s in sessions if s.ts >= cut]
    if not w:
        w = sessions
    r = simulate(w, **kw)
    r["range"] = f"{w[0].day}->{w[-1].day}"
    r["n_sessions"] = len(w)
    return r


def main() -> int:
    print("loading panel…", flush=True)
    panel = d.load_panel()
    print(f"universe candles ok n_inst={len(panel)}", flush=True)
    sessions = build_sessions(panel)
    print(f"sessions={len(sessions)} first={sessions[0].day if sessions else '-'} last={sessions[-1].day if sessions else '-'}", flush=True)

    report = {
        "live": False,
        "name": "F_live_parity_compound_5x_sl10",
        "parity": {
            "hours": list(HOURS),
            "hold": "next_board_among_00_01",
            "lever": LEVER,
            "sl": SL,
            "equity0": EQ0,
            "equity_frac": EQUITY_FRAC,
            "compound": True,
            "rank": "prior_closed_1H_vs_24h",
            "pick": "walk_losers_until_topN",
            "fee_rt": FEE * 2,
            "funding": False,
        },
        "gates": GATES,
        "windows": {},
    }

    print(
        f"{'win':>4} {'pnl':>10} {'ret%':>8} {'dd%':>7} {'min':>8} {'winS%':>6} blew  range",
        flush=True,
    )
    for n in (30, 90, 180, 365):
        r = window_stats(sessions, n, eq0=EQ0, lever=LEVER)
        report["windows"][f"{n}d"] = r
        print(
            f"{n:>4}d {r['pnl']:10.1f} {r['ret_pct']:8.1f} {r['dd']:7.2f} {r['min_eq']:8.1f} "
            f"{r['win_sess_pct']:6.1f} {str(r['blew']):5s} {r['range']}",
            flush=True,
        )

    # also show fixed-margin 100U on 500 eq for contrast (buffer case)
    print("\ncontrast: fixed margin_cap=100 on same live holds @5x (not compound):", flush=True)
    # monkey: simulate with cap by shrinking EQUITY_FRAC path — quick separate loop
    def sim_cap(sessions, eq0, lever, cap):
        eq = float(eq0)
        peak = eq
        max_dd = 0.0
        min_eq = eq
        blew = False
        blew_day = None
        for s in sessions:
            if eq <= 0:
                blew = True
                blew_day = blew_day or s.day
                break
            if not s.picks or eq < 50:
                continue
            budget = min(cap, eq * EQUITY_FRAC)
            margin = budget / len(s.picks)
            pnl = 0.0
            for p in s.picks:
                ret, _ = d.apply_sl_ret(p["o"], p["h"], p["l"], p["c"], "sell", SL)
                ret = max(-0.25, min(0.25, ret))
                notional = margin * lever
                pnl += notional * ret - notional * FEE * 2
            eq += pnl
            peak = max(peak, eq)
            min_eq = min(min_eq, eq)
            if peak > 0:
                max_dd = max(max_dd, (peak - eq) / peak * 100)
            if eq <= 0:
                blew = True
                blew_day = s.day
                eq = 0.0
        return {
            "pnl": round(eq - eq0, 2),
            "dd": round(max_dd, 2),
            "min_eq": round(min_eq, 2),
            "blew": blew,
            "blew_day": blew_day,
            "equity_end": round(eq, 2),
        }

    contrast = {}
    for n in (90, 180, 365):
        last_ts = sessions[-1].ts
        cut = last_ts - n * 24 * HOUR_MS
        w = [s for s in sessions if s.ts >= cut] or sessions
        c = sim_cap(w, EQ0, LEVER, 100.0)
        c["range"] = f"{w[0].day}->{w[-1].day}"
        contrast[f"{n}d"] = c
        print(
            f"  cap100 {n}d pnl={c['pnl']:.1f} dd={c['dd']:.2f} min={c['min_eq']:.1f} blew={c['blew']} {c['range']}",
            flush=True,
        )
    report["contrast_margin_cap_100"] = contrast

    full = simulate(sessions, eq0=EQ0, lever=LEVER)
    report["full"] = full
    print(
        f"\nfull pnl={full['pnl']:.1f} dd={full['dd']:.2f} min={full['min_eq']:.1f} "
        f"blew={full['blew']} @{full.get('blew_day')} end={full['equity_end']}",
        flush=True,
    )

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
