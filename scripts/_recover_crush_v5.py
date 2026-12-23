# -*- coding: utf-8 -*-
"""Recover corrupt live_board_crush.py focusing on broken string literals."""
from pathlib import Path
import ast
import re

src = Path(r"D:\okxuai\src\okxuai\live_board_crush.py.corrupt_bak")
dst = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
text = src.read_text(encoding="utf-8", errors="replace")

# --- replace assert_unique ---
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
text = re.sub(
    r"def assert_unique_account_state_dirs\(account_ids: list\[str\]\) -> None:.*?(?=\ndef account_runs_dir)",
    ASSERT_FN.lstrip("\n"),
    text,
    count=1,
    flags=re.S,
)

# --- fix load_state RuntimeError block (known broken) ---
text = re.sub(
    r"raise RuntimeError\(\s*f\"[^\n]*\n\s*\"[^\n]*\n\s*\) from e",
    'raise RuntimeError(f"load state failed path={p}: {e}") from e',
    text,
    count=1,
)

VARS = sorted(
    [
        "prev", "label", "key", "path", "name", "inst", "hour_key", "kind", "msg",
        "aid", "account", "top_n", "min_vol", "ord_id", "inst_id", "session",
        "reason", "avail", "entry", "last", "want", "note", "frac", "sec",
        "hk", "fr", "bl", "eq", "sz", "px", "ret", "side", "vol", "base", "raw",
        "err", "n", "e", "i", "k", "v", "x", "ts", "sl", "tp", "tag", "out",
        "cfg", "now", "p",
    ],
    key=len,
    reverse=True,
)


def fix_f_junk(line: str) -> str:
    if "f\"" not in line and "f'" not in line:
        return line
    for var in VARS:
        line = re.sub(
            r"[^\x00-\x7e]{1,12}" + re.escape(var) + r"\}",
            "{" + var + "}",
            line,
        )
    return line


lines = text.splitlines(keepends=True)
lines = [
    (fix_f_junk(L[:-1]) + "\n") if L.endswith("\n") else fix_f_junk(L)
    for L in lines
]
text = "".join(lines)


def try_parse(s):
    try:
        ast.parse(s)
        return None
    except SyntaxError as e:
        return e


err = try_parse(text)
print("start", getattr(err, "lineno", None) if err else "OK")

guard = 1000
fixed = 0
while err and guard > 0:
    guard -= 1
    ln = err.lineno or 0
    line = lines[ln - 1]
    msg = err.msg or ""
    indent = re.match(r"^(\s*)", line).group(1)
    new = fix_f_junk(line.rstrip("\n")) + "\n"

    if new != line:
        lines[ln - 1] = new
    elif "unterminated" in msg:
        # Close string or replace raise/log block line
        s = line.rstrip("\n")
        # If starts a raise RuntimeError / SystemExit spanning lines, collapse next few
        if "raise " in s or s.lstrip().startswith(("f\"", "f'", "\"", "'")):
            # Find block end: line with only ) or ) from e
            end = ln - 1
            for j in range(ln - 1, min(ln - 1 + 8, len(lines))):
                if re.search(r"\)\s*(from\s+\w+)?\s*$", lines[j].rstrip()):
                    end = j
                    break
            if "raise" in "".join(lines[ln - 1 : end + 1]) or "raise" in s:
                lines[ln - 1] = indent + 'raise RuntimeError("recovered")\n'
                for j in range(ln, end + 1):
                    lines[j] = ""
            else:
                # dict value string — close it
                mkey = re.match(r'^(\s*"[^"]+"\s*:\s*)f?["\'].*', s)
                if mkey:
                    lines[ln - 1] = mkey.group(1) + '"recovered",\n'
                else:
                    # add closing quote
                    if s.count('"') % 2 == 1:
                        lines[ln - 1] = s + '"\n'
                    else:
                        lines[ln - 1] = indent + '""\n'
        else:
            if s.count('"') % 2 == 1:
                lines[ln - 1] = s + '"\n'
            elif s.count("'") % 2 == 1:
                lines[ln - 1] = s + "'\n"
            else:
                lines[ln - 1] = indent + "pass\n"
    elif "invalid character" in msg or "non-printable" in msg:
        if line.lstrip().startswith("#"):
            lines[ln - 1] = indent + "# recovered\n"
        elif '"""' in line or "'''" in line:
            lines[ln - 1] = indent + '"""recovered"""\n'
        else:
            # strip non-ascii
            lines[ln - 1] = indent + "".join(
                ch if ord(ch) < 128 else "" for ch in line[len(indent) :]
            )
            if not lines[ln - 1].strip():
                lines[ln - 1] = indent + "pass\n"
            elif not lines[ln - 1].endswith("\n"):
                lines[ln - 1] += "\n"
    elif "f-string" in msg:
        # neutralize f-string to plain
        if re.match(r'^\s*"[^"]+"\s*:\s*', line):
            k = re.match(r'^(\s*"[^"]+"\s*:\s*)', line).group(1)
            lines[ln - 1] = k + '"recovered",\n'
        elif "raise" in line:
            lines[ln - 1] = indent + 'raise RuntimeError("recovered")\n'
        elif "log." in line:
            lines[ln - 1] = indent + "pass\n"
        else:
            lines[ln - 1] = indent + '""\n'
    else:
        print("STOP", ln, msg)
        print(line.encode("unicode_escape")[:240])
        break

    # drop empty lines left as ""
    text = "".join(x for x in lines if x is not None)
    # rebuild lines list from text to keep indexes stable? keep mutating lines
    err = try_parse("".join(lines))
    fixed += 1
    if fixed % 30 == 0:
        print("progress", fixed, getattr(err, "lineno", None) if err else "OK")

final = "".join(lines)
err = try_parse(final)
if err:
    print("FAIL", err.lineno, err.msg)
    dst.write_text(final, encoding="utf-8", newline="\n")
else:
    dst.write_text(final, encoding="utf-8", newline="\n")
    print("OK fixed", fixed)
    print("remember", "_remember_px" in final)
    print("last-seen", "last-seen" in final)
    # quick semantic checks
    print("pick last_px", "self._px_last.get" in final)
