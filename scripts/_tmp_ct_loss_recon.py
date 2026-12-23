# -*- coding: utf-8 -*-
"""Reconcile CT margin loss across accounts from snaps + log facts."""
import json
from pathlib import Path

ACCS = ["D_wl", "D_wzwzh", "D_czd", "D_dl", "D_ry"]
ROOT = Path("runs/accounts")

# from log: entry/sz; exit reasons
# 01:33 SL algo one account sz=333 entry=0.4088 (MCP)
# 04:30 shallow_mae: 250,139,181,278

print("=== equity path day ===")
for acc in ACCS:
    h0 = json.loads((ROOT / acc / "hour_snaps/2026-10-15T00.json").read_text(encoding="utf-8"))
    h1 = json.loads((ROOT / acc / "hour_snaps/2026-10-15T01.json").read_text(encoding="utf-8"))
    h2 = json.loads((ROOT / acc / "hour_snaps/2026-10-15T02.json").read_text(encoding="utf-8"))
    h4 = json.loads((ROOT / acc / "hour_snaps/2026-10-15T04.json").read_text(encoding="utf-8"))
    h5 = json.loads((ROOT / acc / "hour_snaps/2026-10-15T05.json").read_text(encoding="utf-8"))
    ct1 = [x for x in (h1.get("open_legs") or []) if "CT" in x.get("inst_id", "")]
    ct2 = [x for x in (h2.get("open_legs") or []) if "CT" in x.get("inst_id", "")]
    ct4 = [x for x in (h4.get("open_legs") or []) if "CT" in x.get("inst_id", "")]
    print(
        f"{acc}: eq00={h0.get('equity'):.1f} eq01={h1.get('equity'):.1f} "
        f"eq02={h2.get('equity'):.1f} eq04={h4.get('equity'):.1f} eq05={h5.get('equity'):.1f} "
        f"ct@01={ct1[0] if ct1 else None} ct@02={bool(ct2)} ct@04={bool(ct4)}"
    )

# margin loss math
entry = 0.4088
ct_val = 10.0  # inferred earlier
lever = 5.0
for label, exit_px, sz in [
    ("01:33 MCP/SL-label", 0.3948387387387387, 333),
    ("sm08 @ -8% trigger", entry * (1 - 0.08), 278),
    ("sm08 @ 04:30 last~?", 0.37, 278),  # placeholder
]:
    notional = sz * ct_val * entry
    margin = notional / lever
    pnl = sz * ct_val * (exit_px - entry)
    print(
        f"{label}: sz={sz} exit={exit_px:.4f} margin≈{margin:.1f} pnl≈{pnl:.1f} "
        f"pnl/margin={pnl/margin*100:.1f}%"
    )

# actual 04:30 price from 1m
import sys
from datetime import datetime, timezone, timedelta

sys.path.insert(0, "src")
from okxuai.history import load_stored_candles

BJ = timezone(timedelta(hours=8))
bars = load_stored_candles("CT-USDT-SWAP", "1m")
t = int(datetime(2026, 10, 15, 4, 30, tzinfo=BJ).timestamp() * 1000)
near = min(bars, key=lambda b: abs(int(b[0]) - t))
print("1m@04:30", datetime.fromtimestamp(int(near[0]) / 1000, BJ), near[:6])
o, h, l, c = map(float, near[1:5])
# MAE from entry for long
mae = (l - entry) / entry
print(f"bar low MAE={(l-entry)/entry*100:.2f}% close={(c-entry)/entry*100:.2f}%")
for sz in (250, 278, 181, 139, 333):
    notional = sz * ct_val * entry
    margin = notional / lever
    # assume fill near low or close of that minute
    for exit_px, tag in [(l, "low"), (c, "close"), (entry * 0.92, "sm08_trig")]:
        pnl = sz * ct_val * (exit_px - entry)
        print(f"  sz={sz} {tag} exit={exit_px:.4f} pnl/mgn={pnl/margin*100:.1f}%")
