# -*- coding: utf-8 -*-
"""Ablate tighten knobs on aixbt_exit screen hits (no candle rewalk)."""
from __future__ import annotations

import json
from pathlib import Path

FLOW = Path(__file__).resolve().parents[1] / "runs" / "bt_flows"
SRC = FLOW / "F_probe_bj01_aixbt_exit_aaveseed_screen.json"
OUT = FLOW / "F_probe_bj01_aixbt_ablate_tighten.json"


def ok(h: dict, *, dump_min: int = 0, fire_min: int = 0, dump_max: int | None = None) -> bool:
    d = int(h.get("dump_hold_m") or 0)
    f = int(h.get("fire_hold_m") or 0)
    if d < dump_min:
        return False
    if dump_max is not None and d > dump_max:
        return False
    if f < fire_min:
        return False
    return True


def score(hits: list[dict], pred) -> dict:
    kept = [h for h in hits if pred(h)]
    mis = [h for h in kept if h["tag"] == "miskill"]
    sav = [h for h in kept if h["tag"] != "miskill"]
    seed = any(
        h["sym"] == "AIXBT" and str(h["entry_bj"]).startswith("2025-01-11")
        for h in kept
    )
    return {
        "fire": len(kept),
        "miskill": len(mis),
        "saved": len(sav),
        "seed_aixbt": seed,
        "miskill_left": [
            f"{h['lab']} {h['sym']} {h['base_pnl']}" for h in mis
        ],
        "save_sum_pnl": round(sum(float(h["base_pnl"]) for h in sav), 1),
        "mis_sum_pnl": round(sum(float(h["base_pnl"]) for h in mis), 1),
    }


def main() -> None:
    hits = json.loads(SRC.read_text(encoding="utf-8"))["all_hits"]
    print("base", score(hits, lambda h: True))
    print("--- dump/fire gaps ---")
    for tag in ("miskill", "saved_base_loss"):
        rows = [h for h in hits if h["tag"] == tag]
        dumps = [int(h.get("dump_hold_m") or 0) for h in rows]
        fires = [int(h.get("fire_hold_m") or 0) for h in rows]
        dumps.sort()
        fires.sort()
        print(
            f"  {tag}: n={len(rows)} dump p50={dumps[len(dumps)//2] if dumps else '-'} "
            f"[{min(dumps) if dumps else '-'},{max(dumps) if dumps else '-'}] "
            f"fire p50={fires[len(fires)//2] if fires else '-'} "
            f"[{min(fires) if fires else '-'},{max(fires) if fires else '-'}]"
        )

    variants = {
        "dump5": lambda h: ok(h, dump_min=5),
        "dump6": lambda h: ok(h, dump_min=6),
        "dump8": lambda h: ok(h, dump_min=8),
        "fire30": lambda h: ok(h, fire_min=30),
        "fire60": lambda h: ok(h, fire_min=60),
        "fire90": lambda h: ok(h, fire_min=90),
        "dump5_fire60": lambda h: ok(h, dump_min=5, fire_min=60),
        "dump5_fire90": lambda h: ok(h, dump_min=5, fire_min=90),
        "dump6_fire60": lambda h: ok(h, dump_min=6, fire_min=60),
        "dump6_fire90": lambda h: ok(h, dump_min=6, fire_min=90),
        "dump8_fire60": lambda h: ok(h, dump_min=8, fire_min=60),
        "dump8_fire90": lambda h: ok(h, dump_min=8, fire_min=90),
        "dump5_15_fire60": lambda h: ok(h, dump_min=5, dump_max=15, fire_min=60),
        "dump6_15_fire60": lambda h: ok(h, dump_min=6, dump_max=15, fire_min=60),
        "dump8_15_fire60": lambda h: ok(h, dump_min=8, dump_max=15, fire_min=60),
        "dump5_15_fire90": lambda h: ok(h, dump_min=5, dump_max=15, fire_min=90),
        "dump6_15_fire90": lambda h: ok(h, dump_min=6, dump_max=15, fire_min=90),
        "dump8_15_fire90": lambda h: ok(h, dump_min=8, dump_max=15, fire_min=90),
    }
    abl = {k: score(hits, pred) for k, pred in variants.items()}
    # prefer miskill=0, then max saved, then seed kept
    ranked = sorted(
        abl.items(),
        key=lambda kv: (
            kv[1]["miskill"],
            -kv[1]["saved"],
            -int(kv[1]["seed_aixbt"]),
            -kv[1]["fire"],
        ),
    )
    print("--- ablation (best first: miskill↑ saved↓) ---")
    for k, v in ranked:
        print(
            f"  {k:20} fire={v['fire']:2} mis={v['miskill']} sav={v['saved']:2} "
            f"seed={v['seed_aixbt']} savePnL={v['save_sum_pnl']} misPnL={v['mis_sum_pnl']}"
        )
    out = {
        "note": "aixbt_exit tighten ablation on loose screen hits",
        "base": score(hits, lambda h: True),
        "ablation": abl,
        "best_zero_miskill": next(
            ({"name": k, **v} for k, v in ranked if v["miskill"] == 0),
            None,
        ),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"-> {OUT.name}")
    if out["best_zero_miskill"]:
        b = out["best_zero_miskill"]
        print(
            f"BEST miskill0: {b['name']} fire={b['fire']} saved={b['saved']} "
            f"seed={b['seed_aixbt']}"
        )


if __name__ == "__main__":
    main()
