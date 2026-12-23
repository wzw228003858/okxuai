#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live-like open24 entry + close-of-H Top3 confirm (causal 'sim look-ahead').

Entry (live-like, no look-ahead):
  rank = open(H)/open(H-24h); fill = open(H); Top3→gate; deny; cool.

At close of entry hour H (causal — bar finished):
  re-rank = close(H)/close(H-24h) raw worst Top3
  if leg still in Top3 → hold to next same BJ hour (~24h)
  else → flatten at close(H) immediately (PnL open→close / SL)

Compound only: eq*0.95/2, max_margin=0, stop eq<=0.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import retest_F_live_now as bt  # noqa: E402
import diagnose_blow_sl as d  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "retest_F_close_confirm.json"
TXT = ROOT / "runs" / "bt_flows" / "retest_F_close_confirm.txt"


def _close_top3(maps, ts: int) -> set[str]:
    board = bt.board_lookahead_close(maps, ts)
    rets = board.get("rets") or {}
    if len(rets) < 8:
        return set()
    return {inst for inst, _ in sorted(rets.items(), key=lambda x: x[1])[: bt.TOP_N]}


def _path_entry_hour_only(maps, inst: str, ts: int):
    m = maps.get(inst) or {}
    if ts not in m:
        return None
    o = float(m[ts][1])
    h = float(m[ts][2])
    l = float(m[ts][3])
    c = float(m[ts][4])
    if o <= 0 or c <= 0:
        return None
    return o, h, l, c


def build_sessions_confirm(panel, deny: set[str]) -> list[bt.Sess]:
    maps = bt._maps(panel)
    stamps = bt._session_stamps(maps)
    out: list[bt.Sess] = []
    for i, ts in enumerate(stamps):
        exit_ts = bt._exit_same_hour(ts, stamps, i)
        if exit_ts is None:
            continue
        dt = __import__("datetime").datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
        board = bt.board_open24(maps, ts)
        base = bt.pick_topn_then_gate(board, maps, ts, exit_ts, deny)
        top3_c = _close_top3(maps, ts)
        picks: list[dict] = []
        for p in base:
            inst = p["inst"]
            if inst in top3_c:
                picks.append({**p, "keep": True})
            else:
                path1 = _path_entry_hour_only(maps, inst, ts)
                if not path1:
                    continue
                o, h, l, c = path1
                picks.append(
                    {
                        "inst": inst,
                        "o": o,
                        "h": h,
                        "l": l,
                        "c": c,
                        "ret": p["ret"],
                        "keep": False,
                    }
                )
        out.append(
            bt.Sess(
                ts=ts,
                exit_ts=exit_ts,
                bj_hour=dt.hour,
                day=dt.strftime("%Y-%m-%d"),
                picks=picks,
            )
        )
    return out


def simulate_confirm(
    sessions: list[bt.Sess],
    *,
    eq0: float = bt.EQ0,
    lever: float = bt.LEVER,
    cool: bool = True,
) -> dict:
    """Like simulate_live, but non-keep legs flatten at entry-hour close (same session)."""
    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    blew = False
    blew_day = None
    open_books: list[bt.OpenBook] = []
    sl_hist: list[float] = []
    n_trade = 0
    n_skip_cool = 0
    n_skip_empty = 0
    n_drop_legs = 0
    n_keep_legs = 0
    wins = 0
    budgets: list[float] = []

    def mark_dd() -> None:
        nonlocal peak, min_eq, max_dd
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)

    for s in sessions:
        if blew or eq <= 0:
            blew = True
            blew_day = blew_day or s.day
            eq = 0.0
            break

        day_pnl = 0.0
        still: list[bt.OpenBook] = []
        stop = False
        for book in open_books:
            if book.exit_ts <= s.ts:
                pnl, n_sl, n_legs = bt._realize(book, lever)
                eq += pnl
                day_pnl += pnl
                sl_hist.append(n_sl / max(n_legs, 1))
                sl_hist = sl_hist[-80:]
                if pnl > 0:
                    wins += 1
                if eq <= 0:
                    blew = True
                    blew_day = blew_day or s.day
                    eq = 0.0
                    open_books = []
                    stop = True
                    break
            else:
                still.append(book)
        if stop:
            break
        open_books = still
        mark_dd()

        cool_blocked = False
        if cool and len(sl_hist) >= 5:
            if sum(sl_hist[-5:]) / 5.0 >= bt.COOL_PAST5:
                cool_blocked = True

        if eq < bt.MIN_EQ:
            continue
        if cool_blocked:
            n_skip_cool += 1
            # Live parity: shadow SL so cool can roll off
            if s.picks:
                n_sl = 0
                for p in s.picks:
                    _ret, reason = d.apply_sl_ret(
                        p["o"], p["h"], p["l"], p["c"], "sell", bt.SL
                    )
                    n_sl += int(reason == "sl")
                sl_hist.append(n_sl / max(len(s.picks), 1))
                sl_hist = sl_hist[-80:]
            continue
        if not s.picks:
            n_skip_empty += 1
            continue

        locked = sum(b.margin_each * len(b.legs) for b in open_books)
        free = max(0.0, eq - locked)
        session_budget = min(eq * bt.EQUITY_FRAC / float(bt.N_WIN), free * 0.90)
        if session_budget < 1.0:
            continue

        margin_each = session_budget / len(s.picks)
        budgets.append(session_budget)
        drops = [p for p in s.picks if not p.get("keep", True)]
        keeps = [p for p in s.picks if p.get("keep", True)]
        n_drop_legs += len(drops)
        n_keep_legs += len(keeps)
        n_trade += 1

        # Immediate flatten at H close for drops (path already open→close of H)
        if drops:
            drop_book = bt.OpenBook(
                exit_ts=s.ts,
                day=s.day,
                hour=s.bj_hour,
                margin_each=margin_each,
                legs=drops,
            )
            pnl, n_sl, n_legs = bt._realize(drop_book, lever)
            eq += pnl
            day_pnl += pnl
            sl_hist.append(n_sl / max(n_legs, 1))
            sl_hist = sl_hist[-80:]
            if pnl > 0:
                wins += 1
            if eq <= 0:
                blew = True
                blew_day = blew_day or s.day
                eq = 0.0
                open_books = []
                break
            mark_dd()

        if keeps:
            open_books.append(
                bt.OpenBook(
                    exit_ts=s.exit_ts,
                    day=s.day,
                    hour=s.bj_hour,
                    margin_each=margin_each,
                    legs=keeps,
                )
            )

    if not blew:
        for book in open_books:
            pnl, n_sl, n_legs = bt._realize(book, lever)
            eq += pnl
            sl_hist.append(n_sl / max(n_legs, 1))
            if pnl > 0:
                wins += 1
            if eq <= 0:
                blew = True
                blew_day = blew_day or book.day
                eq = 0.0
                break
            mark_dd()

    return {
        "equity0": eq0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "ret_pct": round((eq - eq0) / eq0 * 100.0, 2) if eq0 else 0.0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "win_sess_pct": round(wins / max(n_trade, 1) * 100.0, 1),
        "n_trade_sessions": n_trade,
        "n_skip_cool": n_skip_cool,
        "n_skip_empty": n_skip_empty,
        "n_keep_legs": n_keep_legs,
        "n_drop_legs": n_drop_legs,
        "compound": True,
        "budget_mean": round(sum(budgets) / len(budgets), 2) if budgets else 0.0,
    }


def windowize_confirm(sessions: list[bt.Sess], days: int, **kw) -> dict:
    if not sessions:
        return {}
    cut = sessions[-1].ts - days * bt.DAY_MS
    w = [s for s in sessions if s.ts >= cut] or sessions
    r = simulate_confirm(w, **kw)
    r["range"] = f"{w[0].day}->{w[-1].day}"
    r["n_sessions"] = len(w)
    return r


def dump_baseline(name: str, sessions: list[bt.Sess], *, cool: bool) -> dict:
    block = {}
    print(f"\n=== {name} cool={cool} ===", flush=True)
    print(
        f"{'win':>4} {'eq':>10} {'pnl':>10} {'ret%':>8} {'dd':>6} {'min':>8} blew  tr  cool",
        flush=True,
    )
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
        r = bt.windowize(sessions, n, cool=cool)
        block[lab] = r
        print(
            f"{lab:>4} {r.get('equity_end', 0):10.1f} {r.get('pnl', 0):10.1f} "
            f"{r.get('ret_pct', 0):8.1f} {r.get('dd', 0):6.2f} {r.get('min_eq', 0):8.1f} "
            f"{str(r.get('blew')):5s} {r.get('n_trade_sessions', 0):3d} "
            f"{r.get('n_skip_cool', 0):4d}",
            flush=True,
        )
    full = bt.simulate_live(sessions, cool=cool)
    if sessions:
        full["range"] = f"{sessions[0].day}->{sessions[-1].day}"
    block["full"] = full
    print(
        f"{'full':>4} {full.get('equity_end', 0):10.1f} {full.get('pnl', 0):10.1f} "
        f"{full.get('ret_pct', 0):8.1f} {full.get('dd', 0):6.2f} {full.get('min_eq', 0):8.1f} "
        f"{str(full.get('blew')):5s} {full.get('n_trade_sessions', 0):3d} "
        f"{full.get('n_skip_cool', 0):4d}",
        flush=True,
    )
    return block


def dump_confirm(name: str, sessions: list[bt.Sess], *, cool: bool) -> dict:
    block = {}
    print(f"\n=== {name} cool={cool} ===", flush=True)
    print(
        f"{'win':>4} {'eq':>10} {'pnl':>10} {'ret%':>8} {'dd':>6} {'min':>8} blew  tr  cool  keep/drop",
        flush=True,
    )
    for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
        r = windowize_confirm(sessions, n, cool=cool)
        block[lab] = r
        print(
            f"{lab:>4} {r.get('equity_end', 0):10.1f} {r.get('pnl', 0):10.1f} "
            f"{r.get('ret_pct', 0):8.1f} {r.get('dd', 0):6.2f} {r.get('min_eq', 0):8.1f} "
            f"{str(r.get('blew')):5s} {r.get('n_trade_sessions', 0):3d} "
            f"{r.get('n_skip_cool', 0):4d}  {r.get('n_keep_legs', 0)}/{r.get('n_drop_legs', 0)}",
            flush=True,
        )
    full = simulate_confirm(sessions, cool=cool)
    if sessions:
        full["range"] = f"{sessions[0].day}->{sessions[-1].day}"
    block["full"] = full
    print(
        f"{'full':>4} {full.get('equity_end', 0):10.1f} {full.get('pnl', 0):10.1f} "
        f"{full.get('ret_pct', 0):8.1f} {full.get('dd', 0):6.2f} {full.get('min_eq', 0):8.1f} "
        f"{str(full.get('blew')):5s} {full.get('n_trade_sessions', 0):3d} "
        f"{full.get('n_skip_cool', 0):4d}  {full.get('n_keep_legs', 0)}/{full.get('n_drop_legs', 0)}",
        flush=True,
    )
    return block


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    print("COMPOUND ONLY | open24 entry + H-close Top3 confirm", flush=True)
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    print(f"insts={len(panel)} deny={len(deny)}", flush=True)

    print("building A hold-always…", flush=True)
    sess_a = bt.build_sessions(panel, rank="open24", deny=deny)
    print("building X close-confirm…", flush=True)
    sess_x = build_sessions_confirm(panel, deny)

    report = {
        "live": False,
        "sizing": "COMPOUND_ONLY",
        "fixed_500": False,
        "rule": {
            "entry_rank": "open(H)/open(H-24h)",
            "entry_fill": "open(H)",
            "confirm_at": "close(H)",
            "confirm_rank": "close(H)/close(H-24h) raw Top3",
            "if_still_top3": "hold ~24h",
            "if_not_top3": "flatten at close(H)",
            "causal": True,
        },
        "variants": {
            "A_open24_hold24h+deny+cool": dump_baseline(
                "A_open24_hold24h+deny+cool", sess_a, cool=True
            ),
            "X_closeTop3_confirm+deny+cool": dump_confirm(
                "X_closeTop3_confirm+deny+cool", sess_x, cool=True
            ),
            "X_closeTop3_confirm+deny_no_cool": dump_confirm(
                "X_closeTop3_confirm+deny_no_cool", sess_x, cool=False
            ),
        },
    }

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["COMPOUND ONLY — open24 + H-close Top3 confirm", str(report["rule"])]
    for name, block in report["variants"].items():
        lines.append(f"\n## {name}")
        for lab in ("1m", "3m", "6m", "1y", "full"):
            r = block[lab]
            extra = ""
            if "n_keep_legs" in r:
                extra = f" keep/drop={r.get('n_keep_legs')}/{r.get('n_drop_legs')}"
            lines.append(
                f"{lab} eq={r.get('equity_end')} pnl={r.get('pnl')} ret={r.get('ret_pct')}% "
                f"dd={r.get('dd')} blew={r.get('blew')}{extra}"
            )
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}\nwrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
