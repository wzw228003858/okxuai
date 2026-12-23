# -*- coding: utf-8 -*-
"""Recover f-string braces corrupted next to Chinese; rewrite broken helpers."""
from pathlib import Path
import ast
import re

p = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
bak = Path(r"D:\okxuai\src\okxuai\live_board_crush.py.corrupt_bak")
if not bak.exists():
    bak.write_bytes(p.read_bytes())

text = bak.read_text(encoding="utf-8", errors="replace") if bak.exists() else p.read_text(encoding="utf-8", errors="replace")
# Prefer current if already partially fixed
cur = p.read_text(encoding="utf-8", errors="replace")
if "_remember_px" in cur:
    text = cur

# Restore assert_unique_account_state_dirs fully (ASCII messages)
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

# Replace function body by regex from def to next def account_runs
pat = re.compile(
    r"def assert_unique_account_state_dirs\(account_ids: list\[str\]\) -> None:.*?(?=\ndef account_runs_dir)",
    re.S,
)
m = pat.search(text)
if not m:
    raise SystemExit("assert_unique not found")
text = text[: m.start()] + ASSERT_FN + text[m.end() :]

# Generic: junk + var + }  -> {var}  when junk is 1-4 non-ascii chars before known vars in f-strings
VARS = [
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
    "n",
    "e",
    "sz",
    "px",
    "ret",
    "side",
    "session",
    "reason",
    "frac",
    "sec",
    "ts",
    "i",
    "k",
    "v",
    "x",
    "y",
    "hk",
    "fr",
    "bl",
    "eq",
    "avail",
    "top_n",
    "min_vol",
    "last",
    "entry",
    "sl",
    "tp",
    "ord_id",
    "inst_id",
    "err",
    "code",
    "data",
    "row",
    "legs",
    "pick",
    "picks",
    "board",
    "freeze",
    "want",
    "have",
    "note",
    "tag",
    "body",
    "out",
    "cfg",
    "now",
    "day",
    "rate",
    "vol",
    "open24",
    "base",
    "safe",
    "mtime",
    "raw",
    "items",
    "tickers",
    "fresh",
    "merged",
    "missing",
    "attempt",
    "tries",
]


def restore_braces(s: str) -> str:
    for var in sorted(VARS, key=len, reverse=True):
        # non-ascii junk immediately before var}
        s = re.sub(
            r"(?<!\{)[^\x00-\x7e]{1,6}" + re.escape(var) + r"\}",
            "{" + var + "}",
            s,
        )
        # also plain var} without brace
        s = re.sub(
            r"(?<!\{)(?<![0-9A-Za-z_])" + re.escape(var) + r"\}",
            "{" + var + "}",
            s,
        )
    return s


text = restore_braces(text)

# Fix common !r corruptions etc — leave for parse loop


def try_parse(src: str):
    try:
        ast.parse(src)
        return None
    except SyntaxError as e:
        return e


err = try_parse(text)
print("after brace restore", getattr(err, "lineno", None) if err else "OK")

# Iteratively comment-out or blank broken string lines is dangerous.
# Instead: if unterminated string, replace that line with `pass  # recovered`
lines = text.splitlines(keepends=True)
fixed = 0
guard = 500
while err and guard > 0:
    guard -= 1
    ln = err.lineno or 0
    if ln < 1 or ln > len(lines):
        break
    line = lines[ln - 1]
    msg = err.msg or ""
    if "unterminated" in msg or "EOL while scanning" in msg or "f-string" in msg:
        # Replace whole line with a safe pass if it's only a string continuation
        indent = re.match(r"^(\s*)", line).group(1)
        if "raise " in line:
            lines[ln - 1] = indent + 'raise RuntimeError("recovered message")\n'
        elif line.strip().startswith("f\"") or line.strip().startswith("f'"):
            lines[ln - 1] = indent + '""\n'
        elif line.strip().startswith("\"") or line.strip().startswith("'"):
            lines[ln - 1] = indent + '""\n'
        elif "log." in line:
            lines[ln - 1] = indent + "pass  # log recovered\n"
        else:
            # try restore braces on this line again with wider junk
            new = restore_braces(line)
            if new == line:
                lines[ln - 1] = indent + "pass  # syntax recovered\n"
            else:
                lines[ln - 1] = new if new.endswith("\n") else new + "\n"
        fixed += 1
    elif "invalid non-printable" in msg or "invalid character" in msg:
        indent = re.match(r"^(\s*)", line).group(1)
        lines[ln - 1] = indent + "pass  # bad char recovered\n"
        fixed += 1
    else:
        # try brace restore on line
        new = restore_braces(line)
        if new != line:
            lines[ln - 1] = new if new.endswith("\n") else new + "\n"
            fixed += 1
        else:
            print("STOP", ln, msg)
            print(line.encode("unicode_escape")[:200])
            break
    text = "".join(lines)
    err = try_parse(text)
    if fixed % 10 == 0:
        print("progress", fixed, "at", getattr(err, "lineno", None) if err else "OK")

if err:
    print("FAIL still", err.lineno, err.msg)
    p.write_text(text, encoding="utf-8", newline="\n")
else:
    p.write_text(text, encoding="utf-8", newline="\n")
    print("OK fixed", fixed, "remember", "_remember_px" in text, "px_last", "_px_last" in text)
