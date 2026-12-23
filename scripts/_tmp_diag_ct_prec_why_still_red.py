# -*- coding: utf-8 -*-
"""Why precision CT still red: fire loss vs eventual; probe may still cut winners."""
from __future__ import annotations
import json
from pathlib import Path
from datetime import datetime, timezone, timedelta

BJ = timezone(timedelta(hours=8))
ROOT = Path(r"D:/okxuai")
FLOW = ROOT / "runs" / "bt_flows"
CAND = ROOT / "data" / "candles"
cache = {}

def load_1m(inst):
    if inst in cache: return cache[inst]
    p = CAND / f"{inst.replace('-','_')}_1m.json"
    if not p.exists():
        cache[inst] = {}; return cache[inst]
    cache[inst] = {int(float(b[0])): b for b in json.loads(p.read_text(encoding="utf-8"))}
    return cache[inst]

def fire_pnl_approx(inst, entry_ts, entry_px, exit_ts, mode):
    """Return (fire_rc, eventual would use trade pnl). mode: nl15 | m06g"""
    m = load_1m(inst)
    if not m or entry_px <= 0: return None
    N=30; t0=int(entry_ts)//60000*60000
    peak=mae=0.0; nr=st=0; closes=[]
    t=t0
    while t <= int(exit_ts)+60000:
        b=m.get(t)
        if b is None: t+=60000; continue
        if t+59999 < int(entry_ts): t+=60000; continue
        h,l,c=float(b[2]),float(b[3]),float(b[4])
        peak=max(peak,(h-entry_px)/entry_px); mae=max(mae,(entry_px-l)/entry_px); rc=(c-entry_px)/entry_px
        nr=0 if c>=entry_px-1e-15 else nr+1
        st = st+1 if (peak<0.01 and rc<=-0.01) else 0
        closes.append(c); hold=(t-t0)//60000
        if len(closes)>=N and peak<0.01 and nr>=N and st>=N and mae>=0.03 and rc<=-0.03 and hold>=N and rc<-1e-8:
            w=closes[-N:]; c0=w[0]
            downs=sum(1 for i in range(1,N) if w[i]<w[i-1]-1e-15); net=(c0-w[-1])/c0 if c0>0 else 0
            half=w[-15:]; nl=(half[0]-half[-1])/half[0] if half[0]>0 else 0
            gap=mae-(-rc)
            base = downs>=15 and net>=0.01
            ok = False
            if mode=="nl15":
                ok = base and nl>=0.02
            else:
                ok = base and mae>=0.06 and gap<=0.015+1e-15
            if ok:
                return {"rc": rc, "mgn5x": rc*5, "mae": mae, "hold_m": hold, "ts": t}
        if t+59999>=int(exit_ts): break
        t+=60000
    return None

trades=[]
for f in sorted(FLOW.glob("F_trades_A_bj01_sm_diag_*.json")):
    trades.extend(json.loads(f.read_text(encoding="utf-8")))

for mode in ("nl15", "m06g"):
    rows=[]
    for t in trades:
        if str(t.get("side","")).lower()!="long": continue
        fr=fire_pnl_approx(t["inst"], int(t["entry_ts"]), float(t["entry_px"]), int(t["exit_ts"]), mode)
        if not fr or fr["ts"]>=int(t["exit_ts"]): continue
        pnl=float(t.get("pnl") or 0)
        margin=float(t.get("margin") or 0) or 0
        # approximate $ at fire if same margin: mgn5x * margin
        fire_pnl = fr["mgn5x"] * margin if margin>0 else None
        better = None
        if fire_pnl is not None:
            # cutting better than hold if fire_pnl > eventual pnl (less negative / more positive)
            better = fire_pnl > pnl
        rows.append({**fr, "pnl": pnl, "margin": margin, "fire_pnl": fire_pnl, "reason": t.get("reason"),
                     "later_win": pnl>0, "cut_better_than_hold": better})
    n=len(rows); nw=sum(1 for r in rows if r["later_win"]); nl=n-nw
    # among later_lose: how often early cut is WORSE than holding (fire more negative than eventual)
    lose=[r for r in rows if not r["later_win"] and r["fire_pnl"] is not None]
    cut_worse=sum(1 for r in lose if r["fire_pnl"] < r["pnl"])  # more negative
    cut_better=sum(1 for r in lose if r["fire_pnl"] > r["pnl"])
    sum_fire=sum(r["fire_pnl"] for r in rows if r["fire_pnl"] is not None)
    sum_hold=sum(r["pnl"] for r in rows if r["fire_pnl"] is not None)
    print(f"== {mode} fire-set n={n} later_win={nw} later_lose={nl}")
    print(f"   approx sum fire_pnl={sum_fire:.0f} vs hold_pnl={sum_hold:.0f} delta_if_cut={sum_fire-sum_hold:.0f}")
    print(f"   among later_lose with margin: cut_better={cut_better} cut_worse_than_hold={cut_worse}")
    # show cut_worse examples
    worse=sorted([r for r in lose if r["fire_pnl"] is not None and r["fire_pnl"]<r["pnl"]], key=lambda r: r["fire_pnl"]-r["pnl"])[:5]
    for r in worse:
        print(f"   worse_ex fire={r['fire_pnl']:.1f} hold={r['pnl']:.1f} reason={r['reason']} mgn5x={r['mgn5x']*100:.0f}%")
