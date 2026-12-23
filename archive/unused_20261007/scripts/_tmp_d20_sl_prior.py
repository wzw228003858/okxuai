# -*- coding: utf-8 -*-
import json
from pathlib import Path

HOUR = 3_600_000
root = Path(r"D:\okxuai\data\candles")
cache: dict = {}


def ch(inst: str, ts: int):
    if inst not in cache:
        p = root / (inst.replace("-", "_") + "_1H.json")
        if not p.exists():
            cache[inst] = {}
            return None
        rows = json.loads(p.read_text(encoding="utf-8"))
        cache[inst] = {int(r[0]): r for r in rows}
    row = cache[inst].get(int(ts))
    if not row:
        return None
    o, c = float(row[1]), float(row[4])
    return None if o <= 0 else c / o - 1


def dump(lab: str) -> None:
    d = json.loads(
        Path(rf"D:\okxuai\runs\bt_flows\F_trades_A_bj01_dld_d20_{lab}.json").read_text(
            encoding="utf-8"
        )
    )
    print("====", lab, "n", len(d))
    sl = [t for t in d if t.get("reason") == "sl"]
    for t in sorted(sl, key=lambda x: x["pnl"])[:8]:
        ht = (int(t["entry_ts"]) // HOUR) * HOUR
        prior = ch(t["inst"], ht - HOUR)
        pc = None if prior is None else round(prior * 100, 2)
        vs = "with" if prior is not None and (
            (t["side"] == "long" and prior > 0) or (t["side"] == "short" and prior < 0)
        ) else ("against" if prior is not None else "na")
        print(
            t["side"],
            t["inst"],
            t["day"],
            "hold",
            round(float(t["hold_h"]), 3),
            "pnl",
            round(t["pnl"], 1),
            "rank",
            t.get("rank_ret"),
            "btc",
            t.get("btc_day_ret"),
            "prior1h%",
            pc,
            vs,
        )


for lab in ("feb26", "mar26", "aug26"):
    dump(lab)
