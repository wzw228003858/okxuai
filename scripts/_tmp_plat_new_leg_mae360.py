# -*- coding: utf-8 -*-
"""mae@360 for NEW plat4 legs vs seed."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["BT_SKIP_UNIVERSE_SYNC"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src")]
from bt_intrabar import IntraBarResolver  # noqa: E402

FLOW = ROOT / "runs" / "bt_flows"
TAG = "A_bj01_sm_slv06_dood"
MIN, HOUR = 60_000, 3_600_000

# NEW from plat4 vs v2 — fill after reading variant file
d = json.loads((FLOW / "F_probe_bj01_plat_exit_variants.json").read_text(encoding="utf-8"))
v2 = {(h["lab"], h["inst"]) for h in d["variants"]["v2_m4r3"]["hits"]}
new = [h for h in d["variants"]["plat4_m4r3"]["hits"] if (h["lab"], h["inst"]) not in v2]
print("NEW legs", [(h["lab"], h["inst"], h["delta"]) for h in new])


def ts_ms(tr, k):
    v = float(tr[k])
    return int(v * 1000) if v < 1e12 else int(v)


def mae360(ib, lab, inst_short):
    trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
    # match by short name + long + appear in new entry via fire hold proximity — use first long match with same delta context
    # Better: match from hits file — need entry. Reload hits with entry from screen style.
    # Find by scanning trades that fire under plat4... use inst full
    inst = f"{inst_short}-USDT-SWAP"
    cands = [t for t in trades if t.get("inst") == inst and t.get("side") == "long"]
    # pick loser-ish matching base_pnl from hit
    return cands


ib = IntraBarResolver(offline=False, http_workers=4)
ib.drop_cache_daily = False

for h in new:
    lab, sym = h["lab"], h["inst"]
    trades = json.loads((FLOW / f"F_trades_{TAG}_{lab}.json").read_text(encoding="utf-8"))
    inst = f"{sym}-USDT-SWAP"
    # match base_pnl
    tr = None
    for t in trades:
        if t.get("inst") != inst or t.get("side") != "long":
            continue
        if abs(float(t.get("pnl") or 0) - float(h["base_pnl"])) < 0.05:
            tr = t
            break
    if tr is None:
        print(lab, sym, "NO MATCH")
        continue
    ets, xts = ts_ms(tr, "entry_ts"), ts_ms(tr, "exit_ts")
    entry = float(tr["entry_px"])
    peak = mae = 0.0
    peak_m = None
    t0m = (ets // MIN) * MIN
    at360 = None
    for href in range((ets // HOUR) * HOUR, (xts // HOUR) * HOUR + HOUR, HOUR):
        for r in ib._hour_rows(inst, "1m", int(href), fetch=True) or []:
            try:
                t = int(float(r[0]))
                o, hi, lo, c = map(float, r[1:5])
            except Exception:
                continue
            if t + 59_999 < ets or t > xts:
                continue
            if hi <= 0 or lo <= 0:
                continue
            fav = (hi - entry) / entry
            adv = (entry - lo) / entry
            hold = (t - t0m) // MIN + 1
            if fav > peak:
                peak = fav
                peak_m = hold
            if adv > mae:
                mae = adv
            if hold == 360:
                at360 = mae
    print(
        f"{lab} {sym}: peak={peak*100:.2f}%@{peak_m} mae360={None if at360 is None else round(at360*100,2)} "
        f"final_mae={mae*100:.2f} d={h['delta']:+.1f} reason={h['base_reason']}"
    )
