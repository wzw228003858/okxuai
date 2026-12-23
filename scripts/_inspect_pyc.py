# -*- coding: utf-8 -*-
import marshal
from pathlib import Path
from types import CodeType


def walk(code: CodeType, found: set[str]):
    for n in code.co_names:
        found.add(n)
    for c in code.co_consts:
        if isinstance(c, CodeType):
            walk(c, found)


p = Path(r"D:\okxuai\src\okxuai\__pycache__\live_board_crush.cpython-314.pyc")
b = p.read_bytes()
# try headers 16 and 32
for skip in (16, 32, 12):
    try:
        code = marshal.loads(b[skip:])
        found: set[str] = set()
        walk(code, found)
        hit = sorted(x for x in found if "px" in x.lower() or "remember" in x.lower() or "freeze" in x.lower())
        print("skip", skip, "nnames", len(found), "hits", hit[:40])
        print("remember", "_remember_px" in found, "_px_last" in found, "_snap_px_tickers" in found)
    except Exception as e:
        print("skip", skip, e)
