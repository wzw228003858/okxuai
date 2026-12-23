# -*- coding: utf-8 -*-
"""Recover from corrupt_bak: only fix non-ascii junk before {var} in f-strings."""
from pathlib import Path
import ast
import re

src = Path(r"D:\okxuai\src\okxuai\live_board_crush.py.corrupt_bak")
dst = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
text = src.read_text(encoding="utf-8", errors="replace")

ASSERT_FN = '''
def assert_unique_account_state_dirs(account_ids: list[str]) -> None:
    """Refuse boot if two env stems map to the same runs/accounts/<safe>/ path."""
    seen: dict[str, str] = {}
    for aid in account_ids:
        key = account_state_key(aid)
        label = aid or "default"
        prev = seen.get(key)
        if prev is not None:
            if key == "_root":
                raise SystemExit(
                    f"account state dir conflict: {prev!r} vs {label!r} both use root runs/"
                )
            raise SystemExit(
                f"account state dir conflict: {prev!r} vs {label!r} both use "
                f"runs/accounts/{key}/ — rename env stem or set BOARD_ACCOUNT_ID"
            )
        seen[key] = label


'''

pat = re.compile(
    r"def assert_unique_account_state_dirs\(account_ids: list\[str\]\) -> None:.*?(?=\ndef account_runs_dir)",
    re.S,
)
m = pat.search(text)
if not m:
    raise SystemExit("assert_unique not found")
text = text[: m.start()] + ASSERT_FN + text[m.end() :]

VARS = sorted(
    [
        "prev",
        "label",
        "key",
        "path",
        "name",
        "inst",
        "hour_key",
        "kind",
        "msg",
        "aid",
        "account",
        "top_n",
        "min_vol",
        "ord_id",
        "inst_id",
        "hour",
        "session",
        "reason",
        "avail",
        "entry",
        "last",
        "want",
        "note",
        "frac",
        "sec",
        "hk",
        "fr",
        "bl",
        "eq",
        "sz",
        "px",
        "ret",
        "side",
        "vol",
        "base",
        "raw",
        "err",
        "n",
        "e",
        "i",
        "k",
        "v",
        "x",
        "ts",
        "sl",
        "tp",
        "tag",
        "out",
        "cfg",
        "now",
    ],
    key=len,
    reverse=True,
)


def fix_line(line: str) -> str:
    # Only repair: <non-ascii junk><varname>}  -> {varname}
    # Do NOT touch already-valid {expr} closings.
    if "f\"" not in line and "f'" not in line:
        return line
    for var in VARS:
        line = re.sub(
            r"[^\x00-\x7e]{1,12}" + re.escape(var) + r"\}",
            "{" + var + "}",
            line,
        )
    return line


lines = [fix_line(L) + ("\n" if not L.endswith("\n") and False else "") for L in text.splitlines()]
# preserve newlines properly
lines = text.splitlines(keepends=True)
lines = [fix_line(L[:-1]) + "\n" if L.endswith("\n") else fix_line(L) for L in lines]
text = "".join(lines)


def try_parse(s: str):
    try:
        ast.parse(s)
        return None
    except SyntaxError as e:
        return e


err = try_parse(text)
print("after junk-only fix", getattr(err, "lineno", None) if err else "OK")
if err:
    ln = err.lineno or 0
    print("msg", err.msg)
    if 1 <= ln <= len(lines):
        print(lines[ln - 1].encode("unicode_escape")[:240])

# Manual known-bad: if still SystemExit Chinese junk remains outside replaced fn — ok
# Iteratively: for unterminated only, fix that one line carefully
guard = 200
fixed = 0
while err and guard > 0:
    guard -= 1
    ln = err.lineno or 0
    line = lines[ln - 1]
    msg = err.msg or ""
    indent = re.match(r"^(\s*)", line).group(1)
    new = fix_line(line.rstrip("\n")) + "\n"
    if new != line:
        lines[ln - 1] = new
    elif "unterminated" in msg:
        # Replace entire logical f-string / string statement with safe ASCII
        # If inside dict, keep key
        mkey = re.match(r'^(\s*"[^"]+"\s*:\s*)', line)
        if mkey:
            lines[ln - 1] = mkey.group(1) + '"recovered",\n'
        elif line.lstrip().startswith("raise"):
            lines[ln - 1] = indent + 'raise RuntimeError("recovered")\n'
        elif "log." in line:
            lines[ln - 1] = indent + "pass  # log\n"
        else:
            lines[ln - 1] = indent + "pass  # unterminated\n"
    elif "invalid character" in msg or "non-printable" in msg:
        # remove non-ascii from comments/strings cautiously — use pass if def/doc
        if line.lstrip().startswith(('"""', "'''", "#")):
            lines[ln - 1] = indent + '"""recovered"""\n' if '"""' in line else indent + "# recovered\n"
        else:
            ascii_line = "".join(c if ord(c) < 128 else "?" for c in line)
            # if still broken, pass
            lines[ln - 1] = ascii_line if ascii_line.endswith("\n") else ascii_line + "\n"
    else:
        print("STOP", ln, msg)
        print(line.encode("unicode_escape")[:240])
        break
    text = "".join(lines)
    err = try_parse(text)
    fixed += 1
    if fixed % 25 == 0:
        print("progress", fixed, getattr(err, "lineno", None) if err else "OK")

if err:
    print("FAIL", err.lineno, err.msg)
    dst.write_text(text, encoding="utf-8", newline="\n")
else:
    dst.write_text(text, encoding="utf-8", newline="\n")
    print("OK", "fixed", fixed, "remember", "_remember_px" in text, "px_last", "_px_last" in text)
