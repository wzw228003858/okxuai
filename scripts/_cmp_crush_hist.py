# -*- coding: utf-8 -*-
from pathlib import Path

hist = Path(r"C:\Users\Administrator\AppData\Roaming\Cursor\User\History\-47852353\EOlj.py")
cur = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
ht = hist.read_text(encoding="utf-8")
ct = cur.read_text(encoding="utf-8", errors="replace")
# find SystemExit account conflict in hist
for i, line in enumerate(ht.splitlines(), 1):
    if "SystemExit" in line and "runs" in line and ("账号" in line or "prev" in line):
        print("HIST", i, line)
for i, line in enumerate(ct.splitlines(), 1):
    if "SystemExit" in line and "runs" in line:
        print("CUR", i, line.encode("unicode_escape").decode())
print("hist has remember", "_remember_px" in ht)
print("cur has remember", "_remember_px" in ct)
print("hist len", len(ht), "cur len", len(ct))
