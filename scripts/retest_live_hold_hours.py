#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Live-parity entry × different hold hours — compound compare.

Entry: open24 Top3→gate, deny, cool+shadow, 5x SL10%, eq*0.95/2
Hold: 1H / 2H / 3H / 4H / 6H / 8H / 12H / 24H (exit at open of entry+N)
Baseline: live same-hour ~24h exit (may be 23–25h)

Settlement: books flatten when exit_ts is reached (including between BJ 00/01 sessions).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_now as bt  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_hold_hours_compare.json"
TXT = ROOT / "runs" / "bt_flows" / "live_hold_hours_compare.txt"

HOLD_HOURS = (1, 2, 3, 4, 6, 8, 12, 24)


def build_sessions_hold(
    panel, deny: set[str], *, hold_h: int | None
) -> list[bt.Sess]:
    """hold_h=None → live same-hour exit; else exit at ts + hold_h hours."""
    maps = bt._maps(panel)
    stamps = bt._session_stamps(maps)
    out: list[bt.Sess] = []
    for i, ts in enumerate(stamps):
        if hold_h is None:
            exit_ts = bt._exit_same_hour(ts, stamps, i)
        else:
            exit_ts = ts + hold_h * bt.HOUR_MS
        if exit_ts is None:
            continue
        dt = datetime.fromtimestamp(ts / 1000.0, tz=bt.BJ)
        board = bt.board_open24(maps, ts)
        picks = bt.pick_topn_then_gate(board, maps, ts, exit_ts, deny)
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


def simulate_hold(
    sessions: list[bt.Sess],
    *,
    cool: bool = True,
    eq0: float = bt.EQ0,
    lever: float = bt.LEVER,
) -> dict:
    eq = float(eq0)
    peak = eq
    max_dd = 0.0
    min_eq = eq
    blew = False
    blew_day = None
    open_books: list[bt.OpenBook] = []
    sl_hist: list[float] = []
    n_trade = n_skip_cool = n_skip_empty = wins = 0

    def mark_dd() -> None:
        nonlocal peak, min_eq, max_dd
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)

    def settle_due(upto_ts: int, day: str) -> bool:
        """Realize books with exit_ts <= upto_ts. Return True if blew."""
        nonlocal eq, blew, blew_day, open_books, wins
        still: list[bt.OpenBook] = []
        for book in open_books:
            if book.exit_ts <= upto_ts:
                pnl, n_sl, n_legs = bt._realize(book, lever)
                eq += pnl
                sl_hist.append(n_sl / max(n_legs, 1))
                sl_hist[:] = sl_hist[-80:]
                if pnl > 0:
                    wins += 1
                mark_dd()
                if eq <= 0:
                    blew = True
                    blew_day = blew_day or day
                    eq = 0.0
                    open_books = []
                    return True
            else:
                still.append(book)
        open_books = still
        return False

    for i, s in enumerate(sessions):
        if blew or eq <= 0:
            break
        if settle_due(s.ts, s.day):
            break

        cool_blocked = False
        if cool and len(sl_hist) >= 5:
            if sum(sl_hist[-5:]) / 5.0 >= bt.COOL_PAST5:
                cool_blocked = True

        if eq < bt.MIN_EQ:
            # still settle interim before next session
            pass
        elif cool_blocked:
            n_skip_cool += 1
            if s.picks:
                n_sl = 0
                for p in s.picks:
                    _r, reason = d.apply_sl_ret(
                        p["o"], p["h"], p["l"], p["c"], "sell", bt.SL
                    )
                    n_sl += int(reason == "sl")
                sl_hist.append(n_sl / max(len(s.picks), 1))
                sl_hist[:] = sl_hist[-80:]
        elif not s.picks:
            n_skip_empty += 1
        else:
            locked = sum(b.margin_each * len(b.legs) for b in open_books)
            free = max(0.0, eq - locked)
            budget = min(eq * bt.EQUITY_FRAC / float(bt.N_WIN), free * 0.90)
            if budget >= 1.0:
                margin_each = budget / len(s.picks)
                open_books.append(
                    bt.OpenBook(
                        exit_ts=s.exit_ts,
                        day=s.day,
                        hour=s.bj_hour,
                        margin_each=margin_each,
                        legs=list(s.picks),
                    )
                )
                n_trade += 1

        # settle books that expire before next board session
        next_ts = sessions[i + 1].ts if i + 1 < len(sessions) else None
        if next_ts is not None:
            # any exit in (s.ts, next_ts]
            mid_due = [b for b in open_books if s.ts < b.exit_ts <= next_ts]
            if mid_due:
                # settle in exit time order
                for book in sorted(mid_due, key=lambda b: b.exit_ts):
                    if settle_due(book.exit_ts, book.day):
                        break
        if blew:
            break

    if not blew:
        for book in sorted(open_books, key=lambda b: b.exit_ts):
            if settle_due(book.exit_ts, book.day):
                break

    return {
        "equity0": eq0,
        "equity_end": round(eq, 2),
        "pnl": round(eq - eq0, 2),
        "ret_pct": round((eq - eq0) / eq0 * 100.0, 2) if eq0 else 0.0,
        "dd": round(max_dd, 2),
        "min_eq": round(min_eq, 2),
        "blew": blew,
        "blew_day": blew_day,
        "n_trade_sessions": n_trade,
        "n_skip_cool": n_skip_cool,
        "n_skip_empty": n_skip_empty,
        "win_sess_pct": round(wins / max(n_trade, 1) * 100.0, 1),
        "compound": True,
        "cool_shadow": True,
    }


def windowize(sessions: list[bt.Sess], days: int, **kw) -> dict:
    if not sessions:
        return {}
    cut = sessions[-1].ts - days * bt.DAY_MS
    w = [s for s in sessions if s.ts >= cut] or sessions
    r = simulate_hold(w, **kw)
    r["range"] = f"{w[0].day}->{w[-1].day}"
    r["n_sessions"] = len(w)
    return r


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    print(
        f"LIVE entry × hold hours | COMPOUND cool-shadow | insts={len(panel)} deny={len(deny)}",
        flush=True,
    )

    report = {
        "live": False,
        "sizing": "COMPOUND_ONLY",
        "cool_shadow": True,
        "lookahead": False,
        "entry": "open24 Top3→gate deny BJ00/01",
        "variants": {},
    }

    labels: list[tuple[str, int | None]] = [
        *((f"hold_{h}H", h) for h in HOLD_HOURS),
        ("hold_live_samehour_~24h", None),
    ]

    hdr = (
        f"{'hold':>22} {'1m':>10} {'3m':>10} {'6m':>10} {'1y':>10} "
        f"{'1y_dd':>7} {'1y_tr':>6} blew1y"
    )
    print(hdr, flush=True)
    lines = [
        "现网进场 × 不同持仓时长（复利 + cool影子）",
        "entry=open24 deny cool+shadow 5x SL10%",
        hdr,
    ]

    for name, hold_h in labels:
        print(f"building {name}…", flush=True)
        sess = build_sessions_hold(panel, deny, hold_h=hold_h)
        block = {}
        for n, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
            block[lab] = windowize(sess, n, cool=True)
        report["variants"][name] = {
            "hold_hours": hold_h if hold_h is not None else "same_hour_live",
            **block,
        }
        r1, r3, r6, rY = block["1m"], block["3m"], block["6m"], block["1y"]
        row = (
            f"{name:>22} {r1.get('pnl', 0):+10.1f} {r3.get('pnl', 0):+10.1f} "
            f"{r6.get('pnl', 0):+10.1f} {rY.get('pnl', 0):+10.1f} "
            f"{rY.get('dd', 0):7.1f} {rY.get('n_trade_sessions', 0):6d} "
            f"{rY.get('blew')}"
        )
        print(row, flush=True)
        lines.append(row)
        # detail line for 1y end eq
        lines.append(
            f"  1y eq={rY.get('equity_end')} ret={rY.get('ret_pct')}% "
            f"min={rY.get('min_eq')} cool={rY.get('n_skip_cool')} "
            f"range={rY.get('range')}"
        )

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    print(f"wrote {TXT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
