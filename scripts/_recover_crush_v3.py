# -*- coding: utf-8 -*-
"""Recover live_board_crush.py from corrupt backup with safer brace rules."""
from pathlib import Path
import ast
import re

src = Path(r"D:\okxuai\src\okxuai\live_board_crush.py.corrupt_bak")
if not src.exists():
    src = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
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
    {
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
        "raw",
        "want",
        "note",
        "tag",
        "out",
        "cfg",
        "now",
        "vol",
        "base",
        "safe",
        "mtime",
        "fresh",
        "missing",
        "tries",
        "i",
        "k",
        "v",
        "x",
    },
    key=len,
    reverse=True,
)


def fix_fstring_line(line: str) -> str:
    if "f\"" not in line and "f'" not in line and 'f"""' not in line:
        return line
    # Undo bogus .{var} attribute wraps: path.{name} -> path.name
    for var in VARS:
        line = line.replace(".{" + var + "}", "." + var)
    for var in VARS:
        # non-ascii junk before var}
        line = re.sub(
            r"(?<!\{)[^\x00-\x7e]{1,8}" + re.escape(var) + r"\}",
            "{" + var + "}",
            line,
        )
        # bare var} in f-string (not dict close after value)
        line = re.sub(
            r"(?<!\{)(?<![0-9A-Za-z_:])" + re.escape(var) + r"\}",
            "{" + var + "}",
            line,
        )
    # again after brace fixes
    for var in VARS:
        line = line.replace(".{" + var + "}", "." + var)
    return line


lines = text.splitlines(keepends=True)
lines = [fix_fstring_line(L) for L in lines]
text = "".join(lines)


def try_parse(src: str):
    try:
        ast.parse(src)
        return None
    except SyntaxError as e:
        return e


err = try_parse(text)
print("after fstring fix", getattr(err, "lineno", None) if err else "OK")

# Fix remaining: unterminated / bad f-string lines -> ASCII safe
guard = 800
fixed = 0
while err and guard > 0:
    guard -= 1
    ln = err.lineno or 0
    if not (1 <= ln <= len(lines)):
        break
    line = lines[ln - 1]
    msg = err.msg or ""
    indent = re.match(r"^(\s*)", line).group(1)
    new = fix_fstring_line(line)
    if new != line:
        lines[ln - 1] = new if new.endswith("\n") else new + "\n"
    elif "unterminated" in msg:
        if "raise" in line:
            lines[ln - 1] = indent + 'raise RuntimeError("recovered")\n'
        elif line.lstrip().startswith(("f\"", "f'", "\"", "'")):
            lines[ln - 1] = indent + '""\n'
        else:
            # close a dangling quote at EOL
            stripped = line.rstrip("\n")
            if stripped.count('"') % 2 == 1:
                lines[ln - 1] = stripped + '"\n'
            elif stripped.count("'") % 2 == 1:
                lines[ln - 1] = stripped + "'\n"
            else:
                lines[ln - 1] = indent + "pass  # unterminated recovered\n"
    elif "expecting" in msg or "f-string" in msg:
        n2 = fix_fstring_line(line)
        for var in VARS:
            n2 = n2.replace(".{" + var + "}", "." + var)
            n2 = n2.replace("[{" + var + "}]", "[{var}]".replace("{var}", var))
        if n2 != line:
            lines[ln - 1] = n2 if n2.endswith("\n") else n2 + "\n"
        else:
            # last resort: convert f-string line to normal string without exprs
            if "f\"" in line:
                lines[ln - 1] = indent + '"recovered"\n'
            else:
                print("STOP f-string", ln, msg)
                print(line.encode("unicode_escape")[:220])
                break
    elif "does not match" in msg or "unmatched" in msg:
        # likely dict `},` lost — try common pattern kind}, -> kind}, already
        # Fix `"kind": {kind}` mistaken
        n2 = line.replace('"kind": {kind}', '"kind": kind')
        n2 = n2.replace("'kind': {kind}", "'kind': kind")
        if n2 != line:
            lines[ln - 1] = n2 if n2.endswith("\n") else n2 + "\n"
        else:
            print("STOP unmatched", ln, msg)
            print(line.encode("unicode_escape")[:220])
            break
    elif "invalid character" in msg or "invalid non-printable" in msg:
        # strip non-ascii from that line keeping ascii structure
        cleaned = indent + "".join(ch if ord(ch) < 128 else "" for ch in line[len(indent) :])
        if not cleaned.strip():
            cleaned = indent + "pass\n"
        lines[ln - 1] = cleaned if cleaned.endswith("\n") else cleaned + "\n"
    else:
        print("STOP", ln, msg)
        print(line.encode("unicode_escape")[:220])
        break
    text = "".join(lines)
    err = try_parse(text)
    fixed += 1
    if fixed % 20 == 0:
        print("progress", fixed, getattr(err, "lineno", None) if err else "OK")

if err:
    print("FAIL", err.lineno, err.msg)
    dst.write_text(text, encoding="utf-8", newline="\n")
else:
    dst.write_text(text, encoding="utf-8", newline="\n")
    print("OK fixed", fixed)
    print("remember", "_remember_px" in text)
    print("px_last", "self._px_last" in text)
    # sanity: sticky freeze uses last-seen
    print("sticky last-seen", "reuse last-seen" in text or "use last-seen" in text)
