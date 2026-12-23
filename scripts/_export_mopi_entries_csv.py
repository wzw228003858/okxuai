#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Export mopi BT entries + full trade log to CSV."""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BJ = timezone(timedelta(hours=8))
SRC = ROOT / "runs" / "bt_mopi_v33_20260901_09.json"
OUT_ENTRIES = ROOT / "runs" / "bt_mopi_v33_20260901_09_entries.csv"
OUT_TRADES = ROOT / "runs" / "bt_mopi_v33_20260901_09_trades.csv"


def bj(ts_ms: int) -> str:
    return (
        datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
        .astimezone(BJ)
        .strftime("%Y-%m-%d %H:%M:%S")
    )


def main() -> None:
    raw = json.loads(SRC.read_text(encoding="utf-8"))
    trades = raw.get("trades") or []
    entries = [t for t in trades if t.get("kind") == "entry"]

    # Match exits greedily: for each entry, consume later tp1/tp2/sl/flat
    # on same inst+side until closed notional covers the entry.
    used: set[int] = set()  # id(trade) already assigned
    rows: list[dict] = []
    for e in entries:
        ts = int(e["ts"])
        inst = e["inst_id"]
        side = e["side"]
        notion = float(e["notional"])
        closed = 0.0
        exit_parts: list[str] = []
        end_ts = ""
        end_kind = ""
        pnl = -float(e.get("fee") or 0)
        for t in trades:
            if id(t) in used:
                continue
            if int(t["ts"]) < ts:
                continue
            if t.get("inst_id") != inst or t.get("side") != side:
                continue
            kind = t.get("kind")
            if kind not in ("tp1", "tp2", "sl", "flat"):
                continue
            if closed >= notion * 0.99:
                break
            used.add(id(t))
            exit_parts.append(
                f"{kind}@{bj(int(t['ts']))} px={float(t['px']):.8g} "
                f"n={float(t['notional']):.4f} pnl={float(t['pnl']):.4f}"
            )
            closed += float(t["notional"])
            pnl += float(t["pnl"]) - float(t.get("fee") or 0)
            end_ts = bj(int(t["ts"]))
            end_kind = str(kind)
        rows.append(
            {
                "entry_bj": bj(ts),
                "entry_ts_ms": ts,
                "inst_id": inst,
                "side": side,
                "level": e.get("note") or "",
                "entry_px": e["px"],
                "notional": round(notion, 4),
                "entry_fee": e.get("fee"),
                "exit_bj": end_ts,
                "exit_kind": end_kind,
                "pnl_net": round(pnl, 4),
                "exits": " | ".join(exit_parts),
            }
        )

    with OUT_ENTRIES.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else [])
        if rows:
            w.writeheader()
            w.writerows(rows)

    fields = [
        "bj_time",
        "ts_ms",
        "kind",
        "inst_id",
        "side",
        "px",
        "notional",
        "pnl",
        "fee",
        "note",
    ]
    with OUT_TRADES.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for t in trades:
            w.writerow(
                {
                    "bj_time": bj(int(t["ts"])),
                    "ts_ms": t["ts"],
                    "kind": t["kind"],
                    "inst_id": t["inst_id"],
                    "side": t["side"],
                    "px": t["px"],
                    "notional": t["notional"],
                    "pnl": t["pnl"],
                    "fee": t["fee"],
                    "note": t.get("note") or "",
                }
            )

    print(f"entries={len(rows)} -> {OUT_ENTRIES}")
    print(f"trades={len(trades)} -> {OUT_TRADES}")


if __name__ == "__main__":
    main()
