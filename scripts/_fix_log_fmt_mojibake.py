# -*- coding: utf-8 -*-
"""Fix mojibake in log format strings that break %-formatting."""
from pathlib import Path
import re

p = Path(r"D:\okxuai\src\okxuai\live_board_crush.py")
t = p.read_text(encoding="utf-8")
t2 = t
# (%s→%s) corrupted to (%s?s) with junk between
t2 = re.sub(r"\(%s.{1,6}s\)", "(%s->%s)", t2)
t2 = re.sub(r"workers.{1,6}d(?=[\"'])", "workers=%d", t2)
t2 = re.sub(r"closed.{1,6}s remain=%s", "closed=%s remain=%s", t2)
t2 = re.sub(r"need.{1,6}\.2f", "need=%.2f", t2)
# retry clipped arrow
t2 = re.sub(r"\].{1,6}retry clipped", "] -> retry clipped", t2)
if t2 != t:
    p.write_text(t2, encoding="utf-8")
    print("patched")
else:
    print("no change")
# show remaining suspicious log lines with non-ascii near %
for i, line in enumerate(t2.splitlines(), 1):
    if "log." in line and "%" in line:
        if any(ord(c) > 127 for c in line):
            # only if looks like format placeholder corruption
            if re.search(r"%[sd].{0,3}[^\s%\.0-9a-zA-Z\"'\\,{}\(\)]", line) or "�" in line or "鈮" in line:
                print(i, line.strip()[:140])
