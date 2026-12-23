# -*- coding: utf-8 -*-
"""Find and fix f-string lone-} damage."""
from pathlib import Path
import ast
import re

p = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
bak = Path(r"D:\okxuai\src\okxuai\live_board_crush.py.corrupt_bak")
if not bak.exists():
    bak.write_bytes(p.read_bytes())

text = p.read_text(encoding="utf-8", errors="replace")
lines = text.splitlines(keepends=True)


def try_parse(src: str):
    try:
        ast.parse(src)
        return None
    except SyntaxError as e:
        return e


err = try_parse("".join(lines))
print("initial", getattr(err, "lineno", None) if err else "OK", flush=True)

VARS = (
    "prev",
    "label",
    "path",
    "name",
    "inst",
    "hour_key",
    "kind",
    "msg",
    "aid",
    "account",
    "n",
    "e",
)

max_rounds = 300
fixed_n = 0
while err and max_rounds > 0:
    max_rounds -= 1
    ln = err.lineno or 0
    if ln < 1 or ln > len(lines):
        print("cannot locate", err)
        break
    line = lines[ln - 1]
    orig = line
    new = line
    for var in VARS:
        # word} without preceding {
        pat = r"(?<!\{)(?<![0-9A-Za-z_])" + re.escape(var) + r"\}"
        new = re.sub(pat, "{" + var + "}", new)
    if "SystemExit" in new and "runs/" in new:
        new = (
            '                raise SystemExit('
            'f"account state dir conflict: {prev!r} vs {label!r} both use root runs/")\n'
        )
    if new == orig:
        print("UNFIXED line", ln)
        print(line.encode("unicode_escape")[:240])
        print("msg", err.msg)
        break
    if orig.endswith("\n") and not new.endswith("\n"):
        new += "\n"
    lines[ln - 1] = new
    fixed_n += 1
    err = try_parse("".join(lines))
    print("fixed", ln, "->", getattr(err, "lineno", None) if err else "OK")

out = "".join(lines)
err = try_parse(out)
if err:
    print("STILL BROKEN", err.lineno)
    print((err.text or "").encode("unicode_escape")[:200])
else:
    p.write_text(out, encoding="utf-8", newline="\n")
    print("WROTE OK fixed_n", fixed_n)
    print("remember", "_remember_px" in out)
    print("require_live_default", "entry_block_last_require_live: bool = False" in out)
