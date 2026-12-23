# -*- coding: utf-8 -*-
"""Try reverse mojibake on corrupted live_board_crush.py."""
from pathlib import Path
import ast

p = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
raw = p.read_bytes()
text = raw.decode("utf-8")

candidates = []
for name, fn in [
    ("latin1->utf8", lambda t: t.encode("latin-1", errors="strict").decode("utf-8")),
    ("cp1252->utf8", lambda t: t.encode("cp1252", errors="strict").decode("utf-8")),
    ("gbk->utf8", lambda t: t.encode("gbk", errors="strict").decode("utf-8")),
    ("utf8->latin1->utf8", lambda t: t.encode("utf-8").decode("latin-1").encode("latin-1").decode("utf-8")),
]:
    try:
        fixed = fn(text)
    except Exception as e:
        print(name, "FAIL", type(e).__name__, e)
        continue
    try:
        ast.parse(fixed)
        ok = True
    except SyntaxError as e:
        ok = False
        se = e
    sample = fixed.splitlines()[339] if len(fixed.splitlines()) >= 340 else ""
    print(name, "parse", ok, "sample_esc", sample.encode("unicode_escape")[:120])
    if ok:
        candidates.append((name, fixed))

print("candidates", [c[0] for c in candidates])
if candidates:
    name, fixed = candidates[0]
    bak = p.with_suffix(".py.corrupt_bak")
    bak.write_bytes(raw)
    p.write_text(fixed, encoding="utf-8", newline="\n")
    print("WROTE recovered via", name, "bak", bak)
