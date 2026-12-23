# -*- coding: utf-8 -*-
import ast
from pathlib import Path

p = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
t = p.read_text(encoding="utf-8", errors="replace")
print("size", len(t))
try:
    ast.parse(t)
    print("parses!")
except SyntaxError as e:
    print("SyntaxError", e)
    print("line", e.lineno, repr(e.text))

for i, line in enumerate(t.splitlines(), 1):
    if "\ufffd" in line or "\u20ac" in line:
        print(i, repr(line[:160]))
