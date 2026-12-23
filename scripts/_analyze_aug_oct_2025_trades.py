#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Attribute Aug-Oct 2025 6slot losses: meme vs dump-size vs bounce."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TR = json.loads((ROOT / "runs" / "bt_flows" / "aug_oct_2025_trades.json").read_text(encoding="utf-8"))["trades"]

MEME = {
    "PEPE", "BONK", "SHIB", "DOGE", "FLOKI", "MEME", "BOME", "NEIRO", "HMSTR",
    "SATS", "PENGU", "PUMP", "MEW", "TURBO", "NOT", "PEOPLE", "WIF", "BRETT",
    "POPCAT", "PNUT", "GOAT", "ACT", "TRUMP", "MELANIA", "FARTCOIN", "MOODENG",
    "DOGS", "MOG", "TOSHI", "APU", "PONKE", "SLERF", "MYRO", "WEN", "LADYS",
    "AIDOGE", "SNEK", "HIPPO", "CHILLGUY", "NPC", "MICHI", "BABYDOGE",
    "1000SATS", "1000PEPE", "1000SHIB", "1000BONK", "RATS", "BAN", "FWOG",
    "LUCE", "DOOD", "BROCCOLI", "USELESS", "SPX", "GIGA", "HIPPO", "MOG",
    "NEIROETH", "MOTHER", "SUNDOG", "RETARDIO", "VINE", "FWOG",
}


def base(inst: str) -> str:
    return inst.split("-")[0]


def is_meme(inst: str) -> bool:
    b = base(inst)
    if b in MEME:
        return True
    if b.startswith("1000") and b[4:] in MEME:
        return True
    return False


def buck(rr: float) -> str:
    a = abs(rr)
    if a < 0.05:
        return "3-5%"
    if a < 0.08:
        return "5-8%"
    if a < 0.12:
        return "8-12%"
    if a < 0.20:
        return "12-20%"
    return "20-30%"


def main() -> None:
    tr = TR
    print(f"n={len(tr)} pnl={sum(x['pnl'] for x in tr):+.2f}")
    by_r: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    for x in tr:
        by_r[x["reason"]]["n"] += 1
        by_r[x["reason"]]["pnl"] += x["pnl"]
    print("REASON")
    for k, v in sorted(by_r.items(), key=lambda kv: kv[1]["pnl"]):
        print(f"  {k:8s} n={v['n']:4d} pnl={v['pnl']:+8.1f} avg={v['pnl']/v['n']:+.2f}")

    print("RANK_RET bucket (entry 24h loser ret)")
    bk: dict[str, dict] = defaultdict(lambda: {"n": 0, "pnl": 0.0, "sl": 0, "tp": 0, "mh": 0})
    for x in tr:
        k = buck(x["rank_ret"])
        bk[k]["n"] += 1
        bk[k]["pnl"] += x["pnl"]
        if x["reason"] == "sl":
            bk[k]["sl"] += 1
        elif x["reason"] == "tp":
            bk[k]["tp"] += 1
        else:
            bk[k]["mh"] += 1
    for k in ("3-5%", "5-8%", "8-12%", "12-20%", "20-30%"):
        v = bk[k]
        n = max(v["n"], 1)
        print(
            f"  {k:7s} n={v['n']:4d} pnl={v['pnl']:+8.1f} avg={v['pnl']/n:+.2f} "
            f"sl_rate={v['sl']/n:.1%} tp={v['tp']} sl={v['sl']} mh={v['mh']}"
        )

    print("MEME vs other")
    for name, flag in (("meme", True), ("non_meme", False)):
        xs = [x for x in tr if is_meme(x["inst"]) is flag]
        sl = sum(1 for x in xs if x["reason"] == "sl")
        n = max(len(xs), 1)
        print(
            f"  {name:9s} n={len(xs):4d} pnl={sum(x['pnl'] for x in xs):+8.1f} "
            f"sl_rate={sl/n:.1%} uniq={len({x['inst'] for x in xs})}"
        )

    inst: dict[str, dict] = defaultdict(
        lambda: {"n": 0, "pnl": 0.0, "sl": 0, "tp": 0, "mh": 0, "meme": False}
    )
    for x in tr:
        s = inst[x["inst"]]
        s["n"] += 1
        s["pnl"] += x["pnl"]
        s["meme"] = is_meme(x["inst"])
        if x["reason"] == "sl":
            s["sl"] += 1
        elif x["reason"] == "tp":
            s["tp"] += 1
        else:
            s["mh"] += 1
    print("WORST 15 INST")
    for iid, s in sorted(inst.items(), key=lambda kv: kv[1]["pnl"])[:15]:
        print(
            f"  {iid:22s} n={s['n']:3d} pnl={s['pnl']:+7.1f} "
            f"sl={s['sl']:2d} tp={s['tp']:2d} mh={s['mh']:2d} meme={s['meme']}"
        )
    print("BEST 8 INST")
    for iid, s in sorted(inst.items(), key=lambda kv: -kv[1]["pnl"])[:8]:
        print(
            f"  {iid:22s} n={s['n']:3d} pnl={s['pnl']:+7.1f} sl={s['sl']:2d} tp={s['tp']:2d}"
        )

    print("SL pnl by dump size")
    for k in ("3-5%", "5-8%", "8-12%", "12-20%", "20-30%"):
        xs = [x for x in tr if buck(x["rank_ret"]) == k and x["reason"] == "sl"]
        print(f"  {k} sl_n={len(xs):3d} sl_pnl={sum(x['pnl'] for x in xs):+.1f}")

    mh = [x for x in tr if x["reason"] == "maxhold"]
    print(
        "MAXHOLD",
        len(mh),
        "pnl",
        round(sum(x["pnl"] for x in mh), 1),
        "avg_rank",
        round(sum(x["rank_ret"] for x in mh) / max(len(mh), 1), 4),
        "avg_px_ret",
        round(sum(x["px_ret"] for x in mh) / max(len(mh), 1), 4),
    )
    absr = sorted(abs(x["rank_ret"]) for x in tr)
    print(
        "avg |rank_ret|",
        round(sum(absr) / len(absr), 4),
        "p50",
        round(absr[len(absr) // 2], 4),
        "p90",
        round(absr[int(len(absr) * 0.9)], 4),
    )

    print("MONTH")
    m: dict[str, dict] = defaultdict(lambda: defaultdict(lambda: {"n": 0, "pnl": 0.0}))
    for x in tr:
        mo = x["day"][:7]
        m[mo][x["reason"]]["n"] += 1
        m[mo][x["reason"]]["pnl"] += x["pnl"]
    for mo in sorted(m):
        tot = sum(v["pnl"] for v in m[mo].values())
        bits = " ".join(
            f"{r} n={m[mo][r]['n']} {m[mo][r]['pnl']:+.0f}"
            for r in ("tp", "sl", "maxhold")
            if r in m[mo]
        )
        print(f"  {mo} tot={tot:+.1f} {bits}")

    print("pnl skip_meme", round(sum(x["pnl"] for x in tr if not is_meme(x["inst"])), 1))
    print("meme_pnl", round(sum(x["pnl"] for x in tr if is_meme(x["inst"])), 1))
    print("pnl skip |rank|<5%", round(sum(x["pnl"] for x in tr if abs(x["rank_ret"]) >= 0.05), 1))
    print("small 3-5% pnl", round(sum(x["pnl"] for x in tr if abs(x["rank_ret"]) < 0.05), 1))
    print("pnl skip |rank|<8%", round(sum(x["pnl"] for x in tr if abs(x["rank_ret"]) >= 0.08), 1))
    # bounce = SL after already dumped >=8%
    bounce = [x for x in tr if x["reason"] == "sl" and abs(x["rank_ret"]) >= 0.08]
    print(
        "SL after dump>=8% n",
        len(bounce),
        "pnl",
        round(sum(x["pnl"] for x in bounce), 1),
        "share_of_sl_pnl",
        round(sum(x["pnl"] for x in bounce) / by_r["sl"]["pnl"] * 100, 1)
        if by_r["sl"]["pnl"]
        else 0,
    )
    # unique inst count
    print("uniq inst", len(inst), "meme uniq", sum(1 for s in inst.values() if s["meme"]))


if __name__ == "__main__":
    main()
