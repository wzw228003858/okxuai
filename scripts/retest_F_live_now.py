#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live-now parity backtest for board crush F (matches current live as closely as 1H allows).

Parity vs live:
  - Rank: open(H)/open(H-24h) at BJ entry open  ≈ live last/open24h at hour start
  - Universe: all local 1H SWAP caches with enough history (not old 25-name list)
  - Pick: raw worst Top3 then gates (walk_down_fill=False); deny_skip from universe_wf_deny.json
  - Hold: next *same* BJ hour (~24h); H00+H01 may overlap
  - Size (compound): session_budget = current_equity*0.95 / n_windows(2),
    capped only by free margin after open books — NO fixed 500U margin cap
  - Cool: past5 session SL-leg fraction >=40% → skip entry
  - SL 10% price path; fee 5bp RT
  - Funding filter: NOT applied (no historical funding series) — noted in report

Also prints old look-ahead close/close contrast (same compound sizing).
"""
from __future__ import annotations

import bisect
import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import backtest_board_bj_hour as bj  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402
from okxuai.history import ensure_missing_usdt_swap_1h, load_stored_candles  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "retest_F_live_now.json"
BJ = timezone(timedelta(hours=8))
HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS

def eff_max_abs_ret(v) -> float:
    """Upper |r| cap. <=0 or >=10 → no cap (return huge)."""
    try:
        x = float(v)
    except Exception:
        x = 0.30
    if x <= 0.0 or x >= 10.0:
        return 1e9
    return x


GATES = {
    # min_vol = USDT 成交额: live≈volCcy24h×last; BT=sum(1H volCcyQuote)
    "min_disp": 0.08,
    "min_vol": 10e6,
    "min_abs_ret": 0.05,
    "max_abs_ret": 0.30,
    "skip_btc_up": False,
}
SL = 0.10
LEVER = 5.0
EQ0 = 500.0  # seed only; each fill sizes off *current* equity (compound)
EQUITY_FRAC = 0.95
MAX_MARGIN_USDT = 0.0  # 0 = no hard cap (true compound); >0 = ceiling like live max_margin
FEE = 0.0005
TOP_N = 5
HOURS = (0, 1)
N_WIN = 2  # always ÷2 for H00/H01
COOL_PAST5 = 0.40
MIN_EQ = float(os.environ.get("BT_MIN_EQ") or 200.0)  # BT early-stop: eq/mtm below this = ruined
STOP_MAX_DD = float(os.environ.get("BT_STOP_MAX_DD") or 0.0)  # 0=off; set e.g. 80 to abort on max DD%
try:
    from okxuai.history import panel_min_1h_bars as _panel_min_1h_bars

    MIN_BARS = int(_panel_min_1h_bars())
except Exception:
    MIN_BARS = int(os.environ.get("BT_MIN_BARS") or 8)


def load_deny() -> set[str]:
    path = ROOT / "runs" / "universe_wf_deny.json"
    out: set[str] = set()
    if not path.exists():
        return out
    raw = json.loads(path.read_text(encoding="utf-8"))
    for x in raw.get("instruments") or []:
        s = str(x).strip()
        if s:
            out.add(s)
    for b in raw.get("bases") or []:
        b = str(b).strip().upper()
        if b and "-" not in b:
            out.add(f"{b}-USDT-SWAP")
    return out


def load_panel_wide() -> dict[str, list[list[str]]]:
    """All local 1H SWAP caches; sync new OKX listings first (unless skipped)."""
    try:
        sync = ensure_missing_usdt_swap_1h(min_bars=1, once_per_process=True)
        if sync.get("new_n"):
            print(
                f"universe sync exchange={sync.get('exchange_n')} "
                f"new={sync.get('new_n')} filled_ok={sync.get('filled_ok_n')} "
                f"fail={sync.get('fail_n')} ({sync.get('sec')}s)",
                flush=True,
            )
            if sync.get("new_insts"):
                print(f"  new_insts={sync.get('new_insts')}", flush=True)
        elif sync.get("skipped"):
            print(f"universe sync skipped ({sync.get('reason')})", flush=True)
        elif sync.get("error"):
            print(f"universe sync warn: {sync.get('error')}", flush=True)
    except Exception as e:
        print(f"universe sync warn: {e}", flush=True)

    panel: dict[str, list[list[str]]] = {}
    cdir = ROOT / "data" / "candles"
    if cdir.is_dir():
        for p in sorted(cdir.glob("*_USDT_SWAP_1H.json")):
            # FOO_USDT_SWAP_1H.json → FOO-USDT-SWAP (base may contain _)
            stem = p.name[: -len("_1H.json")]
            parts = stem.split("_")
            if len(parts) < 3 or parts[-2] != "USDT" or parts[-1] != "SWAP":
                continue
            base = "_".join(parts[:-2])
            inst = f"{base}-USDT-SWAP"
            rows = load_stored_candles(inst, "1H")
            if len(rows) >= MIN_BARS:
                panel[inst] = rows
    if len(panel) >= 40:
        return panel
    # fallback
    return d.load_panel()


def _maps(panel: dict[str, list[list[str]]]) -> dict[str, dict[int, list[str]]]:
    return {inst: {int(r[0]): r for r in rows} for inst, rows in panel.items()}


def _session_stamps(maps: dict[str, dict[int, list[str]]]) -> list[int]:
    stamps: set[int] = set()
    for m in maps.values():
        for ts in m:
            dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
            if dt.hour in HOURS and dt.minute == 0:
                stamps.add(ts)
    return sorted(stamps)


def _exit_same_hour(ts: int, stamps: list[int], idx: int) -> int | None:
    dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
    for j in range(idx + 1, len(stamps)):
        dt2 = datetime.fromtimestamp(stamps[j] / 1000.0, tz=BJ)
        if dt2.hour == dt.hour:
            return stamps[j]
    return None


def build_vol_prefix(
    maps: dict[str, dict[int, list[str]]],
) -> dict[str, tuple[list[int], list[float]]]:
    """Per-inst: sorted hour ts + prefix **USDT quote** vol (candle volCcyQuote).

    Live ``min_vol`` uses ticker 成交额 ≈ volCcy24h×last. BT uses sum of 1H
    ``volCcyQuote`` over [ts-24h, ts).
    """
    out: dict[str, tuple[list[int], list[float]]] = {}
    for inst, m in maps.items():
        ts_list = sorted(m)
        pref = [0.0]
        for t in ts_list:
            pref.append(pref[-1] + bj.quote_vol(m[t]))
        out[inst] = (ts_list, pref)
    return out


def _vol_range(idx: tuple[list[int], list[float]], t0: int, t1: int) -> float:
    ts_list, pref = idx
    i0 = bisect.bisect_left(ts_list, t0)
    i1 = bisect.bisect_left(ts_list, t1)
    return pref[i1] - pref[i0]


def board_open_nh(
    maps: dict[str, dict[int, list[str]]],
    ts: int,
    *,
    min_board_vol: float = 20e6,
    liquid_n: int = 250,
    vol_idx: dict[str, tuple[list[int], list[float]]] | None = None,
    rank_h: int = 24,
) -> dict[str, dict[str, float]]:
    """Rank known at entry: open(ts)/open(ts-rank_h). Vol = **USDT quote** sum over prior 24h.

    Full-universe scan, then keep liquid Top-N by that trailing vol (causal ≈ live
    ticker 成交额 volCcy24h×last / candle volCcyQuote). Does not peek this hour's
    close/path. rank_h defaults to 24; A/C live recommend uses board_rank_h=6.
    """
    rh = max(1, int(rank_h or 24))
    prev = ts - rh * HOUR_MS
    vol_from = ts - DAY_MS
    rets: dict[str, float] = {}
    vols: dict[str, float] = {}
    for inst, m in maps.items():
        if ts not in m or prev not in m:
            continue
        o_now = float(m[ts][1])
        o_prev = float(m[prev][1])
        if o_now <= 0 or o_prev <= 0:
            continue
        if vol_idx is not None and inst in vol_idx:
            vol = _vol_range(vol_idx[inst], vol_from, ts)
        else:
            vol = 0.0
            t = vol_from
            while t < ts:
                row = m.get(t)
                if row:
                    vol += bj.quote_vol(row)
                t += HOUR_MS
        if vol < min_board_vol:
            continue
        rets[inst] = o_now / o_prev - 1.0
        vols[inst] = vol
    n_keep = int(liquid_n or 0)
    if n_keep > 0 and len(vols) > n_keep:
        keep = set(sorted(vols, key=vols.get, reverse=True)[:n_keep])
        rets = {k: rets[k] for k in keep}
        vols = {k: vols[k] for k in keep}
    return {"rets": rets, "vols": vols}


# Legacy name (Nh was often 24); prefer board_open_nh.
board_open24 = board_open_nh


def board_lookahead_close(
    maps: dict[str, dict[int, list[str]]], ts: int, *, min_board_vol: float = 5e6
) -> dict[str, dict[str, float]]:
    """Old BT: close(ts)/close(ts-24h) — look-ahead within entry hour."""
    prev = ts - DAY_MS
    rets: dict[str, float] = {}
    vols: dict[str, float] = {}
    for inst, m in maps.items():
        if ts not in m or prev not in m:
            continue
        c_now = float(m[ts][4])
        c_prev = float(m[prev][4])
        o_now = float(m[ts][1])
        if c_now <= 0 or c_prev <= 0 or o_now <= 0:
            continue
        vol = 0.0
        t = prev
        while t < ts:
            row = m.get(t)
            if row:
                vol += bj.quote_vol(row)
            t += HOUR_MS
        if vol < min_board_vol:
            continue
        rets[inst] = c_now / c_prev - 1.0
        vols[inst] = vol
    return {"rets": rets, "vols": vols}


def board_prev_h_close(
    maps: dict[str, dict[int, list[str]]], ts: int, *, min_board_vol: float = 5e6
) -> dict[str, dict[str, float]]:
    """Causal 'old-style' close board: use *previous* hour close only.

    At entry open(ts), rank by close(ts-1H) / close(ts-1H-24h).
    That bar is fully known; no look-ahead into the entry hour.
    """
    h1 = ts - HOUR_MS
    h1_prev = h1 - DAY_MS
    rets: dict[str, float] = {}
    vols: dict[str, float] = {}
    for inst, m in maps.items():
        if h1 not in m or h1_prev not in m:
            continue
        # still need entry open for path/fill
        if ts not in m:
            continue
        c_h1 = float(m[h1][4])
        c_h1_prev = float(m[h1_prev][4])
        o_now = float(m[ts][1])
        if c_h1 <= 0 or c_h1_prev <= 0 or o_now <= 0:
            continue
        vol = 0.0
        t = h1_prev
        while t < h1:
            row = m.get(t)
            if row:
                vol += bj.quote_vol(row)
            t += HOUR_MS
        if vol < min_board_vol:
            continue
        rets[inst] = c_h1 / c_h1_prev - 1.0
        vols[inst] = vol
    return {"rets": rets, "vols": vols}


_BOARD_FN = {
    "open24": board_open24,
    "close_lookahead": board_lookahead_close,
    "prev_h_close": board_prev_h_close,
}


def _path(
    maps: dict[str, dict[int, list[str]]], inst: str, ts: int, exit_ts: int
) -> tuple[float, float, float, float] | None:
    m = maps.get(inst) or {}
    if ts not in m:
        return None
    o = float(m[ts][1])
    if o <= 0:
        return None
    h, l = float(m[ts][2]), float(m[ts][3])
    t = ts + HOUR_MS
    while t < exit_ts:
        row = m.get(t)
        if row:
            h = max(h, float(row[2]))
            l = min(l, float(row[3]))
        t += HOUR_MS
    if exit_ts in m:
        c = float(m[exit_ts][1])
    else:
        c = float(m[ts][4])
    if c <= 0:
        return None
    return o, h, l, c


def pick_topn_then_gate(
    board: dict[str, dict[str, float]],
    maps,
    ts: int,
    exit_ts: int,
    deny: set[str],
) -> list[dict]:
    """TopN after deny / |r|≥max_abs 顺延, then other gates (may keep <N)."""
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
    considered = 0
    for inst, rr in losers:
        if inst in deny:
            continue
            ar = abs(rr)
            if ar >= eff_max_abs_ret(GATES.get("max_abs_ret")):
                continue
        considered += 1
        if considered > TOP_N:
            break
        if ar < GATES["min_abs_ret"]:
            continue
        if vols.get(inst, 0) < GATES["min_vol"]:
            continue
        path = _path(maps, inst, ts, exit_ts)
        if not path:
            continue
        o, h, l, c = path
        picks.append({"inst": inst, "o": o, "h": h, "l": l, "c": c, "ret": rr})
    return picks


@dataclass
class Sess:
    ts: int
    exit_ts: int
    bj_hour: int
    day: str
    picks: list[dict]


@dataclass
class OpenBook:
    exit_ts: int
    day: str
    hour: int
    margin_each: float
    legs: list[dict]
    n_sl: int = 0


def build_sessions(
    panel, *, rank: str, deny: set[str]
) -> list[Sess]:
    maps = _maps(panel)
    stamps = _session_stamps(maps)
    board_fn = _BOARD_FN.get(rank)
    if board_fn is None:
        raise ValueError(f"unknown rank={rank!r}; want {sorted(_BOARD_FN)}")
    out: list[Sess] = []
    for i, ts in enumerate(stamps):
        exit_ts = _exit_same_hour(ts, stamps, i)
        if exit_ts is None:
            continue
        dt = datetime.fromtimestamp(ts / 1000.0, tz=BJ)
        board = board_fn(maps, ts)
        picks = pick_topn_then_gate(board, maps, ts, exit_ts, deny)
        out.append(
            Sess(
                ts=ts,
                exit_ts=exit_ts,
                bj_hour=dt.hour,
                day=dt.strftime("%Y-%m-%d"),
                picks=picks,
            )
        )
    return out


def _realize(book: OpenBook, lever: float) -> tuple[float, int, int]:
    pnl = 0.0
    n_sl = 0
    for p in book.legs:
        ret, reason = d.apply_sl_ret(p["o"], p["h"], p["l"], p["c"], "sell", SL)
        ret = max(-0.25, min(0.25, ret))
        notional = book.margin_each * lever
        pnl += notional * ret - notional * FEE * 2
        n_sl += int(reason == "sl")
    return pnl, n_sl, len(book.legs)


def simulate_live(
    sessions: list[Sess],
    *,
    eq0: float = EQ0,
    lever: float = LEVER,
    cool: bool = True,
    max_margin_usdt: float = MAX_MARGIN_USDT,
) -> dict:
    """Compound sizing: each entry uses *current* equity, not a fixed 500 book.

    session_budget = min(eq * 0.95 / N_WIN, free*0.90 [, optional max_margin]).
    max_margin_usdt=0 → pure compound (no hard ceiling).
    Stop rule: if equity <= 0 after any settle → clamp to 0, drop remaining books, halt.
    """
    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    blew = False
    blew_day = None
    open_books: list[OpenBook] = []
    sl_hist: list[float] = []  # session sl_frac
    n_trade = 0
    n_skip_cool = 0
    n_skip_empty = 0
    wins = 0
    budgets: list[float] = []
    curve = []

    def _mark_dd() -> None:
        nonlocal peak, min_eq, max_dd
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)

    def _blow(day: str, *, ts: int | None = None, hour: int | None = None, day_pnl: float = 0.0) -> None:
        """Equity <= 0: stop compound sim permanently."""
        nonlocal eq, blew, blew_day, open_books
        blew = True
        blew_day = blew_day or day
        eq = 0.0
        open_books = []  # abandon unreleased books — no further PnL
        if ts is not None:
            curve.append(
                {
                    "ts": ts,
                    "day": day,
                    "hour": hour,
                    "eq": 0.0,
                    "pnl": round(day_pnl, 2),
                    "skip": "blew",
                }
            )

    for s in sessions:
        if blew or eq <= 0:
            _blow(s.day, ts=s.ts, hour=s.bj_hour)
            break

        # 1) settle books due at this board (same-hour reopen) — stop on first blow
        still: list[OpenBook] = []
        day_pnl = 0.0
        blown_now = False
        for book in open_books:
            if book.exit_ts <= s.ts:
                pnl, n_sl, n_legs = _realize(book, lever)
                eq += pnl
                day_pnl += pnl
                sl_hist.append(n_sl / max(n_legs, 1))
                sl_hist = sl_hist[-80:]
                if pnl > 0:
                    wins += 1
                if eq <= 0:
                    _blow(s.day, ts=s.ts, hour=s.bj_hour, day_pnl=day_pnl)
                    blown_now = True
                    break
            else:
                still.append(book)
        if blown_now:
            break
        open_books = still

        _mark_dd()

        # 2) cool
        cool_blocked = False
        cool_rate = None
        if cool and len(sl_hist) >= 5:
            cool_rate = sum(sl_hist[-5:]) / 5.0
            if cool_rate >= COOL_PAST5:
                cool_blocked = True

        if eq < MIN_EQ:
            curve.append(
                {
                    "ts": s.ts,
                    "day": s.day,
                    "hour": s.bj_hour,
                    "eq": round(eq, 2),
                    "pnl": round(day_pnl, 2),
                    "skip": "low_eq",
                }
            )
            continue

        if cool_blocked:
            n_skip_cool += 1
            # Live parity: shadow-track counterfactual SL so cool can roll off
            if s.picks:
                n_sl = 0
                for p in s.picks:
                    _ret, reason = d.apply_sl_ret(p["o"], p["h"], p["l"], p["c"], "sell", SL)
                    n_sl += int(reason == "sl")
                sl_hist.append(n_sl / max(len(s.picks), 1))
                sl_hist = sl_hist[-80:]
            curve.append(
                {
                    "ts": s.ts,
                    "day": s.day,
                    "hour": s.bj_hour,
                    "eq": round(eq, 2),
                    "pnl": round(day_pnl, 2),
                    "skip": "cool",
                    "cool_rate": round(cool_rate or 0, 3),
                }
            )
            continue

        if not s.picks:
            n_skip_empty += 1
            curve.append(
                {
                    "ts": s.ts,
                    "day": s.day,
                    "hour": s.bj_hour,
                    "eq": round(eq, 2),
                    "pnl": round(day_pnl, 2),
                    "n": 0,
                }
            )
            continue

        locked = sum(b.margin_each * len(b.legs) for b in open_books)
        free = max(0.0, eq - locked)
        # compound: scale with live equity — never re-anchor to EQ0
        session_budget = eq * EQUITY_FRAC / float(N_WIN)
        if max_margin_usdt and max_margin_usdt > 0:
            session_budget = min(session_budget, float(max_margin_usdt))
        session_budget = min(session_budget, free * 0.90)
        if session_budget < 1.0:
            curve.append(
                {
                    "ts": s.ts,
                    "day": s.day,
                    "hour": s.bj_hour,
                    "eq": round(eq, 2),
                    "pnl": round(day_pnl, 2),
                    "skip": "no_margin",
                    "locked": round(locked, 2),
                }
            )
            continue

        margin_each = session_budget / len(s.picks)
        budgets.append(session_budget)
        open_books.append(
            OpenBook(
                exit_ts=s.exit_ts,
                day=s.day,
                hour=s.bj_hour,
                margin_each=margin_each,
                legs=list(s.picks),
            )
        )
        n_trade += 1
        curve.append(
            {
                "ts": s.ts,
                "day": s.day,
                "hour": s.bj_hour,
                "eq": round(eq, 2),
                "pnl": round(day_pnl, 2),
                "n": len(s.picks),
                "budget": round(session_budget, 2),
                "margin_each": round(margin_each, 2),
                "locked": round(locked, 2),
            }
        )

    # settle remaining books only if not already blown
    if not blew:
        for book in open_books:
            pnl, n_sl, n_legs = _realize(book, lever)
            eq += pnl
            sl_hist.append(n_sl / max(n_legs, 1))
            if pnl > 0:
                wins += 1
            if eq <= 0:
                _blow(book.day)
                break
            _mark_dd()

    ret_pct = round((eq - eq0) / eq0 * 100.0, 2) if eq0 else 0.0
    return {
        "equity0": eq0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "ret_pct": ret_pct,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "stop_on_eq_le_0": True,
        "win_sess_pct": round(wins / max(n_trade, 1) * 100.0, 1),
        "n_trade_sessions": n_trade,
        "n_skip_cool": n_skip_cool,
        "n_skip_empty": n_skip_empty,
        "compound": True,
        "max_margin_usdt": max_margin_usdt,
        "budget_mean": round(sum(budgets) / len(budgets), 2) if budgets else 0.0,
        "budget_min": round(min(budgets), 2) if budgets else 0.0,
        "budget_max": round(max(budgets), 2) if budgets else 0.0,
        "curve_tail": curve[-6:],
    }


def windowize(sessions: list[Sess], days: int, **kw) -> dict:
    if not sessions:
        return {}
    cut = sessions[-1].ts - days * DAY_MS
    w = [s for s in sessions if s.ts >= cut] or sessions
    r = simulate_live(w, **kw)
    r["range"] = f"{w[0].day}->{w[-1].day}"
    r["n_sessions"] = len(w)
    return r


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    print("loading wide 1H panel…", flush=True)
    panel = load_panel_wide()
    deny = load_deny()
    print(f"insts={len(panel)} deny={len(deny)}", flush=True)

    print("building open24 sessions (live-like rank)…", flush=True)
    sess_live = build_sessions(panel, rank="open24", deny=deny)
    print(
        f"sessions={len(sess_live)} {sess_live[0].day if sess_live else '-'} -> {sess_live[-1].day if sess_live else '-'}",
        flush=True,
    )

    print("building prev-H close sessions (causal old-style)…", flush=True)
    sess_prev = build_sessions(panel, rank="prev_h_close", deny=deny)
    sess_prev_nodeny = build_sessions(panel, rank="prev_h_close", deny=set())

    print("building look-ahead close sessions (old BT)…", flush=True)
    sess_old = build_sessions(panel, rank="close_lookahead", deny=set())  # old often no deny

    report: dict = {
        "live": False,
        "name": "F_live_now_parity_compound",
        "parity": {
            "rank_variants": {
                "open24": "open(H)/open(H-24h) at entry open",
                "prev_h_close": "close(H-1)/close(H-1-24h) — prior hour fully closed",
                "close_lookahead": "close(H)/close(H-24h) — look-ahead (not liveable)",
            },
            "hold": "next same BJ hour ~24h; H00+H01 overlap",
            "pick": "raw Top3 then gates (no walk-down)",
            "deny": True,
            "deny_n": len(deny),
            "cool": f"past5 sl_frac>={COOL_PAST5}",
            "funding": False,
            "funding_note": "no historical funding — filter not applied",
            "sizing": "COMPOUND: current_eq*0.95/2, free-margin cap only; max_margin=0; stop if eq<=0",
            "seed_equity": EQ0,
            "max_margin_usdt": MAX_MARGIN_USDT,
            "compound": True,
            "stop_on_eq_le_0": True,
            "lever": LEVER,
            "sl": SL,
            "fee_rt": FEE * 2,
            "universe_n": len(panel),
        },
        "variants": {},
    }

    def dump(name: str, sessions: list[Sess], *, cool: bool) -> None:
        print(f"\n=== {name} cool={cool} compound max_mgn={MAX_MARGIN_USDT} ===", flush=True)
        print(
            f"{'win':>4} {'eq':>10} {'pnl':>10} {'ret%':>8} {'dd':>6} {'min':>8} "
            f"{'bud~':>8} blew  cool_skip  range",
            flush=True,
        )
        block = {}
        for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
            r = windowize(sessions, n, cool=cool, max_margin_usdt=MAX_MARGIN_USDT)
            block[lab] = r
            print(
                f"{lab:>4} {r.get('equity_end', 0):10.1f} {r.get('pnl', 0):10.1f} "
                f"{r.get('ret_pct', 0):8.1f} {r.get('dd', 0):6.2f} {r.get('min_eq', 0):8.1f} "
                f"{r.get('budget_mean', 0):8.1f} {str(r.get('blew')):5s} "
                f"{r.get('n_skip_cool', 0):5d}  {r.get('range')}",
                flush=True,
            )
        # full continuous compound from first session
        full = simulate_live(sessions, cool=cool, max_margin_usdt=MAX_MARGIN_USDT)
        full["range"] = f"{sessions[0].day}->{sessions[-1].day}" if sessions else ""
        full["n_sessions"] = len(sessions)
        block["full"] = full
        print(
            f"{'full':>4} {full.get('equity_end', 0):10.1f} {full.get('pnl', 0):10.1f} "
            f"{full.get('ret_pct', 0):8.1f} {full.get('dd', 0):6.2f} {full.get('min_eq', 0):8.1f} "
            f"{full.get('budget_mean', 0):8.1f} {str(full.get('blew')):5s} "
            f"{full.get('n_skip_cool', 0):5d}  {full.get('range')}",
            flush=True,
        )
        report["variants"][name] = block

    dump("A_live_now_open24+deny+cool", sess_live, cool=True)
    dump("D_prevH_close+deny+cool", sess_prev, cool=True)
    dump("D2_prevH_close+deny_no_cool", sess_prev, cool=False)
    dump("D3_prevH_close_no_deny_no_cool", sess_prev_nodeny, cool=False)
    dump("C_old_lookahead_close_no_deny_no_cool", sess_old, cool=False)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
