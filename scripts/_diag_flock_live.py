#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ACC = Path(r"D:/okxuai/runs/accounts/wzwzh")
UNI = Path(r"D:/okxuai/runs/universe_all_usdt_swap.json")


def main() -> int:
    lt = 0
    raw = json.loads(UNI.read_text(encoding="utf-8"))
    items = raw if isinstance(raw, list) else (raw.get("instruments") or raw.get("data") or [])
    for it in items:
        if str(it.get("instId") or "") == "FLOCK-USDT-SWAP":
            lt = int(it.get("listTime") or 0)
            break
    print("FLOCK listTime", lt, datetime.fromtimestamp(lt / 1000, tz=BJ) if lt else None)
    print("age_days_now", (time.time() * 1000 - lt) / 864e5 if lt else None)

    for name in ("live_board_crush_state.json", "live_board_crush_latest.json"):
        p = ACC / name
        if not p.exists():
            print("missing", name)
            continue
        j = json.loads(p.read_text(encoding="utf-8"))
        print("==", name)
        for k in (
            "min_list_age_days",
            "cfg_min_list_age_days",
            "min_list_age",
            "ts_bj",
            "last_action",
        ):
            if k in j:
                print(" ", k, j.get(k))
        # nested cfg
        for nest in ("cfg", "recommend", "live_cfg", "params"):
            if isinstance(j.get(nest), dict):
                for k, v in j[nest].items():
                    if "list" in k.lower() or "age" in k.lower():
                        print(f"  {nest}.{k}", v)
        for leg in j.get("legs") or []:
            if "FLOCK" in str(leg):
                print(" LEG", json.dumps(leg, ensure_ascii=False)[:600])
        closed = j.get("closed_legs") or j.get("closed") or j.get("history_legs") or []
        if isinstance(closed, list):
            for leg in closed:
                if "FLOCK" in str(leg):
                    print(" CLOSED", json.dumps(leg, ensure_ascii=False)[:600])

    # hour snaps: any FLOCK in opened/entries
    snaps = sorted((ACC / "hour_snaps").glob("2026-09-1*.json"))
    print("scanning snaps", len(snaps))
    for f in snaps:
        t = f.read_text(encoding="utf-8")
        if "FLOCK-USDT-SWAP" not in t:
            continue
        j = json.loads(t)
        # look for entry markers
        blob = json.dumps(j, ensure_ascii=False)
        interesting = False
        for key in (
            "opened",
            "entries",
            "new_entries",
            "fills",
            "actions",
            "enter",
            "legs",
            "open_insts",
            "targets",
            "picked",
            "orders",
        ):
            if key in j and "FLOCK" in json.dumps(j[key], ensure_ascii=False):
                print(f.name, "key", key, json.dumps(j[key], ensure_ascii=False)[:400])
                interesting = True
        if not interesting and "FLOCK" in blob:
            # board only?
            if "board" in j and "FLOCK" in json.dumps(j.get("board"), ensure_ascii=False):
                rets = (j.get("board") or {}).get("rets") or {}
                if "FLOCK-USDT-SWAP" in rets:
                    print(f.name, "on_board ret=", rets.get("FLOCK-USDT-SWAP"))
            # positions
            for k, v in j.items():
                if isinstance(v, (dict, list)) and "FLOCK-USDT-SWAP" in json.dumps(v, ensure_ascii=False):
                    if k in ("board_freeze", "board", "rets", "vols", "tickers"):
                        continue
                    print(f.name, "also_in", k)

    # recommend
    rec = json.loads(Path(r"D:/okxuai/runs/recommend_F_sl10.json").read_text(encoding="utf-8"))
    print("recommend min_list_age", rec.get("min_list_age"), rec.get("min_list_age_days"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
