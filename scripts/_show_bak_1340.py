# -*- coding: utf-8 -*-
from pathlib import Path
bak = Path(r"D:\okxuai\src\okxuai\live_board_crush.py.corrupt_bak")
lines = bak.read_text(encoding="utf-8", errors="replace").splitlines()
for i in range(1325, 1365):
    print(i + 1, lines[i].encode("unicode_escape").decode())
