# -*- coding: utf-8 -*-
"""One-shot: live log vs BT for BJ h0/h1 entries + exits (Oct 13/14)."""
from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
os.environ["BT_TRACK"] = "1m"
os.environ["BT_FINE_BAR"] = ""
os.environ["BT_HOLD_GATE"] = "1m"
os.environ["BT_KEEP_TRADES"] = "1"
os.environ["BT_EARLY_ELIM"] = "0"

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]

import _overnight_ac_opt_loop as ovn  # noqa: E402
from _bt_hour_as_open0 import freeze_path_for_hour, inject_freeze_opens  # noqa: E402
from _live_bt_reconcile_flip05 import BOOK_REC, _full_ac_stack_kwargs  # noqa: E402
from okxuai.f_major_up import apply_spec_to_bt_kwargs, get_spec  # noqa: E402

BJ = timezone(timedelta(hours=8))
LOG = ROOT / "runs" / "live_board_D.log"
REC_D = ROOT / "runs" / BOOK_REC["D"]

DAYS = [x.strip() for x in os.environ.get("CMP_DAYS", "2026-10-14").split(",") if x.strip()]
ENTRY_HOURS = (0, 1)
# run until this hour exclusive for exits
END_H = 6


def _parse_live(day: str) -> dict:
    opens: dict[int, dict[str, dict]] = defaultdict(dict)  # h -> coin -> {side, board, t}
    exits: list[dict] = []
    plans: dict[int, str] = {}
    waves: dict[int, str] = {}
    blags: dict[int, list[str]] = defaultdict(list)
    with LOG.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.startswith(day + " "):
                continue
            hh = int(line[11:13])
            mm = int(line[14:16])
            ts = line[:19]
            body = line.split("] ", 1)[-1].strip() if "] " in line else line.strip()
            if hh in ENTRY_HOURS and mm < 5:
                m = re.match(
                    r"(SHORT|LONG) ([\w-]+) sz=\S+ entry=\S+ \(board=([0-9.]+)\)",
                    body,
                )
                if m:
                    coin = m.group(2).split("-")[0]
                    opens[hh][coin] = {
                        "side": m.group(1).lower(),
                        "board": float(m.group(3)),
                        "t": ts,
                    }
                if "shared entry plan" in body:
                    plans[hh] = body
                if "bj01 wave side=" in body:
                    waves[hh] = body
                if "btc_lag" in body and "skip " in body:
                    blags[hh].append(body)
            # exits any hour after open
            if "trail through floor" in body:
                m = re.search(
                    r"trail through floor → market close (long|short) ([\w-]+)",
                    body,
                )
                if m:
                    exits.append(
                        {
                            "t": ts,
                            "reason": "trail",
                            "side": m.group(1),
                            "coin": m.group(2).split("-")[0],
                        }
                    )
            if "flatten reason=div_exit" in body:
                m = re.search(r"target=\[([^\]]+)\]", body)
                if m:
                    for raw in m.group(1).split(","):
                        inst = raw.strip().strip("'\"")
                        coin = inst.split("-")[0]
                        exits.append(
                            {
                                "t": ts,
                                "reason": "div_exit",
                                "side": "?",
                                "coin": coin,
                            }
                        )
            if "shallow_mae" in body and ("close" in body or "flat" in body):
                m = re.search(r"([\w-]+USDT-SWAP)", body)
                if m:
                    exits.append(
                        {
                            "t": ts,
                            "reason": "shallow_mae",
                            "side": "?",
                            "coin": m.group(1).split("-")[0],
                        }
                    )
            if "close resolve" in body and ("-> SL" in body or "-> TP" in body):
                m = re.search(r"close resolve ([\w-]+) -> (SL|TP)", body)
                if m:
                    exits.append(
                        {
                            "t": ts,
                            "reason": "exch_" + m.group(2).lower(),
                            "side": "?",
                            "coin": m.group(1).split("-")[0],
                        }
                    )
    # dedupe exits: first event per coin+reason cluster (keep first ts)
    seen = set()
    uniq = []
    for e in exits:
        k = (e["coin"], e["reason"], e["t"][:16])  # minute
        if k in seen:
            continue
        seen.add(k)
        uniq.append(e)
    return {
        "opens": {h: dict(v) for h, v in opens.items()},
        "exits": uniq,
        "plans": plans,
        "waves": waves,
        "blags": dict(blags),
    }


def _run_bt(day: str, eq0: float = 250.0) -> dict:
    day0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=BJ)
    keep_ms = int(day0.timestamp() * 1000)
    last_ms = int((day0 + timedelta(hours=END_H)).timestamp() * 1000)
    # fresh worker each day
    ovn._WORKER.clear()
    print(f"\n=== BT {day} 00..{END_H:02d} eq0={eq0} ===", flush=True)
    ovn._init(keep_ms - ovn.bt.DAY_MS, last_ms)
    maps = ovn._WORKER["maps"]
    for h in ENTRY_HOURS:
        hb = day0.replace(hour=h)
        fp = freeze_path_for_hour(hb)
        ts = int(hb.timestamp() * 1000)
        if fp.is_file():
            n = inject_freeze_opens(maps, ts, freeze_path=fp)
            print(f"  inject {fp.name} n={n}", flush=True)
        else:
            print(f"  WARN no freeze {fp.name}", flush=True)
    rec = json.loads(REC_D.read_text(encoding="utf-8"))
    ov = apply_spec_to_bt_kwargs({}, get_spec("off"))
    ov.update(_full_ac_stack_kwargs(rec))
    ov["bj01_entry_hours"] = tuple(ENTRY_HOURS)
    ov["bj01_rev_entry"] = True
    ov["eod_flat"] = False
    ov["keep_trades"] = True
    ov["stop_at_min_eq"] = False
    ov["bj01_log_picks"] = True
    ov["eq0"] = float(eq0)
    end = (day0 + timedelta(days=1)).date().isoformat()
    ovn._win = lambda lab, s=day, e=end: ("h", s, e)  # type: ignore
    job = (f"cmp_{day}", "A", "oct", ov, "1m")
    out = ovn._run_one(job)
    tag, lab = job[0], job[2]
    tp = ROOT / "runs" / "bt_flows" / f"F_trades_{tag}_{lab}.json"
    trades = []
    if tp.is_file():
        trades = json.loads(tp.read_text(encoding="utf-8"))
    elif out.get("trades"):
        trades = list(out.get("trades") or [])
    rows = []
    for t in trades:
        ebj = str(t.get("entry_bj") or "")
        xbj = str(t.get("exit_bj") or "")
        try:
            dt = datetime.strptime(ebj[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ)
            eh = dt.hour
        except Exception:
            eh = -1
        if eh not in ENTRY_HOURS:
            continue
        rows.append(
            {
                "h": eh,
                "side": t.get("side") or "?",
                "coin": str(t.get("inst") or "?").split("-")[0],
                "enter": ebj[:19],
                "exit": xbj[:19],
                "reason": t.get("reason") or "?",
                "pnl": t.get("pnl"),
                "entry_px": t.get("entry_px"),
                "exit_px": t.get("exit_px"),
            }
        )
    picks = []
    for row in out.get("bj01_pick_log") or []:
        if int(row.get("bj_h") or -1) in ENTRY_HOURS:
            picks.append(row)
    return {
        "n_enter": out.get("n_enter"),
        "eq_end": out.get("equity_end"),
        "trades": rows,
        "picks": picks,
        "n_trades_all": len(trades),
        "trades_path": str(tp),
    }


def _dedupe_live_exits_for_opens(live: dict) -> list[dict]:
    open_coins = set()
    for h, d in live["opens"].items():
        open_coins |= set(d)
    # prefer trail/div_exit over exch_*; first meaningful per coin
    prefer = {"trail": 0, "div_exit": 1, "shallow_mae": 2, "exch_sl": 3, "exch_tp": 4}
    by_coin: dict[str, dict] = {}
    for e in live["exits"]:
        if e["coin"] not in open_coins:
            continue
        prev = by_coin.get(e["coin"])
        if prev is None:
            by_coin[e["coin"]] = e
            continue
        # earlier preferred reason wins; if same class keep earlier
        if prefer.get(e["reason"], 9) < prefer.get(prev["reason"], 9):
            by_coin[e["coin"]] = e
        elif e["reason"] == prev["reason"] and e["t"] < prev["t"]:
            by_coin[e["coin"]] = e
    return sorted(by_coin.values(), key=lambda x: x["t"])


def main() -> None:
    print(f"rec={REC_D.name}", flush=True)
    for day in DAYS:
        live = _parse_live(day)
        print(f"\n######## LIVE {day} ########", flush=True)
        for h in ENTRY_HOURS:
            ops = live["opens"].get(h) or {}
            print(f"  h{h:02d} opens: {[(c, v['side'], v['board']) for c, v in ops.items()]}", flush=True)
            if h in live["plans"]:
                print(f"       plan: {live['plans'][h][:120]}", flush=True)
            for b in (live["blags"].get(h) or [])[:3]:
                print(f"       blag: {b[:120]}", flush=True)
        lex = _dedupe_live_exits_for_opens(live)
        print("  exits (h0/h1 coins):", flush=True)
        for e in lex:
            print(f"    {e['t']} {e['reason']:12} {e['coin']}", flush=True)

        bt = _run_bt(day)
        print(f"\n######## BT {day} ########", flush=True)
        print(
            f"  n_enter={bt['n_enter']} eq_end={bt['eq_end']} "
            f"n_trades_all={bt['n_trades_all']} path={bt.get('trades_path')}",
            flush=True,
        )
        for row in bt["picks"]:
            print(
                f"  PICK h={row.get('bj_h')} side={row.get('dominate')} n_cap={row.get('n_cap')}",
                flush=True,
            )
            for p in row.get("post") or []:
                print(f"    {p.get('side')} {p.get('inst')} rr={p.get('rr')}", flush=True)
        print("  trades h0/h1:", flush=True)
        for t in bt["trades"]:
            print(
                f"    h{t['h']:02d} {t['side']:5} {t['coin']:8} "
                f"in={t['enter']} out={t['exit']} {t['reason']} "
                f"px={t.get('entry_px')}->{t.get('exit_px')} pnl={t['pnl']}",
                flush=True,
            )

        # compare sets
        live_set = set()
        for h, d in live["opens"].items():
            for c, v in d.items():
                live_set.add((h, v["side"], c))
        bt_set = {(t["h"], str(t["side"]).lower(), t["coin"]) for t in bt["trades"]}
        # normalize side names
        bt_set2 = set()
        for h, s, c in bt_set:
            s2 = "short" if s in ("short", "s", "-1") else "long" if s in ("long", "l", "1") else s
            bt_set2.add((h, s2, c))
        print("\n  ENTRY SET:", flush=True)
        print(f"    live only: {sorted(live_set - bt_set2)}", flush=True)
        print(f"    bt only:   {sorted(bt_set2 - live_set)}", flush=True)
        print(f"    both:      {sorted(live_set & bt_set2)}", flush=True)

        live_ex = {e["coin"]: e for e in lex}
        bt_ex = {t["coin"]: t for t in bt["trades"]}
        print("  EXIT CMP (by coin):", flush=True)
        for coin in sorted(set(live_ex) | set(bt_ex)):
            le = live_ex.get(coin)
            be = bt_ex.get(coin)
            if le and be:
                ok_r = le["reason"] in str(be["reason"]) or str(be["reason"]) in le["reason"]
                # trail vs trail / div_exit vs div
                lr = le["reason"]
                br = str(be["reason"])
                if lr == "trail" and "trail" in br:
                    ok_r = True
                if lr == "div_exit" and "div" in br:
                    ok_r = True
                print(
                    f"    {coin}: live {le['t'][11:]} {lr} | bt {be['exit'][11:]} {br} "
                    f"{'OK' if ok_r else 'DIFF'}",
                    flush=True,
                )
            elif le:
                print(f"    {coin}: live {le['t'][11:]} {le['reason']} | bt MISSING", flush=True)
            else:
                print(
                    f"    {coin}: live MISSING | bt {be['exit'][11:]} {be['reason']}",
                    flush=True,
                )


if __name__ == "__main__":
    main()
