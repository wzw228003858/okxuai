#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild deny_useless_like from 1y+2y+2022now screens (avg<-1%, n>=5, pnl<0)."""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / "runs" / "bt_flows"
DENY = ROOT / "runs" / "deny_useless_like.json"
BJ = timezone(timedelta(hours=8))

SOURCES = [
    ("1y", FLOW / "screen_profitable_coins_1y_compound.json"),
    ("2y", FLOW / "screen_profitable_coins_2y_compound.json"),
    ("2022now", FLOW / "screen_profitable_coins_2022now_compound.json"),
]


def _toxic(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        if (
            float(r.get("avg_ret_pct") or 0) < -1.0
            and int(r.get("n") or 0) >= 5
            and float(r.get("pnl") or 0) < 0
        ):
            out.append(r)
    out.sort(key=lambda x: float(x["avg_ret_pct"]))
    return out


def main() -> int:
    now = datetime.now(BJ).strftime("%Y-%m-%d")
    by: dict[str, dict] = {}
    sources_meta: list[dict] = []
    first_bases: list[str] = []

    for i, (tag, path) in enumerate(SOURCES):
        if not path.exists():
            raise SystemExit(f"missing screen: {path}")
        d = json.loads(path.read_text(encoding="utf-8"))
        toxic = _toxic(list(d.get("all_traded") or []))
        bases = [str(x["base"]) for x in toxic]
        added = [b for b in bases if b not in by]
        for r in toxic:
            b = str(r["base"])
            if b in by:
                continue
            by[b] = {
                "base": b,
                "inst": r["inst"],
                "n": r["n"],
                "win_pct": r["win_pct"],
                "sl_pct": r["sl_pct"],
                "avg_ret_pct": r["avg_ret_pct"],
                "pnl": r["pnl"],
                "src": tag,
            }
        meta: dict = {
            "file": str(path.relative_to(ROOT)).replace("\\", "/"),
            "window": d.get("window"),
            "rules": d.get("rules"),
            "sl_book_margin": d.get("sl_book_margin"),
            "exit_slip_on_sl": d.get("exit_slip_on_sl"),
            "toxic_n": len(toxic),
            "bases": bases,
        }
        if i == 0:
            first_bases = bases
        else:
            meta["bases_added"] = added
        sources_meta.append(meta)

    # Prefer 1y USELESS as ref if present
    ref = None
    d1 = json.loads(SOURCES[0][1].read_text(encoding="utf-8"))
    for r in d1.get("all_traded") or []:
        if str(r.get("base")) == "USELESS":
            ref = {
                "inst": r["inst"],
                "n": r["n"],
                "avg_ret_pct": r["avg_ret_pct"],
                "win_pct": r["win_pct"],
                "sl_pct": r["sl_pct"],
            }
            break

    stats = sorted(by.values(), key=lambda x: float(x["avg_ret_pct"]))
    bases = [x["base"] for x in stats]
    insts = [x["inst"] for x in stats]

    if DENY.exists():
        bak = DENY.with_suffix(DENY.suffix + f".bak_pre_rescreen_{now.replace('-', '')}")
        shutil.copy2(DENY, bak)
        print(f"backup → {bak.name}", flush=True)

    out = {
        "generated": now,
        "updated": now,
        "name": "deny_useless_like",
        "method": (
            "union: last1y + last2y + 2022→now same rule "
            "(avg_ret_pct < -1.0, n>=5, pnl<0); "
            "SL book 50% margin + exit_slip on SL"
        ),
        "sources": sources_meta,
        "rules_note": (
            "BJ00+01 Top3→gate SL10% screen (not identical to live anytime-8slot); "
            "toxic-name prior. deny/|r|≥30% do not occupy TopN (顺延)."
        ),
        "ref": ref,
        "n": len(bases),
        "bases": bases,
        "instruments": insts,
        "stats": [
            {
                "base": x["base"],
                "n": x["n"],
                "win_pct": x["win_pct"],
                "sl_pct": x["sl_pct"],
                "avg_ret_pct": x["avg_ret_pct"],
                "src": x["src"],
            }
            for x in stats
        ],
    }
    DENY.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"deny n={len(bases)}", flush=True)
    print("bases:", " ".join(bases), flush=True)
    print("1y_only:", " ".join(first_bases), flush=True)
    for m in sources_meta[1:]:
        print(f"added_{m['file'].split('/')[-1]}:", " ".join(m.get("bases_added") or []), flush=True)
    print("wrote", DENY, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
