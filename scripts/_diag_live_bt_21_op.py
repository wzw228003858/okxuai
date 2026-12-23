# -*- coding: utf-8 -*-
"""Why live 21:00 kept FIL only vs BT OP+FIL."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

from okxuai.f_bj01_thin import (  # noqa: E402
    apply_skip_mild_thin,
    audit_thin_vol_cut,
    _vol_cut,
)
from okxuai.f_major_up.dominate import freeze_board_side  # noqa: E402

fr = json.loads(
    (ROOT / "runs/board_freeze_cache/2026-10-10T21_1h.json").read_text(encoding="utf-8")
)
rec = json.loads(
    (ROOT / "runs/recommend_F_D_bj01_ps60_h1div.json").read_text(encoding="utf-8")
)
rets = {str(k): float(v) for k, v in (fr.get("rets") or {}).items()}
vols = {str(k): float(v) for k, v in (fr.get("vols") or {}).items()}
min_abs = float(rec.get("bj01_min_abs_ret") or 0.02)
dom_ratio = float(rec.get("bj01_dom_amp_ratio") or 2.0)
mild_ar = float(rec.get("bj01_thin_mild_ar") or rec.get("thin_mild_ar") or 0.10)
vol_pct = float(rec.get("bj01_thin_vol_pct") or 0.5)
n_cap = 3

# Row: (score, side, inst, rr, o, h, l, vol)
rows = []
for inst, rr in rets.items():
    vol = float(vols.get(inst) or 0)
    if abs(rr) < min_abs - 1e-15:
        continue
    side = "long" if rr > 0 else "short"
    score = abs(rr)
    rows.append((score, side, inst, rr, 0.0, 0.0, 0.0, vol))

pool_l = sorted([r for r in rows if r[1] == "long"], key=lambda r: -r[0])
pool_s = sorted([r for r in rows if r[1] == "short"], key=lambda r: -r[0])
print(f"after min_abs={min_abs}: pool_l={len(pool_l)} pool_s={len(pool_s)}")
print("pool_s:", [(r[2], f"{r[3]:+.4f}", f"{r[7]:,.0f}") for r in pool_s[:12]])
print("pool_l:", [(r[2], f"{r[3]:+.4f}", f"{r[7]:,.0f}") for r in pool_l[:8]])

top_l, top_s = pool_l[:n_cap], pool_s[:n_cap]
amp_l = sum(abs(float(r[3])) for r in top_l)
amp_s = sum(abs(float(r[3])) for r in top_s)
side = freeze_board_side(
    len(top_l), amp_l, len(top_s), amp_s, amp_ratio=dom_ratio
)
print(f"dominate={side} amp_l={amp_l:.4f} amp_s={amp_s:.4f}")
print("top_s picks:", [r[2] for r in top_s])

# Live log: pool_l=0 pool_s=4 — apply extra gates that shrink shorts to 4
# Common: skip_dd_6h on |open-Nh| path needs OHLC; approximate with |rr| as proxy no.
# Instead: report freeze-only univ sizes matching live (4) vs BT (5).

univ_all = pool_l + pool_s
print(f"univ_all={len(univ_all)} (live said 4, BT said 5)")

# Shrink hypothesis: live drops names with vol=0 or missing px
univ_live_like = [r for r in univ_all if float(r[7] or 0) > 0]
print(f"univ vol>0: {len(univ_live_like)}")

# If live pool_s=4 only — which 4?
# From live wave: short amp 0.1328 for top3? 0.0547+0.0469+0.0400=0.1416 MAGIC excluded?
# MAGIC -0.3257 alone is huge — would dominate short board.
# Unless MAGIC filtered (deny/cool/dd6/blag/turn).
focus = ["MAGIC-USDT-SWAP", "XDP-USDT-SWAP", "CAP-USDT-SWAP", "MINA-USDT-SWAP",
         "OP-USDT-SWAP", "WLD-USDT-SWAP", "FIL-USDT-SWAP"]
print("--- focus ---")
for inst in focus:
    rr = rets.get(inst)
    vol = vols.get(inst)
    print(f"  {inst:18} rr={rr} vol={vol}")

picks = list(top_s)
bugs = audit_thin_vol_cut(picks, univ_all, vol_pct=vol_pct, n_cap=n_cap)
print("audit univ_all:", bugs)
cut = _vol_cut(univ_all, vol_pct)
print(f"vol_cut univ_all pct={vol_pct}: {cut}")

# Live-like univ size 4: take top4 shorts by |rr| as pool_s only (pool_l=0)
live_pool_s = pool_s[:4]
live_univ = live_pool_s
live_picks = live_pool_s[:n_cap]
bugs4 = audit_thin_vol_cut(live_picks, live_univ, vol_pct=vol_pct, n_cap=n_cap)
print("audit live-like n_univ=4:", bugs4)
cut4 = _vol_cut(live_univ, vol_pct)
print(f"vol_cut n_univ=4: {cut4}")
for r in live_picks:
    thin = float(r[7] or 0) <= (cut4 or 0) + 1e-12
    mild = abs(float(r[3])) < mild_ar
    print(f"  pick {r[2]:18} vol={r[7]:,.0f} |rr|={abs(r[3]):.4f} thin={thin} mild={mild} drop={thin and mild}")

kept, n_skip = apply_skip_mild_thin(
    live_picks,
    pool_l=[],
    pool_s=live_pool_s,
    n_cap=n_cap,
    open_insts=[],
    dominate_side="short",
    pad_other=True,
    vol_pct=vol_pct,
    mild_ar=mild_ar,
)
print(f"mild_thin live-like: n_skip={n_skip} kept={[r[2] for r in kept]}")

# BT-like univ=5: top5 shorts
bt_pool_s = pool_s[:5]
bt_univ = bt_pool_s
bt_picks = bt_pool_s[:n_cap]
bugs5 = audit_thin_vol_cut(bt_picks, bt_univ, vol_pct=vol_pct, n_cap=n_cap)
print("audit BT-like n_univ=5:", bugs5)
cut5 = _vol_cut(bt_univ, vol_pct)
print(f"vol_cut n_univ=5: {cut5}")
kept5, n_skip5 = apply_skip_mild_thin(
    bt_picks,
    pool_l=[],
    pool_s=bt_pool_s,
    n_cap=n_cap,
    open_insts=[],
    dominate_side="short",
    pad_other=True,
    vol_pct=vol_pct,
    mild_ar=mild_ar,
)
print(f"mild_thin BT-like: n_skip={n_skip5} kept={[r[2] for r in kept5]}")

# Full pool_s (all min_abs shorts) as univ — correct cut
kept_full, n_skip_f = apply_skip_mild_thin(
    top_s,
    pool_l=pool_l,
    pool_s=pool_s,
    n_cap=n_cap,
    open_insts=[],
    dominate_side="short",
    pad_other=True,
    vol_pct=vol_pct,
    mild_ar=mild_ar,
)
print(
    f"mild_thin full pools l={len(pool_l)} s={len(pool_s)}: "
    f"n_skip={n_skip_f} kept={[r[2] for r in kept_full]}"
)
print(f"vol_cut full: {_vol_cut(pool_l+pool_s, vol_pct)}")
