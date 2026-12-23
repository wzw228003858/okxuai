#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Among winners: how often MAE first? Does TP (e.g. 5%) improve live-parity PnL?

NO look-ahead. Live entry (open24 BJ00/01 same-hour ~24h), SL10%, compound, cool+shadow.
Exit path walked hour-by-hour; if SL+TP same bar → SL first (conservative).
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import diagnose_blow_sl as d  # noqa: E402
import retest_F_live_now as bt  # noqa: E402
import retest_live_hold_hours as hold  # noqa: E402

OUT = ROOT / "runs" / "bt_flows" / "live_tp_mae_study.json"
TXT = ROOT / "runs" / "bt_flows" / "live_tp_mae_study.txt"

TP_LEVELS = (None, 0.03, 0.05, 0.08, 0.10, 0.12, 0.15)
SL = bt.SL  # 0.10


def walk_short(
    maps: dict,
    inst: str,
    ts: int,
    exit_ts: int,
    *,
    sl: float,
    tp: float | None,
) -> tuple[float, str, float, float, int]:
    """Hourly OHLC walk. Returns (short_ret, reason, mae, mfe, done_ts).

    short ret >0 when price down.
    Same-bar SL+TP → SL first (conservative).
    done_ts = bar open when SL/TP hit, else exit_ts.
    """
    m = maps.get(inst) or {}
    if ts not in m:
        return 0.0, "miss", 0.0, 0.0, exit_ts
    o = float(m[ts][1])
    if o <= 0:
        return 0.0, "miss", 0.0, 0.0, exit_ts
    mae = mfe = 0.0
    t = ts
    while t < exit_ts:
        row = m.get(t)
        if row:
            h, l = float(row[2]), float(row[3])
            if h > 0 and l > 0:
                mae = max(mae, (h - o) / o)
                mfe = max(mfe, (o - l) / o)
                if h >= o * (1.0 + sl):
                    return -sl, "sl", mae, mfe, t + bt.HOUR_MS
                if tp is not None and l <= o * (1.0 - tp):
                    return tp, "tp", mae, mfe, t + bt.HOUR_MS
        t += bt.HOUR_MS
    if exit_ts in m:
        c = float(m[exit_ts][1])
    else:
        c = float(m[ts][4])
    if c <= 0:
        return 0.0, "miss", mae, mfe, exit_ts
    eod = (o - c) / o
    return eod, "eod", mae, mfe, exit_ts


def book_done_ts(maps: dict, book: bt.OpenBook, tp: float | None) -> int:
    """Earliest leg exit among SL/TP/EOD — when margin frees."""
    entry_ts = getattr(book, "entry_ts")
    done = book.exit_ts
    for p in book.legs:
        _r, _reason, _a, _m, dts = walk_short(
            maps, p["inst"], entry_ts, book.exit_ts, sl=SL, tp=tp
        )
        done = min(done, dts)
    return done


@dataclass
class LegRec:
    day: str
    inst: str
    ret: float
    reason: str
    mae: float
    mfe: float
    pnl_u: float


def realize_book(
    book: bt.OpenBook,
    maps: dict,
    *,
    tp: float | None,
    lever: float,
) -> tuple[float, int, int, list[LegRec]]:
    entry_ts = getattr(book, "entry_ts", None)
    if entry_ts is None:
        raise RuntimeError("book missing entry_ts")
    pnl = 0.0
    n_sl = 0
    legs_out: list[LegRec] = []
    for p in book.legs:
        ret, reason, mae, mfe, _dts = walk_short(
            maps, p["inst"], entry_ts, book.exit_ts, sl=SL, tp=tp
        )
        ret = max(-0.25, min(0.25, ret))
        notional = book.margin_each * lever
        leg_pnl = notional * ret - notional * bt.FEE * 2
        pnl += leg_pnl
        n_sl += int(reason == "sl")
        legs_out.append(
            LegRec(
                day=book.day,
                inst=p["inst"],
                ret=ret,
                reason=reason,
                mae=mae,
                mfe=mfe,
                pnl_u=leg_pnl,
            )
        )
    return pnl, n_sl, len(book.legs), legs_out


def simulate_tp(
    sessions: list[bt.Sess],
    maps: dict,
    *,
    tp: float | None,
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
    all_legs: list[LegRec] = []
    n_tp = n_sl = n_eod = 0

    def mark_dd() -> None:
        nonlocal peak, min_eq, max_dd
        peak = max(peak, eq)
        min_eq = min(min_eq, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)

    def settle_due(upto_ts: int, day: str) -> bool:
        """Settle books whose earliest SL/TP/EOD done_ts <= upto_ts."""
        nonlocal eq, blew, blew_day, open_books, wins, n_tp, n_sl, n_eod
        still: list[bt.OpenBook] = []
        due = []
        for book in open_books:
            done = getattr(book, "done_ts", None)
            if done is None:
                done = book_done_ts(maps, book, tp)
                setattr(book, "done_ts", done)
            if done <= upto_ts:
                due.append(book)
            else:
                still.append(book)
        for book in sorted(due, key=lambda b: getattr(b, "done_ts", b.exit_ts)):
            pnl, n_sl_b, n_legs, legs = realize_book(book, maps, tp=tp, lever=lever)
            eq += pnl
            for lg in legs:
                all_legs.append(lg)
                if lg.reason == "tp":
                    n_tp += 1
                elif lg.reason == "sl":
                    n_sl += 1
                else:
                    n_eod += 1
            sl_hist.append(n_sl_b / max(n_legs, 1))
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
            pass
        elif cool_blocked:
            n_skip_cool += 1
            if s.picks:
                n_sl_s = 0
                for p in s.picks:
                    _r, reason, _a, _m, _d = walk_short(
                        maps, p["inst"], s.ts, s.exit_ts, sl=SL, tp=None
                    )
                    n_sl_s += int(reason == "sl")
                sl_hist.append(n_sl_s / max(len(s.picks), 1))
                sl_hist[:] = sl_hist[-80:]
        elif not s.picks:
            n_skip_empty += 1
        else:
            locked = sum(b.margin_each * len(b.legs) for b in open_books)
            free = max(0.0, eq - locked)
            budget = min(eq * bt.EQUITY_FRAC / float(bt.N_WIN), free * 0.90)
            if budget >= 1.0:
                margin_each = budget / len(s.picks)
                book = bt.OpenBook(
                    exit_ts=s.exit_ts,
                    day=s.day,
                    hour=s.bj_hour,
                    margin_each=margin_each,
                    legs=list(s.picks),
                )
                setattr(book, "entry_ts", s.ts)
                setattr(book, "done_ts", book_done_ts(maps, book, tp))
                open_books.append(book)
                n_trade += 1

        next_ts = sessions[i + 1].ts if i + 1 < len(sessions) else None
        if next_ts is not None:
            # settle anything completing before next board (incl. early TP/SL)
            if settle_due(next_ts, s.day):
                break
        if blew:
            break

    if not blew:
        # force remaining
        for book in sorted(
            open_books, key=lambda b: getattr(b, "done_ts", b.exit_ts)
        ):
            if settle_due(getattr(book, "done_ts", book.exit_ts), book.day):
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
        "win_sess_pct": round(wins / max(n_trade, 1) * 100.0, 1),
        "n_legs": len(all_legs),
        "n_tp": n_tp,
        "n_sl": n_sl,
        "n_eod": n_eod,
        "legs": all_legs,
        "tp": tp,
    }


def mae_report(legs: list[LegRec]) -> dict:
    """Focus: legs that finished profitable — how deep MAE went."""
    win = [x for x in legs if x.pnl_u > 0]
    lose = [x for x in legs if x.pnl_u <= 0]
    if not win:
        return {"n_win": 0}

    def share(xs: list[LegRec], thr: float) -> float:
        return round(sum(1 for x in xs if x.mae >= thr) / len(xs), 4)

    def pctile(vals: list[float], q: float) -> float:
        if not vals:
            return 0.0
        s = sorted(vals)
        i = int(round((len(s) - 1) * q))
        return round(s[i], 4)

    maes = [x.mae for x in win]
    mfes = [x.mfe for x in win]
    # gave-back: had MFE>=5% but finished with ret < 5% (or loss)
    gave5 = [
        x
        for x in legs
        if x.mfe >= 0.05 and x.ret < 0.05
    ]
    gave5_loss = [x for x in gave5 if x.ret <= 0]

    return {
        "n_win": len(win),
        "n_lose": len(lose),
        "win_mae_med": pctile(maes, 0.5),
        "win_mae_p75": pctile(maes, 0.75),
        "win_mae_p90": pctile(maes, 0.9),
        "win_mae_ge3pct": share(win, 0.03),
        "win_mae_ge5pct": share(win, 0.05),
        "win_mae_ge8pct": share(win, 0.08),
        "win_mfe_med": pctile(mfes, 0.5),
        "n_legs_mfe_ge5_finished_lt5": len(gave5),
        "n_legs_mfe_ge5_finished_loss": len(gave5_loss),
        "gave5_share_of_all": round(len(gave5) / max(len(legs), 1), 4),
    }


def windowize(sessions, maps, days: int, tp: float | None) -> dict:
    cut = sessions[-1].ts - days * bt.DAY_MS
    w = [s for s in sessions if s.ts >= cut] or sessions
    r = simulate_tp(w, maps, tp=tp, cool=True)
    legs = r.pop("legs")
    r["range"] = f"{w[0].day}->{w[-1].day}"
    r["n_sessions"] = len(w)
    r["mae_stats"] = mae_report(legs)
    return r


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    bt.N_WIN = 2
    panel = bt.load_panel_wide()
    deny = bt.load_deny()
    maps = bt._maps(panel)
    print(
        f"TP/MAE study | LIVE samehour | insts={len(panel)} deny={len(deny)}",
        flush=True,
    )
    sess = hold.build_sessions_hold(panel, deny, hold_h=None)

    report: dict = {
        "lookahead": False,
        "entry": "open24 BJ00/01 samehour~24h",
        "sl": SL,
        "sizing": "COMPOUND eq*0.95/2 cool+shadow",
        "same_bar_rule": "SL_before_TP",
        "windows": {},
        "mae_baseline_1y_no_tp": {},
        "tp_compare": {},
    }
    lines = [
        "盈利单回撤(MAE) + 止盈对比 · 无前视现网同点~24h",
        "空单：MAE=逆势上冲；同根K若SL+TP都触→先计SL",
        "",
    ]

    # baseline MAE on 1y no TP
    print("baseline 1y no TP…", flush=True)
    base = windowize(sess, maps, 365, None)
    report["mae_baseline_1y_no_tp"] = base["mae_stats"]
    report["windows"]["1y_no_tp"] = {
        k: v for k, v in base.items() if k != "mae_stats"
    }
    ms = base["mae_stats"]
    lines.append("## 近1年 无止盈 · 盈利腿 MAE")
    lines.append(
        f"  win={ms.get('n_win')} lose={ms.get('n_lose')} "
        f"win_MAE med={ms.get('win_mae_med')} p75={ms.get('win_mae_p75')} "
        f"p90={ms.get('win_mae_p90')}"
    )
    lines.append(
        f"  盈利腿中 MAE≥3%/5%/8%: "
        f"{ms.get('win_mae_ge3pct')}/{ms.get('win_mae_ge5pct')}/{ms.get('win_mae_ge8pct')}"
    )
    lines.append(
        f"  曾浮盈≥5%但收盘<5%: {ms.get('n_legs_mfe_ge5_finished_lt5')} "
        f"(其中收亏 {ms.get('n_legs_mfe_ge5_finished_loss')}) "
        f"占比={ms.get('gave5_share_of_all')}"
    )
    lines.append(
        f"  无TP 1y pnl={base['pnl']} eq={base['equity_end']} dd={base['dd']}%"
    )
    lines.append("")
    print(
        f"  win MAE≥5% share={ms.get('win_mae_ge5pct')} "
        f"gave5={ms.get('n_legs_mfe_ge5_finished_lt5')}",
        flush=True,
    )

    # also 6m for MAE
    base6 = windowize(sess, maps, 180, None)
    report["mae_baseline_6m_no_tp"] = base6["mae_stats"]

    hdr = (
        f"{'tp':>8} {'1m':>10} {'3m':>10} {'6m':>10} {'1y':>10} "
        f"{'1y_dd':>7} {'tp%':>6} {'sl%':>6} blew"
    )
    print(hdr, flush=True)
    lines.append("## 止盈对比（复利）")
    lines.append(hdr)

    for tp in TP_LEVELS:
        label = "none" if tp is None else f"{int(tp * 100)}%"
        block = {}
        for days, lab in ((30, "1m"), (90, "3m"), (180, "6m"), (365, "1y")):
            block[lab] = windowize(sess, maps, days, tp)
        report["tp_compare"][label] = {
            k: {
                "pnl": block[k]["pnl"],
                "equity_end": block[k]["equity_end"],
                "dd": block[k]["dd"],
                "blew": block[k]["blew"],
                "n_tp": block[k]["n_tp"],
                "n_sl": block[k]["n_sl"],
                "n_eod": block[k]["n_eod"],
                "n_legs": block[k]["n_legs"],
                "mae_stats": block[k]["mae_stats"],
            }
            for k in ("1m", "3m", "6m", "1y")
        }
        y = block["1y"]
        tp_share = round(y["n_tp"] / max(y["n_legs"], 1) * 100, 1)
        sl_share = round(y["n_sl"] / max(y["n_legs"], 1) * 100, 1)
        row = (
            f"{label:>8} {block['1m']['pnl']:+10.1f} {block['3m']['pnl']:+10.1f} "
            f"{block['6m']['pnl']:+10.1f} {y['pnl']:+10.1f} "
            f"{y['dd']:7.1f} {tp_share:5.1f}% {sl_share:5.1f}% {y['blew']}"
        )
        print(row, flush=True)
        lines.append(row)

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    TXT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
