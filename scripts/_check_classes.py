# -*- coding: utf-8 -*-
import ast
from pathlib import Path

p = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
t = p.read_text(encoding="utf-8")
tree = ast.parse(t)
classes = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
funcs = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
print("classes", classes)
print("has LiveBoardCrush", "LiveBoardCrush" in classes)
print("has LiveBoardConfig", "LiveBoardConfig" in classes)
# find if class name corrupted
for n in tree.body:
    if isinstance(n, ast.ClassDef):
        print("class", n.name, "methods", sum(1 for x in n.body if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef))))
