#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare live Sep2 open legs vs BT: did price hit live TP?"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from okxuai.history import load_stored_candles  # noqa: E402

BJ = timezone(timedelta(hours=8))


def main() -> None:
    acc = sys.argv[1] if len(sys.argv) > 1 else "wl"
    st = json.loads(
        (ROOT / "runs" / "accounts" / acc / "live_board_crush_state.json").read_text(
            encoding="utf-8"
        )
    )
    lat = json.loads(
        (ROOT / "runs" / "accounts" / acc / "live_board_crush_latest.json").read_text(
            encoding="utf-8"
        )
    )
    t0 = int(datetime(2026, 9, 2, tzinfo=BJ).timestamp() * 1000)
    t1 = t0 + 86_400_000

    track = st.get("session_track") or {}
    done = []
    still = []
    for sk, tr in track.items():
        if "2026-09-02" not in sk:
            continue
        for L in tr.get("legs") or []:
            row = (sk, L.get("inst_id"), L.get("entry"), L.get("tp"), L.get("done"))
            (done if L.get("done") else still).append(row)

    print(f"account={acc} equity={lat.get('equity')}")
    print(f"Sep2 track done={len(done)} still_open={len(still)}")
    print("DONE:", done)
    print()
    print("=== 1H path after entry vs live TP (short: need low<=tp) ===")
    for L in st.get("open_legs") or []:
        if "2026-09-02" not in str(L.get("session_key")):
            continue
        inst = L["inst_id"]
        entry = float(L["entry"])
        tp = float(L["tp"])
        ots = int(float(L["opened_ts"]) * 1000)
        rows = load_stored_candles(inst, "1H") or []
        min_lo = None
        hit = False
        hit_ts = None
        for r in rows:
            ts = int(float(r[0]))
            if ts < (ots // 3_600_000) * 3_600_000:
                continue
            if ts >= t1 + 3_600_000:
                break
            lo = float(r[3])
            if min_lo is None or lo < min_lo:
                min_lo = lo
            if lo <= tp and not hit:
                hit = True
                hit_ts = ts
        need = (entry - tp) / entry * 100
        got = (entry - min_lo) / entry * 100 if min_lo else 0
        at = (
            datetime.fromtimestamp(hit_ts / 1000, BJ).strftime("%m-%d %H:%M")
            if hit_ts
            else "-"
        )
        print(
            f"{inst:18} entry={entry:.6g} tp={tp:.6g} need={need:.2f}% "
            f"max_fav={got:.2f}% min_lo={min_lo} HIT_1H={hit} at={at}"
        )

    print()
    print("=== 1m path ZORA / 0G ===")
    for inst in ("ZORA-USDT-SWAP", "0G-USDT-SWAP"):
        L = next((x for x in st["open_legs"] if x["inst_id"] == inst), None)
        if not L:
            print(inst, "not open")
            continue
        entry = float(L["entry"])
        tp = float(L["tp"])
        ots = int(float(L["opened_ts"]) * 1000)
        rows = load_stored_candles(inst, "1m") or []
        min_lo = None
        hit = False
        hit_ts = None
        n = 0
        for r in rows:
            ts = int(float(r[0]))
            if ts < ots:
                continue
            if ts >= t1 + 3_600_000:
                break
            n += 1
            lo = float(r[3])
            if min_lo is None or lo < min_lo:
                min_lo = lo
            if lo <= tp and not hit:
                hit = True
                hit_ts = ts
        at = (
            datetime.fromtimestamp(hit_ts / 1000, BJ).strftime("%m-%d %H:%M")
            if hit_ts
            else "-"
        )
        fav = (entry - min_lo) / entry * 100 if min_lo else 0
        print(
            f"{inst} 1m_bars={n} entry={entry} tp={tp} min_lo={min_lo} "
            f"fav%={fav:.2f} HIT_1m={hit} at={at}"
        )


if __name__ == "__main__":
    main()
