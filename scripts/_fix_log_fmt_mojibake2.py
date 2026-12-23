# -*- coding: utf-8 -*-
from pathlib import Path
import re

p = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
t = p.read_text(encoding="utf-8")
t2 = t
# loss-day streak (%s→%s) with any junk
t2 = re.sub(
    r'"(loss-day streak \+1 pnl=%.2f end=%.2f start=%.2f streak=%d \()%s.{1,8}s(\)"',
    r'"\1%s->%s\2',
    t2,
)
t2 = re.sub(
    r'"(loss-day streak reset pnl=%.2f end=%.2f start=%.2f \()%s.{1,8}s(\)"',
    r'"\1%s->%s\2',
    t2,
)
# BJ open flat
t2 = re.sub(
    r'"(BJ open flat_all n=%s \()%s.{1,8}s(\)"',
    r'"\1%s->%s\2',
    t2,
)
# generic: %s junk then text (emdash before words) — replace junk with ' -'
t2 = re.sub(r"%s: %s .{1,4}retry clipped", "%s: %s -> retry clipped", t2)
t2 = re.sub(r"%s: %s .{1,4}reconcile by", "%s: %s -> reconcile by", t2)
t2 = re.sub(r"%s: %s .{1,4}market reduce", "%s: %s -> market reduce", t2)
t2 = re.sub(r"%s: %s .{1,4}try market", "%s: %s -> try market", t2)
t2 = re.sub(r"%s .{1,4}sibling legs", "%s -> sibling legs", t2)
t2 = re.sub(r"failed .{1,4}abort", "failed -> abort", t2)
t2 = re.sub(r"failed .{1,4}restore SL", "failed -> restore SL", t2)
t2 = re.sub(r"%s %s: %s .{1,4}market reduce all", "%s %s: %s -> market reduce all", t2)
if t2 != t:
    p.write_text(t2, encoding="utf-8")
    print("patched")
else:
    print("no change")
for i, line in enumerate(t2.splitlines(), 1):
    if "loss-day streak" in line and "pnl=" in line:
        print(i, repr(line.strip()[:120]))
    if "BJ open flat_all" in line:
        print(i, repr(line.strip()[:120]))
