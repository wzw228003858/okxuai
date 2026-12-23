# -*- coding: utf-8 -*-
import json
from collections import Counter
from pathlib import Path

d = json.loads(Path("runs/bt_flows/F_probe_bj01_fart_exit_screen.json").read_text(encoding="utf-8"))
for tag in ("saved", "miskills"):
    rows = d[tag]
    print("===", tag, len(rows), "===")
    print("base_reason", Counter(r["base_reason"] for r in rows))
    hs = sorted(r["hold_m_fire"] for r in rows)
    ps = sorted(r["peak_pct"] for r in rows)
    ms = sorted(r["mae_pct"] for r in rows)
    rs = sorted(r["rc_pct"] for r in rows)
    print(
        f"hold med={hs[len(hs)//2]} p90={hs[int(len(hs)*0.9)]} "
        f"peak med={ps[len(ps)//2]} max={ps[-1]} "
        f"mae med={ms[len(ms)//2]} rc med={rs[len(rs)//2]} p10={rs[max(0,int(len(rs)*0.1))]}"
    )
    print("delta sum", round(sum(r["delta"] for r in rows), 1))
    n_rc5 = sum(1 for r in rows if r["rc_pct"] <= -5)
    n_hold90 = sum(1 for r in rows if r["hold_m_fire"] >= 90)
    n_hold120 = sum(1 for r in rows if r["hold_m_fire"] >= 120)
    n_peak05 = sum(1 for r in rows if r["peak_pct"] < 0.5)
    print(f"rc<=-5: {n_rc5}/{len(rows)} hold>=90: {n_hold90} hold>=120: {n_hold120} peak<0.5: {n_peak05}")

print("worst miskills:")
for r in sorted(d["miskills"], key=lambda x: x["delta"])[:12]:
    print(
        f"  {r['lab']} {r['inst'][:16]} hold={r['hold_m_fire']} "
        f"peak={r['peak_pct']} mae={r['mae_pct']} rc={r['rc_pct']} "
        f"base={r['base_reason']} nob={r['noblock_pnl']:+.0f} d={r['delta']:+.0f}"
    )

seed = [
    h
    for h in d["hits"]
    if "FARTCOIN" in h["inst"] and h["entry_bj"].startswith("2025-02-23")
][0]
print("SEED", {k: seed[k] for k in ("tag", "hold_m_fire", "peak_pct", "mae_pct", "rc_pct", "delta", "base_reason")})
