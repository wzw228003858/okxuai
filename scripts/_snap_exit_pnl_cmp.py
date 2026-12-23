# -*- coding: utf-8 -*-
"""Summarize live closes vs BT trades for Oct 9/10 H0/H1."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "runs" / "live_board_D.log"
ACC = ROOT / "runs" / "accounts" / "D_wzwzh"
BT_TRADES = ROOT / "runs" / "bt_flows" / "F_trades_day01_d.json"


def parse_live_closes() -> list[dict]:
    rows: list[dict] = []
    # last close resolve / flatten per (day, inst) near h00/h01 sessions
    with LOG.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if not (line.startswith("2026-10-09") or line.startswith("2026-10-10")):
                continue
            ts = line[:19]
            if "close resolve" in line:
                m = re.search(
                    r"close resolve ([\w-]+) -> (\w+)", line
                )
                if m:
                    rows.append(
                        {
                            "ts": ts,
                            "kind": "resolve",
                            "inst": m.group(1).split("-")[0],
                            "reason": m.group(2),
                            "raw": line.strip()[-120:],
                        }
                    )
            if "trail exit (BT parity)" in line:
                m = re.search(r"inst=([\w-]+)", line)
                if m:
                    rows.append(
                        {
                            "ts": ts,
                            "kind": "trail",
                            "inst": m.group(1).split("-")[0],
                            "reason": "trail",
                            "raw": "",
                        }
                    )
            if "flatten reason=" in line:
                m = re.search(
                    r"flatten reason=(\w+) target=\[([^\]]*)\]", line
                )
                if m:
                    coins = re.findall(r"'([\w-]+)'", m.group(2))
                    for c in coins:
                        rows.append(
                            {
                                "ts": ts,
                                "kind": "flatten",
                                "inst": c.split("-")[0],
                                "reason": m.group(1),
                                "raw": "",
                            }
                        )
            if "strategy leg closed on exchange" in line and "session=2026-10-" in line:
                m = re.search(
                    r"closed on exchange ([\w-]+) session=(\S+)", line
                )
                if m:
                    rows.append(
                        {
                            "ts": ts,
                            "kind": "closed",
                            "inst": m.group(1).split("-")[0],
                            "reason": m.group(2),
                            "raw": "",
                        }
                    )
    return rows


def hour_eq() -> None:
    snaps = ACC / "hour_snaps"
    for day in ("2026-10-09", "2026-10-10"):
        print(f"=== live D_wzwzh equity {day}")
        for h in range(0, 8):
            p = snaps / f"{day}T{h:02d}.json"
            if not p.exists():
                continue
            d = json.loads(p.read_text(encoding="utf-8"))
            legs = d.get("open_legs") or d.get("opens") or d.get("positions") or []
            # latest.json style embedded?
            if not legs and isinstance(d.get("state"), dict):
                legs = (d["state"].get("open_legs") or [])
            # hour snap may store under different key
            for k in ("legs", "open", "held"):
                if not legs and isinstance(d.get(k), list):
                    legs = d[k]
            coins = []
            for x in legs:
                if isinstance(x, dict):
                    inst = str(x.get("inst_id") or x.get("inst") or "?")
                    coins.append(inst.split("-")[0])
            eq = d.get("equity")
            print(f"  {h:02d} eq={eq} coins={coins}")


def main() -> None:
    closes = parse_live_closes()
    # focus sessions / bj01 coins
    focus = {
        "NEAR",
        "ALGO",
        "CRV",
        "WLD",
        "MAGIC",
        "STRK",
        "SOXL",
        "CRCL",
        "AAVE",
        "MET",
    }
    print("=== live closes (dedupe last per day+inst+kind)")
    last: dict[tuple, dict] = {}
    for r in closes:
        if r["inst"] not in focus:
            continue
        key = (r["ts"][:10], r["inst"], r["kind"], r["reason"])
        last[key] = r
    # group by day+inst
    by: dict[tuple[str, str], list] = defaultdict(list)
    for r in last.values():
        by[(r["ts"][:10], r["inst"])].append(r)
    for (day, inst), items in sorted(by.items()):
        items = sorted(items, key=lambda x: x["ts"])
        # compact
        bits = [f"{x['ts'][11:16]} {x['kind']}/{x['reason']}" for x in items]
        print(f"  {day} {inst}: {'; '.join(bits)}")

    hour_eq()

    # BT trades from last full-day run may be Oct10 only; read both if saved
    print("=== BT last trades file", BT_TRADES)
    if BT_TRADES.exists():
        trades = json.loads(BT_TRADES.read_text(encoding="utf-8"))
        for t in trades:
            print(
                f"  {t.get('entry_bj')}->{t.get('exit_bj')} {t.get('side')} "
                f"{str(t.get('inst')).split('-')[0]} reason={t.get('reason')} "
                f"px_ret={t.get('px_ret')} pnl={t.get('pnl')}"
            )

    st = json.loads((ACC / "live_board_crush_state.json").read_text(encoding="utf-8"))
    print("=== live session_track open/done")
    for sk, sess in (st.get("session_track") or {}).items():
        for leg in sess.get("legs") or []:
            print(
                f"  {sk} {leg.get('side')} {str(leg.get('inst_id')).split('-')[0]} "
                f"done={leg.get('done')} entry={leg.get('entry')}"
            )


if __name__ == "__main__":
    main()
