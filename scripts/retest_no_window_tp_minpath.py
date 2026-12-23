#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""No-window refill priced at on-demand 1m when TP/SL fires.

Board/rank stays 1H open24 (causal). Only when an open leg needs an
intra-hour exit path (or a mid-hour refill price) do we fetch that
instrument's 1m for *that hour* (~60 bars), cached in memory.

Modes:
  with_window      — 1H only; no same-hour refill
  no_window_open   — 1H only; refill at hour open after exits (old optimistic)
  no_window_tp1m   — 1m on demand; refill at trigger minute's open

deny OFF; compound equity*0.95/6.
"""
from __future__ import annotations

import json
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import retest_live_onboard_offboard as ob  # noqa: E402
from okxuai.history import fetch_history_candles  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "compare_no_window_tp_minpath.json"
REC = ROOT / "runs" / "recommend_no_window_tp_minpath.json"
TXT = ROOT / "runs" / "bt_flows" / "compare_no_window_tp_minpath.txt"

SEED = 20260818
N_RAND = 6  # API-bound; 6×1y enough to contrast
YEAR = 365 * bt.DAY_MS
MAX_SLOTS = 6
TP = 0.03
SL = 0.10
MAX_HOLD_H = 24
MIN_MS = 60_000


@dataclass
class Leg:
    inst: str
    entry_ts: int
    o: float
    margin: float
    rank_ret: float


class M1Cache:
    """Lazy per-(inst, hour) 1m fetch."""

    def __init__(self) -> None:
        self._cache: dict[tuple[str, int], list[list[str]] | None] = {}
        self.n_fetch = 0
        self.n_hit = 0
        self.n_fail = 0

    def hour(self, inst: str, hour_ts: int) -> list[list[str]] | None:
        key = (inst, int(hour_ts))
        if key in self._cache:
            self.n_hit += 1
            return self._cache[key]
        try:
            rows = fetch_history_candles(
                inst,
                "1m",
                after_ms=hour_ts,
                before_ms=hour_ts + bt.HOUR_MS,
                limit=100,
                pause=0.05,
                max_pages=2,
                max_retries=4,
            )
            rows = [r for r in rows if hour_ts <= int(float(r[0])) < hour_ts + bt.HOUR_MS]
            self._cache[key] = rows or None
            self.n_fetch += 1
            if self.n_fetch % 40 == 0:
                print(
                    f"  [1m] fetch={self.n_fetch} hit={self.n_hit} fail={self.n_fail} "
                    f"cache={len(self._cache)}",
                    flush=True,
                )
            time.sleep(0.03)
            return self._cache[key]
        except Exception as e:
            self.n_fail += 1
            self._cache[key] = None
            if self.n_fail <= 5 or self.n_fail % 20 == 0:
                print(f"  [1m] fail {inst}@{hour_ts}: {e}", flush=True)
            return None


def _pack(r: dict) -> dict:
    if not r:
        return {}
    keys = (
        "equity0",
        "equity_end",
        "pnl",
        "ret_pct",
        "dd",
        "min_eq",
        "blew",
        "blew_day",
        "n_enter",
        "n_exit",
        "n_tp",
        "n_sl",
        "n_maxhold",
        "n_skip_cool",
        "n_skip_sl_cool",
        "n_refill_mid",
        "win_exit_pct",
        "mode",
        "range",
        "m1_fetch",
        "m1_fail",
    )
    out = {}
    for k in keys:
        if k not in r:
            continue
        v = r[k]
        if isinstance(v, float):
            out[k] = round(v, 2)
        else:
            out[k] = v
    return out


def _px_at_minute(rows: list[list[str]] | None, t_ms: int) -> float | None:
    if not rows:
        return None
    best = None
    best_dt = 10**18
    for r in rows:
        t = int(float(r[0]))
        d = abs(t - t_ms)
        if d < best_dt:
            best_dt = d
            try:
                best = float(r[1])  # open of that minute
            except Exception:
                best = None
    if best_dt > 2 * MIN_MS:
        return None
    return best if best and best > 0 else None


def _first_exit_1m(
    rows: list[list[str]],
    *,
    entry: float,
    entry_ts: int,
    tp: float,
    sl: float,
) -> tuple[int, float, str] | None:
    """Walk 1m after entry; SL before TP within each minute (conservative)."""
    tp_px = entry * (1.0 - tp) if tp > 0 else None
    sl_px = entry * (1.0 + sl)
    for r in rows:
        t = int(float(r[0]))
        if t < entry_ts:
            continue
        try:
            h = float(r[2])
            l = float(r[3])
        except Exception:
            continue
        if h >= sl_px:
            return t, -sl, "sl"
        if tp_px is not None and l <= tp_px:
            return t, tp, "tp"
    return None


def simulate(
    maps,
    stamps,
    *,
    mode: str,
    m1: M1Cache | None = None,
    eq0: float = bt.EQ0,
    lever: float = bt.LEVER,
    cool: bool = True,
    t0: int | None = None,
    t1: int | None = None,
    max_slots: int = MAX_SLOTS,
    tp: float = TP,
    sl: float = SL,
    max_hold_h: int = MAX_HOLD_H,
) -> dict:
    if t0 is not None:
        stamps = [t for t in stamps if t >= t0]
    if t1 is not None:
        stamps = [t for t in stamps if t < t1]
    if not stamps:
        return {}

    use_1m = mode in {"no_window_tp1m", "no_window_sl_cool_1h"}
    if use_1m and m1 is None:
        m1 = M1Cache()
    sl_cool_1h = mode == "no_window_sl_cool_1h"
    sl_cool_until: dict[str, int] = {}

    deny: set[str] = set()
    eq = float(eq0)
    peak = eq
    min_eq = eq
    max_dd = 0.0
    blew = False
    blew_day = None
    open_legs: dict[str, Leg] = {}
    sl_hist: list[float] = []
    n_enter = n_exit = n_tp = n_sl = n_maxhold = n_skip_cool = 0
    n_skip_sl_cool = 0
    n_refill_mid = 0
    wins = 0

    def mark_dd() -> None:
        nonlocal peak, min_eq, max_dd
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)

    def close_leg(leg: Leg, ret: float, reason: str, day: str) -> bool:
        nonlocal eq, blew, blew_day, n_exit, n_tp, n_sl, n_maxhold, wins
        ret = max(-0.25, min(0.25, ret))
        notional = leg.margin * lever
        pnl = notional * ret - notional * bt.FEE * 2
        eq += pnl
        n_exit += 1
        if reason == "tp":
            n_tp += 1
            sl_hist.append(0.0)
        elif reason == "sl":
            n_sl += 1
            sl_hist.append(1.0)
        else:
            if reason == "maxhold":
                n_maxhold += 1
            sl_hist.append(0.0)
        sl_hist[:] = sl_hist[-80:]
        if pnl > 0:
            wins += 1
        mark_dd()
        if eq <= 0:
            blew = True
            blew_day = blew_day or day
            eq = 0.0
            open_legs.clear()
            return True
        return False

    def try_enter(
        cands: list[str],
        target_map: dict,
        *,
        entry_ts: int,
        px_of,
        mid: bool,
    ) -> None:
        nonlocal n_enter, n_refill_mid, n_skip_sl_cool
        free = max(0, max_slots - len(open_legs))
        picks = []
        for i in cands:
            if i in open_legs:
                continue
            if sl_cool_1h and entry_ts < int(sl_cool_until.get(i) or 0):
                n_skip_sl_cool += 1
                continue
            picks.append(i)
            if len(picks) >= free:
                break
        if not picks or eq < bt.MIN_EQ:
            return
        locked = sum(L.margin for L in open_legs.values())
        free_eq = max(0.0, eq - locked)
        slot_budget = eq * bt.EQUITY_FRAC / float(max_slots)
        room = max(0.0, min(free_eq * 0.90, slot_budget * len(picks)))
        if room < 1.0:
            return
        margin_each = min(slot_budget, room / len(picks))
        if margin_each < 1.0:
            return
        for inst in picks:
            _i, rr, o, h, l = target_map[inst]
            px = float(px_of(inst, o, h, l) or 0)
            if px <= 0:
                continue
            open_legs[inst] = Leg(inst, entry_ts, px, margin_each, rr)
            n_enter += 1
            if mid:
                n_refill_mid += 1

    for ts in stamps:
        if blew or eq <= 0:
            break
        day = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).strftime("%Y-%m-%d")
        free_at_open = max(0, max_slots - len(open_legs))

        target = ob._target_picks(maps, ts, deny)
        target_map = {x[0]: x for x in target}
        target_list = [x[0] for x in target]

        cool_blocked = False
        if cool and len(sl_hist) >= 5 and sum(sl_hist[-5:]) / 5.0 >= bt.COOL_PAST5:
            cool_blocked = True

        if not cool_blocked and free_at_open > 0:
            try_enter(
                target_list,
                target_map,
                entry_ts=ts,
                px_of=lambda inst, o, h, l: o,
                mid=False,
            )
        elif cool_blocked and free_at_open > 0 and target_list:
            n_skip_cool += 1
            n_sl_cf = sum(
                1
                for inst in target_list[:free_at_open]
                if target_map[inst][3] >= target_map[inst][2] * (1.0 + sl)
            )
            sl_hist.append(n_sl_cf / max(min(len(target_list), free_at_open), 1))
            sl_hist[:] = sl_hist[-80:]

        # max-hold at hour open
        for inst, leg in list(open_legs.items()):
            if ts - leg.entry_ts < max_hold_h * bt.HOUR_MS:
                continue
            row = (maps.get(inst) or {}).get(ts)
            open_legs.pop(inst, None)
            if row and float(row[1]) > 0:
                if close_leg(leg, (leg.o - float(row[1])) / leg.o, "maxhold", day):
                    break
        if blew:
            break

        if use_1m and m1 is not None:
            # Exit events: 1m only when this hour's OHLC can hit SL or TP
            events: list[tuple[int, str, float, str]] = []
            for inst, leg in list(open_legs.items()):
                row = (maps.get(inst) or {}).get(ts)
                if not row:
                    continue
                h_b, l_b = float(row[2]), float(row[3])
                can_sl = h_b >= leg.o * (1.0 + sl)
                can_tp = tp > 0 and l_b <= leg.o * (1.0 - tp)
                if not can_sl and not can_tp:
                    continue
                rows = m1.hour(inst, ts)
                if rows:
                    hit = _first_exit_1m(
                        rows, entry=leg.o, entry_ts=leg.entry_ts, tp=tp, sl=sl
                    )
                    if hit:
                        events.append((hit[0], inst, hit[1], hit[2]))
                        continue
                # 1m missing: fall back 1H order SL-before-TP
                if can_sl:
                    events.append((ts + MIN_MS, inst, -sl, "sl"))
                elif can_tp:
                    events.append((ts + 30 * MIN_MS, inst, tp, "tp"))

            events.sort(key=lambda x: x[0])
            for t_hit, inst, ret, reason in events:
                if blew:
                    break
                leg = open_legs.pop(inst, None)
                if leg is None:
                    continue
                if close_leg(leg, ret, reason, day):
                    break
                if reason == "sl" and sl_cool_1h:
                    sl_cool_until[inst] = int(t_hit) + bt.HOUR_MS
                    continue
                if cool_blocked or mode == "with_window":
                    continue
                if sl_cool_1h and reason != "tp":
                    continue
                # Refill: do NOT fetch 1m for every candidate — scale hour-open
                # by the trigger move (≈ live last when OCO fills).
                scale = (1.0 - tp) if reason == "tp" and tp > 0 else (1.0 + sl)

                def _px(i, o, h, l, _s=scale):
                    return o * _s if o > 0 else 0.0

                try_enter(
                    target_list,
                    target_map,
                    entry_ts=t_hit,
                    px_of=_px,
                    mid=True,
                )
        else:
            # 1H path exits
            to_close: list[tuple[str, float, str]] = []
            for inst, leg in list(open_legs.items()):
                row = (maps.get(inst) or {}).get(ts)
                if not row:
                    continue
                h_b, l_b = float(row[2]), float(row[3])
                if h_b >= leg.o * (1.0 + sl):
                    to_close.append((inst, -sl, "sl"))
                elif tp > 0 and l_b <= leg.o * (1.0 - tp):
                    to_close.append((inst, tp, "tp"))
            closed = 0
            for inst, ret, reason in to_close:
                leg = open_legs.pop(inst, None)
                if leg is None:
                    continue
                closed += 1
                if close_leg(leg, ret, reason, day):
                    break
            if (
                mode == "no_window_open"
                and closed > 0
                and not cool_blocked
                and not blew
            ):
                try_enter(
                    target_list,
                    target_map,
                    entry_ts=ts,
                    px_of=lambda inst, o, h, l: o,
                    mid=True,
                )

    if open_legs and stamps:
        ts = stamps[-1]
        day = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ).strftime("%Y-%m-%d")
        for inst, leg in list(open_legs.items()):
            row = (maps.get(inst) or {}).get(ts)
            if row and float(row[4]) > 0:
                close_leg(leg, (leg.o - float(row[4])) / leg.o, "eod", day)

    return {
        "equity0": float(eq0),
        "equity_end": eq,
        "pnl": eq - float(eq0),
        "ret_pct": (eq / float(eq0) - 1.0) * 100.0 if eq0 else 0.0,
        "dd": max_dd,
        "min_eq": min_eq,
        "blew": blew,
        "blew_day": blew_day,
        "n_enter": n_enter,
        "n_exit": n_exit,
        "n_tp": n_tp,
        "n_sl": n_sl,
        "n_maxhold": n_maxhold,
        "n_skip_cool": n_skip_cool,
        "n_skip_sl_cool": n_skip_sl_cool,
        "n_refill_mid": n_refill_mid,
        "win_exit_pct": round(100.0 * wins / n_exit, 1) if n_exit else 0.0,
        "mode": mode,
        "range": (
            f"{datetime.fromtimestamp(stamps[0]/1000, tz=bt.BJ).date()}"
            f"->{datetime.fromtimestamp(stamps[-1]/1000, tz=bt.BJ).date()}"
        ),
        "m1_fetch": m1.n_fetch if m1 else 0,
        "m1_fail": m1.n_fail if m1 else 0,
    }


def _summarize(samples: list[dict]) -> dict:
    pnls = [s["pnl"] for s in samples]
    dds = [s["dd"] for s in samples]
    pnls_s = sorted(pnls)
    mid = len(pnls_s) // 2
    return {
        "n": len(samples),
        "pos": sum(1 for p in pnls if p > 0),
        "blew": sum(1 for s in samples if s.get("blew")),
        "med_pnl": round(pnls_s[mid], 1) if pnls_s else 0.0,
        "mean_pnl": round(sum(pnls) / len(pnls), 1) if pnls else 0.0,
        "min_pnl": round(min(pnls), 1) if pnls else 0.0,
        "max_pnl": round(max(pnls), 1) if pnls else 0.0,
        "med_dd": round(sorted(dds)[len(dds) // 2], 1) if dds else 0.0,
        "max_dd": round(max(dds), 1) if dds else 0.0,
    }


def main() -> int:
    print("loading wide 1H panel…", flush=True)
    panel = bt.load_panel_wide()
    maps = bt._maps(panel)
    stamps = ob._all_hour_stamps(maps)
    last = stamps[-1]
    modes = ("with_window", "no_window_open", "no_window_tp1m")
    m1 = M1Cache()

    print(
        "1m = on-demand per (inst,hour) when exit/refill needs it | deny=OFF | "
        "compound eq*0.95/6",
        flush=True,
    )

    fixed: dict[str, dict] = {}
    lines = []
    # Last 1y is the main ask; skip shorter windows to save API time
    for days, lab in ((365, "1y"),):
        t0 = last - days * bt.DAY_MS
        row = {}
        for mode in modes:
            print(f"\n=== fixed {lab} {mode} ===", flush=True)
            r = simulate(
                maps,
                stamps,
                mode=mode,
                m1=m1 if mode == "no_window_tp1m" else None,
                cool=True,
                t0=t0,
                t1=last + 1,
            )
            row[mode] = _pack(r)
            print(
                f"  pnl={r['pnl']:+.1f} dd={r['dd']:.1f} ent={r['n_enter']} "
                f"tp={r['n_tp']} sl={r['n_sl']} mid={r['n_refill_mid']} "
                f"m1_fetch={r.get('m1_fetch', 0)} fail={r.get('m1_fail', 0)}",
                flush=True,
            )
        fixed[lab] = row
        w, o, n = row["with_window"], row["no_window_open"], row["no_window_tp1m"]
        line = (
            f"{lab:>3}  win={w['pnl']:+12.1f}  |  open={o['pnl']:+12.1f}  |  "
            f"tp1m={n['pnl']:+12.1f} mid={n['n_refill_mid']} fetch={n.get('m1_fetch', 0)}"
        )
        print(line, flush=True)
        lines.append(line)

    N_RAND_RUN = 3
    t_min, t_max = stamps[0], stamps[-1]
    cand = [t for t in stamps if t_min <= t <= t_max - YEAR]
    cand_d = cand[::24] or cand
    starts = sorted(random.Random(SEED).sample(cand_d, min(N_RAND_RUN, len(cand_d))))
    rand_blocks: dict[str, list] = {m: [] for m in modes}
    print(f"\nrandom {N_RAND_RUN}×1y seed={SEED}", flush=True)
    for i, t0s in enumerate(starts, 1):
        parts = []
        for mode in modes:
            print(f"  [{i:02d}] {mode}…", flush=True)
            rr = simulate(
                maps,
                stamps,
                mode=mode,
                m1=m1 if mode == "no_window_tp1m" else None,
                cool=True,
                t0=t0s,
                t1=t0s + YEAR,
            )
            rand_blocks[mode].append(rr)
            tag = {"with_window": "win", "no_window_open": "open", "no_window_tp1m": "tp1m"}[
                mode
            ]
            parts.append(f"{tag}={rr['pnl']:+.0f}/{rr['dd']:.0f}")
        print(f"  [{i:02d}] " + " ".join(parts), flush=True)

    summaries = {m: _summarize(rand_blocks[m]) for m in modes}
    print("\nrandom summary:", flush=True)
    for m in modes:
        s = summaries[m]
        print(
            f"  {m:16s} pos={s['pos']}/{s['n']} med={s['med_pnl']} "
            f"mean={s['mean_pnl']} min={s['min_pnl']} max={s['max_pnl']} "
            f"med_dd={s['med_dd']}",
            flush=True,
        )

    y = fixed["1y"]
    report = {
        "note": (
            "1m on-demand only for open legs when 1H OHLC can hit TP/SL; "
            "refill uses hour-open * trigger scale (no per-candidate 1m)"
        ),
        "deny": False,
        "sizing": "equity*0.95/6 compound",
        "m1_cache_stats": {
            "fetch": m1.n_fetch,
            "hit": m1.n_hit,
            "fail": m1.n_fail,
            "keys": len(m1._cache),
        },
        "fixed_last": fixed,
        "random": {
            "seed": SEED,
            "n": N_RAND_RUN,
            "starts": starts,
            "summary": summaries,
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")

    rec = {
        "name": "no_window_tp_minpath_ondemand_1m",
        "verdict": (
            f"1y win={y['with_window']['pnl']:+.1f} open={y['no_window_open']['pnl']:+.1f} "
            f"tp1m={y['no_window_tp1m']['pnl']:+.1f}; "
            f"r{N_RAND_RUN} med tp1m={summaries['no_window_tp1m']['med_pnl']}"
        ),
        "fixed_last_1y": y,
        "random_summary": summaries,
        "method": "可能触达TP/SL时才拉该腿该小时1m；补仓按触发幅度缩放开盘价",
        "detail": str(OUT),
    }
    REC.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + rec["verdict"], flush=True)
    print(f"wrote {OUT}\nwrote {REC}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
