# -*- coding: utf-8 -*-
import json
from pathlib import Path

hits = json.loads(
    Path("runs/bt_flows/F_probe_bj01_aixbt_exit_aaveseed_screen.json").read_text(
        encoding="utf-8"
    )
)["all_hits"]


def sc(pred):
    k = [h for h in hits if pred(h)]
    mis = [h for h in k if h["tag"] == "miskill"]
    sav = [h for h in k if h["tag"] != "miskill"]
    seed = any(
        h["sym"] == "AIXBT" and str(h["entry_bj"]).startswith("2025-01-11")
        for h in k
    )
    left = [
        f"{h['lab']} {h['sym']} {h['base_pnl']} d={h.get('dump_hold_m')} f={h.get('fire_hold_m')}"
        for h in mis
    ]
    return len(k), len(mis), len(sav), seed, left


def pred(h, dmin=0, fmin=0, fmax=9999, dmax=99):
    d = int(h.get("dump_hold_m") or 0)
    f = int(h.get("fire_hold_m") or 0)
    return dmin <= d <= dmax and fmin <= f <= fmax


cands = [
    ("d5_f60_120", dict(dmin=5, fmin=60, fmax=120)),
    ("d5_f60_150", dict(dmin=5, fmin=60, fmax=150)),
    ("d5_f60_180", dict(dmin=5, fmin=60, fmax=180)),
    ("d6_f60_120", dict(dmin=6, fmin=60, fmax=120)),
    ("d8_f60_120", dict(dmin=8, fmin=60, fmax=120)),
    ("d8_f60_150", dict(dmin=8, fmin=60, fmax=150)),
    ("d5_f80_120", dict(dmin=5, fmin=80, fmax=120)),
    ("d8_f80_120", dict(dmin=8, fmin=80, fmax=120)),
    ("d5_f60", dict(dmin=5, fmin=60)),
    ("d8_f60", dict(dmin=8, fmin=60)),
    ("d8_f85_120", dict(dmin=8, fmin=85, fmax=120)),
    ("d5_15_f60_120", dict(dmin=5, dmax=15, fmin=60, fmax=120)),
    ("d6_15_f60_120", dict(dmin=6, dmax=15, fmin=60, fmax=120)),
    ("d8_15_f60_120", dict(dmin=8, dmax=15, fmin=60, fmax=120)),
]
for name, kw in cands:
    fire, mis, sav, seed, left = sc(lambda h, kw=kw: pred(h, **kw))
    print(f"{name:16} fire={fire:2} mis={mis} sav={sav:2} seed={seed} {left}")

for h in hits:
    if h["sym"] == "AIXBT" and "2025-01-11" in str(h["entry_bj"]):
        print("SEED", {k: h[k] for k in ("dump_hold_m", "fire_hold_m", "base_pnl", "tag", "px_rc_pct", "peak_fav_pct")})
