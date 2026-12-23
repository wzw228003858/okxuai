# -*- coding: utf-8 -*-
from pathlib import Path
bak = Path(r"D:\okxuai\src\okxuai\live_board_crush.py.corrupt_bak")
t = bak.read_text(encoding="utf-8", errors="replace")
for i, line in enumerate(t.splitlines(), 1):
    if "LiveBoardCrush" in line and ("=" in line or "class " in line or "alias" in line.lower()):
        if i < 1200 or "LiveBoardCrush =" in line or line.strip().startswith("class"):
            print(i, line.encode("unicode_escape").decode()[:160])
